"""Snapshot and restore file-based Codex CLI logins."""

import base64
import json
import os
import shutil
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path

from .common import acquire_lock, close_provider_processes, validate_name, write_json
from .constants import (
    AUTH_FILE,
    CODEX,
    CODEX_CONFIG_FILE,
    CODEX_DEVICE_AUTH_FLAG,
    CODEX_HOME_DEFAULT,
    CODEX_HOME_ENV,
    CODEX_LOGIN_COMMAND,
    CODEX_STORE_DIR,
    CODEX_SWITCH_LOCK,
    CONFIG_OVERRIDE_FLAG,
    CREDENTIAL_STORE_FILE,
    CREDENTIAL_STORE_KEY,
    DIR_MODE,
    FILE_MODE,
    PREVIOUS_PROFILE,
    PROVIDER_LABELS,
)
from .ui import Account, ArgumentParser, choose_account, notice, show_accounts

HOME = Path(os.environ.get(CODEX_HOME_ENV, CODEX_HOME_DEFAULT)).expanduser().resolve()
STORE = HOME / CODEX_STORE_DIR
AUTH = HOME / AUTH_FILE


def read_auth(path):
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text())
        tokens = data.get("tokens") or {}
        if not isinstance(tokens, dict):
            raise TypeError("Codex tokens must be a JSON object.")
        if not (
            tokens.get("access_token")
            or tokens.get("refresh_token")
            or tokens.get("id_token")
            or data.get("OPENAI_API_KEY")
        ):
            raise ValueError()
        return data
    except (ValueError, TypeError, AttributeError):
        raise ValueError(f"Invalid authentication file: {path}") from None


def claims(data):
    try:
        token = data["tokens"]["id_token"].split(".")[1]
        value = json.loads(base64.urlsafe_b64decode(token + "=" * (-len(token) % 4)))
        return value if isinstance(value, dict) else {}
    except (KeyError, TypeError, ValueError, IndexError, AttributeError):
        return {}


def api_key_only(data):
    """An API key must not hide a ChatGPT identity stored in the same file."""
    return bool(data.get("OPENAI_API_KEY")) and not claims(data).get("sub")


def identity(data):
    if not data:
        return None
    info = claims(data)
    tokens = data.get("tokens") or {}
    # JWT claims are only local labels, never a verification of token validity.
    # Some logins have no account_id; sub alone still identifies the account
    # across refreshes. Never fall back to access_token: it changes on every
    # refresh, which would make a saved profile look like a different account.
    if info.get("sub"):
        return ("chatgpt", info["sub"], tokens.get("account_id"))
    if info.get("email"):
        return ("email", info["email"])
    if api_key_only(data):
        return ("api", data["OPENAI_API_KEY"])
    if tokens.get("refresh_token"):
        return ("refresh", tokens["refresh_token"])
    return ("token", tokens.get("access_token"))


def current_auth():
    """A transiently unreadable auth.json must not break listing or switching."""
    try:
        return read_auth(AUTH)
    except ValueError:
        return None


def label(data):
    info = claims(data)
    if info.get("email") or info.get("sub"):
        workspace = (data.get("tokens") or {}).get("account_id", "unknown")
        return f"{info.get('email', 'ChatGPT')} / workspace {workspace}"
    if api_key_only(data):
        return "API key"
    return "Codex login"


def profile(name):
    validate_name(name)
    return STORE / f"{name}.json"


def profiles():
    result = []
    for path in sorted(STORE.glob("*.json")):
        try:
            result.append((path.stem, read_auth(path)))
        except ValueError as error:
            # One damaged snapshot must not make every other profile unusable.
            notice(
                f"Warning: skipping unreadable profile '{path.stem}': {error}",
                "warning",
                file=sys.stderr,
            )
    return result


def is_previous(name):
    """True for internal snapshots such as 'previous' and 'previous-2'."""
    if not name.startswith(PREVIOUS_PROFILE):
        return False
    suffix = name[len(PREVIOUS_PROFILE) :]
    return suffix == "" or (suffix.startswith("-") and suffix[1:].isdigit())


