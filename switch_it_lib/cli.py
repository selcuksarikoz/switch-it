"""Command routing for switch_it."""

import sys
import shutil

from . import claude, codex
from .constants import CLAUDE, CODEX, PROVIDERS
from .constants import COLORS
from .ui import choose_provider, color, notice


def main():
    argv = sys.argv[1:]
    if argv and argv[0] in ("-h", "--help"):
        notice('\nswitch_it · Account switcher', 'title')
        commands = (
            ('switch_it', 'Choose provider, then account'),
            ('switch_it list', 'List both providers'),
            ('switch_it PROVIDER list', 'List saved accounts'),
            ('switch_it PROVIDER add NAME', 'Sign in and save another account'),
            ('switch_it PROVIDER use NAME', 'Select account and start CLI'),
            ('switch_it PROVIDER use NAME --no-start', 'Select without starting CLI'),
            ('switch_it codex save NAME', 'Save current Codex login'),
            ('switch_it claude login NAME', 'Re-authenticate a Claude profile'),
            ('switch_it tray', 'Open system tray / menu bar app'),
            ('switch_it status [--usage] [--json]', 'Inspect accounts and limits'),
        )
        print()
        for command, description in commands:
            print('  ' + color(command.ljust(42), COLORS['accent']) + description)
        notice('\n  PROVIDER = codex | claude · Add --help to any command.\n', 'muted')
        return 0
    if argv and argv[0] == "tray":
        from .tray import run
        return run(argv[1:])
    if argv and argv[0] == "status":
        from .desktop import run
        return run(argv[1:])
    if argv == ["list"]:
        codex.run(["list"])
        return claude.run(["list"])
    available = [name for name, saved in (
        (CODEX, any(codex.STORE.glob('*.json'))),
        (CLAUDE, any(claude.CLAUDE_STORE.glob('*/.switch-it.json'))),
    ) if shutil.which(name) or saved]
    if not argv and not available:
        notice('No providers found. Install Codex CLI or Claude Code first.', 'warning')
        return 0
    provider = argv.pop(0) if argv else choose_provider(available)
    if provider is None:
        return 0
    if provider not in PROVIDERS:
        raise ValueError("Choose codex or claude. See switch_it --help.")
    return codex.run(argv) if provider == CODEX else claude.run(argv)


