# Watchdog: alert on Telegram when Kuma itself is down (Kuma cannot alert about its own death).
# Alerts only after 2 bad ticks in a row; one message per episode, one on recovery. Runs inside `lab.ps1 tick` (task lab-tick, 5 min).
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

# Backup freshness is NOT alerted here: backup-monitor.ps1 pushes it to the Kuma monitor
# backup-freshness, which alerts once. Two senders for one problem was pure noise.

# Debounce: a problem must be seen on 2 ticks in a row (5-10 min) before Telegram hears about it,
# so restarts and recreates stay silent. One message per episode, one when it recovers.
# State file: ok | suspect | bad.
function Step-Episode([string]$file, [bool]$isBad, [string]$alertText, [string]$okText) {
  $s = if (Test-Path $file) { (Get-Content $file -Raw).Trim() } else { 'ok' }
  if ($s -eq 'down') { $s = 'bad' }            # legacy value
  if ($isBad) {
    if ($s -eq 'ok') { $s = 'suspect' }
    elseif ($s -eq 'suspect') { Send-Telegram $alertText; $s = 'bad' }
  } else {
    if ($s -eq 'bad') { Send-Telegram $okText }
    $s = 'ok'
  }
  Set-Content -Path $file -Value $s -Encoding utf8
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
  'search.lab.internal'  = 200
  'chat.lab.internal'    = 200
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
      # Logged, not sent: if the heal fails, the edge check above alerts after 2 ticks.
      Write-Host ("kuma-watchdog: caddy had no published ports (boot race with Tailscale); restarted at " +
        (Get-Date -Format 'yyyy-MM-dd HH:mm') + ". Ports now: " + ((@(& docker port caddy 2>$null)) -join ', '))
    }
  } elseif ($portOk -and $ports.Count -gt 0 -and (Test-Path $healState)) {
    Remove-Item $healState -Force           # healthy again: re-arm the self-heal
  }
} catch { Write-Host "kuma-watchdog: caddy port self-heal skipped: $($_.Exception.Message)" }

$edgeBad = @()
try { $edgeBad = @(Get-EdgeProblems) } catch { $edgeBad = @('edge probe crashed: ' + $_.Exception.Message) }
$now = Get-Date -Format 'yyyy-MM-dd HH:mm'
Step-Episode $edgeStateFile ($edgeBad.Count -gt 0) ((@("lab: sites down via caddy ($now)") + $edgeBad) -join "`n") "lab: sites back ($now)."

$healthy = $false
if (-not $SimulateFail) {
  try {
    $r = Invoke-WebRequest -Uri $KumaUrl -SkipCertificateCheck -TimeoutSec 15 -MaximumRedirection 0 -ErrorAction Stop
    $healthy = $r.StatusCode -lt 500
  } catch {
    # 302 to /dashboard is the normal logged-out answer; treat redirects as alive
    $healthy = $_.Exception.Response -and [int]$_.Exception.Response.StatusCode -lt 500
  }
}
Step-Episode $stateFile (-not $healthy) "lab: Uptime Kuma is down ($now) - service alerts are blind until it is back." "lab: Uptime Kuma back ($now)."
if (-not $healthy) { exit 1 }
Write-Host 'kuma healthy'
