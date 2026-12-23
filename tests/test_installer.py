"""Install into temporary homes; never download packages or start provider apps."""

import contextlib
import io
import json
import os
import plistlib
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import Mock, patch

from switch_it_lib import common, installer
from switch_it_lib.bundle import build_app

ROOT = Path(__file__).resolve().parents[1]


class InstallerTests(unittest.TestCase):
    _real_launch = staticmethod(installer.launch_app)

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.home = self.root / "home with spaces"
        self.home.mkdir()
        self.data = self.home / "custom data"
        self.source = self.root / "source with spaces"
        self.source.mkdir()
        for name in ("switch_it.py", "install.py", "install.sh", "install.ps1"):
            shutil.copyfile(ROOT / name, self.source / name)
        shutil.copytree(
            ROOT / "switch_it_lib",
            self.source / "switch_it_lib",
            ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
        )
        self.tools = self.root / "tools & $cash 'quoted'"
        self.tools.mkdir()
        self.uv = self.tools / "uv"
        self.uv.write_text(
            "#!" + sys.executable + "\n" + "import json, os, sys\n"
            "from pathlib import Path\n"
            'record = os.environ.get("SWITCH_IT_TEST_RECORD")\n'
            "if record:\n"
            "    Path(record).write_text(json.dumps(sys.argv[1:]))\n"
            "else:\n"
            '    args = sys.argv[sys.argv.index("python") + 1:]\n'
            "    os.execv(sys.executable, [sys.executable, *args])\n"
        )
        self.uv.chmod(0o755)
        change = patch.dict(
            os.environ,
            {
                "HOME": str(self.home),
                "XDG_DATA_HOME": str(self.data),
                "LOCALAPPDATA": str(self.home / "Local"),
                "APPDATA": str(self.home / "Roaming"),
                "PATH": str(self.tools) + os.pathsep + os.environ.get("PATH", ""),
            },
        )
        change.start()
        self.addCleanup(change.stop)
        home = patch.object(Path, "home", return_value=self.home)
        home.start()
        self.addCleanup(home.stop)
        # Never stop the developer's real tray app or open the test build.
        self.close = Mock()
        self.launch = Mock(return_value=True)
        for change in (
            patch.object(installer, "close_tray_processes", self.close),
            patch.object(installer, "launch_app", self.launch),
        ):
            change.start()
            self.addCleanup(change.stop)
        output = contextlib.redirect_stdout(io.StringIO())
        output.__enter__()
        self.addCleanup(output.__exit__, None, None, None)

    def install(self, mode, system="linux"):
        return installer.install(self.source, str(self.uv), mode, system=system)

    @unittest.skipIf(os.name == "nt", "Runs a POSIX launcher")
    def test_cli_is_runnable_and_does_not_create_app_or_change_accounts(self):
        auth = self.home / ".codex/auth.json"
        auth.parent.mkdir()
        auth.write_text("fake credential sentinel")
        result = self.install("cli")
        self.assertEqual(set(result), {"cli"})
        self.assertFalse((self.home / "Applications").exists())
        self.assertFalse((self.data / "applications").exists())
        process = subprocess.run(
            [str(result["cli"]), "status", "--help"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(process.returncode, 0, process.stderr)
        self.assertIn("--usage", process.stdout)
        self.assertEqual(auth.read_text(), "fake credential sentinel")

    def test_macos_app_only_and_update_replace_the_complete_bundle(self):
        result = self.install("app", "darwin")
        self.assertEqual(set(result), {"app"})
        self.assertFalse((self.home / ".local/bin/switch_it").exists())
        archive = result["app"] / "Contents/Resources/switch_it.pyz"
        before = archive.read_bytes()
        (self.source / "switch_it_lib/__init__.py").write_text("# New build\n")
        self.install("app", "darwin")
        self.assertNotEqual(before, archive.read_bytes())
        with zipfile.ZipFile(archive) as built:
            self.assertEqual(built.read("switch_it_lib/__init__.py"), b"# New build\n")
        self.assertEqual(list(result["app"].parent.glob(".switch-it-*")), [])
        info = plistlib.loads((result["app"] / "Contents/Info.plist").read_bytes())
        self.assertTrue(info["LSUIElement"])

    @unittest.skipIf(os.name == "nt", "Runs a POSIX launcher")
    def test_linux_app_menu_and_runner_preserve_literal_arguments(self):
        result = self.install("app")
        self.assertFalse((self.home / ".local/bin/switch_it").exists())
        desktop = result["app"].read_text()
        self.assertIn("Terminal=false", desktop)
        self.assertIn('Exec="', desktop)
        self.assertTrue(
            (self.data / "icons/hicolor/1024x1024/apps/switch-it.png").exists()
        )
        record = self.root / "arguments"
        subprocess.run(
            [str(self.data / "switch-it/bin/switch-it-tray")],
            env={**os.environ, "SWITCH_IT_TEST_RECORD": str(record)},
            check=True,
        )
        arguments = json.loads(record.read_text())
        self.assertEqual(
            arguments[-2:], [str(self.data / "switch-it/bin/switch_it.pyz"), "tray"]
        )
        self.assertIn("pystray==0.19.5", arguments)

    def test_app_install_closes_old_app_first_then_starts_new_one(self):
        installed = self.data / "switch-it/bin/switch_it.pyz"
        self.close.side_effect = lambda: self.assertFalse(installed.exists())
        for system, mode in (("linux", "app"), ("darwin", "app"), ("linux", "both")):
            with self.subTest(system=system, mode=mode):
                self.close.reset_mock()
                self.launch.reset_mock()
                result = self.install(mode, system)
                self.close.assert_called_once_with()
                self.launch.assert_called_once()
                launched = self.launch.call_args.args
                self.assertEqual(launched[:2], (system, result["app"]))
                if system == "linux":
                    self.assertEqual(
                        launched[2], installed.parent / "switch-it-tray"
                    )
                installed.unlink(missing_ok=True)

    def test_cli_install_leaves_the_app_alone(self):
        self.install("cli")
        self.close.assert_not_called()
        self.launch.assert_not_called()

    def test_failed_start_points_to_the_app_menu(self):
        self.launch.return_value = False
        with contextlib.redirect_stdout(io.StringIO()) as output:
            self.install("app", "darwin")
        self.assertIn("Could not start Switch-it. Open it from Finder.", output.getvalue())

    def test_launch_app_uses_each_platform_opener(self):
        app, runner = self.root / "Switch-it.app", self.root / "switch-it-tray"
        real = InstallerTests._real_launch
        with patch.object(installer.subprocess, "run") as run:
            run.return_value.returncode = 0
            self.assertTrue(real("darwin", app, runner))
        self.assertEqual(run.call_args.args[0], ["/usr/bin/open", str(app)])
        with patch.object(installer.subprocess, "Popen") as popen:
            self.assertTrue(real("linux", self.root / "x.desktop", runner))
        self.assertEqual(popen.call_args.args[0], [str(runner)])
        self.assertTrue(popen.call_args.kwargs["start_new_session"])
        with patch.object(installer.subprocess, "Popen", side_effect=OSError):
            self.assertFalse(real("linux", self.root / "x.desktop", runner))
        with patch.object(installer.os, "startfile", create=True) as startfile:
            self.assertTrue(real("win32", self.root / "Switch-it.lnk", runner))
        startfile.assert_called_once_with(str(self.root / "Switch-it.lnk"))

    def test_close_tray_processes_stops_only_the_tray_and_not_itself(self):
        entries = [
            (10, 1, "/bin/uv run --no-project python /a/Switch-it.app/Contents/Resources/switch_it.pyz tray"),
            (11, 10, "/usr/bin/python3 /a/Switch-it.app/Contents/Resources/switch_it.pyz tray"),
            (12, 1, "/usr/bin/python3 /a/switch_it.pyz status --usage"),
            (13, 1, "/usr/local/bin/claude"),
            (os.getpid(), 1, "python switch_it.py tray"),
        ]
        with (
            patch.object(common, "_process_entries", return_value=entries),
            patch.object(common, "_close_posix") as close_posix,
            patch.object(common, "_close_windows") as close_windows,
            patch.object(common, "IS_WINDOWS", False),
        ):
            common.close_tray_processes()
        close_windows.assert_not_called()
        self.assertEqual(
            [pid for pid, _ in close_posix.call_args.args[0]], [10, 11]
        )
        with (
            patch.object(common, "_process_entries", return_value=entries[2:4]),
            patch.object(common, "_close_posix") as close_posix,
        ):
            common.close_tray_processes()
        close_posix.assert_not_called()

    def test_both_installs_both_and_can_be_repeated(self):
        first = self.install("both")
        second = self.install("both")
        self.assertEqual(first, second)
        self.assertEqual(set(second), {"cli", "app"})
        self.assertTrue(all(path.is_file() for path in second.values()))

    def test_windows_uses_cmd_launcher_and_dispatches_app(self):
        shortcut = self.home / "Roaming/Switch-it.lnk"
        with patch.object(installer, "windows_app", return_value=shortcut) as app:
            result = self.install("both", "win32")
        self.assertEqual(result["app"], shortcut)
        app.assert_called_once()
        content = result["cli"].read_bytes()
        self.assertIn(b"@echo off\r\n", content)
        self.assertIn(b'">=3.11"', content)
        self.assertIn(b" %*\r\n", content)
        self.assertEqual(result["cli"].parent, self.data / "switch-it/bin")

    def test_windows_prefers_existing_local_bin_on_path(self):
        local_bin = self.home / "Local/bin"
        with patch.dict(os.environ, {"PATH": str(local_bin) + ";C:\\Windows"}):
            result = self.install("cli", "win32")
        self.assertEqual(result["cli"].parent, local_bin)

    def test_windows_shortcut_targets_hidden_powershell_with_literal_arguments(self):
        observed = {}

        def powershell(command, **kwargs):
            observed.update(kwargs["env"])
            Path(kwargs["env"]["SWITCH_IT_LINK_PATH"]).write_bytes(b"fake shortcut")
            return subprocess.CompletedProcess(command, 0)

        with (
            patch.object(
                installer.shutil, "which", return_value="C:\\Windows\\powershell.exe"
            ),
            patch.object(installer.subprocess, "run", side_effect=powershell),
        ):
            result = installer.windows_app(
                str(self.uv), self.data / "bin/switch_it.pyz", self.home
            )
        self.assertEqual(result.read_bytes(), b"fake shortcut")
        self.assertEqual(
            result.parent, self.home / "Roaming/Microsoft/Windows/Start Menu/Programs"
        )
        self.assertIn("-WindowStyle Hidden", observed["SWITCH_IT_LINK_ARGS"])
        self.assertIn("''quoted''", observed["SWITCH_IT_LINK_ARGS"])
        self.assertEqual(
            observed["SWITCH_IT_LINK_TARGET"], "C:\\Windows\\powershell.exe"
        )

    def test_app_update_preserves_unrelated_application(self):
        destination = self.home / "Applications/Switch-it.app"
        (destination / "Contents").mkdir(parents=True)
        info = {"CFBundleIdentifier": "someone.else"}
        (destination / "Contents/Info.plist").write_bytes(plistlib.dumps(info))
        with self.assertRaisesRegex(ValueError, "unrelated"):
            self.install("app", "darwin")
        self.assertEqual(
            plistlib.loads((destination / "Contents/Info.plist").read_bytes()), info
        )

    def test_failed_app_publication_rolls_back_old_bundle(self):
        app = self.install("app", "darwin")["app"]
        before = (app / "Contents/Resources/switch_it.pyz").read_bytes()
        rename = os.rename

        def fail_publish(source, destination):
            if (
                Path(source).parent.name.startswith(".switch-it-app-")
                and Path(destination) == app
            ):
                raise OSError("simulated publish failure")
            return rename(source, destination)

        with (
            patch("switch_it_lib.bundle.os.rename", side_effect=fail_publish),
            self.assertRaisesRegex(OSError, "simulated"),
        ):
            self.install("app", "darwin")
        self.assertEqual(
            (app / "Contents/Resources/switch_it.pyz").read_bytes(), before
        )
        self.assertEqual(list(app.parent.glob(".switch-it-previous-*")), [])

    def test_symlink_app_destination_is_not_followed(self):
        if os.name == "nt":
            self.skipTest("Creating symlinks requires extra privileges on Windows")
        target = self.root / "unrelated.app"
        target.mkdir()
        destination = self.root / "Switch-it.app"
        destination.symlink_to(target, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, "symlink"):
            build_app(
                self.source / "switch_it.py",
                destination,
                str(self.uv),
                (),
                replace=True,
            )
        self.assertTrue(destination.is_symlink())
        self.assertTrue(target.exists())

    def test_default_and_interactive_selection(self):
        with (
            patch.object(installer, "install") as perform,
            patch("sys.stdin.isatty", return_value=False),
            patch("builtins.input") as prompt,
        ):
            installer.main([])
            self.assertEqual(perform.call_args.args[2], "cli")
            prompt.assert_not_called()
        with (
            patch.object(installer, "install") as perform,
            patch("sys.stdin.isatty", return_value=True),
            patch("sys.stdout.isatty", return_value=True),
            patch("builtins.input", side_effect=["oops", "BOTH"]),
        ):
            installer.main([])
            self.assertEqual(perform.call_args.args[2], "both")

    @unittest.skipIf(os.name == "nt", "Runs a POSIX shell wrapper")
    def test_shell_wrapper_from_another_directory_and_noninteractive_default(self):
        result = subprocess.run(
            ["sh", str(self.source / "install.sh"), "app"],
            cwd=self.root,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Installed app:", result.stdout)
        self.assertFalse((self.home / ".local/bin/switch_it").exists())
        result = subprocess.run(
            ["sh", str(self.source / "install.sh")],
            cwd=self.root,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Installed CLI:", result.stdout)

    def test_invalid_mode_and_platform_write_nothing(self):
        for mode, system in [("bad", "linux"), ("app", "unknown")]:
            with self.assertRaises(ValueError):
                self.install(mode, system)
        self.assertFalse((self.source / "dist").exists())

    def test_desktop_exec_escapes_percent_and_backslash_per_spec(self):
        self.assertEqual(
            installer.desktop_exec("/tmp/100% folder"), '"/tmp/100%% folder"'
        )
        self.assertEqual(installer.desktop_exec(r"/tmp/a\b"), r'"/tmp/a\\\\b"')
