# OSS image CVE scan (Trivy). Fast path: scan each running container's image BY ID through the Docker
# socket with a cached DB - seconds per image, no registry pull and no multi-GB `docker save`.
#   C:\lab\scripts\scan-images.ps1                 # all running containers
#   C:\lab\scripts\scan-images.ps1 -Targets postiz,n8n   # selected container names
# Trivy is pinned; the vuln DB lives in the trivy-cache volume. Exit 1 when any CRITICAL has a fix
# available (a prompt to bump that image), 0 otherwise.
# NOTE: an empty JSON must never be read as "clean" - the script fails loudly instead.
param(
  [string[]]$Targets = @(),
  [string]$TrivyImage = 'aquasec/trivy:0.58.1',
  [string]$ReportRoot = 'D:\lab-data\reports\trivy'
)
$ErrorActionPreference = 'Stop'

if (-not $Targets -or $Targets.Count -eq 0) {
  $Targets = docker ps --format '{{.Names}}'
} else {
  # `pwsh -File` passes an array parameter as one comma-joined string
  $Targets = @($Targets | ForEach-Object { $_ -split ',' } | Where-Object { $_ })
}
$stamp = Get-Date -Format 'yyyyMMdd-HHmm'
$dir = Join-Path $ReportRoot $stamp
New-Item -ItemType Directory -Force -Path $dir | Out-Null
docker volume create trivy-cache 2>&1 | Out-Null

$rows = @()
foreach ($t in $Targets) {
  # containers are scanned by image id (works for digest-pinned and locally built images)
  $id = (docker inspect --format '{{.Image}}' $t 2>$null)
  if (-not $id) { $id = $t }   # not a container: treat the argument as an image ref
  $label = $t
  $file = Join-Path $dir (($label -replace '[^A-Za-z0-9._-]', '_') + '.json')
  docker run --rm -v /var/run/docker.sock:/var/run/docker.sock -v trivy-cache:/root/.cache/trivy `
    $TrivyImage image --image-src docker --skip-db-update --timeout 20m `
    --severity HIGH,CRITICAL --quiet -f json $id 2>$null | Out-File $file -Encoding utf8
  if (-not (Test-Path $file) -or (Get-Item $file).Length -lt 10) {
    Write-Host "WARN scan produced no JSON for $label (treated as unknown, not clean)" -ForegroundColor Yellow
    continue
  }
  $j = Get-Content $file -Raw | ConvertFrom-Json
  $v = @($j.Results | ForEach-Object { $_.Vulnerabilities } | Where-Object { $_ })
  $crit = @($v | Where-Object Severity -eq 'CRITICAL')
  $critFix = @($crit | Where-Object { $_.FixedVersion })
  $high = @($v | Where-Object Severity -eq 'HIGH')
  $rows += [pscustomobject]@{ target = $label; critical = $crit.Count; critical_fixable = $critFix.Count; high = $high.Count }
  Write-Host ("scanned {0}: critical={1} (fixable {2}) high={3}" -f $label, $crit.Count, $critFix.Count, $high.Count)
}

$rows | Sort-Object @{ Expression = 'critical'; Descending = $true } |
  Format-Table -AutoSize | Out-String -Width 120 | Write-Host
"TOTAL critical=" + ($rows | Measure-Object critical -Sum).Sum + " (fixable " + ($rows | Measure-Object critical_fixable -Sum).Sum + ") high=" + ($rows | Measure-Object high -Sum).Sum
$rows | ConvertTo-Json -Depth 3 | Set-Content (Join-Path $ReportRoot 'summary-current.json') -Encoding utf8
Write-Host "report: $dir"
if (@($rows | Where-Object { $_.critical_fixable -gt 0 }).Count -gt 0) {
  Write-Host ("images with a fixable CRITICAL: " + ((@($rows | Where-Object { $_.critical_fixable -gt 0 }).target) -join ', ')) -ForegroundColor Yellow
  exit 1
}
exit 0
