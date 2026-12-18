param(
    [switch]$InstallSchedule,
    [switch]$Auto,
    [switch]$SkipGmail,
    [string]$Period = ""
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
Set-Location -Path $Root

$TaskName = "GST_Phase1_Daily_Intake"
$LogDir = Join-Path $Root "logs\pipeline"
New-Item -ItemType Directory -Path $LogDir -Force | Out-Null
$LogFile = Join-Path $LogDir ("phase1_schedule_{0}.log" -f (Get-Date -Format "yyyy-MM-dd"))
$EnvFile = Join-Path $Root ".env"

function Write-Log {
    param(
        [string]$Message,
        [string]$Color = "White"
    )
    $Stamp = Get-Date -Format "yyyy-MM-dd HH:mm:ss"
    $Line = "[$Stamp] $Message"
    Add-Content -Path $LogFile -Value $Line -ErrorAction SilentlyContinue
    if (-not $Auto) {
        Write-Host $Line -ForegroundColor $Color
    }
}

function Resolve-PythonInterpreter {
    if (Test-Path ".\.venv\Scripts\python.exe") {
        return (Resolve-Path ".\.venv\Scripts\python.exe").Path
    }
    if (Test-Path ".\venv\Scripts\python.exe") {
        return (Resolve-Path ".\venv\Scripts\python.exe").Path
    }

    $PrevErr = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        if (Get-Command poetry -ErrorAction SilentlyContinue) {
            $PoetryPy = (& poetry env info --executable 2>$null | Select-Object -First 1)
            if ($PoetryPy -and (Test-Path $PoetryPy.Trim())) {
                return $PoetryPy.Trim()
            }
        }
    } finally {
        $ErrorActionPreference = $PrevErr
    }

    $SysPy = Get-Command python -ErrorAction SilentlyContinue
    if ($SysPy) {
        return $SysPy.Source
    }
    throw "No Python interpreter found in .venv, Poetry, or system PATH."
}

function Invoke-PythonStep {
    param(
        [string]$ScriptName,
        [string[]]$ScriptArgs
    )
    $PrevPref = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        $Output = & $PythonExe -m gst_auto $ScriptName @ScriptArgs 2>&1 | Out-String
        $ExitCode = $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $PrevPref
    }

    $Trimmed = $Output.Trim()
    if ($Trimmed) {
        Add-Content -Path $LogFile -Value $Trimmed
        if (-not $Auto) { Write-Host $Trimmed }
    }
    if ($ExitCode -ne 0) {
        throw "$ScriptName failed (Exit Code $ExitCode):`n$Trimmed"
    }
    return $Trimmed
}

