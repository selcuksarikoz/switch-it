"""Shared terminal presentation and keyboard navigation for both providers."""

import argparse
import os
import shutil
import sys
import time
from dataclasses import dataclass

from .constants import (
    ALT_SCREEN_OFF,
    ALT_SCREEN_ON,
    ANSI_PREFIX,
    ANSI_RESET,
    ANSI_SUFFIX,
    CLEAR_SCREEN,
    COLORS,
    COMPACT_EMAIL_MIN_WIDTH,
    COMPACT_EMAIL_RESERVE,
    COMPACT_WIDTH,
    CURSOR_HIDE,
    CURSOR_SHOW,
    DEFAULT_TERMINAL_SIZE,
    DUMB_TERM,
    EMAIL_COLUMN_RESERVE,
    EMAIL_MIN_WIDTH,
    ESCAPE_TIMEOUT,
    IS_WINDOWS,
    KEY_ALIASES,
    KEY_BACKSPACE,
    KEY_CANCEL,
    KEY_CTRL_C,
    KEY_CTRL_D,
    KEY_DOWN,
    KEY_ENTER,
    KEY_ESCAPE_CHARACTER,
    KEY_POLL_INTERVAL,
    KEY_UP,
    MAX_TABLE_WIDTH,
    MENU_HINT,
    NAME_COLUMN_WIDTH,
    NO_COLOR_ENV,
    NUMBER_BUFFER_LENGTH,
    NUMBER_HINT,
    POSIX_SEQUENCE_MARKERS,
    PROVIDER_LABELS,
    TABLE_BORDER_RESERVE,
    TERM_ENV,
    WINDOWS_EXTENDED_PREFIXES,
)


@dataclass
class Account:
    name: str
    email: str
    selected: bool = False
    detail: str = ""


class _KeyReader:
    """Normalize raw keystrokes into KEY_* values on POSIX and Windows.

    Platform-specific modules are imported only when the terminal is entered,
    so importing this module on Windows never requires termios/tty/select.
    """

    def __init__(self):
        self._posix = None
        self._msvcrt = None

    def __enter__(self):
        if IS_WINDOWS:
            import msvcrt

            self._msvcrt = msvcrt
        else:
            import select
            import termios
            import tty

            fd = sys.stdin.fileno()
            previous = termios.tcgetattr(fd)
            tty.setraw(fd)
            self._posix = (fd, select, termios, previous)
        sys.stdout.write(ALT_SCREEN_ON + CURSOR_HIDE)
        sys.stdout.flush()
        return self

    def __exit__(self, exc_type, exc, tb):
        if self._posix is not None:
            fd, _, termios, previous = self._posix
            termios.tcsetattr(fd, termios.TCSADRAIN, previous)
        sys.stdout.write(CURSOR_SHOW + ALT_SCREEN_OFF)
        sys.stdout.flush()
        return False

    def read_key(self):
        if IS_WINDOWS:
            return self._read_windows_key()
        return self._read_posix_key()

    def _read_posix_key(self):
        fd, select, _, _ = self._posix
        raw = os.read(fd, 1)
        if not raw:
            return KEY_CANCEL
        char = raw.decode("utf-8", "replace")
        if char != KEY_ESCAPE_CHARACTER:
            return KEY_ALIASES.get(char, char)
        if not select.select([fd], [], [], ESCAPE_TIMEOUT)[0]:
            return KEY_CANCEL
        second = os.read(fd, 1).decode("utf-8", "replace")
        if (
            second in POSIX_SEQUENCE_MARKERS
            and select.select([fd], [], [], ESCAPE_TIMEOUT)[0]
        ):
            third = os.read(fd, 1).decode("utf-8", "replace")
            return KEY_ALIASES.get(char + second + third)
        return KEY_ALIASES.get(char + second)

    def _read_windows_key(self):
        msvcrt = self._msvcrt
        while not msvcrt.kbhit():
            time.sleep(KEY_POLL_INTERVAL)
        first = msvcrt.getwch()
        if first in WINDOWS_EXTENDED_PREFIXES:
            deadline = time.monotonic() + ESCAPE_TIMEOUT
            while not msvcrt.kbhit() and time.monotonic() < deadline:
                time.sleep(KEY_POLL_INTERVAL)
            if not msvcrt.kbhit():
                return None
            return KEY_ALIASES.get(first + msvcrt.getwch())
        return KEY_ALIASES.get(first, first)


def color(text, code, stream=None):
    stream = sys.stdout if stream is None else stream
    enabled = (
        stream.isatty()
        and NO_COLOR_ENV not in os.environ
        and os.environ.get(TERM_ENV) != DUMB_TERM
    )
    return f"{ANSI_PREFIX}{code}{ANSI_SUFFIX}{text}{ANSI_RESET}" if enabled else text


def clean(value):
    return "".join(c if c.isprintable() else " " for c in str(value))


def notice(text, kind="info", *, file=None, flush=False):
    stream = sys.stdout if file is None else file
    text = "\n".join(clean(line) for line in str(text).split("\n"))
    print(color(text, COLORS[kind], stream), file=stream, flush=flush)


