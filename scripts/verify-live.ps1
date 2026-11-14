# Post-publish verification from the command line: status probe + rendered DOM assert against a public URL.
# Uses the content-factory API (browserless is isolated on core_render and must not be reached directly).
#   C:\lab\scripts\verify-live.ps1 -Url https://example.com -Expect 'Example Domain'
#   ... -Screenshot D:\lab-data\media\verify\post.png
# Prints PASS/FAIL, exits 0/1. Requires Caddy (https://factory.lab.internal) and API_TOKEN in the app .env.
param(
  [Parameter(Mandatory)][string]$Url,
  [Parameter(Mandatory)][string]$Expect,
  [string]$Screenshot = ''
)
$ErrorActionPreference = 'Stop'

$envFile = 'C:\lab\compose\apps\content-factory\.env'
$key = ((Get-Content $envFile | Where-Object { $_ -match '^API_TOKEN=' }) -replace '^API_TOKEN=', '').Trim()
if (-not $key) { throw "API_TOKEN not found in $envFile" }

$base = 'https://factory.lab.internal'
$body = @{ url = $Url; expect = $Expect } | ConvertTo-Json -Compress
try {
  $res = Invoke-RestMethod -Method Post -Uri "$base/verify" -Headers @{ 'x-api-key' = $key } `
                           -ContentType 'application/json' -Body $body -SkipCertificateCheck -TimeoutSec 180
} catch {
  Write-Host "FAIL request failed: $($_.Exception.Message)"
  exit 1
}

if (-not $res.ok) {
  Write-Host ("FAIL " + $Url + " reason=" + $res.reason + $(if ($res.title) { " title=`"$($res.title)`"" } else { '' }))
  exit 1
}

if ($Screenshot) {
  $shotBody = @{ url = $Url } | ConvertTo-Json -Compress
  try {
    $dir = Split-Path -Parent $Screenshot
    if ($dir -and -not (Test-Path $dir)) { New-Item -ItemType Directory -Path $dir -Force | Out-Null }
    Invoke-WebRequest -Method Post -Uri "$base/screenshot" -Headers @{ 'x-api-key' = $key } `
                      -ContentType 'application/json' -Body $shotBody -SkipCertificateCheck -TimeoutSec 180 `
                      -OutFile $Screenshot
    $sig = [System.IO.File]::ReadAllBytes($Screenshot)[0..3]
    if (-not ($sig[0] -eq 0x89 -and $sig[1] -eq 0x50)) { Write-Host "FAIL screenshot is not a PNG"; exit 1 }
    Write-Host "screenshot written: $Screenshot"
  } catch {
    Write-Host "FAIL screenshot failed: $($_.Exception.Message)"
    exit 1
  }
}

Write-Host ("PASS " + $Url + " title=`"" + $res.title + "`" bytes=" + $res.bytes + " expect=`"" + $Expect + "`"")
exit 0
