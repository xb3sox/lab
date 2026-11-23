# One-command change gate for the lab platform. Read-only by design: no restarts, no image pulls, no
# workflow imports, no writes to services, and no secret is ever printed. Every step prints PASS/FAIL
# (SKIP for the live half under -SkipLive) and the exit code is 1 if any step failed, so it can gate a
# commit or a push.
# Steps (see docs/OPERATIONS.md "Change gate"):
#   a. scripts/lint.ps1 exits 0 (compiled invariants)
#   b. every compose project renders: core, work, heavy, apps (tenants are included)
#   c. at least 18 containers and none unhealthy
#   d. n8n drift, read-only SQL: 3 active workflows and error routing points at error-handler
#   e. 13 live vhosts answer through Caddy (all Caddy sites, open-webui included)
#   f. content-factory auth: /rag/stats needs x-api-key, and ?token= stays refused
#   g. RAG similarity floor: an unrelated query returns no hits
#   h. newest pg dump is fresh (< 26 h) and non-empty (> 1 KB)
# Run: pwsh -File C:\lab\scripts\selftest.ps1            (full gate)
#      pwsh -File C:\lab\scripts\selftest.ps1 -SkipLive  (offline half: what .githooks/pre-push runs)
param([switch]$SkipLive)
$ErrorActionPreference = 'Stop'
$repo = 'C:\lab'
$failed = 0
$watch = [Diagnostics.Stopwatch]::StartNew()

# A step body returns $null on success, or a short reason string on failure. Anything a body prints
# would be captured as the reason, so body commands must pipe to Out-Null or be assigned.
function Step([string]$name, [scriptblock]$body) {
    $why = $null
    try { $why = & $body } catch { $why = $_.Exception.Message }
    if ($why) { $script:failed++; Write-Host "FAIL $name - $why" -ForegroundColor Red }
    else { Write-Host "PASS $name" -ForegroundColor Green }
}
function Skip([string]$name) { Write-Host "SKIP $name (-SkipLive)" -ForegroundColor DarkGray }

# curl through Caddy: every vhost resolves to loopback and certs are internal, so -k + --resolve.
# Only the status code is requested; bodies and headers are never echoed.
function HttpCode([string]$vhost, [string]$path, [string[]]$headers) {
    $a = @('-sk', '-o', 'NUL', '-w', '%{http_code}', '--max-time', '20', '--resolve', "${vhost}:443:127.0.0.1")
    foreach ($h in $headers) { if ($h) { $a += @('-H', $h) } }
    $a += "https://$vhost$path"
    return [string](& curl.exe @a 2>$null | Select-Object -First 1)
}

# One probe, retried once: a live container rebuild can drop a single request, and a transient blip
# must not fail the gate. The reported label drops any query string so a token can never be printed.
function Probe([string]$vhost, [string]$path, [string[]]$headers, [string]$want) {
    $code = ''
    for ($try = 1; $try -le 2; $try++) {
        $code = HttpCode $vhost $path $headers
        if ($code -eq $want) { return $null }
        if ($try -lt 2) { Start-Sleep -Milliseconds 2000 }
    }
    $label = $path -split '\?' | Select-Object -First 1
    return "$vhost$label=$code (want $want)"
}

# API_TOKEN from the untracked env file; used in request headers only, never written to output.
function ApiToken {
    $f = Join-Path $repo 'compose\apps\content-factory\.env'
    if (-not (Test-Path $f)) { return $null }
    $line = Get-Content $f | Where-Object { $_ -match '^\s*API_TOKEN\s*=' } | Select-Object -First 1
    if (-not $line) { return $null }
    return ($line -replace '^\s*API_TOKEN\s*=', '').Trim().Trim('"').Trim("'")
}

# ---- a. compiled invariants -----------------------------------------------------------------
Step 'lint (compiled invariants)' {
    $out = & pwsh -NoProfile -File (Join-Path $repo 'scripts\lint.ps1') 2>&1
    if ($LASTEXITCODE -ne 0) { return "lint.ps1 exit ${LASTEXITCODE}: $(@($out) -join ' | ')" }
    return $null
}

