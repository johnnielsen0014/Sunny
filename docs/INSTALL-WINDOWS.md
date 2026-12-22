# Surface baseline (milestone M2)

These steps prepare the Surface Book 2 for Sunny. Every command is one line. Run them in **Windows PowerShell as Administrator** on your own admin account unless a step says "as sunny-op". Paste each command's output back into the thread if anything fails.

Before you start: the Surface is on its own Wi-Fi network (the SSID tied to VLAN 30) with fixed IP `192.168.30.10` (see `NETWORK.md`), and the network tests in Part F pass.

## 1. Create the `sunny-op` account

You will be asked to type a password. Store it in your password manager, not in a file.

```powershell
$p = Read-Host -AsSecureString 'Password for sunny-op'; New-LocalUser -Name 'sunny-op' -Password $p -FullName 'Sunny operator' -PasswordNeverExpires -AccountNeverExpires; Add-LocalGroupMember -Group 'Users' -Member 'sunny-op'; Add-LocalGroupMember -Group 'Remote Desktop Users' -Member 'sunny-op'
```

Check it is a standard user (expected output: no line for `sunny-op`):

```powershell
Get-LocalGroupMember -Group 'Administrators' | Where-Object Name -like '*sunny-op'
```

## 2. Remote Desktop from the Legion only

Turn on Remote Desktop with Network Level Authentication and allow it only from `192.168.1.222`:

```powershell
Set-ItemProperty 'HKLM:\System\CurrentControlSet\Control\Terminal Server' -Name fDenyTSConnections -Value 0; Set-ItemProperty 'HKLM:\System\CurrentControlSet\Control\Terminal Server\WinStations\RDP-Tcp' -Name UserAuthentication -Value 1; Enable-NetFirewallRule -DisplayGroup 'Remote Desktop'; Set-NetFirewallRule -DisplayGroup 'Remote Desktop' -RemoteAddress 192.168.1.222
```

Turn off clipboard, drive, printer, port, COM and device redirection:

```powershell
$k='HKLM:\SOFTWARE\Policies\Microsoft\Windows NT\Terminal Services'; New-Item -Path $k -Force | Out-Null; foreach ($n in 'fDisableClip','fDisableCdm','fDisableCpm','fDisableLPT','fDisableCcm','fDisablePNPRedir') { New-ItemProperty -Path $k -Name $n -Value 1 -PropertyType DWord -Force | Out-Null }; gpupdate /force
```

Check (expected: `RemoteAddress : 192.168.1.222` for each rule):

```powershell
Get-NetFirewallRule -DisplayGroup 'Remote Desktop' | Where-Object Enabled -eq True | Get-NetFirewallAddressFilter | Select-Object RemoteAddress
```

## 3. Return to the console after Remote Desktop

When you disconnect from Remote Desktop, this task moves `sunny-op`'s session back to the physical screen so Sunny can keep taking screenshots. While you are connected, the local screen shows the lock screen, as agreed.

Copy the script from this repo to `C:\ProgramData\Sunny` (run from the folder where you cloned the repo):

```powershell
New-Item -ItemType Directory -Force C:\ProgramData\Sunny | Out-Null; Copy-Item .\scripts\windows\return-to-console.ps1 C:\ProgramData\Sunny\ -Force; icacls C:\ProgramData\Sunny /inheritance:r /grant:r 'SYSTEM:(OI)(CI)F' 'Administrators:(OI)(CI)F' 'Users:(OI)(CI)RX'
```

Create the task (runs as SYSTEM on event 24, "session disconnected"):

```powershell
schtasks /Create /F /TN "Sunny\Return to console" /RU SYSTEM /RL HIGHEST /SC ONEVENT /EC Microsoft-Windows-TerminalServices-LocalSessionManager/Operational /MO "*[System[(EventID=24)]]" /TR "powershell.exe -NoProfile -ExecutionPolicy Bypass -File C:\ProgramData\Sunny\return-to-console.ps1"
```

Test: from the Legion, connect as `sunny-op`, then close the Remote Desktop window. Open the Surface lid: the `sunny-op` desktop should be showing, not the lock screen.

## 4. Only the Sunny Wi-Fi, no sleep with the lid closed

Delete every saved Wi-Fi network except the Surface's own. Replace `SUNNY-SSID` with your SSID's exact name (keep the quotes):

```powershell
$keep = 'SUNNY-SSID'; (netsh wlan show profiles) -match ' : ' | ForEach-Object { ($_ -split ' : ', 2)[1].Trim() } | Where-Object { $_ -and $_ -ne $keep } | ForEach-Object { netsh wlan delete profile name="$_" }; netsh wlan set profileparameter name="$keep" connectionmode=auto
```

Check (expected: only your SSID is listed):

```powershell
netsh wlan show profiles
```

Stop Windows from powering the Wi-Fi down, so the connection survives with the lid closed:

```powershell
Get-NetAdapter -Physical | Where-Object { $_.PhysicalMediaType -match '802.11' } | ForEach-Object { Disable-NetAdapterPowerManagement -Name $_.Name -NoRestart }; powercfg /setacvalueindex SCHEME_CURRENT 19cbb8fa-5279-450e-9fac-8a3d5fedd0c1 12bbebe6-58d6-4636-95bb-3217ef867c1a 0; powercfg /setactive SCHEME_CURRENT
```

Keep running with the lid closed on mains power, and never sleep or turn off the display while plugged in:

