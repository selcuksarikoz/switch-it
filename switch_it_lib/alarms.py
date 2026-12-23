"""Persistent quota alarms and notification text for the tray app."""

import json
import math
import os
from pathlib import Path

from .common import write_json
from .constants import (
    ALARMS_FILE,
    CLAUDE_DATA_DEFAULT,
    DIR_MODE,
    PROVIDER_LABELS,
    PROVIDERS,
    SWITCH_IT_DATA_DIR,
    XDG_DATA_HOME_ENV,
)
from .desktop import reset_label, window_label

ALARMS_PATH = (
    Path(os.environ.get(XDG_DATA_HOME_ENV, CLAUDE_DATA_DEFAULT)).expanduser()
    / SWITCH_IT_DATA_DIR
    / ALARMS_FILE
)
_KEY_SEPARATOR = "\x1f"
# Providers report reset times that drift by a second or so between refreshes;
# a genuinely new quota cycle moves the reset by hours.
_RESET_TOLERANCE_SECONDS = 3600
# Saved profile names cannot contain '@', so this cannot collide with a name.
ACTIVE_LOGIN = "@active"


def active_account(state):
    """Resolve named profiles, unsaved logins and successful anonymous usage alike."""
    for row in state.get("accounts") or []:
        if (
            isinstance(row, dict)
            and row.get("selected")
            and isinstance(row.get("name"), str)
            and row["name"]
        ):
            return row["name"]
    current = state.get("current")
    if isinstance(current, str) and current.strip():
        return current
    usage = state.get("usage")
    if (
        isinstance(usage, dict)
        and not usage.get("error")
        and isinstance(usage.get("buckets"), list)
        and usage["buckets"]
    ):
        return ACTIVE_LOGIN
    return None


def account_label(account):
    return "Active login" if account == ACTIVE_LOGIN else account


def _normalize_threshold(value):
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
    ):
        return None
    value = round(float(value), 1)
    if not 0 < value <= 100:
        return None
    return int(value) if value.is_integer() else value


def _parse_alarm(entry):
    if not isinstance(entry, dict):
        return None
    provider = entry.get("provider")
    account = entry.get("account")
    threshold = _normalize_threshold(entry.get("threshold"))
    if provider not in PROVIDERS or not isinstance(account, str) or not account:
        return None
    if threshold is None:
        return None
    return provider, account, threshold


def _window_name(provider, bucket, window):
    label = "Week" if window["duration_minutes"] == 10080 else window_label(window)
    name = bucket.get("name") or ""
    if provider == "agy":
        name = {
            "Gemini Models": "Gemini",
            "Claude and GPT models": "Claude/GPT",
        }.get(name, name)
        return f"{name} {label}" if name else label
    if provider == "claude":
        if name in ("Claude session", "Claude weekly"):
            return label
        return f"{name} {label}" if name else label
    if name and name.lower() != "codex":
        return f"{name} {label}"
    return label


def _same_cycle(previous, reset):
    """Whether a stored reset time and a fresh one describe the same cycle."""
    if previous is None or reset is None:
        # Without both reset times the cycle cannot be told apart; stay quiet
        # until the quota climbs back above the threshold.
        return True
    if isinstance(previous, bool) or not isinstance(previous, (int, float)):
        return False
    return abs(reset - previous) < _RESET_TOLERANCE_SECONDS


def _format_alert(provider, account, threshold, windows):
    parts = [
        (
            f"{_window_name(provider, bucket, window)} "
            f"{window['remaining_percent']:g}% left{reset_label(window)}"
        )
        for bucket, window in windows
    ]
    title = f"Quota alert · {PROVIDER_LABELS[provider]} · {account_label(account)}"
    message = " · ".join(parts) + f" (alarm threshold: {threshold:g}%)"
    return title, message


class AlarmStore:
    """Remember one global threshold and per-account quota notification cycles."""

    def __init__(self, path=None):
        self.path = Path(ALARMS_PATH if path is None else path)
        self.threshold = None
        self.fired = {}
        self.load()

    def load(self):
        try:
            payload = json.loads(self.path.read_text())
        except (OSError, ValueError):
            return
        if not isinstance(payload, dict):
            return
        if "threshold" in payload:
            self.threshold = _normalize_threshold(payload["threshold"])
        else:
            # Preserve the earliest enabled alert when migrating account rules.
            entries = payload.get("alarms", [])
            if isinstance(entries, list):
                thresholds = [
                    alarm[2] for entry in entries if (alarm := _parse_alarm(entry))
                ]
                self.threshold = max(thresholds, default=None)
        fired = payload.get("fired", {})
        if isinstance(fired, dict):
            self.fired = dict(fired)

    def save(self):
        self.path.parent.mkdir(mode=DIR_MODE, parents=True, exist_ok=True)
        write_json(
            self.path,
            {
                "threshold": self.threshold,
                "fired": dict(sorted(self.fired.items())),
            },
        )

    def select(self, threshold):
        value = _normalize_threshold(threshold)
        if threshold is not None and value is None:
            raise ValueError("Invalid alarm setting.")
        previous_threshold, previous_fired = self.threshold, dict(self.fired)
        self.threshold = value
        if value is None or value != previous_threshold:
            self.fired.clear()
        try:
            self.save()
        except OSError:
            self.threshold, self.fired = previous_threshold, previous_fired
            raise

    @staticmethod
    def _key(provider, account, threshold, bucket_name, window):
        return _KEY_SEPARATOR.join(
            (provider, account, f"{threshold:g}", str(bucket_name), str(window))
        )

    def check(self, data):
        alerts = []
        if self.threshold is None:
            if self.fired:
                self.fired.clear()
                self._save_quietly()
            return alerts
        threshold = self.threshold
        changed = False
        for provider in PROVIDERS:
            state = data.get(provider)
            if not isinstance(state, dict):
                continue
            account = active_account(state)
            if account is None:
                continue
            usage = state.get("usage")
            if not isinstance(usage, dict) or usage.get("error"):
                continue
            crossed = []
            for bucket in usage.get("buckets") or []:
                if not isinstance(bucket, dict):
                    continue
                bucket_name = bucket.get("name") or ""
                for window in bucket.get("windows") or []:
                    if not isinstance(window, dict):
                        continue
                    remaining = window.get("remaining_percent")
                    if (
                        isinstance(remaining, bool)
                        or not isinstance(remaining, (int, float))
                        or not math.isfinite(remaining)
                        or not 0 <= remaining <= 100
                    ):
                        continue
                    key = self._key(
                        provider, account, threshold, bucket_name, window.get("window")
                    )
                    if remaining > threshold:
                        if key in self.fired:
                            del self.fired[key]
                            changed = True
                        continue
                    reset = window.get("resets_at")
                    if (
                        isinstance(reset, bool)
                        or not isinstance(reset, (int, float))
                        or not math.isfinite(reset)
                    ):
                        reset = None
                    if key in self.fired and _same_cycle(self.fired[key], reset):
                        continue
                    self.fired[key] = reset
                    changed = True
                    crossed.append((bucket, window))
            if crossed:
                alerts.append(_format_alert(provider, account, threshold, crossed))
        if changed:
            self._save_quietly()
        return alerts

    def _save_quietly(self):
        try:
            self.save()
        except OSError:
            pass
