# Runs as SYSTEM from the "Sunny return to console" scheduled task when a
# Remote Desktop session disconnects (event 24). It moves sunny-op's session
# back to the physical console so the desktop stays unlocked for Sunny.
# It holds no secrets and needs no network access.
$ErrorActionPreference = 'Stop'
$user = 'sunny-op'
$lines = (query session $user 2>$null) | Select-Object -Skip 1
foreach ($line in $lines) {
    $parts = ($line.Trim() -replace '^>', '') -split '\s+'
    $id = $parts | Where-Object { $_ -match '^\d+$' } | Select-Object -First 1
    if ($id -and $line -match 'Disc') {
        & tscon.exe $id /dest:console
        exit $LASTEXITCODE
    }
}
exit 0
