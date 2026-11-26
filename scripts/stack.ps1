param(
  [ValidateSet('up','down','stop','start','restart','status','logs','pull','audit','list')]
  [string]$Action = 'status',
  [string]$Mode = 'all'   # all | core | work | apps | <tenant-name>
)

$ErrorActionPreference = 'Stop'
$root = 'C:\lab\compose'
$appsDir = Join-Path $root 'apps'

# 3 compose projects: core, work, apps (tenants are included into `apps`).
function Get-Tiers {
  Get-ChildItem $root -Directory |
    Where-Object { Test-Path (Join-Path $_.FullName 'compose.yaml') } |
    ForEach-Object { $_.FullName } | Sort-Object
}
$tiers = @(Get-Tiers)

function Resolve-Stacks([string]$m) {
  if ($m -eq 'all') { return $tiers }
  $tier = Join-Path $root $m
  if (Test-Path (Join-Path $tier 'compose.yaml')) { return @($tier) }
  if ($m -notlike '_*' -and (Test-Path (Join-Path $appsDir "$m\compose.yaml"))) { return @($appsDir) }
  throw "no stack '$m' (core | work | apps | <tenant> | all)"
}

# Tenant mode: a tenant dir under apps/ is a fragment of the `apps` project, so the
# operation is scoped to the services that fragment declares.
function Get-FragmentServices([string]$tenant) {
  $svc = @(); $in = $false
  foreach ($line in Get-Content (Join-Path $appsDir "$tenant\compose.yaml")) {
    if ($line -match '^services:\s*$') { $in = $true; continue }
    if ($in -and $line -match '^\S') { $in = $false }
    if ($in -and $line -match '^  ([A-Za-z0-9_-]+):\s*$') { $svc += $Matches[1] }
  }
  return $svc
}

$dirs = @(Resolve-Stacks $Mode)
$scope = @()
if ($dirs.Count -eq 1 -and $dirs[0] -eq $appsDir -and $Mode -ne 'apps') {
  $scope = @(Get-FragmentServices $Mode)
  if ($scope.Count -eq 0) { throw "no services found in apps\$Mode\compose.yaml" }
  Write-Host "== apps\$Mode ($($scope -join ', ')) ==" -ForegroundColor Cyan
}

if ($Action -eq 'status') {
  $proj = @{}
  foreach ($d in $dirs) { $proj[(Split-Path $d -Leaf)] = $d }
  docker ps -a --format '{{.Label "com.docker.compose.project"}}|{{.Names}}|{{.Status}}' |
    ForEach-Object {
      $p, $n, $s = $_ -split '\|', 3
      if ($Mode -eq 'all' -or $proj.ContainsKey($p)) { [pscustomobject]@{ Stack = $p; Container = $n; Status = $s } }
    } | Sort-Object Stack, Container | Format-Table -AutoSize
  $used = docker stats --no-stream --format '{{.Name}}	{{.MemUsage}}	{{.CPUPerc}}' 2>$null
  if ($used) { Write-Host '== resources ==' -ForegroundColor Cyan; $used }
  exit 0
}

if ($Action -eq 'list') {
  foreach ($d in $dirs) {
    $n = Split-Path $d -Leaf
    $svc = @(docker compose --project-directory $d config --services) -join ' '
    Write-Host ("{0,-6} {1,-52}" -f $n, $svc)
  }
  exit 0
}

# Preflight (AGENTS.md): lint + compose config before anything that (re)starts containers.
if ($Action -in 'up', 'restart', 'start') {
  & "$root\..\scripts\lint.ps1" -Quiet
  if ($LASTEXITCODE -ne 0) { throw 'invariant lint failed - not starting (run C:\lab\scripts\lint.ps1)' }
}

