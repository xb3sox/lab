# Watchdog: alert on Telegram when Kuma itself is down (Kuma cannot alert about its own death).
# One message per outage episode, one "recovered" message. Runs as scheduled task, every 5 min.
# Token: D:\lab-data\exports\telegram-bot.txt - chat id cached: D:\lab-data\exports\telegram-chat.txt
param(
  [string]$KumaUrl = 'https://kuma.lab.internal',
  [switch]$SimulateFail
)
$ErrorActionPreference = 'Stop'
$exports = 'D:\lab-data\exports'
$tokenFile = Join-Path $exports 'telegram-bot.txt'
$chatFile = Join-Path $exports 'telegram-chat.txt'
$stateFile = Join-Path $exports 'kuma-watchdog.state'

function Get-Token {
  $raw = (Get-Content $tokenFile -Raw).Trim()
  if ($raw -match 'bot_token=(\S+)|token=(\S+)') { return $Matches[1] }
  return $raw
}

function Send-Telegram([string]$Text) {
  $token = Get-Token
  $chat = if (Test-Path $chatFile) { (Get-Content $chatFile -Raw).Trim() } else { $null }
  if (-not $chat) {
    $u = Invoke-RestMethod "https://api.telegram.org/bot$token/getUpdates?limit=100"
    $msg = $u.result | Where-Object { $_.message.chat.id } | Select-Object -Last 1
    if (-not $msg) { Write-Error 'no telegram chat id known: send a message to the bot once'; return }
    $chat = [string]$msg.message.chat.id
    Set-Content -Path $chatFile -Value $chat -Encoding utf8
  }
  $body = @{ chat_id = $chat; text = $Text } | ConvertTo-Json
  Invoke-RestMethod -Method Post -Uri "https://api.telegram.org/bot$token/sendMessage" -ContentType 'application/json' -Body $body | Out-Null
}

# Backup watchdog: nothing else notices a skipped lab-backup task or a stale/short dump.
$backupDir = 'D:\lab-data\backups\staging'
$backupStateFile = Join-Path $exports 'kuma-watchdog.backup.state'

function Get-BackupProblem {
  $newest = Get-ChildItem $backupDir -Filter 'pg-*.sql.gz' -ErrorAction SilentlyContinue |
    Sort-Object LastWriteTime -Descending | Select-Object -First 1
  if (-not $newest) { return "no pg-*.sql.gz dump in $backupDir" }
  $ageH = ((Get-Date) - $newest.LastWriteTime).TotalHours
  if ($ageH -gt 26) { return "newest dump $($newest.Name) is $([math]::Round($ageH, 1))h old" }
  if ($newest.Length -lt 1000) { return "newest dump $($newest.Name) is only $($newest.Length) bytes" }
  try { $res = (Get-ScheduledTaskInfo -TaskName 'lab-backup').LastTaskResult } catch { return $null }
  # 0x41301 running, 0x41303 queued: not failures
  if ($res -ne 0 -and $res -ne 0x41301 -and $res -ne 0x41303) { return "lab-backup last result 0x$($res.ToString('X'))" }
  return $null
}

# One message per episode, same state-file pattern as the Kuma branch below.
$bstate = if (Test-Path $backupStateFile) { (Get-Content $backupStateFile -Raw).Trim() } else { 'ok' }
$problem = Get-BackupProblem
if ($problem) {
  if ($bstate -ne 'bad') {
    Send-Telegram ("lab: BACKUP PROBLEM (" + $problem + ") at " + (Get-Date -Format 'yyyy-MM-dd HH:mm') + ". Restore point is at risk.")
    Set-Content -Path $backupStateFile -Value 'bad' -Encoding utf8
  }
} elseif ($bstate -eq 'bad') {
  Send-Telegram ("lab: backup healthy again at " + (Get-Date -Format 'yyyy-MM-dd HH:mm') + ".")
  Set-Content -Path $backupStateFile -Value 'ok' -Encoding utf8
}

# Edge watchdog: every Kuma monitor talks to a container directly, so a Caddy/TLS/vhost
# outage breaks all sites with zero alerts. Probe each vhost through Caddy on 127.0.0.1.
$edgeStateFile = Join-Path $exports 'kuma-watchdog.edge.state'
$edgeSites = [ordered]@{
  'lab.internal'         = 200
  'kuma.lab.internal'    = 302
  'vault.lab.internal'   = 200   # / only: 401/407 is normal for /admin
  'n8n.lab.internal'     = 401
  'factory.lab.internal' = 401
  'llm.lab.internal'     = 401
  'comfy.lab.internal'   = 401
  'twenty.lab.internal'  = 200
  'search.lab.internal'  = 200
  'stats.lab.internal'   = 200
  'watch.lab.internal'   = 401
  'chat.lab.internal'    = 200   # open-webui (local build since 2026-11-16)
  # ask.lab.internal was removed with Vane (2026-11-15).
}
# Parked vhosts answer 502 through Caddy (declared in config/lab-tier.json) - expected, not an outage.
$tierPath = Join-Path $PSScriptRoot '..\config\lab-tier.json'
if (Test-Path $tierPath) {
  try {
    $tier = Get-Content $tierPath -Raw | ConvertFrom-Json
    if ($tier.vhosts) {
      foreach ($p in $tier.vhosts.PSObject.Properties) {
        if ($edgeSites.Contains($p.Name)) { $edgeSites[$p.Name] = [int]$p.Value }
      }
    }
  } catch { Write-Host "kuma-watchdog: config/lab-tier.json unreadable - using defaults" }
}

