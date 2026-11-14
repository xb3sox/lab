# Invariant lint for the lab platform. Exits non-zero on any violation, so it can gate restarts.
# Checks (see HANDOFF "Invariants"):
#   1. only caddy publishes ports
#   2. every service has cap_drop: [ALL] and no-new-privileges
#   3. no container mounts the Docker socket, nothing is privileged
#   4. every image is pinned (digest or explicit tag, never :latest / untagged)
#   5. every *.lab.internal site in the Caddyfile has a hosts entry, and every hosts name has a site
#   6. no .env / key material is tracked by git
# Run: C:\lab\scripts\lint.ps1   (add -Quiet for one-line output)
[Diagnostics.CodeAnalysis.SuppressMessageAttribute('PSReviewUnusedParameter', 'Quiet',
    Justification = 'read inside the Fail() helper')]
param([switch]$Quiet)
$ErrorActionPreference = 'Stop'
$repo = 'C:\lab'
$problems = New-Object System.Collections.ArrayList
function Fail($msg) { $problems.Add($msg) | Out-Null; if (-not $Quiet) { Write-Host "FAIL $msg" -ForegroundColor Red } }

# ---- compose files -------------------------------------------------------------------------
$composeFiles = Get-ChildItem (Join-Path $repo 'compose') -Recurse -Filter '*.yaml' |
    Where-Object { $_.Name -in @('compose.yaml', 'docker-compose.yaml') -and $_.DirectoryName -notmatch '_template' }
foreach ($f in $composeFiles) {
    $dir = $f.DirectoryName
    $json = docker compose --project-directory $dir config --format json 2>&1
    if ($LASTEXITCODE -ne 0) { Fail "$($f.Name) in $dir does not render: $json"; continue }
    try { $cfg = ($json -join "`n") | ConvertFrom-Json } catch { Fail "$($f.Name): cannot parse rendered JSON"; continue }

    foreach ($name in $cfg.services.PSObject.Properties.Name) {
        $svc = $cfg.services.$name
        $image = [string]$svc.image
        if (-not $image) { continue }
        if ($image -match ':latest$' -or ($image -notmatch '@sha256:' -and $image -notmatch ':[^/]+$')) {
            Fail "$($f.Name):$name image not pinned: $image"
        }
        $caps = @($svc.cap_drop)
        if ($caps -notcontains 'ALL') { Fail "$($f.Name):$name missing cap_drop: [ALL]" }
        if (@($svc.security_opt) -notcontains 'no-new-privileges:true') { Fail "$($f.Name):$name missing no-new-privileges:true" }
        if ($svc.privileged -eq $true) { Fail "$($f.Name):$name is privileged" }
        foreach ($v in @($svc.volumes)) {
            if ($v -and ([string]$v.source) -match 'docker\.sock') { Fail "$($f.Name):$name mounts the Docker socket" }
        }
        $published = @($svc.ports) | Where-Object { $_ }
        if ($published.Count -gt 0 -and $name -ne 'caddy') {
            Fail "$($f.Name):$name publishes ports ($($published -join ',')) - only caddy may"
        }
    }
}

# ---- Caddyfile <-> hosts entries -----------------------------------------------------------
# Site blocks can live in the Caddyfile or any imported *.caddyfile in the same directory
# (comfy/llm are imported from auth.caddyfile, which is gitignored because it holds hashes).
$caddyDir = Join-Path $repo 'config\caddy'
$caddySites = @()
Get-ChildItem $caddyDir -File | Where-Object { $_.Name -eq 'Caddyfile' -or $_.Extension -eq '.caddyfile' } | ForEach-Object {
    foreach ($line in (Get-Content $_.FullName)) {
        if ($line -match '^([A-Za-z0-9*._-]+)\s*\{\s*$') {
            $name = $Matches[1]
            if ($name -eq 'lab.internal' -or $name -like '*.lab.internal') { $caddySites += $name }
        }
    }
}
$hostsAdmin = Get-Content (Join-Path $repo 'scripts\hosts-admin.ps1') -Raw
$hostsNames = @([regex]::Matches($hostsAdmin, "'([A-Za-z0-9*._-]+\.lab\.internal|\blab\.internal)'") | ForEach-Object { $_.Groups[1].Value })
foreach ($s in $caddySites) {
    if ($hostsNames -notcontains $s) { Fail "Caddyfile has $s but hosts-admin.ps1 does not list it" }
}
foreach ($h in $hostsNames) {
    if ($caddySites -notcontains $h) { Fail "hosts-admin.ps1 lists $h but the Caddyfile has no site block" }
}

# ---- secrets not tracked -------------------------------------------------------------------
$tracked = & git -C $repo ls-files
foreach ($t in $tracked) {
    if ($t -match '(^|/)\.env($|\.)' -and $t -notmatch '\.example$') { Fail "tracked secret file: $t" }
    if ($t -match 'garage\.toml$' -or $t -match 'auth\.caddyfile$') { Fail "tracked secret file: $t" }
}

# ---- report --------------------------------------------------------------------------------
if ($problems.Count -eq 0) {
    Write-Host "lint: clean ($($composeFiles.Count) compose files, $($caddySites.Count) Caddy sites)" -ForegroundColor Green
    exit 0
}
Write-Host "lint: $($problems.Count) problem(s)" -ForegroundColor Red
$problems | ForEach-Object { Write-Host "  - $_" }
exit 1
