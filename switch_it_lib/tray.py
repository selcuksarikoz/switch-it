"""Small optional system tray app; CLI-only use has no GUI dependencies."""

import importlib.util
import os
from pathlib import Path
import queue
import shutil
import subprocess
import sys
import threading

from . import claude, codex
from .desktop import quota_lines, snapshot
from .ui import ArgumentParser, notice

TRAY_DEPENDENCIES = ("pystray==0.19.5", "pillow>=10,<13")


def _label(value):
    return " ".join(str(value).split())[:180]


class TrayApp:
    def __init__(self, pystray, image, interval):
        self.api = pystray
        self.interval = interval
        self.data = snapshot()
        self.message = "Ready"
        self.busy = False
        self.commands = queue.Queue()
        self.stopping = threading.Event()
        self.worker = None
        self.icon = pystray.Icon("switch-it", image, "switch-it", menu=self.menu())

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
            selected = next((row for row in data["codex"]["accounts"] if row["selected"]), None)
            self.icon.title = "switch-it" + (f" · {selected['name']}" if selected else "")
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
                    handler = codex.run if provider == "codex" else claude.run
                    code = handler(["use", name, "--no-start"])
                    if code:
                        raise ValueError("Switch failed. Refresh and retry.")
                    message = f"Selected {provider.title()}: {name}"
                data = snapshot(include_usage=True)
            except (ValueError, OSError) as error:
                # Only our local, human-readable validation errors reach the UI.
                message = _label(error)
                data = snapshot()
            self.publish(data, message)

    def menu(self):
        item, menu = self.api.MenuItem, self.api.Menu
        entries = [item("switch-it", None, enabled=False)]
        for provider in ("codex", "claude"):
            state = self.data[provider]
            entries.append(menu.SEPARATOR)
            entries.append(item(provider.title(), None, enabled=False))
            if state["error"]:
                entries.append(item(state["error"], None, enabled=False))
            if not state["accounts"]:
                entries.append(item("No saved accounts · add them with the CLI", None, enabled=False))
            for row in state["accounts"]:
                def action(p, name):
                    def select(icon, menu_item):
                        self.request(p, name)
                    return select
                entries.append(item(
                    _label(f"{row['name']} · {row['email']}"), action(provider, row["name"]),
                    checked=lambda menu_item, selected=row["selected"]: selected,
                    enabled=not self.busy,
                ))
            if provider == "codex" and state["current"] and not any(r["selected"] for r in state["accounts"]):
                entries.append(item(_label(f"Active (unsaved): {state['current']}"), None, enabled=False))
            if provider == "claude":
                entries.append(item("✓ = last selected switch_it profile", None, enabled=False))
            for line in quota_lines(state["usage"]):
                entries.append(item(_label(line), None, enabled=False))
        entries.extend([
            menu.SEPARATOR,
            item(_label(self.message), None, enabled=False),
            item("Last refresh: " + self.data["updated_at"][11:19], None, enabled=False),
            item("Refresh accounts and usage", lambda icon, entry: self.request(), enabled=not self.busy),
            item("Quit switch-it", lambda icon, entry: self.quit()),
        ])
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
    from PIL import Image, ImageDraw
    image = Image.new("RGBA", (64, 64))
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle((2, 2, 62, 62), radius=16, fill="#176b60")
    draw.line((16, 23, 47, 23), fill="white", width=5)
    draw.line((39, 15, 47, 23, 39, 31), fill="white", width=5)
    draw.line((48, 42, 17, 42), fill="white", width=5)
    draw.line((25, 34, 17, 42, 25, 50), fill="white", width=5)
    return image


def run(argv):
    parser = ArgumentParser(prog="switch_it tray", description=__doc__)
    parser.add_argument("--interval", type=int, default=120,
                        help="Refresh interval in seconds (minimum 30, default 120)")
    parser.add_argument("--build-app", nargs="?", const="dist/Switch-it.app", metavar="PATH",
                        help="Build a macOS .app to open from Finder (default dist/Switch-it.app)")
    args = parser.parse_args(argv)
    if args.build_app:
        if sys.platform != "darwin":
            raise ValueError("--build-app is available on macOS only. Use switch_it tray on other desktops.")
        uv = shutil.which("uv")
        if not uv:
            raise ValueError("Install uv before building the menu bar app.")
        from .bundle import build_app
        path = build_app(sys.argv[0], args.build_app, uv, TRAY_DEPENDENCIES)
        notice(f"Built: {path}", 'success')
        notice("Open it from Finder. You can move it to ~/Applications.", 'info')
        return 0
    if args.interval < 30:
        parser.error("--interval must be at least 30 seconds")
    if any(importlib.util.find_spec(name) is None for name in ("pystray", "PIL")):
        uv = shutil.which("uv")
        if not uv or os.environ.get("SWITCH_IT_TRAY_BOOTSTRAPPED"):
            raise ValueError("Tray dependencies missing. Install uv and run switch_it tray again.")
        command = [uv, "run", "--no-project", "--python", ">=3.11"]
        for dependency in TRAY_DEPENDENCIES:
            command.extend(["--with", dependency])
        command.extend(["python", str(Path(sys.argv[0]).resolve()), "tray", *argv])
        return subprocess.run(command, env={**os.environ, "SWITCH_IT_TRAY_BOOTSTRAPPED": "1"}).returncode
    try:
        import pystray
    except (ImportError, OSError) as error:
        raise ValueError("Tray backend unavailable. Use a graphical desktop with a system tray.") from error
    if not pystray.Icon.HAS_MENU:
        raise ValueError("This tray backend has no menus. Use AppIndicator/GTK on Linux.")
    TrayApp(pystray, _image(), args.interval).run()
    return 0
