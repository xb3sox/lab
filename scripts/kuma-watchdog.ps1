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
