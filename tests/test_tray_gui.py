"""Opt-in macOS runloop smoke test: SWITCH_IT_GUI_TEST=1 with tray dependencies."""

import copy
import os
import sys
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
        switched = copy.deepcopy(data)
        switched["codex"]["accounts"][0]["selected"] = False
        switched["codex"]["accounts"][1]["selected"] = True
        switched["codex"]["current"] = "personal@example.test"
        from switch_it_lib.alarms import AlarmStore

        with (
            patch(
                "switch_it_lib.tray.snapshot", side_effect=[data, data, switched]
            ) as refresh,
            patch("switch_it_lib.tray.codex.run", return_value=0) as switch,
            patch(
                "switch_it_lib.tray.AlarmStore",
                return_value=AlarmStore(Path(os.devnull)),
            ),
        ):
            app = TrayApp(pystray, _image(), 120)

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

            click = threading.Timer(1, lambda: app.on_ui(choose_personal))
            timer = threading.Timer(3, lambda: app.on_ui(app.quit))
            click.start()
            timer.start()
            try:
                app.run()
            finally:
                click.cancel()
                timer.cancel()
            self.assertEqual(refresh.call_count, 3)
            switch.assert_called_once_with(["use", "personal", "--no-start"])
            self.assertEqual(app.message, "Selected Codex: personal")
            self.assertTrue(app.data["codex"]["accounts"][1]["selected"])
            self.assertFalse(app.worker.is_alive())
            from AppKit import NSApplication, NSApplicationActivationPolicyAccessory

            self.assertEqual(
                NSApplication.sharedApplication().activationPolicy(),
                NSApplicationActivationPolicyAccessory,
            )
            self.assertTrue(app.icon._icon_image.isTemplate())
