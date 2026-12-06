# lab.ps1 - the one entry point. `lab.ps1 help` lists every command.
# Implementations stay in scripts\ (one file per job); this only dispatches.
param(
    [Parameter(Position = 0)][string]$Cmd = 'help',
    [Parameter(Position = 1, ValueFromRemainingArguments)][string[]]$Rest = @()
)
$ErrorActionPreference = 'Stop'
$s = Join-Path $PSScriptRoot 'scripts'
$pwsh = (Get-Command pwsh).Source

function Run([string]$script, [string[]]$a = @()) {
    & $pwsh -NoProfile -File (Join-Path $s $script) @a | Out-Host   # keep child output off the return value
    return $LASTEXITCODE
}

$stack = 'up', 'down', 'stop', 'start', 'restart', 'status', 'logs', 'pull', 'audit', 'list'
if ($stack -contains $Cmd) {
    $mode = if ($Rest.Count) { $Rest[0] } else { 'all' }
    exit (Run 'stack.ps1' @('-Action', $Cmd, '-Mode', $mode))
}

switch ($Cmd) {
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
lab.ps1 <command>
  status | list | audit                 stack state, inventory, drift
  up | down | stop | start | restart | logs | pull [platform|automation|publishing|<app>|all]
  lint                                  compiled invariants (run before any restart)
  test [-SkipLive]
  tick                                  watchdogs + canary (task lab-tick, 5 min)
  nightly                               backup + offsite (task lab-nightly, 03:00)
  backup | offsite | drill | secrets    one backup step
  sync n8n                              workflows-as-code
  kuma                                  Kuma monitors + alerts as code
  mobile up|devices|test [flow]|studio|down   Android automation (Maestro)
  scan | tasks
Emergency stop: lab.ps1 stop publishing ; lab.ps1 stop automation   (platform keeps TLS, monitoring, vault)
Admin-only: scripts\admin\*.ps1
'@ | Write-Host
        exit $(if ($Cmd -eq 'help') { 0 } else { 1 })
    }
}