if ($Action -eq 'audit') {
  # Structure drift: repo tiers vs what Docker actually runs.
  $known = @{}
  foreach ($d in $tiers) { $known[(Split-Path $d -Leaf)] = $d }
  $live = docker ps -a --format '{{.Label "com.docker.compose.project"}}|{{.Label "com.docker.compose.service"}}|{{.Names}}|{{.Status}}' |
    ForEach-Object { $p, $svc, $n, $s = $_ -split '\|', 4; [pscustomobject]@{ Project = $p; Service = $svc; Name = $n; Status = $s } }
  $bad = 0
  # Parked services are policy (config/lab-tier.json), not drift. Report them, do not fail on them.
  $parked = @()
  $tierPath = Join-Path $PSScriptRoot '..\config\lab-tier.json'
  if (Test-Path $tierPath) {
    try { $parked = @((Get-Content $tierPath -Raw | ConvertFrom-Json).parked) } catch { }
  }
  foreach ($g in ($live | Where-Object Project | Group-Object Project)) {
    if (-not $known.ContainsKey($g.Name)) {
      Write-Host ("EXTERNAL  {0}: {1} container(s) - not in C:\lab\compose, not managed here" -f $g.Name, $g.Count) -ForegroundColor Yellow
      continue
    }
    $declared = @(docker compose --project-directory $known[$g.Name] config --services)
    $running = @($g.Group.Service)
    $missing = @($declared | Where-Object { $running -notcontains $_ })
    $parkedMissing = @($missing | Where-Object { $parked -contains $_ })
    $missing = @($missing | Where-Object { $parked -notcontains $_ })
    $extra = $running | Where-Object { $declared -notcontains $_ }
    $unhealthy = @($g.Group | Where-Object { $parked -notcontains $_.Service -and $_.Status -match 'unhealthy|Restarting|Exited' })
    $hc = @(docker inspect --format '{{if .Config.Healthcheck}}x{{end}}' @($g.Group.Name) 2>$null | Where-Object { $_ -eq 'x' }).Count
    $status = if ($missing.Count -or $extra.Count -or $unhealthy.Count) { 'DRIFT' } else { 'ok' }
    if ($status -eq 'DRIFT') { $bad++ }
    Write-Host ("{0,-7} {1,-8} services={2}/{3} healthchecks={4}" -f $status, $g.Name, $running.Count, $declared.Count, $hc)
    foreach ($m in $parkedMissing) { Write-Host "        parked (on demand): $m" -ForegroundColor DarkGray }
    foreach ($m in $missing) { Write-Host "        missing service: $m" -ForegroundColor Red }
    foreach ($e in $extra) { Write-Host "        orphan container: $e (project does not declare it)" -ForegroundColor Red }
    foreach ($u in $unhealthy) { Write-Host "        $($u.Name): $($u.Status)" -ForegroundColor Red }
  }
  foreach ($k in $known.Keys) {
    if ($live.Project -notcontains $k) { Write-Host "DOWN    $k (declared in repo, nothing running)" -ForegroundColor Yellow; $bad++ }
  }
  foreach ($l in @($live | Where-Object { -not $_.Project })) { Write-Host "EXTERNAL  $($l.Name): no compose project label" -ForegroundColor Yellow }
  if ($bad -eq 0) { Write-Host 'audit: no drift' -ForegroundColor Green } else { Write-Host "audit: $bad stack(s) need attention" -ForegroundColor Yellow; exit 1 }
  exit 0
}

foreach ($dir in $dirs) {
  if (-not $scope) { Write-Host "== $(Split-Path $dir -Leaf) ==" -ForegroundColor Cyan }
  switch ($Action) {
    'up' {
      docker compose --project-directory $dir config --quiet
      if ($LASTEXITCODE -ne 0) { throw "compose config invalid in $dir - not starting" }
      docker compose --project-directory $dir up -d --remove-orphans @scope
    }
    'down'    { docker compose --project-directory $dir down @scope }
    # stop/start: park a tier without removing containers (restart policy `unless-stopped` keeps a
    # manual stop across daemon restarts, so a parked service stays parked). This is the on-demand
    # primitive; `down` is for tearing down. Emergency stop = `lab.ps1 stop apps` then `lab.ps1 stop work`
    # (core stays up so Caddy, Postgres and the monitors keep running).
    'stop'    { docker compose --project-directory $dir stop @scope }
    'start'   {
      docker compose --project-directory $dir config --quiet
      if ($LASTEXITCODE -ne 0) { throw "compose config invalid in $dir - not starting" }
      docker compose --project-directory $dir start @scope
    }
    'restart' {
      docker compose --project-directory $dir config --quiet
      if ($LASTEXITCODE -ne 0) { throw "compose config invalid in $dir - not restarting" }
      docker compose --project-directory $dir restart @scope
    }
    'pull'    { docker compose --project-directory $dir pull @scope }
    'logs'    { docker compose --project-directory $dir logs --tail 60 @scope }
  }
  if ($LASTEXITCODE -ne 0) { throw "$Action failed in $dir" }
}
