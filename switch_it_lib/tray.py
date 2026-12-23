"""Small optional system tray app; CLI-only use has no GUI dependencies."""

import importlib.util
import os
import queue
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
from importlib.resources import files
from pathlib import Path

from . import agy, claude, claude_usage, codex
from .alarms import AlarmStore
from .common import validate_name
from .constants import (
    ABOUT_CREDITS,
    ABOUT_FOOTER,
    ABOUT_TITLE,
    ALARM_THRESHOLDS,
    APP_NAME,
    APP_VERSION,
    PROVIDER_LABELS,
)
from .desktop import quota_lines, snapshot, window_label
from .tray_settings import TraySettings
from .ui import ArgumentParser, notice

# Worker command that asks macOS for Claude Keychain access, then refreshes.
KEYCHAIN_COMMAND = ("claude-keychain", None)
TRAY_DEPENDENCIES = ("pystray==0.19.5", "pillow>=10,<13")
CREATE_NEW_CONSOLE = getattr(subprocess, "CREATE_NEW_CONSOLE", 0x00000010)
LINUX_TERMINALS = (
    "x-terminal-emulator",
    "gnome-terminal",
    "konsole",
    "xfce4-terminal",
)


def _icon_class(pystray):
    if sys.platform != "darwin":
        return pystray.Icon
    from AppKit import (
        NSApplication,
        NSApplicationActivationPolicyAccessory,
        NSImageLeading,
    )

    # The bundle launches Python through uv, so LSUIElement on the outer .app
    # alone does not control Python's activation policy. Also covers CLI starts.
    NSApplication.sharedApplication().setActivationPolicy_(
        NSApplicationActivationPolicyAccessory
    )

    class MenuBarIcon(pystray.Icon):
        HAS_STATUS_TEXT = True
        _status_provider = None
        _provider_icon_image = None

        def set_status_text(self, text, provider=None):
            if provider != self._status_provider:
                self._provider_icon_image = (
                    _provider_image(provider, self._status_bar.thickness())
                    if provider
                    else None
                )
                self._status_provider = provider
            self._status_text = text
            if self.visible:
                self._assert_image()
            self._update_title()

        def _update_title(self):
            super()._update_title()
            button = self._status_item.button()
            text = getattr(self, "_status_text", "")
            button.setImagePosition_(NSImageLeading)
            button.setTitle_(" " + text if text else "")

        def _assert_image(self):
            super()._assert_image()
            # pystray 0.19.5 exposes no template-image option. Mark its cached
            # NSImage so macOS supplies the correct light/dark/selected color.
            self._icon_image.setTemplate_(True)
            self._status_item.button().setImage_(
                self._provider_icon_image or self._icon_image
            )

    return MenuBarIcon


def _provider_image(provider, height):
    """Use the provider mark in place of the app icon, including on Retina displays."""
    from AppKit import NSImage
    from Foundation import NSData

    data = (
        files("switch_it_lib")
        .joinpath("assets", "providers", f"{provider}.png")
        .read_bytes()
    )
    image = NSImage.alloc().initWithData_(NSData.dataWithBytes_length_(data, len(data)))
    size = round(height * 0.73)
    image.setSize_((size, size))
    image.setTemplate_(True)
    return image


def _label(value):
    return " ".join(str(value).split())[:180]


def _selected_account(state):
    return next((row["name"] for row in state["accounts"] if row["selected"]), None)


def _needs_sign_in(message):
    lower = (message or "").lower()
    return "expired" in lower or "sign in" in lower or "sign-in" in lower


def _usage_status(provider, state):
    message = state["usage"]["error"] or ""
    lower = message.lower()
    selected = _selected_account(state)
    if "choose refresh" in lower:
        return "Loading usage…"
    if "select a claude profile" in lower:
        return "Choose an account"
    if "api-key" in lower:
        return "No subscription quota"
    if _needs_sign_in(message):
        return (
            f"Sign in to {selected}"
            if provider in ("claude", "agy") and selected
            else "Sign in required"
        )
    if "keychain" in lower:
        return "Allow Keychain access"
    if "rate limit" in lower:
        return "Usage temporarily limited"
    if "changed" in lower:
        return "Account changed · refresh"
    return "Usage unavailable"


def _needs_keychain(provider, state):
    """Claude usage failed because macOS Keychain access was denied or timed out."""
    if provider != "claude" or sys.platform != "darwin":
        return False
    error = state["usage"]["error"] or ""
    return not _needs_sign_in(error) and "keychain" in error.lower()


