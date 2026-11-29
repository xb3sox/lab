# One-command system selftest for the CreatorOS lab. Run it from the host:
#
#     pwsh -File C:\lab\scripts\system-selftest.ps1
#
# Eight checks, one PASS/FAIL line each, and the script stops at the first failure with exit code 1
# plus a final summary. It is safe to run repeatedly: every check is read-only except the CreatorOS
# E2E, which creates and then deletes its own rows and files. No secret is ever printed - the API
# token is read inside the content-factory container and only provider ids / configured booleans
# leave it.
#
#   1. containers: content-factory and tts Up (healthy)
#   2. pwsh -File scripts\lint.ps1                    -> "lint: clean"
#   3. pwsh -File scripts\selftest.ps1                -> "selftest: all steps PASS"
#   4. CreatorOS E2E (creator-selftest.py piped into content-factory) -> "CREATOROS SELFTEST PASSED"
#   5. provider registry from inside content-factory -> kokoro + caption configured;
#      stock/paid lanes may be unconfigured and are reported as INFO, never FAIL
#   6. schema spot-check: exactly 11 CreatorOS tables in the public schema of database factory
#   7. newest D:\lab-data\backups\staging\pg-*.sql.gz is < 26 h old and > 1 KB
#   8. report chain: a report job row is queued or done; print the next scheduled run
#
# Options:
#   -SkipLabGate   skip checks 2-3 (lint + change gate) while iterating
#   -Verbose       echo every external command before it runs
#   -ContainerPrefix  target prefixed content-factory, tts and postgres containers for an isolated rehearsal
#                     Host lint, change gate and backup checks still inspect the lab host.
#                     Use disposable media storage and a private test network for the prefixed containers.
#
# Run: pwsh -File C:\lab\scripts\system-selftest.ps1 [-SkipLabGate] [-Verbose]

param(
    [switch]$SkipLabGate,
    [switch]$Verbose,
    [string]$ContainerPrefix = ''
)

$ErrorActionPreference = 'Stop'
# A native command's non-zero exit stays a return code (checked through $LASTEXITCODE), never a throw.
if (Get-Variable -Name PSNativeCommandUseErrorActionPreference -ErrorAction SilentlyContinue) {
    $PSNativeCommandUseErrorActionPreference = $false
}
$repo = Split-Path -Parent $PSScriptRoot
$factory = "${ContainerPrefix}content-factory"
$tts = "${ContainerPrefix}tts"
$postgres = "${ContainerPrefix}postgres"
$watch = [Diagnostics.Stopwatch]::StartNew()
$script:total = 8
$script:checkNo = 0
$script:passed = 0
$script:skipped = 0
$script:lastDetail = ''
$script:echo = [bool]$Verbose
$ansi = [regex]([string][char]27 + '\[[0-9;]*m')

function Info([string]$Message) { Write-Host "INFO $Message" -ForegroundColor DarkCyan }

# Collapses captured command output to one short line for a FAIL reason (strips ANSI colour codes).
function Shorten([string]$Text, [int]$Max = 400) {
    $clean = $ansi.Replace($Text, '')
    $tail = @(($clean -split "`r?`n") | Where-Object { $_ -ne '' } | Select-Object -Last 6) -join ' | '
    if ($tail.Length -gt $Max) { return $tail.Substring(0, $Max) + '...' }
    return $tail
}

# Every external command goes through here: echoes it under -Verbose, captures stdout+stderr and the
# real $LASTEXITCODE together, so no check can silently ignore a non-zero return code.
function Invoke-Native([string]$Label, [scriptblock]$Body) {
    if ($script:echo) { Write-Host "  > $Label" -ForegroundColor DarkGray }
    $lines = @(& $Body 2>&1)
    $code = $LASTEXITCODE
    if ($null -eq $code) { $code = 0 }
    return [pscustomobject]@{ Code = [int]$code; Lines = $lines; Text = ($lines -join "`n") }
}

