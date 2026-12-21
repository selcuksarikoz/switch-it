"""Read quota using Antigravity's own usage subcommand, with no model turn."""

import json
import math
import subprocess
from datetime import datetime


class UsageUnavailable(ValueError):
    """Public, redacted quota error."""


def normalize_limits(result):
    if (
        not isinstance(result, dict)
        or result.get("status") != "SUCCESS"
        or result.get("num_turns") != 0
    ):
        raise UsageUnavailable("Antigravity returned an unsupported usage response.")
    command = result.get("command")
    if not isinstance(command, dict) or command.get("name") != "usage":
        raise UsageUnavailable("Antigravity returned an unsupported usage response.")
    data = command.get("data")
    groups = data.get("groups") if isinstance(data, dict) else None
    if not isinstance(groups, list):
        raise UsageUnavailable("Antigravity returned no quota groups.")
    buckets = []
    for group in groups:
        if not isinstance(group, dict) or not isinstance(group.get("buckets"), list):
            continue
        windows = []
        for value in group["buckets"]:
            if not isinstance(value, dict):
                continue
            fraction = value.get("remaining_fraction")
            if (
                isinstance(fraction, bool)
                or not isinstance(fraction, (int, float))
                or not math.isfinite(fraction)
                or not 0 <= fraction <= 1
            ):
                continue
            window = value.get("window")
            if not isinstance(window, str) or not window:
                continue
            reset = None
            if isinstance(value.get("reset_time"), str):
                try:
                    date = datetime.fromisoformat(value["reset_time"])
                    if date.tzinfo is not None:
                        reset = int(date.timestamp())
                except (ValueError, OverflowError, OSError):
                    pass
            windows.append(
                {
                    "window": window,
                    "remaining_percent": round(fraction * 100, 1),
                    "duration_minutes": {"5h": 300, "weekly": 10080}.get(window),
                    "resets_at": reset,
                }
            )
        if windows:
            name = group.get("name")
            buckets.append(
                {
                    "name": name if isinstance(name, str) and name else "Antigravity",
                    "plan": None,
                    "credits": None,
                    "windows": windows,
                }
            )
    if not buckets:
        raise UsageUnavailable("No Antigravity quota windows returned for this login.")
    return buckets


def agy_limits(timeout=20):
    flags = (
        subprocess.CREATE_NO_WINDOW if hasattr(subprocess, "CREATE_NO_WINDOW") else 0
    )
    try:
        result = subprocess.run(
            ["agy", "usage", "--json"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=timeout,
            creationflags=flags,
            check=False,
        )
    except FileNotFoundError:
        raise UsageUnavailable("Install Antigravity CLI (agy) to see usage.") from None
    except subprocess.TimeoutExpired:
        raise UsageUnavailable(
            "Antigravity usage timed out. Refresh to retry."
        ) from None
    except UnicodeError:
        raise UsageUnavailable(
            "Antigravity returned an unsupported usage response."
        ) from None
    if result.returncode:
        # Match only known categories; provider errors may contain private data.
        text = (result.stdout + result.stderr).lower()
        if "sign in" in text or "not logged in" in text:
            raise UsageUnavailable("Sign in with agy login to see Antigravity usage.")
        if "unknown subcommand" in text or "unknown flag" in text:
            raise UsageUnavailable(
                "Update Antigravity CLI to v1.5.22 or later to see usage."
            )
        if "api key" in text:
            raise UsageUnavailable(
                "API-key logins have no Antigravity subscription quota."
            )
        raise UsageUnavailable(
            "Antigravity usage unavailable. Check login and connection."
        )
    try:
        payload = json.loads(result.stdout)
    except (ValueError, UnicodeError):
        raise UsageUnavailable(
            "Antigravity returned an unsupported usage response."
        ) from None
    return normalize_limits(payload)
