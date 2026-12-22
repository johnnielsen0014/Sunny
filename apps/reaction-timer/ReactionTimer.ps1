# Reaction Timer - WinForms UI. Run with: powershell.exe -STA -File ReactionTimer.ps1
# Requires Windows PowerShell 5.1+. All logic lives in ReactionTimer.Logic.psm1.
Set-StrictMode -Version 2.0
Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing

Import-Module (Join-Path $PSScriptRoot 'ReactionTimer.Logic.psm1') -Force

$script:Session = New-ReactionSession

$form = New-Object System.Windows.Forms.Form
$form.Text = 'Reaction Timer'
$form.ClientSize = New-Object System.Drawing.Size(360, 330)
$form.StartPosition = 'CenterScreen'
$form.FormBorderStyle = 'FixedSingle'
$form.MaximizeBox = $false
$form.KeyPreview = $true

# Double-buffered panel hosting the two circular lights.
$lights = New-Object System.Windows.Forms.Panel
$lights.Location = New-Object System.Drawing.Point(0, 10)
$lights.Size = New-Object System.Drawing.Size(360, 130)
$lights.GetType().GetProperty('DoubleBuffered', [Reflection.BindingFlags]'Instance,NonPublic').SetValue($lights, $true, $null)
$lights.Add_Paint({
    param($sender, $e)
    $g = $e.Graphics
    $g.SmoothingMode = 'AntiAlias'
    $items = @(
        @{ X = 50;  On = $script:Session.LightA; Color = [System.Drawing.Color]::Orange },
        @{ X = 210; On = $script:Session.LightB; Color = [System.Drawing.Color]::LimeGreen }
    )
    foreach ($i in $items) {
        if ($i.On) { $fill = New-Object System.Drawing.SolidBrush($i.Color) }
        else { $fill = New-Object System.Drawing.SolidBrush([System.Drawing.Color]::FromArgb(60, 60, 60)) }
        $g.FillEllipse($fill, $i.X, 10, 100, 100)
        $fill.Dispose()
    }
})
$form.Controls.Add($lights)

$result = New-Object System.Windows.Forms.Label
$result.Location = New-Object System.Drawing.Point(10, 150)
$result.Size = New-Object System.Drawing.Size(340, 45)
$result.Font = New-Object System.Drawing.Font('Segoe UI', 22, [System.Drawing.FontStyle]::Bold)
$result.TextAlign = 'MiddleCenter'
$form.Controls.Add($result)

$stats = New-Object System.Windows.Forms.Label
$stats.Location = New-Object System.Drawing.Point(10, 200)
$stats.Size = New-Object System.Drawing.Size(340, 30)
$stats.Font = New-Object System.Drawing.Font('Segoe UI', 11)
$stats.TextAlign = 'MiddleCenter'
$form.Controls.Add($stats)

$button = New-Object System.Windows.Forms.Button
$button.Location = New-Object System.Drawing.Point(80, 245)
$button.Size = New-Object System.Drawing.Size(200, 60)
$button.Font = New-Object System.Drawing.Font('Segoe UI', 14)
$button.TabStop = $false
$form.Controls.Add($button)

function Update-View {
    $s = $script:Session
    $result.Text = $s.Message
    $st = Get-ReactionStats -Session $s
    if ($st.Count -eq 0) { $stats.Text = 'Best: -   Average: -' }
    else { $stats.Text = ('Best: {0} ms   Average: {1} ms  (last {2})' -f $st.BestMs, $st.AverageMs, $st.Count) }
    $button.Text = Get-ButtonText -Session $s
    $lights.Invalidate()
}

function Invoke-Press {
    Invoke-ReactionPress -Session $script:Session | Out-Null
    Update-View
}

$timer = New-Object System.Windows.Forms.Timer
$timer.Interval = 1
$timer.Add_Tick({
    $before = $script:Session.State
    Update-ReactionSession -Session $script:Session | Out-Null
    if ($before -ne $script:Session.State) { Update-View }
})
$timer.Start()

$button.Add_Click({ Invoke-Press })
$form.Add_KeyDown({
    param($sender, $e)
    if ($e.KeyCode -eq [System.Windows.Forms.Keys]::Space) {
        $e.Handled = $true
        $e.SuppressKeyPress = $true
        Invoke-Press
    }
})
$form.Add_FormClosed({ $timer.Stop(); $timer.Dispose() })

Update-View
[void]$form.ShowDialog()