class ArgumentParser(argparse.ArgumentParser):
    """Use the same palette for every provider's help and parse errors."""

    def __init__(self, *args, **kwargs):
        if sys.version_info >= (3, 14):
            kwargs.setdefault("color", False)
        super().__init__(*args, **kwargs)

    def _print_message(self, message, file=None):
        if not message:
            return
        stream = sys.stderr if file is None else file
        lines = []
        for line in message.splitlines(keepends=True):
            kind = (
                "error"
                if "error:" in line
                else "title"
                if line.startswith("usage:") or line.rstrip().endswith(":")
                else "accent"
                if line.lstrip().startswith("-")
                else "plain"
            )
            lines.append(
                color(line.rstrip("\n"), COLORS[kind], stream)
                + ("\n" if line.endswith("\n") else "")
            )
        stream.write("".join(lines))


def cell(value, width):
    value = clean(value)
    return (value if len(value) <= width else value[: width - 1] + "…").ljust(width)


def account_table(provider, accounts, note, focus=None):
    width = min(
        shutil.get_terminal_size(DEFAULT_TERMINAL_SIZE).columns, MAX_TABLE_WIDTH
    )
    compact = width < COMPACT_WIDTH
    name_width = NAME_COLUMN_WIDTH
    email_width = max(EMAIL_MIN_WIDTH, width - EMAIL_COLUMN_RESERVE)
    lines = [
        "",
        "  "
        + color(provider, COLORS.get(provider.lower(), COLORS["title"]))
        + color(f"  /  {len(accounts)} accounts", COLORS["muted"]),
        "",
    ]
    if accounts:
        if not compact:
            lines += [
                "      "
                + color(
                    cell("PROFILE", name_width)
                    + "  "
                    + cell("EMAIL", email_width)
                    + "  STATUS",
                    COLORS["muted"],
                ),
                "  " + color("─" * (width - TABLE_BORDER_RESERVE), COLORS["muted"]),
            ]
        for i, account in enumerate(accounts):
            pointer = "›" if i == focus else " "
            status = "* Selected" if account.selected else "Saved"
            row_color = (
                COLORS["selected"]
                if account.selected
                else COLORS["focus"]
                if i == focus
                else COLORS["plain"]
            )
            if compact:
                row = f"{pointer} {i + 1}. {account.name}  {status}"
                lines.append("  " + color(clean(row), row_color))
                lines.append(
                    "     "
                    + color(
                        cell(
                            account.email,
                            max(COMPACT_EMAIL_MIN_WIDTH, width - COMPACT_EMAIL_RESERVE),
                        ).rstrip(),
                        COLORS["muted"],
                    )
                )
            else:
                row = (
                    f"{pointer} {i + 1:<2} "
                    + cell(account.name, name_width)
                    + "  "
                    + cell(account.email, email_width)
                    + "  "
                    + status
                )
                if account.selected or i == focus:
                    lines.append(" " + color(row, row_color))
                else:
                    lines.append(
                        " "
                        + f"{pointer} {i + 1:<2} "
                        + color(cell(account.name, name_width), COLORS["focus"])
                        + "  "
                        + cell(account.email, email_width)
                        + "  "
                        + color(status, COLORS["muted"])
                    )
        lines += ["", "  " + color(note, COLORS["muted"])]
        if focus is not None and accounts[focus].detail:
            lines.append("  " + color(clean(accounts[focus].detail), COLORS["muted"]))
    else:
        lines += [
            "  " + color("No saved accounts yet.", COLORS["warning"]),
            "  "
            + color(
                f"Add one: switch_it {provider.lower()} add NAME", COLORS["accent"]
            ),
        ]
    return "\n".join(lines) + "\n"


def show_accounts(provider, accounts, note):
    print(account_table(provider, accounts, note))


def keyboard_menu(items, render):
    if not items:
        return None
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        raise ValueError(
            "Use an interactive terminal, or run switch_it PROVIDER use NAME."
        )

    index = 0
    number = ""
    with _KeyReader() as reader:
        while True:
            view = render(index) + "\n" + color(MENU_HINT, COLORS["muted"])
            if number:
                view += color(NUMBER_HINT + number, COLORS["accent"])
            sys.stdout.write(CLEAR_SCREEN + view.replace("\n", "\r\n"))
            sys.stdout.flush()
            key = reader.read_key()
            if key == KEY_CTRL_C:
                raise KeyboardInterrupt
            if key == KEY_UP:
                index = (index - 1) % len(items)
                number = ""
            elif key == KEY_DOWN:
                index = (index + 1) % len(items)
                number = ""
            elif key == KEY_CANCEL or key == KEY_CTRL_D:
                return None
            elif key == KEY_ENTER:
                if number:
                    if not 1 <= int(number) <= len(items):
                        number = ""
                        continue
                    index = int(number) - 1
                return items[index]
            elif key and key.isdigit():
                number = (number + key)[-NUMBER_BUFFER_LENGTH:]
            elif key == KEY_BACKSPACE:
                number = number[:-1]


def choose_provider(providers):
    def render(focus):
        lines = [
            "",
            "  " + color("switch_it", COLORS["title"]),
            "  " + color("Choose a provider", COLORS["muted"]),
            "",
        ]
        for i, name in enumerate(providers):
            text = f"  {'›' if focus == i else ' '} {i + 1}. {PROVIDER_LABELS.get(name, name.title())}"
            lines.append(
                color(
                    text,
                    COLORS.get(name, COLORS["muted"])
                    if focus == i
                    else COLORS["muted"],
                )
            )
        return "\n".join(lines) + "\n"

    return keyboard_menu(providers, render)


def choose_account(provider, accounts, note):
    if not accounts:
        show_accounts(provider, accounts, note)
        return None
    chosen = keyboard_menu(
        accounts, lambda focus: account_table(provider, accounts, note, focus)
    )
    return chosen.name if chosen else None
