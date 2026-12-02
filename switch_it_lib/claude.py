"""Launch each Claude subscription account in its own configuration directory."""

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

from .common import acquire_lock, close_provider_processes, validate_name, write_json
from .constants import (CLAUDE, CLAUDE_AUTH_OVERRIDES, CLAUDE_CONFIG_DIR_ENV,
                        CLAUDE_DATA_DEFAULT, CLAUDE_LOGIN_COMMAND, CLAUDE_META_FILE,
                        CLAUDE_SELECTED_FILE, CLAUDE_STATUS_COMMAND, CLAUDE_STORE_DIR,
                        CLAUDE_SWITCH_LOCK, DIR_MODE, FILE_MODE, PROVIDER_LABELS,
                        SWITCH_IT_DATA_DIR, XDG_DATA_HOME_ENV)
from .ui import Account, choose_account, show_accounts

CLAUDE_STORE = (Path(os.environ.get(XDG_DATA_HOME_ENV, CLAUDE_DATA_DEFAULT)).expanduser()
                / SWITCH_IT_DATA_DIR / CLAUDE_STORE_DIR)


def claude_env(directory):
    # Explicit environment credentials would override the chosen login.
    present = [key for key in CLAUDE_AUTH_OVERRIDES if os.environ.get(key)]
    if present:
        raise ValueError("Unset authentication overrides before choosing an account: " + ", ".join(present))
    return {**os.environ, CLAUDE_CONFIG_DIR_ENV: str(directory.resolve())}


def claude_status(directory):
    result = subprocess.run([CLAUDE, *CLAUDE_STATUS_COMMAND],
                            env=claude_env(directory), capture_output=True, text=True)
    try:
        data = json.loads(result.stdout)
        if not isinstance(data, dict):
            raise ValueError()
    except ValueError:
        raise ValueError("Could not read Claude auth status; check your Claude Code installation.") from None
    if not data.get("loggedIn"):
        raise ValueError("Claude profile is logged out. Run switch_it claude login NAME.")
    if data.get("authMethod") != "claude.ai":
        raise ValueError("Only claude.ai subscription logins are supported for Claude profiles.")
    return data


def run(argv):
    parser = argparse.ArgumentParser(prog="switch_it claude", description="Isolated Claude Code subscription accounts")
    commands = parser.add_subparsers(dest="command")
    commands.add_parser("list", help="List profiles (* = last selected by switch_it)")
    for command in ("add", "login", "use"):
        sub = commands.add_parser(command)
        sub.add_argument("name")
    args = parser.parse_args(argv)
    CLAUDE_STORE.mkdir(parents=True, exist_ok=True, mode=DIR_MODE)
    CLAUDE_STORE.chmod(DIR_MODE)
    items = sorted(p.name for p in CLAUDE_STORE.iterdir()
                   if p.is_dir() and (p / CLAUDE_META_FILE).exists())
    active_file = CLAUDE_STORE / CLAUDE_SELECTED_FILE
    selected = json.loads(active_file.read_text()).get("name") if active_file.exists() else None
    rows = [Account(name, json.loads((CLAUDE_STORE / name / CLAUDE_META_FILE).read_text()).get('email',
                    PROVIDER_LABELS[CLAUDE]), name == selected) for name in items]
    note = '* Selected = last Claude profile launched with switch_it.'
    if args.command == "list":
        show_accounts(PROVIDER_LABELS[CLAUDE], rows, note)
        return 0
    if not shutil.which(CLAUDE):
        raise ValueError(f"{CLAUDE} is not on PATH.")
    name = args.name if args.command else choose_account(PROVIDER_LABELS[CLAUDE], rows, note)
    if name is None:
        return 0
    validate_name(name)
    directory = CLAUDE_STORE / name
    close_provider_processes(CLAUDE)
    env = claude_env(directory)
    if args.command == "add":
        if directory.exists():
            raise ValueError("Profile already exists. Use switch_it claude login NAME to retry login.")
        directory.mkdir(mode=DIR_MODE)
    elif not directory.is_dir():
        raise ValueError(f"Unknown Claude profile: {name}")
    # A persistent directory also gives macOS a stable Keychain identity.
    # Failed logins remain retryable; never rename the directory after login.
    fd = os.open(directory / CLAUDE_SWITCH_LOCK, os.O_CREAT | os.O_RDWR, FILE_MODE)
    with os.fdopen(fd, "w") as lock:
        acquire_lock(lock, "This Claude profile is already running in switch_it.")
        if args.command in ("add", "login"):
            result = subprocess.run([CLAUDE, *CLAUDE_LOGIN_COMMAND], env=env)
            if result.returncode:
                print(f"Login incomplete. Retry: switch_it claude login {name}", file=sys.stderr)
                return result.returncode
        status = claude_status(directory)
        write_json(directory / CLAUDE_META_FILE, {"email": status.get("email", PROVIDER_LABELS[CLAUDE])})
        if args.command in ("add", "login"):
            print(f"Saved '{name}'. Run switch_it claude to choose it.")
            return 0
        write_json(active_file, {"name": name})
        print(f"Starting Claude: {name} ({status.get('email', 'Claude')})", flush=True)
        return subprocess.run([CLAUDE], env=env).returncode


