"""Subprocess tests: all credentials, profiles and CLIs are temporary fakes."""

import base64
import json
import os
import select
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

if os.name != "nt":
    import fcntl
    import pty
    import termios

SCRIPT = Path(__file__).resolve().parents[1] / "switch_it.py"


def auth(user, token):
    claims = (
        base64.urlsafe_b64encode(
            json.dumps({"sub": user, "email": user + "@example.test"}).encode()
        )
        .decode()
        .rstrip("=")
    )
    return {
        "tokens": {
            "id_token": "x." + claims + ".x",
            "access_token": token,
            "refresh_token": "fake",
            "account_id": "workspace",
        }
    }


def agy_auth(address, token):
    return {
        "token": {
            "access_token": token,
            "token_type": "Bearer",
            "refresh_token": "fake-refresh",
            "expiry": "2099-01-01T00:00:00Z",
            "expires_in": 3599,
        },
        "auth_method": "consumer",
        "id_token_email": address,
    }


class AccountTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.home = self.root / "codex-home"
        self.home.mkdir()
        self.user_home = self.root / "user-home"
        self.user_home.mkdir()
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.env = {
            k: v
            for k, v in os.environ.items()
            if not k.startswith(
                ("ANTHROPIC_", "CLAUDE_", "CODEX_", "AGY_", "ANTIGRAVITY_")
            )
        }
        self.env.pop("NO_COLOR", None)
        self.env.update(
            CODEX_HOME=str(self.home),
            HOME=str(self.user_home),
            XDG_DATA_HOME=str(self.root / "data"),
            AGY_CLI_FORCE_FILE_TOKEN_STORAGE="1",
            SWITCH_IT_KEEP_PROCESSES="1",
            PATH=str(self.bin) + os.pathsep + os.environ["PATH"],
        )
        self.work = auth("work", "work-token")
        (self.home / "auth.json").write_text(json.dumps(self.work))
        self.claude_store = self.root / "data/switch-it/claude"
        self.agy_store = self.root / "data/switch-it/agy"
        self.agy_token = (
            self.user_home / ".gemini/antigravity-cli/antigravity-oauth-token"
        )
        self.agy_token.parent.mkdir(parents=True)
        self.agy_work = agy_auth("work@example.test", "work-token")
        self.agy_token.write_text(json.dumps(self.agy_work))
        self.fake(
            "codex",
            """import json, os, pathlib, sys
p = pathlib.Path(os.environ['CODEX_HOME']) / 'auth.json'
if 'login' in sys.argv:
    if os.environ.get('TEST_FAIL'): sys.exit(1)
    p.write_text({!r})
else:
    d = json.loads(p.read_text())
    d['tokens']['access_token'] = 'refreshed'
    p.write_text(json.dumps(d))
""".format(json.dumps(auth("personal", "personal-token"))),
        )
        self.fake(
            "claude",
            """import json, os, pathlib, sys
p = pathlib.Path(os.environ['CLAUDE_CONFIG_DIR'])
a = p / 'fake-login.json'
if sys.argv[1:3] == ['auth', 'login']:
    if os.environ.get('TEST_FAIL'): sys.exit(1)
    a.write_text(json.dumps({'loggedIn': True, 'authMethod': 'claude.ai', 'email': p.name + '@example.test'}))
elif sys.argv[1:3] == ['auth', 'status']:
    print(a.read_text() if a.exists() else '{"loggedIn": false}')
else:
    (p / 'launched').write_text(str(p))
""",
        )
        self.fake(
            "agy",
            """import json, os, pathlib, sys
home = pathlib.Path(os.environ['HOME'])
p = home / '.gemini/antigravity-cli/antigravity-oauth-token'
args = sys.argv[1:]
if args[:1] == ['login']:
    if '--status' in args:
        if p.exists():
            print('Signed in as test@example.test (Google OAuth).')
            sys.exit(0)
        sys.exit(1)
    if os.environ.get('TEST_AGY_ARGS_FILE'):
        pathlib.Path(os.environ['TEST_AGY_ARGS_FILE']).write_text(' '.join(args))
    if os.environ.get('TEST_FAIL'): sys.exit(1)
    email = os.environ.get('TEST_AGY_EMAIL', 'personal@example.test')
    token = os.environ.get('TEST_AGY_TOKEN', 'personal-token')
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({'token': {'access_token': token, 'token_type': 'Bearer',
        'refresh_token': 'fake-refresh', 'expiry': '2099-01-01T00:00:00Z',
        'expires_in': 3599}, 'auth_method': 'consumer', 'id_token_email': email}))
elif args[:1] == ['logout']:
    p.unlink(missing_ok=True)
else:
    p.parent.mkdir(parents=True, exist_ok=True)
    if p.exists():
        d = json.loads(p.read_text())
        d['token']['access_token'] = 'refreshed'
        p.write_text(json.dumps(d))
    (p.parent / 'launched').write_text(json.dumps(args))
""",
        )

    def fake(self, name, body):
        p = self.bin / name
        p.write_text("#!" + sys.executable + "\n" + body)
        p.chmod(0o755)

    def run_cli(self, *args, success=True, extra=None):
        result = subprocess.run(
            [sys.executable, str(SCRIPT), *args],
            env={**self.env, **(extra or {})},
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertEqual(result.returncode == 0, success, result.stdout + result.stderr)
        return result

    def read(self, path):
        return json.loads(path.read_text())

    def test_codex_isolated_add_switch_and_refresh(self):
        self.run_cli("codex", "save", "work")
        self.run_cli("codex", "add", "personal")
        self.assertEqual(self.read(self.home / "auth.json"), self.work)
        self.run_cli("codex", "use", "personal")
        saved = self.read(self.home / "switch-codex/personal.json")
        self.assertEqual(saved["tokens"]["access_token"], "refreshed")
        self.run_cli("codex", "use", "work", "--no-start")
        self.assertEqual(self.read(self.home / "auth.json"), self.work)
        self.assertRegex(
            self.run_cli("codex", "list").stdout,
            r"work +work@example.test +\* Selected",
        )
        self.assertEqual((self.home / "auth.json").stat().st_mode & 0o777, 0o600)
        self.assertEqual((self.home / "switch-codex").stat().st_mode & 0o777, 0o700)

    def test_claude_select_without_starting_cli(self):
        self.run_cli("claude", "add", "work")
        self.run_cli("claude", "use", "work", "--no-start")
        self.assertEqual(
            self.read(self.claude_store / "selected.json"), {"name": "work"}
        )
        self.assertFalse((self.claude_store / "work/launched").exists())

    def test_status_json_reads_accounts_without_exposing_credentials(self):
        self.run_cli("codex", "save", "work")
        self.run_cli("claude", "add", "personal")
        self.run_cli("agy", "save", "work")
        result = self.run_cli("status", "--json")
        data = json.loads(result.stdout)
        self.assertTrue(data["codex"]["accounts"][0]["selected"])
        self.assertEqual(
            data["claude"]["accounts"][0]["email"], "personal@example.test"
        )
        self.assertEqual(data["agy"]["accounts"][0]["email"], "work@example.test")
        self.assertTrue(data["agy"]["accounts"][0]["selected"])
        self.assertNotIn("work-token", result.stdout)
        self.assertNotIn("refresh_token", result.stdout)
        self.assertNotIn("fake-refresh", result.stdout)

    def test_codex_preserves_unregistered_login(self):
        self.run_cli("codex", "add", "personal")
        self.run_cli("codex", "use", "personal", "--no-start")
        self.assertEqual(self.read(self.home / "switch-codex/previous.json"), self.work)
        self.assertNotIn("previous", self.run_cli("codex", "list").stdout)

    def test_codex_reselecting_active_account_does_not_create_previous(self):
        self.run_cli("codex", "save", "work")
        self.run_cli("codex", "add", "personal")
        for name in ("personal", "personal", "work", "work"):
            self.run_cli("codex", "use", name, "--no-start")
        self.assertFalse((self.home / "switch-codex/previous.json").exists())
        self.assertFalse((self.home / "switch-codex/previous-2.json").exists())

    def test_codex_hides_and_prunes_duplicate_previous_snapshots(self):
        self.run_cli("codex", "save", "work")
        self.run_cli("codex", "add", "personal")
        personal = self.read(self.home / "switch-codex/personal.json")
        (self.home / "switch-codex/previous.json").write_text(json.dumps(self.work))
        (self.home / "switch-codex/previous-2.json").write_text(json.dumps(personal))
        listed = self.run_cli("codex", "list").stdout
        self.assertIn("work", listed)
        self.assertIn("personal", listed)
        self.assertNotIn("previous", listed)
        self.run_cli("codex", "use", "work", "--no-start")
        self.assertFalse((self.home / "switch-codex/previous.json").exists())
        self.assertFalse((self.home / "switch-codex/previous-2.json").exists())

    def test_codex_save_replaces_matching_previous_snapshot(self):
        (self.home / "switch-codex").mkdir()
        (self.home / "switch-codex/previous.json").write_text(json.dumps(self.work))
        self.run_cli("codex", "save", "work")
        self.assertEqual(self.read(self.home / "switch-codex/work.json"), self.work)
        self.assertFalse((self.home / "switch-codex/previous.json").exists())

    def test_codex_repeated_switches_keep_only_named_profiles(self):
        self.run_cli("codex", "save", "work")
        self.run_cli("codex", "add", "personal")
        for name in ("personal", "work", "personal", "work"):
            self.run_cli("codex", "use", name)
        saved = sorted(p.name for p in (self.home / "switch-codex").glob("*.json"))
        self.assertEqual(saved, ["personal.json", "work.json"])
        listed = self.run_cli("codex", "list").stdout
        self.assertIn("2 accounts", listed)
        self.assertNotIn("previous", listed)
        self.assertRegex(listed, r"work +work@example.test +\* Selected")

    def test_codex_reselecting_active_account_with_launch_refreshes_without_previous(
        self,
    ):
        self.run_cli("codex", "save", "work")
        self.run_cli("codex", "use", "work")
        self.assertFalse((self.home / "switch-codex/previous.json").exists())
        self.assertEqual(
            self.read(self.home / "switch-codex/work.json")["tokens"]["access_token"],
            "refreshed",
        )
        listed = self.run_cli("codex", "list").stdout
        self.assertIn("1 accounts", listed)
        self.assertRegex(listed, r"work +work@example.test +\* Selected")

    def test_codex_list_is_read_only_and_use_prunes_previous_duplicates(self):
        self.run_cli("codex", "save", "work")
        self.run_cli("codex", "add", "personal")
        (self.home / "switch-codex/previous.json").write_text(json.dumps(self.work))
        (self.home / "switch-codex/previous-2.json").write_text(json.dumps(self.work))
        listed = self.run_cli("codex", "list").stdout
        self.assertIn("2 accounts", listed)
        self.assertNotIn("previous", listed)
        self.assertTrue((self.home / "switch-codex/previous.json").exists())
        self.assertTrue((self.home / "switch-codex/previous-2.json").exists())
        self.run_cli("codex", "use", "personal", "--no-start")
        self.assertFalse((self.home / "switch-codex/previous.json").exists())
        self.assertFalse((self.home / "switch-codex/previous-2.json").exists())

    def test_codex_keeps_single_hidden_snapshot_for_unregistered_login(self):
        self.run_cli("codex", "save", "work")
        stranger = auth("stranger", "stranger-token")
        (self.home / "switch-codex/previous.json").write_text(json.dumps(stranger))
        (self.home / "switch-codex/previous-2.json").write_text(json.dumps(stranger))
        listed = self.run_cli("codex", "list").stdout
        self.assertIn("1 accounts", listed)
        self.assertNotIn("previous", listed)
        self.run_cli("codex", "use", "work", "--no-start")
        self.assertEqual(self.read(self.home / "switch-codex/previous.json"), stranger)
        self.assertFalse((self.home / "switch-codex/previous-2.json").exists())

    def test_codex_add_promotes_matching_previous_snapshot(self):
        (self.home / "switch-codex").mkdir()
        personal = auth("personal", "personal-token")
        (self.home / "switch-codex/previous.json").write_text(json.dumps(personal))
        self.run_cli("codex", "add", "personal")
        self.assertEqual(self.read(self.home / "switch-codex/personal.json"), personal)
        self.assertFalse((self.home / "switch-codex/previous.json").exists())

    def test_codex_previous_prefixed_real_names_stay_visible_and_are_kept(self):
        self.run_cli("codex", "save", "previous-work")
        (self.home / "switch-codex/previous.json").write_text(json.dumps(self.work))
        listed = self.run_cli("codex", "list").stdout
        self.assertIn("previous-work", listed)
        self.assertIn("1 accounts", listed)
        self.run_cli("codex", "use", "previous-work", "--no-start")
        self.assertTrue((self.home / "switch-codex/previous-work.json").exists())
        self.assertFalse((self.home / "switch-codex/previous.json").exists())

    def test_codex_save_rejects_duplicate_named_account(self):
        self.run_cli("codex", "save", "work")
        result = self.run_cli("codex", "save", "other", success=False)
        self.assertIn("already saved as 'work'", result.stderr)
        self.assertFalse((self.home / "switch-codex/other.json").exists())

    def test_codex_external_unsaved_login_is_preserved_hidden_and_restored(self):
        self.run_cli("codex", "save", "work")
        self.run_cli("codex", "add", "personal")
        selected = self.read(self.home / "switch-codex/personal.json")
        stranger = auth("stranger", "stranger-token")
        self.fake(
            "codex",
            f"""import os, pathlib
p = pathlib.Path(os.environ['CODEX_HOME']) / 'auth.json'
p.write_text({json.dumps(stranger)!r})
""",
        )
        result = self.run_cli("codex", "use", "personal")
        self.assertIn("another Codex session", result.stderr)
        self.assertEqual(self.read(self.home / "switch-codex/previous.json"), stranger)
        self.assertEqual(self.read(self.home / "auth.json"), selected)
        listed = self.run_cli("codex", "list").stdout
        self.assertIn("2 accounts", listed)
        self.assertNotIn("previous", listed)

    def test_codex_interactive_menu_hides_previous_snapshots(self):
        self.run_cli("codex", "save", "work")
        self.run_cli("codex", "add", "personal")
        (self.home / "switch-codex/previous.json").write_text(
            json.dumps(auth("stranger", "stranger-token"))
        )
        output = self.interactive(
            [(b"Choose a provider", b"\r"), (b"PROFILE", b"\x1b")]
        )
        self.assertIn(b"work", output)
        self.assertIn(b"personal", output)
        self.assertNotIn(b"previous", output.lower())

    def test_codex_identity_stays_stable_without_account_id(self):
        saved = auth("solo", "old-token")
        del saved["tokens"]["account_id"]
        (self.home / "auth.json").write_text(json.dumps(saved))
        self.run_cli("codex", "save", "solo")
        refreshed = auth("solo", "new-token")
        del refreshed["tokens"]["account_id"]
        (self.home / "auth.json").write_text(json.dumps(refreshed))
        self.assertRegex(
            self.run_cli("codex", "list").stdout,
            r"solo +solo@example.test +\* Selected",
        )
        self.assertFalse((self.home / "switch-codex/previous.json").exists())

    @unittest.skipIf(os.name == "nt", "POSIX flock semantics")
    def test_codex_list_ignores_switch_lock_and_storage_guard(self):
        self.run_cli("codex", "save", "work")
        (self.home / "config.toml").write_text(
            'cli_auth_credentials_store = "keyring"\n'
        )
        with (self.home / "switch-codex/.lock").open("w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.assertIn("work", self.run_cli("codex", "list").stdout)
            self.assertIn("Codex", self.run_cli("list").stdout)

    def test_codex_add_rejects_duplicate_account(self):
        self.run_cli("codex", "save", "work")
        self.fake(
            "codex",
            f"""import os, pathlib
p = pathlib.Path(os.environ['CODEX_HOME']) / 'auth.json'
p.write_text({json.dumps(self.work)!r})
""",
        )
        self.run_cli("codex", "add", "personal", success=False)
        self.assertFalse((self.home / "switch-codex/personal.json").exists())

    def test_codex_keeps_fresh_snapshot_when_reselecting_active_account(self):
        self.run_cli("codex", "save", "work")
        fresh = auth("work", "fresh-token")
        (self.home / "switch-codex/work.json").write_text(json.dumps(fresh))
        (self.home / "auth.json").write_text(json.dumps(auth("work", "stale-token")))
        self.run_cli("codex", "use", "work", "--no-start")
        self.assertEqual(
            self.read(self.home / "switch-codex/work.json")["tokens"]["access_token"],
            "fresh-token",
        )

    @unittest.skipIf(os.name == "nt", "Fake ps output uses POSIX format")
    def test_process_detection_and_closing(self):
        self.fake(
            "ps",
            """print("4242 1 /opt/homebrew/bin/codex app-server")
print("4243 1 /Users/ss/.codex/packages/app-server-daemon/bin/codex daemon")
print("4244 1 /usr/bin/sleep 60")
print("4245 1 /Applications/Claude.app/Contents/MacOS/Claude")
print("4246 1 /Applications/Antigravity.app/Contents/MacOS/Antigravity")
print("4247 1 /Users/ss/.local/bin/agy server run")
""",
        )
        probe = (
            f"import sys; sys.path.insert(0, {str(SCRIPT.parent)!r}); "
            "from switch_it_lib.common import provider_processes; "
            'codex, claude, agy = (provider_processes("codex")[0], provider_processes("claude")[0], '
            'provider_processes("agy")[0]); '
            "print(codex); print(claude); print(agy)"
        )
        result = subprocess.run(
            [sys.executable, "-c", probe],
            env=self.env,
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        codex_ids, claude_ids, agy_ids = result.stdout.splitlines()
        self.assertIn("4242", codex_ids)
        self.assertIn("4243", codex_ids)
        self.assertNotIn("4244", codex_ids)
        self.assertIn("4245", claude_ids)
        self.assertNotIn("4242", claude_ids)
        self.assertIn("4246", agy_ids)
        self.assertIn("4247", agy_ids)
        self.assertNotIn("4242", agy_ids)

        self.fake("codex", "import time\ntime.sleep(30)\n")
        process = subprocess.Popen([str(self.bin / "codex")])
        self.addCleanup(
            lambda: process.poll() is None and (process.kill(), process.wait())
        )
        self.fake(
            "ps",
            """import sys
if '-o' in sys.argv:
    print('Z')
else:
    print({!r})
""".format(f"{process.pid} 1 {self.bin / 'codex'}"),
        )
        env = {
            key: value
            for key, value in self.env.items()
            if key != "SWITCH_IT_KEEP_PROCESSES"
        }
        close = (
            f"import sys; sys.path.insert(0, {str(SCRIPT.parent)!r}); "
            "from switch_it_lib.common import close_provider_processes; "
            'close_provider_processes("codex")'
        )
        result = subprocess.run(
            [sys.executable, "-c", close],
            env=env,
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(process.wait(timeout=5), -signal.SIGTERM)
        self.assertIn("Closing 1 Codex process", result.stdout)

    def test_codex_unreadable_profile_does_not_block_other_profiles(self):
        self.run_cli("codex", "save", "work")
        self.run_cli("codex", "add", "personal")
        (self.home / "switch-codex/broken.json").write_text("{not json")
        output = self.run_cli("codex", "list").stdout
        self.assertIn("work", output)
        self.assertIn("personal", output)
        self.run_cli("codex", "use", "personal", "--no-start")
        self.assertEqual(
            self.read(self.home / "auth.json")["tokens"]["access_token"],
            "personal-token",
        )

    def test_codex_external_login_change_is_detected(self):
        self.run_cli("codex", "save", "work")
        self.run_cli("codex", "add", "personal")
        original = self.read(self.home / "switch-codex/personal.json")
        self.fake(
            "codex",
            f"""import os, pathlib
p = pathlib.Path(os.environ['CODEX_HOME']) / 'auth.json'
p.write_text({json.dumps(self.work)!r})
""",
        )
        result = self.run_cli("codex", "use", "personal")
        self.assertIn("another Codex session", result.stderr)
        self.assertEqual(self.read(self.home / "switch-codex/personal.json"), original)
        self.assertEqual(self.read(self.home / "auth.json"), original)
        # The replaced login is already saved as 'work', so no previous-N duplicate.
        self.assertFalse((self.home / "switch-codex/previous.json").exists())
        self.assertEqual(self.read(self.home / "switch-codex/work.json"), self.work)

    def test_codex_failed_login_and_invalid_target_leave_current_untouched(self):
        self.run_cli("codex", "add", "failed", success=False, extra={"TEST_FAIL": "1"})
        self.run_cli("codex", "use", "missing", success=False)
        self.run_cli("codex", "save", "../escape", success=False)
        self.assertEqual(self.read(self.home / "auth.json"), self.work)
        self.assertFalse((self.home / "switch-codex/failed.json").exists())
        self.assertFalse(list((self.home / "switch-codex").glob("login-*")))

    @unittest.skipIf(os.name == "nt", "POSIX flock semantics")
    def test_codex_storage_and_lock_guards(self):
        self.run_cli("codex", "save", "work")
        self.run_cli("codex", "save", "work", success=False)
        with (self.home / "switch-codex/.lock").open("w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.run_cli("codex", "use", "work", success=False)
        (self.home / "config.toml").write_text(
            'cli_auth_credentials_store = "keyring"\n'
        )
        self.run_cli("codex", "use", "work", success=False)
        self.assertEqual(self.read(self.home / "auth.json"), self.work)

    def test_claude_profiles_launch_in_separate_directories(self):
        for name in ("work", "personal"):
            self.run_cli("claude", "add", name)
        self.run_cli("claude", "use", "personal")
        self.assertTrue((self.claude_store / "personal/launched").exists())
        self.assertFalse((self.claude_store / "work/launched").exists())
        self.assertEqual(self.read(self.home / "auth.json"), self.work)
        self.assertRegex(
            self.run_cli("claude", "list").stdout,
            r"personal +personal@example.test +\* Selected",
        )
        self.run_cli("claude", "use", "work")
        self.assertRegex(
            self.run_cli("claude", "list").stdout,
            r"work +work@example.test +\* Selected",
        )
        self.assertEqual((self.claude_store / "work").stat().st_mode & 0o777, 0o700)

    def test_claude_failed_add_is_retryable(self):
        self.run_cli("claude", "add", "work", success=False, extra={"TEST_FAIL": "1"})
        self.assertNotIn("work@example.test", self.run_cli("claude", "list").stdout)
        self.run_cli("claude", "login", "work")
        self.assertIn("work@example.test", self.run_cli("claude", "list").stdout)
        self.run_cli("claude", "add", "work", success=False)

    def test_claude_rejects_overrides_missing_profiles_and_logged_out_accounts(self):
        self.run_cli("claude", "add", "work")
        self.run_cli(
            "claude",
            "use",
            "work",
            success=False,
            extra={"ANTHROPIC_API_KEY": "fake-secret"},
        )
        self.run_cli("claude", "use", "missing", success=False)
        self.run_cli("claude", "add", "../escape", success=False)
        self.assertFalse((self.claude_store / "work/launched").exists())
        (self.claude_store / "work/fake-login.json").unlink()
        self.run_cli("claude", "use", "work", success=False)

    @unittest.skipIf(os.name == "nt", "POSIX flock semantics")
    def test_claude_lock_blocks_duplicate_session(self):
        self.run_cli("claude", "add", "work")
        with (self.claude_store / "work/.switch-it.lock").open("w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.run_cli("claude", "use", "work", success=False)

    def test_combined_list_uses_matching_columns(self):
        self.run_cli("codex", "save", "work")
        self.run_cli("claude", "add", "personal")
        self.run_cli("agy", "save", "work")
        output = self.run_cli("list").stdout
        self.assertIn("Codex", output)
        self.assertIn("Claude", output)
        self.assertIn("Antigravity", output)
        self.assertEqual(output.count("PROFILE"), 3)
        self.assertEqual(output.count("EMAIL"), 3)
        self.assertEqual(output.count("STATUS"), 3)
        self.assertNotIn("\033[", output)

    def test_agy_isolated_add_switch_refresh_and_no_start(self):
        self.run_cli("agy", "save", "work")
        self.run_cli("agy", "add", "personal")
        self.assertEqual(
            json.loads(self.agy_token.read_text()),
            agy_auth("work@example.test", "work-token"),
        )
        self.run_cli("agy", "use", "personal")
        launched = self.agy_token.parent / "launched"
        self.assertTrue(launched.exists())
        saved = json.loads((self.agy_store / "personal.json").read_text())
        self.assertEqual(saved["token"]["access_token"], "refreshed")
        self.assertEqual(saved["id_token_email"], "personal@example.test")
        launched.unlink()
        self.run_cli("agy", "use", "work", "--no-start")
        self.assertFalse(launched.exists())
        self.assertEqual(
            json.loads(self.agy_token.read_text())["id_token_email"],
            "work@example.test",
        )
        listed = self.run_cli("agy", "list").stdout
        self.assertRegex(listed, r"work +work@example.test +\* Selected")
        self.assertEqual(self.agy_token.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.agy_store.stat().st_mode & 0o777, 0o700)
        self.assertEqual((self.agy_store / "work.json").stat().st_mode & 0o777, 0o600)

    def test_agy_login_updates_saved_profile_without_touching_current(self):
        self.run_cli("agy", "save", "work")
        self.run_cli("agy", "add", "personal")
        self.run_cli("agy", "use", "personal", "--no-start")
        self.run_cli(
            "agy",
            "login",
            "work",
            extra={
                "TEST_AGY_EMAIL": "work@example.test",
                "TEST_AGY_TOKEN": "rotated-token",
            },
        )
        saved = json.loads((self.agy_store / "work.json").read_text())
        self.assertEqual(saved["token"]["access_token"], "rotated-token")
        self.assertEqual(
            json.loads(self.agy_token.read_text())["id_token_email"],
            "personal@example.test",
        )
        self.run_cli("agy", "use", "work", "--no-start")
        self.assertEqual(
            json.loads(self.agy_token.read_text())["token"]["access_token"],
            "rotated-token",
        )

    def test_agy_failed_login_missing_profile_and_duplicates_leave_state_safe(self):
        self.run_cli("agy", "save", "work")
        self.run_cli("agy", "add", "failed", success=False, extra={"TEST_FAIL": "1"})
        self.run_cli("agy", "login", "missing", success=False)
        self.run_cli("agy", "save", "work", success=False)
        self.run_cli("agy", "save", "../escape", success=False)
        duplicate = self.run_cli(
            "agy",
            "add",
            "other",
            success=False,
            extra={"TEST_AGY_EMAIL": "work@example.test"},
        )
        self.assertIn("already saved as 'work'", duplicate.stderr)
        self.assertEqual(
            json.loads(self.agy_token.read_text())["id_token_email"],
            "work@example.test",
        )
        self.assertFalse((self.agy_store / "failed.json").exists())
        self.assertFalse((self.agy_store / "other.json").exists())
        self.assertFalse(list(self.agy_store.glob("login-*")))
        self.run_cli("agy", "login", "work", success=False, extra={"TEST_FAIL": "1"})
        self.assertEqual(
            json.loads((self.agy_store / "work.json").read_text())["token"][
                "access_token"
            ],
            "work-token",
        )

    def test_agy_help_and_provider_menu(self):
        self.assertIn("agy", self.run_cli("--help").stdout)
        self.run_cli("agy", "save", "work")
        self.run_cli("agy", "add", "personal")
        self.run_cli("agy", "use", "work", "--no-start")
        output = self.interactive(
            [(b"Choose a provider", b"\x1b[B\x1b[B\r"), (b"PROFILE", b"\r")]
        )
        self.assertIn(b"Antigravity", output)
        self.assertEqual(
            json.loads(self.agy_token.read_text())["id_token_email"],
            "personal@example.test",
        )

    def test_agy_no_browser_flag_and_missing_current_login(self):
        args_file = self.root / "login-args"
        self.run_cli(
            "agy",
            "add",
            "personal",
            "--no-browser",
            extra={"TEST_AGY_ARGS_FILE": str(args_file)},
        )
        self.assertEqual(args_file.read_text(), "login --no-browser")
        self.assertEqual(json.loads(self.agy_token.read_text()), self.agy_work)
        self.agy_token.unlink()
        result = self.run_cli("agy", "save", "work", success=False)
        self.assertIn("No current Antigravity login", result.stderr)

    def test_agy_preserves_unregistered_login(self):
        self.run_cli("agy", "add", "personal")
        self.run_cli("agy", "use", "personal", "--no-start")
        self.assertEqual(self.read(self.agy_store / "previous.json"), self.agy_work)
        listed = self.run_cli("agy", "list").stdout
        self.assertIn("personal", listed)
        self.assertNotIn("previous", listed)

    def test_agy_restores_selected_login_after_external_change(self):
        self.run_cli("agy", "save", "work")
        self.run_cli("agy", "add", "personal")
        selected = self.read(self.agy_store / "personal.json")
        stranger = agy_auth("stranger@example.test", "stranger-token")
        self.fake(
            "agy",
            f"""import json, os, pathlib
p = pathlib.Path(os.environ['HOME']) / '.gemini/antigravity-cli/antigravity-oauth-token'
p.write_text({json.dumps(stranger)!r})
""",
        )
        result = self.run_cli("agy", "use", "personal")
        self.assertIn("another Antigravity session", result.stderr)
        self.assertEqual(self.read(self.agy_store / "previous.json"), stranger)
        self.assertEqual(self.read(self.agy_token), selected)
        listed = self.run_cli("agy", "list").stdout
        self.assertNotIn("previous", listed)

    @unittest.skipIf(os.name == "nt", "POSIX flock semantics")
    def test_agy_lock_blocks_another_session(self):
        self.run_cli("agy", "save", "work")
        with (self.agy_store / ".switch-it.lock").open("w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            result = self.run_cli("agy", "use", "work", "--no-start", success=False)
        self.assertIn("Another switch_it agy session is running", result.stderr)
        self.assertEqual(json.loads(self.agy_token.read_text()), self.agy_work)

    def interactive(self, steps):
        master, slave = pty.openpty()
        before = termios.tcgetattr(slave)
        process = subprocess.Popen(
            [sys.executable, str(SCRIPT)],
            stdin=slave,
            stdout=slave,
            stderr=slave,
            env={**self.env, "TERM": "xterm-256color"},
        )
        output = b""
        try:
            for expected, keys in steps:
                pending = b""
                deadline = time.monotonic() + 5
                while expected not in pending:
                    if time.monotonic() > deadline:
                        self.fail("Menu did not appear: " + repr(pending))
                    if select.select([master], [], [], 0.1)[0]:
                        chunk = os.read(master, 65536)
                        pending += chunk
                        output += chunk
                os.write(master, keys)
            deadline = time.monotonic() + 5
            while process.poll() is None:
                if time.monotonic() > deadline:
                    self.fail("Menu did not exit: " + repr(output))
                if select.select([master], [], [], 0.1)[0]:
                    output += os.read(master, 65536)
            self.assertEqual(process.returncode, 0)
            flags = termios.ECHO | termios.ICANON | termios.ISIG
            self.assertEqual(termios.tcgetattr(slave)[3] & flags, before[3] & flags)
            return output
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
            os.close(master)
            os.close(slave)

    @unittest.skipIf(os.name == "nt", "PTY-based interactive test")
    def test_arrow_keys_choose_provider_then_account(self):
        self.run_cli("claude", "add", "personal")
        self.run_cli("claude", "add", "work")
        output = self.interactive(
            [(b"Choose a provider", b"\x1b[B\r"), (b"PROFILE", b"\x1b[B\r")]
        )
        self.assertTrue((self.claude_store / "work/launched").exists())
        self.assertFalse((self.claude_store / "personal/launched").exists())
        self.assertIn(b"\x1b[1;36m", output)

    @unittest.skipIf(os.name == "nt", "PTY-based interactive test")
    def test_escape_cancels_provider_menu_and_restores_terminal(self):
        self.interactive([(b"Choose a provider", b"\x1b")])
        self.assertEqual(self.read(self.home / "auth.json"), self.work)


if __name__ == "__main__":
    unittest.main()
