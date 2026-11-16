# One command to install/refresh the host-side Kuma alerting (push monitors + scheduled tasks).
#
# What it does, idempotently (safe to re-run; nothing is duplicated):
#   1. node scripts/kuma-push.cjs  -> create/reuse push monitors `factory-worker` and
#      `backup-freshness`, link them to the telegram channel, write the capability URLs to
#      D:\lab-data\exports\kuma-push.json (protected; never printed).
#   2. If the telegram channel is missing but D:\lab-data\exports\telegram-bot.txt exists, create it
#      with scripts/kuma-alert.cjs (one test message), then re-run step 1 so the monitors link.
#   3. Register/refresh scheduled tasks `lab-worker-watchdog` (5 min) and `lab-backup-monitor` (15 min)
#      through conhost.exe --headless, the lab's documented no-flash console pattern.
#   4. Run both checks once so the first heartbeat is real, then read the beats back from Kuma.
# Credentials are read from D:\lab-data\exports\kuma-admin.txt and never echoed.
#
# This is also the one-liner the owner runs after adding the Telegram bot token:
#   pwsh -File C:\lab\scripts\alerting-setup.ps1
param(
    [switch]$SkipTasks,
    [switch]$SkipRun
)
$ErrorActionPreference = 'Stop'
$repo = 'C:\lab'
$scripts = Join-Path $repo 'scripts'
$exports = 'D:\lab-data\exports'
$pushFile = Join-Path $exports 'kuma-push.json'

# ---- Kuma credentials from the documented export file (never printed) ----------------------
$adminFile = Join-Path $exports 'kuma-admin.txt'
if (-not (Test-Path $adminFile)) { throw "missing $adminFile" }
$raw = (Get-Content $adminFile -Raw).Trim()
$cred = @{}
foreach ($tok in ($raw -split '\s+')) {
    $i = $tok.IndexOf('=')
    if ($i -gt 0) { $cred[$tok.Substring(0, $i).ToLower()] = $tok.Substring($i + 1) }
}
$kumaUser = if ($cred['user']) { $cred['user'] } else { $cred['username'] }
$kumaPass = if ($cred['pass']) { $cred['pass'] } else { $cred['password'] }
if (-not $kumaUser -or -not $kumaPass) { throw "cannot parse $adminFile (expected user=... pass=...)" }
$env:KUMA_URL = 'https://kuma.lab.internal'
$env:KUMA_USER = $kumaUser
$env:KUMA_PASS = $kumaPass
$env:NODE_EXTRA_CA_CERTS = Join-Path $exports 'root.crt'
$env:NODE_PATH = Join-Path $scripts 'node_modules'

function Invoke-Node {
    param([Parameter(Mandatory)][string]$File, [string[]]$NodeArgs = @())
    Push-Location $scripts
    try {
        & node $File @NodeArgs | Out-Host
        $exit = $LASTEXITCODE
    } finally { Pop-Location }
    return $exit
}

# ---- 1. push monitors + push-url file ------------------------------------------------------
$code = Invoke-Node -File (Join-Path $scripts 'kuma-push.cjs')

# ---- 2. telegram channel when it does not exist yet ----------------------------------------
if ($code -eq 3) {
    $tokenFile = Join-Path $exports 'telegram-bot.txt'
    $chatFile = Join-Path $exports 'telegram-chat.txt'
    if (Test-Path $tokenFile) {
        $env:TG_TOKEN = (Get-Content $tokenFile -Raw).Trim()
        if (Test-Path $chatFile) { $env:TG_CHAT = (Get-Content $chatFile -Raw).Trim() }
        $alert = Invoke-Node -File (Join-Path $scripts 'kuma-alert.cjs')
        if ($alert -ne 0) { throw 'kuma-alert.cjs failed: the telegram channel could not be created' }
        $code = Invoke-Node -File (Join-Path $scripts 'kuma-push.cjs')
    } else {
        Write-Host "alerting-setup: telegram channel missing and no $tokenFile - monitors stay unlinked."
        Write-Host "alerting-setup: add the bot token to that file, then re-run this script."
    }
}
if ($code -eq 1) { throw 'kuma-push.cjs failed; nothing was scheduled' }
if ($code -eq 3) {
    Write-Host 'alerting-setup: continuing without a notification channel - Kuma still records UP/DOWN.'
}

# ---- push-url file ACL: same rule as every other file under exports ------------------------
if (Test-Path $pushFile) {
    & icacls.exe $pushFile /inheritance:r /grant:r 'BUILTIN\Administrators:(F)' 'NT AUTHORITY\SYSTEM:(F)' `
        ("{0}\{1}:(F)" -f $env:USERDOMAIN, $env:USERNAME) *> $null
    if ($LASTEXITCODE -ne 0) { Write-Host "alerting-setup: warning - could not tighten ACL on $pushFile" }
}

# ---- 3. scheduled tasks --------------------------------------------------------------------
if (-not $SkipTasks) {
    $conhost = Join-Path $env:SystemRoot 'System32\conhost.exe'
    $pwshExe = (Get-Command pwsh).Source
    $tasks = @(
        @{ Name = 'lab-worker-watchdog'; Script = 'worker-watchdog.ps1'; Minutes = 5
           Desc = 'content-factory worker freshness -> Kuma push monitor factory-worker' },
        @{ Name = 'lab-backup-monitor'; Script = 'backup-monitor.ps1'; Minutes = 15
           Desc = 'backup freshness (<26 h pg dump) -> Kuma push monitor backup-freshness' }
    )
    foreach ($t in $tasks) {
        $act = New-ScheduledTaskAction -Execute $conhost `
            -Argument ('--headless "{0}" -NoProfile -File {1}' -f $pwshExe, (Join-Path $scripts $t.Script))
        $trg = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) `
            -RepetitionInterval (New-TimeSpan -Minutes $t.Minutes)
        $set = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -StartWhenAvailable `
            -ExecutionTimeLimit (New-TimeSpan -Minutes 15)
        Register-ScheduledTask -TaskName $t.Name -Action $act -Trigger $trg -Settings $set `
            -Description $t.Desc -Force | Out-Null
        $state = (Get-ScheduledTask -TaskName $t.Name).State
        Write-Host "task $($t.Name): $state, every $($t.Minutes) min -> $($t.Script)"
    }
}

# ---- 4. first real heartbeat + read it back -------------------------------------------------
if (-not $SkipRun) {
    & (Join-Path $scripts 'worker-watchdog.ps1')
    $w = $LASTEXITCODE
    & (Join-Path $scripts 'backup-monitor.ps1')
    $b = $LASTEXITCODE
    Write-Host "alerting-setup: worker-watchdog exit=$w, backup-monitor exit=$b (0 = healthy and pushed)"
    $v = Invoke-Node -File (Join-Path $scripts 'kuma-push.cjs') -NodeArgs @('--verify')
    if ($v -ne 0) { Write-Host 'alerting-setup: WARNING - at least one push monitor has no UP beat yet' }
}

Write-Host 'alerting-setup: done'
