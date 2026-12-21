"""Build a movable macOS menu bar app around the same CLI archive."""

import os
from pathlib import Path
import plistlib
import shlex
import shutil
import tempfile
import zipfile
import zipapp


def build_app(entrypoint, destination, uv, dependencies):
    destination = Path(destination).expanduser().resolve()
    if destination.suffix != ".app":
        raise ValueError("Choose a destination ending in .app.")
    if destination.exists():
        raise ValueError(f"App already exists: {destination}. Choose a new output path.")
    destination.parent.mkdir(parents=True, exist_ok=True)
    # Finish the complete bundle in a sibling temporary directory before publishing.
    with tempfile.TemporaryDirectory(prefix=".switch-it-app-", dir=destination.parent) as temporary:
        root = Path(temporary)
        contents = root / "Switch-it.app/Contents"
        executable = contents / "MacOS/switch-it"
        resources = contents / "Resources"
        executable.parent.mkdir(parents=True)
        resources.mkdir()
        entrypoint = Path(entrypoint).resolve()
        archive = resources / "switch_it.pyz"
        if zipfile.is_zipfile(entrypoint):
            shutil.copyfile(entrypoint, archive)
        else:
            source = root / "source"
            source.mkdir()
            shutil.copyfile(entrypoint, source / "__main__.py")
            shutil.copytree(entrypoint.parent / "switch_it_lib", source / "switch_it_lib",
                            ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
            zipapp.create_archive(source, archive, compressed=True)
        # Finder does not inherit the user's interactive shell PATH.
        search = [str(Path.home() / ".local/bin"), "/opt/homebrew/bin", "/usr/local/bin"]
        for tool in ("codex", "claude"):
            found = shutil.which(tool)
            if found:
                search.insert(0, str(Path(found).parent))
        command = [uv, "run", "--no-project", "--python", ">=3.11"]
        for dependency in dependencies:
            command.extend(["--with", dependency])
        launcher = ("#!/bin/sh\n"
                    'app_dir=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)\n'
                    f"export PATH={shlex.quote(':'.join(dict.fromkeys(search)))}:\"$PATH\"\n"
                    "exec " + shlex.join(command) + ' python "$app_dir/Resources/switch_it.pyz" tray\n')
        executable.write_text(launcher)
        executable.chmod(0o755)
        with (contents / "Info.plist").open("wb") as stream:
            plistlib.dump({
                "CFBundleName": "Switch-it", "CFBundleDisplayName": "Switch-it",
                "CFBundleIdentifier": "local.switch-it.tray", "CFBundleExecutable": "switch-it",
                "CFBundlePackageType": "APPL", "CFBundleVersion": "1",
                "CFBundleShortVersionString": "1.0", "LSUIElement": True,
                "NSHighResolutionCapable": True,
            }, stream)
        os.rename(contents.parent, destination)
    return destination
