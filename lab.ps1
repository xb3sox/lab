# lab.ps1 - the one entry point. `lab.ps1 help` lists every command.
# Implementations stay in scripts\ (one file per job); this only dispatches.
param(
    [Parameter(Position = 0)][string]$Cmd = 'help',
    [Parameter(Position = 1, ValueFromRemainingArguments)][string[]]$Rest = @()
)
$ErrorActionPreference = 'Stop'
$s = Join-Path $PSScriptRoot 'scripts'
$pwsh = (Get-Command pwsh).Source

# Runs a script in THIS process (no second pwsh start, ~0.4 s saved per command). Arguments are re-parsed
# as a command line, so `-SkipLive` binds as a switch exactly like `pwsh -File` would. Every script ends
# in an explicit `exit`, so $LASTEXITCODE is its result; a throw fails the command with exit 1.
function Run([string]$script, [string[]]$a = @(), [switch]$Quiet) {
    $q = foreach ($x in $a) { if ($x -match '^-[A-Za-z]\w*:?$') { $x } else { "'" + ($x -replace "'", "''") + "'" } }
    $sb = [scriptblock]::Create("& '$(Join-Path $s $script)' $($q -join ' ')")
    $global:LASTEXITCODE = 0
    if ($Quiet) {   # output kept in $script:out for the caller, shown only on failure
        $script:out = try { & $sb *>&1 | Out-String } catch { $global:LASTEXITCODE = 1; "$_" }
    } else { & $sb | Out-Host }
    return $global:LASTEXITCODE
}

$sites = [ordered]@{ lab = 'lab.internal'; kuma = 'kuma.lab.internal'; vault = 'vault.lab.internal'; n8n = 'n8n.lab.internal'
    llm = 'llm.lab.internal'; search = 'search.lab.internal'; postiz = 'postiz.lab.internal' }

$stack = 'up', 'down', 'stop', 'start', 'restart', 'status', 'logs', 'pull', 'audit', 'list'
if ($stack -contains $Cmd) {
    $mode = if ($Rest.Count -and $Rest[0] -notlike '-*') { $Rest[0] } else { 'all' }
    exit (Run 'stack.ps1' (@('-Action', $Cmd, '-Mode', $mode) + @($Rest | Where-Object { $_ -like '-*' })))
}