function Show-DesktopNotification {
    param([string]$Title, [string]$Body)
    try {
        [Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] | Out-Null
        [Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime] | Out-Null

        $SafeTitle = [System.Security.SecurityElement]::Escape($Title)
        $SafeBody  = [System.Security.SecurityElement]::Escape($Body)

        $ToastXml = @"
<toast>
  <visual>
    <binding template="ToastText02">
      <text id="1">$SafeTitle</text>
      <text id="2">$SafeBody</text>
    </binding>
  </visual>
</toast>
"@
        $XmlDoc = New-Object Windows.Data.Xml.Dom.XmlDocument
        $XmlDoc.LoadXml($ToastXml)
        $Toast = New-Object Windows.UI.Notifications.ToastNotification $XmlDoc
        [Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier("Windows PowerShell").Show($Toast)
    } catch {
        Write-Log "[WARN] Could not display desktop toast: $_" "Yellow"
    }
}

try {
    if ($InstallSchedule) {
        Write-Log "Registering '$TaskName' for 9:00 AM daily with Wake-to-Run & Catch-Up..." "Cyan"
        powercfg /SETACVALUEINDEX SCHEME_CURRENT SUB_SLEEP RTCWAKE 1
        powercfg /SETDCVALUEINDEX SCHEME_CURRENT SUB_SLEEP RTCWAKE 1
        powercfg /SETACTIVE SCHEME_CURRENT

        $ScriptPath = Join-Path $PSScriptRoot "setup_and_run_phase1.ps1"
        $Action = New-ScheduledTaskAction -Execute "powershell.exe" -Argument "-NoProfile -ExecutionPolicy Bypass -File `"$ScriptPath`" -Auto" -WorkingDirectory $Root
        $Trigger = New-ScheduledTaskTrigger -Daily -At "09:00AM"
        $Settings = New-ScheduledTaskSettingsSet -WakeToRun -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Hours 2)

        Register-ScheduledTask -TaskName $TaskName -Action $Action -Trigger $Trigger -Settings $Settings -RunLevel Highest -Force | Out-Null
        Write-Log "[OK] Scheduled task '$TaskName' registered successfully!" "Green"
        exit 0
    }

    if (-not (Test-Path $EnvFile)) {
        throw "Missing '.env' file in $Root."
    }
    if (-not (Test-Path (Join-Path $Root "data\client_master.csv"))) {
        throw "Missing 'data\client_master.csv' in $Root."
    }

    Get-Content $EnvFile | ForEach-Object {
        $Line = $_.Trim()
        if ($Line -and -not $Line.StartsWith("#") -and $Line.Contains("=")) {
            $Key, $Val = $Line -split "=", 2
            [System.Environment]::SetEnvironmentVariable($Key.Trim(), $Val.Trim(), "Process")
        }
    }

    $PythonExe = Resolve-PythonInterpreter

    if (-not $Period) {
        $DefaultPeriod = (Get-Date).AddMonths(-1).ToString("MM-yyyy")
        if ($Auto) { $Period = $DefaultPeriod }
        else {
            $InputPeriod = Read-Host "Enter Return Period [default: $DefaultPeriod]"
            $Period = if ($InputPeriod) { $InputPeriod.Trim() } else { $DefaultPeriod }
        }
    }

    Write-Log "=== Starting Morning GST Pipeline | Period: $Period | Python: $PythonExe ===" "Cyan"

    # 1. Start live folder watcher (gst intake) if not running
    $WatcherRunning = Get-CimInstance Win32_Process | Where-Object { $_.Name -match "python" -and $_.CommandLine -match "gst_auto intake" }
    if (-not $WatcherRunning) {
        Write-Log "[1/7] Starting background folder watcher (gst intake)..."
        Start-Process -FilePath $PythonExe -ArgumentList "-m", "gst_auto", "intake" -WorkingDirectory $Root -WindowStyle Minimized
        Start-Sleep -Seconds 3
    } else {
        Write-Log "[1/7] Folder watcher (gst intake) is already running."
    }

    # 2. Fetch Gmail attachments (auto-skips if GMAIL_APP_PASSWORD is still placeholder or -SkipGmail is passed)
    $FetchedFilesCount = 0
    $ApprovedClientsCount = 0
    $GmailPass = [System.Environment]::GetEnvironmentVariable("GMAIL_APP_PASSWORD", "Process")

    if ($SkipGmail -or [string]::IsNullOrWhiteSpace($GmailPass) -or $GmailPass -eq "abcdefghijklmnop") {
        Write-Log "[2/7] Skipping Gmail IMAP fetch (placeholder password or -SkipGmail set)." "Yellow"
    } else {
        Write-Log "[2/7] Fetching client attachments & GSTR-3B approvals from Gmail..."
        $FetchOutput = Invoke-PythonStep -ScriptName "fetch-gmail" -ScriptArgs @($Period)
        if ($FetchOutput -match "Saved\s+(\d+)\s+attachment\(s\)") { $FetchedFilesCount = [int]$Matches[1] }
        if ($FetchOutput -match "GSTR-3B Approvals Recorded:\s+(\d+)") { $ApprovedClientsCount = [int]$Matches[1] }
        if ($FetchedFilesCount -gt 0) { Start-Sleep -Seconds 4 }
    }

    # 3. Generate intake status dashboard
    Write-Log "[3/7] Generating client intake status dashboard..."
    $null = Invoke-PythonStep -ScriptName "intake-status" -ScriptArgs @($Period)

    # 4. Run GST hygiene checks
    Write-Log "[4/7] Running GST hygiene checks..."
    $null = Invoke-PythonStep -ScriptName "hygiene" -ScriptArgs @($Period)

    $TotalHygienePassed = 0
    Get-ChildItem -Path ".\GST_Clients" -Recurse -Filter "hygiene_passed.csv" -ErrorAction SilentlyContinue |
        Where-Object { $_.FullName -match [regex]::Escape("\$Period\02_Processed\") } |
        ForEach-Object {
            $Lines = (Get-Content $_.FullName | Measure-Object -Line).Lines
            if ($Lines -gt 1) { $TotalHygienePassed += ($Lines - 1) }
        }

    $TotalExceptions = 0
    Get-ChildItem -Path ".\GST_Clients" -Recurse -Include "intake_exceptions.csv", "hygiene_exceptions.csv" -ErrorAction SilentlyContinue |
        Where-Object { $_.FullName -match [regex]::Escape("\$Period\03_Exceptions\") } |
        ForEach-Object {
            $Lines = (Get-Content $_.FullName | Measure-Object -Line).Lines
            if ($Lines -gt 1) { $TotalExceptions += ($Lines - 1) }
        }
    $TotalExceptions += (Get-ChildItem -Path ".\GST_Clients" -Recurse -Filter "FAILED_*" -File -ErrorAction SilentlyContinue |
        Where-Object { $_.FullName -match [regex]::Escape("\$Period\03_Exceptions\") } | Measure-Object).Count

    # 5. Refresh Filing & Portal Notice SLAs
    Write-Log "[5/7] Syncing filing register & checking portal notice SLAs..."
    $TrackerArgs = @($Period)
    if (-not ($SkipGmail -or [string]::IsNullOrWhiteSpace($GmailPass) -or $GmailPass -eq "abcdefghijklmnop")) {
        $TrackerArgs += "--send-notice-alerts"
    }
    $null = Invoke-PythonStep -ScriptName "filing" -ScriptArgs $TrackerArgs

    $UrgentNotices = @()
    $TodayDate = (Get-Date).Date
    Get-ChildItem -Path ".\reports\annual" -Recurse -Filter "gst_notices_register_*.csv" -ErrorAction SilentlyContinue | ForEach-Object {
        Import-Csv -Path $_.FullName -ErrorAction SilentlyContinue | ForEach-Object {
            if ([string]::IsNullOrWhiteSpace($_.reply_arn) -and -not [string]::IsNullOrWhiteSpace($_.reply_due_date)) {
                try {
                    $DueDt = [datetime]::ParseExact($_.reply_due_date.Trim(), "yyyy-MM-dd", $null).Date
                    $DaysLeft = ($DueDt - $TodayDate).Days
                    if ($DaysLeft -le 7) {
                        $Tag = if ($DaysLeft -lt 0) { "OVERDUE $([math]::Abs($DaysLeft))d" } else { "${DaysLeft}d left" }
                        $UrgentNotices += "$($_.client_code) $($_.form_type) ($Tag)"
                    }
                } catch {}
            }
        }
    }

    # 6. Send client data reminders
    if ($Auto) {
        $Today = (Get-Date).Day
        if ($Today -in @(1, 4, 7)) {
            Write-Log "[6/7] Day $Today detected -> Sending automated email reminders..."
            $null = Invoke-PythonStep -ScriptName "send-reminders" -ScriptArgs @($Period)
        } else {
            Write-Log "[6/7] Day $Today -> Skipping reminder emails (runs on 1st, 4th, 7th)."
        }
    } else {
        $SendNow = Read-Host "Send email reminders to PENDING_UPLOAD clients now? (Y/N) [default: N]"
        if ($SendNow -ieq "Y") {
            $null = Invoke-PythonStep -ScriptName "send-reminders" -ScriptArgs @($Period)
        } else {
            Write-Log "[6/7] Skipped sending reminders."
        }
    }

    # 7. Refresh Executive Practice Health Dashboard
    $CompletedClients = "0/0"
    Write-Log "[7/7] Refreshing executive practice health dashboard..."
    $OverviewOutput = Invoke-PythonStep -ScriptName "overview" -ScriptArgs @($Period)
    if ($OverviewOutput -match "Clients Fully Completed\s*:\s*(\d+\s*/\s*\d+)") {
        $CompletedClients = $Matches[1] -replace "\s+", ""
    }

    # 8. Desktop Notification
    $UrgentCount = $UrgentNotices.Count
    if ($UrgentCount -gt 0) {
        $NotifTitle = "ALERT: $UrgentCount Urgent GST Notice(s) | Pipeline ($Period)"
        $PreviewList = ($UrgentNotices | Select-Object -First 2) -join ", "
        $NotifBody = "Notices <=7d/Overdue: $PreviewList | Done: $CompletedClients | Fetched: $FetchedFilesCount | Clean: $TotalHygienePassed | Exceptions: $TotalExceptions."
    } else {
        $NotifTitle = "GST Morning Pipeline ($Period) | Done: $CompletedClients"
        $NotifBody = "Fetched: $FetchedFilesCount | 3B Approvals: $ApprovedClientsCount | Clean: $TotalHygienePassed | Exceptions: $TotalExceptions | Urgent Notices: 0."
    }

    Show-DesktopNotification -Title $NotifTitle -Body $NotifBody
    Write-Log "=== Pipeline Complete | Done: $CompletedClients | Fetched: $FetchedFilesCount | Approvals: $ApprovedClientsCount | Passed: $TotalHygienePassed | Exceptions: $TotalExceptions | Urgent Notices: $UrgentCount ===" "Green"

} catch {
    $ErrMsg = $_.Exception.Message
    Write-Log "[FATAL ERROR at Line $($_.InvocationInfo.ScriptLineNumber)] $ErrMsg" "Red"
    if (-not $Auto) {
        Write-Host "`nFull details saved to: $LogFile" -ForegroundColor Yellow
    }
} finally {
    if (-not $Auto) {
        Write-Host ""
        Read-Host "Press Enter to close"
    }
}
