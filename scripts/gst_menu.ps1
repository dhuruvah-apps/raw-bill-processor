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

while ($true) {
    Clear-Host
    Write-Host "==================================================================" -ForegroundColor Cyan
    Write-Host "             RAW BILL PROCESSING & TALLY EXPORT                    " -ForegroundColor Cyan
    Write-Host "==================================================================" -ForegroundColor Cyan
    Write-Host "  Active Return Period : " -NoNewline
    Write-Host "$Period" -ForegroundColor Yellow -NoNewline
    Write-Host "   (Press 'P' to change period)"
    Write-Host "------------------------------------------------------------------"
    Write-Host "  [1] Process Raw Bills (watch incoming files)"
    Write-Host "  [2] Retry Failed Bill Processing"
    Write-Host "  [3] Review Processed Bills (approve/reject)"
    Write-Host "  [4] View Raw Bill Intake Status"
    Write-Host "  [5] Export Approved Bills to Tally Prime XML"
    Write-Host "  [0] Exit"
    Write-Host "==================================================================" -ForegroundColor Cyan

    $Choice = (Read-Host "Select an option [0-5 or P]").Trim().ToUpper()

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
            Write-Host "`n--- Process Raw Bills ---" -ForegroundColor Green
            Invoke-Gst intake
            Pause-Menu
        }

        "2" {
            Write-Host "`n--- Retry Failed Bill Processing ---" -ForegroundColor Green
            Invoke-Gst intake --retry-failed
            Pause-Menu
        }

        "3" {
            Write-Host "`n--- Review Processed Bills ($Period) ---" -ForegroundColor Green
            $OperatorName = (Read-Host "Operator name").Trim()
            if (-not $OperatorName) { $OperatorName = "operator" }
            Invoke-Gst bill-review $Period --queue --operator $OperatorName
            Pause-Menu
        }

        "4" {
            Write-Host "`n--- Raw Bill Intake Status ($Period) ---" -ForegroundColor Green
            Invoke-Gst intake-status $Period
            Pause-Menu
        }

        "5" {
            Write-Host "`n--- Export Approved Bills to Tally Prime XML ($Period) ---" -ForegroundColor Green
            Invoke-Gst tally-export $Period
            Pause-Menu
        }

        "0" {
            Write-Host "Exiting Raw Bill Processing Console." -ForegroundColor Cyan
            exit 0
        }

        default {
            Write-Host "[WARN] Invalid option. Choose 0-5 or P." -ForegroundColor Red
            Start-Sleep -Seconds 1
        }
    }
}
