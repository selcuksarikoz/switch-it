# switch-it

**Pick an account. Open Codex, Claude Code or Antigravity with that account.**

Use this when you have a work account and a personal account and do not want to sign out and sign in every time.

```sh
switch_it              # Choose Codex, Claude or Antigravity, then choose an account
switch_it list         # See all accounts you have added
```

This is a local tool for **macOS, Linux and Windows**, with an optional system tray / macOS menu bar app. It does not switch accounts in provider desktop apps or browser tabs. Antigravity CLI credentials may be shared with other Antigravity clients on the same machine. It is not an official OpenAI, Anthropic or Google tool.

## 1. What you need

Install these first:

- [uv](https://docs.astral.sh/uv/getting-started/installation/), which runs the Python code.
- [Codex CLI](https://developers.openai.com/codex/cli/) if you want to switch Codex accounts.
- [Claude Code](https://code.claude.com/docs/en/setup) if you want to switch Claude accounts.
- Antigravity CLI (`agy`) if you want to switch Antigravity accounts.

You only need the CLI you plan to use. Python 3.11 or newer is required; `uv` can download it for you. The terminal commands have no third-party Python dependencies. Tray mode downloads its optional GUI dependencies through `uv` on first launch.

## 2. Try it without installing a command

Open a terminal in the folder containing this project:

```sh
cd ~/Documents/projects/switch-it
uv run switch_it.py --help
uv run switch_it.py list
```

If you cloned the project somewhere else, use that folder instead.

You can always use `uv run switch_it.py` instead of `switch_it` in the examples below. This works on macOS, Linux and Windows without installing anything.

## 3. Install or update with one command

### macOS and Linux

From the project folder, run:

```sh
./install.sh cli   # Terminal command only
./install.sh app   # Desktop tray app only
./install.sh both  # CLI and desktop app
```

Run `./install.sh` without arguments to choose `cli`, `app` or `both` interactively (Enter selects `cli`). Without an interactive terminal it defaults to `cli`, so existing automation keeps working. `./install.sh --help` prints the options.

The installer detects the operating system automatically:

| System | `cli` | `app` |
| --- | --- | --- |
| macOS | `~/.local/bin/switch_it` | `~/Applications/Switch-it.app` (open from Finder) |
| Linux | `~/.local/bin/switch_it` | Application menu entry at `~/.local/share/applications/switch-it.desktop` |
| Windows | `switch_it.cmd` under the path described below | Per-user Start menu shortcut named **Switch-it** |

All modes build and validate `dist/switch_it.pyz`. CLI mode installs the archive in `~/.local/share/switch-it/bin/` and creates the launcher `~/.local/bin/switch_it`. Linux app mode also stores its archive and tray launcher in that data folder. `XDG_DATA_HOME` changes the data base directory, including Linux menu and icon locations. The macOS app includes its own archive. App-only mode does not create a CLI command; it leaves an existing CLI installation in place.

App mode creates the launcher without starting the app. GUI dependencies download through `uv` on first launch. Linux requires a graphical desktop with an AppIndicator/GTK tray backend and its system libraries. Close and reopen an already running tray app after updating.

If your terminal says `command not found: switch_it`, add this line to your `~/.zshrc` (Zsh) or `~/.bashrc` (Bash), then open a new terminal:

```sh
export PATH="$HOME/.local/bin:$PATH"
```

### Windows

Open PowerShell in the project folder and run:

```powershell
.\install.ps1 cli
.\install.ps1 app
.\install.ps1 both
```

The same interactive/default selection applies to `install.ps1`. Both wrappers call the shared OS-aware Python installer; `install.sh` can also be used from Git Bash on Windows with `uv` on PATH.

The installer builds `dist\switch_it.pyz`, checks that it starts, and installs the archive in `%LOCALAPPDATA%\switch-it\bin\switch_it.pyz` (or under `XDG_DATA_HOME\switch-it\bin\` if that variable is set). CLI mode creates `switch_it.cmd` in `%LOCALAPPDATA%\switch-it\bin` by default, or in `%LOCALAPPDATA%\bin` when that directory is already on your PATH. App mode creates `%APPDATA%\Microsoft\Windows\Start Menu\Programs\Switch-it.lnk`, which starts the tray through hidden Windows PowerShell. The installer prints the paths it chose.

If `switch_it` is not recognized, add that bin directory to your PATH and open a new terminal. The installer prints a command to copy, for example:

```powershell
[Environment]::SetEnvironmentVariable("Path", $env:Path + ";$env:LOCALAPPDATA\switch-it\bin", "User")
```

`uv` must be installed and on your PATH before running the installer; it is also required to run the installed `switch_it.cmd`.

### Notes for all platforms

**Run the same command whenever you update the code.** The installer replaces the selected build and launcher automatically, including an older CLI symlink. On macOS it replaces only a recognized Switch-it app; unrelated apps and app symlinks are refused, and a failed replacement restores the previous bundle. Choosing one target does not uninstall the other. Your saved accounts are kept separately and are not changed. No administrator rights or `sudo` are needed.

This is a Python archive, not a native binary. `uv` is still required to run it. The installed copy does not depend on the project folder, so moving the source folder does not break the command.

## 4. Add your Codex accounts

Suppose Codex is currently signed in to your work account.

**First, save that login:**

```sh
switch_it codex save work
```

`work` is just a name you choose. You could call it `sirket`, `personal`, or `my-account`.

**Next, add your personal account:**

```sh
switch_it codex add personal
```

A Codex login flow opens. Sign in with your **personal** account in the browser. Check which account the browser selects: it may remember your work login.

This new login happens in a separate temporary folder. It does **not** overwrite your current Codex login.

**Now choose an account and start Codex:**

```sh
switch_it codex
```

Use the Up/Down arrow keys and press Enter. You can also type an account number and press Enter. Codex starts in your terminal using that account and your current working directory.

Or skip the menu:

```sh
switch_it codex use personal
```

Already used the old `switch_codex` tool? Your saved profiles are still available. Use the new `switch_it` command; the old `switch_codex` shortcut is no longer needed. For example, an existing `sirket` profile does not need to be saved again.

## 5. Add your Claude accounts

Add each Claude account once:

```sh
switch_it claude add work
switch_it claude add personal
```

Each command opens Claude's login flow. Choose the matching account in your browser each time.

Then choose an account and start Claude:

```sh
switch_it claude
```

Or start one directly:

```sh
switch_it claude use personal
```

**Claude works differently from Codex:** each account gets its own permanent configuration folder. Claude stores and refreshes the login itself. The tool does not copy tokens out of macOS Keychain.

That means:

- You must sign in once for each new Claude profile, even if ordinary `claude` is already logged in.
- There is no `switch_it claude save` command. Use `add` instead.
- Settings, history, and setup belong to each profile separately.
- Running plain `claude` still uses your usual Claude configuration. Use `switch_it claude` to open one of these saved accounts.
- This supports **claude.ai subscription accounts**, including Pro, Max, Teams and Enterprise. Claude Console/API-key and cloud-provider accounts are not supported by this account picker.

## 6. Add your Antigravity accounts

Suppose Antigravity is currently signed in to your work account.

**First, save that login:**

```sh
switch_it agy save work
```

**Next, add your personal account:**

```sh
switch_it agy add personal
```

This runs `agy login` in a temporary folder with its own credential file, so it does **not** overwrite your current Antigravity login. Add `--no-browser` to print the sign-in URL instead of opening a browser. Sign in with your **personal** account in the browser.

To re-authenticate an existing profile, use `switch_it agy login NAME`.

**Now choose an account and start Antigravity:**

```sh
switch_it agy
```

Or start one directly:

```sh
switch_it agy use personal
switch_it agy use personal --no-start   # Switch without launching agy
```

On macOS, Antigravity normally keeps its token in Keychain (service `gemini`, account `antigravity`). `switch_it agy` reads and updates that same Keychain item so both `switch_it agy` and ordinary `agy` use the selected account. If no Keychain item exists, it falls back to the token file when present. On Linux and Windows, and on macOS when `AGY_CLI_FORCE_FILE_TOKEN_STORAGE=1` is set, it uses the file `~/.gemini/antigravity-cli/antigravity-oauth-token` instead. Set that variable when launching `switch_it` to opt into file storage on macOS. Saved profiles are snapshots of this credential; settings and conversation history are shared.

Because Antigravity can share authentication across its app, mobile and IDE clients, switching the CLI login may also change the account used by other Antigravity clients on the same machine. Close other Antigravity clients before switching.

## Everyday commands

### System tray / macOS menu bar

```sh
switch_it tray
# Without installing the command:
uv run switch_it.py tray
```

The app stays in the system tray (Windows/Linux) or menu bar (macOS). On macOS it stays out of the Dock and Cmd-Tab, whether opened from Finder or the CLI. The app has a mint-and-white switch icon; its menu bar symbol adapts to light and dark mode. Click the switch icon (right-click on Windows) to see:

- Each provider and its selected account, followed by a short quota summary: `5h 68% left · Week 79% left`. Remaining quotas of 10% or less get a `⚠` warning marker.
- Separate Gemini and Claude/GPT quota summaries for Antigravity.
- Account switching, email addresses, exact reset times and extra model limits inside each provider's submenu.
- One global **Alarms** submenu: choose **Off**, **50%**, **25%**, **10%** or **5%** remaining. The selected threshold applies to every active Codex, Claude and Antigravity account, including unsaved logins and readable quota without an account name. Switching accounts automatically uses the same threshold. The choice is saved in `alarms.json` in switch-it's data folder (`~/.local/share/switch-it` on macOS/Linux, `%LOCALAPPDATA%\switch-it` on Windows; `XDG_DATA_HOME` overrides the base directory). Existing per-account settings migrate to a single threshold using the highest previously enabled value.
- On macOS, **Show beside icon → Codex / Claude / Antigravity** replaces the Switch-it icon with the chosen provider's logo and shows a compact remaining-quota summary, such as `work · 5h 68% · 7d 79%`. Long account names are shortened; an unreadable account name is omitted rather than shown as “No account”. Antigravity shows the lowest remaining quota across model groups for each time window. Hover over the icon for the full account name, each group's quota and the last refresh timestamp. The logos adapt to light and dark mode. Account switches, manual refreshes and automatic refreshes update the display; unavailable usage shows its status instead of an old percentage. Choose **Icon only** to restore the Switch-it icon without text (the default). This preference is saved in `tray.json` in the same data folder and restored on the next launch.
- Clickable sign-in items for Claude and Antigravity profiles whose saved login needs renewal. Clicking one opens a terminal window and runs the matching `switch_it ... login NAME` command; the provider submenu shows the exact command.
- Refresh and Quit. Routine status messages, plan labels and timestamps stay out of the tray menu.

The tray checks the global alarm on every usage refresh and when the threshold changes. Each active account's quota window notifies once per reset cycle (reset times that drift by a few seconds between refreshes count as the same cycle), or until quota recovers above the threshold when no reset time is available. Account and provider histories are separate, so one account's notification does not suppress another's. Selecting **Off** disables quota alerts for everyone. Switching accounts also sends a notification with the success message or the switch error; sign-in launch errors and alarm-save errors are reported the same way. If the desktop notification backend is unavailable, the menu still keeps the latest error message.

Automatic refresh runs every two minutes; use `--interval 60` to change it (minimum 30 seconds). Complete plan and credit information remains available through `switch_it status --usage`.

Switching uses the same credential preservation, locks and process-closing behavior as the CLI. It can close running provider CLIs and desktop apps. Claude selection only changes the profile remembered by `switch_it`; ordinary `claude` and provider desktop apps keep their own configuration. Antigravity selection changes its CLI credential store like `switch_it agy use`. Adding new accounts still happens through the CLI; sign-in for an existing Claude or Antigravity profile can be started from the tray.

Codex quota comes from the active login through the official [Codex app-server account/rateLimits/read method](https://developers.openai.com/codex/app-server). Claude quota comes from the selected profile through `https://api.anthropic.com/api/oauth/usage`, an internal endpoint that can change. This reads that profile's Claude-managed OAuth credential (its directory-specific Keychain item on macOS, or `.credentials.json` in the profile directory). It never falls back to another profile or the default Claude login, prints credentials, or refreshes/writes Claude tokens itself. Claude's access tokens are short-lived; when one has expired, switch-it asks Claude Code (`claude auth status --json`) with that profile's configuration directory to renew its own login, then reads the updated credential. macOS may ask for Keychain access. Background refreshes wait only briefly for that prompt; when access is denied or the prompt times out, the tray shows a clickable **Allow Keychain access…** item that reads the item again and waits up to two minutes for your answer. Choose **Always Allow** so later refreshes stay silent. If Claude Code cannot renew the login, the tray offers the profile-specific `switch_it claude login NAME` sign-in action; opening a profile with `switch_it claude use NAME` renews it too.

An ordinary `claude auth login` signs in to Claude's default profile. It does not sign in to a saved switch-it profile. For a profile named `personal`, use `switch_it claude login personal`; the tray's clickable sign-in item runs the matching command in a new terminal window for the affected profile. The same applies to an Antigravity profile that needs `switch_it agy login NAME`.

Antigravity quota comes from the official [`agy usage --json` command](https://antigravity.google/docs/cli/commands/usage/), without print mode or a model prompt. Each model group's `remaining_fraction` is multiplied by 100, preserving its weekly/five-hour windows and exact reset timestamps. No plan tier or percentage is guessed when the CLI omits it. The CLI handles authentication and token renewal itself.

Quota requests do not start conversations or model turns. Claude results are cached in memory for up to five minutes per profile and login; a rate-limit response pauses requests for at least five minutes and honors longer `Retry-After` values. Failed requests, unrenewable logins, API-key logins and missing windows show an unavailable message. A failed refresh clears old quota values, and switching profiles discards any outgoing profile's in-flight result. All quota readers are project code using Python's standard library and provider CLIs; no third-party quota package is included.

To install a desktop launcher directly, use `./install.sh app` (Windows: `.\install.ps1 app`). On macOS you can also build a standalone app manually without installing it:

```sh
uv run switch_it.py tray --build-app
# Creates dist/Switch-it.app. Move it to ~/Applications if desired.
# Custom destination (must not already exist):
switch_it tray --build-app "$HOME/Applications/Switch-it.app"
```

The bundle includes the CLI code and can be moved without keeping the source folder. It uses this machine's installed `uv` and provider CLIs. Rebuild to a new path when updating. For login startup, add the app in macOS System Settings → General → Login Items. First launch requires internet to download `pystray`, Pillow and the native backend; later launches use uv's cache. Terminal users do not download these dependencies. On Linux, a graphical session with an AppIndicator/GTK tray backend and its system libraries is required; a bare Xorg backend without menus is rejected. Windows/Linux users launch `switch_it tray` directly; `--build-app` is macOS only.

You can inspect the same data without a GUI or optional dependencies:

```sh
switch_it status                 # Local account metadata only
switch_it status --usage         # Fetch Codex, selected Claude and Antigravity limits
switch_it status --usage --json  # Public metadata; never tokens or API keys
```

### Command reference

| Command | What it does |
| --- | --- |
| `switch_it` | Choose the tool, choose the account, start the CLI |
| `switch_it list` | List saved accounts for all tools |
| `switch_it codex list` | List saved Codex accounts |
| `switch_it claude list` | List saved Claude accounts |
| `switch_it agy list` | List saved Antigravity accounts |
| `switch_it codex save NAME` | Save the current Codex login |
| `switch_it agy save NAME` | Save the current Antigravity login |
| `switch_it codex add NAME` | Sign in to another Codex account and save it |
| `switch_it claude add NAME` | Create a separate Claude profile and sign in |
| `switch_it agy add NAME` | Sign in to another Antigravity account and save it |
| `switch_it codex use NAME` | Activate that Codex account and start Codex |
| `switch_it claude use NAME` | Start Claude using that account's configuration |
| `switch_it agy use NAME` | Activate that Antigravity account and start `agy` |
| `switch_it claude use NAME --no-start` | Remember that Claude profile without launching it |
| `switch_it codex use NAME --no-start` | Change the active Codex login without starting the CLI |
| `switch_it agy use NAME --no-start` | Change the active Antigravity login without starting `agy` |
| `switch_it claude login NAME` | Retry or renew a login in an existing Claude profile |
| `switch_it agy login NAME` | Re-authenticate an existing Antigravity profile |

Names can contain letters, numbers, hyphens and underscores, up to 64 characters. Use Up/Down (or j/k) to move, Enter to select, and Esc or q to cancel. With no arguments, the provider menu shows installed CLIs and providers with saved accounts.

`switch_it codex list` is read-only: it works even while another switch is running. Other Codex switching commands refuse to start until the running switch has finished.

All CLI commands share one color scheme, including help, status, account tables, login/switch messages and errors: Codex headings are cyan, Claude headings magenta, Antigravity headings blue, selected accounts and successes green, warnings yellow, errors red, and secondary details dimmed. Usage bars show percent **remaining**: green above 25%, yellow at 11–25%, red at 10% or less. Color is disabled independently for redirected stdout/stderr, when `NO_COLOR` is set (even to an empty value), or in a `TERM=dumb` terminal. `status --json` always emits plain JSON. On narrow terminals, all providers use the same compact account layout.

### What does `* Selected` mean?

For **Codex**, it marks a saved account matching the current local `auth.json`. It is not an online check that the token is still valid.

For **Claude**, it marks the profile you last selected with `switch_it`, including selection from the tray. It does not mean that ordinary `claude` or a desktop app uses that profile. The list shows the email recorded at the last login or selection; selecting checks Claude's auth status again.

For **Antigravity**, it marks a saved account matching the current local CLI credential (the Keychain item on macOS, or the token file). It is not an online validity check.

## How accounts are kept separate

Codex normally has one active login file. This tool saves a copy for each account. Before switching, it saves the latest version of the outgoing login, including refreshed tokens. If that account has no saved name, it is preserved internally as `previous` (or `previous-2`, etc.). These internal snapshots are hidden from the account list, are never created for an account that already has a saved name, and duplicates of named accounts are removed on the next switch or save. After the launched CLI exits, its updated login is saved again.

Claude uses a separate `CLAUDE_CONFIG_DIR` for each account. Those directories stay at the same paths because Claude's macOS Keychain entries are tied to them. Failed login folders are kept so you can retry with `switch_it claude login NAME`.

Antigravity normally has one active CLI credential. This tool saves a snapshot for each account, like Codex. Before switching, it saves the latest version of the outgoing login (including refreshed tokens), preserves an unnamed login internally as `previous`, and warns if another Antigravity session replaces the login while a launched CLI is running. `switch_it agy add` and `switch_it agy login` run `agy login` in an isolated temporary home with file token storage, then copy only the resulting credential JSON into a profile snapshot.

No provider discovers old logins or accounts in your browser. Only named accounts you explicitly add or save appear in the list.

### Other open provider processes

Before switching, `switch_it` closes other running processes of the selected provider — its CLI, daemon, and desktop app — so they cannot keep an old login in memory or write back to the shared login file. Ancestors of `switch_it` are never closed, so the terminal you launched it from stays open. Set `SWITCH_IT_KEEP_PROCESSES=1` to leave those processes alone and close them yourself.

## Where is my data?

Account data stays **outside this Git repository**:

| Data | macOS / Linux | Windows |
| --- | --- | --- |
| Codex saved logins | `~/.codex/switch-codex/NAME.json` | `%USERPROFILE%\.codex\switch-codex\NAME.json` |
| Codex active login | `~/.codex/auth.json` | `%USERPROFILE%\.codex\auth.json` |
| Claude profile folders | `~/.local/share/switch-it/claude/NAME/` | `%LOCALAPPDATA%\switch-it\claude\NAME\` |
| Antigravity saved logins | `~/.local/share/switch-it/agy/NAME.json` | `%LOCALAPPDATA%\switch-it\agy\NAME.json` |
| Antigravity active login | macOS Keychain (`gemini` / `antigravity`) or `~/.gemini/antigravity-cli/antigravity-oauth-token` | `%USERPROFILE%\.gemini\antigravity-cli\antigravity-oauth-token` |

The old `switch-codex` storage name is intentionally kept so existing Codex profiles continue to work. `CODEX_HOME` changes the Codex base folder. `XDG_DATA_HOME` changes the Claude and Antigravity storage base folder; on Windows, without `XDG_DATA_HOME`, that base is `%LOCALAPPDATA%`. Set `AGY_CLI_FORCE_FILE_TOKEN_STORAGE=1` to use the Antigravity token file instead of macOS Keychain.

Codex and Antigravity snapshots contain plaintext credentials. Their files are created with permission `600` and the profile directory with `700`. Treat them like passwords; never commit or share them. Claude manages its own credential storage, including Keychain on macOS. The tool does not print tokens.

## Common problems

**“Profile already exists”**

`add` and `save` reject a name that is already in use instead of silently overwriting an account. Codex and Antigravity also reject a login that is already saved under another name: sign in to the other account in the browser. For Claude, use `switch_it claude login NAME` to sign in again to an existing profile. For Antigravity, use `switch_it agy login NAME` to re-authenticate an existing profile, or add a new profile name when you need a fresh login. For Codex, add a new profile name when you need a fresh login.

**The browser keeps choosing the wrong account**

Choose the intended account in the browser before completing login. The profile name is only a label; naming a profile `personal` cannot force the browser to choose your personal account.

**Codex login cannot open a browser callback**

Try `switch_it codex add NAME --device-auth`. Your account or workspace must allow device-code login.

**Codex uses Keychain or another credential store**

This tool supports Codex's file-based storage only. An explicit `keyring`, `auto`, or `ephemeral` setting is rejected. It does not change your credential-storage settings or bypass organization policies.

**Another Codex session is open**

Before switching, `switch_it` closes other Codex CLI, daemon, and desktop-app processes so they cannot keep an old login in memory or write back to the shared login file. Ancestors of `switch_it` are never closed. Set `SWITCH_IT_KEEP_PROCESSES=1` to opt out, then close other Codex sessions yourself first. This tool also prevents a second switch while its own Codex child is running. If another session replaces the login anyway, `switch_it` detects it when the launched CLI exits, saves that login as `previous`, restores the account you selected, and prints a warning instead of silently writing the wrong snapshot into a named profile. Codex profiles share normal Codex settings and history; they are not separate work environments.

**Another Claude session is open**

Claude's CLI, daemon, and desktop-app processes are closed before switching for the same reason. Ancestors of `switch_it` are never closed. Set `SWITCH_IT_KEEP_PROCESSES=1` to leave them running and close other Claude sessions yourself first.

**Antigravity login or Keychain problems**

On macOS, `switch_it agy save` and `switch_it agy use` read or update the Keychain item `gemini` / `antigravity` using the system `security` command. If macOS blocks Keychain access, unlock your login keychain and retry. To avoid Keychain entirely on macOS, run `switch_it agy` with `AGY_CLI_FORCE_FILE_TOKEN_STORAGE=1` set; it will use the token file under `~/.gemini/antigravity-cli/` and launch `agy` with that variable too. `switch_it agy add` and `login` always run their sign-in in an isolated temporary home with file storage, so they do not overwrite your current login if they fail.

**Another Antigravity session is open**

`switch_it` closes other `agy` CLI, shared server and Antigravity desktop-app processes before switching so an old in-memory token cannot be written back. Ancestors of `switch_it` are never closed. Set `SWITCH_IT_KEEP_PROCESSES=1` to opt out and close them yourself. If another session changes the login while a launched `agy` is running, `switch_it` preserves that login as `previous`, restores your selected account and prints a warning.

**Claude reports authentication environment variables**

An API key, OAuth token, or cloud-provider setting in your shell can override a selected login. The tool names the conflicting variables and stops. Use a shell without those overrides for subscription accounts. It does not print their values or remove them for you. Project-level and managed Claude settings still apply.

**I want to switch the desktop app**

This tool launches terminal CLIs. It closes the selected provider's desktop app process before switching so a stale login cannot conflict, but it does not sign the desktop app into a different account.

## Project layout

```text
install.sh                # Choose cli/app/both (POSIX shell, including Git Bash)
install.ps1               # Choose cli/app/both (PowerShell)
install.py                # Shared Python installer entry point
switch_it.py              # Executable entry point; uv metadata
switch_it_lib/
  cli.py                  # Command routing and provider menu
  codex.py                # Codex login snapshots and switching
  claude.py               # Isolated Claude profiles and launching
  agy.py                  # Antigravity login snapshots, Keychain and switching
  common.py               # Name validation and atomic JSON writes
  ui.py                   # Shared tables, colors and arrow-key menus
  tray.py                 # Optional system tray app and dependency bootstrap
  tray_settings.py        # Persistent menu bar display preference
  alarms.py               # Persisted quota alarms and notification text
  desktop.py              # Public account snapshots and status command
  usage.py                # Codex app-server quota reader
  claude_usage.py         # Profile-scoped Claude quota reader and request cache
  agy_usage.py            # Official agy usage JSON adapter
  assets/                 # App icons (PNG, ICNS, ICO) and macOS template symbol
  bundle.py               # Self-contained macOS .app builder
  installer.py            # OS detection, CLI and desktop launcher installation
  __init__.py
tests/
  test_switch_it.py       # Tests with fake CLIs and temporary account data
  test_tray.py            # Account snapshots, quota protocol, app packaging
  test_tray_menu.py       # Tray menu structure, quota summaries and sign-in actions
  test_tray_login.py      # Cross-platform terminal launch for profile sign-in
  test_tray_runtime.py    # Tray lifecycle, image loading and CLI entry behavior
  test_alarms.py          # Alarm persistence, deduplication and notification text
  test_claude_usage.py    # Claude quota, profile isolation, redaction and backoff
  test_agy_usage.py       # Real CLI response schema, fractions and error handling
  test_tray_gui.py        # Opt-in native macOS menu smoke test, with fake accounts
  test_installer.py       # Install modes, updates, rollback and platform launchers
```

Run tests:

```sh
uv run --python '>=3.11' python -m unittest discover -s tests -v
```

Tray tests keep `switch_it_lib/tray.py` and `switch_it_lib/alarms.py` at 100% line coverage:

```sh
uv run --no-project --with coverage python -m coverage run --source=switch_it_lib -m unittest discover -s tests
uv run --no-project --with coverage python -m coverage report -m switch_it_lib/tray.py switch_it_lib/alarms.py
```

Tests do not log in to real accounts or modify your real credentials. The suite uses POSIX shebang fake CLIs and PTY-based menu tests; on Windows those PTY and lock tests are skipped, so the automated suite is mainly intended for macOS/Linux.

For an explicit live check against your current logins, run `uv run --no-project python tools/verify_usage.py`. This compares source percentages and reset timestamps with the same snapshot used by the app and saves a public report to `dist/usage-verification.json`. It emits no email addresses or credentials, sends no model prompts, and does not change accounts. Exit code 2 means at least one provider remains blocked or failed validation; it does not mark unavailable data as verified. Icons can be regenerated with `uv run --no-project --with pillow python tools/build_icons.py`.

Optional macOS GUI smoke test (opens a tray icon for three seconds, selects a fake account and quits):

```sh
SWITCH_IT_GUI_TEST=1 uv run --with pystray==0.19.5 --with 'pillow>=10,<13' python -m unittest discover -s tests -p test_tray_gui.py -v
```

## References

- [OpenAI: Codex authentication](https://developers.openai.com/codex/auth/)
- [Anthropic: multiple Claude accounts](https://code.claude.com/docs/en/authentication#log-in-with-multiple-accounts)
