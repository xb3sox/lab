param(
  [ValidateSet('up','down','restart','status','logs','pull')]
  [string]$Action = 'status',
  [ValidateSet('core','work','heavy')]
  [string]$Mode = 'core'
)

$ErrorActionPreference = 'Stop'
$dir = "C:\lab\compose\$Mode"
if (-not (Test-Path $dir)) { throw "no stack at $dir" }

switch ($Action) {
  'up'      {
    & "C:\lab\scripts\lint.ps1" -Quiet
    if ($LASTEXITCODE -ne 0) { throw 'invariant lint failed - not starting (run C:\lab\scripts\lint.ps1)' }
    docker compose --project-directory $dir config --quiet
    if ($LASTEXITCODE -ne 0) { throw 'compose config invalid - not starting' }
    docker compose --project-directory $dir up -d --remove-orphans
  }
  'down'    { docker compose --project-directory $dir down }
  'restart' { docker compose --project-directory $dir restart }
  'pull'    { docker compose --project-directory $dir pull }
  'logs'    { docker compose --project-directory $dir logs --tail 60 }
  'status'  {
    Write-Host "== $Mode ==" -ForegroundColor Cyan
    docker compose --project-directory $dir ps
    $used = (docker stats --no-stream --format '{{.Name}}	{{.MemUsage}}	{{.CPUPerc}}' 2>$null)
    if ($used) { Write-Host "`n== resources ==" -ForegroundColor Cyan; $used }
  }
}
