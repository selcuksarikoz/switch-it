"""Tray backend tests use isolated files and fake app-server responses only."""

import json
import os
from pathlib import Path
import plistlib
import subprocess
import sys
import tempfile
import textwrap
import unittest
from unittest.mock import patch
import zipfile

from switch_it_lib import claude, codex, desktop, usage
from switch_it_lib.bundle import build_app
from test_switch_it import auth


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
        for module, attribute, value in (
            (codex, "HOME", self.home), (codex, "STORE", self.store),
            (codex, "AUTH", self.home / "auth.json"), (claude, "CLAUDE_STORE", self.claude),
        ):
            change = patch.object(module, attribute, value)
            change.start()
            self.addCleanup(change.stop)
        self.work = auth("work", "private-access-token")
        codex.AUTH.write_text(json.dumps(self.work))
        (self.store / "work.json").write_text(json.dumps(self.work))
        (self.claude / "personal").mkdir()
        (self.claude / "personal/.switch-it.json").write_text('{"email":"personal@example.test"}')
        (self.claude / "selected.json").write_text('{"name":"personal"}')

    def test_snapshot_is_local_read_only_and_contains_no_credentials(self):
        before = {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()}
        with patch.object(desktop, "codex_limits") as request:
            result = desktop.snapshot()
        request.assert_not_called()
        self.assertTrue(result["codex"]["accounts"][0]["selected"])
        self.assertTrue(result["claude"]["accounts"][0]["selected"])
        encoded = json.dumps(result)
        for secret in ("private-access-token", "refresh_token", "id_token", "OPENAI_API_KEY"):
            self.assertNotIn(secret, encoded)
        after = {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()}
        self.assertEqual(before, after)

    def test_account_changed_during_usage_drops_outgoing_limits(self):
        def limits():
            codex.AUTH.write_text(json.dumps(auth("other", "another-private-token")))
            return [{"name": "old account's quota"}]
        with patch.object(desktop, "codex_limits", side_effect=limits):
            result = desktop.snapshot(True)
        self.assertEqual(result["codex"]["usage"]["buckets"], [])
        self.assertIn("changed", result["codex"]["usage"]["error"])
        self.assertFalse(any(row["selected"] for row in result["codex"]["accounts"]))

    def test_usage_error_is_redacted_and_accounts_stay_available(self):
        with patch.object(desktop, "codex_limits", side_effect=ValueError("private-access-token")):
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
        with patch.object(codex, "current_auth", side_effect=PermissionError("private path")):
            result = desktop.snapshot(True)
        self.assertIsNone(result["codex"]["current"])
        self.assertIn("Sign in", result["codex"]["usage"]["error"])
        self.assertNotIn("private path", json.dumps(result))


class UsageTests(unittest.TestCase):
    def test_multi_bucket_limits_keep_actual_windows_and_credit_balance(self):
        result = usage.normalize_limits({"rateLimitsByLimitId": {
            "codex": {"planType": "plus", "primary": {"usedPercent": 23, "windowDurationMins": 300},
                      "secondary": {"usedPercent": 100, "windowDurationMins": 10080},
                      "credits": {"balance": "12.5"}},
            "other": {"primary": {"usedPercent": 125}},
        }})
        self.assertEqual(result[0]["windows"][0]["remaining_percent"], 77)
        self.assertEqual(result[1]["windows"][0]["remaining_percent"], 0)
        lines = desktop.quota_lines({"error": None, "buckets": result})
        self.assertTrue(any("5h: 77% left" in line for line in lines))
        self.assertTrue(any("7d: 0% left" in line for line in lines))
        self.assertIn("Credits: 12.5", lines)

    def test_null_and_invalid_windows_do_not_become_full_quota(self):
        self.assertRaises(ValueError, usage.normalize_limits, {"rateLimits": None})
        result = usage.normalize_limits({"rateLimits": {"primary": {"usedPercent": float("nan")},
                                                        "secondary": None}})
        self.assertEqual(result[0]["windows"], [])
        self.assertEqual(desktop.quota_lines({"error": None, "buckets": result}),
                         ["No usage windows returned for this account."])

    @unittest.skipIf(os.name == "nt", "Fake executable uses a POSIX shebang")
    def test_app_server_initialization_notifications_and_cleanup(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            executable = root / "codex"
            executable.write_text("#!" + sys.executable + "\n" + textwrap.dedent('''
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
            '''))
            executable.chmod(0o755)
            with patch.dict(os.environ, {"PATH": str(root) + os.pathsep + os.environ["PATH"]}):
                result = usage.codex_limits(timeout=3)
            self.assertEqual(result[0]["windows"][0]["remaining_percent"], 58)

    @unittest.skipIf(os.name == "nt", "Fake executable uses a POSIX shebang")
    def test_hung_app_server_times_out_and_is_reaped(self):
        with tempfile.TemporaryDirectory() as temporary:
            executable = Path(temporary) / "codex"
            pid_file = Path(temporary) / "pid"
            executable.write_text("#!" + sys.executable + "\nimport os, time\n"
                                  f"open({str(pid_file)!r}, 'w').write(str(os.getpid()))\n"
                                  "time.sleep(30)\n")
            executable.chmod(0o755)
            with patch.dict(os.environ, {"PATH": temporary + os.pathsep + os.environ["PATH"]}):
                with self.assertRaisesRegex(ValueError, "timed out"):
                    usage.codex_limits(timeout=0.5)
            with self.assertRaises(ProcessLookupError):
                os.kill(int(pid_file.read_text()), 0)


class BundleTests(unittest.TestCase):
    def test_self_contained_bundle_and_rebuild_from_archive(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            entrypoint = Path(__file__).resolve().parents[1] / "switch_it.py"
            destination = build_app(entrypoint, root / "App with spaces.app", "/path with spaces/uv", ())
            contents = destination / "Contents"
            info = plistlib.loads((contents / "Info.plist").read_bytes())
            self.assertTrue(info["LSUIElement"])
            archive = contents / "Resources/switch_it.pyz"
            with zipfile.ZipFile(archive) as bundle:
                self.assertIn("switch_it_lib/tray.py", bundle.namelist())
            result = subprocess.run([sys.executable, str(archive), "tray", "--help"],
                                    capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("--interval", result.stdout)
            self.assertIn("'/path with spaces/uv'", (contents / "MacOS/switch-it").read_text())
            clone = build_app(archive, root / "Clone.app", "/uv", ())
            self.assertEqual((clone / "Contents/Resources/switch_it.pyz").read_bytes(), archive.read_bytes())
            with self.assertRaisesRegex(ValueError, "already exists"):
                build_app(entrypoint, destination, "/uv", ())
