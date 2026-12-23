"""Single home for switch_it's fixed names, paths, limits and timeouts."""

import os
import re

IS_WINDOWS = os.name == "nt"

# Providers
CODEX = "codex"
CLAUDE = "claude"
AGY = "agy"
PROVIDERS = (CODEX, CLAUDE, AGY)
PROVIDER_LABELS = {CODEX: "Codex", CLAUDE: "Claude", AGY: "Antigravity"}

# Environment variables
CODEX_HOME_ENV = "CODEX_HOME"
XDG_DATA_HOME_ENV = "XDG_DATA_HOME"
CLAUDE_CONFIG_DIR_ENV = "CLAUDE_CONFIG_DIR"
AGY_FORCE_FILE_ENV = "AGY_CLI_FORCE_FILE_TOKEN_STORAGE"
KEEP_PROCESSES_ENV = "SWITCH_IT_KEEP_PROCESSES"
NO_COLOR_ENV = "NO_COLOR"
TERM_ENV = "TERM"

# Codex storage
CODEX_HOME_DEFAULT = "~/.codex"
CODEX_STORE_DIR = "switch-codex"
AUTH_FILE = "auth.json"
CODEX_CONFIG_FILE = "config.toml"
CODEX_SWITCH_LOCK = ".lock"
CREDENTIAL_STORE_KEY = "cli_auth_credentials_store"
CREDENTIAL_STORE_FILE = "file"
CONFIG_OVERRIDE_FLAG = "-c"
CODEX_LOGIN_COMMAND = "login"
CODEX_DEVICE_AUTH_FLAG = "--device-auth"
PREVIOUS_PROFILE = "previous"

# Claude storage
CLAUDE_DATA_DEFAULT = "~/AppData/Local" if IS_WINDOWS else "~/.local/share"
SWITCH_IT_DATA_DIR = "switch-it"
CLAUDE_STORE_DIR = "claude"
CLAUDE_META_FILE = ".switch-it.json"
CLAUDE_SELECTED_FILE = "selected.json"
CLAUDE_SWITCH_LOCK = ".switch-it.lock"
CLAUDE_STATUS_COMMAND = ("auth", "status", "--json")
# A local slash command: no model turn, but Claude Code renews an expired
# access token while it starts. `auth status` only reads local state.
CLAUDE_RENEW_COMMAND = ("-p", "/cost")
CLAUDE_LOGIN_COMMAND = ("auth", "login", "--claudeai")
CLAUDE_AUTH_OVERRIDES = (
    "ANTHROPIC_API_KEY",
    "ANTHROPIC_AUTH_TOKEN",
    "CLAUDE_CODE_OAUTH_TOKEN",
    "CLAUDE_CODE_OAUTH_TOKEN_FILE_DESCRIPTOR",
    "ANTHROPIC_PROFILE",
    "CLAUDE_CODE_USE_BEDROCK",
    "CLAUDE_CODE_USE_VERTEX",
    "CLAUDE_CODE_USE_FOUNDRY",
)

# Antigravity storage
AGY_TOKEN_DIR_DEFAULT = "~/.gemini/antigravity-cli"
AGY_TOKEN_FILE = "antigravity-oauth-token"
AGY_STORE_DIR = "agy"
AGY_SWITCH_LOCK = ".switch-it.lock"
AGY_LOGIN_COMMAND = ("login",)
AGY_LOGIN_NO_BROWSER_FLAG = "--no-browser"
AGY_KEYCHAIN_SERVICE = "gemini"
AGY_KEYCHAIN_ACCOUNT = "antigravity"
AGY_KEYCHAIN_PREFIX = "go-keyring-base64:"
AGY_KEYCHAIN_TIMEOUT = 15

# Profile names
NAME_PATTERN = r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}"
NAME_MAX_LENGTH = 64

# Quota alarms
ALARMS_FILE = "alarms.json"
ALARM_THRESHOLDS = (50, 25, 10, 5)

# File permissions
DIR_MODE = 0o700
FILE_MODE = 0o600

# Process handling: executable names/prefixes and command-line markers.
# Callers compare these against lowercased command lines, so every marker
# (and executable/prefix) here must stay lowercase.
PROCESS_MATCHERS = {
    CODEX: {
        "executables": (CODEX,),
        "prefixes": (CODEX + "-",),
        "markers": (
            CODEX + ".app",
            CODEX + ".exe",
            "/" + "." + CODEX + "/",
            "\\" + "." + CODEX + "\\",
            CODEX + " packages",
        ),
    },
    CLAUDE: {
        "executables": (CLAUDE, "anthropic"),
        "prefixes": (CLAUDE,),
        "markers": (
            CLAUDE + ".app",
            CLAUDE + ".exe",
            "/" + "." + CLAUDE + "/",
            "\\" + "." + CLAUDE + "\\",
            CLAUDE + " packages",
            "anthropic" + CLAUDE,
            CLAUDE + " code",
        ),
    },
    AGY: {
        "executables": (AGY, "antigravity"),
        "prefixes": (AGY + "-", "antigravity"),
        "markers": (
            "antigravity.app",
            "antigravity.exe",
            "antigravity-cli",
            "jetski-standalone",
        ),
    },
}
KEEP_PROCESSES_COMMAND = ("ps", "-Ao", "pid=,ppid=,command=")

