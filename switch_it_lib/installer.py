"""Install the same validated archive as a CLI, desktop app, or both."""

import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import zipapp
from importlib.resources import files
from pathlib import Path

from .bundle import build_app, provider_paths
from .common import close_tray_processes
from .tray import TRAY_DEPENDENCIES
from .ui import ArgumentParser, notice


def replace_file(destination, content, mode=0o644):
    destination.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".switch-it-", dir=destination.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temporary, mode)
        os.replace(temporary, destination)  # Replace a symlink, never its target.
    finally:
        Path(temporary).unlink(missing_ok=True)


def build_archive(source):
    with tempfile.TemporaryDirectory(prefix="switch-it-build-") as temporary:
        build = Path(temporary) / "app"
        build.mkdir()
        shutil.copyfile(source / "switch_it.py", build / "__main__.py")
        shutil.copytree(
            source / "switch_it_lib",
            build / "switch_it_lib",
            ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
        )
        archive = Path(temporary) / "switch_it.pyz"
        zipapp.create_archive(build, archive, compressed=True)
        for command in (["--help"], ["tray", "--help"], ["status", "--help"]):
            result = subprocess.run(
                [sys.executable, str(archive), *command],
                capture_output=True,
                check=False,
            )
            if result.returncode:
                raise ValueError(
                    "Build validation failed; the installed version was not replaced."
                )
        destination = source / "dist/switch_it.pyz"
        replace_file(destination, archive.read_bytes())
    return destination


def gui_command(uv, archive):
    command = [uv, "run", "--no-project", "--python", ">=3.11"]
    for dependency in TRAY_DEPENDENCIES:
        command.extend(["--with", dependency])
    return [*command, "python", str(archive), "tray"]


def desktop_exec(argument):
    # Desktop Entry values are unescaped once before Exec quoting is parsed.
    escaped = "".join(
        "\\" + char if char in '\\"`$' else char for char in str(argument)
    )
    return '"' + escaped.replace("\\", "\\\\").replace("%", "%%") + '"'


def linux_app(uv, archive, data_home):
    runner = archive.parent / "switch-it-tray"
    search = ":".join(
        dict.fromkeys(
            [*provider_paths(), str(Path.home() / ".local/bin"), "/usr/local/bin"]
        )
    )
    launcher = (
        "#!/bin/sh\nexport PATH="
        + shlex.quote(search)
        + ':"$PATH"\nexec '
        + shlex.join(gui_command(uv, archive))
        + "\n"
    )
    replace_file(runner, launcher.encode(), 0o755)
    icon = data_home / "icons/hicolor/1024x1024/apps/switch-it.png"
    replace_file(
        icon, files("switch_it_lib").joinpath("assets/switch-it.png").read_bytes()
    )
    desktop = data_home / "applications/switch-it.desktop"
    replace_file(
        desktop,
        (
            "[Desktop Entry]\nType=Application\nName=Switch-it\n"
            "Comment=Switch Codex, Claude and Antigravity accounts and view usage\n"
            f"Exec={desktop_exec(runner)}\nIcon=switch-it\nTerminal=false\n"
            "Categories=Development;Utility;\nStartupNotify=false\n"
        ).encode(),
    )
    return desktop


def windows_app(uv, archive, home):
    roaming = Path(os.environ.get("APPDATA", str(home / "AppData/Roaming")))
    destination = roaming / "Microsoft/Windows/Start Menu/Programs/Switch-it.lnk"
    destination.parent.mkdir(parents=True, exist_ok=True)
    powershell = shutil.which("powershell.exe") or shutil.which("powershell")
    if not powershell:
        raise ValueError(
            "Windows PowerShell is required to create the Start menu shortcut."
        )
    icon = archive.parent / "switch-it.ico"
    replace_file(
        icon, files("switch_it_lib").joinpath("assets/switch-it.ico").read_bytes()
    )
    command = "& " + " ".join(
        "'" + arg.replace("'", "''") + "'" for arg in gui_command(uv, archive)
    )
    search = provider_paths()
    if search:
        prefix = ";".join(search).replace("'", "''")
        command = "$env:Path = '" + prefix + ";' + $env:Path; " + command
    arguments = subprocess.list2cmdline(
        ["-NoProfile", "-WindowStyle", "Hidden", "-Command", command]
    )
    script = (
        "$ErrorActionPreference = 'Stop'; "
        "$link = (New-Object -ComObject WScript.Shell).CreateShortcut($env:SWITCH_IT_LINK_PATH); "
        "$link.TargetPath = $env:SWITCH_IT_LINK_TARGET; "
        "$link.Arguments = $env:SWITCH_IT_LINK_ARGS; "
        "$link.WorkingDirectory = $env:SWITCH_IT_LINK_WORKDIR; "
        "$link.Description = 'Switch Codex, Claude and Antigravity accounts and view usage'; "
        "$link.IconLocation = $env:SWITCH_IT_LINK_ICON; "
        "$link.Save()"
    )
    with tempfile.TemporaryDirectory(
        prefix=".switch-it-", dir=destination.parent
    ) as temporary:
        shortcut = Path(temporary) / "Switch-it.lnk"
        result = subprocess.run(
            [powershell, "-NoProfile", "-NonInteractive", "-Command", script],
            env={
                **os.environ,
                "SWITCH_IT_LINK_PATH": str(shortcut),
                "SWITCH_IT_LINK_TARGET": powershell,
                "SWITCH_IT_LINK_ARGS": arguments,
                "SWITCH_IT_LINK_WORKDIR": str(home),
                "SWITCH_IT_LINK_ICON": str(icon),
            },
            capture_output=True,
            check=False,
        )
        if result.returncode or not shortcut.is_file():
            raise ValueError(
                "Could not create the Start menu shortcut. Check Windows PowerShell availability."
            )
        os.replace(shortcut, destination)
    return destination


