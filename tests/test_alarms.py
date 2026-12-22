"""Persisted quota alarms and notification text."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from switch_it_lib import alarms
from switch_it_lib.alarms import AlarmStore
from switch_it_lib.desktop import reset_label


def state(account="work", windows=(), selected=True, error=None, buckets=None):
    if buckets is None:
        buckets = [
            {
                "name": "codex",
                "plan": None,
                "credits": None,
                "windows": list(windows),
            }
        ]
    rows = [{"name": account, "email": f"{account}@example.test"}]
    if selected:
        rows[0]["selected"] = True
    return {
        "accounts": rows,
        "usage": {"buckets": buckets, "error": error},
    }


def window(
    name="primary",
    duration=300,
    remaining=10,
    resets_at=None,
):
    return {
        "window": name,
        "duration_minutes": duration,
        "remaining_percent": remaining,
        "resets_at": resets_at,
    }


class AlarmStoreTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.path = self.root / "nested" / "alarms.json"
        self.store = AlarmStore(self.path)

    def test_missing_corrupt_and_non_object_files_start_empty(self):
        self.assertEqual(self.store.alarms, set())
        self.assertEqual(self.store.fired, {})
        self.path.parent.mkdir(parents=True, exist_ok=True)
        for text in ("{bad json", "[]", "null"):
            with self.subTest(text=text):
                self.path.write_text(text)
                store = AlarmStore(self.path)
                self.assertEqual(store.alarms, set())
                self.assertEqual(store.fired, {})

    def test_load_ignores_invalid_entries_and_normalizes_thresholds(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(
            json.dumps(
                {
                    "alarms": [
                        None,
                        "bad",
                        {"provider": "other", "account": "work", "threshold": 25},
                        {"provider": "codex", "account": "", "threshold": 25},
                        {"provider": "codex", "account": "work", "threshold": True},
                        {"provider": "codex", "account": "work", "threshold": "25"},
                        {"provider": "codex", "account": "work", "threshold": 0},
                        {"provider": "codex", "account": "work", "threshold": 101},
                        {
                            "provider": "codex",
                            "account": "work",
                            "threshold": float("nan"),
                        },
                        {"provider": "codex", "account": "work", "threshold": 25.04},
                        {"provider": "claude", "account": "me", "threshold": 12.5},
                    ],
                    "fired": {"codex\x1fwork\x1f25\x1fcodex\x1fprimary": 123},
                }
            )
        )
        store = AlarmStore(self.path)
        self.assertEqual(
            store.alarms,
            {("codex", "work", 25), ("claude", "me", 12.5)},
        )
        self.assertEqual(
            store.fired,
            {"codex\x1fwork\x1f25\x1fcodex\x1fprimary": 123},
        )
        self.path.write_text(json.dumps({"alarms": "bad", "fired": ["bad"]}))
        store = AlarmStore(self.path)
        self.assertEqual(store.alarms, set())
        self.assertEqual(store.fired, {})

    def test_default_path_and_threshold_lookup(self):
        with patch.object(alarms, "ALARMS_PATH", self.path):
            store = AlarmStore()
        self.assertEqual(store.path, self.path)
        store.toggle("codex", "work", 25.0)
        store.toggle("codex", "work", 10)
        store.toggle("claude", "work", 5)
        self.assertEqual(store.thresholds("codex", "work"), {25, 10})
        self.assertEqual(store.thresholds("claude", "work"), {5})
        self.assertEqual(store.thresholds("agy", "work"), set())

    def test_toggle_persists_alarm_and_cleans_only_its_fired_cycle(self):
        self.assertTrue(self.store.toggle("codex", "work", 25))
        self.assertTrue(self.store.toggle("codex", "work", 12.5))
        key = self.store._key("codex", "work", 25, "codex", "primary")
        other = self.store._key("codex", "work", 12.5, "codex", "primary")
        self.store.fired = {key: 123, other: 456}
        self.store.save()

        reloaded = AlarmStore(self.path)
        self.assertEqual(reloaded.thresholds("codex", "work"), {25, 12.5})
        self.assertEqual(reloaded.fired, {key: 123, other: 456})

        self.assertFalse(reloaded.toggle("codex", "work", 25))
        self.assertEqual(reloaded.thresholds("codex", "work"), {12.5})
        self.assertEqual(reloaded.fired, {other: 456})
        self.assertEqual(
            json.loads(self.path.read_text())["alarms"],
            [{"provider": "codex", "account": "work", "threshold": 12.5}],
        )
        self.assertFalse(self.path.stat().st_mode & 0o077)

    def test_toggle_rejects_invalid_settings(self):
        for provider, account, threshold in (
            ("other", "work", 25),
            ("codex", "", 25),
            ("codex", "work", True),
            ("codex", "work", 0),
            ("codex", "work", 101),
            ("codex", "work", "25"),
            ("codex", "work", float("inf")),
        ):
            with (
                self.subTest(provider=provider, account=account, threshold=threshold),
                self.assertRaisesRegex(ValueError, "Invalid alarm"),
            ):
                self.store.toggle(provider, account, threshold)
        self.assertEqual(self.store.alarms, set())

    def test_toggle_rolls_back_when_save_fails(self):
        self.store.toggle("codex", "work", 25)
        original_fired = {self.store._key("codex", "work", 25, "b", "w"): 1}
        self.store.fired = dict(original_fired)
        with (
            patch.object(self.store, "save", side_effect=OSError("read only")),
            self.assertRaises(OSError),
        ):
            self.store.toggle("claude", "work", 25)
        self.assertEqual(self.store.alarms, {("codex", "work", 25)})
        self.assertEqual(self.store.fired, original_fired)

        with (
            patch.object(self.store, "save", side_effect=OSError("read only")),
            self.assertRaises(OSError),
        ):
            self.store.toggle("codex", "work", 25)
        self.assertEqual(self.store.alarms, {("codex", "work", 25)})
        self.assertEqual(self.store.fired, original_fired)

    def test_check_skips_other_accounts_errors_and_invalid_entries(self):
        self.store.toggle("codex", "work", 25)
        self.store.save = lambda: self.fail("should not save on skipped checks")
        self.assertEqual(self.store.check({}), [])
        self.assertEqual(
            self.store.check(
                {"codex": state(account="personal", windows=[window(remaining=5)])}
            ),
            [],
        )
        self.assertEqual(
            self.store.check(
                {"codex": state(windows=[window(remaining=5)], error="x")}
            ),
            [],
        )
        self.assertEqual(
            self.store.check(
                {
                    "codex": state(
                        buckets=[
                            None,
                            {
                                "name": "codex",
                                "windows": [
                                    None,
                                    window(remaining=None),
                                    window(remaining=True),
                                    window(remaining="5"),
                                    window(remaining=float("nan")),
                                ],
                            },
                        ]
                    )
                }
            ),
            [],
        )

    def test_check_fires_once_per_reset_cycle_and_rearms(self):
        self.store.toggle("codex", "work", 25)
        low = state(windows=[window(remaining=20, resets_at=100)])
        alerts = self.store.check({"codex": low})
        self.assertEqual(
            alerts,
            [
                (
                    "Quota alert · Codex · work",
                    "5h 20% left"
                    + reset_label(window(remaining=20, resets_at=100))
                    + " (alarm threshold: 25%)",
                )
            ],
        )
        self.assertEqual(self.store.check({"codex": low}), [])
        reloaded = AlarmStore(self.path)
        self.assertEqual(reloaded.check({"codex": low}), [])

        new_cycle = state(windows=[window(remaining=20, resets_at=100 + 18000)])
        self.assertEqual(len(self.store.check({"codex": new_cycle})), 1)

        recovered = state(windows=[window(remaining=80, resets_at=100 + 18000)])
        self.assertEqual(self.store.check({"codex": recovered}), [])
        self.assertEqual(self.store.fired, {})
        self.assertEqual(len(self.store.check({"codex": new_cycle})), 1)

    def test_check_ignores_reset_time_jitter_at_zero_quota(self):
        # Providers report the same reset a second apart on each refresh.
        self.store.toggle("codex", "work", 10)
        reset = 1797974425
        exhausted = state(windows=[window(remaining=0, resets_at=reset)])
        self.assertEqual(len(self.store.check({"codex": exhausted})), 1)
        for drift in (1, -1, 2, 1, 0):
            jittered = state(windows=[window(remaining=0, resets_at=reset + drift)])
            self.assertEqual(self.store.check({"codex": jittered}), [])
        reloaded = AlarmStore(self.path)
        jittered = state(windows=[window(remaining=0, resets_at=reset + 1)])
        self.assertEqual(reloaded.check({"codex": jittered}), [])

    def test_check_keeps_quiet_when_reset_time_disappears_or_is_invalid(self):
        self.store.toggle("codex", "work", 10)
        exhausted = state(windows=[window(remaining=0, resets_at=1797974425)])
        self.assertEqual(len(self.store.check({"codex": exhausted})), 1)
        for reset in (None, True, float("nan")):
            unknown = state(windows=[window(remaining=0, resets_at=reset)])
            self.assertEqual(self.store.check({"codex": unknown}), [])
        self.store.fired = {key: "corrupt" for key in self.store.fired}
        self.assertEqual(len(self.store.check({"codex": exhausted})), 1)

    def test_check_handles_unknown_reset_times_and_prunes_stale_keys(self):
        self.store.toggle("codex", "work", 25)
        low = state(windows=[window(remaining=20, resets_at=None)])
        self.assertEqual(len(self.store.check({"codex": low})), 1)
        self.assertEqual(self.store.check({"codex": low}), [])
        self.store.fired["stale"] = None
        self.assertEqual(self.store.check({"codex": low}), [])
        self.assertNotIn("stale", self.store.fired)

    def test_check_clears_fired_state_when_no_alarms_or_save_fails(self):
        self.store.fired = {"stale": 1}
        with patch.object(self.store, "save") as save:
            self.assertEqual(self.store.check({}), [])
            save.assert_called_once_with()
        self.assertEqual(self.store.fired, {})
        self.store.fired = {"stale": 1}
        with patch.object(self.store, "save", side_effect=OSError("read only")):
            self.assertEqual(self.store.check({}), [])
        self.assertEqual(self.store.fired, {})

    def test_check_formats_provider_and_custom_window_names(self):
        self.store.toggle("codex", "work", 50)
        self.store.toggle("claude", "me", 10)
        self.store.toggle("agy", "google", 25)
        reset = 1797904051
        codex_window = window(remaining=10, resets_at=reset)
        data = {
            "codex": state(
                windows=[codex_window],
                buckets=[
                    {
                        "name": "codex",
                        "windows": [codex_window],
                    },
                    {
                        "name": "Gpt-5",
                        "windows": [
                            window("primary", None, 5),
                            window("primary", 300, 99),
                        ],
                    },
                ],
            ),
            "claude": state(
                account="me",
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
                    {
                        "name": "",
                        "windows": [window("custom", None, 5)],
                    },
                ],
            ),
            "agy": state(
                account="google",
                buckets=[
                    {
                        "name": "Gemini Models",
                        "windows": [window("5h", 300, 20)],
                    },
                    {
                        "name": "Claude and GPT models",
                        "windows": [window("weekly", 10080, 15)],
                    },
                    {
                        "name": "Other models",
                        "windows": [window("5h", 300, 12)],
                    },
                    {
                        "name": "",
                        "windows": [window("weekly", 10080, 11)],
                    },
                ],
            ),
        }
        alerts = self.store.check(data)
        self.assertEqual(
            alerts[0],
            (
                "Quota alert · Antigravity · google",
                (
                    "Gemini 5h 20% left · Claude/GPT Week 15% left"
                    " · Other models 5h 12% left · Week 11% left"
                    " (alarm threshold: 25%)"
                ),
            ),
        )
        self.assertEqual(
            alerts[1],
            (
                "Quota alert · Claude · me",
                (
                    "5h 8% left · Week 7% left · Claude Opus Week 6% left"
                    " · custom 5% left (alarm threshold: 10%)"
                ),
            ),
        )
        self.assertEqual(
            alerts[2],
            (
                "Quota alert · Codex · work",
                (
                    f"5h 10% left{reset_label(codex_window)}"
                    " · Gpt-5 primary 5% left (alarm threshold: 50%)"
                ),
            ),
        )

    def test_check_handles_missing_selected_rows_and_bad_usage_shapes(self):
        self.store.toggle("codex", "work", 25)
        self.assertEqual(
            self.store.check(
                {
                    "codex": {
                        "accounts": [None, "bad", {"name": "work"}],
                        "usage": {"error": None, "buckets": "bad"},
                    }
                }
            ),
            [],
        )
        self.assertEqual(
            self.store.check(
                {
                    "codex": {
                        "accounts": [{"name": "work", "selected": True}],
                        "usage": None,
                    }
                }
            ),
            [],
        )
        self.assertEqual(
            self.store.check(
                {
                    "codex": {
                        "accounts": [{"name": "work", "selected": True}],
                        "usage": {
                            "error": None,
                            "buckets": [{"name": "codex", "windows": []}],
                        },
                    }
                }
            ),
            [],
        )
