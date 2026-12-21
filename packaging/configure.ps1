$ErrorActionPreference = "Stop"

Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing

$Form = New-Object System.Windows.Forms.Form
$Form.Text = "Raw Bill Processor - Initial Configuration"
$Form.Size = New-Object System.Drawing.Size(620, 520)
$Form.StartPosition = "CenterScreen"
$Form.FormBorderStyle = "FixedDialog"
$Form.MaximizeBox = $false
$Form.MinimizeBox = $false

$Font = New-Object System.Drawing.Font("Segoe UI", 10)
$Form.Font = $Font

$Instructions = New-Object System.Windows.Forms.Label
$Instructions.Text = "Enter the secrets and settings required by Raw Bill Processor."
$Instructions.AutoSize = $true
$Instructions.Location = New-Object System.Drawing.Point(24, 20)
$Form.Controls.Add($Instructions)

$Fields = @(
    @{ Label = "Gemini API Key"; Name = "GEMINI_API_KEY"; Password = $true; Y = 70 },
    @{ Label = "Gmail Sender"; Name = "GMAIL_SENDER"; Password = $false; Y = 130 },
    @{ Label = "Gmail App Password"; Name = "GMAIL_APP_PASSWORD"; Password = $true; Y = 190 },
    @{ Label = "Partner Alert Emails (optional)"; Name = "PARTNER_ALERT_EMAILS"; Password = $false; Y = 250 },
    @{ Label = "Language (en or ta)"; Name = "GST_AUTO_LANGUAGE"; Password = $false; Y = 310 }
)

$Controls = @{}
foreach ($Field in $Fields) {
    $Label = New-Object System.Windows.Forms.Label
    $Label.Text = $Field.Label
    $Label.AutoSize = $true
    $Label.Location = New-Object System.Drawing.Point(24, $Field.Y)
    $Form.Controls.Add($Label)

    $TextBox = New-Object System.Windows.Forms.TextBox
    $TextBox.Name = $Field.Name
    $TextBox.Location = New-Object System.Drawing.Point(220, ($Field.Y - 4))
    $TextBox.Size = New-Object System.Drawing.Size(350, 28)
    if ($Field.Password) {
        $TextBox.UseSystemPasswordChar = $true
    }
    $Controls[$Field.Name] = $TextBox
    $Form.Controls.Add($TextBox)
}

$Controls["GST_AUTO_LANGUAGE"].Text = "en"

$SaveButton = New-Object System.Windows.Forms.Button
$SaveButton.Text = "Save and Continue"
$SaveButton.Location = New-Object System.Drawing.Point(220, 385)
$SaveButton.Size = New-Object System.Drawing.Size(180, 36)
$Form.Controls.Add($SaveButton)

$CancelButton = New-Object System.Windows.Forms.Button
$CancelButton.Text = "Cancel"
$CancelButton.Location = New-Object System.Drawing.Point(410, 385)
$CancelButton.Size = New-Object System.Drawing.Size(100, 36)
$Form.Controls.Add($CancelButton)

$SaveButton.Add_Click({
    $Gemini = $Controls["GEMINI_API_KEY"].Text.Trim()
    $Sender = $Controls["GMAIL_SENDER"].Text.Trim()
    $AppPassword = $Controls["GMAIL_APP_PASSWORD"].Text.Trim()
    $Language = $Controls["GST_AUTO_LANGUAGE"].Text.Trim().ToLower()

    if (-not $Gemini) {
        [System.Windows.Forms.MessageBox]::Show("Gemini API Key is required.", "Missing value")
        return
    }
    if (-not $Sender) {
        [System.Windows.Forms.MessageBox]::Show("Gmail Sender is required.", "Missing value")
        return
    }
    if (-not $AppPassword) {
        [System.Windows.Forms.MessageBox]::Show("Gmail App Password is required.", "Missing value")
        return
    }
    if ($Language -notin @("en", "ta")) {
        [System.Windows.Forms.MessageBox]::Show("Language must be en or ta.", "Invalid language")
        return
    }

    $Content = @(
        "GEMINI_API_KEY=$Gemini"
        "GMAIL_SENDER=$Sender"
        "GMAIL_APP_PASSWORD=$AppPassword"
        "PARTNER_ALERT_EMAILS=$($Controls["PARTNER_ALERT_EMAILS"].Text.Trim())"
        "GST_AUTO_LANGUAGE=$Language"
    ) -join "`r`n"
    [System.IO.File]::WriteAllText(
        (Join-Path $PSScriptRoot ".env"),
        $Content,
        [System.Text.UTF8Encoding]::new($false)
    )
    $Form.Close()
})

$CancelButton.Add_Click({
    $Form.Close()
})

$Form.Add_Shown({
    $Form.Activate()
})

$Form.ShowDialog() | Out-Null
