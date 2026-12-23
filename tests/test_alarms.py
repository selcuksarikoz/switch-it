"""One persistent alarm threshold for every active provider account."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from switch_it_lib import alarms
from switch_it_lib.alarms import AlarmStore
from switch_it_lib.desktop import reset_label


def window(name="primary", duration=300, remaining=10, resets_at=None):
    return {
        "window": name,
        "duration_minutes": duration,
        "remaining_percent": remaining,
        "resets_at": resets_at,
    }


def state(
    account="work", windows=(), selected=True, current=None, error=None, buckets=None
):
    if buckets is None:
        buckets = [{"name": "codex", "windows": list(windows)}]
    return {
        "accounts": [
            {"name": account, "email": f"{account}@example.test", "selected": selected}
        ],
        "current": current,
        "usage": {"buckets": buckets, "error": error},
    }


class AlarmStoreTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / "nested" / "alarms.json"
        self.store = AlarmStore(self.path)

    def test_missing_corrupt_and_non_object_files_start_disabled(self):
        with patch.object(alarms, "ALARMS_PATH", self.path):
            self.assertIsNone(AlarmStore().threshold)
        self.path.parent.mkdir()
        for text in ("invalid JSON", "[]", "null", "{}", '{"alarms": "bad"}'):
            with self.subTest(text=text):
                self.path.write_text(text)
                store = AlarmStore(self.path)
                self.assertIsNone(store.threshold)
                self.assertEqual(store.fired, {})

    def test_global_choice_and_off_survive_restart_with_private_permissions(self):
        for threshold in (50, 25, 10, 5, None):
            self.store.select(threshold)
            self.assertEqual(AlarmStore(self.path).threshold, threshold)
            self.assertEqual(
                json.loads(self.path.read_text()), {"threshold": threshold, "fired": {}}
            )
            self.assertFalse(self.path.stat().st_mode & 0o077)

    def test_load_migrates_old_account_rules_to_one_earliest_threshold(self):
        self.path.parent.mkdir()
        self.path.write_text(
            json.dumps(
                {
                    "alarms": [
                        None,
                        "bad",
                        {"provider": "other", "account": "x", "threshold": 50},
                        {"provider": "codex", "account": "", "threshold": 50},
                        {"provider": "codex", "account": "work", "threshold": True},
                        {"provider": "codex", "account": "work", "threshold": 10},
                        {"provider": "claude", "account": "personal", "threshold": 25},
                    ],
                    "fired": {},
                }
            )
        )
        migrated = AlarmStore(self.path)
        self.assertEqual(migrated.threshold, 25)
        migrated.select(10)
        self.assertEqual(
            json.loads(self.path.read_text()), {"threshold": 10, "fired": {}}
        )
        self.assertEqual(AlarmStore(self.path).threshold, 10)

    def test_explicit_off_overrides_legacy_rules_and_invalid_values_stay_disabled(self):
        self.path.parent.mkdir()
        for value in (None, True, "25", 0, 101, float("nan"), float("inf")):
            self.path.write_text(
                json.dumps(
                    {
                        "threshold": value,
                        "alarms": [
                            {"provider": "codex", "account": "work", "threshold": 50}
                        ],
                        "fired": [],
                    }
                )
            )
            self.assertIsNone(AlarmStore(self.path).threshold)
        self.store.select(25.04)
        self.assertEqual(self.store.threshold, 25)
        self.store.select(12.5)
        self.assertEqual(self.store.threshold, 12.5)

    def test_invalid_choices_and_save_failures_keep_previous_choice_and_history(self):
        self.store.select(25)
        self.store.check({"codex": state(windows=[window()])})
        history = dict(self.store.fired)
        for value in (True, "25", 0, -1, 101, float("nan")):
            with self.assertRaisesRegex(ValueError, "Invalid alarm setting"):
                self.store.select(value)
        with (
            patch.object(self.store, "save", side_effect=OSError("read only")),
            self.assertRaises(OSError),
        ):
            self.store.select(10)
        self.assertEqual(self.store.threshold, 25)
        self.assertEqual(self.store.fired, history)
        self.assertEqual(AlarmStore(self.path).threshold, 25)

    def test_one_threshold_covers_named_unsaved_and_unidentified_active_logins(self):
        self.store.select(25)
        data = {
            "codex": state(windows=[window(remaining=20)]),
            "claude": state(account="personal", windows=[window(remaining=10)]),
            "agy": state(selected=False, windows=[window(remaining=5)]),
        }
        alerts = self.store.check(data)
        self.assertEqual(
            [title for title, message in alerts],
            [
                "Quota alert · Codex · work",
                "Quota alert · Claude · personal",
                "Quota alert · Antigravity · Active login",
            ],
        )
        self.assertTrue(
            all("alarm threshold: 25%" in message for title, message in alerts)
        )
        self.assertEqual(self.store.check(data), [])
        self.assertEqual(AlarmStore(self.path).check(data), [])
        data["codex"] = state(
            selected=False,
            current="unsaved@example.test",
            windows=[window(remaining=20)],
        )
        self.assertEqual(
            self.store.check(data)[0][0], "Quota alert · Codex · unsaved@example.test"
        )
        data["codex"] = state(account="new-profile", windows=[window(remaining=20)])
        self.assertEqual(
            self.store.check(data)[0][0], "Quota alert · Codex · new-profile"
        )
        # Returning to a previously notified account in the same cycle stays quiet.
        data["codex"] = state(windows=[window(remaining=20)])
        self.assertEqual(self.store.check(data), [])

    def test_choosing_same_threshold_keeps_history_and_new_threshold_rechecks_everyone(
        self,
    ):
        data = {"codex": state(windows=[window(remaining=8)])}
        self.store.select(25)
        self.assertEqual(len(self.store.check(data)), 1)
        self.store.select(25)
        self.assertEqual(self.store.check(data), [])
        self.store.select(10)
        self.assertEqual(self.store.fired, {})
        self.assertEqual(len(self.store.check(data)), 1)
        self.store.select(None)
        self.assertEqual(self.store.fired, {})
        self.assertEqual(self.store.check(data), [])
        self.assertEqual(AlarmStore(self.path).check(data), [])

    def test_reset_jitter_new_cycle_and_recovery(self):
        self.store.select(10)
        reset = 1797974425

        def data(remaining=0, resets_at=reset):
            return {
                "codex": state(
                    windows=[window(remaining=remaining, resets_at=resets_at)]
                )
            }

        self.assertEqual(len(self.store.check(data())), 1)
        for drift in (1, -1, 2, 1, 0):
            self.assertEqual(self.store.check(data(resets_at=reset + drift)), [])
        self.assertEqual(AlarmStore(self.path).check(data()), [])
        new_reset = reset + 18000
        self.assertEqual(len(self.store.check(data(resets_at=new_reset))), 1)
        self.assertEqual(self.store.check(data(remaining=80, resets_at=new_reset)), [])
        self.assertEqual(self.store.fired, {})
        self.assertEqual(len(self.store.check(data(resets_at=new_reset))), 1)
        alerts = self.store.check(data(resets_at=new_reset + 18000))
        self.assertIn(
            f"5h 0% left{reset_label(window(resets_at=new_reset + 18000))}",
            alerts[0][1],
        )

    def test_unknown_invalid_and_corrupt_reset_times(self):
        self.store.select(10)
        data = {"codex": state(windows=[window(remaining=0, resets_at=None)])}
        self.assertEqual(len(self.store.check(data)), 1)
        for reset in (None, True, float("nan")):
            data["codex"]["usage"]["buckets"][0]["windows"][0]["resets_at"] = reset
            self.assertEqual(self.store.check(data), [])
        data["codex"]["usage"]["buckets"][0]["windows"][0]["resets_at"] = 1797974425
        self.assertEqual(self.store.check(data), [])
        self.store.fired = {key: "corrupt" for key in self.store.fired}
        self.assertEqual(len(self.store.check(data)), 1)

    def test_bad_usage_errors_and_invalid_percentages_do_not_fire(self):
        self.store.select(25)
        bad = state(
            buckets=[
                None,
                {
                    "name": "codex",
                    "windows": [
                        None,
                        *[
                            window(remaining=value)
                            for value in (None, True, "5", float("nan"), -1, 101)
                        ],
                    ],
                },
            ]
        )
        samples = (
            {},
            {"codex": None},
            {"codex": bad},
            {"codex": state(windows=[window()], error="unavailable")},
            {"codex": {"accounts": [None, "bad", {"name": "work"}], "usage": None}},
            {
                "codex": {
                    "accounts": [{"name": "work", "selected": True}],
                    "usage": None,
                }
            },
        )
        for data in samples:
            self.assertEqual(self.store.check(data), [])
        self.assertEqual(self.store.fired, {})

    def test_disabled_alarm_clears_legacy_history_and_notification_save_is_best_effort(
        self,
    ):
        self.store.fired = {"stale": 1}
        with patch.object(self.store, "save", side_effect=OSError("read only")):
            self.assertEqual(self.store.check({}), [])
        self.assertEqual(self.store.fired, {})
        self.store.select(25)
        with patch.object(self.store, "save", side_effect=OSError("read only")):
            self.assertEqual(
                len(self.store.check({"codex": state(windows=[window()])})), 1
            )

    def test_notifications_keep_provider_model_groups_windows_and_reset_times(self):
        self.store.select(25)
        data = {
            "codex": state(
                buckets=[{"name": "Gpt-5", "windows": [window("custom", None, 5)]}]
            ),
            "claude": state(
                buckets=[
                    {
                        "name": "Claude session",
                        "windows": [window("five_hour", 300, 8)],
                    },
                    {
                        "name": "Claude weekly",
                        "windows": [window("seven_day", 10080, 7)],
                    },
                    {
                        "name": "Claude Opus",
                        "windows": [window("seven_day_opus", 10080, 6)],
                    },
                    {"name": "", "windows": [window("custom", None, 5)]},
                ]
            ),
            "agy": state(
                buckets=[
                    {"name": "Gemini Models", "windows": [window("5h", 300, 20)]},
                    {
                        "name": "Claude and GPT models",
                        "windows": [window("weekly", 10080, 15)],
                    },
                    {"name": "Other models", "windows": [window("5h", 300, 12)]},
                    {"name": "", "windows": [window("weekly", 10080, 11)]},
                ]
            ),
        }
        messages = [message for title, message in self.store.check(data)]
        self.assertIn("Gpt-5 custom 5% left", messages[0])
        self.assertIn(
            "5h 8% left · Week 7% left · Claude Opus Week 6% left · custom 5% left",
            messages[1],
        )
        self.assertIn(
            "Gemini 5h 20% left · Claude/GPT Week 15% left · Other models 5h 12% left · Week 11% left",
            messages[2],
        )
