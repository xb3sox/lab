#!/usr/bin/env pwsh
<#
.SYNOPSIS
  Ping the external dead-man canary so that a dead PC is noticed from outside it.
.DESCRIPTION
  Every Uptime Kuma monitor lives on the host it watches - Kuma cannot report that the host is gone.
  This pushes a heartbeat to healthchecks.io instead: when the pings stop, healthchecks alerts, even
  if the PC never comes back. Kuma keeps owning per-service health; this covers only "host alive".

  A plain ping proves the host is up and online. Nothing else is claimed by it.
.PARAMETER UrlFile
  File holding the ping URL. Default D:\lab-data\exports\healthchecks-ping.txt (secret file, ACL
  inheritance disabled like the other files in that directory).
.PARAMETER Url
  Ping URL inline, for a one-off test only. Never commit it.
.EXAMPLE
  pwsh -NoProfile -File C:\lab\scripts\canary-push.ps1
.EXAMPLE
  pwsh -NoProfile -File C:\lab\scripts\canary-push.ps1 -Url https://hc-ping.com/<uuid>
.NOTES
  Runs as scheduled task `lab-canary` every 15 minutes through conhost.exe --headless.
  Set the check on healthchecks.io to period 15 min with a grace period longer than the longest
  sleep the PC is allowed (see README -> Traps), or the alert fires on a nap instead of a death.
#>
[CmdletBinding()]
param(
    [string]$UrlFile = 'D:\lab-data\exports\healthchecks-ping.txt',
    [string]$Url
)

$ErrorActionPreference = 'Stop'

if (-not $Url) {
    if (-not (Test-Path -LiteralPath $UrlFile -PathType Leaf)) {
        throw "ping URL file not found: $UrlFile (create it with the healthchecks.io ping URL, one line)"
    }
    $Url = (Get-Content -LiteralPath $UrlFile -Raw).Trim()
}
if ($Url -notmatch '^https://hc-ping\.com/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$') {
    throw 'not a healthchecks.io ping URL; refusing to send (check the file contents).'
}

try {
    $r = Invoke-WebRequest -Uri $Url -TimeoutSec 20 -UseBasicParsing -ErrorAction Stop
} catch {
    Write-Error "canary ping failed: $($_.Exception.Message)"
    exit 1
}

if ($r.StatusCode -ge 200 -and $r.StatusCode -lt 300) {
    Write-Host "canary: ping accepted (HTTP $($r.StatusCode))" -ForegroundColor DarkGray
    exit 0
}
Write-Error "canary ping rejected: HTTP $($r.StatusCode)"
exit 1
