param(
  [ValidateSet('up','down','restart','status','logs','pull','audit','list')]
  [string]$Action = 'status',
  [string]$Mode = 'all'   # all | core | work | heavy | apps/<name> | <app>
)

$ErrorActionPreference = 'Stop'
$root = 'C:\lab\compose'

function Resolve-Stacks([string]$m) {
  if ($m -eq 'all') {
    return Get-ChildItem $root -Recurse -Filter compose.yaml |
      Where-Object { $_.FullName -notmatch '_template' } |
      ForEach-Object { $_.DirectoryName } | Sort-Object
  }
  foreach ($d in @((Join-Path $root $m), (Join-Path $root "apps\$m"))) {
    if (Test-Path (Join-Path $d 'compose.yaml')) { return @($d) }
  }
  throw "no stack '$m' (core | work | heavy | <app> | apps/<app> | all)"
}

$dirs = @(Resolve-Stacks $Mode)

if ($Action -eq 'status') {
  $proj = @{}
  foreach ($d in $dirs) { $proj[(Split-Path $d -Leaf)] = $d }
  $rows = docker ps -a --format '{{.Label "com.docker.compose.project"}}|{{.Names}}|{{.Status}}' |
    ForEach-Object {
      $p, $n, $s = $_ -split '\|', 3
      if ($Mode -eq 'all' -or $proj.ContainsKey($p)) {
        [pscustomobject]@{ Stack = $p; Container = $n; Status = $s }
      }
    }
  $rows | Sort-Object Stack, Container | Format-Table -AutoSize
  $used = docker stats --no-stream --format '{{.Name}}	{{.MemUsage}}	{{.CPUPerc}}' 2>$null
  if ($used) { Write-Host '== resources ==' -ForegroundColor Cyan; $used }
  exit 0
}

if ($Action -eq 'up') {
  & "$root\..\scripts\lint.ps1" -Quiet
  if ($LASTEXITCODE -ne 0) { throw 'invariant lint failed - not starting (run C:\lab\scripts\lint.ps1)' }
}

if ($Action -eq 'list') {
  # Declared inventory (works with Docker stopped): one dir = one compose project.
  foreach ($d in $dirs) {
    $n = Split-Path $d -Leaf
    $tier = if ($n -in @('core', 'work', 'heavy')) { $n } else { 'app' }
    $svc = @(docker compose --project-directory $d config --services) -join ' '
    Write-Host ("{0,-6} {1,-20} {2}" -f $tier, $n, $svc)
  }
  exit 0
}

if ($Action -eq 'audit') {
  # Structure drift: repo stack dirs vs what Docker actually runs.
  $known = @{}
  foreach ($d in $dirs) { $known[(Split-Path $d -Leaf)] = $d }
  $live = docker ps -a --format '{{.Label "com.docker.compose.project"}}|{{.Label "com.docker.compose.service"}}|{{.Names}}|{{.Status}}' |
    ForEach-Object { $p, $svc, $n, $s = $_ -split '\|', 4; [pscustomobject]@{ Project = $p; Service = $svc; Name = $n; Status = $s } }
  $bad = 0
  foreach ($g in ($live | Where-Object Project | Group-Object Project)) {
    if (-not $known.ContainsKey($g.Name)) {
      Write-Host ("EXTERNAL  {0}: {1} container(s) - not in C:\lab\compose, not managed here" -f $g.Name, $g.Count) -ForegroundColor Yellow
      continue
    }
    $declared = @(docker compose --project-directory $known[$g.Name] config --services)
    $running = @($g.Group.Service)
    $missing = $declared | Where-Object { $running -notcontains $_ }
    $extra = $running | Where-Object { $declared -notcontains $_ }
    $unhealthy = @($g.Group | Where-Object { $_.Status -match 'unhealthy|Restarting|Exited' })
    $tier = if ($g.Name -in @('core', 'work', 'heavy')) { $g.Name } else { 'app' }
    $hc = @(docker inspect --format '{{if .Config.Healthcheck}}x{{end}}' @($g.Group.Name) 2>$null | Where-Object { $_ -eq 'x' }).Count
    $status = if ($missing.Count -or $extra.Count -or $unhealthy.Count) { 'DRIFT' } else { 'ok' }
    if ($status -eq 'DRIFT') { $bad++ }
    Write-Host ("{0,-7} {1,-18} tier={2,-5} services={3}/{4} healthchecks={5}" -f $status, $g.Name, $tier, $running.Count, $declared.Count, $hc)
    foreach ($m in $missing) { Write-Host "        missing service: $m" -ForegroundColor Red }
    foreach ($e in $extra) { Write-Host "        orphan container: $e (compose does not declare it)" -ForegroundColor Red }
    foreach ($u in $unhealthy) { Write-Host "        $($u.Name): $($u.Status)" -ForegroundColor Red }
  }
  foreach ($k in $known.Keys) {
    if ($live.Project -notcontains $k) { Write-Host "DOWN    $k (declared in repo, nothing running)" -ForegroundColor Yellow; $bad++ }
  }
  $loose = @($live | Where-Object { -not $_.Project })
  foreach ($l in $loose) { Write-Host "EXTERNAL  $($l.Name): no compose project label" -ForegroundColor Yellow }
  if ($bad -eq 0) { Write-Host 'audit: no drift' -ForegroundColor Green } else { Write-Host "audit: $bad stack(s) need attention" -ForegroundColor Yellow; exit 1 }
  exit 0
}

foreach ($dir in $dirs) {
  Write-Host "== $(Split-Path $dir -Leaf) ==" -ForegroundColor Cyan
  switch ($Action) {
    'up' {
      docker compose --project-directory $dir config --quiet
      if ($LASTEXITCODE -ne 0) { throw "compose config invalid in $dir - not starting" }
      docker compose --project-directory $dir up -d --remove-orphans
    }
    'down'    { docker compose --project-directory $dir down }
    'restart' { docker compose --project-directory $dir restart }
    'pull'    { docker compose --project-directory $dir pull }
    'logs'    { docker compose --project-directory $dir logs --tail 60 }
  }
  if ($LASTEXITCODE -ne 0) { throw "$Action failed in $dir" }
}
