"""Opt-in macOS runloop smoke test: SWITCH_IT_GUI_TEST=1 with tray dependencies."""

import copy
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch


@unittest.skipUnless(
    os.environ.get("SWITCH_IT_GUI_TEST") == "1" and sys.platform == "darwin",
    "Requires an explicitly enabled macOS graphical session",
)
class TrayGuiTests(unittest.TestCase):
    def test_native_menu_runloop_refresh_and_quit(self):
        import pystray

        from switch_it_lib.tray import TrayApp, _image

        # All account data and usage are fakes, including automatic refresh.
        data = {
            "codex": {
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
                "usage": {"buckets": [], "error": "Fake quota for UI test"},
            },
            "claude": {
                "accounts": [],
                "error": None,
                "usage": {"buckets": [], "error": "Unavailable"},
            },
            "agy": {
                "accounts": [],
                "current": None,
                "error": None,
                "usage": {"buckets": [], "error": "Unavailable"},
            },
            "updated_at": "2026-01-01T12:34:56+00:00",
        }
        data["codex"]["usage"] = {
            "error": None,
            "buckets": [
                {
                    "name": "Codex",
                    "plan": None,
                    "credits": None,
                    "windows": [
                        {
                            "window": "primary",
                            "duration_minutes": 300,
                            "remaining_percent": 68,
                            "resets_at": None,
                        }
                    ],
                }
            ],
        }
        switched = copy.deepcopy(data)
        switched["codex"]["accounts"][0]["selected"] = False
        switched["codex"]["accounts"][1]["selected"] = True
        switched["codex"]["current"] = "personal@example.test"
        switched["codex"]["usage"]["buckets"][0]["windows"][0]["remaining_percent"] = 42
        refreshed = copy.deepcopy(switched)
        refreshed["codex"]["usage"]["buckets"][0]["windows"][0]["remaining_percent"] = (
            30
        )
        refreshed["updated_at"] = "2026-12-23T12:36:00+01:00"
        phase = {"data": data}

        def fake_snapshot(include_usage=False):
            return copy.deepcopy(phase["data"])

        def fake_switch(arguments):
            phase["data"] = switched
            return 0

        from switch_it_lib.alarms import AlarmStore
        from switch_it_lib.tray_settings import TraySettings

        with (
            tempfile.TemporaryDirectory() as temporary,
            patch("switch_it_lib.tray.snapshot", side_effect=fake_snapshot) as refresh,
            patch("switch_it_lib.tray.codex.run", side_effect=fake_switch) as switch,
            patch("switch_it_lib.tray.AlarmStore") as alarms_factory,
            patch("switch_it_lib.tray.TraySettings") as settings_factory,
        ):
            settings = TraySettings(Path(temporary) / "tray.json")
            alarm_store = AlarmStore(Path(temporary) / "alarms.json")
            alarms_factory.return_value = alarm_store
            settings.select("codex")
            settings_factory.return_value = settings
            # Short intervals exercise the actual worker timer without network calls.
            app = TrayApp(pystray, _image(), 0.2)
            initial = []
            after_switch = []
            observed = []
            tooltips = []

            def read_display():
                button = app.icon._status_item.button()
                return (
                    str(button.title()),
                    button.image().isTemplate(),
                    tuple(button.image().size()),
                )

            def check_choices():
                observed.append(read_display())
                tooltips.append(str(app.icon._status_item.button().toolTip()))
                alarms = next(
                    entry for entry in app.icon.menu.items if entry.text == "Alarms"
                ).submenu
                next(entry for entry in alarms.items if entry.text == "Alert at ≤ 5%")(
                    app.icon
                )
                for provider in ("Claude", "Antigravity", "Icon only"):
                    submenu = next(
                        entry
                        for entry in app.icon.menu.items
                        if entry.text == "Show beside icon"
                    ).submenu
                    next(entry for entry in submenu.items if entry.text == provider)(
                        app.icon
                    )
                    observed.append(read_display())

            def choose_personal():
                provider = next(
                    item
                    for item in app.icon.menu.items
                    if item.text.startswith("Codex ·")
                )
                entry = next(
                    item
                    for item in provider.submenu.items
                    if item.text.startswith("personal ·")
                )
                entry(app.icon)

            click = threading.Timer(0.8, lambda: app.on_ui(choose_personal))
            before = threading.Timer(
                0.35, lambda: app.on_ui(lambda: initial.append(read_display()))
            )
            switched_display = threading.Timer(
                1.1, lambda: app.on_ui(lambda: after_switch.append(read_display()))
            )
            # Change the fake backend, without requesting a refresh or opening the menu.
            backend_change = threading.Timer(
                1.4, lambda: app.on_ui(lambda: phase.update(data=refreshed))
            )
            choices = threading.Timer(2.1, lambda: app.on_ui(check_choices))
            timer = threading.Timer(3, lambda: app.on_ui(app.quit))
            before.start()
            click.start()
            switched_display.start()
            backend_change.start()
            choices.start()
            timer.start()
            try:
                app.run()
            finally:
                click.cancel()
                before.cancel()
                switched_display.cancel()
                backend_change.cancel()
                choices.cancel()
                timer.cancel()
            self.assertEqual(initial, [(" work · 5h 68%", True, (16.0, 16.0))])
            self.assertEqual(after_switch, [(" personal · 5h 42%", True, (16.0, 16.0))])
            self.assertEqual(
                observed,
                [
                    (" personal · 5h 30%", True, (16.0, 16.0)),
                    (" Usage unavailable", True, (16.0, 16.0)),
                    (" Usage unavailable", True, (16.0, 16.0)),
                    ("", True, (22.0, 22.0)),
                ],
            )
            self.assertIn("Updated 2026-12-23 12:36:00+01:00", tooltips[0])
            self.assertIsNone(TraySettings(settings.path).provider)
            self.assertEqual(AlarmStore(alarm_store.path).threshold, 5)
            self.assertGreaterEqual(refresh.call_count, 5)
            refresh.assert_any_call(include_usage=True)
            switch.assert_called_once_with(["use", "personal", "--no-start"])
            self.assertEqual(app.message, "Updated")
            self.assertTrue(app.data["codex"]["accounts"][1]["selected"])
            self.assertFalse(app.worker.is_alive())
            from AppKit import NSApplication, NSApplicationActivationPolicyAccessory

            self.assertEqual(
                NSApplication.sharedApplication().activationPolicy(),
                NSApplicationActivationPolicyAccessory,
            )
            self.assertTrue(app.icon._icon_image.isTemplate())
