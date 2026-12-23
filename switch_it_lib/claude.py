"""Launch each Claude subscription account in its own configuration directory."""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

from .common import acquire_lock, close_provider_processes, validate_name, write_json
from .constants import (
    CLAUDE,
    CLAUDE_AUTH_OVERRIDES,
    CLAUDE_CONFIG_DIR_ENV,
    CLAUDE_DATA_DEFAULT,
    CLAUDE_LOGIN_COMMAND,
    CLAUDE_META_FILE,
    CLAUDE_RENEW_COMMAND,
    CLAUDE_SELECTED_FILE,
    CLAUDE_STATUS_COMMAND,
    CLAUDE_STORE_DIR,
    CLAUDE_SWITCH_LOCK,
    DIR_MODE,
    FILE_MODE,
    PROVIDER_LABELS,
    SWITCH_IT_DATA_DIR,
    XDG_DATA_HOME_ENV,
)
from .ui import Account, ArgumentParser, choose_account, notice, show_accounts

CLAUDE_STORE = (
    Path(os.environ.get(XDG_DATA_HOME_ENV, CLAUDE_DATA_DEFAULT)).expanduser()
    / SWITCH_IT_DATA_DIR
    / CLAUDE_STORE_DIR
)


def claude_env(directory):
    # Explicit environment credentials would override the chosen login.
    present = [key for key in CLAUDE_AUTH_OVERRIDES if os.environ.get(key)]
    if present:
        raise ValueError(
            "Unset authentication overrides before choosing an account: "
            + ", ".join(present)
        )
    return {**os.environ, CLAUDE_CONFIG_DIR_ENV: str(directory.resolve())}


def claude_renew(directory):
    """Let Claude Code renew this profile's expired access token itself.

    Claude stores the renewed login in the profile's own Keychain item or
    credentials file; switch-it only re-reads it afterwards.
    """
    try:
        subprocess.run(
            [CLAUDE, *CLAUDE_RENEW_COMMAND],
            env=claude_env(directory),
            cwd=directory,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=30,
            check=False,
        )
    except subprocess.TimeoutExpired:
        raise ValueError("Claude login renewal timed out. Try again.") from None


def claude_status(directory):
    try:
        result = subprocess.run(
            [CLAUDE, *CLAUDE_STATUS_COMMAND],
            env=claude_env(directory),
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
    except subprocess.TimeoutExpired:
        raise ValueError("Claude auth status timed out. Try again.") from None
    try:
        data = json.loads(result.stdout)
        if not isinstance(data, dict):
            raise TypeError("Claude auth status must be a JSON object.")
    except (TypeError, ValueError):
        raise ValueError(
            "Could not read Claude auth status; check your Claude Code installation."
        ) from None
    if not data.get("loggedIn"):
        raise ValueError(
            "Claude profile is logged out. Run switch_it claude login NAME."
        )
    if data.get("authMethod") != "claude.ai":
        raise ValueError(
            "Only claude.ai subscription logins are supported for Claude profiles."
        )
    return data


def account_rows():
    """Read cached account labels without starting Claude or creating files."""
    active_file = CLAUDE_STORE / CLAUDE_SELECTED_FILE
    selected = (
        json.loads(active_file.read_text()).get("name")
        if active_file.exists()
        else None
    )
    rows = []
    for path in sorted(CLAUDE_STORE.glob(f"*/{CLAUDE_META_FILE}")):
        try:
            validate_name(path.parent.name)
            email = json.loads(path.read_text()).get("email", PROVIDER_LABELS[CLAUDE])
            rows.append(Account(path.parent.name, email, path.parent.name == selected))
        except (ValueError, AttributeError, OSError):
            continue
    return rows


def run(argv):
    parser = ArgumentParser(
        prog="switch_it claude",
        description="Isolated Claude Code subscription accounts",
    )
    commands = parser.add_subparsers(dest="command")
    commands.add_parser("list", help="List profiles (* = last selected by switch_it)")
    for command in ("add", "login", "use"):
        sub = commands.add_parser(command)
        sub.add_argument("name")
        if command == "use":
            sub.add_argument(
                "--no-start",
                action="store_true",
                help="Select without launching Claude",
            )
    args = parser.parse_args(argv)
    CLAUDE_STORE.mkdir(parents=True, exist_ok=True, mode=DIR_MODE)
    CLAUDE_STORE.chmod(DIR_MODE)
    active_file = CLAUDE_STORE / CLAUDE_SELECTED_FILE
    rows = account_rows()
    note = "* Selected = last Claude profile selected with switch_it."
    if args.command == "list":
        show_accounts(PROVIDER_LABELS[CLAUDE], rows, note)
        return 0
    if not shutil.which(CLAUDE):
        raise ValueError(f"{CLAUDE} is not on PATH.")
    name = (
        args.name
        if args.command
        else choose_account(PROVIDER_LABELS[CLAUDE], rows, note)
    )
    if name is None:
        return 0
    validate_name(name)
    directory = CLAUDE_STORE / name
    close_provider_processes(CLAUDE)
    env = claude_env(directory)
    if args.command == "add":
        if directory.exists():
            raise ValueError(
                "Profile already exists. Use switch_it claude login NAME to retry login."
            )
        directory.mkdir(mode=DIR_MODE)
    elif not directory.is_dir():
        raise ValueError(f"Unknown Claude profile: {name}")
    # A persistent directory also gives macOS a stable Keychain identity.
    # Failed logins remain retryable; never rename the directory after login.
    fd = os.open(directory / CLAUDE_SWITCH_LOCK, os.O_CREAT | os.O_RDWR, FILE_MODE)
    with os.fdopen(fd, "w") as lock:
        acquire_lock(lock, "This Claude profile is already running in switch_it.")
        if args.command in ("add", "login"):
            result = subprocess.run(
                [CLAUDE, *CLAUDE_LOGIN_COMMAND], env=env, check=False
            )
            if result.returncode:
                notice(
                    f"Login incomplete. Retry: switch_it claude login {name}",
                    "error",
                    file=sys.stderr,
                )
                return result.returncode
        status = claude_status(directory)
        write_json(
            directory / CLAUDE_META_FILE,
            {"email": status.get("email", PROVIDER_LABELS[CLAUDE])},
        )
        if args.command in ("add", "login"):
            notice(f"Saved '{name}'. Run switch_it claude to choose it.", "success")
            return 0
        write_json(active_file, {"name": name})
        if getattr(args, "no_start", False):
            notice(
                f"Selected Claude profile: {name} ({status.get('email', 'Claude')})",
                "success",
            )
            return 0
        notice(
            f"Starting Claude: {name} ({status.get('email', 'Claude')})",
            "info",
            flush=True,
        )
        return subprocess.run([CLAUDE], env=env, check=False).returncode
