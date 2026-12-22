BeforeAll {
    $script:ModulePath = Join-Path $PSScriptRoot '..' 'ReactionTimer.Logic.psm1'
    Import-Module $script:ModulePath -Force

    # Helper: session with fake clock (a hashtable holding Now) and fixed delay.
    function script:New-TestSession {
        param([int]$Delay = 2000, $Time)
        $s = New-ReactionSession -Clock { $Time.Now }.GetNewClosure() -DelayProvider { param($a, $b) $Delay }.GetNewClosure()
        return $s
    }
    # Runs one full valid attempt with the given reaction time.
    function script:Complete-Attempt {
        param($Session, $Time, [int]$Reaction)
        Invoke-ReactionPress $Session | Out-Null
        $Time.Now += 2000
        Update-ReactionSession $Session | Out-Null
        $Time.Now += $Reaction
        Invoke-ReactionPress $Session | Out-Null   # record
        Invoke-ReactionPress $Session | Out-Null   # go again
    }
}

Describe 'Logic module' {
    It 'does not reference System.Windows.Forms' {
        (Get-Content $script:ModulePath -Raw) | Should -Not -Match 'Windows\.Forms'
    }
}

Describe 'State transitions' {
    BeforeEach { $script:T = @{ Now = 0.0 } }

    It 'starts with both lights off' {
        $s = New-TestSession -Time $script:T
        $s.State | Should -Be 'Idle'
        $s.LightA | Should -BeFalse
        $s.LightB | Should -BeFalse
    }

    It 'press 1 turns on light A only' {
        $s = New-TestSession -Time $script:T
        Invoke-ReactionPress $s | Out-Null
        $s.State | Should -Be 'Waiting'
        $s.LightA | Should -BeTrue
        $s.LightB | Should -BeFalse
    }

    It 'light B stays off until the delay elapses, then turns on' {
        $s = New-TestSession -Delay 2000 -Time $script:T
        Invoke-ReactionPress $s | Out-Null
        $script:T.Now = 1999
        Update-ReactionSession $s | Out-Null
        $s.LightB | Should -BeFalse
        $script:T.Now = 2000
        Update-ReactionSession $s | Out-Null
        $s.State | Should -Be 'Go'
        $s.LightB | Should -BeTrue
    }

    It 'press 2 records the reaction time in ms' {
        $s = New-TestSession -Delay 1500 -Time $script:T
        Invoke-ReactionPress $s | Out-Null
        $script:T.Now = 1500
        Update-ReactionSession $s | Out-Null
        $script:T.Now = 1742
        Invoke-ReactionPress $s | Out-Null
        $s.State | Should -Be 'Result'
        $s.LastResultMs | Should -Be 242
        $s.Message | Should -Be '242 ms'
        Get-ButtonText $s | Should -Be 'Go again'
    }

    It 'Go again resets the lights without recording' {
        $s = New-TestSession -Time $script:T
        Complete-Attempt $s $script:T 200
        $s.State | Should -Be 'Idle'
        $s.LightA | Should -BeFalse
        $s.LightB | Should -BeFalse
        $s.History.Count | Should -Be 1
    }

    It 'Update does nothing when not waiting' {
        $s = New-TestSession -Time $script:T
        $script:T.Now = 99999
        Update-ReactionSession $s | Out-Null
        $s.State | Should -Be 'Idle'
        $s.LightB | Should -BeFalse
    }
}

Describe 'False start' {
    BeforeEach { $script:T = @{ Now = 0.0 } }

    It 'shows Too early, resets lights and records nothing' {
        $s = New-TestSession -Time $script:T
        Invoke-ReactionPress $s | Out-Null
        $script:T.Now = 500
        Update-ReactionSession $s | Out-Null
        Invoke-ReactionPress $s | Out-Null
        $s.Message | Should -Be 'Too early'
        $s.State | Should -Be 'Idle'
        $s.LightA | Should -BeFalse
        $s.LightB | Should -BeFalse
        $s.LastResultMs | Should -BeNullOrEmpty
        @($s.History).Count | Should -Be 0
    }

    It 'does not turn on light B later after a false start' {
        $s = New-TestSession -Delay 1000 -Time $script:T
        Invoke-ReactionPress $s | Out-Null
        Invoke-ReactionPress $s | Out-Null
        $script:T.Now = 5000
        Update-ReactionSession $s | Out-Null
        $s.LightB | Should -BeFalse
    }

    It 'can start a new attempt after a false start' {
        $s = New-TestSession -Time $script:T
        Invoke-ReactionPress $s | Out-Null
        Invoke-ReactionPress $s | Out-Null
        Invoke-ReactionPress $s | Out-Null
        $s.State | Should -Be 'Waiting'
        $s.Message | Should -Be ''
    }
}

