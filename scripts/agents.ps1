# Install the lab's MCP servers and lab skills with each tool's own CLI. Idempotent: anything
# already registered is left alone. Servers come from config/agents/toolchain.json.
#   lab.ps1 agents            install what is missing (Claude Code + Codex + lab skill links)
#   lab.ps1 agents -DryRun    print the commands only
# Third-party skill packs use the standard installer (see docs/RUNBOOK.md -> Agent tooling):
#   npx skills add <owner/repo> -g -a claude-code -a codex -a cursor
# Cursor has no MCP CLI: add servers in Cursor Settings -> MCP (or ~/.cursor/mcp.json).
param([switch]$DryRun)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'lib-agent-env.ps1')
$tc = Get-AgentToolchain -Repo (Split-Path $PSScriptRoot -Parent)

function Exec([string]$label, [scriptblock]$cmd) {
    if ($DryRun) { Write-Host "DRY  $label"; return }
    $out = & $cmd 2>&1 | Out-String
    if ($LASTEXITCODE -ne 0) { Write-Host "FAIL $label`n$($out.Trim())" -ForegroundColor Red; $script:bad++ }
    else { Write-Host "ok   $label" }
}
$bad = 0
$claude = (& claude mcp list 2>&1 | Out-String)
$codex = (& codex mcp list 2>&1 | Out-String)

foreach ($p in $tc.servers.PSObject.Properties) {
    $n = $p.Name; $s = $p.Value
    $inClaude = $claude -match "(?m)^\s*$([regex]::Escape($n)):"
    $inCodex = $codex -match "(?m)^$([regex]::Escape($n))\s"
    if (-not $s.enabled) {
        if ($inClaude) { Exec "claude remove $n" { claude mcp remove $n -s user } }
        if ($inCodex) { Exec "codex remove $n" { codex mcp remove $n } }
        continue
    }
    $envArgs = @(); if ($s.env) { foreach ($e in $s.env.PSObject.Properties) { $envArgs += @('-e', "$($e.Name)=$($e.Value)") } }

    # Claude Code (user scope)
    if (-not $inClaude) {
        if ($s.transport -eq 'stdio') {
            Exec "claude add $n" { claude mcp add -s user @envArgs $n -- $s.command @($s.args) }
        } elseif ($s.headerEnv) {
            # Header value stays a ${VAR} placeholder: Claude expands it at start, no key on argv.
            $h = @{}; foreach ($e in $s.headerEnv.PSObject.Properties) { $h[$e.Name] = ($e.Value -replace '\$\{env:', '${') }
            $j = @{ type = 'http'; url = $s.url; headers = $h } | ConvertTo-Json -Compress
            Exec "claude add $n" { claude mcp add-json -s user $n $j }
        } else {
            Exec "claude add $n" { claude mcp add -s user --transport http $n $s.url }
        }
    }

    # Codex: stdio only (its CLI cannot set custom HTTP headers; stitch uses a stdio bridge)
    $cx = if ($s.transport -eq 'stdio') { $s } elseif ($s.codex) { $s.codex } else { $null }
    if ($cx -and -not $inCodex) {
        $cxEnv = @(); if ($s.env) { foreach ($e in $s.env.PSObject.Properties) { $cxEnv += @('--env', "$($e.Name)=$($e.Value)") } }
        Exec "codex add $n" { codex mcp add @cxEnv $n -- $cx.command @($cx.args) }
    }
}

# Lab skills (C:\lab\skills): linked, not copied, so edits in the repo are live everywhere.
# ~/.claude/skills = Claude Code; ~/.agents/skills = Codex + Cursor.
$roots = @("$HOME\.claude\skills", "$HOME\.agents\skills")
foreach ($d in Get-ChildItem $tc.skills.labOwnedRoot -Directory) {
    foreach ($r in $roots) {
        $link = Join-Path $r $d.Name
        if (Test-Path $link) { continue }
        Exec "link skill $($d.Name) -> $r" { New-Item -ItemType Junction -Path $link -Target $d.FullName | Out-Null; $global:LASTEXITCODE = 0 }
    }
}
if ($bad) { Write-Host "agents: $bad step(s) failed" -ForegroundColor Red; exit 1 }
Write-Host 'agents: done' -ForegroundColor Green
