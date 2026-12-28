param(
    [Parameter(Mandatory = $true)][string]$Installer,
    [Parameter(Mandatory = $true)][string]$Version,
    [Parameter(Mandatory = $true)][string]$EnvExample,
    [Parameter(Mandatory = $true)][string]$OutDir
)
# Writes SHA256SUMS.txt for the installer and the release ZIP (installer, .env.example and the checksum).
# Runs at the end of the build, and again after the installer has been signed: signing changes the MSI,
# so its checksum and the ZIP that holds it have to be made from the signed file.
$ErrorActionPreference = "Stop"

New-Item -ItemType Directory -Force -Path $OutDir | Out-Null
$InstallerPath = (Resolve-Path -LiteralPath $Installer).Path
$InstallerName = "RawBillProcessor-$Version.msi"
if ((Split-Path -Leaf $InstallerPath) -ne $InstallerName) {
    throw "Expected the installer to be named $InstallerName, but it is $(Split-Path -Leaf $InstallerPath)."
}

$Sums = Join-Path $OutDir "SHA256SUMS.txt"
"$((Get-FileHash -LiteralPath $InstallerPath -Algorithm SHA256).Hash)  $InstallerName" | Set-Content -LiteralPath $Sums -Encoding ASCII

# The MSI's payload is already compressed, so the ZIP stores it as is: less work, same size.
$Zip = Join-Path $OutDir "RawBillProcessor-$Version.zip"
Compress-Archive -LiteralPath $InstallerPath, (Resolve-Path -LiteralPath $EnvExample).Path, $Sums `
    -DestinationPath $Zip -CompressionLevel NoCompression -Force

Write-Host ("[OK] Release ZIP ({0} MB, installer and checksum only): {1}" -f [math]::Round((Get-Item -LiteralPath $Zip).Length / 1MB, 1), $Zip) -ForegroundColor Green
