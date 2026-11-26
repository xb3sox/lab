param(
  [ValidateSet('up','down','stop','start','restart','status','logs','pull','audit','list')]
  [string]$Action = 'status',
  [string]$Mode = 'all'   # all | core | work | apps | <tenant> | <service>
)
# One Compose project (`lab`, compose\compose.yaml). A Mode picks the services of one group:
#   core / work = compose\core|work\compose.yaml, apps = every compose\apps\<tenant>, <tenant> = one app,
#   or a single service name. Emergency stop = `lab.ps1 stop apps` then `lab.ps1 stop work`.
$ErrorActionPreference = 'Stop'
$root = 'C:\lab\compose'
$project = 'lab'
$dc = @('compose', '--project-directory', $root)

# Service names declared in one compose file (top-level `services:` keys).
function Get-FileServices([string]$file) {
  $svc = @(); $in = $false
  foreach ($line in Get-Content $file) {
    if ($line -match '^services:\s*$') { $in = $true; continue }
    if ($in -and $line -match '^\S') { $in = $false }
    if ($in -and $line -match '^  ([A-Za-z0-9_-]+):\s*$') { $svc += $Matches[1] }
  }
  return $svc
}

$groups = [ordered]@{
  core = @(Get-FileServices "$root\core\compose.yaml")
  work = @(Get-FileServices "$root\work\compose.yaml")
  apps = @()
}
$tenants = @{}
foreach ($d in Get-ChildItem "$root\apps" -Directory | Where-Object { $_.Name -notlike '_*' -and (Test-Path "$($_.FullName)\compose.yaml") }) {
  $tenants[$d.Name] = @(Get-FileServices "$($d.FullName)\compose.yaml")
  $groups.apps += $tenants[$d.Name]
}
$all = @($groups.Values | ForEach-Object { $_ })

function Resolve-Scope([string]$m) {
  if ($m -eq 'all') { return @() }                       # empty = whole project
  if ($groups.Contains($m)) { return $groups[$m] }
  if ($tenants.ContainsKey($m)) { return $tenants[$m] }
  if ($all -contains $m) { return @($m) }
  throw "no stack '$m' (core | work | apps | <tenant> | <service> | all)"
}
$scope = @(Resolve-Scope $Mode)
$groupOf = @{}
foreach ($g in $groups.Keys) { foreach ($s in $groups[$g]) { $groupOf[$s] = $g } }

if ($Action -eq 'list') {
  foreach ($g in $groups.Keys) { Write-Host ("{0,-5} {1}" -f $g, ($groups[$g] -join ' ')) }
  exit 0
}

if ($Action -eq 'status') {
  docker ps -a --filter "label=com.docker.compose.project=$project" --format '{{.Label "com.docker.compose.service"}}|{{.Names}}|{{.Status}}' |
    ForEach-Object {
      $svc, $n, $s = $_ -split '\|', 3
      if (-not $scope -or $scope -contains $svc) { [pscustomobject]@{ Group = $groupOf[$svc]; Container = $n; Status = $s } }
    } | Sort-Object Group, Container | Format-Table -AutoSize
  $used = docker stats --no-stream --format '{{.Name}}	{{.MemUsage}}	{{.CPUPerc}}' 2>$null
  if ($used) { Write-Host '== resources ==' -ForegroundColor Cyan; $used }
  exit 0
}

if ($Action -eq 'audit') {
  $parked = @()
  $tierPath = Join-Path $PSScriptRoot '..\config\lab-tier.json'
  if (Test-Path $tierPath) { try { $parked = @((Get-Content $tierPath -Raw | ConvertFrom-Json).parked) } catch { } }
  $live = @(docker ps -a --format '{{.Label "com.docker.compose.project"}}|{{.Label "com.docker.compose.service"}}|{{.Names}}|{{.Status}}' |
    ForEach-Object { $p, $svc, $n, $s = $_ -split '\|', 4; [pscustomobject]@{ Project = $p; Service = $svc; Name = $n; Status = $s } })
  $mine = @($live | Where-Object Project -eq $project)
  $bad = 0
  foreach ($g in $groups.Keys) {
    $want = $groups[$g]
    $have = @($mine | Where-Object { $want -contains $_.Service })
    $missing = @($want | Where-Object { @($have.Service) -notcontains $_ -and $parked -notcontains $_ })
    $sick = @($have | Where-Object { $parked -notcontains $_.Service -and $_.Status -match 'unhealthy|Restarting|Exited|Dead' })
    $status = if ($missing.Count -or $sick.Count) { $bad++; 'DRIFT' } else { 'ok' }
    Write-Host ("{0,-6} {1,-5} services={2}/{3}" -f $status, $g, $have.Count, $want.Count)
    foreach ($m in $missing) { Write-Host "        missing service: $m" -ForegroundColor Red }
    foreach ($u in $sick) { Write-Host "        $($u.Name): $($u.Status)" -ForegroundColor Red }
  }
  foreach ($o in @($mine | Where-Object { $all -notcontains $_.Service })) { Write-Host "        orphan container: $($o.Name)" -ForegroundColor Red; $bad++ }
  foreach ($g in @($live | Where-Object { $_.Project -and $_.Project -ne $project } | Group-Object Project)) {
    Write-Host ("EXTERNAL  {0}: {1} container(s) - not managed here" -f $g.Name, $g.Count) -ForegroundColor Yellow
  }
  if ($bad -eq 0) { Write-Host 'audit: no drift' -ForegroundColor Green; exit 0 }
  Write-Host "audit: $bad problem(s)" -ForegroundColor Yellow; exit 1
}

# Preflight (AGENTS.md): lint + compose config before anything that (re)starts containers.
if ($Action -in 'up', 'restart', 'start') {
  & "$PSScriptRoot\lint.ps1" -Quiet
  if ($LASTEXITCODE -ne 0) { throw 'invariant lint failed - not starting (run C:\lab\lab.ps1 lint)' }
  & docker @dc config --quiet
  if ($LASTEXITCODE -ne 0) { throw 'compose config invalid - not starting' }
}

switch ($Action) {
  # --remove-orphans only on a whole-project up, so a scoped up never touches other services.
  'up'      { if ($scope) { & docker @dc up -d @scope } else { & docker @dc up -d --remove-orphans } }
  'down'    { & docker @dc down @scope }
  'stop'    { & docker @dc stop @scope }      # park without removing (unless-stopped keeps it parked)
  'start'   { & docker @dc start @scope }
  'restart' { & docker @dc restart @scope }
  'pull'    { & docker @dc pull @scope }
  'logs'    { & docker @dc logs --tail 60 @scope }
}
if ($LASTEXITCODE -ne 0) { throw "$Action failed" }