# ---- b. every stack renders ----------------------------------------------------------------
Step 'compose render (4 projects)' {
    $bad = @()
    foreach ($d in @('core', 'work', 'heavy', 'apps')) {
        docker compose --project-directory (Join-Path $repo "compose\$d") config --quiet 2>&1 | Out-Null
        if ($LASTEXITCODE -ne 0) { $bad += $d }
    }
    if ($bad) { return "config failed: $($bad -join ', ')" }
    return $null
}

# ---- c. container count and health ---------------------------------------------------------
# Parked services are declared in config/lab-tier.json (on-demand policy). A parked service is not
# an outage; it lowers the expected floor and flips its vhost expectation to 502 below.
$parked = @()
$tierPath = Join-Path $PSScriptRoot '..\config\lab-tier.json'
if (Test-Path $tierPath) {
    try {
        $tier = Get-Content $tierPath -Raw | ConvertFrom-Json
        $parked = @($tier.parked)
    } catch { throw "config/lab-tier.json is not valid JSON: $($_.Exception.Message)" }
}
$minContainers = 21 - $parked.Count   # 21 lab services (postiz+temporal removed 2026-11-23) declared across the 4 projects
Step 'containers / none unhealthy' {
    $labRunning = @(docker ps --format '{{.Label "com.docker.compose.project"}}' |
        Where-Object { $_ -in @('core', 'work', 'heavy', 'apps') })
    $unhealthy = @(docker ps --filter 'health=unhealthy' -q)
    if ($labRunning.Count -lt $minContainers) { return "expected at least $minContainers lab containers ($($parked.Count) parked), found $($labRunning.Count)" }
    $running = @(docker ps --format '{{.Names}}')
    foreach ($p in $parked) {
        if ($running -contains $p) { return "parked service '$p' is running - start it deliberately or drop it from config/lab-tier.json" }
    }
    if ($unhealthy.Count) { return "unhealthy: $($unhealthy -join ',')" }
    return $null
}

# ---- d. n8n drift, read-only ---------------------------------------------------------------
# SQL only: n8n-sync.ps1 imports and restarts n8n, so the gate must never call it. error-handler is
# the reporting target, so it has no settings.errorWorkflow of its own (it cannot report its own
# failure); rag-daily and verify-live must point at its id.
Step 'n8n drift (3 active, error routing)' {
    $sql = "select name || '|' || coalesce(settings->>'errorWorkflow','') || '|' || id from workflow_entity where active = true order by name"
    $lines = @(docker exec postgres psql -U n8n -d n8n -tAc $sql 2>&1 | Where-Object { $_ -match '\|' })
    if ($lines.Count -ne 3) { return "expected 3 active workflows, found $($lines.Count)" }
    $rows = @{}
    foreach ($line in $lines) {
        $p = $line -split '\|'
        if ($p.Count -lt 3) { return "cannot parse row: $line" }
        $rows[$p[0]] = @{ Error = $p[1]; Id = $p[2] }
    }
    foreach ($w in @('error-handler', 'rag-daily', 'verify-live')) {
        if (-not $rows.ContainsKey($w)) { return "missing active workflow: $w" }
    }
    $handler = $rows['error-handler'].Id
    foreach ($w in @('rag-daily', 'verify-live')) {
        if (-not $rows[$w].Error) { return "$w has no settings.errorWorkflow" }
        if ($rows[$w].Error -ne $handler) { return "$w errorWorkflow is not the error-handler id" }
    }
    return $null
}

