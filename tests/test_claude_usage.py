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

    def test_short_lived_access_token_is_renewed_by_claude_code_before_request(self):
        for expires in (1, (time.time() + 30) * 1000):
            with self.subTest(expires=expires):
                usage._cache.clear()
                self.opener.reset_mock()
                self.credentials["claudeAiOauth"]["expiresAt"] = expires
                renewed = {
                    "claudeAiOauth": {
                        "accessToken": "renewed-private-token",
                        "expiresAt": (time.time() + 3600) * 1000,
                        "subscriptionType": "max",
                    }
                }
                with (
                    patch.object(
                        usage,
                        "_credentials",
                        side_effect=[
                            self.credentials,
                            renewed,
                            renewed,
                            renewed,
                            renewed,
                        ],
                    ),
                    patch.object(
                        claude,
                        "claude_renew",
                        return_value={"loggedIn": True},
                    ) as status,
                    patch.object(usage, "build_opener", return_value=self.opener),
                ):
                    buckets = usage.claude_limits(self.directory)
                    self.assertEqual(
                        usage.claude_limits(self.directory)[0]["windows"][0][
                            "remaining_percent"
                        ],
                        buckets[0]["windows"][0]["remaining_percent"],
                    )
                status.assert_called_once_with(self.directory)
                self.assertEqual(self.opener.open.call_count, 1)
                request = self.opener.open.call_args.args[0]
                self.assertEqual(
                    request.get_header("Authorization"), "Bearer renewed-private-token"
                )
                self.assertEqual(buckets[0]["plan"], "max")
                self.assertNotIn("renewed-private-token", repr(usage._cache))
                self.assertNotIn("private-token", repr(usage._cache))

    def test_renewal_starts_claude_with_local_command_in_profile(self):
        with (
            patch.object(claude, "claude_env", return_value={"profile": "work"}),
            patch.object(claude.subprocess, "run") as run,
        ):
            claude.claude_renew(self.directory)
        command = run.call_args.args[0]
        self.assertEqual(command, [claude.CLAUDE, "-p", "/cost"])
        options = run.call_args.kwargs
        self.assertEqual(options["env"], {"profile": "work"})
        self.assertEqual(options["cwd"], self.directory)
        self.assertEqual(options["stdin"], subprocess.DEVNULL)
        with (
            patch.object(
                claude.subprocess,
                "run",
                side_effect=subprocess.TimeoutExpired(command, 30),
            ),
            self.assertRaisesRegex(ValueError, "timed out"),
        ):
            claude.claude_renew(self.directory)

    def test_valid_access_token_does_not_invoke_claude_cli(self):
        with patch.object(claude, "claude_renew") as status:
            self.fetch()
        status.assert_not_called()
        self.assertEqual(self.opener.open.call_count, 1)

    def test_failed_renewal_keeps_expired_login_unavailable_not_logged_out(self):
        self.credentials["claudeAiOauth"]["expiresAt"] = 1
        for failure in (
            None,
            ValueError("Claude auth status timed out. Try again."),
            OSError("claude is not installed"),
        ):
            with self.subTest(failure=failure):
                kwargs = (
                    {"return_value": {"loggedIn": True}}
                    if failure is None
                    else {"side_effect": failure}
                )
                with (
                    patch.object(
                        usage,
                        "_credentials",
                        side_effect=[self.credentials, self.credentials],
                    ),
                    patch.object(claude, "claude_renew", **kwargs) as status,
                    patch.object(usage, "build_opener") as opener,
                    self.assertRaises(usage.UsageUnavailable) as caught,
                ):
                    usage.claude_limits(self.directory)
                status.assert_called_once_with(self.directory)
                opener.assert_not_called()
                message = str(caught.exception)
                self.assertIn("unavailable", message)
                self.assertNotIn("sign-in", message)
                self.assertNotIn("expired", message)
                self.assertNotIn("Keychain", message)

    def test_renewal_that_clears_dead_login_reports_needs_sign_in(self):
        self.credentials["claudeAiOauth"]["expiresAt"] = 1
        cleared = {
            "claudeAiOauth": {
                "accessToken": "",
                "refreshToken": "",
                "expiresAt": 0,
            }
        }
        with (
            patch.object(
                usage, "_credentials", side_effect=[self.credentials, cleared]
            ),
            patch.object(
                claude,
                "claude_renew",
                side_effect=ValueError("Claude profile is logged out."),
            ) as status,
            patch.object(usage, "build_opener") as opener,
            self.assertRaisesRegex(
                usage.UsageUnavailable,
                "Claude profile 'work' needs sign-in. Run switch_it claude login work.",
            ),
        ):
            usage.claude_limits(self.directory)
        status.assert_called_once_with(self.directory)
        opener.assert_not_called()

    def test_missing_or_blank_oauth_login_reports_needs_sign_in(self):
        for credentials in (
            None,
            {},
            {"claudeAiOauth": None},
            {"claudeAiOauth": {"accessToken": "  "}},
        ):
            with (
                self.subTest(credentials=credentials),
                patch.object(usage, "_credentials", return_value=credentials),
                patch.object(claude, "claude_renew") as status,
                patch.object(usage, "build_opener") as opener,
                self.assertRaisesRegex(
                    usage.UsageUnavailable, "needs sign-in.*switch_it claude login work"
                ),
            ):
                usage.claude_limits(self.directory)
            status.assert_not_called()
            opener.assert_not_called()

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

    def test_rate_limit_retry_after_parses_http_dates_and_falls_back_safely(self):
        with patch.object(usage.time, "time", return_value=0):
            self.assertEqual(usage._retry_seconds("120"), 300)
            self.assertEqual(usage._retry_seconds("Thu, 01 Jan 1970 00:10:00 GMT"), 600)
            self.assertEqual(usage._retry_seconds("not a date"), 300)
            self.assertEqual(usage._retry_seconds(None), 300)
        with patch.object(usage.time, "time", return_value=2_000_000_000):
            self.assertEqual(usage._retry_seconds("Wed, 21 Oct 2015 07:28:00 GMT"), 300)

    def test_expired_cache_entries_are_evicted_without_serving_stale_quota(self):
        stale_key = ("stale-profile", "stale-token-hash")
        usage._cache[stale_key] = (time.monotonic() - 1, "stale quota", None)
        buckets = self.fetch()
        self.assertNotIn(stale_key, usage._cache)
        self.assertEqual(buckets[0]["windows"][0]["remaining_percent"], 62.5)

    def test_only_keychain_failures_mention_keychain(self):
        # The tray turns "Keychain" into an Allow Keychain access action, so
        # network and response failures must not use that word.
        failures = (
            (usage.URLError("offline"), "connection"),
            (TimeoutError("slow"), "connection"),
            (ValueError("bad json"), "could not be read"),
        )
        for failure, pattern in failures:
            with self.subTest(failure=failure):
                opener = Mock()
                opener.open.side_effect = failure
                with (
                    patch.object(usage, "_credentials", return_value=self.credentials),
                    patch.object(usage, "build_opener", return_value=opener),
                    self.assertRaisesRegex(usage.UsageUnavailable, pattern) as caught,
                ):
                    usage.claude_limits(self.directory)
                self.assertNotIn("Keychain", str(caught.exception))
                usage._cache.clear()

    def test_background_keychain_timeout_and_override_guard_are_reported(self):
        with (
            patch.object(usage.sys, "platform", "darwin"),
            patch.object(
                usage.subprocess,
                "run",
                side_effect=usage.subprocess.TimeoutExpired(["security"], 10),
            ),
            self.assertRaisesRegex(usage.UsageUnavailable, "Keychain"),
        ):
            usage.claude_limits(self.directory)
        with (
            patch.object(
                claude, "claude_env", side_effect=ValueError("Unset overrides")
            ),
            self.assertRaisesRegex(usage.UsageUnavailable, "Unset overrides"),
        ):
            usage.claude_limits(self.directory)

    def test_server_error_is_unavailable_without_claiming_logged_out(self):
        self.opener.open.side_effect = HTTPError(
            "https://api.anthropic.com/api/oauth/usage",
            500,
            "private response",
            {},
            io.BytesIO(),
        )
        with self.assertRaises(usage.UsageUnavailable) as caught:
            self.fetch()
        self.assertIn("Try again later", str(caught.exception))
        self.assertNotIn("sign-in", str(caught.exception))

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

    def test_unusable_reset_timestamps_are_omitted(self):
        for value in ("not-a-date", "2030-01-02T03:04:05"):
            with self.subTest(value=value):
                buckets = usage.normalize_limits(
                    {"five_hour": {"utilization": 10, "resets_at": value}}
                )
                self.assertIsNone(buckets[0]["windows"][0]["resets_at"])

    def test_profile_selection_refuses_traversal_and_escaping_symlinks(self):
        selected = self.root / "selected.json"
        self.assertIsNone(usage.selected_profile())
        selected.write_text('{"name":"work"}')
        self.assertEqual(usage.selected_profile(), self.directory)
        for value in ("[]", '{"name": 3}'):
            with self.subTest(value=value):
                selected.write_text(value)
                self.assertRaisesRegex(
                    usage.UsageUnavailable,
                    "Select a Claude profile",
                    usage.selected_profile,
                )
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

    def test_keychain_access_request_waits_for_the_macos_prompt(self):
        result = subprocess.CompletedProcess([], 0, json.dumps(self.credentials), "")
        with (
            patch.object(usage.sys, "platform", "darwin"),
            patch.object(usage.subprocess, "run", return_value=result) as run,
        ):
            usage.request_keychain_access(self.directory)
        self.assertEqual(
            run.call_args.kwargs["timeout"], usage._KEYCHAIN_PROMPT_TIMEOUT
        )
        self.assertGreater(usage._KEYCHAIN_PROMPT_TIMEOUT, usage._KEYCHAIN_TIMEOUT)

    def test_keychain_access_request_reports_timeout_denial_and_bad_data(self):
        timeout = subprocess.TimeoutExpired(["security"], 120)
        cases = (
            (timeout, "did not answer in time"),
            (subprocess.CompletedProcess([], 51, "", "denied"), "Allow Claude"),
            (subprocess.CompletedProcess([], 0, "zz", ""), "Sign in again"),
        )
        for outcome, pattern in cases:
            with self.subTest(pattern=pattern):
                run = (
                    {"side_effect": outcome}
                    if isinstance(outcome, BaseException)
                    else {"return_value": outcome}
                )
                with (
                    patch.object(usage.sys, "platform", "darwin"),
                    patch.object(usage.subprocess, "run", **run),
                ):
                    self.assertRaisesRegex(
                        usage.UsageUnavailable,
                        pattern,
                        usage.request_keychain_access,
                        self.directory,
                    )

    def test_keychain_access_request_is_a_no_op_off_macos(self):
        with (
            patch.object(usage.sys, "platform", "linux"),
            patch.object(usage.subprocess, "run") as run,
        ):
            usage.request_keychain_access(self.directory)
        run.assert_not_called()

    def test_macos_keychain_accepts_hex_encoded_json(self):
        encoded = json.dumps(self.credentials).encode().hex()
        result = subprocess.CompletedProcess([], 0, encoded, "")
        with (
            patch.object(usage.sys, "platform", "darwin"),
            patch.object(usage.subprocess, "run", return_value=result),
        ):
            self.assertEqual(usage._credentials(self.directory), self.credentials)

    def test_macos_missing_keychain_item_falls_back_to_profile_file_or_sign_in(self):
        result = subprocess.CompletedProcess([], 44, "", "")
        path = self.directory / ".credentials.json"
        with (
            patch.object(usage.sys, "platform", "darwin"),
            patch.object(usage.subprocess, "run", return_value=result),
            self.assertRaisesRegex(
                usage.UsageUnavailable,
                "needs sign-in.*switch_it claude login work",
            ),
        ):
            usage._credentials(self.directory)
        path.write_text(json.dumps(self.credentials))
        with (
            patch.object(usage.sys, "platform", "darwin"),
            patch.object(usage.subprocess, "run", return_value=result),
        ):
            self.assertEqual(usage._credentials(self.directory), self.credentials)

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
