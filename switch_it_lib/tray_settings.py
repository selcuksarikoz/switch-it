"""Persist the optional provider summary shown beside the menu bar icon."""

import json
import os
from pathlib import Path

from .common import write_json
from .constants import (
    CLAUDE_DATA_DEFAULT,
    DIR_MODE,
    PROVIDERS,
    SWITCH_IT_DATA_DIR,
    XDG_DATA_HOME_ENV,
)

TRAY_SETTINGS_PATH = (
    Path(os.environ.get(XDG_DATA_HOME_ENV, CLAUDE_DATA_DEFAULT)).expanduser()
    / SWITCH_IT_DATA_DIR
    / "tray.json"
)


class TraySettings:
    def __init__(self, path=None):
        self.path = Path(TRAY_SETTINGS_PATH if path is None else path)
        self.provider = None
        try:
            payload = json.loads(self.path.read_text())
        except (OSError, ValueError):
            return
        if isinstance(payload, dict) and payload.get("provider") in PROVIDERS:
            self.provider = payload["provider"]

    def select(self, provider):
        if provider is not None and provider not in PROVIDERS:
            raise ValueError("Invalid menu bar provider.")
        self.path.parent.mkdir(mode=DIR_MODE, parents=True, exist_ok=True)
        write_json(self.path, {"provider": provider})
        self.provider = provider
