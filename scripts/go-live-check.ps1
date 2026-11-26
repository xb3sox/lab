# Owner go-live checklist for the CreatorOS lab: the executable version of docs/RUNBOOK.md.
#
# The build side is done. What is left is owner-supplied keys plus ONE mode flag (PUBLISH_DRY_RUN).
# This script reads the environment that content-factory actually runs with (inside the container,
# names and set/missing only - never a value), prints one row per lane, and ends with the exact
# commands that apply a key.
#
#   pwsh -File C:\lab\scripts\go-live-check.ps1                    # advisory: exit 0, keys missing
#   pwsh -File C:\lab\scripts\go-live-check.ps1 -Require buffer    # hard gate: exit 1 until ready
#   pwsh -File C:\lab\scripts\go-live-check.ps1 -Require buffer,pexels
#
# Exit codes:
#   0  all lab-owned lanes (kokoro, ace_step, comfyui, caption) are ready and every lane named with
#      -Require is ready (owner lanes may still be missing - they are advisory by default)
#   1  a lab-owned lane is not ready, a -Require lane is not ready, or content-factory cannot be read
#   2  bad usage (unknown lane id in -Require)
#
# Safety: secrets are never printed, echoed, or passed on a command line. The env probe runs inside
# content-factory and prints only "NAME=set|missing"; the only value it shows is PUBLISH_DRY_RUN,
# which is a mode flag, not a secret. The registry probe authenticates with the container's own
# API_TOKEN and prints booleans only.

param(
    [string[]]$Require = @(),
    [switch]$Verbose
)

$ErrorActionPreference = 'Stop'
# A native command's non-zero exit stays a return code (checked through $LASTEXITCODE), never a throw.
if (Get-Variable -Name PSNativeCommandUseErrorActionPreference -ErrorAction SilentlyContinue) {
    $PSNativeCommandUseErrorActionPreference = $false
}

$repo = 'C:\lab'
$composeDir = Join-Path $repo 'compose\apps\content-factory'
$composeFile = Join-Path $composeDir 'compose.yaml'
$envFile = Join-Path $composeDir '.env'
$container = 'content-factory'
$composeUp = 'docker compose --project-directory C:\lab\compose\apps up -d --build content-factory'
$script:echo = [bool]$Verbose
$ansi = [regex]([string][char]27 + '\[[0-9;]*m')

# A missing docker CLI is a usage/environment error (exit 2), not a lane failure.
if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
    Write-Host 'FAIL docker: the docker CLI is not on PATH - start Docker Desktop and re-run this checklist'
    exit 2
}

function Info([string]$Message) { Write-Host "INFO $Message" -ForegroundColor DarkCyan }
function Warn([string]$Message) { Write-Host "WARN $Message" -ForegroundColor Yellow }

