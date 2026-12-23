"""Read the selected Claude profile's quota without running a model turn.

The OAuth usage endpoint is an internal Claude Code endpoint, so failures are
reported as unavailable. Credentials stay in memory. When a short-lived access
token has expired, Claude Code is asked to renew its own login before the
profile is read again; switch-it never refreshes or writes tokens itself.
"""

import hashlib
import json
import math
import subprocess
import sys
import time
import unicodedata
from datetime import datetime
from email.utils import parsedate_to_datetime
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener

from . import claude
from .common import validate_name
from .constants import CLAUDE_SELECTED_FILE


class UsageUnavailable(ValueError):
    """A public error message containing no provider response or credentials."""


_cache = {}
_CACHE_SECONDS = 300
_REFRESH_SKEW_SECONDS = 60


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # Never forward a profile's bearer token to another URL.
        return None


def selected_profile():
    path = claude.CLAUDE_STORE / CLAUDE_SELECTED_FILE
    if not path.exists():
        return None
    value = json.loads(path.read_text())
    name = value.get("name") if isinstance(value, dict) else None
    if not isinstance(name, str):
        raise UsageUnavailable("Select a Claude profile to see usage.")
    validate_name(name)
    directory = (claude.CLAUDE_STORE / name).resolve()
    if directory.parent != claude.CLAUDE_STORE.resolve() or not directory.is_dir():
        raise UsageUnavailable("Select a Claude profile to see usage.")
    return directory


_KEYCHAIN_TIMEOUT = 10
# Long enough to read and answer the macOS "allow access" prompt.
_KEYCHAIN_PROMPT_TIMEOUT = 120
# Only real Keychain failures mention Keychain: the tray turns that word into
# a clickable "Allow Keychain access" action.
KEYCHAIN_DENIED = "Allow Claude profile access in Keychain to see usage."
KEYCHAIN_TIMED_OUT = (
    "Keychain did not answer in time. Allow Claude profile access in Keychain."
)
CONNECTION_FAILED = "Claude usage unavailable. Check your connection and try again."
RESPONSE_UNREADABLE = "Claude usage response could not be read. Try again later."


def _unreadable_login(directory):
    return UsageUnavailable(
        f"Claude profile {directory.name!r} login could not be read. "
        f"Sign in again with switch_it claude login {directory.name}."
    )


def _credentials(directory, timeout=_KEYCHAIN_TIMEOUT):
    try:
        return _read_credentials(directory, timeout)
    except UsageUnavailable:
        raise
    except subprocess.TimeoutExpired:
        raise UsageUnavailable(KEYCHAIN_TIMED_OUT) from None
    except (OSError, ValueError, UnicodeError):
        raise _unreadable_login(directory) from None