```powershell
powercfg /setacvalueindex SCHEME_CURRENT SUB_BUTTONS LIDACTION 0; powercfg /setactive SCHEME_CURRENT; powercfg /change standby-timeout-ac 0; powercfg /change monitor-timeout-ac 0; powercfg /change hibernate-timeout-ac 0
```

Fit the dummy HDMI plug (question 46 default). Windows keeps a real display resolution with the lid closed, which screenshots and UI Automation need.

## 5. Tools for `sunny-op` (as sunny-op)

Sign in to the Surface as `sunny-op` (locally or over Remote Desktop) and open a normal PowerShell window, not as Administrator.

```powershell
winget install -e --id Python.Python.3.12 --scope user --accept-package-agreements --accept-source-agreements; winget install -e --id Git.Git --accept-package-agreements --accept-source-agreements
```

Git for Windows asks for an admin password once. Close and reopen PowerShell, then install Claude Code ([official setup page](https://code.claude.com/docs/en/setup)):

```powershell
irm https://claude.ai/install.ps1 | iex
```

Close and reopen PowerShell, then sign in with your Claude subscription. Pick the Claude.ai account option, **not** an API key:

```powershell
claude
```

Check that no API key is present (expected: no output):

```powershell
Get-ChildItem Env: | Where-Object Name -match 'ANTHROPIC|CLAUDE_CODE_USE'
```

## 6. Workspace

Back in the Administrator window:

```powershell
foreach ($d in 'input','output','working','tasks','logs','screenshots','builds') { New-Item -ItemType Directory -Force "C:\AI-Workspace\$d" | Out-Null }; icacls C:\AI-Workspace /inheritance:r /grant:r 'SYSTEM:(OI)(CI)F' 'Administrators:(OI)(CI)F' 'sunny-op:(OI)(CI)M'
```

## 7. What to paste back

Run this as Administrator and paste the output into the thread:

```powershell
"RDP deny=" + (Get-ItemProperty 'HKLM:\System\CurrentControlSet\Control\Terminal Server').fDenyTSConnections; (Get-NetFirewallRule -DisplayGroup 'Remote Desktop' | Where-Object Enabled -eq True | Get-NetFirewallAddressFilter).RemoteAddress; schtasks /Query /TN "Sunny\Return to console"; Get-NetAdapter | Select-Object Name,Status,LinkSpeed; netsh wlan show interfaces | Select-String 'SSID|Signal|Radio'; Get-NetIPAddress -AddressFamily IPv4 | Where-Object IPAddress -like '192.168.30.*' | Select-Object IPAddress; (Get-Acl C:\AI-Workspace).Access | Select-Object IdentityReference,FileSystemRights
```

## 8. Try Sunny (as sunny-op)

Sunny has the page, approvals, emergency stop, and desktop and file tools.

Get the code and install it:

```powershell
git clone https://github.com/johnnielsen0014/sunny.git $HOME\sunny; cd $HOME\sunny; py -3.12 -m venv .venv; .\.venv\Scripts\python -m pip install -e .; Copy-Item config.example.toml config.toml
```

To update an existing copy later (a copy installed before December 2026 should follow [DEPLOY-DAWN.md](DEPLOY-DAWN.md) instead):

```powershell
cd $HOME\sunny; git pull; .\.venv\Scripts\python -m pip install -e .
```

Check that the desktop tools work on this machine. Each line says OK or FAIL, and why:

```powershell
cd $HOME\sunny; .\.venv\Scripts\python -m sunny_agent.doctor
```

Sunny runs the same check at startup. Its log is `C:\AI-Workspace\logs\sunny.log`; send that file (it has credentials removed) with any fault report.

Start the emergency stop watchdog in its own window:

```powershell
cd $HOME\sunny; .\.venv\Scripts\python -m sunny_agent.watchdog --stop-file C:\AI-Workspace\tasks\STOP
```

Start Sunny in another window. It opens `http://127.0.0.1:8080/` in the browser:

```powershell
cd $HOME\sunny; .\.venv\Scripts\python -m sunny_agent --config config.toml
```

Test the stop: start a task, press Ctrl+Alt+Shift+Esc, and check that the page shows the red stop banner and the task is cancelled. Press **Resume after stop** to carry on. Starting both at login is set up in M3's final step.


## 9. Connect Sunny to the coding worker (as sunny-op)

Do this after the T14 is set up (`INSTALL-LINUX.md`).

Open Notepad, paste the worker certificate (shown by `INSTALL-LINUX.md` step 5) and save it as `C:\ProgramData\Sunny\worker.crt`. Then store the worker token in Windows Credential Manager. Paste the token when asked; it is not shown or saved in history:

```powershell
cd $HOME\sunny; .\.venv\Scripts\python -c "import getpass, keyring; keyring.set_password('sunny', 'worker-token', getpass.getpass('Worker token: '))"
```

Check that the Surface can reach the worker over the pinned connection (expected: `{"jobs": []}` or a list of jobs):

```powershell
cd $HOME\sunny; .\.venv\Scripts\python -c "import asyncio; from pathlib import Path; from sunny_agent.coding import WorkerClient, pinned_context, credential_manager_token; print(asyncio.run(WorkerClient('https://192.168.40.10:8443', credential_manager_token, pinned_context(Path(r'C:\ProgramData\Sunny\worker.crt'))).jobs()))"
```

Restart Sunny. Its startup message no longer says the coding tools are off, and you can ask it, for example, "ask the worker to fix the typo in the sunny README".
