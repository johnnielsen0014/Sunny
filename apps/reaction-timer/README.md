# Reaction Timer

A small Windows reaction timer (PowerShell 5.1 + WinForms, no build step).

Two lights and one button. Press **Start** (or Space): light A turns on. After a random
delay (1–5 s) light B turns on and the clock starts. Press again to stop and see your
time in ms. Pressing before light B shows **Too early** and resets (nothing recorded).
After a result the button reads **Go again**. Best and average of the last 5 valid
attempts are shown.

## Accuracy

Timing uses `System.Diagnostics.Stopwatch`, but the measured time includes screen
refresh and input latency. It is accurate to a few ms, not exact.

## Files

- `ReactionTimer.ps1` – WinForms UI
- `ReactionTimer.Logic.psm1` – state/timing logic, no UI code; clock and random delay
  are injectable (`-Clock`, `-DelayProvider`, `-MinDelayMs`, `-MaxDelayMs`)
- `tests/` – Pester 5 tests for the logic module
- `install.ps1` – installer

## Run

    powershell.exe -STA -File .\ReactionTimer.ps1

## Install

From a clone:

    powershell -ExecutionPolicy Bypass -File .\install.ps1

Remote (downloads files; pin `Ref` to a commit SHA for reproducibility):

    $Ref = '<commit-sha>'
    irm https://raw.githubusercontent.com/johnnielsen0014/Sunny/$Ref/apps/reaction-timer/install.ps1 | iex

Settings (parameters when run as a file, or variables set before `iex`):

| Name | Default |
| --- | --- |
| `Ref` | `main` |
| `BaseUrl` | `https://raw.githubusercontent.com/johnnielsen0014/Sunny/<Ref>/apps/reaction-timer` |
| `InstallDir` | `%LOCALAPPDATA%\ReactionTimer` |

It installs to `InstallDir` and creates `Reaction Timer.lnk` in the Start menu Programs
folder, launching `powershell.exe -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -STA -File ...`.
An optional `ReactionTimer.ico` is used if present.

## Tests

    pwsh -Command "Invoke-Pester ./apps/reaction-timer/tests -Output Detailed"

Requires Pester 5. The window and installer are not covered by tests.
