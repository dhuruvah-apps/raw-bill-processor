param(
    [Parameter(Mandatory = $true)][string]$Installer,
    [Parameter(Mandatory = $true)][string]$Version,
    [Parameter(Mandatory = $true)][string]$OutDir
)
# Writes SHA256SUMS.txt for the installer.
# Runs at the end of the build, and again after the installer has been signed: signing changes the MSI,
# so the checksum published with it has to be made from the signed file.
$ErrorActionPreference = "Stop"

New-Item -ItemType Directory -Force -Path $OutDir | Out-Null
$InstallerPath = (Resolve-Path -LiteralPath $Installer).Path
$InstallerName = "RawBillProcessor-$Version.msi"
if ((Split-Path -Leaf $InstallerPath) -ne $InstallerName) {
    throw "Expected the installer to be named $InstallerName, but it is $(Split-Path -Leaf $InstallerPath)."
}

$Sums = Join-Path $OutDir "SHA256SUMS.txt"
"$((Get-FileHash -LiteralPath $InstallerPath -Algorithm SHA256).Hash)  $InstallerName" | Set-Content -LiteralPath $Sums -Encoding ASCII
Write-Host "[OK] Checksum written: $Sums" -ForegroundColor Green