switch ($Cmd) {
    # Opens a site in the default browser: lab open n8n (no name = landing page).
    'open'    {
        $n = if ($Rest.Count) { $Rest[0] } else { 'lab' }
        $alias = @{ litellm = 'llm'; searxng = 'search'; 'uptime-kuma' = 'kuma'; vaultwarden = 'vault' }
        if ($alias.ContainsKey($n)) { $n = $alias[$n] }
        if (-not $sites.Contains($n)) { throw "lab open: one of $($sites.Keys -join ' | ')" }
        Start-Process "https://$($sites[$n])/"; exit 0
    }
    # One-screen health: lint, change gate, drift. One line each.
    'check'   {
        $bad = 0
        foreach ($c in @(@('lint', 'lint.ps1', @()), @('test', 'selftest.ps1', @()), @('audit', 'stack.ps1', @('-Action', 'audit')))) {
            $t = [Diagnostics.Stopwatch]::StartNew()
            $code = Run $c[1] $c[2] -Quiet
            if ($code -ne 0) { $bad++ }
            Write-Host ("{0} {1,-6} {2,5:N1}s" -f $(if ($code -eq 0) { 'OK  ' } else { 'FAIL' }), $c[0], $t.Elapsed.TotalSeconds) -ForegroundColor $(if ($code -eq 0) { 'Green' } else { 'Red' })
            if ($code -ne 0) { "$script:out".Trim() -split "`n" | Select-Object -Last 8 | ForEach-Object { Write-Host "     $_" } }
        }
        exit $(if ($bad) { 1 } else { 0 })
    }
    'lint'    { exit (Run 'lint.ps1' $Rest) }
    'test'    {
        # test = change gate · test -SkipLive = offline half (pre-push hook)
        exit (Run 'selftest.ps1' $Rest)
    }
    # Scheduled every 5 min (task lab-tick). The external canary runs first so no other check can
    # delay its engine signal; every job is time-boxed so one hang cannot stall the tick.
    'tick'    {
        $bad = 0
        foreach ($j in 'canary-push.ps1', 'kuma-watchdog.ps1', 'backup-monitor.ps1') {
            $p = Start-Process $pwsh -ArgumentList '-NoProfile', '-File', (Join-Path $s $j) -NoNewWindow -PassThru
            if (-not $p.WaitForExit(120000)) { $p.Kill($true); $code = 124 } else { $p.WaitForExit(); $code = $p.ExitCode }
            if ($code -ne 0) { $bad++; Write-Host "lab: $j exit $code" -ForegroundColor Yellow }
        }
        exit $(if ($bad) { 1 } else { 0 })
    }
    # Scheduled 03:00 (task lab-nightly): local generation, then the offsite copy of it.
    # Exit 1 = local backup failed (monitors re-run it), 2 = only offsite failed (alert, no re-run).
    'nightly' {
        & powershell.exe -NoProfile -ExecutionPolicy Bypass -File (Join-Path $s 'backup.ps1')
        $b = $LASTEXITCODE
        $o = Run 'backup-offsite.ps1' @('-Repo', 'G:\My Drive\lab-restic', '-Check')
        exit $(if ($b -ne 0) { 1 } elseif ($o -ne 0) { 2 } else { 0 })
    }
    'backup'  { & powershell.exe -NoProfile -ExecutionPolicy Bypass -File (Join-Path $s 'backup.ps1') @Rest; exit $LASTEXITCODE }
    'offsite' { exit (Run 'backup-offsite.ps1' $Rest) }
    'drill'   { exit (Run 'restore-drill.ps1' $Rest) }
    'secrets' { exit (Run 'lab-secrets.ps1' $Rest) }
    'sync'    {
        if ($Rest[0] -ne 'n8n') { throw 'usage: lab.ps1 sync n8n' }
        exit (Run 'n8n-sync.ps1' @($Rest | Select-Object -Skip 1))
    }
    'scan'    { exit (Run 'scan-images.ps1' $Rest) }
    # Android automation + app tests: Maestro flows in mobile\flows over adb (host-side, no container).
    'mobile'  { exit (Run 'mobile.ps1' $Rest) }
    # Kuma as code: Telegram channel, monitors, push URLs. Idempotent; never edit monitors in the UI.
    'kuma'    {
        $env:NODE_EXTRA_CA_CERTS = 'D:\lab-data\exports\root.crt'; $env:NODE_PATH = Join-Path $s 'node_modules'
        & node (Join-Path $s 'kuma.cjs'); exit $LASTEXITCODE
    }
    # Registers the 3 host tasks and removes the ones they replaced. Idempotent.
    'tasks'   {
        $conhost = Join-Path $env:SystemRoot 'System32\conhost.exe'
        $me = Join-Path $PSScriptRoot 'lab.ps1'
        $set = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -StartWhenAvailable `
            -ExecutionTimeLimit (New-TimeSpan -Hours 2)
        $tick = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) -RepetitionInterval (New-TimeSpan -Minutes 5)
        $night = New-ScheduledTaskTrigger -Daily -At '03:00'
        foreach ($t in @(@('lab-tick', 'tick', $tick), @('lab-nightly', 'nightly', $night))) {
            $act = New-ScheduledTaskAction -Execute $conhost -Argument ('--headless "{0}" -NoProfile -File "{1}" {2}' -f $pwsh, $me, $t[1])
            Register-ScheduledTask -TaskName $t[0] -Action $act -Trigger $t[2] -Settings $set -Force | Out-Null
            Write-Host "task $($t[0]): $((Get-ScheduledTask -TaskName $t[0]).State)"
        }
        foreach ($old in 'lab-backup', 'lab-offsite', 'lab-backup-monitor', 'lab-canary', 'lab-kuma-watchdog', 'lab-worker-watchdog') {
            if (Get-ScheduledTask -TaskName $old -ErrorAction SilentlyContinue) {
                Unregister-ScheduledTask -TaskName $old -Confirm:$false; Write-Host "removed $old"
            }
        }
        exit 0
    }
    default   {
        @'
lab <command>                           (lab = C:\lab\lab.ps1; Tab completes everything)
  check                                 lint + test + audit, one line each
  status [-Stats] | list | audit        state (+ live RAM/CPU), inventory, drift
  up | down | stop | start | restart | pull  [platform|automation|publishing|<app>|<service>|all]
  logs <service>                        follow logs (Ctrl+C)
  open [n8n|kuma|vault|llm|search|postiz]   open a site in the browser
  lint | test [-SkipLive]               invariants | change gate
  sync n8n | kuma                       workflows as code | monitors + alerts as code
  mobile up|devices|test [flow]|studio|down   Android automation (Maestro)
  backup | offsite | drill | secrets    one backup step
  tick | nightly | tasks | scan         scheduled jobs | register them | image CVEs
Emergency stop: lab stop publishing ; lab stop automation   (platform keeps TLS, monitoring, vault)
Admin-only: scripts\admin\*.ps1
'@ | Write-Host
        exit $(if ($Cmd -eq 'help') { 0 } else { 1 })
    }
}
