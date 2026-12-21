"""Validate the schema observed from agy usage --json, without real accounts."""

import copy
import json
import subprocess
import unittest
from unittest.mock import patch

from switch_it_lib import agy_usage as usage
from switch_it_lib import desktop


class AntigravityUsageTests(unittest.TestCase):
    def setUp(self):
        # Public fields observed from agy 1.6.1; no account or credential data.
        self.payload = {
            "status": "SUCCESS",
            "num_turns": 0,
            "command": {
                "name": "usage",
                "data": {
                    "groups": [
                        {
                            "name": "Gemini Models",
                            "buckets": [
                                {
                                    "id": "gemini-weekly",
                                    "window": "weekly",
                                    "remaining_fraction": 0.6119582653045654,
                                    "reset_time": "2026-12-22T06:32:48Z",
                                },
                                {
                                    "id": "gemini-5h",
                                    "window": "5h",
                                    "remaining_fraction": 1,
                                    "reset_time": "2026-12-22T02:28:01Z",
                                },
                            ],
                        },
                        {
                            "name": "Claude and GPT models",
                            "buckets": [
                                {
                                    "id": "3p-weekly",
                                    "window": "weekly",
                                    "remaining_fraction": 0.5,
                                    "reset_time": "2026-12-23T07:23:02Z",
                                },
                                {
                                    "id": "3p-5h",
                                    "window": "5h",
                                    "remaining_fraction": 1,
                                },
                            ],
                        },
                    ]
                },
            },
        }

    def test_real_schema_fraction_is_remaining_not_used_and_resets_are_exact(self):
        result = usage.normalize_limits(self.payload)
        self.assertEqual(len(result), 2)
        self.assertEqual(
            [w["remaining_percent"] for b in result for w in b["windows"]],
            [61.2, 100, 50, 100],
        )
        self.assertEqual(result[0]["windows"][0]["resets_at"], 1797921168)
        self.assertIsNone(result[1]["windows"][1]["resets_at"])
        lines = desktop.quota_lines({"buckets": result, "error": None})
        self.assertTrue(any("Gemini Models · 7d: 61.2% left" in line for line in lines))
        self.assertTrue(
            any("Claude and GPT models · 5h: 100% left" in line for line in lines)
        )

    def test_unknown_new_groups_and_windows_are_retained_without_invented_duration(
        self,
    ):
        groups = self.payload["command"]["data"]["groups"]
        groups.append(
            {
                "name": "New model",
                "buckets": [{"window": "monthly", "remaining_fraction": 0.25}],
            }
        )
        value = usage.normalize_limits(self.payload)[-1]
        self.assertEqual(value["name"], "New model")
        self.assertIsNone(value["windows"][0]["duration_minutes"])
        self.assertEqual(value["windows"][0]["remaining_percent"], 25)

    def test_bad_values_and_missing_fields_never_become_zero_or_full_quota(self):
        for invalid in (None, "", True, -0.1, 1.1, float("nan"), float("inf")):
            data = copy.deepcopy(self.payload)
            data["command"]["data"]["groups"] = [
                {
                    "name": "Unknown",
                    "buckets": [{"window": "5h", "remaining_fraction": invalid}],
                }
            ]
            self.assertRaises(usage.UsageUnavailable, usage.normalize_limits, data)

    def test_wrong_command_status_and_model_turn_responses_are_rejected(self):
        for path, invalid in (
            (("status",), "ERROR"),
            (("num_turns",), 1),
            (("command", "name"), "prompt"),
            (("command", "data", "groups"), None),
        ):
            data = copy.deepcopy(self.payload)
            parent = data
            for key in path[:-1]:
                parent = parent[key]
            parent[path[-1]] = invalid
            self.assertRaises(usage.UsageUnavailable, usage.normalize_limits, data)

    def test_only_standalone_usage_is_run_no_prompts_or_login(self):
        result = subprocess.CompletedProcess([], 0, json.dumps(self.payload), "")
        with patch.object(usage.subprocess, "run", return_value=result) as run:
            self.assertEqual(len(usage.agy_limits()), 2)
        self.assertEqual(run.call_args.args[0], ["agy", "usage", "--json"])
        self.assertEqual(run.call_args.kwargs["stdin"], subprocess.DEVNULL)

    def test_missing_cli_timeout_login_and_bad_json_are_redacted(self):
        for value, expected in (
            (FileNotFoundError("private path"), "Install"),
            (subprocess.TimeoutExpired("private command", 1), "timed out"),
            (
                subprocess.CompletedProcess(
                    [], 1, "", "Please sign in: private identity"
                ),
                "Sign in",
            ),
            (subprocess.CompletedProcess([], 1, "", "private token"), "unavailable"),
            (subprocess.CompletedProcess([], 0, "private token", ""), "unsupported"),
        ):
            kwargs = (
                {"side_effect": value}
                if isinstance(value, Exception)
                else {"return_value": value}
            )
            with (
                patch.object(usage.subprocess, "run", **kwargs),
                self.assertRaisesRegex(usage.UsageUnavailable, expected) as caught,
            ):
                usage.agy_limits()
            self.assertNotIn("private", str(caught.exception))
