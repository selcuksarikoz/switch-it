"""Small optional system tray app; CLI-only use has no GUI dependencies."""

import importlib.util
import os
import queue
import shutil
import subprocess
import sys
import threading
from importlib.resources import files
from pathlib import Path

from . import agy, claude, codex
from .constants import PROVIDER_LABELS
from .desktop import quota_lines, snapshot, window_label
from .ui import ArgumentParser, notice

TRAY_DEPENDENCIES = ("pystray==0.19.5", "pillow>=10,<13")


def _icon_class(pystray):
    if sys.platform != "darwin":
        return pystray.Icon
    from AppKit import NSApplication, NSApplicationActivationPolicyAccessory

    # The bundle launches Python through uv, so LSUIElement on the outer .app
    # alone does not control Python's activation policy. Also covers CLI starts.
    NSApplication.sharedApplication().setActivationPolicy_(
        NSApplicationActivationPolicyAccessory
    )

    class MenuBarIcon(pystray.Icon):
        def _assert_image(self):
            super()._assert_image()
            # pystray 0.19.5 exposes no template-image option. Mark its cached
            # NSImage so macOS supplies the correct light/dark/selected color.
            self._icon_image.setTemplate_(True)

    return MenuBarIcon


def _label(value):
    return " ".join(str(value).split())[:180]


def _usage_status(provider, state):
    message = state["usage"]["error"] or ""
    lower = message.lower()
    selected = next((row["name"] for row in state["accounts"] if row["selected"]), None)
    if "choose refresh" in lower:
        return "Loading usage…"
    if "select a claude profile" in lower:
        return "Choose an account"
    if "api-key" in lower:
        return "No subscription quota"
    if "expired" in lower or "sign in" in lower or "sign-in" in lower:
        return (
            f"Sign in to {selected}"
            if provider == "claude" and selected
            else "Sign in required"
        )
    if "keychain" in lower:
        return "Allow Keychain access"
    if "rate limit" in lower:
        return "Usage temporarily limited"
    if "changed" in lower:
        return "Account changed · refresh"
    return "Usage unavailable"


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
            label = (
                "Week" if window["duration_minutes"] == 10080 else window_label(window)
            )
            parts.append(f"{label} {window['remaining_percent']:g}%")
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
        lines.append((name + " · " if name else "") + " · ".join(parts) + " left")
    return lines or ["Usage unavailable"]


class TrayApp:
    def __init__(self, pystray, image, interval):
        icon_class = _icon_class(pystray)
        self.api = pystray
        self.interval = interval
        self.data = snapshot()
        self.message = "Ready"
        self.busy = False
        self.commands = queue.Queue()
        self.stopping = threading.Event()
        self.worker = None
        self.icon = icon_class("switch-it", image, "switch-it", menu=self.menu())

    def on_ui(self, callback):
        # AppKit requires all menu mutations to run on the main thread.
        if sys.platform == "darwin":
            from PyObjCTools import AppHelper

            AppHelper.callAfter(callback)
        else:
            callback()

    def publish(self, data, message):
        def apply():
            if self.stopping.is_set():
                return
            self.data, self.message, self.busy = data, message, False
            selected = next(
                (row for row in data["codex"]["accounts"] if row["selected"]), None
            )
            self.icon.title = "switch-it" + (
                f" · {selected['name']}" if selected else ""
            )
            self.icon.menu = self.menu()
            self.icon.update_menu()

        self.on_ui(apply)

    def request(self, provider=None, name=None):
        if self.busy or self.stopping.is_set():
            return
        self.busy = True
        self.message = f"Switching to {name}…" if name else "Refreshing…"
        self.icon.menu = self.menu()
        self.icon.update_menu()
        self.commands.put((provider, name))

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
            try:
                if provider:
                    handler = {
                        "codex": codex.run,
                        "claude": claude.run,
                        "agy": agy.run,
                    }[provider]
                    code = handler(["use", name, "--no-start"])
                    if code:
                        raise ValueError("Switch failed. Refresh and retry.")
                    message = f"Selected {PROVIDER_LABELS[provider]}: {name}"
                data = snapshot(include_usage=True)
            except (ValueError, OSError) as error:
                # Only our local, human-readable validation errors reach the UI.
                message = _label(error)
                data = snapshot()
            self.publish(data, message)

    def menu(self):
        item, menu = self.api.MenuItem, self.api.Menu
        entries = []
        for provider in ("codex", "claude", "agy"):
            state = self.data[provider]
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
                status = _usage_status(provider, state)
                selected = next(
                    (row["name"] for row in state["accounts"] if row["selected"]), None
                )
                if provider == "claude" and status.startswith("Sign in") and selected:
                    status = f"Run switch_it claude login {selected}"
                accounts.append(item(_label(status), None, enabled=False))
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
            selected = next(
                (row["name"] for row in state["accounts"] if row["selected"]), None
            )
            title = PROVIDER_LABELS[provider]
            if selected:
                title += " · " + selected
            entries.append(item(_label(title), menu(*accounts)))
            for line in _quota_summary(provider, state):
                entries.append(item(_label(line), None, enabled=False))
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
