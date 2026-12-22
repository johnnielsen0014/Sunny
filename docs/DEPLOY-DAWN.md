# Updating Sunny on Dawn

Run this one line in PowerShell as **sunny-op**:

```powershell
irm https://raw.githubusercontent.com/johnnielsen0014/Sunny/main/scripts/update-sunny.ps1 | iex
```

It always installs the latest `main` from GitHub and starts Sunny. Git is not needed. In order, it:

1. Stops Sunny and its watchdog if they are running.
2. Moves the current install to `C:\Users\sunny-op\sunny-backup-<date-time>`, with a copy of the task database. It keeps the newest three backups, so the old install and any local edits (such as `web.py.bak`) stay there.
3. Downloads `main`, installs it in a fresh virtual environment and keeps your `config.toml`. If the config has no `[worker]` section, it adds the standard one for Dusk.
4. Runs the desktop preflight and a Dusk check, then opens the watchdog and Sunny in their own windows.

If the install step fails, the previous version is put back and started automatically.

Your credentials stay in Windows Credential Manager. The script never reads, writes or displays them. Your data in `C:\AI-Workspace` is not moved.

## Roll back

To go back to the version before the last update:

```powershell
powershell -ExecutionPolicy Bypass -File $HOME\sunny\scripts\update-sunny.ps1 -Rollback
```

This stops Sunny, sets the current install aside as `sunny-failed-<date-time>`, restores the newest backup and starts it. A copy of the task database from before that update is in the backup's `_update-backup\db` folder, if you ever need it.

## Options

Add these to the end of the `-File` form:

- `-NoStart`: install only, without starting Sunny.
- `-Branch <name>`: install a branch instead of `main`, for testing.

## Live check after an update

1. Sunny opens with **Dusk Online** (blue-green dot) in its header.
2. On Dusk, run `sudo systemctl stop sunny-worker`. Within about 20 seconds the dot turns red: **Dusk Unreachable**.
3. On Dusk, run `sudo systemctl start sunny-worker`. Within about 20 seconds the dot turns blue-green again.
