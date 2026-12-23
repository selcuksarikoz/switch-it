"""Small shared helpers; no account credentials are logged here."""

import json
import os
import re
import shlex
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from .constants import (
    FILE_MODE,
    IS_WINDOWS,
    KEEP_PROCESSES_ENV,
    NAME_MAX_LENGTH,
    NAME_PATTERN,
    PROCESS_COMMAND,
    PROCESS_MATCHERS,
    PROCESS_POLL_INTERVAL,
    PROCESS_STATE_COMMAND,
    PROCESS_STOP_TIMEOUT,
    PROVIDER_LABELS,
    TASKKILL_COMMAND,
    TASKKILL_FORCE_FLAG,
    TASKKILL_PID_FLAG,
    TRAY_PROCESS_LABEL,
    TRAY_PROCESS_PATTERN,
    ZOMBIE_STATE_MARKER,
)
from .ui import notice

if IS_WINDOWS:
    import msvcrt
else:
    import fcntl


def validate_name(name):
    if not re.fullmatch(NAME_PATTERN, name):
        raise ValueError(
            f"Use 1–{NAME_MAX_LENGTH} letters, numbers, underscores or hyphens for the name."
        )


def write_json(path, data):
    fd, name = tempfile.mkstemp(prefix=".auth-", dir=path.parent)
    try:
        os.chmod(name, FILE_MODE)
        with os.fdopen(fd, "w") as stream:
            json.dump(data, stream, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


def _parse_posix_processes(text):
    """Return (pid, ppid, command) triples from ps output."""
    entries = []
    for line in text.splitlines():
        fields = line.strip().split(None, 2)
        if len(fields) < 3:
            continue
        try:
            pid, ppid = int(fields[0]), int(fields[1])
        except ValueError:
            continue
        entries.append((pid, ppid, fields[2]))
    return entries


def _parse_windows_processes(text):
    """Return (pid, ppid, command) triples from PowerShell JSON lines."""
    entries = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            item = json.loads(line)
            pid = int(item["ProcessId"])
            ppid = int(item["ParentProcessId"])
            command = item.get("CommandLine") or ""
        except (ValueError, KeyError, TypeError):
            continue
        entries.append((pid, ppid, command))
    return entries


def _windows_command_parts(command):
    """Split a Windows command line, keeping quoted paths as single tokens."""
    lexer = shlex.shlex(command, posix=False)
    lexer.whitespace_split = True
    lexer.commenters = ""
    try:
        return list(lexer)
    except ValueError:
        return []


def _executable_name(command):
    """Return the lowercase executable basename from a command line."""
    if IS_WINDOWS:
        parts = _windows_command_parts(command)
    else:
        try:
            parts = shlex.split(command)
        except ValueError:
            parts = []
    if not parts:
        return ""
    first = parts[0]
    if len(first) >= 2 and first[0] == first[-1] and first[0] in ('"', "'"):
        first = first[1:-1]
    if IS_WINDOWS:
        name = first.replace("\\", "/").rsplit("/", 1)[-1].lower()
        name = name.removesuffix(".exe")
    else:
        name = Path(first).name.lower()
    return name


def _process_entries():
    """Return (pid, parent pid, command line) for every visible process."""
    try:
        result = subprocess.run(
            PROCESS_COMMAND,
            capture_output=True,
            text=True,
            errors="replace",
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    if result.returncode:
        return []
    return (
        _parse_windows_processes(result.stdout)
        if IS_WINDOWS
        else _parse_posix_processes(result.stdout)
    )


def _without_ancestors(processes, parents):
    """Never stop switch_it's own process chain, such as the terminal."""
    ancestors = set()
    pid = os.getpid()
    while pid and pid in parents and pid not in ancestors:
        ancestors.add(pid)
        pid = parents[pid]
    return [(pid, name) for pid, name in processes if pid not in ancestors]


def tray_processes():
    """Find the tray app: its uv launcher and the Python process it starts."""
    processes, parents = [], {}
    for pid, ppid, command in _process_entries():
        parents[pid] = ppid
        if TRAY_PROCESS_PATTERN.search(command.lower()):
            processes.append((pid, TRAY_PROCESS_LABEL))
    return processes, parents


def close_tray_processes():
    """Stop a running tray app, if any, so an install can replace it."""
    targets = _without_ancestors(*tray_processes())
    if not targets:
        return
    notice(f"Closing the running {TRAY_PROCESS_LABEL} app.", "warning", flush=True)
    if IS_WINDOWS:
        _close_windows(targets, TRAY_PROCESS_LABEL)
    else:
        _close_posix(targets, TRAY_PROCESS_LABEL)


def provider_processes(provider):
    """Find Codex/Claude CLIs, daemons and desktop apps by their process name."""
    entries = _process_entries()
    rules = PROCESS_MATCHERS[provider]
    processes, parents = [], {}
    for pid, ppid, command in entries:
        parents[pid] = ppid
        name = _executable_name(command)
        lowered = command.lower()
        if (
            name in rules["executables"]
            or name.startswith(rules["prefixes"])
            or any(marker in lowered for marker in rules["markers"])
        ):
            processes.append((pid, name))
    return processes, parents


def _close_posix(targets, provider):
    """Terminate, then force-kill, processes that did not exit in time."""
    for pid, _ in targets:
        try:
            os.kill(pid, signal.SIGTERM)
        except (ProcessLookupError, PermissionError):
            pass
    remaining = [pid for pid, _ in targets]
    deadline = time.monotonic() + PROCESS_STOP_TIMEOUT
    while remaining and time.monotonic() < deadline:
        remaining = [
            pid for pid in remaining if process_alive(pid) and not process_zombie(pid)
        ]
        if remaining:
            time.sleep(PROCESS_POLL_INTERVAL)
    for pid in remaining:
        if process_zombie(pid):
            continue  # Already exited; only its parent needs to reap it.
        try:
            os.kill(pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
        notice(
            f"Warning: force-closed {provider} process {pid}.",
            "warning",
            file=sys.stderr,
        )


def _close_windows(targets, provider):
    """Force-close processes with taskkill, then wait for them to exit."""
    for pid, _ in targets:
        try:
            result = subprocess.run(
                [TASKKILL_COMMAND, TASKKILL_PID_FLAG, str(pid), TASKKILL_FORCE_FLAG],
                capture_output=True,
                text=True,
                check=False,
            )
        except OSError:
            result = None
        if result is None or result.returncode:
            notice(
                f"Warning: could not close {provider} process {pid}.",
                "warning",
                file=sys.stderr,
            )
    remaining = [pid for pid, _ in targets]
    deadline = time.monotonic() + PROCESS_STOP_TIMEOUT
    while remaining and time.monotonic() < deadline:
        remaining = [pid for pid in remaining if process_alive(pid)]
        if remaining:
            time.sleep(PROCESS_POLL_INTERVAL)
    for pid in remaining:
        notice(
            f"Warning: force-closed {provider} process {pid}.",
            "warning",
            file=sys.stderr,
        )


def close_provider_processes(provider):
    """Stop every other process of the chosen provider before switching.

    Ancestors of switch_it are kept so closing a CLI cannot kill the terminal
    it was launched from. Set SWITCH_IT_KEEP_PROCESSES=1 to opt out.
    """
    if os.environ.get(KEEP_PROCESSES_ENV):
        return
    targets = _without_ancestors(*provider_processes(provider))
    if not targets:
        return
    names = ", ".join(sorted({name for _, name in targets}))
    notice(
        f"Closing {len(targets)} {PROVIDER_LABELS.get(provider, provider.title())} process(es): {names}.",
        "warning",
        flush=True,
    )
    if IS_WINDOWS:
        _close_windows(targets, provider)
    else:
        _close_posix(targets, provider)


def process_zombie(pid):
    """A zombie has exited; signal 0 alone cannot tell it from a live process."""
    if IS_WINDOWS:
        return False
    try:
        result = subprocess.run(
            [*PROCESS_STATE_COMMAND, str(pid)],
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError:
        return False
    return ZOMBIE_STATE_MARKER in result.stdout


def process_alive(pid):
    """Check existence with signal 0, which never terminates the process."""
    try:
        os.kill(pid, 0)
    except PermissionError:
        return True
    except (ProcessLookupError, OSError):
        return False
    return True


def acquire_lock(stream, message):
    """Hold an exclusive, non-blocking lock or raise ValueError with message."""
    if IS_WINDOWS:
        try:
            if os.fstat(stream.fileno()).st_size == 0:
                stream.write("\0")
                stream.flush()
            stream.seek(0)
            msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            raise ValueError(message) from None
    else:
        try:
            fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError(message) from None
