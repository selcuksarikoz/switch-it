"""Exercise the tray's visible information and nested account actions, no GUI."""

import queue
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

from switch_it_lib import tray
from switch_it_lib.alarms import AlarmStore
from switch_it_lib.tray import (
    TrayApp,
    _quota_summary,
    _sign_in_profile,
    _usage_status,
)


class Item:
    def __init__(self, text, action=None, **options):
        # Mirror pystray: checked must be None or a callable, never a bool.
        checked = options.get("checked")
        if checked is not None and not callable(checked):
            raise ValueError(checked)
        self.text, self.action, self.options = text, action, options

    def is_checked(self):
        checked = self.options.get("checked")
        return bool(checked and checked(self))


class Menu:
    SEPARATOR = object()

    def __init__(self, *items):
        self.items = items


def bucket(name, percentages=(68, 79), **extra):
    return {
        "name": name,
        "plan": "pro",
        "credits": "123",
        "windows": [
            {
                "window": "primary",
                "duration_minutes": 300,
                "remaining_percent": percentages[0],
                "resets_at": 1797904051,
            },
            {
                "window": "secondary",
                "duration_minutes": 10080,
                "remaining_percent": percentages[1],
                "resets_at": 1798472416,
            },
        ],
        **extra,
    }


class TrayMenuTests(unittest.TestCase):
    def setUp(self):
        self.app = object.__new__(TrayApp)
        self.app.api = SimpleNamespace(MenuItem=Item, Menu=Menu)
        self.app.busy = False
        self.app.message = "Updated"
        self.app.request = Mock()
        self.app.sign_in = Mock()
        self.app.stopping = threading.Event()
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.app.alarms = AlarmStore(Path(temporary.name) / "alarms.json")
        self.app.icon = SimpleNamespace(
            menu=None,
            title="switch-it",
            notify=Mock(),
            update_menu=Mock(),
        )
        self.app.data = {
            provider: {
                "accounts": [
                    {"name": "work", "email": "work@example.test", "selected": True},
                    {
                        "name": "personal",
                        "email": "personal@example.test",
                        "selected": False,
                    },
                ],
                "current": "work@example.test",
                "error": None,
                "usage": {"error": None, "buckets": [bucket("codex")]},
            }
            for provider in ("codex", "claude", "agy")
        }
        self.app.data["claude"]["usage"]["buckets"] = [
            bucket(
                "Claude session",
                windows=[
                    {
                        "window": "five_hour",
                        "duration_minutes": 300,
                        "remaining_percent": 100,
                        "resets_at": None,
                    }
                ],
            ),
            bucket(
                "Claude weekly",
                windows=[
                    {
                        "window": "seven_day",
                        "duration_minutes": 10080,
                        "remaining_percent": 87,
                        "resets_at": 1798279200,
                    }
                ],
            ),
        ]
        self.app.data["agy"]["usage"]["buckets"] = [
            bucket("Gemini Models", (100, 61.2)),
            bucket("Claude and GPT models", (100, 50)),
        ]

    def test_main_menu_contains_only_accounts_quotas_refresh_and_quit(self):
        items = [item for item in self.app.menu().items if isinstance(item, Item)]
        self.assertEqual(
            [item.text for item in items],
            [
                "Codex · work",
                "5h 68% left · Week 79% left",
                "Claude · work",
                "5h 100% left · Week 87% left",
                "Antigravity · work",
                "Gemini · 5h 100% left · Week 61.2% left",
                "Claude/GPT · 5h 100% left · Week 50% left",
                "Alarms",
                "Refresh",
                "About Switch-it…",
                "Quit",
            ],
        )
        for item in items:
            for clutter in (
                "Plan:",
                "Credits:",
                "Last refresh:",
                "Updated",
                "Selected",
                "@",
                "resets",
            ):
                self.assertNotIn(clutter, item.text)

    def test_account_actions_and_reset_details_remain_accessible_in_submenu(self):
        for provider in ("Codex", "Claude", "Antigravity"):
            entry = next(
                item
                for item in self.app.menu().items
                if isinstance(item, Item) and item.text.startswith(provider + " ·")
            )
            accounts = [item for item in entry.action.items if isinstance(item, Item)]
            choice = next(
                item
                for item in accounts
                if item.text == "personal · personal@example.test"
            )
            choice.action(None, None)
            self.app.request.assert_called_with(
                {"Codex": "codex", "Claude": "claude", "Antigravity": "agy"}[provider],
                "personal",
            )
            self.assertTrue(any("resets" in item.text for item in accounts))
            self.assertFalse(
                any(
                    "Plan:" in item.text or "Credits:" in item.text for item in accounts
                )
            )

    def test_model_specific_claude_limits_stay_in_details_without_crowding_main_menu(
        self,
    ):
        self.app.data["claude"]["usage"]["buckets"].append(
            bucket("Claude Opus", (5, 10))
        )
        self.assertEqual(
            _quota_summary("claude", self.app.data["claude"]),
            ["5h 100% left · Week 87% left"],
        )
        provider = next(
            item
            for item in self.app.menu().items
            if isinstance(item, Item) and item.text == "Claude · work"
        )
        self.assertTrue(
            any(
                "Claude Opus" in item.text
                for item in provider.action.items
                if isinstance(item, Item)
            )
        )

    def test_signin_message_is_clickable_in_main_menu_and_submenu(self):
        self.app.data["claude"]["usage"] = {
            "buckets": [],
            "error": "Claude profile work needs sign-in.",
        }
        items = [item for item in self.app.menu().items if isinstance(item, Item)]
        self.assertIn("Sign in to work…", [item.text for item in items])
        self.assertNotIn("Sign in to work", [item.text for item in items])
        status = next(item for item in items if item.text == "Sign in to work…")
        self.assertTrue(status.options["enabled"])
        status.action(None, None)
        self.app.sign_in.assert_called_once_with("claude", "work")

        provider = next(
            item
            for item in self.app.menu().items
            if isinstance(item, Item) and item.text == "Claude · work"
        )
        command = next(
            item
            for item in provider.action.items
            if isinstance(item, Item) and item.text == "Run switch_it claude login work"
        )
        self.assertTrue(command.options["enabled"])
        command.action(None, None)
        self.assertEqual(self.app.sign_in.call_count, 2)
        self.assertEqual(self.app.sign_in.call_args_list[0].args, ("claude", "work"))
        self.assertEqual(self.app.sign_in.call_args_list[1].args, ("claude", "work"))

    def test_keychain_message_is_clickable_in_main_menu_and_submenu(self):
        self.app.allow_keychain = Mock()
        self.app.data["claude"]["usage"] = {
            "buckets": [],
            "error": "Allow Claude profile access in Keychain to see usage.",
        }
        with patch.object(tray.sys, "platform", "darwin"):
            items = [item for item in self.app.menu().items if isinstance(item, Item)]
            status = next(
                item for item in items if item.text == "Allow Keychain access…"
            )
            self.assertTrue(status.options["enabled"])
            status.action(None, None)
            provider = next(item for item in items if item.text == "Claude · work")
            command = next(
                item
                for item in provider.action.items
                if isinstance(item, Item) and item.text == "Allow Keychain access…"
            )
            command.action(None, None)
            self.assertEqual(self.app.allow_keychain.call_count, 2)
            self.app.busy = True
            items = [item for item in self.app.menu().items if isinstance(item, Item)]
            status = next(
                item for item in items if item.text == "Allow Keychain access…"
            )
            self.assertFalse(status.options["enabled"])
        with patch.object(tray.sys, "platform", "linux"):
            items = [item for item in self.app.menu().items if isinstance(item, Item)]
            status = next(
                item for item in items if item.text == "Allow Keychain access"
            )
            self.assertIsNone(status.action)

    def test_allow_keychain_queues_one_request_and_marks_busy(self):
        app = object.__new__(TrayApp)
        app.busy = False
        app.stopping = threading.Event()
        app.commands = queue.Queue()
        app.refresh_menu = Mock()
        app.allow_keychain()
        app.allow_keychain()
        self.assertTrue(app.busy)
        self.assertIn("Always Allow", app.message)
        self.assertEqual(app.commands.get_nowait(), tray.KEYCHAIN_COMMAND)
        self.assertTrue(app.commands.empty())

    def test_antigravity_signin_uses_its_own_login_command(self):
        self.app.data["agy"]["usage"] = {
            "buckets": [],
            "error": "Sign in with agy login to see Antigravity usage.",
        }
        items = [item for item in self.app.menu().items if isinstance(item, Item)]
        status = next(item for item in items if item.text == "Sign in to work…")
        status.action(None, None)
        provider = next(
            item
            for item in self.app.menu().items
            if isinstance(item, Item) and item.text == "Antigravity · work"
        )
        command = next(
            item
            for item in provider.action.items
            if isinstance(item, Item) and item.text == "Run switch_it agy login work"
        )
        command.action(None, None)
        self.assertEqual(self.app.sign_in.call_count, 2)
        self.assertEqual(self.app.sign_in.call_args_list[0].args, ("agy", "work"))
        self.assertEqual(self.app.sign_in.call_args_list[1].args, ("agy", "work"))

    def test_codex_signin_is_disabled_because_it_has_no_relogin_command(self):
        self.app.data["codex"]["usage"] = {
            "buckets": [],
            "error": "Sign in to Codex to see usage.",
        }
        items = [item for item in self.app.menu().items if isinstance(item, Item)]
        status = next(item for item in items if item.text == "Sign in required")
        self.assertIsNone(status.action)
        self.assertFalse(status.options["enabled"])
        provider = next(
            item
            for item in self.app.menu().items
            if isinstance(item, Item) and item.text == "Codex · work"
        )
        self.assertIn(
            "Sign in required",
            [item.text for item in provider.action.items if isinstance(item, Item)],
        )

    def test_busy_menu_disables_signin_actions(self):
        self.app.busy = True
        self.app.message = "Refreshing…"
        self.app.data["claude"]["usage"] = {
            "buckets": [],
            "error": "Claude profile work needs sign-in.",
        }
        items = [item for item in self.app.menu().items if isinstance(item, Item)]
        status = next(item for item in items if item.text == "Sign in to work…")
        self.assertFalse(status.options["enabled"])
        provider = next(item for item in items if item.text == "Claude · work")
        command = next(
            item
            for item in provider.action.items
            if isinstance(item, Item) and item.text == "Run switch_it claude login work"
        )
        self.assertFalse(command.options["enabled"])

    def test_about_opens_a_window_for_each_platform(self):
        items = [item for item in self.app.menu().items if isinstance(item, Item)]
        about = next(item for item in items if item.text == "About Switch-it…")
        self.app.on_ui = Mock()
        self.app.notify = Mock()
        with patch.object(tray.sys, "platform", "darwin"):
            about.action(None, about)
        self.app.on_ui.assert_called_once_with(tray._show_macos_about)
        with (
            patch.object(tray.sys, "platform", "win32"),
            patch.object(tray, "_show_windows_about") as windows,
        ):
            about.action(None, about)
        windows.assert_called_once_with()
        with (
            patch.object(tray.sys, "platform", "linux"),
            patch.object(tray.shutil, "which", return_value="/usr/bin/zenity"),
            patch.object(tray.subprocess, "Popen") as popen,
        ):
            about.action(None, about)
        command = popen.call_args.args[0]
        self.assertEqual(command[:2], ["/usr/bin/zenity", "--info"])
        self.assertEqual(
            command[command.index("--window-icon") + 1], "switch-it"
        )
        self.assertIn("Made with ♥ in Stuttgart", command[-1])
        self.app.notify.assert_not_called()
        with (
            patch.object(tray.sys, "platform", "linux"),
            patch.object(tray.shutil, "which", return_value=None),
        ):
            about.action(None, about)
        title, text = self.app.notify.call_args.args
        self.assertEqual(title, "About Switch-it")
        for line in ("Selcuk Sarikoz", "selcuksarikozde@gmail.com", "Stuttgart"):
            self.assertIn(line, text)

    def test_busy_menu_disables_account_switches_and_uses_one_progress_row(self):
        self.app.busy, self.app.message = True, "Refreshing…"
        items = [item for item in self.app.menu().items if isinstance(item, Item)]
        self.assertEqual([item.text for item in items].count("Refreshing…"), 1)
        progress = next(item for item in items if item.text == "Refreshing…")
        self.assertFalse(progress.options["enabled"])
        for provider in (item for item in items if isinstance(item.action, Menu)):
            for account in provider.action.items:
                if isinstance(account, Item) and callable(account.action):
                    self.assertFalse(account.options["enabled"])

    def test_switch_errors_still_have_a_visible_message(self):
        self.app.message = "Switch failed. Refresh and retry."
        self.assertIn(
            self.app.message,
            [item.text for item in self.app.menu().items if isinstance(item, Item)],
        )

    def test_alarm_menu_toggles_thresholds_for_selected_accounts(self):
        alarms = next(
            item
            for item in self.app.menu().items
            if isinstance(item, Item) and item.text == "Alarms"
        )
        groups = [item for item in alarms.action.items if isinstance(item, Item)]
        self.assertEqual(
            [group.text for group in groups],
            ["Codex · work", "Claude · work", "Antigravity · work"],
        )
        choices = [item for item in groups[0].action.items if isinstance(item, Item)]
        self.assertEqual(
            [choice.text for choice in choices],
            [
                "Alert at ≤ 50%",
                "Alert at ≤ 25%",
                "Alert at ≤ 10%",
                "Alert at ≤ 5%",
            ],
        )
        self.assertTrue(all(not choice.is_checked() for choice in choices))

        choices[1].action(None, None)
        self.assertEqual(self.app.alarms.thresholds("codex", "work"), {25})
        self.app.icon.update_menu.assert_called_once()
        refreshed = next(
            item
            for item in self.app.menu().items
            if isinstance(item, Item) and item.text == "Alarms"
        )
        codex = next(
            item
            for item in refreshed.action.items
            if isinstance(item, Item) and item.text == "Codex · work"
        )
        codex_choices = [item for item in codex.action.items if isinstance(item, Item)]
        self.assertEqual(
            [choice.is_checked() for choice in codex_choices],
            [False, True, False, False],
        )
        codex_choices[1].action(None, None)
        self.assertEqual(self.app.alarms.thresholds("codex", "work"), set())

    def test_alarm_menu_asks_for_selected_account_first(self):
        for provider in ("codex", "claude", "agy"):
            for row in self.app.data[provider]["accounts"]:
                row["selected"] = False
        alarms = next(
            item
            for item in self.app.menu().items
            if isinstance(item, Item) and item.text == "Alarms"
        )
        children = [item for item in alarms.action.items if isinstance(item, Item)]
        self.assertEqual(len(children), 1)
        self.assertEqual(children[0].text, "Select an account first")
        self.assertFalse(children[0].options["enabled"])

    def test_alarm_toggle_shows_notification_when_current_quota_is_low(self):
        self.app.data["codex"]["usage"]["buckets"] = [
            {
                "name": "codex",
                "plan": None,
                "credits": None,
                "windows": [
                    {
                        "window": "primary",
                        "duration_minutes": 300,
                        "remaining_percent": 8,
                        "resets_at": None,
                    }
                ],
            }
        ]
        self.app.toggle_alarm("codex", "work", 10)
        self.assertEqual(
            self.app.icon.notify.call_args,
            call(
                "5h 8% left (alarm threshold: 10%)",
                "Quota alert · Codex · work",
            ),
        )

    def test_alarm_toggle_reports_save_failure_without_crashing(self):
        with patch.object(self.app.alarms, "toggle", side_effect=OSError("disk full")):
            self.app.toggle_alarm("codex", "work", 25)
        self.assertEqual(self.app.message, "disk full")
        self.app.icon.notify.assert_called_once_with("disk full", "Alarm not saved")
        self.app.icon.update_menu.assert_called_once()

    def test_quota_summary_marks_only_ten_percent_or_less(self):
        self.app.data["codex"]["usage"]["buckets"] = [
            bucket("codex", (10, 10.1)),
        ]
        self.assertEqual(
            _quota_summary("codex", self.app.data["codex"]),
            ["⚠ 5h 10% left · Week 10.1% left"],
        )
        self.app.data["codex"]["usage"]["buckets"] = [
            bucket("codex", (11, 0)),
        ]
        self.assertEqual(
            _quota_summary("codex", self.app.data["codex"]),
            ["5h 11% left · ⚠ Week 0% left"],
        )

    def test_quota_summary_skips_empty_buckets_and_formats_custom_windows(self):
        state = {
            "accounts": [],
            "usage": {
                "error": None,
                "buckets": [
                    {"name": "empty", "windows": []},
                    {
                        "name": "custom",
                        "windows": [
                            {
                                "window": "primary",
                                "duration_minutes": None,
                                "remaining_percent": 50,
                            },
                            {
                                "window": "burst",
                                "duration_minutes": 90,
                                "remaining_percent": 40,
                            },
                        ],
                    },
                ],
            },
        }
        self.assertEqual(
            _quota_summary("claude", state),
            ["custom · 90m 40% left · primary 50% left"],
        )
        self.assertEqual(
            _quota_summary("codex", state),
            ["custom · 90m 40% left · primary 50% left"],
        )
        state["usage"]["buckets"] = [state["usage"]["buckets"][1]]
        self.assertEqual(
            _quota_summary("codex", state),
            ["90m 40% left · primary 50% left"],
        )
        state["usage"]["buckets"] = [{"name": "empty", "windows": []}]
        self.assertEqual(_quota_summary("codex", state), ["Usage unavailable"])

    def test_antigravity_bucket_names_are_shortened_in_summary(self):
        self.app.data["agy"]["usage"]["buckets"].append(
            bucket("Other models", (75, 25))
        )
        self.assertEqual(
            _quota_summary("agy", self.app.data["agy"]),
            [
                "Gemini · 5h 100% left · Week 61.2% left",
                "Claude/GPT · 5h 100% left · Week 50% left",
                "Other models · 5h 75% left · Week 25% left",
            ],
        )

    def test_usage_status_covers_every_known_error_category(self):
        def state(error, selected=True):
            return {
                "accounts": [
                    {
                        "name": "work",
                        "email": "work@example.test",
                        "selected": selected,
                    }
                ],
                "usage": {"buckets": [], "error": error},
            }

        cases = (
            ("codex", "Choose Refresh usage to fetch limits.", True, "Loading usage…"),
            (
                "claude",
                "Select a Claude profile to see usage.",
                True,
                "Choose an account",
            ),
            (
                "codex",
                "API-key logins have no subscription quota.",
                True,
                "No subscription quota",
            ),
            (
                "claude",
                "Claude profile 'work' login expired.",
                True,
                "Sign in to work",
            ),
            (
                "claude",
                "Claude profile 'work' needs sign-in.",
                True,
                "Sign in to work",
            ),
            (
                "claude",
                "Claude profile 'work' needs sign-in.",
                False,
                "Sign in required",
            ),
            (
                "agy",
                "Sign in with agy login to see Antigravity usage.",
                True,
                "Sign in to work",
            ),
            ("codex", "Sign in to Codex to see usage.", True, "Sign in required"),
            (
                "claude",
                "Allow Claude profile access in Keychain to see usage.",
                True,
                "Allow Keychain access",
            ),
            (
                "claude",
                "Claude usage is rate limited. Wait a few minutes.",
                True,
                "Usage temporarily limited",
            ),
            (
                "claude",
                "Claude profile changed during refresh. Refresh again.",
                True,
                "Account changed · refresh",
            ),
            ("codex", "Something unexpected happened.", True, "Usage unavailable"),
            ("codex", None, True, "Usage unavailable"),
        )
        for provider, error, selected, expected in cases:
            with self.subTest(error=error, selected=selected):
                self.assertEqual(
                    _usage_status(provider, state(error, selected)), expected
                )

    def test_sign_in_profile_only_returns_selected_login_profiles(self):
        def state(selected=True, error="needs sign-in"):
            return {
                "accounts": [
                    {
                        "name": "work",
                        "email": "work@example.test",
                        "selected": selected,
                    }
                ],
                "usage": {"buckets": [], "error": error},
            }

        self.assertEqual(_sign_in_profile("claude", state()), "work")
        self.assertEqual(_sign_in_profile("agy", state()), "work")
        self.assertIsNone(_sign_in_profile("codex", state()))
        self.assertIsNone(_sign_in_profile("claude", state(selected=False)))
        self.assertIsNone(_sign_in_profile("claude", state(error=None)))
        self.assertIsNone(_sign_in_profile("claude", state(error="rate limited")))
        expired = state(error="login expired")
        self.assertEqual(_sign_in_profile("claude", expired), "work")

    def test_missing_state_rows_remain_visible_as_disabled_information(self):
        for provider in ("codex", "claude", "agy"):
            self.app.data[provider]["error"] = "Account data could not be read."
            self.app.data[provider]["accounts"] = []
            self.app.data[provider]["current"] = "unsaved@example.test"
        items = [item for item in self.app.menu().items if isinstance(item, Item)]
        provider_items = [
            item for item in items if item.text in ("Codex", "Claude", "Antigravity")
        ]
        for provider in provider_items:
            child = [item for item in provider.action.items if isinstance(item, Item)]
            texts = [item.text for item in child]
            self.assertIn("Accounts unavailable", texts)
            self.assertIn("No saved accounts", texts)
            if provider.text != "Claude":
                self.assertIn("unsaved@example.test", texts)
