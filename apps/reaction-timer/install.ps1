# Installs Reaction Timer to %LOCALAPPDATA%\ReactionTimer and adds a Start menu shortcut.
#
# Local:   powershell -ExecutionPolicy Bypass -File .\install.ps1
# Remote:  irm https://raw.githubusercontent.com/johnnielsen0014/Sunny/<ref>/apps/reaction-timer/install.ps1 | iex
#
# Configure via parameters (local run) or variables set before `iex` (remote run):
#   $Ref      git ref/commit to download from (default 'main')
#   $BaseUrl  override the full raw base URL (default https://raw.githubusercontent.com/johnnielsen0014/Sunny/<Ref>/apps/reaction-timer)
#   $InstallDir  target folder (default %LOCALAPPDATA%\ReactionTimer)
# Works on Windows PowerShell 5.1.
[CmdletBinding()]
param(
    [string]$Ref,
    [string]$BaseUrl,
    [string]$InstallDir
)
$ErrorActionPreference = 'Stop'

# Fall back to variables (for `irm | iex`, where params can't be passed).
if (-not $Ref)        { $v = Get-Variable -Name Ref -Scope Global -ValueOnly -ErrorAction SilentlyContinue;        if ($v) { $Ref = $v } }
if (-not $BaseUrl)    { $v = Get-Variable -Name BaseUrl -Scope Global -ValueOnly -ErrorAction SilentlyContinue;    if ($v) { $BaseUrl = $v } }
if (-not $InstallDir) { $v = Get-Variable -Name InstallDir -Scope Global -ValueOnly -ErrorAction SilentlyContinue; if ($v) { $InstallDir = $v } }
if (-not $Ref)        { $Ref = 'main' }
if (-not $BaseUrl)    { $BaseUrl = "https://raw.githubusercontent.com/johnnielsen0014/Sunny/$Ref/apps/reaction-timer" }
if (-not $InstallDir) { $InstallDir = Join-Path $env:LOCALAPPDATA 'ReactionTimer' }
$BaseUrl = $BaseUrl.TrimEnd('/')

$files = @('ReactionTimer.ps1', 'ReactionTimer.Logic.psm1')
$optionalFiles = @('ReactionTimer.ico')   # copied/downloaded only if available

# $PSScriptRoot is empty when run through iex.
$sourceDir = $null
if ($PSScriptRoot -and (Test-Path (Join-Path $PSScriptRoot $files[0]))) { $sourceDir = $PSScriptRoot }

New-Item -ItemType Directory -Force -Path $InstallDir | Out-Null
Write-Host "Install folder: $InstallDir"

if ($sourceDir) {
    Write-Host "Copying files from $sourceDir"
    foreach ($f in $files) { Copy-Item (Join-Path $sourceDir $f) (Join-Path $InstallDir $f) -Force; Write-Host "  copied $f" }
    foreach ($f in $optionalFiles) {
        $p = Join-Path $sourceDir $f
        if (Test-Path $p) { Copy-Item $p (Join-Path $InstallDir $f) -Force; Write-Host "  copied $f" }
    }
} else {
    [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
    Write-Host "Downloading files from $BaseUrl"
    foreach ($f in $files) {
        Invoke-WebRequest -UseBasicParsing -Uri "$BaseUrl/$f" -OutFile (Join-Path $InstallDir $f)
        Write-Host "  downloaded $f"
    }
    foreach ($f in $optionalFiles) {
        try {
            Invoke-WebRequest -UseBasicParsing -Uri "$BaseUrl/$f" -OutFile (Join-Path $InstallDir $f)
            Write-Host "  downloaded $f"
        } catch { Write-Host "  (no $f, skipped)" }
    }
}

$scriptPath = Join-Path $InstallDir 'ReactionTimer.ps1'
$programs = [Environment]::GetFolderPath('Programs')
$lnk = Join-Path $programs 'Reaction Timer.lnk'
$shell = New-Object -ComObject WScript.Shell
$sc = $shell.CreateShortcut($lnk)
$sc.TargetPath = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
$sc.Arguments = "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -STA -File `"$scriptPath`""
$sc.WorkingDirectory = $InstallDir
$icon = Join-Path $InstallDir 'ReactionTimer.ico'
if (Test-Path $icon) { $sc.IconLocation = $icon }
$sc.Description = 'Reaction Timer'
$sc.Save()
Write-Host "Created Start menu shortcut: $lnk"
Write-Host 'Done. Find "Reaction Timer" in the Start menu.'
