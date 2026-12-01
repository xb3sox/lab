# Invariant lint for the lab platform. Exits non-zero on any violation, so it can gate restarts.
# Checks (see AGENTS.md "Hard rules" + docs/RUNBOOK.md "Routing"/"Networks"):
#   1. only caddy publishes ports
#   2. every service has cap_drop: [ALL] and no-new-privileges
#   3. no container mounts the Docker socket, nothing is privileged
#   4. every image is pinned (digest or explicit tag, never :latest / untagged)
#   5. every *.lab.internal site in the Caddyfile has a hosts entry, and every hosts name has a site
#   6. no .env / key material is tracked by git
#   7. cap_add only the proven capabilities listed in $capAllow
#   8. browserless only on core_render, core_data internal, and only
#      content-factory may bridge core_render and core_data
#   9. every image carries @sha256 (locally built images have no registry digest and are exempt)
# Run: C:\lab\scripts\lint.ps1   (add -Quiet for one-line output)
[Diagnostics.CodeAnalysis.SuppressMessageAttribute('PSReviewUnusedParameter', 'Quiet',
    Justification = 'read inside the Fail() helper')]
param([switch]$Quiet)
$ErrorActionPreference = 'Stop'
$repo = 'C:\lab'
$problems = New-Object System.Collections.ArrayList
function Fail($msg) { $problems.Add($msg) | Out-Null; if (-not $Quiet) { Write-Host "FAIL $msg" -ForegroundColor Red } }

# ---- compose files -------------------------------------------------------------------------
# Proven capabilities, keyed <service>. Built from what the running stacks need:
# caddy binds low ports; postgres/redis chown+setuid their dirs; kuma does too.
$capAllow = @{
    'caddy'       = @('NET_BIND_SERVICE')
    'postgres'    = @('CHOWN', 'DAC_OVERRIDE', 'FOWNER', 'SETGID', 'SETUID')
    'redis'       = @('CHOWN', 'DAC_OVERRIDE', 'FOWNER', 'SETGID', 'SETUID')
    'postiz'      = @('CHOWN', 'DAC_OVERRIDE', 'FOWNER', 'SETGID', 'SETUID')
    'uptime-kuma' = @('CHOWN', 'SETGID', 'SETUID')
}
# Network isolation: these services may sit on exactly one network.
$singleNet = @{ browserless = 'core_render' }
# content-factory is the designed bridge: it talks to postgres (core_data) and browserless (core_render).
# Nothing else may be on both - that is what keeps a rendered page from reaching the DB network.
$renderBridge = @('content-factory')
# One project: compose\compose.yaml includes every service file, so rendering it checks them all.
# Every compose.yaml under compose\ (except _template) must be included, or it would never run.
$rootCompose = Join-Path $repo 'compose\compose.yaml'
$rootText = Get-Content $rootCompose -Raw
$fragments = Get-ChildItem (Join-Path $repo 'compose') -Recurse -Filter 'compose.yaml' |
    Where-Object { $_.FullName -ne $rootCompose -and $_.DirectoryName -notmatch '_template' }
foreach ($fr in $fragments) {
    $rel = $fr.FullName.Substring((Join-Path $repo 'compose').Length + 1).Replace('\', '/')
    if ($rootText -notmatch [regex]::Escape("- $rel")) { Fail "compose\compose.yaml does not include $rel" }
    if ((Get-Content $fr.FullName -Raw) -match '(?m)^name:') { Fail "$rel declares name: (renames the project and its volumes)" }
}
$composeFiles = @(Get-Item $rootCompose)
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
        # Locally built images (build: present) have no registry digest to pin to.
        if ($image -and $image -notmatch '@sha256:' -and -not $svc.build) {
            Fail "$($f.Name):$name image not digest-pinned: $image"
        }
        $caps = @($svc.cap_drop)
        if ($caps -notcontains 'ALL') { Fail "$($f.Name):$name missing cap_drop: [ALL]" }
        $allowedCaps = @($capAllow[$name])
        foreach ($cap in @($svc.cap_add)) {
            if ($cap -and $allowedCaps -notcontains $cap) { Fail "$($f.Name):$name cap_add not allowlisted: $cap" }
        }
        $netNames = @($svc.networks.PSObject.Properties.Name | ForEach-Object { [string]$cfg.networks.$_.name })
        if ($singleNet.ContainsKey($name) -and ($netNames -join ',') -ne $singleNet[$name]) {
            Fail "$($f.Name):$name must be on $($singleNet[$name]) only (on: $($netNames -join ','))"
        }
        if ($netNames -contains 'core_render' -and $netNames -contains 'core_data' -and $renderBridge -notcontains $name) {
            Fail "$($f.Name):$name joins core_render and core_data"
        }
        if (@($svc.security_opt) -notcontains 'no-new-privileges:true') { Fail "$($f.Name):$name missing no-new-privileges:true" }
        if ($svc.privileged -eq $true) { Fail "$($f.Name):$name is privileged" }
        foreach ($v in @($svc.volumes)) {
            if ($v -and ([string]$v.source) -match 'docker\.sock') { Fail "$($f.Name):$name mounts the Docker socket" }
        }
        $published = @($svc.ports) | Where-Object { $_ }
        # One documented exception (AGENTS.md -> Hard rules): ollama on loopback 11434 only, for the
        # SWAY browser extension. Any other host_ip or port on ollama still fails.
        if ($name -eq 'ollama') {
            $published = @($published | Where-Object { -not ([string]$_.host_ip -eq '127.0.0.1' -and [string]$_.published -eq '11434' -and [string]$_.target -eq '11434') })
        }
        if ($published.Count -gt 0 -and $name -ne 'caddy') {
            Fail "$($f.Name):$name publishes ports ($($published -join ',')) - only caddy may"
        }
    }
    foreach ($net in $cfg.networks.PSObject.Properties) {
        $def = $net.Value
        if ([string]$def.name -eq 'core_data' -and $def.external -ne $true -and $def.internal -ne $true) {
            Fail "$($f.Name): core_data is not declared internal: true"
        }
    }
}

# ---- Caddyfile <-> hosts entries -----------------------------------------------------------
# Site blocks can live in the Caddyfile or any imported *.caddyfile in the same directory
# (llm is imported from auth.caddyfile, which is gitignored because it holds hashes).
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
$hostsAdmin = Get-Content (Join-Path $repo 'scripts\admin\hosts-admin.ps1') -Raw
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
    Write-Host "lint: clean (1 project, $($fragments.Count) compose files, $($caddySites.Count) Caddy sites)" -ForegroundColor Green
    exit 0
}
Write-Host "lint: $($problems.Count) problem(s)" -ForegroundColor Red
$problems | ForEach-Object { Write-Host "  - $_" }
exit 1
