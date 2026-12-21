# Usage: .\install.ps1 [cli|app|both]. Shares OS-aware installation with install.sh.
$ErrorActionPreference = 'Stop'

$projectDir = if ($PSScriptRoot) { $PSScriptRoot } else { (Get-Location).Path }
$uvCommand = Get-Command uv -ErrorAction SilentlyContinue
if (-not $uvCommand) {
    Write-Host 'uv is required. Install it first: https://docs.astral.sh/uv/' -ForegroundColor Red
    exit 1
}
& $uvCommand.Source run --no-project --python '>=3.11' python (Join-Path $projectDir 'install.py') @args
exit $LASTEXITCODE