# ---- e/f. live probes ----------------------------------------------------------------------
$vhosts = [ordered]@{
    'lab.internal'     = 200
    'kuma.lab.internal'    = 302
    'vault.lab.internal'   = 200
    'n8n.lab.internal'     = 401   # Caddy basic_auth; /webhook/* is exempt by contract
    'factory.lab.internal' = 401
    'llm.lab.internal'     = 401
    'comfy.lab.internal'   = 401
    'twenty.lab.internal'  = 200
    'search.lab.internal'  = 200
    'stats.lab.internal'   = 200
    'watch.lab.internal'   = 401   # Caddy basic_auth (changedetection has no app-level auth)
    'chat.lab.internal'    = 200
}
# Parked vhosts answer 502 through Caddy (declared in config/lab-tier.json), not their app code.
if ($tier -and $tier.vhosts) {
    foreach ($p in $tier.vhosts.PSObject.Properties) {
        if ($vhosts.Contains($p.Name)) { $vhosts[$p.Name] = [int]$p.Value }
    }
}
if ($SkipLive) {
    Skip 'live vhosts (13)'
    Skip 'content-factory auth'
    Skip 'RAG similarity floor'
} else {
    Step 'live vhosts (13)' {
        $bad = @()
        foreach ($h in $vhosts.Keys) {
            $why = Probe $h '/' @() ([string]$vhosts[$h])
            if ($why) { $bad += $why }
        }
        if ($bad) { return ($bad -join '; ') }
        return $null
    }

    Step 'content-factory auth' {
        $tok = ApiToken
        if (-not $tok) { return 'API_TOKEN not set in compose/apps/content-factory/.env' }
        $bad = @()
        $why = Probe 'factory.lab.internal' '/rag/stats' @() '401'
        if ($why) { $bad += $why }
        $why = Probe 'factory.lab.internal' '/rag/stats' @("x-api-key: $tok") '200'
        if ($why) { $bad += $why }
        # The query-string token was removed in the 2026-11-14 hardening; it must stay
        # refused. Use a decoy: passing the live token in a URL writes it to the access log.
        $why = Probe 'factory.lab.internal' '/rag/stats?token=selftest-decoy-not-a-token' @() '401'
        if ($why) { $bad += $why }
        if ($bad) { return ($bad -join '; ') }
        return $null
    }

    Step 'RAG similarity floor (no hits)' {
        $tok = ApiToken
        if (-not $tok) { return 'API_TOKEN not set in compose/apps/content-factory/.env' }
        $body = '{"query":"zebra quantum chromodynamics lagrangian"}'
        $resp = ''
        for ($try = 1; $try -le 2; $try++) {
            $resp = (@(& curl.exe -sk --max-time 60 --resolve 'factory.lab.internal:443:127.0.0.1' `
                        -H "x-api-key: $tok" -H 'content-type: application/json' -X POST -d $body `
                        'https://factory.lab.internal/search' 2>$null) -join ' ')
            if ($resp -match '"hits"\s*:\s*\[\s*\]') { return $null }
            if ($try -lt 2) { Start-Sleep -Milliseconds 2000 }
        }
        $trunc = $resp.Substring(0, [math]::Min(120, $resp.Length))
        return "expected no hits, got: $trunc"
    }
}

# ---- h. backup freshness -------------------------------------------------------------------
Step 'backup freshness (<26h, >1KB)' {
    $f = Get-ChildItem 'D:\lab-data\backups\staging\pg-*.sql.gz' -ErrorAction SilentlyContinue |
        Sort-Object LastWriteTime -Descending | Select-Object -First 1
    if (-not $f) { return 'no pg-*.sql.gz dump found' }
    $age = (Get-Date) - $f.LastWriteTime
    if ($age.TotalHours -ge 26) { return "$($f.Name) is $([math]::Round($age.TotalHours, 1))h old" }
    if ($f.Length -le 1KB) { return "$($f.Name) is only $($f.Length) bytes" }
    return $null
}

# ---- report --------------------------------------------------------------------------------
$elapsed = [math]::Round($watch.Elapsed.TotalSeconds, 1)
if ($failed) {
    Write-Host "selftest: $failed step(s) FAILED (${elapsed}s)" -ForegroundColor Red
    exit 1
}
Write-Host "selftest: all steps PASS (${elapsed}s)" -ForegroundColor Green
exit 0

