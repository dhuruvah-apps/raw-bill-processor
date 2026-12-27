$ErrorActionPreference = "Stop"
$SelfSignedCert = $false
if ($env:CREATE_SELF_SIGNED_CERT -eq "1") {
    & (Join-Path $PSScriptRoot "create_self_signed_cert.ps1")
    if ($LASTEXITCODE -ne 0) {
        throw "Self-signed certificate creation failed."
    }
    $SelfSignedCert = $true
}
$Root = Split-Path -Parent $PSScriptRoot
Set-Location -Path $Root

# pyproject.toml is the single source of truth for the release version.
$VersionMatch = Select-String -LiteralPath (Join-Path $Root "pyproject.toml") -Pattern '^version\s*=\s*"(\d+\.\d+\.\d+)"' | Select-Object -First 1
if (-not $VersionMatch) {
    throw "Could not read the version (x.y.z) from pyproject.toml."
}
$Version = $VersionMatch.Matches[0].Groups[1].Value

function Resolve-Wix {
    $WixCommand = Get-Command wix.exe -ErrorAction SilentlyContinue
    if ($WixCommand) {
        return $WixCommand.Source
    }

    $ToolPath = Join-Path $env:USERPROFILE ".dotnet\tools\wix.exe"
    if (Test-Path $ToolPath) {
        return $ToolPath
    }

    if (-not (Get-Command dotnet.exe -ErrorAction SilentlyContinue)) {
        throw "The .NET SDK is required to build the installer. Install .NET SDK 8."
    }
    dotnet tool install --global wix --version 5.0.2 | Out-Host
    if ($LASTEXITCODE -ne 0) {
        throw "Unable to install the WiX Toolset."
    }
    if (-not (Test-Path $ToolPath)) {
        throw "WiX was installed but wix.exe was not found at $ToolPath."
    }
    return $ToolPath
}