def _sign_in_profile(provider, state):
    if provider not in ("claude", "agy"):
        return None
    error = state["usage"]["error"]
    if not error or not _needs_sign_in(error):
        return None
    return _selected_account(state)


def _quota_summary(provider, state):
    """Keep the main menu short; reset times and extra limits live in the submenu."""
    usage = state["usage"]
    if usage["error"]:
        return [_usage_status(provider, state)]
    buckets = usage["buckets"]
    if provider == "claude":
        # Session and weekly limits apply across models; the optional model
        # limits remain available in the provider submenu.
        common = [
            window
            for bucket in buckets
            for window in bucket["windows"]
            if window["window"] in ("five_hour", "seven_day")
        ]
        if common:
            buckets = [{"name": "", "windows": common}]
    lines = []
    for bucket in buckets:
        parts = []
        for window in sorted(
            bucket["windows"],
            key=lambda value: value["duration_minutes"] or float("inf"),
        ):
            remaining = window["remaining_percent"]
            label = (
                "Week" if window["duration_minutes"] == 10080 else window_label(window)
            )
            warning = "⚠ " if remaining <= 10 else ""
            parts.append(f"{warning}{label} {remaining:g}% left")
        if not parts:
            continue
        name = bucket["name"]
        if provider == "agy":
            name = {
                "Gemini Models": "Gemini",
                "Claude and GPT models": "Claude/GPT",
            }.get(name, name)
        elif len(buckets) == 1:
            name = ""
        lines.append((name + " · " if name else "") + " · ".join(parts))
    return lines or ["Usage unavailable"]


def _status_summary(provider, state):
    """Show two shared limits, using the tightest model group for each duration."""
    usage = state["usage"]
    if usage["error"]:
        return _usage_status(provider, state)
    windows = [window for bucket in usage["buckets"] for window in bucket["windows"]]
    if provider == "claude":
        shared = [
            window
            for window in windows
            if window["window"] in ("five_hour", "seven_day")
        ]
        if shared:
            windows = shared
    limits = {}
    for window in windows:
        duration = window["duration_minutes"]
        key = (duration, "" if duration else window["window"])
        if (
            key not in limits
            or window["remaining_percent"] < limits[key]["remaining_percent"]
        ):
            limits[key] = window
    parts = []
    for key in sorted(limits, key=lambda key: (key[0] or float("inf"), key[1]))[:2]:
        window = limits[key]
        label = "7d" if window["duration_minutes"] == 10080 else window_label(window)
        remaining = window["remaining_percent"]
        warning = "⚠ " if remaining <= 10 else ""
        parts.append(f"{warning}{label} {remaining:g}%")
    return " · ".join(parts) or "Usage unavailable"


def _status_tooltip(data, provider):
    state = data[provider]
    account = _selected_account(state) or state.get("current")
    title = PROVIDER_LABELS[provider] + (f" · {_label(account)}" if account else "")
    lines = [title, *_quota_summary(provider, state)]
    if provider == "agy" and not state["usage"]["error"]:
        lines.append("Menu bar: lowest remaining quota per time window")
    if data.get("updated_at"):
        lines.append("Updated " + data["updated_at"].replace("T", " "))
    return "\n".join(lines)


def _login_command(provider, name):
    validate_name(name)
    if provider not in ("claude", "agy"):
        raise ValueError("Sign-in is available for Claude and Antigravity profiles.")
    return [
        sys.executable,
        str(Path(sys.argv[0]).resolve()),
        provider,
        "login",
        name,
    ]


def _write_command_file(command):
    fd, path = tempfile.mkstemp(prefix="switch-it-login-", suffix=".command")
    script = Path(path)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write('#!/bin/sh\nrm -f -- "$0"\nexec ' + shlex.join(command) + "\n")
        script.chmod(0o700)
    except OSError:
        script.unlink(missing_ok=True)
        raise
    return script


