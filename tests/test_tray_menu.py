"""Exercise the tray's visible information and nested account actions, no GUI."""

import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from switch_it_lib.tray import TrayApp, _quota_summary


class Item:
    def __init__(self, text, action=None, **options):
        self.text, self.action, self.options = text, action, options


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
                "5h 68% · Week 79% left",
                "Claude · work",
                "5h 100% · Week 87% left",
                "Antigravity · work",
                "Gemini · 5h 100% · Week 61.2% left",
                "Claude/GPT · 5h 100% · Week 50% left",
                "Refresh",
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
            ["5h 100% · Week 87% left"],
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

    def test_signin_message_identifies_profile_and_exact_command_only_in_submenu(self):
        self.app.data["claude"]["usage"] = {
            "buckets": [],
            "error": "Claude profile work needs sign-in.",
        }
        texts = [item.text for item in self.app.menu().items if isinstance(item, Item)]
        self.assertIn("Sign in to work", texts)
        provider = next(
            item
            for item in self.app.menu().items
            if isinstance(item, Item) and item.text == "Claude · work"
        )
        self.assertIn(
            "Run switch_it claude login work",
            [item.text for item in provider.action.items if isinstance(item, Item)],
        )

    def test_busy_menu_disables_account_switches_and_uses_one_progress_row(self):
        self.app.busy, self.app.message = True, "Refreshing…"
        items = [item for item in self.app.menu().items if isinstance(item, Item)]
        self.assertEqual([item.text for item in items].count("Refreshing…"), 1)
        self.assertFalse(items[-2].options["enabled"])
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
