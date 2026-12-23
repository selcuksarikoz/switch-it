"""Tray sign-in launches an interactive login in the user's terminal."""

import os
import shlex
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from switch_it_lib import tray


class LoginCommandTests(unittest.TestCase):
    def test_command_uses_current_python_and_resolved_entrypoint(self):
        with tempfile.TemporaryDirectory() as temporary:
            entry = Path(temporary) / "switch_it.pyz"
            entry.touch()
            with (
                patch.object(tray.sys, "executable", "/opt/uv python/bin/python"),
                patch.object(tray.sys, "argv", [str(entry), "tray"]),
            ):
                self.assertEqual(
                    tray._login_command("claude", "work"),
                    [
                        "/opt/uv python/bin/python",
                        str(entry.resolve()),
                        "claude",
                        "login",
                        "work",
                    ],
                )
                self.assertEqual(
                    tray._login_command("agy", "personal-2"),
                    [
                        "/opt/uv python/bin/python",
                        str(entry.resolve()),
                        "agy",
                        "login",
                        "personal-2",
                    ],
                )

    def test_unsafe_names_and_unsupported_providers_are_rejected_before_launching(self):
        for name in ("", "../work", "work name", "work;touch /tmp/pwned", "a" * 65):
            with self.subTest(name=name), self.assertRaises(ValueError):
                tray._open_login("claude", name)
        with self.assertRaisesRegex(ValueError, "Claude and Antigravity"):
            tray._open_login("codex", "work")
        with (
            patch.object(tray.subprocess, "Popen") as popen,
            patch.object(tray.subprocess, "run") as run,
        ):
            with self.assertRaises(ValueError):
                tray._open_login("claude", "work;touch /tmp/pwned")
            popen.assert_not_called()
            run.assert_not_called()

    @unittest.skipIf(os.name == "nt", "The launcher uses /bin/sh")
    def test_macos_command_file_quotes_arguments_and_deletes_itself(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            marker = root / "result"
            value = "spaces; 'single' \"double\" $HOME `echo no`"
            command = [
                sys.executable,
                "-c",
                "import pathlib, sys; pathlib.Path(sys.argv[1]).write_text(sys.argv[2])",
                str(marker),
                value,
            ]
            script = tray._write_command_file(command)
            self.addCleanup(lambda: script.unlink(missing_ok=True))
            text = script.read_text()
            self.assertTrue(text.startswith('#!/bin/sh\nrm -f -- "$0"\nexec '))
            self.assertIn(shlex.join(command), text)
            self.assertEqual(script.stat().st_mode & 0o777, 0o700)
            subprocess.run(["/bin/sh", str(script)], check=True)
            self.assertEqual(marker.read_text(), value)
            self.assertFalse(script.exists())

    def test_command_file_write_failure_removes_partial_file(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            target = root / "failed.command"

            def make_temp(**kwargs):
                return os.open(target, os.O_CREAT | os.O_WRONLY), str(target)

            with (
                patch.object(tray.tempfile, "mkstemp", side_effect=make_temp),
                patch.object(Path, "chmod", side_effect=OSError("read-only")),
                self.assertRaises(OSError),
            ):
                tray._write_command_file(["/bin/echo"])
            self.assertFalse(target.exists())


class MacOSLaunchTests(unittest.TestCase):
    def test_open_macos_login_writes_script_and_opens_terminal(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            real_mkstemp = tempfile.mkstemp

            def fake_mkstemp(**kwargs):
                kwargs["dir"] = root
                return real_mkstemp(**kwargs)

            result = SimpleNamespace(returncode=0)
            with (
                patch.object(tray.sys, "platform", "darwin"),
                patch.object(tray.tempfile, "mkstemp", side_effect=fake_mkstemp),
                patch.object(tray.subprocess, "run", return_value=result) as run,
            ):
                tray._open_login("claude", "work")
            scripts = list(root.glob("switch-it-login-*.command"))
            self.assertEqual(len(scripts), 1)
            script = scripts[0]
            self.assertIn("exec ", script.read_text())
            script.unlink()
            run.assert_called_once_with(
                ["open", "-a", "Terminal", str(script)],
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )

    def test_open_macos_login_surfaces_prepare_and_launch_failures(self):
        with tempfile.TemporaryDirectory() as temporary:
            script = Path(temporary) / "login.command"
            with (
                patch.object(
                    tray, "_write_command_file", side_effect=OSError("disk full")
                ),
                self.assertRaisesRegex(ValueError, "Could not prepare Terminal"),
            ):
                tray._open_macos_login(["/bin/true"])
            with patch.object(tray, "_write_command_file", return_value=script):
                script.write_text("#!/bin/sh\n")
                for outcome in (
                    OSError("open missing"),
                    subprocess.TimeoutExpired("open", 15),
                    SimpleNamespace(returncode=1),
                ):
                    with self.subTest(outcome=type(outcome).__name__):
                        script.write_text("#!/bin/sh\n")
                        if isinstance(outcome, BaseException):
                            patcher = patch.object(
                                tray.subprocess, "run", side_effect=outcome
                            )
                        else:
                            patcher = patch.object(
                                tray.subprocess, "run", return_value=outcome
                            )
                        with (
                            patcher,
                            self.assertRaisesRegex(
                                ValueError, "Could not open Terminal"
                            ),
                        ):
                            tray._open_macos_login(["/bin/true"])
                        self.assertFalse(script.exists())


class LinuxLaunchTests(unittest.TestCase):
    def test_linux_terminal_arguments_match_emulator_flags(self):
        shell_command = ["sh", "-c", "true"]
        cases = (
            ("/usr/bin/gnome-terminal", ["--"]),
            ("/usr/bin/xfce4-terminal", ["-x"]),
            ("/usr/bin/konsole", ["-e"]),
            ("/usr/bin/x-terminal-emulator", ["-e"]),
            ("/usr/bin/kitty", ["-e"]),
        )
        for terminal, flags in cases:
            with self.subTest(terminal=terminal):
                self.assertEqual(
                    tray._linux_terminal_arguments(terminal, shell_command),
                    [terminal, *flags, *shell_command],
                )

    def test_open_linux_login_prefers_terminal_env_and_detaches(self):
        captured = {}

        def which(name):
            captured["which"] = name
            return "/opt/kitty" if name == "/opt/kitty" else None

        def popen(args, **kwargs):
            captured["args"], captured["kwargs"] = args, kwargs
            return Mock()

        with (
            patch.object(tray.sys, "platform", "linux"),
            patch.dict(os.environ, {"TERMINAL": "/opt/kitty"}),
            patch.object(tray.shutil, "which", side_effect=which),
            patch.object(tray.subprocess, "Popen", side_effect=popen) as launch,
            patch.object(tray.sys, "executable", "/py"),
            patch.object(tray.sys, "argv", ["/entry.py"]),
        ):
            tray._open_login("claude", "work")
        launch.assert_called_once()
        self.assertEqual(captured["which"], "/opt/kitty")
        args = captured["args"]
        self.assertEqual(args[:3], ["/opt/kitty", "-e", "sh"])
        self.assertEqual(args[3], "-c")
        script = args[4]
        expected_command = shlex.join(["/py", "/entry.py", "claude", "login", "work"])
        self.assertTrue(script.startswith(expected_command + "; status=$?"))
        self.assertIn("Press Enter to close...", script)
        self.assertIn("read _; exit $status", script)
        kwargs = captured["kwargs"]
        self.assertEqual(kwargs["stdin"], subprocess.DEVNULL)
        self.assertEqual(kwargs["stdout"], subprocess.DEVNULL)
        self.assertEqual(kwargs["stderr"], subprocess.DEVNULL)
        self.assertTrue(kwargs["start_new_session"])

    def test_open_linux_login_falls_back_past_missing_and_unlaunchable_terminals(self):
        available = {
            "gnome-terminal": "/usr/bin/gnome-terminal",
            "konsole": "/usr/bin/konsole",
        }
        calls = []

        def popen(args, **kwargs):
            calls.append(args)
            if args[0] == "/usr/bin/gnome-terminal":
                raise OSError("display refused")
            return Mock()

        with (
            patch.dict(os.environ, clear=True),
            patch.object(tray.shutil, "which", side_effect=available.get),
            patch.object(tray.subprocess, "Popen", side_effect=popen),
            patch.object(tray.sys, "executable", "/py"),
            patch.object(tray.sys, "argv", ["/entry.py"]),
        ):
            tray._open_linux_login(
                ["/py", "/entry.py", "agy", "login", "work"], "display"
            )
        self.assertEqual(
            [call[0] for call in calls], ["/usr/bin/gnome-terminal", "/usr/bin/konsole"]
        )
        self.assertEqual(calls[0][1], "--")
        self.assertEqual(calls[1][1], "-e")

    def test_open_linux_login_reports_when_no_terminal_exists(self):
        with (
            patch.dict(os.environ, clear=True),
            patch.object(tray.shutil, "which", return_value=None) as which,
            patch.object(tray.subprocess, "Popen") as popen,
            patch.object(tray.sys, "platform", "linux"),
            patch.object(tray.sys, "executable", "/py"),
            patch.object(tray.sys, "argv", ["/entry.py"]),
            self.assertRaisesRegex(
                ValueError,
                "No terminal found. Run: switch_it claude login work in a terminal.",
            ),
        ):
            tray._open_login("claude", "work")
        self.assertEqual(which.call_count, len(tray.LINUX_TERMINALS))
        popen.assert_not_called()


class WindowsLaunchTests(unittest.TestCase):
    def test_open_windows_login_starts_new_console_and_reports_failure(self):
        entry = "/entry/switch_it.pyz"
        with (
            patch.object(tray.sys, "platform", "win32"),
            patch.object(tray.sys, "executable", "C:/Python/python.exe"),
            patch.object(tray.sys, "argv", [entry]),
            patch.object(tray.subprocess, "Popen") as popen,
        ):
            tray._open_login("agy", "work")
        popen.assert_called_once_with(
            [
                "C:/Python/python.exe",
                entry,
                "agy",
                "login",
                "work",
            ],
            creationflags=tray.CREATE_NEW_CONSOLE,
        )
        with (
            patch.object(tray.sys, "platform", "win32"),
            patch.object(tray.subprocess, "Popen", side_effect=OSError("no shell")),
            self.assertRaisesRegex(ValueError, "Could not open a terminal"),
        ):
            tray._open_login("agy", "work")


class TraySignInTests(unittest.TestCase):
    def make_app(self):
        app = object.__new__(tray.TrayApp)
        app.status_text_supported = False
        app.data = {
            provider: {
                "accounts": [
                    {
                        "name": "work",
                        "email": "work@example.test",
                        "selected": True,
                    }
                ],
                "current": "work@example.test",
                "error": None,
                "usage": {
                    "buckets": [],
                    "error": "Claude profile 'work' needs sign-in.",
                },
            }
            for provider in ("codex", "claude", "agy")
        }
        app.message = "Ready"
        app.busy = False
        app.alarms = tray.AlarmStore(Path(os.devnull))

        class FakeMenu:
            SEPARATOR = object()

            def __init__(self, *items):
                self.items = items

        app.api = SimpleNamespace(
            MenuItem=lambda text, action=None, **options: SimpleNamespace(
                text=text, action=action, options=options
            ),
            Menu=FakeMenu,
        )
        app.icon = SimpleNamespace(menu=None, notify=Mock(), update_menu=Mock())
        return app

    def test_sign_in_launches_profile_and_clears_previous_error(self):
        app = self.make_app()
        app.message = "Earlier failure"
        with patch.object(tray, "_open_login") as open_login:
            app.sign_in("claude", "work")
        open_login.assert_called_once_with("claude", "work")
        self.assertEqual(app.message, "Ready")
        self.assertIsNotNone(app.icon.menu)
        app.icon.update_menu.assert_called_once_with()

    def test_sign_in_failure_is_shown_in_menu_without_rebuilding_snapshot(self):
        for error in (ValueError("No terminal found."), OSError("open failed")):
            with self.subTest(error=type(error).__name__):
                app = self.make_app()
                with patch.object(tray, "_open_login", side_effect=error):
                    app.sign_in("claude", "work")
                self.assertEqual(app.message, str(error))
                app.icon.notify.assert_called_once_with(
                    str(error), "Could not open sign-in"
                )
                app.icon.update_menu.assert_called_once_with()
                texts = [
                    item.text for item in app.icon.menu.items if hasattr(item, "text")
                ]
                self.assertIn(str(error), texts)