function Fail-Check([string]$Name, [string]$Reason) {
    Write-Host ("FAIL {0} - {1}" -f $Name, $Reason) -ForegroundColor Red
    $elapsed = [math]::Round($watch.Elapsed.TotalSeconds, 1)
    Write-Host ("system-selftest: FAILED at check {0}/{1} after {2}s ({3} passed, {4} skipped)" -f `
            $script:checkNo, $script:total, $elapsed, $script:passed, $script:skipped) -ForegroundColor Red
    exit 1
}

# A check body returns $null on success (and may set $script:lastDetail for the PASS line) or a short
# reason string on failure; the first failure stops the run with exit code 1.
function Check([string]$Name, [scriptblock]$Body) {
    $script:checkNo++
    $script:lastDetail = ''
    $reason = $null
    try { $reason = & $Body } catch { $reason = $_.Exception.Message }
    if ($null -ne $reason -and "$reason".Length -gt 0) { Fail-Check $Name ([string]$reason) }
    $script:passed++
    $suffix = ''
    if ($script:lastDetail) { $suffix = " ($($script:lastDetail))" }
    Write-Host ("PASS {0}{1}" -f $Name, $suffix) -ForegroundColor Green
}

function Skip([string]$Name) {
    $script:checkNo++
    $script:skipped++
    Write-Host ("SKIP {0} (-SkipLabGate)" -f $Name) -ForegroundColor DarkGray
}

# ---- 1. containers -------------------------------------------------------------------------
Check 'containers: content-factory + tts healthy' {
    $r = Invoke-Native "docker ps --format '{{.Names}}|{{.Status}}'" {
        docker ps --format '{{.Names}}|{{.Status}}'
    }
    if ($r.Code -ne 0) { return "docker ps exited $($r.Code): $(Shorten $r.Text)" }
    $status = @{}
    foreach ($line in $r.Lines) {
        $p = ([string]$line) -split '\|', 2
        if ($p.Count -eq 2) { $status[$p[0]] = $p[1] }
    }
    $bad = @()
    foreach ($name in @($factory, $tts)) {
        if (-not $status.ContainsKey($name)) { $bad += "$name not running"; continue }
        $state = [string]$status[$name]
        if ($state -notmatch '^Up ') { $bad += "$name $state"; continue }
        if ($state -notmatch '\(healthy\)') { $bad += "$name not healthy ($state)" }
    }
    if ($bad) { return ($bad -join '; ') }
    $script:lastDetail = "$factory healthy, $tts healthy"
    return $null
}

# ---- 2. lint -------------------------------------------------------------------------------
if ($SkipLabGate) {
    Skip 'lint (scripts/lint.ps1 -> "lint: clean")'
} else {
    Check 'lint (scripts/lint.ps1 -> "lint: clean")' {
        $r = Invoke-Native 'pwsh -NoProfile -File C:\lab\scripts\lint.ps1' {
            pwsh -NoProfile -File (Join-Path $repo 'scripts\lint.ps1')
        }
        if ($r.Code -ne 0) { return "lint.ps1 exited $($r.Code): $(Shorten $r.Text)" }
        $line = @(($r.Text -split "`r?`n") | Where-Object { $_ -match 'lint: clean' }) | Select-Object -First 1
        if (-not $line) { return "output has no 'lint: clean': $(Shorten $r.Text)" }
        $script:lastDetail = $ansi.Replace([string]$line, '').Trim()
        return $null
    }
}

# ---- 3. change gate ------------------------------------------------------------------------
if ($SkipLabGate) {
    Skip 'change gate (scripts/selftest.ps1 -> "selftest: all steps PASS")'
} else {
    Check 'change gate (scripts/selftest.ps1 -> "selftest: all steps PASS")' {
        $r = Invoke-Native 'pwsh -NoProfile -File C:\lab\scripts\selftest.ps1' {
            pwsh -NoProfile -File (Join-Path $repo 'scripts\selftest.ps1')
        }
        if ($r.Code -ne 0) { return "selftest.ps1 exited $($r.Code): $(Shorten $r.Text)" }
        $line = @(($r.Text -split "`r?`n") | Where-Object { $_ -match 'selftest: all steps PASS' }) | Select-Object -First 1
        if (-not $line) { return "output has no 'selftest: all steps PASS': $(Shorten $r.Text)" }
        $script:lastDetail = $ansi.Replace([string]$line, '').Trim()
        return $null
    }
}

# ---- 4. CreatorOS E2E ----------------------------------------------------------------------
Check 'CreatorOS E2E (creator-selftest.py -> "CREATOROS SELFTEST PASSED")' {
    if ($ContainerPrefix) {
        $verifyDb = @'
import os
import sys
from psycopg.conninfo import conninfo_to_dict
from db import dsn

options = conninfo_to_dict(dsn())
sys.exit(options.get("host") != sys.argv[1] or
         bool(options.get("hostaddr") or os.getenv("PGHOSTADDR") or
              options.get("service") or os.getenv("PGSERVICE")))
'@
        $target = Invoke-Native "check $factory uses $postgres" {
            $verifyDb | docker exec -i $factory python - $postgres
        }
        if ($target.Code -ne 0) { return "$factory must use the prefixed Postgres hostname $postgres" }
    }
    $e2e = Join-Path $repo 'scripts\creator-selftest.py'
    if (-not (Test-Path -LiteralPath $e2e)) { return "missing $e2e" }
    $payload = Get-Content -LiteralPath $e2e -Raw
    $r = Invoke-Native "docker exec -i $factory python - < scripts\creator-selftest.py" {
        $payload | docker exec -i $factory python -
    }
    if ($r.Code -ne 0) { return "E2E exited $($r.Code): $(Shorten $r.Text)" }
    if ($r.Text -notmatch 'CREATOROS SELFTEST PASSED') {
        return "output has no 'CREATOROS SELFTEST PASSED': $(Shorten $r.Text)"
    }
    $n = @($r.Lines | Where-Object { [string]$_ -match '^PASS ' }).Count
    $script:lastDetail = "$n E2E checks PASS"
    return $null
}

# ---- 5. provider registry ------------------------------------------------------------------
Check 'provider registry (kokoro, caption configured)' {
    # The token never leaves the container: the probe reads API_TOKEN from the container env itself
    # and only provider ids + configured booleans are printed.
    $probe = @'
import json, os, urllib.request
token = os.environ.get("API_TOKEN", "")
if not token:
    raise SystemExit("API_TOKEN is not set inside content-factory")
req = urllib.request.Request("http://localhost:8000/creator/providers", headers={"x-api-key": token})
with urllib.request.urlopen(req, timeout=30) as resp:
    data = json.loads(resp.read().decode())
payload = {
    "providers": {p.get("id"): bool(p.get("configured")) for p in data.get("providers", [])},
    "stock": {k: bool(v.get("configured")) for k, v in (data.get("stock") or {}).items()},
    "caption": bool((data.get("caption") or {}).get("configured")),
    "music": bool((data.get("music") or {}).get("configured")),
}
print(json.dumps(payload, sort_keys=True))
'@
    $r = Invoke-Native "docker exec -i $factory python - < provider-registry probe (token read inside the container)" {
        $probe | docker exec -i $factory python -
    }
    if ($r.Code -ne 0) { return "providers probe exited $($r.Code): $(Shorten $r.Text)" }
    $json = @($r.Lines | Where-Object { ([string]$_).TrimStart().StartsWith('{') }) | Select-Object -Last 1
    if (-not $json) { return "no JSON from the providers probe: $(Shorten $r.Text)" }
    $data = $json | ConvertFrom-Json
    $names = @($data.providers.PSObject.Properties.Name)
    $bad = @()
    foreach ($id in @('kokoro')) {
        if ($names -notcontains $id) { $bad += "$id missing from the registry" }
        elseif (-not [bool]$data.providers.$id) { $bad += "$id unconfigured" }
    }
    if (-not [bool]$data.caption) { $bad += 'caption unconfigured' }
    $pairs = @($data.providers.PSObject.Properties | ForEach-Object {
            "{0}={1}" -f $_.Name, $(if ($_.Value) { 'configured' } else { 'unconfigured' })
        })
    Info ("providers: " + ($pairs -join ' '))
    if ($data.stock) {
        $stockPairs = @($data.stock.PSObject.Properties | ForEach-Object {
                "{0}={1}" -f $_.Name, $(if ($_.Value) { 'configured' } else { 'unconfigured' })
            })
        Info ("stock lanes (INFO only, may stay unconfigured): " + ($stockPairs -join ' '))
    }
    Info ("caption configured: {0}; music backend configured: {1}" -f [bool]$data.caption, [bool]$data.music)
    if ($bad) { return ($bad -join '; ') }
    $script:lastDetail = 'kokoro, caption configured'
    return $null
}

# ---- 6. schema spot-check ------------------------------------------------------------------
Check 'schema (exactly 11 CreatorOS tables in factory.public)' {
    $sql = "select count(*) from pg_tables where schemaname='public' and tablename in (" +
        "'workspace','content_version','approval','publication','jobs','usage_entry','learning_note'," +
        "'outbox','deletion_request','signal','commercial_event')"
    $r = Invoke-Native "docker exec $postgres psql -U postgres -d factory -tAc <CreatorOS table count>" {
        docker exec $postgres psql -U postgres -d factory -tAc $sql
    }
    if ($r.Code -ne 0) { return "psql exited $($r.Code): $(Shorten $r.Text)" }
    $count = (($r.Lines | Where-Object { ([string]$_).Trim() -ne '' }) -join '').Trim()
    if ($count -ne '11') { return "expected 11 CreatorOS tables, got '$count'" }
    $script:lastDetail = '11/11 tables present'
    return $null
}

# ---- 7. backup freshness -------------------------------------------------------------------
Check 'backup freshness (newest pg-*.sql.gz < 26 h and > 1 KB)' {
    $newest = Get-ChildItem -Path 'D:\lab-data\backups\staging\pg-*.sql.gz' -File -ErrorAction SilentlyContinue |
        Sort-Object LastWriteTime -Descending | Select-Object -First 1
    if (-not $newest) { return 'no D:\lab-data\backups\staging\pg-*.sql.gz dump found' }
    $ageHours = ((Get-Date) - $newest.LastWriteTime).TotalHours
    if ($ageHours -ge 26) { return "$($newest.Name) is $([math]::Round($ageHours, 1)) h old (limit 26 h)" }
    if ($newest.Length -le 1KB) { return "$($newest.Name) is only $($newest.Length) bytes (want > 1 KB)" }
    $script:lastDetail = "$($newest.Name), $([math]::Round($ageHours, 1)) h old, $($newest.Length) B"
    return $null
}

# ---- 8. report chain -----------------------------------------------------------------------
Check 'report chain (report job queued/done)' {
    $sqlCount = "select count(*) from jobs where kind = 'report' and status in ('queued','done')"
    $r = Invoke-Native "docker exec $postgres psql -U postgres -d factory -tAc <report job count>" {
        docker exec $postgres psql -U postgres -d factory -tAc $sqlCount
    }
    if ($r.Code -ne 0) { return "psql exited $($r.Code): $(Shorten $r.Text)" }
    $count = (($r.Lines | Where-Object { ([string]$_).Trim() -ne '' }) -join '').Trim()
    if ($count -eq '' -or $count -eq '0') { return 'no report job with status queued or done' }
    $sqlNext = "select coalesce(to_char(min(run_after), 'YYYY-MM-DD HH24:MI UTC'), 'none') from jobs where kind = 'report' and status = 'queued'"
    $r2 = Invoke-Native "docker exec $postgres psql -U postgres -d factory -tAc <next report run>" {
        docker exec $postgres psql -U postgres -d factory -tAc $sqlNext
    }
    if ($r2.Code -ne 0) { return "psql exited $($r2.Code): $(Shorten $r2.Text)" }
    $next = (($r2.Lines | Where-Object { ([string]$_).Trim() -ne '' }) -join ' ').Trim()
    if (-not $next) { $next = 'none' }
    Info "next report run: $next"
    $script:lastDetail = "$count report job(s) queued/done"
    return $null
}

# ---- summary -------------------------------------------------------------------------------
$elapsed = [math]::Round($watch.Elapsed.TotalSeconds, 1)
if ($script:skipped) {
    Write-Host ("system-selftest: {0}/{1} checks PASS, {2} SKIP (-SkipLabGate) in {3}s" -f `
            $script:passed, $script:total, $script:skipped, $elapsed) -ForegroundColor Green
} else {
    Write-Host ("system-selftest: all {0} checks PASS in {1}s" -f $script:total, $elapsed) -ForegroundColor Green
}
exit 0
