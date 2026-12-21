$ErrorActionPreference = "Stop"

$Subject = "CN=Dhuruvah Apps"
$Password = if ($env:CODE_SIGN_PFX_PASSWORD) {
    ConvertTo-SecureString $env:CODE_SIGN_PFX_PASSWORD -AsPlainText -Force
} else {
    Read-Host "Certificate export password" -AsSecureString
}
$CertPath = Join-Path (Split-Path -Parent $PSScriptRoot) "dist\DhuruvahApps-CodeSigning.pfx"

$Cert = Get-ChildItem Cert:\CurrentUser\My -ErrorAction SilentlyContinue |
    Where-Object {
        $_.Subject -eq $Subject -and
        $_.HasPrivateKey -and
        $_.NotAfter -gt (Get-Date)
    } |
    Sort-Object NotAfter -Descending |
    Select-Object -First 1

if ($Cert) {
    Write-Host "[OK] Reusing existing self-signed code-signing certificate."
} else {
    $Cert = New-SelfSignedCertificate `
        -Subject $Subject `
        -Type CodeSigningCert `
        -CertStoreLocation "Cert:\CurrentUser\My" `
        -NotAfter (Get-Date).AddYears(3) `
        -KeyAlgorithm RSA `
        -KeyLength 3072 `
        -HashAlgorithm SHA256 `
        -KeyExportPolicy Exportable `
        -KeyUsage DigitalSignature
    Write-Host "[OK] Created self-signed code-signing certificate."
}

New-Item -ItemType Directory -Force -Path (Split-Path -Parent $CertPath) | Out-Null
Export-PfxCertificate -Cert $Cert -FilePath $CertPath -Password $Password | Out-Null
& certutil.exe -user -p $env:CODE_SIGN_PFX_PASSWORD -importPFX Root $CertPath | Out-Null
if ($LASTEXITCODE -ne 0) {
    throw "Unable to trust the self-signed certificate in the current user's root store."
}

Write-Host "Subject: $Subject"
Write-Host "Thumbprint: $($Cert.Thumbprint)"
Write-Host "PFX: $CertPath"
Write-Warning "This certificate is not publicly trusted. Install the PFX on target Windows machines to remove trust warnings."
