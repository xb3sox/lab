# OSS image vulnerability scan with Trivy (no custom CVE logic). Scans every image the running stack uses,
# keeps JSON per image, prints a CRITICAL/HIGH summary with how many have fixes available.
#   C:\lab\scripts\scan-images.ps1              # scan + report
#   C:\lab\scripts\scan-images.ps1 -Images a,b  # scan specific refs
# Trivy is pinned; the vulnerability DB is cached in a named volume so repeat runs are fast.
# Exit code: 0 = no fixable CRITICAL, 1 = at least one fixable CRITICAL (a prompt to bump that image).
param(
  [string[]]$Images = @(),
  [string]$TrivyImage = 'aquasec/trivy:0.58.1',
  [string]$ReportRoot = 'D:\lab-data\reports\trivy'
)
$ErrorActionPreference = 'Stop'

if (-not $Images -or $Images.Count -eq 0) {
  $Images = docker ps --format '{{.Image}}' | Sort-Object -Unique
}
$stamp = Get-Date -Format 'yyyyMMdd-HHmm'
$dir = Join-Path $ReportRoot $stamp
New-Item -ItemType Directory -Force -Path $dir | Out-Null

docker volume create trivy-cache 2>&1 | Out-Null
$rows = @()
$tarDir = Join-Path $ReportRoot 'tmp'
New-Item -ItemType Directory -Force -Path $tarDir | Out-Null
foreach ($img in $Images) {
  $file = Join-Path $dir (($img -replace '[^A-Za-z0-9._-]', '_') + '.json')
  # ghcr.io pulls hang in this environment (rate limit / auth) and locally built tags are not on any
  # registry, so those are scanned through a tar. Docker Hub / mcr images scan remotely (shared cache).
  $needsTar = $img -like 'ghcr.io/*' -or $img -notmatch '[/:]' -or $img -notmatch '\.[a-z]+/'
  if (-not $needsTar) {
    docker run --rm -v trivy-cache:/root/.cache/trivy $TrivyImage image `
      --timeout 30m --severity HIGH,CRITICAL --quiet --no-progress --format json $img 2>$null | Out-File $file -Encoding utf8
  }
  if ($needsTar -or -not (Test-Path $file) -or (Get-Item $file).Length -lt 10) {
    $tar = Join-Path $tarDir (($img -replace '[^A-Za-z0-9._-]', '_') + '.tar')
    Write-Host "scanning the local image archive: $img"
    docker save $img -o $tar 2>$null
    if ($LASTEXITCODE -eq 0) {
      docker run --rm -v trivy-cache:/root/.cache/trivy -v "${tarDir}:/tars" $TrivyImage image `
        --timeout 30m --severity HIGH,CRITICAL --quiet --no-progress --format json --input "/tars/$(Split-Path $tar -Leaf)" 2>$null |
        Out-File $file -Encoding utf8
    }
    Remove-Item $tar -Force -ErrorAction SilentlyContinue
  }
  if (-not (Test-Path $file) -or (Get-Item $file).Length -lt 10) {
    Write-Host "WARN scan failed: $img" -ForegroundColor Yellow
    continue
  }
  $j = Get-Content $file -Raw | ConvertFrom-Json
  $vulns = @($j.Results | ForEach-Object { $_.Vulnerabilities } | Where-Object { $_ })
  $crit = @($vulns | Where-Object Severity -eq 'CRITICAL')
  $high = @($vulns | Where-Object Severity -eq 'HIGH')
  $critFix = @($crit | Where-Object { $_.FixedVersion })
  $rows += [pscustomobject]@{
    image = $img
    critical = $crit.Count
    critical_fixable = $critFix.Count
    high = $high.Count
  }
  Write-Host ("scanned {0}: critical={1} (fixable {2}) high={3}" -f $img, $crit.Count, $critFix.Count, $high.Count)
}

$rows | Sort-Object @{ Expression = 'critical_fixable'; Descending = $true }, @{ Expression = 'critical'; Descending = $true } |
  Format-Table -AutoSize | Out-String -Width 160 | Write-Host
Write-Host "report: $dir"
$bad = @($rows | Where-Object { $_.critical_fixable -gt 0 })
if ($bad.Count -gt 0) {
  Write-Host ("images with a fixable CRITICAL: " + (($bad.image) -join ', ')) -ForegroundColor Yellow
  exit 1
}
exit 0
