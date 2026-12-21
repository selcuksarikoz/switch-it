"""Snapshot and restore Antigravity CLI (agy) logins."""

import base64
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from .common import acquire_lock, close_provider_processes, validate_name, write_json
from .constants import (
    AGY,
    AGY_FORCE_FILE_ENV,
    AGY_KEYCHAIN_ACCOUNT,
    AGY_KEYCHAIN_PREFIX,
    AGY_KEYCHAIN_SERVICE,
    AGY_KEYCHAIN_TIMEOUT,
    AGY_LOGIN_COMMAND,
    AGY_LOGIN_NO_BROWSER_FLAG,
    AGY_STORE_DIR,
    AGY_SWITCH_LOCK,
    AGY_TOKEN_DIR_DEFAULT,
    AGY_TOKEN_FILE,
    CLAUDE_DATA_DEFAULT,
    DIR_MODE,
    FILE_MODE,
    PREVIOUS_PROFILE,
    PROVIDER_LABELS,
    SWITCH_IT_DATA_DIR,
    XDG_DATA_HOME_ENV,
)
from .ui import Account, ArgumentParser, choose_account, notice, show_accounts

TOKEN_DIR_RELATIVE = Path(*Path(AGY_TOKEN_DIR_DEFAULT).parts[1:])
TOKEN = (Path.home() / TOKEN_DIR_RELATIVE / AGY_TOKEN_FILE).resolve()
STORE = (
    Path(os.environ.get(XDG_DATA_HOME_ENV, CLAUDE_DATA_DEFAULT)).expanduser()
    / SWITCH_IT_DATA_DIR
    / AGY_STORE_DIR
)
KEYCHAIN_SUPPORTED = sys.platform == "darwin"


def keychain_enabled():
    # Antigravity treats any non-empty value of the variable as a file-store request.
    return KEYCHAIN_SUPPORTED and not os.environ.get(AGY_FORCE_FILE_ENV)


def parse_token(text):
    try:
        data = json.loads(text)
        if not isinstance(data, dict):
            raise TypeError("Antigravity credentials must be a JSON object.")
    except (TypeError, ValueError):
        raise ValueError("Invalid Antigravity credentials.") from None
    source = data.get("token") if isinstance(data.get("token"), dict) else data
    if not (
        source.get("access_token")
        or source.get("refresh_token")
        or data.get("access_token")
        or data.get("refresh_token")
    ):
        raise ValueError("Invalid Antigravity credentials.")
    return data


def email(data):
    value = data.get("id_token_email") if data else None
    if not (isinstance(value, str) and value.strip()):
        value = data.get("email") if data else None
    return value.strip() if isinstance(value, str) and value.strip() else None


def identity(data):
    if not data:
        return None
    address = email(data)
    if address:
        return ("email", address.lower())
    source = data.get("token") if isinstance(data.get("token"), dict) else data
    if source.get("refresh_token") or data.get("refresh_token"):
        return ("refresh", source.get("refresh_token") or data.get("refresh_token"))
    if source.get("access_token") or data.get("access_token"):
        return ("token", source.get("access_token") or data.get("access_token"))
    return None


def label(data):
    return email(data) or "Antigravity login"


def read_token_file(path=None):
    path = TOKEN if path is None else path
    if not path.exists():
        return None
    try:
        return parse_token(path.read_text())
    except OSError:
        raise ValueError(f"Could not read Antigravity credentials: {path}") from None
    except ValueError:
        raise ValueError(f"Invalid Antigravity credentials file: {path}") from None


def write_token_file(data, path=None):
    path = TOKEN if path is None else path
    path.parent.mkdir(parents=True, exist_ok=True, mode=DIR_MODE)
    write_json(path, data)


def encode_keychain_value(data):
    raw = json.dumps(data, separators=(",", ":")).encode("utf-8")
    return AGY_KEYCHAIN_PREFIX + base64.b64encode(raw).decode("ascii")


def decode_keychain_value(value):
    value = value.rstrip("\r\n")
    if value.startswith(AGY_KEYCHAIN_PREFIX):
        payload = value[len(AGY_KEYCHAIN_PREFIX) :]
        try:
            raw = base64.b64decode(payload + "=" * (-len(payload) % 4), validate=True)
            text = raw.decode("utf-8")
        except (TypeError, ValueError, UnicodeDecodeError):
            raise ValueError("Invalid Antigravity credentials.") from None
    else:
        text = value
    return parse_token(text)


