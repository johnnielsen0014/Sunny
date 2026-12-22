# Updating Sunny on Dawn (the Surface)

Use this guide to move Dawn's installed copy of Sunny up to the latest `main`. That copy predates the coding worker integration (`src/sunny_agent/coding.py` is missing) and has local edits (`web.py.bak`), so a plain `git pull` is not safe. The guide works side by side instead:

1. Inspect what is installed.
2. Rename the old folder out of the way, where it stays as the rollback copy.
3. Unpack a fresh copy of `main` in its place.
4. Carry over `config.toml`.

Your credentials stay in Windows Credential Manager. Your data stays in `C:\AI-Workspace`. Neither is moved or replaced.

Run every command in PowerShell as **sunny-op**, one line at a time. None of these steps needs Git.

## 1. Inspect (read only)

Show the installed version and whether the coding integration is present:

```powershell
cd C:\Users\sunny-op\sunny; .\.venv\Scripts\python -m pip show sunny; Test-Path src\sunny_agent\coding.py; Get-ChildItem src\sunny_agent -Filter *.bak
```

Show what was changed locally in `web.py`. Lines marked `<=` exist only in `web.py`, and lines marked `=>` exist only in the backup:

```powershell
cd C:\Users\sunny-op\sunny; Compare-Object (Get-Content src\sunny_agent\web.py.bak) (Get-Content src\sunny_agent\web.py) | Format-Table -AutoSize -Wrap
```

Save the installed package list, so you can compare it later:

```powershell
cd C:\Users\sunny-op\sunny; .\.venv\Scripts\python -m pip freeze | Out-File $HOME\sunny-old-packages.txt
```

Check that `config.toml` has a `[worker]` section. This prints only setting names, never the token:

```powershell
cd C:\Users\sunny-op\sunny; Select-String -Path config.toml -Pattern '^\[worker\]','^url','^tls_cert_file','^token_credential'
```

Paste the output of the first two commands back to Claude before you continue, so that any local edit worth keeping is carried into the repository first.

## 2. Stop Sunny and back up

Stop Sunny and the watchdog: press Ctrl+C in their windows, or close them. Then check that nothing is still running from the Sunny folder. This should print nothing:

```powershell
Get-CimInstance Win32_Process -Filter "name='python.exe'" | Where-Object CommandLine -match 'sunny_agent' | Select-Object ProcessId, CommandLine
```

Back up the task database. The copy goes next to the original:

```powershell
Get-ChildItem C:\AI-Workspace\tasks\sunny.db* | ForEach-Object { Copy-Item $_.FullName "$($_.FullName).pre-dusk-status.bak" }
```

Rename the old install. This folder is your rollback copy:

```powershell
Rename-Item C:\Users\sunny-op\sunny sunny-previous
```

## 3. Install the new version

Download `main` from GitHub (the repository is public) and unpack it to `C:\Users\sunny-op\sunny`:

```powershell
Invoke-WebRequest https://codeload.github.com/johnnielsen0014/Sunny/zip/refs/heads/main -OutFile $HOME\sunny-main.zip; Expand-Archive $HOME\sunny-main.zip $HOME\sunny-unzip -Force; Move-Item $HOME\sunny-unzip\Sunny-main C:\Users\sunny-op\sunny; Remove-Item $HOME\sunny-unzip -Recurse
```

Create a fresh virtual environment and install the new version. This adds `uiautomation`, `comtypes`, `playwright` and `cryptography`, and drops `pywinauto`:

```powershell
cd C:\Users\sunny-op\sunny; py -3.12 -m venv .venv; .\.venv\Scripts\python -m pip install --upgrade pip; .\.venv\Scripts\python -m pip install -e .
```

Carry over your settings:

```powershell
Copy-Item C:\Users\sunny-op\sunny-previous\config.toml C:\Users\sunny-op\sunny\config.toml
```

If step 1 showed no `[worker]` section, append one. It names the credential but does not contain it:

```powershell
Add-Content C:\Users\sunny-op\sunny\config.toml "`n[worker]`nurl = `"https://192.168.40.10:8443`"`ntoken_credential = `"sunny/worker-token`"`ntls_cert_file = `"C:\\ProgramData\\Sunny\\worker.crt`"`nrepos = [`"johnnielsen0014/sunny`"]`n"
```

## 4. Check before starting

Run the desktop preflight. Every line should say OK:

```powershell
cd C:\Users\sunny-op\sunny; .\.venv\Scripts\python -m sunny_agent.doctor
```

Run one Dusk check, done exactly the way the header does it. It should print `Dusk · Online (online)`:

```powershell
cd C:\Users\sunny-op\sunny; .\.venv\Scripts\python -m sunny_agent.dusk_status --config config.toml
```

Then start the watchdog and Sunny as in INSTALL-WINDOWS section 8.

## 5. Live verification

1. Open Sunny. Within a few seconds the header should show a green **Dusk · Online**.
2. Scroll the task list and the steps, start a task and press STOP. The indicator should stay visible the whole time.
3. On Dusk, run `sudo systemctl stop sunny-worker`. Within about 20 seconds the header should turn red: **Dusk · Unreachable**.
4. On Dusk, run `sudo systemctl start sunny-worker`. Within about 20 seconds the header should turn green again.
5. Optional: switch Windows to dark mode (Settings, Personalisation, Colours) and check that the indicator is still easy to read.

## Rollback

Stop Sunny as in step 2. Then put the old folder back and keep the new one for inspection:

```powershell
Rename-Item C:\Users\sunny-op\sunny sunny-failed; Rename-Item C:\Users\sunny-op\sunny-previous sunny
```

Restore the task database only if the new version damaged it. Run this while Sunny is stopped:

```powershell
Get-ChildItem C:\AI-Workspace\tasks\sunny.db*.pre-dusk-status.bak | ForEach-Object { Copy-Item $_.FullName ($_.FullName -replace '\.pre-dusk-status\.bak$','') -Force }
```

The old folder still has its own virtual environment, so Sunny starts again exactly as it was. Once the new version has run well for a few days, delete `C:\Users\sunny-op\sunny-previous` and `$HOME\sunny-main.zip`.