function Get-EdgeProblems {
  $bad = @()
  foreach ($h in $edgeSites.Keys) {
    $want = [string]$edgeSites[$h]
    $got = 'no response'
    try {
      $code = & curl.exe -s -o NUL -w '%{http_code}' --max-time 10 -k --noproxy '*' --resolve "${h}:443:127.0.0.1" "https://$h/" 2>$null
      if ($LASTEXITCODE -eq 0 -and $code) { $got = ([string]$code).Trim() }
    } catch { $got = 'curl error' }
    if ($got -ne $want) { $bad += "$h got $got want $want" }
  }
  return $bad
}

# Self-heal (2026-11-23): at boot Docker can start caddy before Tailscale owns 100.83.176.115;
# the tailnet bind fails and Docker Desktop publishes NO ports (loopback included), so every
# vhost is down while caddy reports Up. Narrow fix: only when caddy runs with zero published
# ports AND the tailnet IP now exists, restart caddy once. Anything else is only alerted.
try {
  $healState = Join-Path $exports 'kuma-watchdog.caddyheal.state'
  $caddyUp = (& docker inspect caddy --format '{{.State.Running}}' 2>$null) -eq 'true'
  $ports = @(& docker port caddy 2>$null | Where-Object { $_ })
  $portOk = ($LASTEXITCODE -eq 0)          # a failed docker call is not "no ports"
  $tsIp = @(& tailscale ip -4 2>$null) -contains '100.83.176.115'
  if ($caddyUp -and $portOk -and $ports.Count -eq 0 -and $tsIp) {
    if (-not (Test-Path $healState)) {      # at most one restart per episode; then only alert
      & docker restart caddy *> $null
      Start-Sleep -Seconds 5
      Set-Content -Path $healState -Value (Get-Date -Format o) -Encoding utf8
      Send-Telegram ("lab: caddy had no published ports (boot race with Tailscale); restarted at " +
        (Get-Date -Format 'yyyy-MM-dd HH:mm') + ". Ports now: " + ((@(& docker port caddy 2>$null)) -join ', '))
    }
  } elseif ($portOk -and $ports.Count -gt 0 -and (Test-Path $healState)) {
    Remove-Item $healState -Force           # healthy again: re-arm the self-heal
  }
} catch { Write-Host "kuma-watchdog: caddy port self-heal skipped: $($_.Exception.Message)" }

# One message per episode, same state-file pattern as the branches above.
$estate = if (Test-Path $edgeStateFile) { (Get-Content $edgeStateFile -Raw).Trim() } else { 'ok' }
$edgeBad = @()
try { $edgeBad = @(Get-EdgeProblems) } catch { $edgeBad = @('edge probe crashed: ' + $_.Exception.Message) }
if ($edgeBad.Count -gt 0) {
  if ($estate -ne 'bad') {
    $lines = @("lab: EDGE BROKEN via caddy at " + (Get-Date -Format 'yyyy-MM-dd HH:mm'))
    $lines += $edgeBad
    Send-Telegram ($lines -join "`n")
    Set-Content -Path $edgeStateFile -Value 'bad' -Encoding utf8
  }
} elseif ($estate -eq 'bad') {
  Send-Telegram ("lab: edge healthy again at " + (Get-Date -Format 'yyyy-MM-dd HH:mm') + ".")
  Set-Content -Path $edgeStateFile -Value 'ok' -Encoding utf8
}

$state = if (Test-Path $stateFile) { (Get-Content $stateFile -Raw).Trim() } else { 'up' }
$healthy = $false
if ($SimulateFail) {
  $healthy = $false
} else {
  try {
    $r = Invoke-WebRequest -Uri $KumaUrl -SkipCertificateCheck -TimeoutSec 15 -MaximumRedirection 0 -ErrorAction Stop
    $healthy = $r.StatusCode -lt 500
  } catch {
    # 302 to /dashboard is the normal logged-out answer; treat redirects as alive
    $healthy = $_.Exception.Response -and [int]$_.Exception.Response.StatusCode -lt 500
  }
}

if (-not $healthy) {
  if ($state -ne 'down') {
    Send-Telegram ("lab: UPTIME KUMA IS DOWN (" + $KumaUrl + ") at " + (Get-Date -Format 'yyyy-MM-dd HH:mm') + ". All monitors are blind until it is back.")
    Set-Content -Path $stateFile -Value 'down' -Encoding utf8
  }
  exit 1
}

if ($state -eq 'down') {
  Send-Telegram ("lab: Kuma recovered at " + (Get-Date -Format 'yyyy-MM-dd HH:mm') + ".")
  Set-Content -Path $stateFile -Value 'up' -Encoding utf8
}
Write-Host 'kuma healthy'
