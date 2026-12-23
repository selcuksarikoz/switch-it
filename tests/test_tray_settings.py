"""Menu bar preferences survive restarts without changing after a failed save."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from switch_it_lib import tray_settings
from switch_it_lib.tray_settings import TraySettings


class TraySettingsTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / "nested" / "tray.json"

    def test_default_and_invalid_files_use_icon_only(self):
        with patch.object(tray_settings, "TRAY_SETTINGS_PATH", self.path):
            self.assertIsNone(TraySettings().provider)
        self.path.parent.mkdir()
        for value in (
            "invalid json",
            "[]",
            "null",
            "{}",
            '{"provider": []}',
            '{"provider": "unknown"}',
        ):
            with self.subTest(value=value):
                self.path.write_text(value)
                self.assertIsNone(TraySettings(self.path).provider)

    def test_each_provider_and_icon_only_survive_restart(self):
        settings = TraySettings(self.path)
        for provider in ("codex", "claude", "agy", None):
            with self.subTest(provider=provider):
                settings.select(provider)
                self.assertEqual(settings.provider, provider)
                self.assertEqual(TraySettings(self.path).provider, provider)
                self.assertEqual(
                    json.loads(self.path.read_text()), {"provider": provider}
                )
                self.assertFalse(self.path.stat().st_mode & 0o077)

    def test_invalid_choice_and_failed_save_preserve_last_selection(self):
        settings = TraySettings(self.path)
        settings.select("claude")
        with self.assertRaisesRegex(ValueError, "Invalid menu bar provider"):
            settings.select("unknown")
        with (
            patch.object(tray_settings, "write_json", side_effect=OSError("Read-only")),
            self.assertRaises(OSError),
        ):
            settings.select("codex")
        self.assertEqual(settings.provider, "claude")
        self.assertEqual(TraySettings(self.path).provider, "claude")