function Shorten([string]$Text, [int]$Max = 400) {
    $clean = $ansi.Replace($Text, '')
    $tail = @(($clean -split "`r?`n") | Where-Object { $_ -ne '' } | Select-Object -Last 4) -join ' | '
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

# ---------------------------------------------------------------------------------------------
# Lanes: the setup matrix, machine-readable. Env names and signup origin only - no values.
#   Group 'owner' = needs a person (account/purchase); Group 'local' = lab-owned, must be READY.
# ---------------------------------------------------------------------------------------------
$lanes = @(
    [pscustomobject]@{ Id = 'buffer'; Group = 'owner'; Job = 'publish'; Env = @('BUFFER_TOKEN'); Origin = 'buffer.com' }
    [pscustomobject]@{ Id = 'wan_modal'; Group = 'owner'; Job = 'video'; Env = @('MODAL_TOKEN_ID', 'MODAL_TOKEN_SECRET'); Origin = 'modal.com' }
    [pscustomobject]@{ Id = 'kaggle'; Group = 'owner'; Job = 'video'; Env = @('KAGGLE_USERNAME', 'KAGGLE_KEY'); Origin = 'kaggle.com' }
    [pscustomobject]@{ Id = 'kling_kie'; Group = 'owner'; Job = 'video'; Env = @('KIE_API_KEY'); Origin = 'kie.ai'; Provisional = $true; Cost = '$0.0755/s at 720p std (list price; estimate only)'; Doc = 'docs\RUNBOOK.md'; PublicUrl = $true }
    [pscustomobject]@{ Id = 'seedance_wavespeed'; Group = 'owner'; Job = 'video'; Env = @('WAVESPEED_API_KEY'); Origin = 'wavespeed.ai'; Provisional = $true; Cost = '$0.18/s at 480p / $0.36/s at 720p (list price; estimate only)'; Doc = 'docs\RUNBOOK.md'; PublicUrl = $true }
    [pscustomobject]@{ Id = 'fish_tts'; Group = 'owner'; Job = 'tts'; Env = @('FISH_API_KEY'); Origin = 'fish.audio' }
    [pscustomobject]@{ Id = 'pexels'; Group = 'owner'; Job = 'stock_image'; Env = @('PEXELS_API_KEY'); Origin = 'pexels.com' }
    [pscustomobject]@{ Id = 'pixabay'; Group = 'owner'; Job = 'stock_image'; Env = @('PIXABAY_API_KEY'); Origin = 'pixabay.com' }
    [pscustomobject]@{ Id = 'telegram'; Group = 'owner'; Job = 'report'; Env = @('TELEGRAM_BOT_TOKEN', 'TELEGRAM_CHAT_ID'); Origin = '@BotFather' }
    # Round 7: Hedra lipsync is wired in lipsync.py + compose, but has never been called against a
    # live key - the lane is PROVISIONAL until the first real call verifies the documented shape.
    [pscustomobject]@{ Id = 'hedra_lipsync'; Group = 'owner'; Job = 'lipsync'; Env = @('HEDRA_API_KEY'); Origin = 'hedra.com'; Provisional = $true; Cost = '~$0.05-0.15/s of output'; Doc = 'docs\RUNBOOK.md' }
    [pscustomobject]@{ Id = 'kokoro'; Group = 'local'; Job = 'tts'; Env = @('TTS_URL'); Origin = '(lab)' }
    # ComfyUI left the lab 2026-11-26: set COMFY_URL to any ComfyUI to re-enable both lanes.
    [pscustomobject]@{ Id = 'ace_step'; Group = 'owner'; Job = 'music'; Env = @('COMFY_URL'); Origin = 'any ComfyUI' }
    [pscustomobject]@{ Id = 'comfyui'; Group = 'owner'; Job = 'image'; Env = @('COMFY_URL'); Origin = 'any ComfyUI' }
    [pscustomobject]@{ Id = 'caption'; Group = 'local'; Job = 'caption'; Env = @('LITELLM_URL', 'LITELLM_KEY'); Origin = '(lab, via LiteLLM)' }
)
$laneById = @{}
foreach ($lane in $lanes) { $laneById[$lane.Id] = $lane }

# Validate -Require before doing any work: a typo must not look like a passing gate.
$required = @()
foreach ($raw in $Require) {
    foreach ($item in ([string]$raw -split ',')) {
        $id = $item.Trim().ToLowerInvariant()
        if (-not $id) { continue }
        if (-not $laneById.ContainsKey($id)) {
            Write-Host "FAIL usage: unknown lane '$id' in -Require" -ForegroundColor Red
            Write-Host ("     valid lanes: {0}" -f (($lanes | ForEach-Object { $_.Id }) -join ', '))
            exit 2
        }
        if ($required -notcontains $id) { $required += $id }
    }
}

Write-Host 'go-live-check: owner go-live checklist (CreatorOS lab)' -ForegroundColor Cyan
Write-Host ("  repo: {0}   container: {1}   dry-run flag: PUBLISH_DRY_RUN" -f $repo, $container)

# ---------------------------------------------------------------------------------------------
# 1. content-factory must be running: the env it was created with is the env the app uses.
# ---------------------------------------------------------------------------------------------
$running = $false
$r = Invoke-Native "docker inspect -f '{{.State.Status}}' $container" {
    docker inspect -f '{{.State.Status}}' $container
}
$status = ''
if ($r.Code -eq 0) { $status = (($r.Lines | Where-Object { ([string]$_).Trim() -ne '' }) -join '').Trim() }
$running = ($status -eq 'running')

# The compose file decides which env names reach the container; a name absent here stays missing
# even when it is present in .env. That is the most common reason a key "does not work".
$composeRaw = ''
if (Test-Path -LiteralPath $composeFile) { $composeRaw = Get-Content -LiteralPath $composeFile -Raw }
$composeWired = @{}
$probeNames = @($lanes | ForEach-Object { $_.Env } | Select-Object -Unique)
foreach ($name in $probeNames) {
    $composeWired[$name] = [bool]($composeRaw -match ("(?m)^\s*" + [regex]::Escape($name) + "\s*:"))
}

# .env keys (names only - values are never read into a variable we print).
$envFileKeys = @{}
if (Test-Path -LiteralPath $envFile) {
    foreach ($line in Get-Content -LiteralPath $envFile) {
        if ($line -match '^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=') { $envFileKeys[$matches[1]] = $true }
    }
}

$envState = @{}
$dryRunRaw = ''
if ($running) {
    # One docker exec, one python process: the running container's environment, names only.
    $pyNames = ($probeNames | ForEach-Object { '"' + $_ + '"' }) -join ', '
    $envProbe = @"
import os
names = [$pyNames]
for n in names:
    v = os.environ.get(n)
    print("%s=%s" % (n, "set" if (v and v.strip()) else "missing"))
print("PUBLISH_DRY_RUN=%s" % os.environ.get("PUBLISH_DRY_RUN", ""))
"@
    $r = Invoke-Native 'docker exec content-factory python -c <env probe: NAME=set|missing>' {
        docker exec $container python -c $envProbe
    }
    if ($r.Code -ne 0) {
        Write-Host ("FAIL env probe: docker exec {0} python -c exited {1}: {2}" -f $container, $r.Code, (Shorten $r.Text)) -ForegroundColor Red
        exit 1
    }
    foreach ($line in $r.Lines) {
        $s = ([string]$line).Trim()
        if ($s -match '^([A-Za-z_][A-Za-z0-9_]*)=(set|missing)$') {
            $envState[$matches[1]] = ($matches[2] -eq 'set')
        }
        elseif ($s -match '^PUBLISH_DRY_RUN=(.*)$') {
            $dryRunRaw = $matches[1].Trim()
        }
    }
    foreach ($name in $probeNames) {
        if (-not $envState.ContainsKey($name)) { $envState[$name] = $false }
    }
}

# Dry-run is ON unless the container says exactly 0. The compose default is 1.
$dryRunOn = (-not ($dryRunRaw -eq '0'))
if (-not $running) {
    Write-Host ("FAIL containers: {0} is not running (status: {1}) - env cannot be read" -f $container, $(if ($status) { $status } else { 'missing' })) -ForegroundColor Red
}
Write-Host ''

# ---------------------------------------------------------------------------------------------
# 2. Lane table: lane | state | env needed | exact next action
# ---------------------------------------------------------------------------------------------
$rows = @()
foreach ($lane in $lanes) {
    $envText = ($lane.Env -join ' + ')
    if ($lane.Group -eq 'local') { $envText = "$envText (lab-owned)" }
    $missing = @($lane.Env | Where-Object { -not $envState[$_] })
    $present = @($lane.Env | Where-Object { $envState[$_] })
    $isProvisional = [bool]($lane.PSObject.Properties['Provisional'] -and $lane.Provisional)
    $cost = ''
    if ($lane.PSObject.Properties['Cost']) { $cost = [string]$lane.Cost }
    $doc = ''
    if ($lane.PSObject.Properties['Doc']) { $doc = [string]$lane.Doc }
    $publicUrl = [bool]($lane.PSObject.Properties['PublicUrl'] -and $lane.PublicUrl)

    $state = 'UNKNOWN'
    if ($running) {
        if ($missing.Count -eq 0) {
            if ($lane.Id -eq 'buffer' -and $dryRunOn) { $state = 'DRY-RUN' } else { $state = 'READY' }
        }
        elseif ($present.Count -gt 0) { $state = 'PARTIAL' }
        elseif ($isProvisional) { $state = 'PROVISIONAL' }
        else { $state = 'MISSING' }
    }

    $action = ''
    switch ($lane.Group) {
        'local' {
            if ($state -eq 'READY') { $action = 'none - lane is ready' }
            elseif ($state -eq 'UNKNOWN') { $action = 'start content-factory, then re-run this script' }
            else { $action = "lab-owned lane is down: restore $envText in the compose env, then rebuild" }
        }
        'owner' {
            if ($isProvisional) {
                $urlNote = ''
                if ($publicUrl) { $urlNote = '; image-to-video needs a caller-supplied public image_url (no base64)' }
                if ($state -eq 'READY') { $action = "none - wired and keyed; one live call verifies the shape; cost $cost$urlNote" }
                elseif ($state -eq 'UNKNOWN') { $action = 'start content-factory, then re-run this script' }
                else {
                    $unwired = @($lane.Env | Where-Object { -not $composeWired[$_] })
                    $where = '.env'
                    if ($unwired.Count -gt 0) { $where = '.env AND compose env' }
                    $action = "get key at $($lane.Origin); add $envText to $where; rebuild; one live call verifies it; cost $cost$urlNote"
                }
            }
            elseif ($state -eq 'READY') { $action = 'none - lane is ready and wired' }
            elseif ($state -eq 'UNKNOWN') { $action = 'start content-factory, then re-run this script' }
            elseif ($lane.Id -eq 'buffer') {
                $unwired = @($lane.Env | Where-Object { -not $composeWired[$_] })
                $where = '.env'
                if ($unwired.Count -gt 0) { $where = '.env AND compose env' }
                if ($state -eq 'DRY-RUN') {
                    $action = 'set PUBLISH_DRY_RUN=0; then rebuild (token alone is not enough)'
                }
                else {
                    $action = "add BUFFER_TOKEN to $where; set PUBLISH_DRY_RUN=0; then rebuild"
                }
            }
            else {
                $unwired = @($lane.Env | Where-Object { -not $composeWired[$_] })
                $where = '.env'
                if ($unwired.Count -gt 0) { $where = '.env AND compose env' }
                $action = "add $envText to $where; then rebuild"
            }
        }
    }
    $rows += [pscustomobject]@{ Id = $lane.Id; State = $state; Env = $envText; Action = $action; Group = $lane.Group; Provisional = $isProvisional; Cost = $cost; Doc = $doc; PublicUrl = $publicUrl }
}

$wLane = 5; $wState = 5; $wEnv = 5
foreach ($row in $rows) {
    if ($row.Id.Length -gt $wLane) { $wLane = $row.Id.Length }
    if ($row.State.Length -gt $wState) { $wState = $row.State.Length }
    if ($row.Env.Length -gt $wEnv) { $wEnv = $row.Env.Length }
}
$wLane += 1; $wState += 1; $wEnv += 1

function Write-Rule {
    Write-Host (('-' * $wLane) + '+' + ('-' * $wState) + '+' + ('-' * $wEnv) + '+' + ('-' * 78)) -ForegroundColor DarkGray
}

Write-Host 'LANES (state read from the env of the RUNNING content-factory container)' -ForegroundColor Cyan
Write-Host (('LANE'.PadRight($wLane)) + '| ' + ('STATE'.PadRight($wState)) + '| ' + ('ENV NEEDED'.PadRight($wEnv)) + '| EXACT NEXT ACTION') -ForegroundColor DarkGray
Write-Rule
foreach ($row in $rows) {
    if ($rows.IndexOf($row) -eq ($rows | Where-Object { $_.Group -eq 'owner' }).Count) { Write-Rule }
    $color = switch ($row.State) {
        'READY' { 'Green' }
        'DRY-RUN' { 'Yellow' }
        'PARTIAL' { 'Yellow' }
        'PROVISIONAL' { 'Magenta' }
        'MISSING' { 'Red' }
        default { 'DarkGray' }
    }
    Write-Host ($row.Id.PadRight($wLane) + '| ') -NoNewline
    Write-Host ($row.State.PadRight($wState)) -NoNewline -ForegroundColor $color
    Write-Host ('| ' + $row.Env.PadRight($wEnv) + '| ' + $row.Action)
}
Write-Rule
Write-Host ''
$provLanes = @($rows | Where-Object { $_.Provisional })
if ($provLanes.Count -gt 0) {
    $wProvId = 0
    foreach ($p in $provLanes) { if ($p.Id.Length -gt $wProvId) { $wProvId = $p.Id.Length } }
    Write-Host 'NOTE: PROVISIONAL lanes are wired end to end but never called against a live key, so their' -ForegroundColor Magenta
    Write-Host '      HTTP shape, price and latency are unverified until the first real call (costs are the'
    Write-Host '      documented list prices - estimates only):'
    foreach ($p in $provLanes) {
        Write-Host ("        {0} - cost {1}; first call: {2}" -f $p.Id.PadRight($wProvId), $p.Cost, $p.Doc)
    }
    $urlLanes = @($provLanes | Where-Object { $_.PublicUrl } | ForEach-Object { $_.Id })
    if ($urlLanes.Count -gt 0) {
        Write-Host ("      Image-to-video ({0}) needs a caller-supplied PUBLIC image_url: both providers" -f ($urlLanes -join ', '))
        Write-Host '      reject base64/data-URI input, and no upload bridge is wired.'
    }
    Write-Host ''
}

# ---------------------------------------------------------------------------------------------
# 3. Dry-run warning: the insight this checklist must not miss.
# ---------------------------------------------------------------------------------------------
if ($running -and $dryRunOn) {
    $flagShown = $dryRunRaw
    if (-not $flagShown) { $flagShown = 'unset (compose default)' }
    Write-Host 'WARNING: PUBLISH_DRY_RUN is ON inside content-factory' -ForegroundColor Yellow
    Write-Host ("  observed PUBLISH_DRY_RUN value: {0}" -f $flagShown)
    Write-Host '  Setting BUFFER_TOKEN alone does NOT start real publishing. Dry-run is honest by design:'
    Write-Host '  every publication is created, dispatched and stops at state=processing - the adapter'
    Write-Host '  never claims "published", so a dry-run post can never be mistaken for a live one.'
    Write-Host '  To publish for real you need BOTH changes:'
    Write-Host '    1. the token, and PUBLISH_DRY_RUN=0. Exact change, one of these two:'
    Write-Host ("         {0}" -f $envFile)
    Write-Host '           remove or replace the current dry-run line with:'
    Write-Host '           PUBLISH_DRY_RUN=0'
    Write-Host '       or hardcode it in the compose environment block of'
    Write-Host ("         {0}" -f $composeFile)
    Write-Host '           replace:  PUBLISH_DRY_RUN: ${PUBLISH_DRY_RUN:-1}'
    Write-Host '           with:     PUBLISH_DRY_RUN: "0"'
    Write-Host '    2. rebuild + recreate so the flag reaches the process (it is read once at start-up):'
    Write-Host ("         {0}" -f $composeUp)
    Write-Host '  Editing the file without that command changes nothing: a plain "docker restart" reuses'
    Write-Host '  the environment the container was created with.'
    Write-Host ''
}
elseif ($running -and -not $dryRunOn) {
    Info 'PUBLISH_DRY_RUN=0: publishing is LIVE - every approved+scheduled publication posts for real.'
    Write-Host ''
}

# ---------------------------------------------------------------------------------------------
# 4. Registry cross-check: does the running app agree with its own environment?
#    A disagreement means the app is answering from an older environment -> restart content-factory.
# ---------------------------------------------------------------------------------------------
if ($running) {
    $registryProbe = @'
import json, os, urllib.request
token = os.environ.get("API_TOKEN", "")
if not token:
    raise SystemExit("API_TOKEN is not set inside content-factory")
req = urllib.request.Request("http://localhost:8000/creator/providers", headers={"x-api-key": token})
with urllib.request.urlopen(req, timeout=30) as resp:
    data = json.loads(resp.read().decode())
rows = [{"id": p.get("id"),
         "env_required": list(p.get("env_required") or []),
         "configured": bool(p.get("configured"))} for p in data.get("providers", [])]
cap = data.get("caption") or {}
music = data.get("music") or {}
lip = data.get("lipsync") or {}
mot = data.get("motion") or {}


def _flag(section, pid):
    entry = section.get(pid) or {}
    return {"configured": bool(entry.get("configured")),
            "provisional": bool(entry.get("provisional"))}


print(json.dumps({"providers": rows,
                  "caption": {"env_required": list(cap.get("env_required") or []),
                              "configured": bool(cap.get("configured"))},
                  "music": {"configured": bool(music.get("configured")),
                            "backend": music.get("backend") or ""},
                  "lipsync": {"configured": bool(lip.get("configured")),
                              "provisional": bool(lip.get("provisional")),
                              "env_required": list(lip.get("env_required") or [])},
                  "motion": {pid: _flag(mot, pid) for pid in ("kling_kie", "seedance_wavespeed")}},
                 sort_keys=True))
'@
    $r = Invoke-Native 'docker exec -i content-factory python - < registry probe (token read inside the container)' {
        $registryProbe | docker exec -i $container python -
    }
    $registryJson = $null
    if ($r.Code -eq 0) {
        $jsonLine = @($r.Lines | Where-Object { ([string]$_).TrimStart().StartsWith('{') }) | Select-Object -Last 1
        if ($jsonLine) {
            try { $registryJson = $jsonLine | ConvertFrom-Json } catch { $registryJson = $null }
        }
    }
    if ($null -eq $registryJson) {
        Warn ("registry cross-check skipped: GET /creator/providers failed (exit {0}): {1}" -f $r.Code, (Shorten $r.Text))
        Warn '  the env above is still valid (it is read from the container, not the app), but restart content-factory to get a working registry.'
    }
    else {
        $rowsReg = @($registryJson.providers)
        $mismatches = @()
        foreach ($p in $rowsReg) {
            $names = @($p.env_required)
            $unknownNames = @($names | Where-Object { -not $envState.ContainsKey($_) })
            if ($unknownNames.Count -gt 0) {
                $mismatches += ("{0}: registry expects {1}, which this script did not probe" -f $p.id, ($unknownNames -join ', '))
                continue
            }
            $envReady = -not (@($names | Where-Object { -not $envState[$_] }).Count -gt 0)
            if ($envReady -ne [bool]$p.configured) {
                $seen = if ($envReady) { 'set' } else { 'missing' }
                $reg = if ([bool]$p.configured) { 'configured=true' } else { 'configured=false' }
                $mismatches += ("{0}: env {1} in the container, registry says {2}" -f $p.id, $seen, $reg)
            }
        }
        # caption is a registry section rather than a providers[] row; same check, same env names.
        $capNames = @($registryJson.caption.env_required)
        $capUnknown = @($capNames | Where-Object { -not $envState.ContainsKey($_) })
        if ($capUnknown.Count -eq 0) {
            $capEnvReady = -not (@($capNames | Where-Object { -not $envState[$_] }).Count -gt 0)
            if ($capEnvReady -ne [bool]$registryJson.caption.configured) {
                $seen = if ($capEnvReady) { 'set' } else { 'missing' }
                $mismatches += ("caption: env {0} in the container, registry says configured={1}" -f $seen, [bool]$registryJson.caption.configured)
            }
        }
        $motProv = 'none'
        if ($registryJson.motion) {
            $motFlags = @($registryJson.motion.PSObject.Properties | ForEach-Object {
                    "{0}={1}" -f $_.Name, [bool]$_.Value.provisional
                })
            if ($motFlags.Count -gt 0) { $motProv = $motFlags -join ',' }
        }
        Info ("registry: GET /creator/providers ok - {0} providers, caption configured={1}, music backend={2}, lipsync provisional={3}, motion provisional: {4}" -f `
                $rowsReg.Count, [bool]$registryJson.caption.configured, $(if ($registryJson.music.backend) { $registryJson.music.backend } else { 'none' }), $(if ($registryJson.lipsync) { [bool]$registryJson.lipsync.provisional } else { $false }), $motProv)
        # The app is the source of truth for "provisional": if it stops labelling a lane provisional,
        # the static lane table above is stale and must be updated.
        $provDrift = @()
        foreach ($row in @($rows | Where-Object { $_.Provisional })) {
            $flag = $null
            if ($row.Id -eq 'hedra_lipsync') {
                if ($registryJson.lipsync) { $flag = [bool]$registryJson.lipsync.provisional }
            }
            elseif ($registryJson.motion) {
                $prop = $registryJson.motion.PSObject.Properties[$row.Id]
                if ($prop) { $flag = [bool]$prop.Value.provisional }
            }
            if ($null -ne $flag -and -not $flag) { $provDrift += $row.Id }
        }
        if ($provDrift.Count -gt 0) {
            Warn ("registry: the app no longer labels {0} provisional - update the PROVISIONAL lane table" -f ($provDrift -join ', '))
        }
        if ($mismatches.Count -eq 0) {
            Info 'registry cross-check: 0 mismatches - env presence and configured booleans agree, no restart pending for env reasons'
        }
        else {
            Warn ("registry cross-check: {0} mismatch(es) - the app disagrees with its own environment" -f $mismatches.Count)
            foreach ($m in $mismatches) { Warn ("  {0}" -f $m) }
            Warn '  meaning: content-factory answers from the env it started with, so it needs a restart:'
            Write-Host ("         {0}" -f $composeUp)
        }
    }
    Write-Host ''
}

# ---------------------------------------------------------------------------------------------
# 5. Stale env: a key present in .env that has not reached the running container yet.
# ---------------------------------------------------------------------------------------------
if ($running) {
    $stale = @()
    foreach ($name in $probeNames) {
        if ($envFileKeys.ContainsKey($name) -and -not $envState[$name]) {
            $why = 'add it to the compose environment block as well, then rebuild'
            if ($composeWired[$name]) { $why = 'the container is stale: rebuild/recreate it' }
            $stale += ("{0}: in {1} but missing inside {2} - {3}" -f $name, $envFile, $container, $why)
        }
    }
    if ($stale.Count -gt 0) {
        Warn ("stale env: {0} key(s) set in the env file have not reached the container" -f $stale.Count)
        foreach ($s in $stale) { Warn ("  {0}" -f $s) }
        Write-Host ("         {0}" -f $composeUp)
    }
    else {
        Info 'env file: no key in compose/apps/content-factory/.env is waiting to reach the container'
    }
    Write-Host ''
}

# ---------------------------------------------------------------------------------------------
# 6. Summary + gate
# ---------------------------------------------------------------------------------------------
$ready = @($rows | Where-Object { $_.State -eq 'READY' })
$localRows = @($rows | Where-Object { $_.Group -eq 'local' })
$ownerRows = @($rows | Where-Object { $_.Group -eq 'owner' })
$localReady = @($localRows | Where-Object { $_.State -eq 'READY' }).Count
$ownerReady = @($ownerRows | Where-Object { $_.State -eq 'READY' }).Count
$total = $rows.Count

Write-Host ("SUMMARY: {0} of {1} lanes ready ({2} of {3} owner-supplied, {4} of {5} lab-owned)" -f `
        $ready.Count, $total, $ownerReady, $ownerRows.Count, $localReady, $localRows.Count) -ForegroundColor Cyan
if ($ownerRows.Count -gt $ownerReady) {
    $notReady = @($ownerRows | Where-Object { $_.State -ne 'READY' } | ForEach-Object { $_.Id })
    Info ("owner lanes waiting on you: {0}" -f ($notReady -join ', '))
}
$provisionalRows = @($rows | Where-Object { $_.Provisional -and $_.State -ne 'READY' })
if ($provisionalRows.Count -gt 0) {
    Info ("provisional (wired, no live key yet - first call unverified): {0}" -f (($provisionalRows | ForEach-Object { $_.Id }) -join ', '))
}
$localBroken = @($localRows | Where-Object { $_.State -ne 'READY' } | ForEach-Object { $_.Id })
if ($localBroken.Count -gt 0) {
    Write-Host ("FAIL lab-owned lanes not ready: {0} - this is a lab regression, not an owner task" -f ($localBroken -join ', ')) -ForegroundColor Red
}

$gateFailed = @()
if ($required.Count -gt 0) {
    foreach ($id in $required) {
        $row = $rows | Where-Object { $_.Id -eq $id } | Select-Object -First 1
        if ($null -eq $row -or $row.State -ne 'READY') {
            $stateText = if ($null -eq $row) { 'unknown' } else { $row.State }
            $gateFailed += ("{0}={1}" -f $id, $stateText)
        }
    }
    if ($gateFailed.Count -eq 0) {
        Write-Host ("GATE: -Require {0} -> PASS" -f ($required -join ',')) -ForegroundColor Green
    }
    else {
        Write-Host ("GATE: -Require {0} -> FAILED (not ready: {1})" -f ($required -join ','), ($gateFailed -join ', ')) -ForegroundColor Red
    }
}
else {
    Write-Host 'GATE: none requested (advisory) - owner lanes may stay missing; lab-owned lanes must be ready'
}

# ---------------------------------------------------------------------------------------------
# 7. The exact commands that make the keys real.
# ---------------------------------------------------------------------------------------------
Write-Host ''
Write-Host 'EXACT NEXT COMMANDS (host PowerShell 7, in this order)' -ForegroundColor Cyan
Write-Host '  1. inject a key - edit the container env file and add ONE line per key:'
Write-Host ("         {0}" -f $envFile)
Write-Host '         PEXELS_API_KEY=<your key>'
Write-Host '         BUFFER_TOKEN=<your token>'
Write-Host '     the compose file must ALSO pass the name through to the container, otherwise the key'
Write-Host '     stays out of the process even with a rebuild:'
Write-Host ("         {0}" -f $composeFile)
Write-Host '         services.content-factory.environment:'
Write-Host '           PEXELS_API_KEY: ${PEXELS_API_KEY:-}'
$unwiredAll = @($ownerRows | ForEach-Object { $_.Id } | ForEach-Object { $laneById[$_].Env } |
        Where-Object { -not $composeWired[$_] } | Select-Object -Unique)
if ($unwiredAll.Count -gt 0) {
    Write-Host ("     not passed through by compose today: {0}" -f ($unwiredAll -join ', '))
}
else {
    Write-Host '     every lane env name is passed through by compose today'
}
Write-Host '     never commit either file; keep the env file ACL-locked to admins + you:'
Write-Host ("         icacls ""{0}"" /inheritance:r /grant:r ""BUILTIN\Administrators:(F)"" ""NT AUTHORITY\SYSTEM:(F)"" ""{1}:(F)""" -f $envFile, $env:USERNAME)
Write-Host '  2. apply the environment (rebuild + recreate; a plain "docker restart" reuses the old env):'
Write-Host ("         {0}" -f $composeUp)
Write-Host '  3. verify - this checklist, then the one-command system check:'
Write-Host '         pwsh -File C:\lab\scripts\go-live-check.ps1'
Write-Host '         pwsh -File C:\lab\scripts\system-selftest.ps1'
Write-Host ''

# ---------------------------------------------------------------------------------------------
# 8. Result + exit code
# ---------------------------------------------------------------------------------------------
$exitCode = 0
if (-not $running) { $exitCode = 1 }
elseif ($localBroken.Count -gt 0) { $exitCode = 1 }
elseif ($gateFailed.Count -gt 0) { $exitCode = 1 }

if ($exitCode -ne 0) {
    if (-not $running) {
        Write-Host ("RESULT: cannot verify - {0} is not running (exit 1)" -f $container) -ForegroundColor Red
    }
    elseif ($gateFailed.Count -gt 0) {
        Write-Host ("RESULT: gate failed - {0} of {1} required lane(s) not ready (exit 1)" -f $gateFailed.Count, $required.Count) -ForegroundColor Red
    }
    else {
        Write-Host ("RESULT: regression - {0} of {1} lab-owned lane(s) not ready (exit 1)" -f $localBroken.Count, $localRows.Count) -ForegroundColor Red
    }
}
else {
    Write-Host ("RESULT: {0} of {1} lanes ready; {2} owner lane(s) still need keys (exit 0, advisory)" -f `
            $ready.Count, $total, ($ownerRows.Count - $ownerReady)) -ForegroundColor Green
    Write-Host '        re-run with -Require buffer,pexels to turn this into a hard gate before go-live.'
}
exit $exitCode

