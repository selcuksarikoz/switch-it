#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
"""Run with uv run switch_it.py, or install the switch_it symlink."""

import sys

from switch_it_lib.cli import main
from switch_it_lib.ui import notice


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (ValueError, OSError) as error:
        notice(f"Error: {error}", 'error', file=sys.stderr)
        sys.exit(1)
    except (KeyboardInterrupt, EOFError):
        notice("\nCancelled.", 'warning', file=sys.stderr)
        sys.exit(130)
