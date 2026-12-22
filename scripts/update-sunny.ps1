<#
Updates Sunny on Dawn to the latest version on GitHub (branch main) and starts it.

Run as sunny-op. The first time (before this script is on Dawn):
  irm https://raw.githubusercontent.com/johnnielsen0014/Sunny/main/scripts/update-sunny.ps1 | iex
After that, either the same line or:
  powershell -ExecutionPolicy Bypass -File $HOME\sunny\scripts\update-sunny.ps1

What it does:
  1. Stops Sunny and its watchdog if they are running.
  2. Moves the current install to $HOME\sunny-backup-<time> (with a copy of the task database).
     That backup is the rollback; the newest three are kept.
  3. Downloads main from GitHub, installs it in a fresh virtual environment,
     and carries over config.toml (adding a [worker] section if it has none).
  4. Runs the desktop preflight and a Dusk check, then starts the watchdog and Sunny.
  If anything in step 3 fails, the previous install is put back automatically.

Roll back by hand:  powershell -ExecutionPolicy Bypass -File $HOME\sunny\scripts\update-sunny.ps1 -Rollback
Credentials stay in Windows Credential Manager; this script never reads or writes them.
#>
[CmdletBinding()]
param(
    [string]$Branch = "main",
    [string]$Root = (Join-Path $HOME "sunny"),
    [switch]$Rollback,
    [switch]$NoStart,
    [int]$KeepBackups = 3
)

$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
$Repo = "johnnielsen0014/Sunny"
$Parent = Split-Path $Root -Parent
$Name = Split-Path $Root -Leaf
$Stamp = Get-Date -Format "yyyyMMdd-HHmmss"

function Say($msg) { Write-Host "==> $msg" -ForegroundColor Cyan }
function Warn($msg) { Write-Host "!!  $msg" -ForegroundColor Yellow }

function Get-HeldBy {
    # Anything running from the install folder keeps it locked: Sunny's Python, and the helpers it starts
    # (the Claude program bundled in .venv for every chat and task, Playwright's driver).
    $prefix = (Join-Path $Root "").ToLowerInvariant()
    Get-CimInstance Win32_Process | Where-Object {
        ($_.ExecutablePath -and $_.ExecutablePath.ToLowerInvariant().StartsWith($prefix)) -or
        ($_.CommandLine -and $_.CommandLine -match "sunny_agent" -and $_.Name -match '^pythonw?\.exe$')
    }
}

function Stop-Sunny {
    $procs = @(Get-HeldBy)
    foreach ($p in $procs) {
        Say "Stopping $($p.Name) (process $($p.ProcessId))"
        # /T also ends the programs it started (Claude, the browser driver), which outlive a plain Stop-Process.
        & taskkill.exe /PID $p.ProcessId /T /F 2>&1 | Out-Null
    }
    if (-not $procs) { return }
    for ($i = 0; $i -lt 15 -and @(Get-HeldBy).Count; $i++) { Start-Sleep -Seconds 1 }
    $left = @(Get-HeldBy)
    foreach ($p in $left) { Warn "Still running from $Root : $($p.Name) (process $($p.ProcessId))" }
}

function Rename-Install($from, $to) {
    # Windows refuses to rename a folder while any program has a file open in it. Antivirus scans and
    # just-stopped programs let go within seconds, so try for a while before giving up.
    for ($i = 1; $i -le 10; $i++) {
        try { Rename-Item $from $to -ErrorAction Stop; return }
        catch {
            if ($i -eq 3) { Stop-Sunny }
            if ($i -eq 10) {
                throw ("Could not move $from aside: a program still has a file open in it. Close any File Explorer, " +
                       "terminal or editor window that is open in that folder, then run the update again.")
            }
            Say "The folder is still in use; trying again ($i of 10)"
            Start-Sleep -Seconds 2
        }
    }
}

