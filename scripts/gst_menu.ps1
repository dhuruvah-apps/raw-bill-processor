$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
Set-Location -Path $Root

$EnvFile = Join-Path $Root ".env"
if (Test-Path $EnvFile) {
    Get-Content $EnvFile | ForEach-Object {
        $Line = $_.Trim()
        if ($Line -and -not $Line.StartsWith("#") -and $Line.Contains("=")) {
            $Key, $Val = $Line -split "=", 2
            [System.Environment]::SetEnvironmentVariable($Key.Trim(), $Val.Trim(), "Process")
        }
    }
}

# Resolve Python executable (Local .venv -> Poetry active env -> System python)
$PythonExe = ""
if (Test-Path ".\.venv\Scripts\python.exe") {
    $PythonExe = (Resolve-Path ".\.venv\Scripts\python.exe").Path
} elseif (Test-Path ".\venv\Scripts\python.exe") {
    $PythonExe = (Resolve-Path ".\venv\Scripts\python.exe").Path
} elseif (Get-Command poetry -ErrorAction SilentlyContinue) {
    $PoetryPy = (& poetry env info --executable 2>$null).Trim()
    if ($PoetryPy -and (Test-Path $PoetryPy)) {
        $PythonExe = $PoetryPy
    }
}
if (-not $PythonExe) {
    $PythonExe = (Get-Command python).Source
}

$Period = (Get-Date).AddMonths(-1).ToString("MM-yyyy")

function Invoke-Gst {
    & $PythonExe -m gst_auto @args
}

function Pause-Menu {
    Write-Host ""
    Read-Host "Press Enter to return to the menu"
}

function Start-ClientOnboardingWizard {
    Write-Host "`n--- Quick Client Onboarding Wizard ---" -ForegroundColor Green
    $MasterPath = Join-Path $Root "data\client_master.csv"

    $ExistingRows = @()
    $MaxNum = 0
    if (Test-Path $MasterPath) {
        $ExistingRows = @(Import-Csv -Path $MasterPath)
        foreach ($Row in $ExistingRows) {
            if ($Row.client_code -match "^C(\d+)$") {
                $Num = [int]$Matches[1]
                if ($Num -gt $MaxNum) { $MaxNum = $Num }
            }
        }
    } else {
        "client_code,legal_name,gstin,filing_frequency,client_email,client_whatsapp" | Set-Content -Path $MasterPath -Encoding UTF8
    }

    $SuggestedCode = "C" + ($MaxNum + 1).ToString("D3")
    $CodeIn = (Read-Host "Client Code [default: $SuggestedCode]").Trim().ToUpper()
    if (-not $CodeIn) { $CodeIn = $SuggestedCode }

    $NameIn = (Read-Host "Client Legal / Trade Name").Trim()
    if (-not $NameIn) {
        Write-Host "[WARN] Legal name is required. Aborting." -ForegroundColor Red
        return
    }

    $GstinIn = (Read-Host "15-Digit GSTIN (e.g., 33AABCU9603R1ZM)").Trim().ToUpper()
    if ($GstinIn -notmatch "^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z]{1}[1-9A-Z]{1}Z[0-9A-Z]{1}$") {
        Write-Host "[WARN] Invalid 15-character GSTIN format: $GstinIn" -ForegroundColor Red
        return
    }

    foreach ($Row in $ExistingRows) {
        if ($Row.gstin.Trim().ToUpper() -eq $GstinIn) {
            Write-Host "[WARN] GSTIN $GstinIn already exists under $($Row.client_code) ($($Row.legal_name))." -ForegroundColor Red
            return
        }
        if ($Row.client_code.Trim().ToUpper() -eq $CodeIn) {
            Write-Host "[WARN] Client Code $CodeIn already exists ($($Row.legal_name))." -ForegroundColor Red
            return
        }
    }

    $FreqIn = (Read-Host "Filing Frequency (Monthly or QRMP) [default: Monthly]").Trim()
    $FreqIn = if ($FreqIn -ieq "QRMP") { "QRMP" } else { "Monthly" }

    $EmailIn = (Read-Host "Client Email Address").Trim()
    $WhatsappIn = (Read-Host "Client WhatsApp Number with 91 prefix (e.g., 919840000021)").Trim()

    $NewClientObj = [PSCustomObject]@{
        client_code      = $CodeIn
        legal_name       = $NameIn
        gstin            = $GstinIn
        filing_frequency = $FreqIn
        client_email     = $EmailIn
        client_whatsapp  = $WhatsappIn
    }
    $NewClientObj | Export-Csv -Path $MasterPath -Append -NoTypeInformation -Encoding UTF8
    Write-Host "`n[OK] Added $CodeIn - $NameIn ($GstinIn) to client_master.csv" -ForegroundColor Green

    Write-Host "Provisioning FY 2026-27 folder structure..." -ForegroundColor Cyan
    Invoke-Gst setup-clients
}