def profile_order(name):
    if not is_previous(name):
        return (0, 0, name)
    suffix = name[len(PREVIOUS_PROFILE) :]
    number = int(suffix[1:]) if suffix else 1
    return (1, number, name)


def named_profiles():
    return [(name, data) for name, data in profiles() if not is_previous(name)]


def canonical(names):
    """Prefer a named profile over a 'previous' snapshot."""
    return min(names, key=profile_order)


def prune_previous_duplicates():
    """Drop internal 'previous' snapshots already covered by a saved profile."""
    items = sorted(profiles(), key=lambda item: profile_order(item[0]))
    seen = set()
    for name, data in items:
        current = identity(data)
        if is_previous(name) and current in seen:
            profile(name).unlink(missing_ok=True)
        else:
            seen.add(current)


def preserve_current(only=None, as_previous=False, exclude=None):
    """Snapshot the active login into one profile, never into the target.

    `only` limits the write to the profile just launched, `exclude` keeps the
    outgoing login out of the profile about to be activated, and `as_previous`
    keeps an unexpected login out of named profiles entirely.
    """
    current = current_auth()
    if not current:
        return
    current_identity = identity(current)
    matches = [name for name, data in profiles() if identity(data) == current_identity]
    if only is not None:
        if only in matches:
            write_json(profile(only), current)
        return
    if exclude is not None:
        if exclude in matches:
            # The login is already saved as the profile we are switching to.
            # Excluding it must not fall through to a 'previous' duplicate.
            return
        matches = [name for name in matches if name != exclude]
    if as_previous and matches:
        return  # Already saved under a real name; no need for a duplicate.
    if matches:
        write_json(profile(canonical(matches)), current)
        return
    name = PREVIOUS_PROFILE
    number = 1
    while profile(name).exists():
        number += 1
        name = f"{PREVIOUS_PROFILE}-{number}"
    notice(f"Current login saved as '{name}'.", "success")
    write_json(profile(name), current)


def activate(selected, selected_identity):
    """Write the selected login and verify another writer did not replace it."""
    for _ in range(2):
        write_json(AUTH, selected)
        if identity(current_auth()) == selected_identity:
            return True
    return False


SELECTION_NOTE = "* Selected = current local Codex login."


def account_rows():
    active = identity(current_auth())
    items = named_profiles()
    matches = [
        name for name, data in items if active is not None and identity(data) == active
    ]
    selected = canonical(matches) if matches else None
    return [
        Account(
            name,
            "API key" if api_key_only(data) else claims(data).get("email", "ChatGPT"),
            name == selected,
            label(data),
        )
        for name, data in items
    ]


def show():
    rows = account_rows()
    show_accounts(PROVIDER_LABELS[CODEX], rows, SELECTION_NOTE)
    if identity(current_auth()) and not any(row.selected for row in rows):
        notice(
            "  Current login is not saved. Run: switch_it codex save NAME", "warning"
        )


def ensure_file_storage():
    path = HOME / CODEX_CONFIG_FILE
    config = tomllib.loads(path.read_text()) if path.exists() else {}
    if config.get(CREDENTIAL_STORE_KEY, CREDENTIAL_STORE_FILE) != CREDENTIAL_STORE_FILE:
        raise ValueError(
            f'This tool requires {CREDENTIAL_STORE_KEY} = "{CREDENTIAL_STORE_FILE}" '
            f"in {CODEX_HOME_ENV}/config.toml."
        )