function Get-Workspace($configFile) {
    if (Test-Path $configFile) {
        $m = Select-String -Path $configFile -Pattern '^\s*workspace\s*=\s*"(.+)"' | Select-Object -First 1
        if ($m) { return ($m.Matches[0].Groups[1].Value -replace '\\\\', '\') }
    }
    return "C:\AI-Workspace"
}

function Start-Sunny {
    $py = Join-Path $Root ".venv\Scripts\python.exe"
    $ws = Get-Workspace (Join-Path $Root "config.toml")
    $stopFile = Join-Path $ws "tasks\STOP"
    Say "Starting the watchdog and Sunny in their own windows"
    Start-Process -FilePath $py -ArgumentList @("-m", "sunny_agent.watchdog", "--stop-file", $stopFile) -WorkingDirectory $Root
    Start-Process -FilePath $py -ArgumentList @("-m", "sunny_agent", "--config", "config.toml") -WorkingDirectory $Root
}

function Test-Python($exe) {
    # A real Python 3.11+. The Microsoft Store "python" stub fails this check (it only prints a message).
    $ErrorActionPreference = "Continue"
    if (-not $exe -or -not (Test-Path $exe)) { return $false }
    try { & $exe -c "import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)" 2>$null | Out-Null } catch { return $false }
    return ($LASTEXITCODE -eq 0)
}

function Find-BasePython($previous) {
    $ErrorActionPreference = "Continue"
    $candidates = @()
    # 1. The Python the current install was built with (from its venv's pyvenv.cfg).
    if ($previous) {
        $cfg = Join-Path $previous ".venv\pyvenv.cfg"
        if (Test-Path $cfg) {
            foreach ($line in Get-Content $cfg) {
                if ($line -match '^\s*executable\s*=\s*(.+)$') { $candidates += $Matches[1].Trim() }
                if ($line -match '^\s*home\s*=\s*(.+)$') { $candidates += (Join-Path $Matches[1].Trim() "python.exe") }
            }
        }
    }
    # 2. The py launcher.
    $py = Get-Command py -ErrorAction SilentlyContinue
    if ($py) {
        foreach ($v in "-3.12", "-3.13", "-3") {
            try { $exe = (& py $v -c "import sys; print(sys.executable)" 2>$null) } catch { $exe = $null }
            if ($LASTEXITCODE -eq 0 -and $exe) { $candidates += "$exe".Trim() }
        }
    }
    # 3. Usual install folders (per-user winget/python.org, then all users).
    foreach ($v in "312", "313", "311") {
        $candidates += (Join-Path $env:LOCALAPPDATA "Programs\Python\Python$v\python.exe")
        $candidates += "C:\Program Files\Python$v\python.exe"
    }
    # 4. python on PATH, but never the Store alias.
    Get-Command python -All -ErrorAction SilentlyContinue | ForEach-Object { $candidates += $_.Source }
    foreach ($c in $candidates) { if (Test-Python $c) { return $c } }
    throw "No Python 3.11+ found. Install it with: winget install -e --id Python.Python.3.12 --scope user"
}

function Repair-WorkerSection($configFile) {
    # Configs made before the certificate-file change have tls_pin_sha256 and no tls_cert_file or repos,
    # which leaves Dusk "Not configured". Bring the [worker] section up to date, keeping everything else.
    $lines = [System.Collections.Generic.List[string]]([IO.File]::ReadAllLines($configFile))
    $start = -1
    for ($i = 0; $i -lt $lines.Count; $i++) { if ($lines[$i] -match '^\s*\[worker\]\s*$') { $start = $i; break } }
    if ($start -lt 0) { return }
    $end = $lines.Count
    for ($i = $start + 1; $i -lt $lines.Count; $i++) { if ($lines[$i] -match '^\s*\[') { $end = $i; break } }
    $section = $lines.GetRange($start + 1, $end - $start - 1)
    $changed = @()
    $kept = [System.Collections.Generic.List[string]]::new()
    foreach ($l in $section) {
        if ($l -match '^\s*tls_pin_sha256\s*=') { $changed += "removed the old tls_pin_sha256"; continue }
        $kept.Add($l)
    }
    $has = { param($key) [bool]($kept | Where-Object { $_ -match "^\s*$key\s*=" }) }
    $add = [System.Collections.Generic.List[string]]::new()
    if (-not (& $has "url")) { $add.Add('url = "https://192.168.40.10:8443"'); $changed += "added url" }
    if (-not (& $has "token_credential")) { $add.Add('token_credential = "sunny/worker-token"'); $changed += "added token_credential" }
    if (-not (& $has "tls_cert_file")) { $add.Add('tls_cert_file = "C:\\ProgramData\\Sunny\\worker.crt"'); $changed += "added tls_cert_file" }
    if (-not (& $has "repos")) { $add.Add('repos = ["johnnielsen0014/sunny"]'); $changed += "added repos" }
    if (-not $changed) { return }
    $new = [System.Collections.Generic.List[string]]::new()
    $new.AddRange($lines.GetRange(0, $start + 1))
    $new.AddRange($add)
    $new.AddRange($kept)
    $new.AddRange($lines.GetRange($end, $lines.Count - $end))
    [IO.File]::WriteAllLines($configFile, $new)  # UTF-8 without BOM
    Say ("Updated the [worker] section in config.toml: " + ($changed -join ", "))
}

function Get-Backups {
    Get-ChildItem $Parent -Directory -Filter "$Name-backup-*" -ErrorAction SilentlyContinue | Sort-Object Name -Descending
}

Set-Location $HOME

if ($Rollback) {
    $latest = Get-Backups | Select-Object -First 1
    if (-not $latest) { throw "No backup found next to $Root" }
    Stop-Sunny
    if (Test-Path $Root) { Rename-Install $Root "$Name-failed-$Stamp" }
    Rename-Item $latest.FullName $Name
    Say "Rolled back to $($latest.Name)"
    $dbBackup = Join-Path $Root "_update-backup\db"
    if (Test-Path $dbBackup) { Warn "A copy of the task database from before that update is in $dbBackup (restore it only if needed)" }
    if (-not $NoStart) { Start-Sunny }
    return
}

# -- 1. Stop --------------------------------------------------------------------
Stop-Sunny

# -- 2. Download first, so a failed download changes nothing -----------------------
$tmp = Join-Path $env:TEMP "sunny-update-$Stamp"
New-Item $tmp -ItemType Directory | Out-Null
Say "Downloading $Repo ($Branch)"
Invoke-WebRequest "https://codeload.github.com/$Repo/zip/refs/heads/$Branch" -OutFile (Join-Path $tmp "sunny.zip") -UseBasicParsing
Expand-Archive (Join-Path $tmp "sunny.zip") $tmp
$src = Get-ChildItem $tmp -Directory | Select-Object -First 1
if (-not (Test-Path (Join-Path $src.FullName "pyproject.toml"))) { throw "The download does not look like Sunny" }

# -- 3. Back up the current install -------------------------------------------------
$backup = $null
if (Test-Path $Root) {
    $backup = Join-Path $Parent "$Name-backup-$Stamp"
    try { Rename-Install $Root (Split-Path $backup -Leaf) }
    catch {
        Warn "Update stopped before changing anything: $($_.Exception.Message)"
        Remove-Item $tmp -Recurse -Force -ErrorAction SilentlyContinue
        if (-not $NoStart) { Start-Sunny }
        return  # not exit: when run through iex, exit would close your PowerShell window
    }
    Say "Previous install kept at $backup"
    $ws = Get-Workspace (Join-Path $backup "config.toml")
    $db = Join-Path $ws "tasks"
    if (Test-Path (Join-Path $db "sunny.db")) {
        $dbCopy = Join-Path $backup "_update-backup\db"
        New-Item $dbCopy -ItemType Directory -Force | Out-Null
        Get-ChildItem $db -Filter "sunny.db*" | Copy-Item -Destination $dbCopy
    }
}

# -- 4. Install the new version (roll back on any failure) ---------------------------
try {
    Move-Item $src.FullName $Root
    $config = Join-Path $Root "config.toml"
    if ($backup -and (Test-Path (Join-Path $backup "config.toml"))) {
        Copy-Item (Join-Path $backup "config.toml") $config
        Say "Kept your config.toml"
    } else {
        Copy-Item (Join-Path $Root "config.example.toml") $config
        Warn "No previous config.toml found; started from config.example.toml"
    }
    if (-not (Select-String -Path $config -Pattern '^\s*\[worker\]' -Quiet)) {
        Add-Content $config "`n[worker]`nurl = `"https://192.168.40.10:8443`"`ntoken_credential = `"sunny/worker-token`"`ntls_cert_file = `"C:\\ProgramData\\Sunny\\worker.crt`"`nrepos = [`"johnnielsen0014/sunny`"]`n"
        Say "Added the [worker] section for Dusk to config.toml"
    }
    Repair-WorkerSection $config
    Say "Creating the virtual environment and installing (a few minutes)"
    $basePy = Find-BasePython $backup
    Say "Using Python at $basePy"
    & $basePy -m venv (Join-Path $Root ".venv")
    if ($LASTEXITCODE -ne 0) { throw "Could not create the virtual environment with $basePy" }
    $py = Join-Path $Root ".venv\Scripts\python.exe"
    & $py -m pip install --quiet --disable-pip-version-check --upgrade pip
    & $py -m pip install --quiet --disable-pip-version-check -e $Root
    if ($LASTEXITCODE -ne 0) { throw "pip install failed" }
    & $py -c "import sunny_agent.__main__"
    if ($LASTEXITCODE -ne 0) { throw "The new version does not import" }
}
catch {
    Warn "Update failed: $($_.Exception.Message)"
    if ($backup) {
        Warn "Putting the previous install back"
        if (Test-Path $Root) { Rename-Item $Root "$Name-failed-$Stamp" }
        Rename-Item $backup $Name
        if (-not $NoStart) { Start-Sunny }
    }
    Remove-Item $tmp -Recurse -Force -ErrorAction SilentlyContinue
    return  # not exit: when run through iex, exit would close your PowerShell window
}
Remove-Item $tmp -Recurse -Force -ErrorAction SilentlyContinue

# -- 5. Checks (warnings only) -----------------------------------------------------
Push-Location $Root
Say "Desktop preflight"
& $py -m sunny_agent.doctor
if ($LASTEXITCODE -ne 0) { Warn "Some desktop checks failed; desktop tools may not work (details above)" }
Say "Dusk check"
& $py -m sunny_agent.dusk_status --config config.toml
Pop-Location

# -- 6. Tidy old backups, then start ------------------------------------------------
Get-Backups | Select-Object -Skip $KeepBackups | ForEach-Object {
    Say "Removing old backup $($_.Name)"
    Remove-Item $_.FullName -Recurse -Force -ErrorAction SilentlyContinue
}
$version = (& $py -c "import importlib.metadata as m; print(m.version('sunny'))")
Say "Sunny $version installed from $Branch"
if (-not $NoStart) { Start-Sunny }