def _open_macos_login(command):
    try:
        script = _write_command_file(command)
    except OSError:
        raise ValueError("Could not prepare Terminal sign-in.") from None
    try:
        result = subprocess.run(
            ["open", "-a", "Terminal", str(script)],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        script.unlink(missing_ok=True)
        raise ValueError("Could not open Terminal for sign-in.") from None
    if result.returncode:
        script.unlink(missing_ok=True)
        raise ValueError("Could not open Terminal for sign-in.")


def _linux_terminal_arguments(terminal, shell_command):
    name = Path(terminal).name.lower()
    if name == "gnome-terminal":
        return [terminal, "--", *shell_command]
    if name == "xfce4-terminal":
        return [terminal, "-x", *shell_command]
    return [terminal, "-e", *shell_command]


def _open_linux_login(command, display):
    shell_command = [
        "sh",
        "-c",
        shlex.join(command)
        + "; status=$?; printf '\\nPress Enter to close...\\n'; read _; exit $status",
    ]
    candidates = []
    preferred = os.environ.get("TERMINAL")
    if preferred:
        candidates.append(preferred)
    candidates.extend(LINUX_TERMINALS)
    for candidate in candidates:
        terminal = shutil.which(candidate)
        if not terminal:
            continue
        try:
            subprocess.Popen(
                _linux_terminal_arguments(terminal, shell_command),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
        except OSError:
            continue
        return
    raise ValueError(f"No terminal found. Run: {display} in a terminal.")


def _open_windows_login(command):
    try:
        subprocess.Popen(command, creationflags=CREATE_NEW_CONSOLE)
    except OSError:
        raise ValueError("Could not open a terminal for sign-in.") from None


def _open_login(provider, name):
    command = _login_command(provider, name)
    if sys.platform == "darwin":
        _open_macos_login(command)
    elif sys.platform == "win32":
        _open_windows_login(command)
    else:
        _open_linux_login(command, f"switch_it {provider} login {name}")


def _about_text():
    return "\n".join(
        [f"{APP_NAME} {APP_VERSION}", "", *ABOUT_CREDITS, "", ABOUT_FOOTER]
    )


def _show_macos_about():
    """The standard macOS About panel; must run on the main thread."""
    from AppKit import (
        NSApplication,
        NSAttributedString,
        NSImage,
        NSMutableParagraphStyle,
        NSParagraphStyleAttributeName,
        NSTextAlignmentCenter,
    )

    style = NSMutableParagraphStyle.alloc().init()
    style.setAlignment_(NSTextAlignmentCenter)
    credits = NSAttributedString.alloc().initWithString_attributes_(
        "\n".join(ABOUT_CREDITS), {NSParagraphStyleAttributeName: style}
    )
    # Python is the running process, so every value is given explicitly;
    # otherwise the panel would describe Python instead of Switch-it.
    options = {
        "ApplicationName": APP_NAME,
        "ApplicationVersion": APP_VERSION,
        "Version": "",
        "Credits": credits,
        # The bottom line; left out, macOS shows Python's copyright here.
        "Copyright": ABOUT_FOOTER,
    }
    # Read the bytes: inside the installed .pyz archive there is no file path
    # AppKit could open, and the panel would show Python's icon instead.
    from Foundation import NSData

    artwork = files("switch_it_lib").joinpath("assets/switch-it.png").read_bytes()
    icon = NSImage.alloc().initWithData_(
        NSData.dataWithBytes_length_(artwork, len(artwork))
    )
    if icon is not None:
        options["ApplicationIcon"] = icon
    app = NSApplication.sharedApplication()
    # A menu bar app is never active on its own; bring the panel to the front.
    app.activateIgnoringOtherApps_(True)
    app.orderFrontStandardAboutPanelWithOptions_(options)


def _show_windows_about():
    import ctypes

    information, topmost = 0x40, 0x40000
    # A modal message box blocks its thread; keep the tray menu responsive.
    threading.Thread(
        target=ctypes.windll.user32.MessageBoxW,
        args=(None, _about_text(), ABOUT_TITLE, information | topmost),
        daemon=True,
    ).start()


def _show_linux_about():
    """Return False when no dialog tool exists, so the caller can notify."""
    for tool, arguments in (
        # "switch-it" is the icon the Linux app install adds to the icon theme.
        (
            "zenity",
            [
                "--info",
                "--title",
                ABOUT_TITLE,
                "--window-icon",
                "switch-it",
                "--text",
                _about_text(),
            ],
        ),
        (
            "kdialog",
            ["--title", ABOUT_TITLE, "--icon", "switch-it", "--msgbox", _about_text()],
        ),
    ):
        found = shutil.which(tool)
        if found:
            subprocess.Popen(
                [found, *arguments],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            return True
    return False


class TrayApp:
    def __init__(self, pystray, image, interval):
        icon_class = _icon_class(pystray)
        self.api = pystray
        self.interval = interval
        self.data = snapshot()
        self.alarms = AlarmStore()
        self.settings = TraySettings()
        self.status_text_supported = getattr(icon_class, "HAS_STATUS_TEXT", False)
        self.message = "Ready"
        self.busy = False
        self.commands = queue.Queue()
        self.stopping = threading.Event()
        self.worker = None
        self.icon = icon_class("switch-it", image, "switch-it", menu=self.menu())
        self.refresh_status_text()

    def on_ui(self, callback):
        # AppKit requires all menu mutations to run on the main thread.
        if sys.platform == "darwin":
            from PyObjCTools import AppHelper

            AppHelper.callAfter(callback)
        else:
            callback()

    def refresh_menu(self):
        self.refresh_status_text()
        self.icon.menu = self.menu()
        self.icon.update_menu()

    def refresh_status_text(self):
        selected_name = _selected_account(self.data["codex"])
        self.icon.title = "switch-it" + (f" · {selected_name}" if selected_name else "")
        if not self.status_text_supported:
            return
        provider = self.settings.provider
        text = ""
        if provider:
            state = self.data[provider]
            account = _selected_account(state) or state.get("current")
            # A readable quota does not imply the profile name is available.
            # Never mistake missing identity metadata for a signed-out account.
            account = _label(account).split("@", 1)[0] if account else ""
            if len(account) > 18:
                account = account[:17] + "…"
            summary = _status_summary(provider, state)
            text = f"{account} · {summary}" if account else summary
            self.icon.title = _status_tooltip(self.data, provider)
        self.icon.set_status_text(_label(text), provider)

    def select_status_provider(self, provider):
        try:
            self.settings.select(provider)
        except (OSError, ValueError) as error:
            self.message = _label(error)
            self.refresh_menu()
            self.notify("Menu bar setting not saved", self.message)
            return
        self.refresh_menu()

    def notify(self, title, message):
        send = getattr(self.icon, "notify", None)
        if not send:
            return
        try:
            send(message, title)
        except Exception as error:  # noqa: BLE001
            # Notification backends are best-effort; the menu still shows state.
            self.notification_error = _label(error)

    def check_alarms(self):
        for title, message in self.alarms.check(self.data):
            self.notify(title, message)

    def select_alarm(self, threshold):
        try:
            self.alarms.select(threshold)
        except (OSError, ValueError) as error:
            self.message = _label(error)
            self.refresh_menu()
            self.notify("Alarm not saved", self.message)
            return
        self.refresh_menu()
        self.check_alarms()

    def publish(self, data, message, notification=None):
        def apply():
            if self.stopping.is_set():
                return
            self.data, self.message, self.busy = data, message, False
            self.refresh_menu()
            if notification:
                self.notify(*notification)
            self.check_alarms()

        self.on_ui(apply)

    def request(self, provider=None, name=None):
        if self.busy or self.stopping.is_set():
            return
        self.busy = True
        self.message = f"Switching to {name}…" if name else "Refreshing…"
        self.refresh_menu()
        self.commands.put((provider, name))

    def show_about(self):
        try:
            if sys.platform == "darwin":
                self.on_ui(_show_macos_about)
                return
            if sys.platform == "win32":
                _show_windows_about()
                return
            if _show_linux_about():
                return
        except Exception:  # noqa: BLE001
            # The About window is optional; fall back to a notification.
            pass
        self.notify(ABOUT_TITLE, _about_text())

    def allow_keychain(self):
        if self.busy or self.stopping.is_set():
            return
        self.busy = True
        self.message = "Waiting for Keychain (choose Always Allow)…"
        self.refresh_menu()
        self.commands.put(KEYCHAIN_COMMAND)

    def sign_in(self, provider, name):
        try:
            _open_login(provider, name)
        except (OSError, ValueError) as error:
            self.message = _label(error)
            self.refresh_menu()
            self.notify("Could not open sign-in", self.message)
        else:
            self.message = "Ready"
            self.refresh_menu()

    def work(self):
        while not self.stopping.is_set():
            try:
                command = self.commands.get(timeout=self.interval)
            except queue.Empty:
                self.on_ui(self.request)
                continue
            if command is None or self.stopping.is_set():
                return
            provider, name = command
            message = "Updated"
            notification = None
            switched = False
            try:
                if command == KEYCHAIN_COMMAND:
                    provider = None
                    try:
                        directory = claude_usage.selected_profile()
                        if directory is None:
                            raise ValueError("Select a Claude profile first.")
                        claude_usage.request_keychain_access(directory)
                    except (ValueError, OSError) as error:
                        message = _label(error)
                        data = snapshot()
                        # Keep the clickable Keychain entry for another try.
                        data["claude"]["usage"] = {"buckets": [], "error": message}
                        self.publish(
                            data, message, ("Keychain access not granted", message)
                        )
                        continue
                    message = "Keychain access OK"
                elif provider:
                    handler = {
                        "codex": codex.run,
                        "claude": claude.run,
                        "agy": agy.run,
                    }[provider]
                    code = handler(["use", name, "--no-start"])
                    if code:
                        raise ValueError("Switch failed. Refresh and retry.")
                    switched = True
                    message = f"Selected {PROVIDER_LABELS[provider]}: {name}"
                    notification = (
                        "Account switched",
                        f"{PROVIDER_LABELS[provider]} · {name} is now active.",
                    )
                data = snapshot(include_usage=True)
            except (ValueError, OSError) as error:
                # Only our local, human-readable validation errors reach the UI.
                message = _label(error)
                if provider and not switched:
                    notification = ("Could not switch account", message)
                data = snapshot()
            self.publish(data, message, notification)

    def menu(self):
        item, menu = self.api.MenuItem, self.api.Menu

        def sign_in_action(provider, name):
            def launch(icon, menu_item):
                self.sign_in(provider, name)

            return launch

        def keychain_action(icon, menu_item):
            self.allow_keychain()

        def alarm_action(threshold):
            def toggle(icon, menu_item):
                self.select_alarm(threshold)

            return toggle

        entries = []
        for provider in ("codex", "claude", "agy"):
            state = self.data[provider]
            selected = _selected_account(state)
            login_name = _sign_in_profile(provider, state)
            keychain = _needs_keychain(provider, state)
            if entries:
                entries.append(menu.SEPARATOR)
            accounts = []
            if state["error"]:
                accounts.append(item("Accounts unavailable", None, enabled=False))
            if not state["accounts"]:
                accounts.append(item("No saved accounts", None, enabled=False))
            for row in state["accounts"]:

                def action(p, name):
                    def select(icon, menu_item):
                        self.request(p, name)

                    return select

                accounts.append(
                    item(
                        _label(f"{row['name']} · {row['email']}"),
                        action(provider, row["name"]),
                        checked=lambda menu_item, selected=row["selected"]: selected,
                        enabled=not self.busy,
                    )
                )
            if (
                provider in ("codex", "agy")
                and state["current"]
                and not any(r["selected"] for r in state["accounts"])
            ):
                accounts.append(item(_label(state["current"]), None, enabled=False))
            accounts.append(menu.SEPARATOR)
            usage = state["usage"]
            if usage["error"]:
                if login_name:
                    accounts.append(
                        item(
                            _label(f"Run switch_it {provider} login {login_name}"),
                            sign_in_action(provider, login_name),
                            enabled=not self.busy,
                        )
                    )
                elif keychain:
                    accounts.append(
                        item(
                            "Allow Keychain access…",
                            keychain_action,
                            enabled=not self.busy,
                        )
                    )
                else:
                    accounts.append(
                        item(
                            _label(_usage_status(provider, state)),
                            None,
                            enabled=False,
                        )
                    )
            else:
                # Plans and balances are available in CLI status. Keep only
                # quota windows and their reset times in this detail view.
                details = {
                    "error": None,
                    "buckets": [
                        {**bucket, "plan": None, "credits": None}
                        for bucket in usage["buckets"]
                    ],
                }
                for line in quota_lines(details):
                    accounts.append(item(_label(line), None, enabled=False))
            title = PROVIDER_LABELS[provider]
            if selected:
                title += " · " + selected
            entries.append(item(_label(title), menu(*accounts)))
            for line in _quota_summary(provider, state):
                if login_name:
                    entries.append(
                        item(
                            _label(f"{line}…"),
                            sign_in_action(provider, login_name),
                            enabled=not self.busy,
                        )
                    )
                elif keychain:
                    entries.append(
                        item(
                            _label(f"{line}…"),
                            keychain_action,
                            enabled=not self.busy,
                        )
                    )
                else:
                    entries.append(item(_label(line), None, enabled=False))
        threshold = self.alarms.threshold
        choices = list(ALARM_THRESHOLDS)
        if threshold is not None and threshold not in choices:
            choices.append(threshold)
            choices.sort(reverse=True)
        entries.extend(
            [
                menu.SEPARATOR,
                item(
                    "Alarms",
                    menu(
                        *[
                            item(
                                "Off" if value is None else f"Alert at ≤ {value:g}%",
                                alarm_action(value),
                                checked=lambda menu_item, value=value: (
                                    self.alarms.threshold == value
                                ),
                                radio=True,
                            )
                            for value in (None, *choices)
                        ],
                        menu.SEPARATOR,
                        item("Applies to all active accounts", None, enabled=False),
                    ),
                ),
            ]
        )
        if self.status_text_supported:

            def status_action(provider):
                def select(icon, menu_item):
                    self.select_status_provider(provider)

                return select

            entries.append(
                item(
                    "Show beside icon",
                    menu(
                        *[
                            item(
                                "Icon only"
                                if provider is None
                                else PROVIDER_LABELS[provider],
                                status_action(provider),
                                checked=lambda menu_item, p=provider: (
                                    self.settings.provider == p
                                ),
                                radio=True,
                            )
                            for provider in (None, "codex", "claude", "agy")
                        ]
                    ),
                )
            )
        if (
            not self.busy
            and self.message not in ("Ready", "Updated")
            and not self.message.startswith("Selected ")
        ):
            entries.extend(
                [menu.SEPARATOR, item(_label(self.message), None, enabled=False)]
            )
        entries.extend(
            [
                menu.SEPARATOR,
                item(
                    self.message if self.busy else "Refresh",
                    lambda icon, entry: self.request(),
                    enabled=not self.busy,
                ),
                item(ABOUT_TITLE + "…", lambda icon, entry: self.show_about()),
                item("Quit", lambda icon, entry: self.quit()),
            ]
        )
        return menu(*entries)

    def quit(self):
        self.stopping.set()
        self.commands.put(None)
        self.icon.stop()

    def run(self):
        def setup(icon):
            icon.visible = True
            self.worker = threading.Thread(target=self.work, name="switch-it-refresh")
            self.worker.start()
            self.on_ui(self.request)

        try:
            self.icon.run(setup=setup)
        finally:
            self.stopping.set()
            self.commands.put(None)
            if self.worker:
                # Let a pending switch finish writing credentials before exit.
                self.worker.join()


def _image():
    from PIL import Image

    name = "switch-it-tray.png" if sys.platform == "darwin" else "switch-it.png"
    with files("switch_it_lib").joinpath("assets", name).open("rb") as stream:
        return Image.open(stream).convert("RGBA")


def run(argv):
    parser = ArgumentParser(prog="switch_it tray", description=__doc__)
    parser.add_argument(
        "--interval",
        type=int,
        default=120,
        help="Refresh interval in seconds (minimum 30, default 120)",
    )
    parser.add_argument(
        "--build-app",
        nargs="?",
        const="dist/Switch-it.app",
        metavar="PATH",
        help="Build a macOS .app to open from Finder (default dist/Switch-it.app)",
    )
    args = parser.parse_args(argv)
    if args.build_app:
        if sys.platform != "darwin":
            raise ValueError(
                "--build-app is available on macOS only. Use switch_it tray on other desktops."
            )
        uv = shutil.which("uv")
        if not uv:
            raise ValueError("Install uv before building the menu bar app.")
        from .bundle import build_app

        path = build_app(sys.argv[0], args.build_app, uv, TRAY_DEPENDENCIES)
        notice(f"Built: {path}", "success")
        notice("Open it from Finder. You can move it to ~/Applications.", "info")
        return 0
    if args.interval < 30:
        parser.error("--interval must be at least 30 seconds")
    if any(importlib.util.find_spec(name) is None for name in ("pystray", "PIL")):
        uv = shutil.which("uv")
        if not uv or os.environ.get("SWITCH_IT_TRAY_BOOTSTRAPPED"):
            raise ValueError(
                "Tray dependencies missing. Install uv and run switch_it tray again."
            )
        command = [uv, "run", "--no-project", "--python", ">=3.11"]
        for dependency in TRAY_DEPENDENCIES:
            command.extend(["--with", dependency])
        command.extend(["python", str(Path(sys.argv[0]).resolve()), "tray", *argv])
        return subprocess.run(
            command, env={**os.environ, "SWITCH_IT_TRAY_BOOTSTRAPPED": "1"}, check=False
        ).returncode
    try:
        import pystray
    except (ImportError, OSError) as error:
        raise ValueError(
            "Tray backend unavailable. Use a graphical desktop with a system tray."
        ) from error
    if not pystray.Icon.HAS_MENU:
        raise ValueError(
            "This tray backend has no menus. Use AppIndicator/GTK on Linux."
        )
    TrayApp(pystray, _image(), args.interval).run()
    return 0
