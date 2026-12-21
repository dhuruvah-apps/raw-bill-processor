param(
    [Parameter(Mandatory = $true, Position = 0)]
    [ValidateSet("patch", "minor", "major", "prepatch", "preminor", "premajor", "prerelease")]
    [string]$Rule
)

# Bumps the semantic version in pyproject.toml (via Poetry) and keeps
# src\gst_auto\__init__.py in step. The installer version, EXE version info and
# output file names are derived from pyproject.toml by scripts\build_gui.ps1.
$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
Set-Location -Path $Root

poetry version $Rule
if ($LASTEXITCODE -ne 0) {
    throw "poetry version $Rule failed."
}
$NewVersion = (poetry version --short).Trim()
if ($NewVersion -notmatch '^\d+\.\d+\.\d+$') {
    throw "The installer needs a plain x.y.z version; got '$NewVersion'. Use patch, minor or major."
}

$InitPath = Join-Path $Root "src\gst_auto\__init__.py"
$Init = Get-Content -LiteralPath $InitPath -Raw
$Updated = $Init -replace '__version__ = "[^"]*"', "__version__ = `"$NewVersion`""
[System.IO.File]::WriteAllText($InitPath, $Updated, [System.Text.UTF8Encoding]::new($false))

Write-Host "[OK] Version is now $NewVersion" -ForegroundColor Green