Write-Host "Building RawBillProcessor.exe..." -ForegroundColor Green
if (-not (Get-Command npm.cmd -ErrorAction SilentlyContinue)) {
    throw "Node.js/npm is required to convert the Dhuruvah Apps SVG logo."
}
$SharpRoot = (& npm.cmd root --global).Trim()
$SharpModule = Join-Path $SharpRoot "sharp-cli\node_modules\sharp"
if (-not (Test-Path $SharpModule)) {
    npm.cmd install --global sharp-cli
    if ($LASTEXITCODE -ne 0) {
        throw "Unable to install the Sharp SVG conversion CLI."
    }
    $SharpRoot = (& npm.cmd root --global).Trim()
    $SharpModule = Join-Path $SharpRoot "sharp-cli\node_modules\sharp"
}
$SvgPath = (Join-Path $Root "packaging\dhuruvah_apps_logo.svg").Replace("\", "/")
$PngPath = (Join-Path $Root "packaging\dhuruvah_apps_logo.png").Replace("\", "/")
$SharpModuleJs = $SharpModule.Replace("\", "/")
$NodeScript = "const sharp=require('$SharpModuleJs');sharp('$SvgPath').resize(256,256,{fit:'contain',background:{r:0,g:0,b:0,alpha:0}}).png().toFile('$PngPath')"
node.exe -e $NodeScript
if ($LASTEXITCODE -ne 0) {
    throw "SVG logo conversion failed with exit code $LASTEXITCODE."
}
poetry run python "packaging\create_logo.py"
if ($LASTEXITCODE -ne 0) {
    throw "Logo conversion failed with exit code $LASTEXITCODE."
}
poetry run pyinstaller --clean --noconfirm "packaging\RawBillProcessor.spec"
if ($LASTEXITCODE -ne 0) {
    throw "PyInstaller failed with exit code $LASTEXITCODE."
}

$ExePath = Join-Path $Root "dist\RawBillProcessor.exe"
if (-not (Test-Path $ExePath)) {
    throw "Build did not create $ExePath."
}
Write-Host ("RawBillProcessor.exe is {0} MB" -f [math]::Round((Get-Item -LiteralPath $ExePath).Length / 1MB, 1)) -ForegroundColor Green

# A trimmed or otherwise broken bundle passes every ordinary test, so run the packaged exe's own self-check
# (no network or API keys needed) and stop here rather than build an installer from it.
$SelfTestReport = Join-Path $Root "dist\selftest.txt"
Remove-Item -LiteralPath $SelfTestReport -Force -ErrorAction SilentlyContinue
$SelfTest = Start-Process -FilePath $ExePath -ArgumentList @("--selftest", "`"$SelfTestReport`"") -Wait -PassThru
if ($SelfTest.ExitCode -ne 0) {
    if (Test-Path $SelfTestReport) {
        Get-Content -LiteralPath $SelfTestReport | Write-Host
    }
    throw "The packaged exe failed its self-test (exit code $($SelfTest.ExitCode)). No installer was built."
}
Write-Host ("[OK] Self-test: " + (Get-Content -LiteralPath $SelfTestReport -Tail 1)) -ForegroundColor Green

Copy-Item -LiteralPath (Join-Path $Root ".env.example") -Destination (Join-Path $Root "dist\.env.example") -Force

$LicenseLines = Get-Content -LiteralPath (Join-Path $Root "LICENSE") | ForEach-Object {
    $_.Replace("\", "\\").Replace("{", "\{").Replace("}", "\}")
}
$LicenseRtf = "{\rtf1\ansi\deff0{\fonttbl{\f0\fmodern Consolas;}}\f0\fs18`r`n" + ($LicenseLines -join "\par`r`n") + "\par}"
[System.IO.File]::WriteAllText((Join-Path $Root "dist\License.rtf"), $LicenseRtf, [System.Text.Encoding]::ASCII)
$Hash = Get-FileHash -LiteralPath $ExePath -Algorithm SHA256
$HashRows = @("$($Hash.Hash)  RawBillProcessor.exe")

if ($SelfSignedCert) {
    $Cert = Get-ChildItem Cert:\CurrentUser\My -ErrorAction SilentlyContinue |
        Where-Object { $_.Subject -eq "CN=Dhuruvah Apps" -and $_.HasPrivateKey } |
        Sort-Object NotAfter -Descending |
        Select-Object -First 1
    if (-not $Cert) {
        throw "The newly created Dhuruvah Apps certificate was not found."
    }
} elseif ($env:CODE_SIGN_CERT_THUMBPRINT) {
    $Cert = Get-ChildItem Cert:\CurrentUser\My, Cert:\LocalMachine\My -ErrorAction SilentlyContinue |
        Where-Object { $_.Thumbprint -eq $env:CODE_SIGN_CERT_THUMBPRINT -and $_.HasPrivateKey } |
        Select-Object -First 1
    if (-not $Cert) {
        throw "Code-signing certificate $($env:CODE_SIGN_CERT_THUMBPRINT) was not found or has no private key."
    }

} else {
    Write-Warning "CODE_SIGN_CERT_THUMBPRINT is not set. The EXE is unsigned and may trigger SmartScreen."
}

if ($SelfSignedCert -or $env:CODE_SIGN_CERT_THUMBPRINT) {
    $SignParams = @{
        FilePath = $ExePath
        Certificate = $Cert
        HashAlgorithm = "SHA256"
    }
    if ($env:CODE_SIGN_TIMESTAMP_URL) {
        $SignParams.TimestampServer = $env:CODE_SIGN_TIMESTAMP_URL
    }
    $Signature = Set-AuthenticodeSignature @SignParams
    if ($Signature.Status -ne "Valid") {
        throw "Code signing failed: $($Signature.StatusMessage)"
    }
    Write-Host "[OK] Signed $ExePath" -ForegroundColor Green
    $Hash = Get-FileHash -LiteralPath $ExePath -Algorithm SHA256
    $HashRows = @("$($Hash.Hash)  RawBillProcessor.exe")
}

$WixExe = Resolve-Wix
& $WixExe extension add -g "WixToolset.UI.wixext/5.0.2"
if ($LASTEXITCODE -ne 0) {
    throw "Unable to install the WiX UI extension."
}

$InstallerPath = Join-Path $Root "dist\RawBillProcessor-$Version.msi"
& $WixExe build "-arch" "x64" "-ext" "WixToolset.UI.wixext" "-d" "Version=$Version" "-b" (Join-Path $Root "dist") `
    "-b" (Join-Path $Root "packaging") `
    "-out" $InstallerPath (Join-Path $Root "packaging\RawBillProcessor.wxs")
if ($LASTEXITCODE -ne 0) {
    throw "WiX installer build failed with exit code $LASTEXITCODE."
}
if (-not (Test-Path $InstallerPath)) {
    throw "Build did not create $InstallerPath."
}

if ($SelfSignedCert -or $env:CODE_SIGN_CERT_THUMBPRINT) {
    $InstallerSignParams = @{
        FilePath = $InstallerPath
        Certificate = $Cert
        HashAlgorithm = "SHA256"
    }
    if ($env:CODE_SIGN_TIMESTAMP_URL) {
        $InstallerSignParams.TimestampServer = $env:CODE_SIGN_TIMESTAMP_URL
    }
    $Signature = Set-AuthenticodeSignature @InstallerSignParams
    if ($Signature.Status -ne "Valid") {
        throw "Installer code signing failed: $($Signature.StatusMessage)"
    }
    Write-Host "[OK] Signed $InstallerPath" -ForegroundColor Green
}

$InstallerHash = Get-FileHash -LiteralPath $InstallerPath -Algorithm SHA256
$HashRows += "$($InstallerHash.Hash)  RawBillProcessor-$Version.msi"
$HashRows | Set-Content -LiteralPath (Join-Path $Root "dist\SHA256SUMS.txt") -Encoding ASCII

$ReleaseZip = Join-Path $Root "dist\RawBillProcessor-$Version.zip"
Compress-Archive -LiteralPath $ExePath, $InstallerPath, (Join-Path $Root "dist\.env.example"), (Join-Path $Root "dist\SHA256SUMS.txt") `
    -DestinationPath $ReleaseZip -Force
Write-Host "`n[OK] Built $ExePath" -ForegroundColor Green
Write-Host "[OK] Built installer: $InstallerPath" -ForegroundColor Green
Write-Host "[OK] Release ZIP: $ReleaseZip" -ForegroundColor Green
Write-Host "Install RawBillProcessor-$Version.msi. On first launch, enter the Gemini and Gmail settings from Settings > Application Settings."