# PowerShell prints one compact JSON object per process so callers can parse
# pid, parent pid and command line without depending on tasklist's formatting.
WINDOWS_PROCESS_SCRIPT = (
    "Get-CimInstance Win32_Process | ForEach-Object { "
    "[pscustomobject]@{ "
    "ProcessId = $_.ProcessId; "
    "ParentProcessId = $_.ParentProcessId; "
    "CommandLine = [string]$_.CommandLine "
    "} | ConvertTo-Json -Compress "
    "}"
)
PROCESS_COMMAND = (
    ("powershell", "-NoProfile", "-Command", WINDOWS_PROCESS_SCRIPT)
    if IS_WINDOWS
    else KEEP_PROCESSES_COMMAND
)

# Windows-only process termination / verification flags.
TASKKILL_COMMAND = "taskkill"
TASKKILL_PID_FLAG = "/PID"
TASKKILL_FORCE_FLAG = "/F"
TASKLIST_COMMAND = "tasklist"
TASKLIST_FILTER_FLAG = "/FI"
TASKLIST_PID_FILTER = "PID eq "
PROCESS_STOP_TIMEOUT = 2.0
# The tray runs `python …/switch_it.pyz tray` under `uv run`, from the macOS
# bundle, the Linux runner or the Windows shortcut. Matched lowercased.
TRAY_PROCESS_PATTERN = re.compile(r"switch_it\.pyz?[\"']?\s+tray(?:\s|$)")
TRAY_PROCESS_LABEL = "Switch-it"
PROCESS_POLL_INTERVAL = 0.05
PROCESS_STATE_COMMAND = ("ps", "-o", "stat=", "-p")
ZOMBIE_STATE_MARKER = "Z"

# Terminal UI
DEFAULT_TERMINAL_SIZE = (88, 24)
MAX_TABLE_WIDTH = 100
COMPACT_WIDTH = 64
NAME_COLUMN_WIDTH = 18
EMAIL_MIN_WIDTH = 12
EMAIL_COLUMN_RESERVE = 42
COMPACT_EMAIL_MIN_WIDTH = 8
COMPACT_EMAIL_RESERVE = 6
TABLE_BORDER_RESERVE = 4
ESCAPE_TIMEOUT = 0.08
NUMBER_BUFFER_LENGTH = 4
KEY_POLL_INTERVAL = 0.01
DUMB_TERM = "dumb"
COLORS = {
    "title": "1;36",
    "codex": "1;36",
    "claude": "1;35",
    "agy": "1;34",
    "antigravity": "1;34",
    "accent": "36",
    "muted": "2",
    "selected": "1;32",
    "focus": "1",
    "plain": "0",
    "success": "1;32",
    "warning": "1;33",
    "error": "1;31",
    "info": "36",
}

# ANSI building blocks and terminal-mode escape sequences.
ANSI_PREFIX = "\033["
ANSI_SUFFIX = "m"
ANSI_RESET = ANSI_PREFIX + COLORS["plain"] + ANSI_SUFFIX
ALT_SCREEN_ON = ANSI_PREFIX + "?1049h"
ALT_SCREEN_OFF = ANSI_PREFIX + "?1049l"
CURSOR_HIDE = ANSI_PREFIX + "?25l"
CURSOR_SHOW = ANSI_PREFIX + "?25h"
CLEAR_SCREEN = ANSI_PREFIX + "H" + ANSI_PREFIX + "2J"
MENU_HINT = "  ↑/↓ move · Enter select · Esc cancel"
NUMBER_HINT = " · Number: "

# Normalized keys returned by the terminal input helper.
KEY_UP = "up"
KEY_DOWN = "down"
KEY_ENTER = "enter"
KEY_CANCEL = "cancel"
KEY_CTRL_C = "ctrl-c"
KEY_CTRL_D = "ctrl-d"
KEY_BACKSPACE = "backspace"

KEY_ESCAPE_CHARACTER = "\x1b"
WINDOWS_EXTENDED_PREFIXES = ("\x00", "\xe0")
POSIX_SEQUENCE_MARKERS = ("[", "O")

# Raw input -> normalized key. Covers POSIX ESC sequences, Windows NUL/E0
# prefixes and the single-character bindings shared by both platforms.
KEY_ALIASES = {
    "\x1b[A": KEY_UP,
    "\x1b[B": KEY_DOWN,
    "\x1bOA": KEY_UP,
    "\x1bOB": KEY_DOWN,
    "\x00H": KEY_UP,
    "\x00P": KEY_DOWN,
    "\xe0H": KEY_UP,
    "\xe0P": KEY_DOWN,
    "\r": KEY_ENTER,
    "\n": KEY_ENTER,
    "\x1b": KEY_CANCEL,
    "q": KEY_CANCEL,
    "\x03": KEY_CTRL_C,
    "\x04": KEY_CTRL_D,
    "\x7f": KEY_BACKSPACE,
    "\x08": KEY_BACKSPACE,
    "j": KEY_DOWN,
    "k": KEY_UP,
}

APP_NAME = "Switch-it"
APP_VERSION = "1.0"
ABOUT_TITLE = "About " + APP_NAME
ABOUT_CREDITS = ("Selcuk Sarikoz", "selcuksarikozde@gmail.com")
ABOUT_FOOTER = "Made with ♥ in Stuttgart"
