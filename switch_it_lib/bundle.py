"""Build a movable macOS menu bar app around the same CLI archive."""

import os
import plistlib
import shlex
import shutil
import tempfile
import zipapp
import zipfile
from pathlib import Path


def provider_paths():
    paths = []
    for tool in ("codex", "claude", "agy"):
        found = shutil.which(tool)
        if found:
            paths.append(str(Path(found).parent))
    return list(dict.fromkeys(paths))


def build_app(entrypoint, destination, uv, dependencies, *, replace=False):
    destination = Path(destination).expanduser().absolute()
    if destination.is_symlink():
        raise ValueError(f"Refusing to replace an app symlink: {destination}")
    destination = destination.parent.resolve() / destination.name
    if destination.suffix != ".app":
        raise ValueError("Choose a destination ending in .app.")
    if destination.exists():
        if not replace:
            raise ValueError(
                f"App already exists: {destination}. Choose a new output path."
            )
        try:
            info = plistlib.loads((destination / "Contents/Info.plist").read_bytes())
        except (ValueError, OSError):
            raise ValueError(
                f"Refusing to replace an unrecognized app: {destination}"
            ) from None
        if (
            not isinstance(info, dict)
            or info.get("CFBundleIdentifier") != "local.switch-it.tray"
        ):
            raise ValueError(f"Refusing to replace an unrelated app: {destination}")
    destination.parent.mkdir(parents=True, exist_ok=True)
    # Finish the complete bundle in a sibling temporary directory before publishing.
    with tempfile.TemporaryDirectory(
        prefix=".switch-it-app-", dir=destination.parent
    ) as temporary:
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
            shutil.copytree(
                entrypoint.parent / "switch_it_lib",
                source / "switch_it_lib",
                ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
            )
            zipapp.create_archive(source, archive, compressed=True)
        with zipfile.ZipFile(archive) as built:
            (resources / "switch-it.icns").write_bytes(
                built.read("switch_it_lib/assets/switch-it.icns")
            )
        # Finder does not inherit the user's interactive shell PATH.
        search = [
            *provider_paths(),
            str(Path.home() / ".local/bin"),
            "/opt/homebrew/bin",
            "/usr/local/bin",
        ]
        command = [uv, "run", "--no-project", "--python", ">=3.11"]
        for dependency in dependencies:
            command.extend(["--with", dependency])
        launcher = (
            "#!/bin/sh\n"
            'app_dir=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)\n'
            f'export PATH={shlex.quote(":".join(dict.fromkeys(search)))}:"$PATH"\n'
            "exec "
            + shlex.join(command)
            + ' python "$app_dir/Resources/switch_it.pyz" tray\n'
        )
        executable.write_text(launcher)
        executable.chmod(0o755)
        with (contents / "Info.plist").open("wb") as stream:
            plistlib.dump(
                {
                    "CFBundleName": "Switch-it",
                    "CFBundleDisplayName": "Switch-it",
                    "CFBundleIdentifier": "local.switch-it.tray",
                    "CFBundleExecutable": "switch-it",
                    "CFBundlePackageType": "APPL",
                    "CFBundleVersion": "1",
                    "CFBundleShortVersionString": "1.0",
                    "LSUIElement": True,
                    "CFBundleIconFile": "switch-it.icns",
                    "NSHighResolutionCapable": True,
                },
                stream,
            )
        backup = None
        if destination.exists():
            # Keep rollback data outside the temporary build directory so an
            # unsuccessful rollback cannot cause it to be removed automatically.
            backup = Path(
                tempfile.mkdtemp(prefix=".switch-it-previous-", dir=destination.parent)
            )
            os.rename(destination, backup / "Switch-it.app")
        try:
            os.rename(contents.parent, destination)
        except OSError:
            if backup is not None:
                os.rename(backup / "Switch-it.app", destination)
                backup.rmdir()
            raise
        if backup is not None:
            shutil.rmtree(backup)
    return destination
