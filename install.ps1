# Build a Python zipapp and replace the local Windows installation. Safe to rerun.
$ErrorActionPreference = 'Stop'

$projectDir = if ($PSScriptRoot) { $PSScriptRoot } else { (Get-Location).Path }

$uvCommand = Get-Command uv -ErrorAction SilentlyContinue
if (-not $uvCommand) {
    Write-Host 'uv is required. Install it first: https://docs.astral.sh/uv/' -ForegroundColor Red
    exit 1
}
$uvBin = $uvCommand.Source

$localAppData = if ($env:LOCALAPPDATA) { $env:LOCALAPPDATA } else { Join-Path $HOME 'AppData/Local' }
$dataHome = if ($env:XDG_DATA_HOME) { $env:XDG_DATA_HOME } else { $localAppData }
$installDir = Join-Path (Join-Path $dataHome 'switch-it') 'bin'
$pyzPath = Join-Path $installDir 'switch_it.pyz'

# Prefer an existing LOCALAPPDATA\bin on PATH; otherwise put the launcher beside the archive.
$pathEntries = @($env:Path -split ';' | Where-Object { $_ } | ForEach-Object {
    $_.Trim().Trim('"').TrimEnd('\')
})
$localBin = Join-Path $localAppData 'bin'
$binDir = if ($pathEntries -contains $localBin.TrimEnd('\')) { $localBin } else { $installDir }
$launcher = Join-Path $binDir 'switch_it.cmd'

New-Item -ItemType Directory -Force -Path $installDir, $binDir | Out-Null

$buildScript = @'
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import zipapp

source = Path(sys.argv[1])
install_dir = Path(sys.argv[2])
dist = source / 'dist'
for directory in (dist, install_dir):
    directory.mkdir(parents=True, exist_ok=True)


def replace_file(destination, content):
    fd, temporary = tempfile.mkstemp(prefix='.switch-it-', dir=destination.parent)
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, destination)  # Replace existing files atomically.
    finally:
        Path(temporary).unlink(missing_ok=True)


with tempfile.TemporaryDirectory(prefix='switch-it-build-') as temporary:
    build = Path(temporary) / 'app'
    build.mkdir()
    shutil.copy2(source / 'switch_it.py', build / '__main__.py')
    shutil.copytree(source / 'switch_it_lib', build / 'switch_it_lib',
                    ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
    archive = Path(temporary) / 'switch_it.pyz'
    zipapp.create_archive(build, archive, compressed=True)
    # Validate the actual build before replacing an existing installation.
    subprocess.run([sys.executable, str(archive), '--help'], check=True,
                   stdout=subprocess.DEVNULL)
    content = archive.read_bytes()
    replace_file(dist / 'switch_it.pyz', content)
    replace_file(install_dir / 'switch_it.pyz', content)
'@

$buildScript | & $uvBin run --no-project --python '>=3.11' python - $projectDir $installDir
if ($LASTEXITCODE -ne 0) {
    Write-Host "Build failed (exit code $LASTEXITCODE)." -ForegroundColor Red
    exit $LASTEXITCODE
}

# The batch launcher runs the installed archive with uv; %* forwards all arguments.
$commandLine = '"' + $uvBin + '" run --no-project --python ">=3.11" python "' + $pyzPath + '" %*'
$launcherContent = "@echo off`r`n" + $commandLine + "`r`n"
$tempLauncher = Join-Path $binDir ('.switch-it-' + [guid]::NewGuid().ToString('N') + '.tmp')
try {
    [System.IO.File]::WriteAllText($tempLauncher, $launcherContent,
                                   [System.Text.UTF8Encoding]::new($false))
    if (Test-Path -LiteralPath $launcher) {
        [System.IO.File]::Replace($tempLauncher, $launcher, $null)
    } else {
        Move-Item -LiteralPath $tempLauncher -Destination $launcher -Force
    }
} finally {
    if (Test-Path -LiteralPath $tempLauncher) {
        Remove-Item -LiteralPath $tempLauncher -Force
    }
}

Write-Host "Built:     $(Join-Path $projectDir 'dist\switch_it.pyz')"
Write-Host "Installed: $launcher"
Write-Host 'Run: switch_it'
if ($pathEntries -notcontains $binDir.TrimEnd('\')) {
    Write-Host 'Add this directory to your PATH, then open a new terminal:'
    Write-Host "  $binDir"
    Write-Host ('  [Environment]::SetEnvironmentVariable("Path", $env:Path + ";'
                + $binDir + '", "User")')
}