def run(argv):
    parser = ArgumentParser(description=__doc__, prog="switch_it codex")
    commands = parser.add_subparsers(dest="command")
    commands.add_parser("list", help="List saved accounts (* = locally active)")
    save = commands.add_parser("save", help="Save the current Codex login")
    save.add_argument("name")
    add = commands.add_parser("add", help="Sign in separately and save another account")
    add.add_argument("name")
    add.add_argument("--device-auth", action="store_true")
    use = commands.add_parser("use", help="Activate a saved account and launch Codex")
    use.add_argument("name")
    use.add_argument(
        "--no-start", action="store_true", help="Only change the active login"
    )
    args = parser.parse_args(argv)
    if args.command == "list":
        show()  # Read-only: no storage guard, no exclusive switch lock.
        return 0
    ensure_file_storage()
    STORE.mkdir(parents=True, exist_ok=True, mode=DIR_MODE)
    STORE.chmod(DIR_MODE)
    # Keep the lock for the launched CLI's lifetime: another switch must not
    # overwrite its refresh tokens. Independently started Codex is not locked.
    lock_fd = os.open(STORE / CODEX_SWITCH_LOCK, os.O_CREAT | os.O_RDWR, FILE_MODE)
    with os.fdopen(lock_fd, "w") as lock:
        acquire_lock(lock, "Another switch_it codex session is running. Exit it first.")
        prune_previous_duplicates()
        if args.command in ("save", "add"):
            target = profile(args.name)
            if target.exists():
                raise ValueError(
                    f"Profile '{args.name}' already exists; choose another name."
                )
            close_provider_processes(CODEX)
            if args.command == "save":
                data = read_auth(AUTH)
                if not data:
                    raise ValueError(
                        "No current file-based login. Run switch_it codex add NAME."
                    )
            else:
                if not shutil.which(CODEX):
                    raise ValueError(f"{CODEX} is not on PATH.")
                with tempfile.TemporaryDirectory(
                    prefix="login-", dir=STORE
                ) as temporary:
                    command = [
                        CODEX,
                        CONFIG_OVERRIDE_FLAG,
                        f'{CREDENTIAL_STORE_KEY}="{CREDENTIAL_STORE_FILE}"',
                        CODEX_LOGIN_COMMAND,
                    ]
                    if args.device_auth:
                        command.append(CODEX_DEVICE_AUTH_FLAG)
                    result = subprocess.run(
                        command,
                        env={**os.environ, CODEX_HOME_ENV: str(temporary)},
                        check=False,
                    )
                    if result.returncode:
                        return result.returncode
                    data = read_auth(Path(temporary) / AUTH_FILE)
                    if not data:
                        raise ValueError("Login did not produce a file-based session.")
            duplicate = [
                name
                for name, saved in named_profiles()
                if identity(saved) == identity(data)
            ]
            if duplicate:
                raise ValueError(
                    f"This login is already saved as '{canonical(duplicate)}'. "
                    "Sign in to the other account in the browser or use that profile."
                )
            write_json(target, data)
            prune_previous_duplicates()
            notice(
                f"Saved '{args.name}' ({label(data)}). Run switch_it codex to choose it.",
                "success",
            )
            return 0
        if args.command == "use":
            name = args.name
        else:
            name = choose_account(
                PROVIDER_LABELS[CODEX], account_rows(), SELECTION_NOTE
            )
            if name is None:
                return 0
        target = profile(name)
        if not target.exists():
            raise ValueError(f"Unknown profile: {name}")
        selected = read_auth(target)  # Validate before touching current authentication.
        selected_identity = identity(selected)
        launch = not getattr(args, "no_start", False)
        if launch and not shutil.which(CODEX):
            raise ValueError(f"{CODEX} is not on PATH.")
        close_provider_processes(CODEX)
        current = current_auth()
        if current is not None and identity(current) == selected_identity:
            selected = current  # Live credentials may be fresher than the snapshot.
        preserve_current(exclude=name)
        if not activate(selected, selected_identity):
            notice(
                "Error: another Codex session keeps replacing the login; "
                f"'{name}' was not activated. Close other Codex sessions and retry.",
                "error",
                file=sys.stderr,
            )
            return 1
        notice(f"Active: {name} ({label(selected)})", "success", flush=True)
        if launch:
            try:
                return subprocess.run([CODEX], check=False).returncode
            finally:
                current = current_auth()
                if current is not None and identity(current) == selected_identity:
                    preserve_current(only=name)
                else:
                    # A separate Codex session replaced the login while ours was
                    # running. Keep its snapshot as 'previous', never write it
                    # over one of our named profiles, and restore the choice.
                    preserve_current(as_previous=True)
                    activate(selected, selected_identity)
                    detail = f" ({label(current)})" if current else ""
                    notice(
                        "Warning: another Codex session changed the login"
                        f"{detail}; restored '{name}'. Close other Codex "
                        "sessions before switching.",
                        "warning",
                        file=sys.stderr,
                    )
        return 0
