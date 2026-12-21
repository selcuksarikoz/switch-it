#!/bin/sh
# Install the CLI, desktop app, or both. Python detects the operating system.
set -eu

case "${1:-}" in
    -h|--help)
        echo 'Usage: ./install.sh [cli|app|both]'
        echo 'No argument: choose interactively; defaults to cli without a terminal.'
        echo 'App: macOS .app, Linux application menu entry, Windows Start menu shortcut.'
        exit 0 ;;
    ''|cli|app|both) ;;
    *) echo 'Usage: ./install.sh [cli|app|both]' >&2; exit 2 ;;
esac
if [ "$#" -gt 1 ]; then
    echo 'Usage: ./install.sh [cli|app|both]' >&2
    exit 2
fi

project_dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
uv_bin=$(command -v uv) || {
    echo 'uv is required. Install it first: https://docs.astral.sh/uv/' >&2
    exit 1
}
exec "$uv_bin" run --no-project --python '>=3.11' python "$project_dir/install.py" "$@"
