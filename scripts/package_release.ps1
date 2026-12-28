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

# The MSI's payload is already compressed, so the ZIP stores it as is: less work, same size. The ZIP is made
# with .NET directly: Compress-Archive differs between Windows PowerShell and PowerShell 7 (on Linux it cannot
# find a dot-file such as .env.example), and this script runs on both.
$Zip = Join-Path $OutDir "RawBillProcessor-$Version.zip"
Add-Type -AssemblyName System.IO.Compression
Add-Type -AssemblyName System.IO.Compression.FileSystem
$Zip = [System.IO.Path]::GetFullPath($Zip)
Remove-Item -LiteralPath $Zip -Force -ErrorAction SilentlyContinue
$Entries = @($InstallerPath, (Resolve-Path -LiteralPath $EnvExample).Path, (Resolve-Path -LiteralPath $Sums).Path)
$Archive = [System.IO.Compression.ZipFile]::Open($Zip, [System.IO.Compression.ZipArchiveMode]::Create)
try {
    foreach ($Entry in $Entries) {
        [void][System.IO.Compression.ZipFileExtensions]::CreateEntryFromFile(
            $Archive, $Entry, [System.IO.Path]::GetFileName($Entry), [System.IO.Compression.CompressionLevel]::NoCompression)
    }
} finally {
    $Archive.Dispose()
}

Write-Host ("[OK] Release ZIP ({0} MB, installer and checksum only): {1}" -f [math]::Round((Get-Item -LiteralPath $Zip).Length / 1MB, 1), $Zip) -ForegroundColor Green
