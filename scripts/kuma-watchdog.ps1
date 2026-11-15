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
