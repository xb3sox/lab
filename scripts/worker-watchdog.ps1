# Worker freshness watchdog for content-factory.
#
# Proves the job worker is alive from INSIDE the container: GET http://127.0.0.1:8000/health with the
# container's own API_TOKEN (read there from the environment, never printed here) and require
# ok=true, worker.alive=true and worker.last_beat_age_s < 60. The result is pushed to the Kuma push
# monitor "factory-worker" (scripts/kuma-push.cjs), so a dead worker flips Kuma DOWN and notifies
# through the lab's telegram channel. Fallback if docker exec is unavailable: the same /health route
# through Caddy (unauthenticated route) from the host.
#
# Runs inside `lab.ps1 tick` (task lab-tick, 5 min).
# Exit: 0 healthy+up · 1 unhealthy (pushed down) · 2 not configured · 3 kuma push failed.
param(
    [int]$MaxBeatAgeS = 60,
    # A job queued longer than this is never going to run: the enqueue path has no TTL, so abandoned
    # jobs pile up and make /health queued look like work. Expire them instead of counting them.
    [int]$MaxQueuedAgeH = 24,
    [switch]$DryRun,
    [switch]$SimulateFail
)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'lib-alert-push.ps1')

# Expire abandoned queued jobs (idempotent: only rows older than the TTL).
$expired = 0
if (-not $SimulateFail) {
    $sql = "with x as (update jobs set status = 'failed', last_error = 'expired: queued > ${MaxQueuedAgeH}h with no worker (worker-watchdog)', updated_at = now() where status = 'queued' and created_at < now() - interval '${MaxQueuedAgeH} hours' returning 1) select count(*) from x;"
    $out = (& docker exec postgres psql -U postgres -d factory -Atc $sql 2>&1) -join ''
    if ($out -match '(\d+)') { $expired = [int]$Matches[1] }
    if ($expired -gt 0) { Write-Host "worker-watchdog: expired $expired abandoned queued job(s) older than ${MaxQueuedAgeH}h" }
}

$monitor = 'factory-worker'
$url = Get-KumaPushUrl -Name $monitor
if (-not $url -and -not $DryRun) {
    Write-Host "worker-watchdog: no push url for '$monitor' - run: pwsh -File C:\lab\scripts\alerting-setup.ps1"
    exit 2
}

# Fetched inside the container, where API_TOKEN already exists in the environment; the token stays
# there (nothing is echoed) and /health is one of the two unauthenticated routes anyway.
$py = @'
import os, urllib.request
req = urllib.request.Request("http://127.0.0.1:8000/health")
req.add_header("x-api-key", os.environ.get("API_TOKEN", ""))
print(urllib.request.urlopen(req, timeout=10).read().decode())
'@
$t0 = Get-Date
$raw = $null
$source = 'inside-container'
try { $raw = (& docker exec content-factory python -c $py 2>$null) -join '' } catch { $raw = $null }
if (-not $raw) {
    $source = 'host-caddy'
    $raw = (& curl.exe -sk --max-time 10 'https://factory.lab.internal/health' 2>$null) -join ''
}
$pingMs = [int]((Get-Date) - $t0).TotalMilliseconds

$reason = $null
$detail = ''
if ($SimulateFail) {
    $reason = 'simulated failure (-SimulateFail)'
} elseif (-not $raw) {
    $reason = 'content-factory /health unreachable (container down, or docker/python unavailable)'
} else {
    $health = $null
    try { $health = $raw | ConvertFrom-Json -ErrorAction Stop } catch { $reason = 'health response is not JSON' }
    if (-not $reason) {
        $age = $health.worker.last_beat_age_s
        $okText = if ($health.ok -eq $true) { 'true' } else { "$($health.ok)" }
        $aliveText = if ($health.worker.alive -eq $true) { 'true' } else { "$($health.worker.alive)" }
        $detail = "ok=$okText worker.alive=$aliveText last_beat_age_s=$age expired_queued=$expired"
        if ($health.ok -ne $true) { $reason = 'health ok is not true' }
        elseif ($health.worker.alive -ne $true) { $reason = 'worker.alive is not true' }
        elseif ($null -eq $age) { $reason = 'worker.last_beat_age_s is missing' }
        elseif ([double]$age -ge $MaxBeatAgeS) { $reason = "worker.last_beat_age_s=$age >= $MaxBeatAgeS" }
    }
}

$healthy = -not $reason
# Debounce: push DOWN only on the 2nd bad tick in a row, so a content-factory restart or rebuild
# (a minute or two) never reaches Telegram. A single bad tick pushes nothing.
$strikeFile = 'D:\lab-data\exports\worker-watchdog.strikes'
$strikes = 0
if (-not $healthy -and (Test-Path $strikeFile)) { [int]::TryParse((Get-Content $strikeFile -Raw).Trim(), [ref]$strikes) | Out-Null }
$strikes = if ($healthy) { 0 } else { $strikes + 1 }
if (-not $DryRun) { Set-Content -Path $strikeFile -Value $strikes -Encoding utf8 }
if (-not $healthy -and $strikes -lt 2) {
    Write-Host "worker-watchdog: bad tick 1/2 ($reason) - not pushed yet"
    exit 1
}
$status = if ($healthy) { 'up' } else { 'down' }
$msg = if ($healthy) { "healthy via $source $detail" } else { "FAIL $reason" }
$pushed = Send-KumaPush -Name $monitor -Status $status -Msg $msg -PingMs $pingMs -DryRun:$DryRun

$suffix = if ($DryRun) { ' (dry-run, not pushed)' } else { ' pushed to kuma' }
if ($healthy) {
    Write-Host "worker-watchdog: UP $detail$suffix"
    if (-not $pushed) { Write-Host 'worker-watchdog: kuma push failed (monitor not updated)'; exit 3 }
    exit 0
}
Write-Host "worker-watchdog: DOWN $reason$suffix"
if (-not $pushed) { Write-Host 'worker-watchdog: kuma push failed (monitor not updated)'; exit 3 }
exit 1
