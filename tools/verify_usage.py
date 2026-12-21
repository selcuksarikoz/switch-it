"""Compare live source percentages/reset times with the app's public snapshot.

No prompts, account switches, third-party packages, emails or credentials are
emitted. Exit 2 means at least one provider could not be verified live.
"""

import json
import sys
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from switch_it_lib import agy_usage, claude_usage, desktop, usage


def timestamp(value):
    if not value:
        return None
    return int(datetime.fromisoformat(value).timestamp())


def expected_windows(provider, raw):
    if provider == "codex":
        buckets = raw.get("rateLimitsByLimitId") or {"codex": raw.get("rateLimits")}
        return [
            (
                bucket.get("limitName") or key,
                window,
                round(max(0, min(100, 100 - bucket[window]["usedPercent"])), 1),
                bucket[window].get("resetsAt"),
            )
            for key, bucket in buckets.items()
            if isinstance(bucket, dict)
            for window in ("primary", "secondary")
            if isinstance(bucket.get(window), dict)
        ]
    if provider == "agy":
        return [
            (
                group["name"],
                window["window"],
                round(100 * window["remaining_fraction"], 1),
                timestamp(window.get("reset_time")),
            )
            for group in raw["command"]["data"]["groups"]
            for window in group["buckets"]
        ]
    labels = {
        "five_hour": "Claude session",
        "seven_day": "Claude weekly",
        "seven_day_opus": "Claude Opus",
        "seven_day_sonnet": "Claude Sonnet",
        "seven_day_oauth_apps": "Claude OAuth apps",
    }
    return [
        (
            label,
            key,
            round(max(0, min(100, 100 - raw[key]["utilization"])), 1),
            timestamp(raw[key].get("resets_at")),
        )
        for key, label in labels.items()
        if isinstance(raw.get(key), dict)
    ]


def main():
    sources = {}

    def capture(provider, original):
        def normalize(raw, *args, **kwargs):
            sources[provider] = expected_windows(provider, raw)
            return original(raw, *args, **kwargs)

        return normalize

    with (
        patch.object(
            usage, "normalize_limits", capture("codex", usage.normalize_limits)
        ),
        patch.object(
            claude_usage,
            "normalize_limits",
            capture("claude", claude_usage.normalize_limits),
        ),
        patch.object(
            agy_usage, "normalize_limits", capture("agy", agy_usage.normalize_limits)
        ),
    ):
        data = desktop.snapshot(include_usage=True)
    report = {"checked_at": data["updated_at"], "providers": {}}
    for provider in ("codex", "claude", "agy"):
        state = data[provider]["usage"]
        actual = [
            (
                bucket["name"],
                window["window"],
                window["remaining_percent"],
                window["resets_at"],
            )
            for bucket in state["buckets"]
            for window in bucket["windows"]
        ]
        if state["error"]:
            result = {"status": "blocked", "reason": state["error"]}
        elif not actual or provider not in sources:
            result = {"status": "failed", "reason": "No source windows captured."}
        elif actual != sources[provider]:
            result = {"status": "failed", "reason": "Source and display values differ."}
        else:
            result = {
                "status": "verified_live",
                "matched_windows": len(actual),
                "display": desktop.quota_lines(state),
            }
        report["providers"][provider] = result
    output = Path(__file__).resolve().parents[1] / "dist/usage-verification.json"
    output.parent.mkdir(exist_ok=True)
    output.write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report, indent=2))
    print("Public verification report: " + str(output))
    return (
        0
        if all(
            value["status"] == "verified_live" for value in report["providers"].values()
        )
        else 2
    )


if __name__ == "__main__":
    sys.exit(main())
