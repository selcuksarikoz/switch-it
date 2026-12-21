"""Claude quota tests use fake credentials and HTTP responses only."""

import io
import json
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.error import HTTPError

from switch_it_lib import claude
from switch_it_lib import claude_usage as usage


class ClaudeUsageTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.directory = self.root / "work"
        self.directory.mkdir()
        self.credentials = {
            "claudeAiOauth": {
                "accessToken": "private-token",
                "expiresAt": (time.time() + 3600) * 1000,
                "subscriptionType": "max",
            }
        }
        self.payload = {
            "five_hour": {"utilization": 37.5, "resets_at": "2030-01-02T03:04:05Z"},
            "seven_day": {"utilization": 100, "resets_at": None},
            "seven_day_opus": None,
            "private_field": "must not escape",
        }
        usage._cache.clear()
        self.addCleanup(usage._cache.clear)
        for change in (
            patch.object(claude, "CLAUDE_STORE", self.root),
            patch.object(claude, "claude_env", return_value={}),
        ):
            change.start()
            self.addCleanup(change.stop)
        self.opener = Mock()
        self.opener.open.side_effect = lambda *a, **k: io.BytesIO(
            json.dumps(self.payload).encode()
        )

    def fetch(self):
        with (
            patch.object(usage, "_credentials", return_value=self.credentials),
            patch.object(usage, "build_opener", return_value=self.opener),
        ):
            return usage.claude_limits(self.directory)

    def test_usage_percent_reset_and_whitelist(self):
        buckets = self.fetch()
        self.assertEqual(buckets[0]["windows"][0]["remaining_percent"], 62.5)
        self.assertEqual(buckets[0]["windows"][0]["resets_at"], 1893553445)
        self.assertEqual(buckets[1]["windows"][0]["remaining_percent"], 0)
        self.assertEqual(buckets[0]["plan"], "max")
        self.assertNotIn("private", json.dumps(buckets))
        request = self.opener.open.call_args.args[0]
        self.assertEqual(request.full_url, "https://api.anthropic.com/api/oauth/usage")
        self.assertEqual(request.get_header("Authorization"), "Bearer private-token")

    def test_cache_is_scoped_to_profile_and_current_token(self):
        self.fetch()
        self.fetch()
        self.assertEqual(self.opener.open.call_count, 1)
        self.credentials["claudeAiOauth"]["accessToken"] = "another-private-token"
        self.fetch()
        self.assertEqual(self.opener.open.call_count, 2)
        self.directory = self.root / "other"
        self.fetch()
        self.assertEqual(self.opener.open.call_count, 3)
        self.assertNotIn("private-token", repr(usage._cache))

    def test_expired_login_does_not_send_request_or_refresh_credentials(self):
        self.credentials["claudeAiOauth"]["expiresAt"] = 1
        with self.assertRaisesRegex(usage.UsageUnavailable, "expired"):
            self.fetch()
        self.opener.open.assert_not_called()

    def test_login_replaced_while_request_is_running_discards_response(self):
        changed = {"claudeAiOauth": {"accessToken": "other-login"}}
        with (
            patch.object(
                usage, "_credentials", side_effect=[self.credentials, changed]
            ),
            patch.object(usage, "build_opener", return_value=self.opener),
        ):
            self.assertRaisesRegex(
                usage.UsageUnavailable, "changed", usage.claude_limits, self.directory
            )
        self.assertFalse(usage._cache)

    def test_rate_limit_backoff_never_returns_previous_quota(self):
        self.opener.open.side_effect = HTTPError(
            "https://api.anthropic.com/api/oauth/usage",
            429,
            "private response",
            {"Retry-After": "600"},
            io.BytesIO(),
        )
        for _ in range(2):
            with self.assertRaisesRegex(usage.UsageUnavailable, "rate limited"):
                self.fetch()
        self.assertEqual(self.opener.open.call_count, 1)
        self.assertFalse(any(value[1] for value in usage._cache.values()))

    def test_auth_and_malformed_response_errors_do_not_expose_secrets(self):
        for failure in (
            HTTPError("private-url", 401, "private-token", {}, io.BytesIO()),
            ValueError("private-token"),
        ):
            self.opener.open.side_effect = failure
            with self.assertRaises(usage.UsageUnavailable) as caught:
                self.fetch()
            self.assertNotIn("private", str(caught.exception))

    def test_auth_error_names_the_isolated_profile_login_command(self):
        self.opener.open.side_effect = HTTPError(
            "https://api.anthropic.com/api/oauth/usage",
            401,
            "unauthorized",
            {},
            io.BytesIO(),
        )
        with self.assertRaisesRegex(
            usage.UsageUnavailable, "switch_it claude login work"
        ):
            self.fetch()

    def test_usage_permission_error_does_not_incorrectly_claim_logged_out(self):
        self.opener.open.side_effect = HTTPError(
            "https://api.anthropic.com/api/oauth/usage",
            403,
            "forbidden",
            {},
            io.BytesIO(),
        )
        with self.assertRaises(usage.UsageUnavailable) as caught:
            self.fetch()
        self.assertNotIn("sign-in", str(caught.exception))
        self.assertNotIn("login", str(caught.exception))

    def test_invalid_or_missing_windows_never_become_full_quota(self):
        for value in (
            None,
            {},
            {"five_hour": {"utilization": True}},
            {"five_hour": {"utilization": float("nan")}},
            {"five_hour": {"utilization": "12"}},
        ):
            with self.assertRaises(usage.UsageUnavailable):
                usage.normalize_limits(value)

    def test_profile_selection_refuses_traversal_and_escaping_symlinks(self):
        selected = self.root / "selected.json"
        self.assertIsNone(usage.selected_profile())
        selected.write_text('{"name":"work"}')
        self.assertEqual(usage.selected_profile(), self.directory)
        selected.write_text('{"name":"../other"}')
        self.assertRaises(ValueError, usage.selected_profile)
        (self.root / "escape").symlink_to(self.root.parent, target_is_directory=True)
        selected.write_text('{"name":"escape"}')
        self.assertRaises(ValueError, usage.selected_profile)

    def test_macos_keychain_lookup_is_profile_scoped_and_read_only(self):
        import hashlib

        result = subprocess.CompletedProcess([], 0, json.dumps(self.credentials), "")
        with (
            patch.object(usage.sys, "platform", "darwin"),
            patch.object(usage.subprocess, "run", return_value=result) as run,
        ):
            self.assertEqual(usage._credentials(self.directory), self.credentials)
        command = run.call_args.args[0]
        suffix = hashlib.sha256(str(self.directory.resolve()).encode()).hexdigest()[:8]
        self.assertEqual(
            command,
            [
                "/usr/bin/security",
                "find-generic-password",
                "-s",
                "Claude Code-credentials-" + suffix,
                "-w",
            ],
        )
        self.assertNotIn("private-token", repr(run.call_args))

    def test_keychain_denial_does_not_fall_back_to_stale_file(self):
        (self.directory / ".credentials.json").write_text(json.dumps(self.credentials))
        result = subprocess.CompletedProcess([], 51, "", "private error")
        with (
            patch.object(usage.sys, "platform", "darwin"),
            patch.object(usage.subprocess, "run", return_value=result),
        ):
            self.assertRaisesRegex(
                usage.UsageUnavailable, "Keychain", usage._credentials, self.directory
            )

    def test_linux_reads_only_the_selected_profile_file(self):
        path = self.directory / ".credentials.json"
        content = json.dumps(self.credentials)
        path.write_text(content)
        with patch.object(usage.sys, "platform", "linux"):
            self.assertEqual(usage._credentials(self.directory), self.credentials)
        self.assertEqual(path.read_text(), content)

    def test_redirects_cannot_forward_bearer_token(self):
        self.assertIsNone(
            usage._NoRedirect().redirect_request(
                None, None, 302, "", {}, "https://other.test"
            )
        )
