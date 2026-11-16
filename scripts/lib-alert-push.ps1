# Shared helper for the host-side checks created by scripts/kuma-push.cjs.
# The push URLs are capability URLs ("whole URL = credential"): they live in
# D:\lab-data\exports\kuma-push.json, are never printed and never committed.
function Get-KumaPushUrl {
    param([Parameter(Mandatory)][string]$Name)
    $file = if ($env:KUMA_PUSH_FILE) { $env:KUMA_PUSH_FILE } else { 'D:\lab-data\exports\kuma-push.json' }
    if (-not (Test-Path $file)) { return $null }
    try { $doc = Get-Content $file -Raw | ConvertFrom-Json -ErrorAction Stop } catch { return $null }
    $url = $doc.monitors.$Name.url
    if (-not $url) { return $null }
    return [string]$url
}

# Push up/down to Kuma. Returns $true when Kuma accepted the beat. Never throws and never prints the
# URL: Invoke-RestMethod error text can embed it, so only a generic failure is surfaced.
function Send-KumaPush {
    param(
        [Parameter(Mandatory)][string]$Name,
        [Parameter(Mandatory)][ValidateSet('up', 'down')][string]$Status,
        [string]$Msg = '',
        [int]$PingMs = -1,
        [switch]$DryRun
    )
    if ($DryRun) { return $true }
    $url = Get-KumaPushUrl -Name $Name
    if (-not $url) { return $false }
    $sep = if ($url.Contains('?')) { '&' } else { '?' }
    $target = '{0}{1}status={2}&msg={3}' -f $url, $sep, $Status, [uri]::EscapeDataString($Msg)
    if ($PingMs -ge 0) { $target += "&ping=$PingMs" }
    try {
        $r = Invoke-RestMethod -Uri $target -SkipCertificateCheck -TimeoutSec 15 -Method Get -ErrorAction Stop
        return [bool]$r.ok
    } catch {
        return $false
    }
}