Describe 'Stats (last 5 valid attempts)' {
    BeforeEach { $script:T = @{ Now = 0.0 } }

    It 'is empty with no attempts' {
        $s = New-TestSession -Time $script:T
        $st = Get-ReactionStats $s
        $st.Count | Should -Be 0
        $st.BestMs | Should -BeNullOrEmpty
        $st.AverageMs | Should -BeNullOrEmpty
    }

    It 'works with fewer than 5 attempts' {
        $s = New-TestSession -Time $script:T
        foreach ($r in 300, 200, 250) { Complete-Attempt $s $script:T $r }
        $st = Get-ReactionStats $s
        $st.Count | Should -Be 3
        $st.BestMs | Should -Be 200
        $st.AverageMs | Should -Be 250
    }

    It 'uses exactly 5 attempts' {
        $s = New-TestSession -Time $script:T
        foreach ($r in 100, 200, 300, 400, 500) { Complete-Attempt $s $script:T $r }
        $st = Get-ReactionStats $s
        $st.Count | Should -Be 5
        $st.BestMs | Should -Be 100
        $st.AverageMs | Should -Be 300
    }

    It 'rolls the window beyond 5 attempts' {
        $s = New-TestSession -Time $script:T
        foreach ($r in 100, 200, 300, 400, 500, 600, 700) { Complete-Attempt $s $script:T $r }
        $st = Get-ReactionStats $s
        $st.Count | Should -Be 5
        $st.BestMs | Should -Be 300      # 100 and 200 dropped
        $st.AverageMs | Should -Be 500   # (300+400+500+600+700)/5
    }

    It 'ignores false starts' {
        $s = New-TestSession -Time $script:T
        Complete-Attempt $s $script:T 250
        Invoke-ReactionPress $s | Out-Null
        Invoke-ReactionPress $s | Out-Null  # false start
        $st = Get-ReactionStats $s
        $st.Count | Should -Be 1
        $st.BestMs | Should -Be 250
    }
}

Describe 'Random delay' {
    It 'defaults to 1000-5000 ms and stays in range' {
        $s = New-ReactionSession
        $s.MinDelayMs | Should -Be 1000
        $s.MaxDelayMs | Should -Be 5000
        1..300 | ForEach-Object {
            $d = Get-RandomDelayMs
            $d | Should -BeGreaterOrEqual 1000
            $d | Should -BeLessOrEqual 5000
        }
    }

    It 'honours custom min/max' {
        1..200 | ForEach-Object {
            $d = Get-RandomDelayMs -MinDelayMs 10 -MaxDelayMs 20
            $d | Should -BeGreaterOrEqual 10
            $d | Should -BeLessOrEqual 20
        }
    }

    It 'session default provider stays in range' {
        $s = New-ReactionSession -MinDelayMs 50 -MaxDelayMs 60 -Clock { 0.0 }
        1..200 | ForEach-Object {
            $s.State = 'Idle'
            Invoke-ReactionPress $s | Out-Null
            $s.DelayMs | Should -BeGreaterOrEqual 50
            $s.DelayMs | Should -BeLessOrEqual 60
        }
    }

    It 'passes min/max to an injected provider' {
        $script:got = $null
        $s = New-ReactionSession -MinDelayMs 7 -MaxDelayMs 9 -Clock { 0.0 } -DelayProvider { param($a, $b) $script:got = "$a-$b"; 8 }
        Invoke-ReactionPress $s | Out-Null
        $script:got | Should -Be '7-9'
        $s.DelayMs | Should -Be 8
    }

    It 'rejects an invalid range' {
        { New-ReactionSession -MinDelayMs 5000 -MaxDelayMs 1000 } | Should -Throw
    }
}