def _security_command():
    found = shutil.which("security")
    if not found and sys.platform == "darwin":
        found = "/usr/bin/security"
    if not found:
        raise ValueError("macOS Keychain is unavailable.")
    return found


def _security_run(arguments, input_text=None):
    try:
        return subprocess.run(
            [_security_command(), *arguments],
            input=input_text,
            capture_output=True,
            text=True,
            timeout=AGY_KEYCHAIN_TIMEOUT,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        raise ValueError("Antigravity Keychain access failed. Try again.") from None


def read_keychain_token():
    result = _security_run(
        [
            "find-generic-password",
            "-s",
            AGY_KEYCHAIN_SERVICE,
            "-a",
            AGY_KEYCHAIN_ACCOUNT,
            "-w",
        ]
    )
    if result.returncode:
        if result.returncode == 44 or "could not be found" in result.stderr.lower():
            return None
        raise ValueError("Could not read Antigravity credentials from macOS Keychain.")
    try:
        return decode_keychain_value(result.stdout)
    except ValueError:
        raise ValueError("Invalid Antigravity credentials in macOS Keychain.") from None


def write_keychain_token(data):
    secret = encode_keychain_value(data)
    result = _security_run(
        [
            "add-generic-password",
            "-a",
            AGY_KEYCHAIN_ACCOUNT,
            "-s",
            AGY_KEYCHAIN_SERVICE,
            "-U",
            "-w",
        ],
        secret + "\n" + secret + "\n",
    )
    if result.returncode:
        raise ValueError("Could not save Antigravity credentials to macOS Keychain.")


def read_current():
    if keychain_enabled():
        data = read_keychain_token()
        if data is not None:
            return data
    return read_token_file()


def write_current(data):
    if keychain_enabled():
        write_keychain_token(data)
    else:
        write_token_file(data)


def current_auth():
    """A transiently unreadable credential store must not break listing."""
    try:
        return read_current()
    except (ValueError, OSError, subprocess.SubprocessError):
        return None


def profile(name):
    validate_name(name)
    return STORE / f"{name}.json"


def profiles():
    result = []
    for path in sorted(STORE.glob("*.json")):
        try:
            result.append((path.stem, read_token_file(path)))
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
    """Snapshot the active login into one profile, never into the target."""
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
            return
        matches = [name for name in matches if name != exclude]
    if as_previous and matches:
        return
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
        write_current(selected)
        if identity(current_auth()) == selected_identity:
            return True
    return False


SELECTION_NOTE = "* Selected = current local Antigravity login."


def account_rows():
    active = identity(current_auth())
    items = named_profiles()
    matches = [
        name for name, data in items if active is not None and identity(data) == active
    ]
    selected = canonical(matches) if matches else None
    return [Account(name, label(data), name == selected) for name, data in items]


def show():
    rows = account_rows()
    show_accounts(PROVIDER_LABELS[AGY], rows, SELECTION_NOTE)
    if identity(current_auth()) and not any(row.selected for row in rows):
        notice("  Current login is not saved. Run: switch_it agy save NAME", "warning")


def isolated_login(no_browser=False):
    if not shutil.which(AGY):
        raise ValueError(f"{AGY} is not on PATH.")
    with tempfile.TemporaryDirectory(prefix="login-", dir=STORE) as temporary:
        temporary = Path(temporary)
        env = {**os.environ, "HOME": str(temporary), AGY_FORCE_FILE_ENV: "1"}
        command = [AGY, *AGY_LOGIN_COMMAND]
        if no_browser:
            command.append(AGY_LOGIN_NO_BROWSER_FLAG)
        result = subprocess.run(command, env=env, check=False)
        if result.returncode:
            return result.returncode, None
        data = read_token_file(temporary / TOKEN_DIR_RELATIVE / AGY_TOKEN_FILE)
        if not data:
            raise ValueError("Login did not produce a file-based Antigravity login.")
        return 0, data


def run(argv):
    parser = ArgumentParser(description=__doc__, prog="switch_it agy")
    commands = parser.add_subparsers(dest="command")
    commands.add_parser("list", help="List saved accounts (* = current local login)")
    save = commands.add_parser("save", help="Save the current Antigravity login")
    save.add_argument("name")
    add = commands.add_parser("add", help="Sign in separately and save another account")
    add.add_argument("name")
    add.add_argument("--no-browser", action="store_true")
    login = commands.add_parser(
        "login", help="Re-authenticate an existing saved account"
    )
    login.add_argument("name")
    login.add_argument("--no-browser", action="store_true")
    use = commands.add_parser("use", help="Activate a saved account and launch agy")
    use.add_argument("name")
    use.add_argument(
        "--no-start", action="store_true", help="Only change the active login"
    )
    args = parser.parse_args(argv)
    if args.command == "list":
        show()  # Read-only: no exclusive switch lock.
        return 0
    STORE.mkdir(parents=True, exist_ok=True, mode=DIR_MODE)
    STORE.chmod(DIR_MODE)
    lock_fd = os.open(STORE / AGY_SWITCH_LOCK, os.O_CREAT | os.O_RDWR, FILE_MODE)
    with os.fdopen(lock_fd, "w") as lock:
        acquire_lock(lock, "Another switch_it agy session is running. Exit it first.")
        prune_previous_duplicates()
        if args.command in ("save", "add", "login"):
            target = profile(args.name)
            if args.command == "add" and target.exists():
                raise ValueError(
                    f"Profile '{args.name}' already exists; choose another name."
                )
            if args.command == "login" and not target.exists():
                raise ValueError(f"Unknown profile: {args.name}")
            if args.command == "save" and target.exists():
                raise ValueError(
                    f"Profile '{args.name}' already exists; choose another name."
                )
            close_provider_processes(AGY)
            if args.command == "save":
                data = read_current()
                if not data:
                    raise ValueError(
                        "No current Antigravity login. Run switch_it agy add NAME."
                    )
            else:
                code, data = isolated_login(getattr(args, "no_browser", False))
                if code:
                    notice(
                        f"Login incomplete. Retry: switch_it agy {args.command} {args.name}",
                        "error",
                        file=sys.stderr,
                    )
                    return code
            duplicate = [
                name
                for name, saved in named_profiles()
                if name != args.name and identity(saved) == identity(data)
            ]
            if duplicate:
                raise ValueError(
                    f"This login is already saved as '{canonical(duplicate)}'. "
                    "Sign in to the other account in the browser or use that profile."
                )
            write_json(target, data)
            prune_previous_duplicates()
            action = "Updated" if args.command == "login" else "Saved"
            notice(
                f"{action} '{args.name}' ({label(data)}). Run switch_it agy to choose it.",
                "success",
            )
            return 0
        if args.command == "use":
            name = args.name
        else:
            name = choose_account(PROVIDER_LABELS[AGY], account_rows(), SELECTION_NOTE)
            if name is None:
                return 0
        target = profile(name)
        if not target.exists():
            raise ValueError(f"Unknown profile: {name}")
        selected = read_token_file(target)
        selected_identity = identity(selected)
        launch = not getattr(args, "no_start", False)
        if launch and not shutil.which(AGY):
            raise ValueError(f"{AGY} is not on PATH.")
        close_provider_processes(AGY)
        current = current_auth()
        if current is not None and identity(current) == selected_identity:
            selected = current
        preserve_current(exclude=name)
        if not activate(selected, selected_identity):
            notice(
                "Error: another Antigravity session keeps replacing the login; "
                f"'{name}' was not activated. Close other Antigravity sessions and retry.",
                "error",
                file=sys.stderr,
            )
            return 1
        notice(f"Active: {name} ({label(selected)})", "success", flush=True)
        if launch:
            try:
                return subprocess.run([AGY], check=False).returncode
            finally:
                current = current_auth()
                if current is not None and identity(current) == selected_identity:
                    preserve_current(only=name)
                else:
                    preserve_current(as_previous=True)
                    activate(selected, selected_identity)
                    detail = f" ({label(current)})" if current else ""
                    notice(
                        "Warning: another Antigravity session changed the login"
                        f"{detail}; restored '{name}'. Close other Antigravity "
                        "sessions before switching.",
                        "warning",
                        file=sys.stderr,
                    )
        return 0