while ($true) {
    Clear-Host
    Write-Host "==================================================================" -ForegroundColor Cyan
    Write-Host "        GST COMPLIANCE AUTOMATION CONSOLE (CLIENT SUITE)          " -ForegroundColor Cyan
    Write-Host "==================================================================" -ForegroundColor Cyan
    Write-Host "  Active Return Period : " -NoNewline
    Write-Host "$Period" -ForegroundColor Yellow -NoNewline
    Write-Host "   (Press 'P' to change period)"
    Write-Host "------------------------------------------------------------------"
    Write-Host "  [1]  Run Morning Intake, Gmail Fetch & Hygiene Checks"
    Write-Host "  [2]  Build & Freeze GSTR-1 Snapshots (gst gstr1)"
    Write-Host "  [3]  Reconcile Purchases vs. GSTR-2B & Vendor Reminders (gst gstr2b)"
    Write-Host "  [4]  Compute GSTR-3B Set-Offs & Challan Approvals (gst gstr3b)"
    Write-Host "  [5]  Log Filed Return ARN (GSTR-1 or GSTR-3B)"
    Write-Host "  [6]  Log Portal Notice (ASMT-10 / DRC-01) or Close With Reply ARN"
    Write-Host "  [7]  View Filing Register & Open Notice SLA Deadlines"
    Write-Host "  [8]  Generate Annual GSTR-9 / 9C Audit Workbook (FY 2026-27)"
    Write-Host "  [9]  Open Executive Practice Health Dashboard (All Clients)"
    Write-Host "  [10] Onboard New Client (Add to Master CSV & Create Folders)"
    Write-Host "  [0]  Exit"
    Write-Host "==================================================================" -ForegroundColor Cyan

    $Choice = (Read-Host "Select an option [0-10 or P]").Trim().ToUpper()

    switch ($Choice) {
        "P" {
            $NewPeriod = (Read-Host "Enter Return Period (MM-YYYY, e.g., 11-2026)").Trim()
            if ($NewPeriod -match "^(0[1-9]|1[0-2])-20[0-9]{2}$") {
                $Period = $NewPeriod
            } else {
                Write-Host "[WARN] Invalid format. Use MM-YYYY (e.g., 11-2026)." -ForegroundColor Red
                Pause-Menu
            }
        }

        "1" {
            Write-Host "`nRunning Morning Intake, Gmail Fetch & Hygiene Checks for $Period..." -ForegroundColor Green
            & (Join-Path $PSScriptRoot "setup_and_run_phase1.ps1") -Period $Period
        }

        "2" {
            Write-Host "`n--- GSTR-1 Build & Snapshot Freeze ($Period) ---" -ForegroundColor Green
            $NilOpt = (Read-Host "Auto-create Nil GSTR-1 for silent clients with 0 uploads? (Y/N) [default: N]").Trim().ToUpper()
            $RefreezeOpt = (Read-Host "Force re-freeze if source CSV changed? (Y/N) [default: N]").Trim().ToUpper()

            $ArgsList = @("gstr1", $Period)
            if ($NilOpt -eq "Y") { $ArgsList += "--create-nil-for-missing" }
            if ($RefreezeOpt -eq "Y") { $ArgsList += "--refreeze" }

            Invoke-Gst @ArgsList
            Pause-Menu
        }

        "3" {
            Write-Host "`n--- GSTR-2B & IMS Reconciliation ($Period) ---" -ForegroundColor Green
            Invoke-Gst gstr2b $Period

            if (Test-Path ".\reports\$Period\06_GSTR2B\vendor_itc_followup_$Period.csv") {
                $VendOpt = (Read-Host "`nSend ITC follow-up emails to missing/mismatched vendors now? (Y/N/D for Dry-Run) [default: N]").Trim().ToUpper()
                if ($VendOpt -eq "D") {
                    Invoke-Gst send-vendor-reminders $Period --dry-run
                } elseif ($VendOpt -eq "Y") {
                    $CcOpt = (Read-Host "CC respective clients on vendor emails? (Y/N) [default: Y]").Trim().ToUpper()
                    if ($CcOpt -eq "N") {
                        Invoke-Gst send-vendor-reminders $Period
                    } else {
                        Invoke-Gst send-vendor-reminders $Period --cc-client
                    }
                }
            }
            Pause-Menu
        }

        "4" {
            Write-Host "`n--- GSTR-3B Set-Off & Cash Challans ($Period) ---" -ForegroundColor Green
            Invoke-Gst gstr3b $Period

            $AlertOpt = (Read-Host "`nEmail GSTR-3B challan approval summaries to clients? (Y/N/D for Dry-Run) [default: N]").Trim().ToUpper()
            if ($AlertOpt -eq "D") {
                Invoke-Gst gstr3b $Period --dry-run --include-zero-cash
            } elseif ($AlertOpt -eq "Y") {
                $ZeroOpt = (Read-Host "Include clients with Rs. 0.00 cash payable too? (Y/N) [default: Y]").Trim().ToUpper()
                if ($ZeroOpt -eq "N") {
                    Invoke-Gst gstr3b $Period --send-alerts
                } else {
                    Invoke-Gst gstr3b $Period --send-alerts --include-zero-cash
                }
            }
            Pause-Menu
        }

        "5" {
            Write-Host "`n--- Log Filed Return ARN ($Period) ---" -ForegroundColor Green
            $GstinIn = (Read-Host "Client 15-digit GSTIN").Trim().ToUpper()
            $RTypeIn = (Read-Host "Return Type (GSTR1 or GSTR3B)").Trim().ToUpper()
            $ArnIn   = (Read-Host "ARN Number (e.g., AA3311260098123)").Trim().ToUpper()
            $DefaultDate = (Get-Date).ToString("yyyy-MM-dd")
            $FDateIn = (Read-Host "Filed Date YYYY-MM-DD [default: $DefaultDate]").Trim()
            if (-not $FDateIn) { $FDateIn = $DefaultDate }

            if ($GstinIn -and $RTypeIn -and $ArnIn) {
                Invoke-Gst filing --log-arn $GstinIn $Period $RTypeIn $ArnIn $FDateIn
            } else {
                Write-Host "[WARN] GSTIN, Return Type, and ARN are required." -ForegroundColor Red
            }
            Pause-Menu
        }

        "6" {
            Write-Host "`n--- Portal Notice & DRC-01 / ASMT-10 Manager ---" -ForegroundColor Green
            Write-Host "  [A] Log a NEW portal notice (ASMT-10 / DRC-01 / DRC-01A / REG-17)"
            Write-Host "  [B] Close an existing notice with Reply ARN"
            $SubChoice = (Read-Host "Choose [A/B]").Trim().ToUpper()

            if ($SubChoice -eq "A") {
                $GstinIn  = (Read-Host "Client 15-digit GSTIN").Trim().ToUpper()
                $FormIn   = (Read-Host "Form Type (ASMT-10, DRC-01, DRC-01A, REG-17)").Trim().ToUpper()
                $RefIn    = (Read-Host "Notice Reference ID").Trim().ToUpper()
                $IssueIn  = (Read-Host "Issue Date (YYYY-MM-DD)").Trim()
                $DemandIn = (Read-Host "Demand / Exposure Amount in Rs. [default: 0]").Trim()
                if (-not $DemandIn) { $DemandIn = "0" }
                $DueIn    = (Read-Host "Custom Reply Due Date YYYY-MM-DD [leave blank for statutory auto-SLA]").Trim()

                if ($DueIn) {
                    Invoke-Gst filing --log-notice $GstinIn $FormIn $RefIn $IssueIn $DemandIn $DueIn
                } else {
                    Invoke-Gst filing --log-notice $GstinIn $FormIn $RefIn $IssueIn $DemandIn
                }
            } elseif ($SubChoice -eq "B") {
                $RefIn   = (Read-Host "Notice Reference ID to close").Trim().ToUpper()
                $RArnIn  = (Read-Host "Reply ARN (DRC-06 / ASMT-11)").Trim().ToUpper()
                $DefaultDate = (Get-Date).ToString("yyyy-MM-dd")
                $RDateIn = (Read-Host "Reply Filed Date YYYY-MM-DD [default: $DefaultDate]").Trim()
                if (-not $RDateIn) { $RDateIn = $DefaultDate }

                Invoke-Gst filing --log-notice-reply $RefIn $RArnIn $RDateIn
            }
            Pause-Menu
        }

        "7" {
            Write-Host "`n--- Filing Register & Notice SLA Status ($Period) ---" -ForegroundColor Green
            Invoke-Gst filing $Period --send-notice-alerts
            Pause-Menu
        }

        "8" {
            Write-Host "`n--- Generating Annual GSTR-9 / 9C Audit Workbook ---" -ForegroundColor Green
            Invoke-Gst filing $Period --annual-gstr9
            Pause-Menu
        }

        "9" {
            Write-Host "`n--- Refreshing Executive Practice Health Dashboard ($Period) ---" -ForegroundColor Green
            Invoke-Gst overview $Period
            $DashFile = Join-Path $Root "reports\$Period\10_Dashboard\practice_health_dashboard_$Period.xlsx"
            if (Test-Path $DashFile) {
                $OpenOpt = (Read-Host "Open practice_health_dashboard_$Period.xlsx in Excel now? (Y/N) [default: Y]").Trim().ToUpper()
                if ($OpenOpt -ne "N") {
                    Start-Process $DashFile
                }
            }
            Pause-Menu
        }

        "10" {
            Start-ClientOnboardingWizard
            Pause-Menu
        }

        "0" {
            Write-Host "Exiting GST Automation Console." -ForegroundColor Cyan
            exit 0
        }

        default {
            Write-Host "[WARN] Invalid option. Choose 0-10 or P." -ForegroundColor Red
            Start-Sleep -Seconds 1
        }
    }
}