def launch_app(system, app, runner):
    """Open the freshly installed tray app; report whether it was started."""
    try:
        if system == "darwin":
            return (
                subprocess.run(
                    ["/usr/bin/open", str(app)], capture_output=True, check=False
                ).returncode
                == 0
            )
        if system == "win32":
            os.startfile(str(app))  # Opens the Start menu shortcut.
            return True
        subprocess.Popen(
            [str(runner)],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        return True
    except (OSError, AttributeError):
        return False


def install(source, uv, mode, system=None):
    system = sys.platform if system is None else system
    if system not in ("darwin", "linux", "win32"):
        raise ValueError("Supported operating systems: macOS, Linux and Windows.")
    if mode not in ("cli", "app", "both"):
        raise ValueError("Choose cli, app or both.")
    home = Path.home()
    windows = system == "win32"
    local = Path(os.environ.get("LOCALAPPDATA", str(home / "AppData/Local")))
    data_home = Path(
        os.environ.get(
            "XDG_DATA_HOME", str(local if windows else home / ".local/share")
        )
    ).expanduser()
    install_dir = data_home / "switch-it/bin"
    bin_dir = home / ".local/bin"
    if windows:
        local_bin = local / "bin"
        path_entries = [
            os.path.normcase(p.strip().strip('"').rstrip("\\/"))
            for p in os.environ.get("PATH", "").split(";")
            if p
        ]
        bin_dir = (
            local_bin
            if os.path.normcase(str(local_bin).rstrip("\\/")) in path_entries
            else install_dir
        )
    archive = build_archive(Path(source))
    notice(f"Built: {archive}", "success")
    if mode in ("app", "both"):
        # Always stop the old app, also when nothing seems to be running, so
        # it neither keeps old code nor holds files that are about to change.
        close_tray_processes()
    if mode != "app" or system != "darwin":
        installed = install_dir / "switch_it.pyz"
        replace_file(installed, archive.read_bytes())
    else:
        installed = archive
    results = {}
    if mode in ("cli", "both"):
        launcher = bin_dir / ("switch_it.cmd" if windows else "switch_it")
        command = [
            uv,
            "run",
            "--no-project",
            "--python",
            ">=3.11",
            "python",
            str(installed),
        ]
        if windows:
            line = " ".join('"' + arg.replace("%", "%%") + '"' for arg in command)
            content = "@echo off\r\n" + line + " %*\r\n"
        else:
            content = "#!/bin/sh\nexec " + shlex.join(command) + ' "$@"\n'
        replace_file(launcher, content.encode(), 0o755)
        results["cli"] = launcher
        notice(f"Installed CLI: {launcher}", "success")
        notice("Run: switch_it", "info")
        separator = ";" if windows else os.pathsep
        if str(bin_dir) not in os.environ.get("PATH", "").split(separator):
            notice(f"Add to PATH: {bin_dir}", "warning")
            if windows:
                escaped = str(bin_dir).replace("'", "''")
                notice(
                    "  [Environment]::SetEnvironmentVariable('Path', $env:Path + ';"
                    + escaped
                    + "', 'User')",
                    "info",
                )
            else:
                notice('  export PATH="$HOME/.local/bin:$PATH"', "info")
    if mode in ("app", "both"):
        if system == "darwin":
            app = build_app(
                archive,
                home / "Applications/Switch-it.app",
                uv,
                TRAY_DEPENDENCIES,
                replace=True,
            )
        elif system == "linux":
            app = linux_app(uv, installed, data_home)
        else:
            app = windows_app(uv, installed, home)
        results["app"] = app
        notice(f"Installed app: {app}", "success")
        if launch_app(system, app, installed.parent / "switch-it-tray"):
            notice("Started Switch-it.", "success")
        else:
            notice(
                "Could not start Switch-it. Open it from "
                + (
                    "Finder."
                    if system == "darwin"
                    else "your application menu."
                    if system == "linux"
                    else "the Start menu."
                ),
                "warning",
            )
        notice("First launch downloads GUI dependencies via uv.", "muted")
        if system == "linux":
            notice(
                "Linux requires an AppIndicator/GTK tray backend and a graphical desktop.",
                "warning",
            )
    return results


def main(argv=None):
    parser = ArgumentParser(prog="install", description=__doc__)
    parser.add_argument(
        "mode",
        nargs="?",
        choices=("cli", "app", "both"),
        help="What to install; prompts in a terminal, otherwise defaults to cli",
    )
    args = parser.parse_args(argv)
    mode = args.mode
    if mode is None:
        mode = "cli"
        if sys.stdin.isatty() and sys.stdout.isatty():
            notice("\nInstall switch-it", "title")
            notice(
                "  cli   Terminal command\n  app   Desktop tray app\n  both  CLI and app",
                "info",
            )
            mode = input("Choose cli / app / both [cli]: ").strip().lower() or "cli"
            while mode not in ("cli", "app", "both"):
                notice("Choose cli, app or both.", "warning")
                mode = input("Choose cli / app / both [cli]: ").strip().lower() or "cli"
    uv = shutil.which("uv")
    if not uv:
        raise ValueError("uv is required. Install it first: https://docs.astral.sh/uv/")
    labels = {"darwin": "macOS", "linux": "Linux", "win32": "Windows"}
    notice(f"Installing {mode} for {labels.get(sys.platform, sys.platform)}", "title")
    install(Path(__file__).resolve().parents[1], str(Path(uv).resolve()), mode)
    return 0