def _read_credentials(directory, timeout):
    if sys.platform == "darwin":
        # Match CLAUDE_CONFIG_DIR passed by claude_env; never fall back to the
        # default service, which could belong to an entirely different account.
        config = unicodedata.normalize("NFC", str(directory.resolve()))
        suffix = hashlib.sha256(config.encode()).hexdigest()[:8]
        result = subprocess.run(
            [
                "/usr/bin/security",
                "find-generic-password",
                "-s",
                "Claude Code-credentials-" + suffix,
                "-w",
            ],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        if result.returncode == 0:
            raw = result.stdout.strip()
            # Some Keychain versions expose the JSON as a hex-encoded string.
            if not raw.startswith("{"):
                raw = bytes.fromhex(raw).decode("utf-8")
            return json.loads(raw)
        if result.returncode != 44:  # Item not found; permission denial is final.
            raise UsageUnavailable(KEYCHAIN_DENIED)
    path = directory / ".credentials.json"
    if not path.is_file():
        raise UsageUnavailable(
            f"Claude profile {directory.name!r} needs sign-in. "
            f"Run switch_it claude login {directory.name}."
        )
    return json.loads(path.read_text())


def request_keychain_access(directory):
    """Read the profile's Keychain item in the foreground so macOS can ask.

    Background refreshes give up quickly; this waits for the user to answer
    the system prompt. Choosing "Always Allow" keeps later refreshes silent.
    """
    if sys.platform != "darwin":
        return
    _credentials(directory, timeout=_KEYCHAIN_PROMPT_TIMEOUT)


def normalize_limits(data, plan=None):
    if not isinstance(data, dict):
        raise UsageUnavailable("Claude returned an unsupported usage response.")
    buckets = []
    for key, title, minutes in (
        ("five_hour", "Claude session", 300),
        ("seven_day", "Claude weekly", 10080),
        ("seven_day_opus", "Claude Opus", 10080),
        ("seven_day_sonnet", "Claude Sonnet", 10080),
        ("seven_day_oauth_apps", "Claude OAuth apps", 10080),
    ):
        window = data.get(key)
        if not isinstance(window, dict):
            continue
        used = window.get("utilization")
        if (
            isinstance(used, bool)
            or not isinstance(used, (int, float))
            or not math.isfinite(used)
        ):
            continue
        reset = None
        if isinstance(window.get("resets_at"), str):
            try:
                date = datetime.fromisoformat(window["resets_at"])
                if date.tzinfo is not None:
                    reset = int(date.timestamp())
            except (ValueError, OverflowError, OSError):
                pass
        buckets.append(
            {
                "name": title,
                "plan": plan if not buckets and isinstance(plan, str) else None,
                "credits": None,
                "windows": [
                    {
                        "window": key,
                        "remaining_percent": round(max(0, min(100, 100 - used)), 1),
                        "duration_minutes": minutes,
                        "resets_at": reset,
                    }
                ],
            }
        )
    if not buckets:
        raise UsageUnavailable("No Claude quota windows returned for this profile.")
    return buckets


def _oauth_token(credentials, directory):
    oauth = credentials.get("claudeAiOauth") if isinstance(credentials, dict) else None
    token = oauth.get("accessToken") if isinstance(oauth, dict) else None
    if not isinstance(token, str) or not token.strip():
        raise UsageUnavailable(
            f"Claude profile {directory.name!r} needs sign-in. "
            f"Run switch_it claude login {directory.name}."
        )
    return oauth, token


def _token_expires_soon(oauth):
    expires = oauth.get("expiresAt")
    return (
        isinstance(expires, (int, float))
        and expires / 1000 <= time.time() + _REFRESH_SKEW_SECONDS
    )


def _renewed_oauth(directory):
    # Claude manages its own refresh token and credential storage. Starting it
    # with a local command renews an expired access token, or clears a dead
    # login, without switch-it writing to Keychain or credential files.
    try:
        claude.claude_renew(directory)
    except (OSError, ValueError):
        pass
    oauth, token = _oauth_token(_credentials(directory), directory)
    if _token_expires_soon(oauth):
        raise UsageUnavailable(
            "Claude usage unavailable: Claude Code could not renew this "
            "profile's access token. Try again later."
        )
    return oauth, token


def _retry_seconds(value):
    try:
        seconds = float(value)
        return (
            max(_CACHE_SECONDS, seconds) if math.isfinite(seconds) else _CACHE_SECONDS
        )
    except (ValueError, TypeError):
        try:
            return max(
                _CACHE_SECONDS, parsedate_to_datetime(value).timestamp() - time.time()
            )
        except (ValueError, TypeError, OverflowError):
            return _CACHE_SECONDS


def claude_limits(directory, timeout=15):
    try:
        # Honor the same authentication-override guard as profile switching.
        claude.claude_env(directory)
    except ValueError as error:
        raise UsageUnavailable(str(error)) from None
    try:
        oauth, token = _oauth_token(_credentials(directory), directory)
        if _token_expires_soon(oauth):
            # Access tokens are short-lived; an expired one is not a logout.
            oauth, token = _renewed_oauth(directory)
        identity = (str(directory), hashlib.sha256(token.encode()).hexdigest())
        now = time.monotonic()
        cached = _cache.get(identity)
        if cached and cached[0] > now:
            if cached[2]:
                raise UsageUnavailable(cached[2])
            return cached[1]
        # Keep only live entries and no raw credentials in the cache.
        for key in list(_cache):
            if _cache[key][0] <= now:
                del _cache[key]
        request = Request(
            "https://api.anthropic.com/api/oauth/usage",
            headers={
                "Authorization": "Bearer " + token,
                "Accept": "application/json",
                "anthropic-beta": "oauth-2025-04-20",
                "User-Agent": "switch-it/1.0",
            },
        )
        try:
            with build_opener(_NoRedirect()).open(request, timeout=timeout) as response:
                buckets = normalize_limits(
                    json.load(response), oauth.get("subscriptionType")
                )
        except HTTPError as error:
            if error.code == 429:
                message = "Claude usage is rate limited. Wait a few minutes before refreshing."
                _cache[identity] = (
                    now + _retry_seconds(error.headers.get("Retry-After")),
                    None,
                    message,
                )
            elif error.code == 401:
                message = (
                    f"Claude profile {directory.name!r} needs sign-in. "
                    f"Run switch_it claude login {directory.name}."
                )
            elif error.code == 403:
                message = "Claude usage access is unavailable for this profile."
            else:
                message = "Claude usage unavailable. Try again later."
            error.close()
            raise UsageUnavailable(message) from None
        latest = _credentials(directory)
        latest_oauth = latest.get("claudeAiOauth") if isinstance(latest, dict) else None
        if (
            not isinstance(latest_oauth, dict)
            or latest_oauth.get("accessToken") != token
        ):
            raise UsageUnavailable(
                "Claude login changed during refresh. Refresh again."
            )
        _cache[identity] = (now + _CACHE_SECONDS, buckets, None)
        return buckets
    except UsageUnavailable:
        raise
    except (OSError, URLError, subprocess.TimeoutExpired):
        # Credential reads map their own failures; what is left is the network.
        raise UsageUnavailable(CONNECTION_FAILED) from None
    except (ValueError, UnicodeError, AttributeError):
        raise UsageUnavailable(RESPONSE_UNREADABLE) from None
