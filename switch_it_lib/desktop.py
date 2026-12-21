"""Account snapshot shared by the tray and a dependency-free status command."""

import json
from dataclasses import asdict
from datetime import datetime

from . import agy, claude, codex
from .agy_usage import UsageUnavailable as AgyUsageUnavailable
from .agy_usage import agy_limits
from .claude_usage import UsageUnavailable, claude_limits, selected_profile
from .constants import COLORS
from .ui import Account, ArgumentParser, clean, color, notice, show_accounts
from .usage import codex_limits


def _current_auth():
    try:
        return codex.current_auth()
    except OSError:
        return None


def _agy_current_auth():
    try:
        return agy.current_auth()
    except (ValueError, OSError):
        return None


def snapshot(include_usage=False):
    result = {}
    for provider, rows in (
        ("codex", codex.account_rows),
        ("claude", claude.account_rows),
        ("agy", agy.account_rows),
    ):
        try:
            accounts = [asdict(row) for row in rows()]
            result[provider] = {"accounts": accounts, "error": None}
        except (ValueError, OSError, AttributeError):
            result[provider] = {
                "accounts": [],
                "error": "Account data could not be read.",
            }
    current = _current_auth()
    result["codex"]["current"] = codex.label(current) if current else None
    usage = {"buckets": [], "error": "Choose Refresh usage to fetch limits."}
    if include_usage:
        if not current:
            usage["error"] = "Sign in to Codex to see usage."
        elif codex.api_key_only(current):
            usage["error"] = "API-key logins have no subscription quota."
        else:
            before = codex.identity(current)
            try:
                codex.ensure_file_storage()
                usage = {"buckets": codex_limits(), "error": None}
            except (ValueError, OSError):
                usage = {
                    "buckets": [],
                    "error": "Usage unavailable. Check login, connection and Codex version.",
                }
            if before != codex.identity(_current_auth()):
                # Never attach the outgoing account's usage to the new account.
                usage = {
                    "buckets": [],
                    "error": "Account changed during refresh. Refresh again.",
                }
                result = snapshot()
    result["codex"]["usage"] = usage
    usage = {"buckets": [], "error": "Choose Refresh usage to fetch limits."}
    if include_usage:
        try:
            directory = selected_profile()
            if directory is None:
                raise UsageUnavailable("Select a Claude profile to see usage.")
            usage = {"buckets": claude_limits(directory), "error": None}
            result["claude"]["accounts"] = [
                asdict(row) for row in claude.account_rows()
            ]
            if directory != selected_profile():
                result["claude"] = snapshot()["claude"]
                raise UsageUnavailable(
                    "Claude profile changed during refresh. Refresh again."
                )
        except UsageUnavailable as error:
            usage = {"buckets": [], "error": str(error)}
        except (ValueError, OSError):
            usage = {
                "buckets": [],
                "error": "Claude usage unavailable. Check this profile's login and connection.",
            }
    result["claude"]["usage"] = usage
    agy_current = _agy_current_auth()
    result["agy"]["current"] = agy.label(agy_current) if agy_current else None
    usage = {"buckets": [], "error": "Choose Refresh usage to fetch limits."}
    if include_usage:
        before = agy.identity(agy_current)
        try:
            usage = {"buckets": agy_limits(), "error": None}
        except AgyUsageUnavailable as error:
            usage = {"buckets": [], "error": str(error)}
        except (ValueError, OSError):
            usage = {
                "buckets": [],
                "error": "Antigravity usage unavailable. Check login and connection.",
            }
        if before != agy.identity(_agy_current_auth()):
            result["agy"] = snapshot()["agy"]
            usage = {
                "buckets": [],
                "error": "Antigravity account changed during refresh. Refresh again.",
            }
    result["agy"]["usage"] = usage
    result["updated_at"] = datetime.now().astimezone().isoformat(timespec="seconds")
    return result


def window_label(window):
    minutes = window["duration_minutes"]
    return (
        f"{minutes // 1440}d"
        if minutes and minutes % 1440 == 0
        else f"{minutes // 60}h"
        if minutes and minutes % 60 == 0
        else f"{minutes}m"
        if minutes
        else window["window"]
    )


def reset_label(window):
    if window["resets_at"] is not None:
        try:
            date = datetime.fromtimestamp(window["resets_at"]).astimezone()
            return date.strftime(" · resets %a %H:%M")
        except (ValueError, OSError, OverflowError):
            pass
    return ""


def quota_lines(usage):
    if usage["error"]:
        return [usage["error"]]
    lines = []
    for bucket in usage["buckets"]:
        if bucket["plan"]:
            lines.append(f"Plan: {bucket['plan']}")
        for window in bucket["windows"]:
            lines.append(
                f"{bucket['name']} · {window_label(window)}: "
                f"{window['remaining_percent']:g}% left{reset_label(window)}"
            )
        if bucket["credits"] is not None:
            lines.append(f"Credits: {bucket['credits']}")
    return lines or ["No usage windows returned for this account."]


def show_usage(usage, requested):
    notice("  USAGE", "focus")
    if usage["error"]:
        message = (
            usage["error"]
            if requested
            else "Run switch_it status --usage to fetch limits."
        )
        notice("    " + message, "warning" if requested else "muted")
        return
    for bucket in usage["buckets"]:
        title = clean(bucket["name"])
        if bucket["plan"]:
            title += " · Plan: " + clean(bucket["plan"])
        notice("    " + title, "accent")
        for window in bucket["windows"]:
            remaining = window["remaining_percent"]
            tone = (
                "error"
                if remaining <= 10
                else "warning"
                if remaining <= 25
                else "success"
            )
            filled = round(remaining * 16 / 100)
            meter = "█" * filled + "░" * (16 - filled)
            print(
                "    "
                + color(meter, COLORS[tone])
                + "  "
                + color(f"{remaining:g}% left", COLORS[tone])
                + "  "
                + clean(window_label(window))
                + color(reset_label(window), COLORS["muted"])
            )
        if bucket["credits"] is not None:
            notice("    Credits: " + clean(bucket["credits"]), "info")
    if not any(bucket["windows"] for bucket in usage["buckets"]):
        notice("    No usage windows returned for this account.", "warning")


def run(argv):
    parser = ArgumentParser(prog="switch_it status", description=__doc__)
    parser.add_argument(
        "--json", action="store_true", help="Print public metadata only, never tokens"
    )
    parser.add_argument(
        "--usage",
        action="store_true",
        help="Fetch Codex, Claude and Antigravity quotas",
    )
    args = parser.parse_args(argv)
    data = snapshot(args.usage)
    if args.json:
        print(json.dumps(data, indent=2))
    else:
        for provider in ("codex", "claude", "agy"):
            state = data[provider]
            note = (
                "* Selected = current local Codex login."
                if provider == "codex"
                else "* Selected = last Claude profile selected with switch_it."
                if provider == "claude"
                else "* Selected = current local Antigravity login."
            )
            show_accounts(
                "Antigravity" if provider == "agy" else provider.title(),
                [Account(**row) for row in state["accounts"]],
                note,
            )
            if (
                provider in ("codex", "agy")
                and state["current"]
                and not any(row["selected"] for row in state["accounts"])
            ):
                notice("  Active (unsaved): " + state["current"], "warning")
            if state["error"]:
                notice(f"  {state['error']}", "error")
            show_usage(state["usage"], requested=args.usage)
        notice("\n  Updated: " + data["updated_at"], "muted")
    return 0
