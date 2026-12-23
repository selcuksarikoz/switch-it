"""Tray backend tests use isolated files and fake app-server responses only."""

import json
import os
import plistlib
import subprocess
import sys
import tempfile
import textwrap
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from test_switch_it import agy_auth, auth

from switch_it_lib import agy, claude, codex, desktop, tray, usage
from switch_it_lib.bundle import build_app


class DesktopTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.home = self.root / "codex"
        self.home.mkdir()
        self.store = self.home / "switch-codex"
        self.store.mkdir()
        self.claude = self.root / "claude"
        self.claude.mkdir()
        self.agy = self.root / "agy-store"
        self.agy.mkdir()
        self.agy_token = self.root / "agy-home/antigravity-oauth-token"
        self.agy_token.parent.mkdir()
        for module, attribute, value in (
            (codex, "HOME", self.home),
            (codex, "STORE", self.store),
            (codex, "AUTH", self.home / "auth.json"),
            (claude, "CLAUDE_STORE", self.claude),
            (agy, "STORE", self.agy),
            (agy, "TOKEN", self.agy_token),
            (agy, "KEYCHAIN_SUPPORTED", False),
        ):
            change = patch.object(module, attribute, value)
            change.start()
            self.addCleanup(change.stop)
        self.work = auth("work", "private-access-token")
        codex.AUTH.write_text(json.dumps(self.work))
        (self.store / "work.json").write_text(json.dumps(self.work))
        (self.claude / "personal").mkdir()
        (self.claude / "personal/.switch-it.json").write_text(
            '{"email":"personal@example.test"}'
        )
        (self.claude / "selected.json").write_text('{"name":"personal"}')
        request = patch.object(
            desktop,
            "claude_limits",
            side_effect=desktop.UsageUnavailable("Fake Claude quota unavailable"),
        )
        request.start()
        self.addCleanup(request.stop)
        request = patch.object(
            desktop,
            "agy_limits",
            side_effect=desktop.AgyUsageUnavailable(
                "Fake Antigravity quota unavailable"
            ),
        )
        request.start()
        self.addCleanup(request.stop)
        self.agy_work = agy_auth("work@example.test", "agy-private-token")
        self.agy_token.write_text(json.dumps(self.agy_work))
        (self.agy / "work.json").write_text(json.dumps(self.agy_work))

    def test_snapshot_is_local_read_only_and_contains_no_credentials(self):
        before = {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()}
        with patch.object(desktop, "codex_limits") as request:
            result = desktop.snapshot()
        request.assert_not_called()
        self.assertTrue(result["codex"]["accounts"][0]["selected"])
        self.assertTrue(result["claude"]["accounts"][0]["selected"])
        self.assertTrue(result["agy"]["accounts"][0]["selected"])
        encoded = json.dumps(result)
        for secret in (
            "private-access-token",
            "refresh_token",
            "id_token",
            "OPENAI_API_KEY",
            "agy-private-token",
            "fake-refresh",
        ):
            self.assertNotIn(secret, encoded)
        after = {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()}
        self.assertEqual(before, after)

    def test_agy_keychain_value_roundtrip_and_redaction(self):
        data = agy_auth("Work@Example.test", "agy-private-token")
        encoded = agy.encode_keychain_value(data)
        self.assertTrue(encoded.startswith("go-keyring-base64:"))
        self.assertEqual(agy.decode_keychain_value(encoded), data)
        self.assertEqual(agy.identity(data), ("email", "work@example.test"))
        self.assertEqual(agy.label(data), "Work@Example.test")
        self.assertNotIn("agy-private-token", agy.label(data))
        with self.assertRaises(ValueError):
            agy.decode_keychain_value("go-keyring-base64:not-base64!")
        with self.assertRaises(ValueError):
            agy.parse_token('{"token":{}}')
        with self.assertRaises(ValueError):
            agy.decode_keychain_value(
                agy_auth("x@example.test", "t")["token"]["access_token"]
            )

    def test_account_changed_during_usage_drops_outgoing_limits(self):
        def limits():
            codex.AUTH.write_text(json.dumps(auth("other", "another-private-token")))
            return [{"name": "old account's quota"}]

        with patch.object(desktop, "codex_limits", side_effect=limits):
            result = desktop.snapshot(True)
        self.assertEqual(result["codex"]["usage"]["buckets"], [])
        self.assertIn("changed", result["codex"]["usage"]["error"])
        self.assertFalse(any(row["selected"] for row in result["codex"]["accounts"]))

    def test_claude_usage_refresh_and_profile_change_discard_outgoing_quota(self):
        buckets = [
            {"name": "Claude session", "plan": None, "credits": None, "windows": []}
        ]
        with (
            patch.object(desktop, "codex_limits", return_value=[]),
            patch.object(desktop, "claude_limits", return_value=buckets) as request,
        ):
            result = desktop.snapshot(True)
        request.assert_called_once_with((self.claude / "personal").resolve())
        self.assertEqual(result["claude"]["usage"]["buckets"], buckets)

        def change_profile(directory):
            (self.claude / "selected.json").unlink()
            return buckets

        with (
            patch.object(desktop, "codex_limits", return_value=[]),
            patch.object(desktop, "claude_limits", side_effect=change_profile),
        ):
            result = desktop.snapshot(True)
        self.assertEqual(result["claude"]["usage"]["buckets"], [])
        self.assertIn("changed", result["claude"]["usage"]["error"])
        self.assertFalse(any(row["selected"] for row in result["claude"]["accounts"]))

    def test_antigravity_quota_cannot_cross_accounts_during_refresh(self):
        original = {"access_token": "private-token", "email": "one@example.test"}
        other = {"access_token": "other-private-token", "email": "two@example.test"}
        with (
            patch.object(desktop, "codex_limits", return_value=[]),
            patch.object(
                desktop, "agy_limits", return_value=[{"name": "outgoing quota"}]
            ),
            patch.object(
                desktop, "_agy_current_auth", side_effect=[original, other, other]
            ),
        ):
            data = desktop.snapshot(True)
        self.assertEqual(data["agy"]["usage"]["buckets"], [])
        self.assertIn("changed", data["agy"]["usage"]["error"])
        self.assertNotIn("private-token", json.dumps(data))

    def test_usage_error_is_redacted_and_accounts_stay_available(self):
        with patch.object(
            desktop, "codex_limits", side_effect=ValueError("private-access-token")
        ):
            result = desktop.snapshot(True)
        self.assertTrue(result["codex"]["accounts"])
        self.assertNotIn("private-access-token", json.dumps(result))
        self.assertTrue(result["codex"]["usage"]["error"])

    def test_keyring_config_prevents_usage_from_reading_other_credential_store(self):
        (self.home / "config.toml").write_text('cli_auth_credentials_store = "keyring"')
        with patch.object(desktop, "codex_limits") as request:
            result = desktop.snapshot(True)
        request.assert_not_called()
        self.assertTrue(result["codex"]["usage"]["error"])

    def test_api_key_login_does_not_query_subscription_limits(self):
        codex.AUTH.write_text('{"OPENAI_API_KEY":"private-key"}')
        with patch.object(desktop, "codex_limits") as request:
            result = desktop.snapshot(True)
        request.assert_not_called()
        self.assertIn("API-key", result["codex"]["usage"]["error"])

    def test_damaged_claude_profile_does_not_hide_healthy_accounts(self):
        (self.claude / "broken").mkdir()
        (self.claude / "broken/.switch-it.json").write_text("not JSON")
        self.assertEqual([row.name for row in claude.account_rows()], ["personal"])

    def test_unreadable_auth_does_not_crash_snapshot(self):
        with patch.object(
            codex, "current_auth", side_effect=PermissionError("private path")
        ):
            result = desktop.snapshot(True)
        self.assertIsNone(result["codex"]["current"])
        self.assertIn("Sign in", result["codex"]["usage"]["error"])
        self.assertNotIn("private path", json.dumps(result))

    def test_damaged_agy_profile_and_credentials_do_not_crash_snapshot(self):
        (self.agy / "broken.json").write_text("{not json")
        self.assertEqual([row.name for row in agy.account_rows()], ["work"])
        self.agy_token.write_text("{not json")
        result = desktop.snapshot()
        self.assertEqual(result["agy"]["accounts"][0]["name"], "work")
        self.assertFalse(result["agy"]["accounts"][0]["selected"])
        self.assertIsNone(result["agy"]["current"])

    @unittest.skipIf(os.name == "nt", "Fake security uses a POSIX shebang")
    def test_agy_keychain_read_and_write_use_security_without_argv_secret(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            bin_dir = root / "bin"
            bin_dir.mkdir()
            state = root / "secret"
            argv_log = root / "argv"
            security = bin_dir / "security"
            security.write_text(
                "#!"
                + sys.executable
                + "\n"
                + textwrap.dedent("""
                import os, pathlib, sys
                state = pathlib.Path(os.environ['TEST_SECURITY_STORE'])
                argv = pathlib.Path(os.environ['TEST_SECURITY_ARGV'])
                with argv.open('a') as stream:
                    stream.write('\\n'.join(sys.argv[1:]) + '\\n---\\n')
                if sys.argv[1] == 'find-generic-password':
                    if not state.exists():
                        print('security: SecKeychainSearchCopyNext: The specified item could not be found.', file=sys.stderr)
                        sys.exit(44)
                    print(state.read_text())
                elif sys.argv[1] == 'add-generic-password':
                    lines = sys.stdin.read().splitlines()
                    assert len(lines) == 2 and lines[0] == lines[1]
                    state.write_text(lines[0])
                else:
                    sys.exit(2)
            """)
            )
            security.chmod(0o755)
            token = root / "token"
            with (
                patch.dict(
                    os.environ,
                    {
                        "PATH": str(bin_dir) + os.pathsep + os.environ["PATH"],
                        "AGY_CLI_FORCE_FILE_TOKEN_STORAGE": "",
                        "TEST_SECURITY_STORE": str(state),
                        "TEST_SECURITY_ARGV": str(argv_log),
                    },
                ),
                patch.object(agy, "KEYCHAIN_SUPPORTED", True),
                patch.object(agy, "TOKEN", token),
                patch.object(agy, "STORE", self.agy),
            ):
                self.assertIsNone(agy.current_auth())
                data = agy_auth("keychain@example.test", "keychain-private-token")
                agy.write_current(data)
                self.assertEqual(agy.current_auth(), data)
                arguments = argv_log.read_text()
                self.assertIn("-s\ngemini", arguments)
                self.assertIn("-a\nantigravity", arguments)
                self.assertNotIn("keychain-private-token", arguments)
                self.assertNotIn("go-keyring-base64", arguments)
                self.assertIn("go-keyring-base64:", state.read_text())
                # When Keychain has no item, Antigravity can read its token file.
                state.unlink()
                with patch.object(agy, "KEYCHAIN_SUPPORTED", False):
                    agy.write_current(data)
                self.assertEqual(agy.current_auth(), data)
                updated = agy_auth("file@example.test", "file-private-token")
                with patch.dict(os.environ, {"AGY_CLI_FORCE_FILE_TOKEN_STORAGE": "0"}):
                    agy.write_current(updated)
                    self.assertFalse(state.exists())
                    self.assertEqual(agy.current_auth(), updated)

    def test_tray_menu_labels_antigravity_and_switches_it(self):
        import queue
        import threading
        from types import SimpleNamespace

        class Item:
            def __init__(self, text, action=None, **kwargs):
                self.text, self.action, self.kwargs = text, action, kwargs

        class Menu:
            SEPARATOR = object()

            def __call__(self, *entries):
                return list(entries)

        app = object.__new__(tray.TrayApp)
        app.api = SimpleNamespace(MenuItem=Item, Menu=Menu())
        app.interval = 1
        app.busy = False
        app.message = "Ready"
        app.stopping = threading.Event()
        app.commands = queue.Queue()
        from switch_it_lib.alarms import AlarmStore

        app.alarms = AlarmStore(Path(os.devnull))
        app.status_text_supported = False
        app.data = {
            "codex": {
                "accounts": [],
                "current": None,
                "error": None,
                "usage": {"buckets": [], "error": "None"},
            },
            "claude": {
                "accounts": [],
                "error": None,
                "usage": {"buckets": [], "error": "None"},
            },
            "agy": {
                "accounts": [
                    {"name": "work", "email": "work@example.test", "selected": True}
                ],
                "current": "work@example.test",
                "error": None,
                "usage": {
                    "buckets": [],
                    "error": "Antigravity usage is not fetched by switch-it.",
                },
            },
            "updated_at": "2026-01-01T12:34:56+00:00",
        }
        texts = [entry.text for entry in app.menu() if isinstance(entry, Item)]
        self.assertIn("Antigravity · work", texts)
        provider = next(
            entry
            for entry in app.menu()
            if isinstance(entry, Item) and entry.text == "Antigravity · work"
        )
        self.assertIn(
            "work · work@example.test",
            [entry.text for entry in provider.action if isinstance(entry, Item)],
        )
        self.assertNotIn("Agy", texts)
        app.commands.put(("agy", "work"))
        app.commands.put(None)
        published = {}
        app.publish = lambda data, message, notification=None: published.update(
            data=data, message=message, notification=notification
        )
        with (
            patch.object(tray.agy, "run", return_value=0) as switch,
            patch.object(tray, "snapshot", return_value=app.data),
        ):
            app.work()
        switch.assert_called_once_with(["use", "work", "--no-start"])
        self.assertEqual(published["message"], "Selected Antigravity: work")


class UsageTests(unittest.TestCase):
    def test_multi_bucket_limits_keep_actual_windows_and_credit_balance(self):
        result = usage.normalize_limits(
            {
                "rateLimitsByLimitId": {
                    "codex": {
                        "planType": "plus",
                        "primary": {"usedPercent": 23, "windowDurationMins": 300},
                        "secondary": {"usedPercent": 100, "windowDurationMins": 10080},
                        "credits": {"balance": "12.5"},
                    },
                    "other": {"primary": {"usedPercent": 125}},
                }
            }
        )
        self.assertEqual(result[0]["windows"][0]["remaining_percent"], 77)
        self.assertEqual(result[1]["windows"][0]["remaining_percent"], 0)
        lines = desktop.quota_lines({"error": None, "buckets": result})
        self.assertTrue(any("5h: 77% left" in line for line in lines))
        self.assertTrue(any("7d: 0% left" in line for line in lines))
        self.assertIn("Credits: 12.5", lines)

    def test_null_and_invalid_windows_do_not_become_full_quota(self):
        self.assertRaises(ValueError, usage.normalize_limits, {"rateLimits": None})
        result = usage.normalize_limits(
            {
                "rateLimits": {
                    "primary": {"usedPercent": float("nan")},
                    "secondary": None,
                }
            }
        )
        self.assertEqual(result[0]["windows"], [])
        self.assertEqual(
            desktop.quota_lines({"error": None, "buckets": result}),
            ["No usage windows returned for this account."],
        )

    @unittest.skipIf(os.name == "nt", "Fake executable uses a POSIX shebang")
    def test_app_server_initialization_notifications_and_cleanup(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            executable = root / "codex"
            executable.write_text(
                "#!"
                + sys.executable
                + "\n"
                + textwrap.dedent("""
                import json, sys
                initialized = False
                for line in sys.stdin:
                    message = json.loads(line)
                    method = message['method']
                    if method == 'initialize':
                        assert message['params']['clientInfo']['name'] == 'switch_it_tray'
                        print(json.dumps({'id': message['id'], 'result': {}}), flush=True)
                    elif method == 'initialized':
                        initialized = True
                    elif method == 'account/rateLimits/read':
                        assert initialized
                        print(json.dumps({'method': 'account/updated', 'params': {}}), flush=True)
                        print(json.dumps({'id': message['id'], 'result': {
                            'rateLimits': {'primary': {'usedPercent': 42, 'windowDurationMins': 300}}
                        }}), flush=True)
                    else:
                        sys.exit(3)
            """)
            )
            executable.chmod(0o755)
            with patch.dict(
                os.environ, {"PATH": str(root) + os.pathsep + os.environ["PATH"]}
            ):
                result = usage.codex_limits(timeout=3)
            self.assertEqual(result[0]["windows"][0]["remaining_percent"], 58)

    @unittest.skipIf(os.name == "nt", "Fake executable uses a POSIX shebang")
    def test_hung_app_server_times_out_and_is_reaped(self):
        with tempfile.TemporaryDirectory() as temporary:
            executable = Path(temporary) / "codex"
            pid_file = Path(temporary) / "pid"
            executable.write_text(
                "#!" + sys.executable + "\nimport os, time\n"
                f"open({str(pid_file)!r}, 'w').write(str(os.getpid()))\n"
                "time.sleep(30)\n"
            )
            executable.chmod(0o755)
            with (
                patch.dict(
                    os.environ, {"PATH": temporary + os.pathsep + os.environ["PATH"]}
                ),
                self.assertRaisesRegex(ValueError, "timed out"),
            ):
                usage.codex_limits(timeout=0.5)
            with self.assertRaises(ProcessLookupError):
                os.kill(int(pid_file.read_text()), 0)


class BundleTests(unittest.TestCase):
    def test_self_contained_bundle_and_rebuild_from_archive(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            entrypoint = Path(__file__).resolve().parents[1] / "switch_it.py"
            destination = build_app(
                entrypoint, root / "App with spaces.app", "/path with spaces/uv", ()
            )
            contents = destination / "Contents"
            info = plistlib.loads((contents / "Info.plist").read_bytes())
            self.assertTrue(info["LSUIElement"])
            self.assertEqual(info["CFBundleIconFile"], "switch-it.icns")
            self.assertTrue(
                (contents / "Resources/switch-it.icns").read_bytes().startswith(b"icns")
            )
            archive = contents / "Resources/switch_it.pyz"
            with zipfile.ZipFile(archive) as bundle:
                self.assertIn("switch_it_lib/tray.py", bundle.namelist())
            result = subprocess.run(
                [sys.executable, str(archive), "tray", "--help"],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("--interval", result.stdout)
            self.assertIn(
                "'/path with spaces/uv'", (contents / "MacOS/switch-it").read_text()
            )
            clone = build_app(archive, root / "Clone.app", "/uv", ())
            self.assertEqual(
                (clone / "Contents/Resources/switch_it.pyz").read_bytes(),
                archive.read_bytes(),
            )
            with self.assertRaisesRegex(ValueError, "already exists"):
                build_app(entrypoint, destination, "/uv", ())
