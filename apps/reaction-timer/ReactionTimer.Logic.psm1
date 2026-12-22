# Reaction timer logic. No UI code here (no System.Windows.Forms) so it can be tested headless.
# Compatible with Windows PowerShell 5.1.
Set-StrictMode -Version 2.0

function New-StopwatchClock {
    # Returns a scriptblock that yields elapsed milliseconds (double) from a running Stopwatch.
    $sw = [System.Diagnostics.Stopwatch]::StartNew()
    return { $sw.Elapsed.TotalMilliseconds }.GetNewClosure()
}

function New-ReactionSession {
    [CmdletBinding()]
    param(
        [int]$MinDelayMs = 1000,
        [int]$MaxDelayMs = 5000,
        # Scriptblock returning current time in ms (monotonic). Injectable for tests.
        [scriptblock]$Clock,
        # Scriptblock taking (min, max) and returning an int delay in [min, max]. Injectable for tests.
        [scriptblock]$DelayProvider,
        [int]$HistorySize = 5
    )
    if ($MinDelayMs -lt 0 -or $MaxDelayMs -lt $MinDelayMs) {
        throw "Invalid delay range: $MinDelayMs-$MaxDelayMs"
    }
    if (-not $Clock) { $Clock = New-StopwatchClock }
    if (-not $DelayProvider) {
        $rng = New-Object System.Random
        $DelayProvider = { param($min, $max) $rng.Next($min, $max + 1) }.GetNewClosure()
    }
    return @{
        State         = 'Idle'   # Idle | Waiting | Go | Result
        LightA        = $false
        LightB        = $false
        Message       = ''
        LastResultMs  = $null
        MinDelayMs    = $MinDelayMs
        MaxDelayMs    = $MaxDelayMs
        Clock         = $Clock
        DelayProvider = $DelayProvider
        HistorySize   = $HistorySize
        History       = @()
        DelayMs       = 0
        WaitStartMs   = 0.0
        GoTimeMs      = 0.0
    }
}

function Get-RandomDelayMs {
    param([int]$MinDelayMs = 1000, [int]$MaxDelayMs = 5000, [scriptblock]$DelayProvider)
    if ($DelayProvider) { return [int](& $DelayProvider $MinDelayMs $MaxDelayMs) }
    return (Get-Random -Minimum $MinDelayMs -Maximum ($MaxDelayMs + 1))
}

function Reset-ReactionSession {
    param([Parameter(Mandatory)][hashtable]$Session)
    $Session.State = 'Idle'
    $Session.LightA = $false
    $Session.LightB = $false
    return $Session
}

function Invoke-ReactionPress {
    # Handles the single button / spacebar press. Returns the session.
    param([Parameter(Mandatory)][hashtable]$Session)
    switch ($Session.State) {
        'Idle' {
            $delay = [int](& $Session.DelayProvider $Session.MinDelayMs $Session.MaxDelayMs)
            $Session.DelayMs = $delay
            $Session.WaitStartMs = [double](& $Session.Clock)
            $Session.State = 'Waiting'
            $Session.LightA = $true
            $Session.LightB = $false
            $Session.Message = ''
        }
        'Waiting' {
            # False start: do not record anything.
            Reset-ReactionSession $Session | Out-Null
            $Session.LastResultMs = $null
            $Session.Message = 'Too early'
        }
        'Go' {
            $now = [double](& $Session.Clock)
            $ms = [int][math]::Round($now - $Session.GoTimeMs)
            $Session.LastResultMs = $ms
            $Session.History = @($Session.History) + @($ms)
            if ($Session.History.Count -gt $Session.HistorySize) {
                $Session.History = @($Session.History | Select-Object -Last $Session.HistorySize)
            }
            $Session.State = 'Result'
            $Session.Message = "$ms ms"
        }
        'Result' {
            # "Go again": reset lights, ready for the next attempt.
            Reset-ReactionSession $Session | Out-Null
            $Session.Message = ''
        }
    }
    return $Session
}

function Update-ReactionSession {
    # Call periodically (UI timer). Turns on light B once the delay has elapsed.
    param([Parameter(Mandatory)][hashtable]$Session)
    if ($Session.State -eq 'Waiting') {
        $now = [double](& $Session.Clock)
        if (($now - $Session.WaitStartMs) -ge $Session.DelayMs) {
            $Session.State = 'Go'
            $Session.LightB = $true
            # Timer starts at the moment the light turns on.
            $Session.GoTimeMs = [double](& $Session.Clock)
        }
    }
    return $Session
}

function Get-ReactionStats {
    param([Parameter(Mandatory)][hashtable]$Session)
    $h = @($Session.History)
    if ($h.Count -eq 0) {
        return [pscustomobject]@{ Count = 0; BestMs = $null; AverageMs = $null }
    }
    $m = $h | Measure-Object -Minimum -Average
    return [pscustomobject]@{
        Count     = $h.Count
        BestMs    = [int]$m.Minimum
        AverageMs = [math]::Round([double]$m.Average, 1)
    }
}

function Get-ButtonText {
    param([Parameter(Mandatory)][hashtable]$Session)
    switch ($Session.State) {
        'Idle'    { return 'Start' }
        'Waiting' { return 'Wait...' }
        'Go'      { return 'NOW!' }
        'Result'  { return 'Go again' }
    }
}

Export-ModuleMember -Function New-ReactionSession, Get-RandomDelayMs, Reset-ReactionSession, Invoke-ReactionPress, Update-ReactionSession, Get-ReactionStats, Get-ButtonText, New-StopwatchClock
