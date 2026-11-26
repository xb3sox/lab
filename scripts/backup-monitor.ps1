# Backup freshness monitor.
#
# The nightly `lab-nightly` task writes D:\lab-data\backups\staging\pg-*.sql.gz. This checks that the
# newest one is <26 h old, >1 KB, and that the last `lab-nightly` run did not fail (0x41301 running /
# 0x41303 queued are not failures), then pushes up/down to the Kuma push monitor "backup-freshness".
# A stale or failed backup flips Kuma DOWN and notifies through the lab's telegram channel.
#
# Runs inside `lab.ps1 tick` (task lab-tick, 5 min).
# Exit: 0 fresh+up · 1 stale/failed (pushed down) · 2 not configured · 3 kuma push failed.
param(
    [int]$MaxAgeH = 26,
    [switch]$DryRun,
    [switch]$SimulateFail
)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'lib-alert-push.ps1')

$monitor = 'backup-freshness'
$dir = 'D:\lab-data\backups\staging'
$url = Get-KumaPushUrl -Name $monitor
if (-not $url -and -not $DryRun) {
    Write-Host "backup-monitor: no push url for '$monitor' - run: pwsh -File C:\lab\scripts\alerting-setup.ps1"
    exit 2
}

$reason = $null
$offsiteOnly = $false
$detail = ''
if ($SimulateFail) {
    $reason = 'simulated failure (-SimulateFail)'
} else {
    $newest = Get-ChildItem $dir -Filter 'pg-*.sql.gz' -ErrorAction SilentlyContinue |
        Sort-Object LastWriteTime -Descending | Select-Object -First 1
    if (-not $newest) {
        $reason = "no pg-*.sql.gz dump in $dir"
    } else {
        $ageH = ((Get-Date) - $newest.LastWriteTime).TotalHours
        $detail = "pg=$($newest.Name) age_h=$([math]::Round($ageH, 1)) size_kb=$([math]::Round($newest.Length / 1KB))"
        if ($ageH -ge $MaxAgeH) {
            $reason = "newest dump is $([math]::Round($ageH, 1))h old (limit ${MaxAgeH}h)"
        } elseif ($newest.Length -le 1KB) {
            $reason = "newest dump is only $($newest.Length) bytes"
        } else {
            $task = $null
            try { $task = Get-ScheduledTaskInfo -TaskName 'lab-nightly' -ErrorAction Stop } catch { $task = $null }
            if ($task -and $task.LastTaskResult -eq 2) {
                $reason = 'offsite copy failed (local dump is fresh)'
                $offsiteOnly = $true
            } elseif ($task -and $task.LastTaskResult -ne 0 -and $task.LastTaskResult -ne 0x41301 -and
                $task.LastTaskResult -ne 0x41303) {
                $reason = ('lab-nightly last result 0x{0:X}' -f $task.LastTaskResult)
            }
        }
    }
}

$healthy = -not $reason
# Self-heal: a scheduled trigger can be missed (no run recorded, exit 0 forever). If the newest dump
# is stale and no backup is running, kick the task now instead of only alerting.
$healed = $false
if (-not $healthy -and -not $DryRun -and -not $offsiteOnly) {
    $state = (Get-ScheduledTask -TaskName 'lab-nightly' -ErrorAction SilentlyContinue).State
    if ($state -ne 'Running') {
        Start-ScheduledTask -TaskName 'lab-nightly'
        $healed = $true
    }
}
$status = if ($healthy) { 'up' } else { 'down' }
$msg = if ($healthy) { "fresh $detail" } elseif ($healed) { "FAIL $reason - triggered lab-nightly" } else { "FAIL $reason" }
$pushed = Send-KumaPush -Name $monitor -Status $status -Msg $msg -DryRun:$DryRun

$suffix = if ($DryRun) { ' (dry-run, not pushed)' } else { ' pushed to kuma' }
if ($healthy) {
    Write-Host "backup-monitor: UP $detail$suffix"
    if (-not $pushed) { Write-Host 'backup-monitor: kuma push failed (monitor not updated)'; exit 3 }
    exit 0
}
Write-Host "backup-monitor: DOWN $reason$suffix"
if (-not $pushed) { Write-Host 'backup-monitor: kuma push failed (monitor not updated)'; exit 3 }
exit 1
