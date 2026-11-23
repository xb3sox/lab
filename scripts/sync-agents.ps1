<#
.SYNOPSIS
  Render config/agents/toolchain.json into every installed agent, and link every shared skill.
.DESCRIPTION
  Single source of truth -> Claude Code (user scope), Cursor (~/.cursor/mcp.json),
  Codex (via `codex mcp`), VS Code (C:\lab\.vscode\mcp.json), DSH (~/.dsh/dsh-mcp.json +
  refresh API). Unmanaged entries are preserved. Idempotent (stable key order).

  Servers declared enabled:false are written disabled to DSH and REMOVED from the CLI agents,
  so a leftover entry cannot drift back into four config files.

  Skills: every directory in the manifest's labOwnedRoot (C:\lab\skills) and every skill in
  the neutral thirdPartyRoot (~/.agents/skills) is junctioned into every agent skill root.
  Junctions always point at the real directory, never at another junction.

  Safety: preflight before any write; backup every file it or a CLI mutates (repo backups go
  to %LOCALAPPDATA%\Programs\lab-tools\agent-backups); restore on failed write; a server whose
  secret source cannot be resolved aborts the run instead of being written without its headers;
  secret values are redacted from any message. Exit 1 if any target failed.
.EXAMPLE
  pwsh -File C:\lab\scripts\sync-agents.ps1 -Mcp -Skills
  pwsh -File C:\lab\scripts\sync-agents.ps1 -Verify          # read-only drift report
  pwsh -File C:\lab\scripts\sync-agents.ps1 -Skills -AdoptRealDirs   # replace duplicate real dirs with links
#>
[CmdletBinding()]
param(
  [switch]$Mcp,
  [switch]$Skills,
  [switch]$Verify,
  [switch]$DryRun,
  [switch]$AdoptRealDirs
)

$ErrorActionPreference = 'Stop'
if (-not $Mcp -and -not $Skills -and -not $Verify) { $Mcp = $true; $Skills = $true }
if ($Verify) { $DryRun = $true }

$Repo = 'C:\lab'
. (Join-Path $Repo 'scripts\lib-agent-env.ps1')
$Tc        = Get-AgentToolchain -Repo $Repo
$LabTools  = Join-Path $env:LOCALAPPDATA 'Programs\lab-tools'
$Backups   = Join-Path $LabTools 'agent-backups'
$Stamp     = Get-Date -Format 'yyyyMMdd-HHmmss'
$failures  = [System.Collections.Generic.List[string]]::new()
$warns     = [System.Collections.Generic.List[string]]::new()
$secrets   = [System.Collections.Generic.List[string]]::new()
$passes    = 0

function Redact([string]$text) {
  if (-not $text) { return $text }
  foreach ($v in $secrets) { if ($v) { $text = $text.Replace($v, '***') } }
  $text
}

function Fail-Sync([string]$msg) {
  $clean = Redact $msg
  $failures.Add($clean)
  Write-Warning $clean
}

function Warn([string]$msg) {
  $clean = Redact $msg
  $warns.Add($clean)
  Write-Host "warn: $clean"
}

function Ok([string]$msg) {
  $script:passes++
  if ($Verify) { Write-Host "ok: $msg" }
}

function Backup($path) {
  if (-not (Test-Path $path)) { return $null }
  if ($path.StartsWith($Repo, [StringComparison]::OrdinalIgnoreCase)) {
    $rel = $path.Substring($Repo.Length).TrimStart('\')
    $b = Join-Path (Join-Path $Backups ("repo\" + $Stamp)) $rel
    New-Item -ItemType Directory -Force -Path (Split-Path $b) | Out-Null
  } else {
    $b = "$path.bak-$Stamp"
  }
  Copy-Item $path $b -Force
  if (-not $Verify) { Write-Host "backup: $b" }
  $b
}

function Write-Json($path, $obj) {
  $text = $obj | ConvertTo-Json -Depth 20
  $null = $text | ConvertFrom-Json   # validate before replacing
  if ($DryRun) { Write-Host "DRY  write $path"; return }
  if ((Test-Path $path) -and ((Get-Content $path -Raw).Trim() -ceq $text.Trim())) {
    Write-Host "unchanged: $path"
    return
  }
  New-Item -ItemType Directory -Force -Path (Split-Path $path) | Out-Null
  $b = Backup $path
  try {
    Set-Content -Path $path -Value $text -Encoding utf8NoBOM
    Write-Host "wrote: $path"
  } catch {
    if ($b) { Copy-Item $b $path -Force }
    Fail-Sync "write $path failed (restored backup): $($_.Exception.Message)"
  }
}

# The secret can live in exactly one manual place: the Windows User environment. The shell running
# the sync may predate a registry change, so fall back to the User value.
function Get-EnvSecret([string]$name) {
  if (-not $name) { return $null }
  $v = [Environment]::GetEnvironmentVariable($name, 'Process')
  if (-not $v) { $v = [Environment]::GetEnvironmentVariable($name, 'User') }
  if ($v) { $secrets.Add([string]$v) }
  $v
}

# Secret headers are never stored in the repo. They come from DSH, the one place that owns them.
# headerSource grammar: "dsh:<server>.headers" — read from that server's headers in DSH. Parsed,
# not assumed: a second authenticated server must not silently inherit Stitch's credential.
function Get-SourceHeaders([string]$spec) {
  if (-not $spec) { return @{} }
  if ($spec -notmatch '^dsh:([\w.-]+)\.headers$') { throw "sync-agents: unsupported headerSource '$spec'" }
  $server = $Matches[1]
  $path = Join-Path $HOME '.dsh\dsh-mcp.json'
  if (-not (Test-Path $path)) { return @{} }
  $j = Get-Content $path -Raw | ConvertFrom-Json
  $h = $j.servers.$server.headers
  if (-not $h) { return @{} }
  $o = [ordered]@{}
  $h.PSObject.Properties | ForEach-Object { $o[$_.Name] = $_.Value; $secrets.Add([string]$_.Value) }
  $o
}

# A stored Claude entry is compared field by field: remove+add on every run rewrote ~/.claude.json
# and dropped the server for live sessions, so an unchanged entry must be left alone.
function Test-ClaudeEntry($cur, $e) {
  if (-not $cur) { return $false }
  if ($e.transport -eq 'stdio') {
    if ([string]$cur.type -cne 'stdio') { return $false }
    if ([string]$cur.command -cne [string]$e.command) { return $false }
    if ((@($cur.args) -join "`0") -cne (@($e.args) -join "`0")) { return $false }
    $ek = @($e.env.Keys)
    $ck = if ($cur.env) { @($cur.env.PSObject.Properties.Name) } else { @() }
    if ((@($ek | Sort-Object) -join ',') -cne (@($ck | Sort-Object) -join ',')) { return $false }
    foreach ($k in $ek) { if ([string]$cur.env.$k -cne [string]$e.env[$k]) { return $false } }
    return $true
  }
  # http: compare the endpoint AND the header names/values (in memory only, never echoed).
  # Without the header comparison a rotated key would be reported unchanged forever.
  if ([string]$cur.type -cne 'http') { return $false }
  if ([string]$cur.url -cne [string]$e.url) { return $false }
  $ek = @($e.headers.Keys | Sort-Object)
  $ck = if ($cur.headers) { @($cur.headers.PSObject.Properties.Name | Sort-Object) } else { @() }
  if (($ek -join ',') -cne ($ck -join ',')) { return $false }
  foreach ($k in $ek) { if ([string]$cur.headers.$k -cne [string]$e.headers[$k]) { return $false } }
  return $true
}

# One backup per run is enough; these files hold credentials, so do not accumulate copies.
function Prune-Backups([string]$file, [int]$Keep = 3) {
  $dir = Split-Path $file -Parent
  $leaf = Split-Path $file -Leaf
  @(Get-ChildItem -Path $dir -Filter "$leaf.bak-*" -File -ErrorAction SilentlyContinue |
    Sort-Object LastWriteTime -Descending | Select-Object -Skip $Keep) |
    Remove-Item -Force -ErrorAction SilentlyContinue
}

# The credential-bearing agent configs and their backups carry the Stitch key; AGENTS.md requires
# inheritance disabled on every copy, and an inherited "Authenticated Users: Modify" is the default.
function Protect-CredentialFile([string]$file) {
  if (-not (Test-Path $file)) { return }
  $user = "$env:USERDOMAIN\$env:USERNAME"
  & icacls $file /inheritance:r /grant:r 'BUILTIN\Administrators:(F)' 'NT AUTHORITY\SYSTEM:(F)' ("{0}:(F)" -f $user) 2>&1 | Out-Null
}

# ---------- canonical server objects ----------
$servers = [ordered]@{}
foreach ($p in $Tc.servers.PSObject.Properties) {
  $s = $p.Value
  $e = [ordered]@{ name = $p.Name; transport = $s.transport; enabled = [bool]$s.enabled }
  if ($s.command) { $e.command = [string]$s.command }
  if ($s.transport -eq 'stdio') {
    # always an array: an absent args field used to render as [null]
    $e.args = @($s.args | Where-Object { $_ -ne $null })
  }
  if ($s.env) {
    $envH = [ordered]@{}
    $s.env.PSObject.Properties | ForEach-Object { $envH[$_.Name] = $_.Value }
    $e.env = $envH
  }
  if ($s.url) { $e.url = $s.url }
  if ($s.deny_tools) { $e.deny_tools = @($s.deny_tools) }
  if ($s.codex) {
    # Per-agent override: an stdio bridge for a client that cannot send custom HTTP headers.
    $co = [ordered]@{}
    if ($s.codex.command) { $co.command = [string]$s.codex.command }
    if ($s.codex.args) { $co.args = @($s.codex.args | Where-Object { $_ -ne $null }) }
    if ($s.codex.env) {
      $ce = [ordered]@{}
      $s.codex.env.PSObject.Properties | ForEach-Object { $ce[$_.Name] = [string]$_.Value }
      $co.env = $ce
    }
    $e.codex = $co
  }
  if ($s.headerEnv) {
    $henv = [ordered]@{}
    $s.headerEnv.PSObject.Properties | ForEach-Object { $henv[$_.Name] = [string]$_.Value }
    $e.headerEnv = $henv
  }
  if ($s.headerSource -and [bool]$s.enabled) {
    # Resolved only for enabled servers: a disabled entry must not fail the run just because its
    # credential does not exist yet (that is exactly the "add the key later" state).
    $headers = Get-SourceHeaders ([string]$s.headerSource)
    # An env var declared in headerEnv wins when set, so rotating the key is one edit + one sync.
    if ($s.headerEnv) {
      foreach ($hp in $s.headerEnv.PSObject.Properties) {
        if ([string]$hp.Value -match '^\$\{env:([A-Za-z0-9_]+)\}$') {
          $envVal = Get-EnvSecret $Matches[1]
          if ($envVal) { $headers[$hp.Name] = $envVal }
        }
      }
    }
    if (-not $headers -or $headers.Count -eq 0) {
      # Skip one server, never the whole render: a missing key must not block skills or the other
      # servers, and an unauthenticated copy must never be written.
      Fail-Sync "$($p.Name): headerSource '$($s.headerSource)' resolved to no headers — server skipped (refusing to write an unauthenticated copy)"
      continue
    }
    $e.headers = $headers
  }
  $servers[$p.Name] = $e
}
$enabledNames  = @($servers.Keys | Where-Object { $servers[$_].enabled } | Sort-Object)
$disabledNames = @($servers.Keys | Where-Object { -not $servers[$_].enabled } | Sort-Object)

# ---------- preflight: nothing is written unless every target can work ----------
if ($Mcp) {
  if (-not $Verify) {
    foreach ($c in 'claude', 'codex') {
      if (-not (Get-Command $c -ErrorAction SilentlyContinue)) { throw "sync-agents: missing CLI '$c'" }
    }
  }
  $missingCmd = @()
  foreach ($n in $enabledNames) {
    $e = $servers[$n]
    if ($e.transport -ne 'stdio') { continue }
    $cmd = [string]$e.command
    # a stdio command that does not exist registers a server that dies at handshake
    if ($cmd -and -not (Test-Path $cmd) -and -not (Get-Command $cmd -ErrorAction SilentlyContinue)) { $missingCmd += "$n ($cmd)" }
  }
  if ($missingCmd.Count -gt 0) {
    $msg = "missing stdio command(s): $($missingCmd -join ', ') — server would fail at startup"
    # Render aborts before any write (documented); verify records FAIL rows and keeps checking.
    if ($Verify) { Fail-Sync $msg } else { throw "sync-agents: $msg" }
  }
}

# ---------- read current state for -Verify ----------
function Get-ClaudeServers {
  $o = @{}
  $out = & claude mcp list 2>&1 | Out-String
  foreach ($line in ($out -split "`n")) {
    if ($line -match '^\s*([\w.-]+):\s*(.*)$') { $o[$Matches[1]] = $Matches[2].Trim() }
  }
  $o
}

function Get-CodexServers {
  $o = @{}
  $out = & codex mcp list 2>&1 | Out-String
  foreach ($line in ($out -split "`n")) {
    if ($line -match '^([\w.-]+)\s') { $o[$Matches[1]] = $true }
  }
  $o
}

# One server's rendered definition, so an unchanged entry is not removed and re-added every run.
# Codex prints env values as "-", so entries that carry env are always re-applied (never guessed).
function Get-CodexEntry([string]$name) {
  $out = & codex mcp get $name 2>&1 | Out-String
  if ($LASTEXITCODE -ne 0) { return $null }
  $o = @{}
  foreach ($line in ($out -split "`n")) {
    if ($line -match '^\s*(transport|command|args|env):\s*(.*)$') { $o[$Matches[1]] = $Matches[2].Trim() }
  }
  if (-not $o.ContainsKey('command')) { return $null }
  $o
}

function Get-JsonServerNames([string]$path, [string]$prop) {
  if (-not (Test-Path $path)) { return @() }
  try { return @((Get-Content $path -Raw | ConvertFrom-Json).$prop.PSObject.Properties.Name) } catch { return @() }
}

# ---------- skills plan ----------
function Get-SkillPlan {
  $plan = [ordered]@{}
  if (Test-Path $Tc.skills.labOwnedRoot) {
    foreach ($d in Get-ChildItem $Tc.skills.labOwnedRoot -Directory -Force) {
      $plan[$d.Name] = (Resolve-SkillSource $d)
    }
  }
  if (Test-Path $Tc.skills.thirdPartyRoot) {
    foreach ($d in Get-ChildItem $Tc.skills.thirdPartyRoot -Directory -Force) {
      $src = Resolve-SkillSource $d
      if ($plan.Contains($d.Name)) {
        # A link to the lab-owned copy is the same source, not a conflict.
        if ($plan[$d.Name] -ne $src) { Warn "skill '$($d.Name)' exists in both roots; the lab-owned copy wins ($($plan[$d.Name]))" }
        continue
      }
      $plan[$d.Name] = $src
    }
  }
  $plan
}

function Sync-SkillLink([string]$name, [string]$src) {
  $missingTargets = @($Tc.skills.targets | Where-Object { -not (Test-Path $_) })
  if ($missingTargets.Count -gt 0 -and -not $script:missingTargetsWarned) {
    $script:missingTargetsWarned = $true
    Warn "skill target(s) missing: $($missingTargets -join ', ')"
  }
  foreach ($t in $Tc.skills.targets) {
    if ($missingTargets -contains $t) { continue }
    $label = $t.Replace($env:USERPROFILE, '~')
    $link = Join-Path $t $name
    if ([System.IO.Path]::GetFullPath($link) -eq [System.IO.Path]::GetFullPath($src)) { Ok "skill $name@$label canonical"; continue }

    $existing = Get-Item $link -Force -ErrorAction SilentlyContinue
    if ($existing) {
      if ($existing.LinkType -in @('Junction', 'SymbolicLink')) {
        $cur = Resolve-SkillSource $existing
        if ($cur -eq $src) { Ok "skill $name@$label"; if (-not $Verify) { Write-Host "exists: $link" }; continue }
        if ($Verify) { Fail-Sync "skill $name@$label points at $cur, expected $src — run sync without -Verify"; continue }
        if (-not $DryRun) {
          try { [System.IO.Directory]::Delete($link) } catch { Fail-Sync "unlink $link failed: $($_.Exception.Message)"; continue }
        } else { Write-Host "DRY  relink $link"; continue }
      } elseif ($AdoptRealDirs -and -not $DryRun) {
        $bak = Join-Path (Join-Path $Backups "skills\$label") "$name.$Stamp"
        New-Item -ItemType Directory -Force -Path (Split-Path $bak) | Out-Null
        Move-Item $link $bak -Force
        Write-Host "adopted: $link -> $bak"
      } else {
        Warn "skill conflict (real dir, left alone): $link"
        continue
      }
    } elseif ($Verify) {
      # Drift must fail the read-only report, not print a DRY line and exit 0.
      Fail-Sync "skill $name@$label missing at $link — run sync without -Verify"
      continue
    }

    if ($DryRun) { Write-Host "DRY  junction $link -> $src"; continue }
    try {
      New-Item -ItemType Junction -Path $link -Target $src -ErrorAction Stop | Out-Null
      Write-Host "linked: $link"
      Ok "skill $name@$label"
    } catch {
      Fail-Sync "junction $link failed: $($_.Exception.Message)"
    }
  }
}

function Sync-SupportLinks {
  # Pack-level files (references/, agents/) that skills reach with ../../ paths. Clients resolve
  # those from their own skills root, so each root needs a link beside it.
  if (-not $Tc.skills.support) { return }
  foreach ($s in $Tc.skills.support) {
    $src = [System.IO.Path]::GetFullPath([string]$s.source)
    foreach ($t in @($s.targets)) {
      $it = Get-Item $t -Force -ErrorAction SilentlyContinue
      if ($it) {
        if ($it.LinkType -in @('Junction', 'SymbolicLink')) {
          if ((Resolve-SkillSource $it) -ceq $src) { Ok "support $t" } else { Warn "support link points elsewhere: $t" }
        } else { Warn "support path is a real directory, left alone: $t" }
        continue
      }
      if (-not (Test-Path $src)) { Warn "support source missing: $src"; continue }
      if ($DryRun) { Write-Host "DRY  junction $t -> $src"; continue }
      try {
        New-Item -ItemType Junction -Path $t -Target $src -ErrorAction Stop | Out-Null
        Write-Host "linked (support): $t"
        Ok "support $t"
      } catch { Fail-Sync "support junction $t failed: $($_.Exception.Message)" }
    }
  }
}

# =============================================================== verify (read-only)
if ($Verify) {
  Write-Host "== verify: $($enabledNames.Count) enabled, $($disabledNames.Count) disabled servers =="
  $claude = Get-ClaudeServers
  $codex = Get-CodexServers
  $cursorPath = Join-Path $HOME '.cursor\mcp.json'
  $vsPath = Join-Path $Repo '.vscode\mcp.json'
  $cursor = Get-JsonServerNames $cursorPath 'mcpServers'
  $vsc = Get-JsonServerNames $vsPath 'servers'

  foreach ($n in $enabledNames) {
    $e = $servers[$n]
    if ($claude.ContainsKey($n)) {
      if ($claude[$n] -match 'Connected') { Ok "claude:$n" } else { Fail-Sync "claude:$n not connected — $($claude[$n])" }
    } else { Fail-Sync "claude:$n not registered" }

    if ($codex.ContainsKey($n)) { Ok "codex:$n" }
    elseif ($e.codex) { Fail-Sync "codex:$n bridge is declared but not registered — run sync without -Verify" }
    elseif ($e.transport -eq 'streamable-http') { Warn "codex:$n not registered (streamable-http, no codex bridge declared)" }
    else { Fail-Sync "codex:$n not registered" }

    if ($cursor -contains $n) { Ok "cursor:$n" } else { Fail-Sync "cursor:$n not registered" }
    if ($vsc -contains $n) { Ok "vscode:$n" } else { Fail-Sync "vscode:$n not registered" }
  }

  $setPath = Join-Path $HOME '.claude\settings.json'
  $denied = @(); try { $denied = @((Get-Content $setPath -Raw | ConvertFrom-Json).permissions.deny) } catch { }
  foreach ($n in $enabledNames) {
    foreach ($t in @($servers[$n].deny_tools)) {
      if (-not $t) { continue }
      if ($denied -contains "mcp__$($n)__$t") { Ok "deny:$n/$t" } else { Fail-Sync "deny: mcp__$($n)__$t missing from ~/.claude/settings.json permissions.deny" }
    }
  }
  foreach ($n in $disabledNames) {
    if ($claude.ContainsKey($n)) { Fail-Sync "claude:$n declared disabled but registered — run without -Verify" }
    if ($codex.ContainsKey($n)) { Fail-Sync "codex:$n declared disabled but registered — run without -Verify" }
    if ($cursor -contains $n) { Fail-Sync "cursor:$n declared disabled but registered — run without -Verify" }
    if ($vsc -contains $n) { Fail-Sync "vscode:$n declared disabled but registered — run without -Verify" }
  }

  # Codex truncates its skill catalog at 2% of context by default; the raised budget is the only
  # thing keeping all 68 visible, and nothing else writes it.
  $codexCfg = Join-Path $HOME '.codex\config.toml'
  if (-not (Test-Path $codexCfg)) {
    Fail-Sync "codex: $codexCfg missing — expected [skills] max_context_tokens = 10000"
  } else {
    # Section-scoped scan: the key must sit under [skills], not anywhere in the file.
    $inSkills = $false; $budget = $false
    foreach ($line in (Get-Content $codexCfg)) {
      if ($line -match '^\s*\[([^\]]+)\]') { $inSkills = ($Matches[1].Trim() -eq 'skills'); continue }
      if ($inSkills -and $line -match '^\s*max_context_tokens\s*=\s*10000\s*$') { $budget = $true }
    }
    if ($budget) { Ok 'codex:skills-budget' }
    else { Fail-Sync 'codex: ~/.codex/config.toml has no [skills] max_context_tokens = 10000 — Codex will truncate the skill catalog' }
  }

  foreach ($u in $Tc.unmanaged) {
    $present = switch ($u.agent) {
      'codex'  { $codex.ContainsKey($u.server) }
      'claude' { $claude.ContainsKey($u.server) }
      'cursor' { $cursor -contains $u.server }
      default  { $false }
    }
    if ($present) { Warn "unmanaged $($u.agent):$($u.server) present (reported, not owned by the manifest)" }
  }

  # The DSH file is what its handoff mirror is generated from; check it even when the API is down.
  $dshPathV = Join-Path $HOME '.dsh\dsh-mcp.json'
  $dshFile = $null
  if (Test-Path $dshPathV) {
    try { $dshFile = (Get-Content $dshPathV -Raw | ConvertFrom-Json).servers } catch { Fail-Sync "dsh-file: unreadable $dshPathV" }
  } else { Warn 'dsh-file: ~/.dsh/dsh-mcp.json missing — file-based agents only' }
  if ($dshFile) {
    foreach ($n in $enabledNames) {
      $e = $servers[$n]
      $cur = $dshFile.$n
      if (-not $cur) { Fail-Sync "dsh-file: $n missing"; continue }
      if (-not $cur.enabled) { Fail-Sync "dsh-file: $n written disabled"; continue }
      # Exact comparison: the DSH entry wraps the command in cmd.exe /d /c, so rebuild the expected
      # args the same way instead of a substring match (empty args made that match everything).
      $mismatch = $false
      if ([string]$cur.transport -cne [string]$e.transport) { $mismatch = $true }
      elseif ($e.transport -eq 'stdio') {
        $cmd = [string]$e.command
        if ($cmd -match '\s') { $cmd = "`"$cmd`"" }
        $wantArgs = @('/d', '/c', $cmd) + @($e.args)
        if ([string]$cur.command -cne 'cmd.exe') { $mismatch = $true }
        elseif ((@($cur.args) -join "`0") -cne (@($wantArgs) -join "`0")) { $mismatch = $true }
        else {
          $ek = @($e.env.Keys | Sort-Object)
          $ck = if ($cur.env) { @($cur.env.PSObject.Properties.Name | Sort-Object) } else { @() }
          if (($ek -join ',') -cne ($ck -join ',')) { $mismatch = $true }
          else { foreach ($k in $ek) { if ([string]$cur.env.$k -cne [string]$e.env[$k]) { $mismatch = $true } } }
        }
      } elseif ([string]$cur.url -cne [string]$e.url) { $mismatch = $true }
      if ($mismatch) { Fail-Sync "dsh-file: $n does not match the manifest — run sync without -Verify" } else { Ok "dsh-file:$n" }
    }
    foreach ($n in $disabledNames) {
      $cur = $dshFile.$n
      if ($cur -and $cur.enabled) { Fail-Sync "dsh-file: $n declared disabled but enabled" } else { Ok "dsh-file:$n disabled" }
    }
    foreach ($p in $Tc.pluginOwned.mcp) {
      # Plugin-owned servers are deliberately NOT in the MCP store; say so instead of pretending.
      if ($dshFile.($p.name)) { Ok "plugin:$($p.name) listed in the DSH store ($($p.owner))" }
      else { Ok "plugin:$($p.name) not in the DSH store — owned by $($p.owner)" }
    }
  }

  # Plugin-owned skills ship inside DSH; they are intentionally absent from the shared roots.
  foreach ($pg in $Tc.pluginOwned.skills) { Ok "plugin-skill:$($pg.names -join ',') owned by $($pg.owner)" }

  $plan = Get-SkillPlan
  Sync-SupportLinks
  foreach ($k in $plan.Keys) { Sync-SkillLink $k $plan[$k] }

  # A junction whose target vanished silently removes a skill from a client (seen 2026-11-22:
  # genmedia pointed at a deleted scratch dir in 3 roots and no check noticed). Assert targets.
  $junctionCount = 0
  $dangling = @()
  foreach ($t in $Tc.skills.targets) {
    if (-not (Test-Path -LiteralPath $t)) { continue }
    foreach ($d in Get-ChildItem -LiteralPath $t -Directory -Force -ErrorAction SilentlyContinue) {
      if (-not ($d.Attributes -band [IO.FileAttributes]::ReparsePoint)) { continue }
      $junctionCount++
      $target = (Get-Item -LiteralPath $d.FullName -Force).Target
      if ($target -is [array]) { $target = $target[0] }
      if (-not $target -or -not (Test-Path -LiteralPath $target)) { $dangling += "$($d.FullName) -> $target" }
    }
  }
  foreach ($x in $dangling) { Fail-Sync "skill-junction dangling: $x" }
  if ($dangling.Count -eq 0) { Ok "skill-junctions: $junctionCount resolve" }

  # Secret presence + rotation drift, generic over headerEnv declarations (values never printed).
  $dshServersV = $null
  $dshPathV0 = Join-Path $HOME '.dsh\dsh-mcp.json'
  if (Test-Path $dshPathV0) { try { $dshServersV = (Get-Content $dshPathV0 -Raw | ConvertFrom-Json).servers } catch { } }
  foreach ($p in $Tc.servers.PSObject.Properties) {
    $srv = $p.Value
    if (-not $srv.enabled) { continue }   # a disabled server cannot 401 anyone
    if (-not $srv.headerEnv) { continue }
    foreach ($hp in $srv.headerEnv.PSObject.Properties) {
      if ([string]$hp.Value -notmatch '^\$\{env:([A-Za-z0-9_]+)\}$') { continue }
      $var = $Matches[1]
      $val = Get-EnvSecret $var
      if (-not $val) { Warn "$var is not set in the User environment — $($p.Name) will 401 in Cursor/VS Code"; continue }
      Ok "$var present"
      $cur = if ($dshServersV) { $dshServersV.($p.Name) } else { $null }
      if ($cur -and $cur.headers) {
        $have = [string]$cur.headers.($hp.Name)
        if ($have -and ($have -cne $val)) { Warn "$($p.Name): the DSH header differs from $var — run sync without -Verify to propagate the rotation" }
      }
    }
  }

  $dsh = Get-DshBaseUrl
  if ($dsh) { Ok "dsh origin $dsh" } else { Warn 'DSH API not reachable — live server status unknown' }
}

# =============================================================== render
elseif ($Mcp) {
  Write-Host "== MCP: $($enabledNames.Count) managed servers ($($disabledNames -join ', ') disabled) =="

  # ---------- Claude Code (user scope) ----------
  $claudeJson = Join-Path $HOME '.claude.json'
  $claudeState = $null
  if (Test-Path $claudeJson) {
    try { $claudeState = (Get-Content $claudeJson -Raw | ConvertFrom-Json).mcpServers } catch { }
  }
  $claudeBacked = $false
  foreach ($n in $enabledNames) {
    $s = $servers[$n]
    $cur = if ($claudeState) { $claudeState.$n } else { $null }
    if (Test-ClaudeEntry $cur $s) { Write-Host "unchanged: claude $n"; continue }
    if ($s.transport -eq 'stdio') {
      $j = @{ type = 'stdio'; command = $s.command; args = @($s.args); env = $(if ($s.env) { $s.env } else { @{} }) } | ConvertTo-Json -Compress -Depth 10
    } else {
      $j = @{ type = 'http'; url = $s.url; headers = $(if ($s.headers) { $s.headers } else { @{} }) } | ConvertTo-Json -Compress -Depth 10
    }
    if ($DryRun) { Write-Host "DRY  claude add $n"; continue }
    if (-not $claudeBacked) { Backup $claudeJson | Out-Null; $claudeBacked = $true }
    & claude mcp remove $n -s user 2>&1 | Out-Null
    # shortcut: the JSON (with the header value) is an argv string, visible in local process listings.
    # Acceptable on this single-user host; to change that, write ~/.claude.json directly.
    $LASTEXITCODE = -1
    $out = & claude mcp add-json $n $j -s user 2>&1 | Out-String
    # No whole-file restore on failure: the CLI wrote every earlier server itself, so restoring the
    # pre-run backup would undo the ones that succeeded.
    if ($LASTEXITCODE -ne 0) { Fail-Sync "claude: $n failed: $(Redact $out.Trim())" } else { Write-Host "claude: $n" }
  }
  foreach ($n in $disabledNames) {
    if ($DryRun) { Write-Host "DRY  claude remove $n"; continue }
    $list = & claude mcp list 2>&1 | Out-String
    if ($list -notmatch "(?m)^\s*$([regex]::Escape($n)):") { Write-Host "claude: $n absent (disabled)"; continue }
    if (-not $claudeBacked) { Backup $claudeJson | Out-Null; $claudeBacked = $true }
    & claude mcp remove $n -s user 2>&1 | Out-Null
    if ($LASTEXITCODE -eq 0) { Write-Host "claude: removed $n (disabled)" } else { Fail-Sync "claude: could not remove disabled $n" }
  }

  # ---------- Cursor (secret rendered as an env placeholder, like VS Code) ----------
  $curPath = Join-Path $HOME '.cursor\mcp.json'
  $cur = if (Test-Path $curPath) { Get-Content $curPath -Raw | ConvertFrom-Json } else { [pscustomobject]@{ mcpServers = [pscustomobject]@{} } }
  if (-not $cur.mcpServers) { $cur | Add-Member -NotePropertyName mcpServers -NotePropertyValue ([pscustomobject]@{}) }
  foreach ($n in $enabledNames) {
    $s = $servers[$n]
    $entry = if ($s.transport -eq 'stdio') {
      [ordered]@{ command = $s.command; args = @($s.args); env = $(if ($s.env) { $s.env } else { @{} }) }
    } else {
      $hh = [ordered]@{}
      if ($s.headers) {
        if (-not $s.headerEnv) { Fail-Sync "cursor: $n has headers but the manifest declares no headerEnv placeholder — refusing to guess an env var" }
        else { foreach ($k in $s.headers.Keys) { $hh[$k] = $s.headerEnv[$k] } }
      }
      [ordered]@{ url = $s.url; headers = $hh }
    }
    $cur.mcpServers | Add-Member -NotePropertyName $n -NotePropertyValue ([pscustomobject]$entry) -Force
  }
  foreach ($n in $disabledNames) {
    if ($cur.mcpServers.PSObject.Properties.Name -contains $n) { $cur.mcpServers.PSObject.Properties.Remove($n) }
  }
  Write-Json $curPath $cur

  # ---------- Codex (CLI only; config.toml stays owned by codex) ----------
  $codexToml = Join-Path $HOME '.codex\config.toml'
  $codexBacked = $false
  foreach ($n in $enabledNames) {
    $s = $servers[$n]
    $bridge = $s.codex
    if (-not $bridge -and $s.transport -ne 'stdio') {
      # `codex mcp add` has no arbitrary-header flag (only --bearer-token-env-var), so an
      # authenticated HTTP server would 401 forever. A server with a `codex` override gets an
      # stdio bridge instead (scripts/stitch-bridge.cmd).
      Write-Host "codex: $n SKIPPED (streamable-http needs arbitrary headers codex cannot set)"
      continue
    }
    $cmd = if ($bridge -and $bridge.command) { [string]$bridge.command } else { [string]$s.command }
    $argList = if ($bridge -and $bridge.args) { @($bridge.args) } else { @($s.args) }
    $envMap = if ($bridge -and $bridge.env) { $bridge.env } else { $s.env }
    if ($DryRun) { Write-Host "DRY  codex add $n"; continue }
    # Unchanged skip: only for entries without env (Codex masks env values, so those are re-applied).
    if (-not $envMap -or $envMap.Count -eq 0) {
      $cur = Get-CodexEntry $n
      $wantArgs = if ($argList) { @($argList) -join ' ' } else { '-' }
      if ($cur -and $cur.transport -eq 'stdio' -and [string]$cur.command -ceq $cmd -and [string]$cur.args -ceq $wantArgs) {
        Write-Host "unchanged: codex $n"; continue
      }
    }
    if (-not $codexBacked) { Backup $codexToml | Out-Null; $codexBacked = $true }
    & codex mcp remove $n 2>&1 | Out-Null
    $a = @('mcp', 'add', $n)
    if ($envMap) { foreach ($k in $envMap.Keys) { $a += @('--env', "$k=$($envMap[$k])") } }
    $a += '--'; $a += $cmd; if ($argList) { $a += @($argList) }
    $LASTEXITCODE = -1
    $out = & codex @a 2>&1 | Out-String
    # No whole-file restore on failure, for the same reason as Claude above.
    if ($LASTEXITCODE -ne 0) { Fail-Sync "codex: $n failed: $(Redact $out.Trim())" } else { Write-Host "codex: $n" }
  }
  foreach ($n in $disabledNames) {
    if ($DryRun) { Write-Host "DRY  codex remove $n"; continue }
    $list = & codex mcp list 2>&1 | Out-String
    if ($list -notmatch "(?m)^$([regex]::Escape($n))\s") { continue }
    if (-not $codexBacked) { Backup $codexToml | Out-Null; $codexBacked = $true }
    & codex mcp remove $n 2>&1 | Out-Null
    if ($LASTEXITCODE -eq 0) { Write-Host "codex: removed $n (disabled)" } else { Fail-Sync "codex: could not remove disabled $n" }
  }

  # ---------- VS Code (workspace file, inside the repo: no credential may land here) ----------
  $vsPath = Join-Path $Repo '.vscode\mcp.json'
  $vs = if (Test-Path $vsPath) { Get-Content $vsPath -Raw | ConvertFrom-Json } else { [pscustomobject]@{ servers = [pscustomobject]@{}; inputs = @() } }
  if (-not $vs.servers) { $vs | Add-Member -NotePropertyName servers -NotePropertyValue ([pscustomobject]@{}) }
  $keepEnv = @('JAVA_HOME', 'ANDROID_HOME', 'MAESTRO_CLI_NO_ANALYTICS')
  foreach ($n in $enabledNames) {
    $s = $servers[$n]
    $venv = [ordered]@{}
    if ($s.env) { foreach ($k in $keepEnv) { if ($s.env.Keys -contains $k) { $venv[$k] = $s.env[$k] } } }
    $entry = if ($s.transport -eq 'stdio') {
      [ordered]@{ type = 'stdio'; command = $s.command; args = @($s.args); env = $venv }
    } else {
      $hh = [ordered]@{}
      if ($s.headers) {
        if (-not $s.headerEnv) { Fail-Sync "vscode: $n has headers but the manifest declares no headerEnv placeholder — refusing to guess an env var" }
        else { foreach ($k in $s.headers.Keys) { $hh[$k] = $s.headerEnv[$k] } }
      }
      [ordered]@{ type = 'http'; url = $s.url; headers = $hh }
    }
    $vs.servers | Add-Member -NotePropertyName $n -NotePropertyValue ([pscustomobject]$entry) -Force
  }
  foreach ($n in $disabledNames) {
    if ($vs.servers.PSObject.Properties.Name -contains $n) { $vs.servers.PSObject.Properties.Remove($n) }
  }
  Write-Json $vsPath $vs

  # ---------- DSH (cmd.exe /d /c wrapper + refresh API) ----------
  $dshPath = Join-Path $HOME '.dsh\dsh-mcp.json'
  $dsh = if (Test-Path $dshPath) { Get-Content $dshPath -Raw | ConvertFrom-Json } else { [pscustomobject]@{ version = 1; servers = [pscustomobject]@{} } }
  if (-not $dsh.servers) { $dsh | Add-Member -NotePropertyName servers -NotePropertyValue ([pscustomobject]@{}) }
  foreach ($n in $servers.Keys) {
    $s = $servers[$n]
    $old = $dsh.servers.$n
    # Built from scratch: a stale env/url/headers key from a previous shape must not survive.
    $o = [ordered]@{}
    if ($old -and $old.disabledTools) { $o.disabledTools = @($old.disabledTools) } else { $o.disabledTools = @() }
    if ($old -and $old.toolCallTimeoutMs) { $o.toolCallTimeoutMs = $old.toolCallTimeoutMs } else { $o.toolCallTimeoutMs = 120000 }
    if ($old -and $old.failOnStartupError) { $o.failOnStartupError = $old.failOnStartupError } else { $o.failOnStartupError = $false }
    $o.transport = $s.transport
    $o.enabled = [bool]$s.enabled
    if ($s.transport -eq 'stdio') {
      $cmd = [string]$s.command
      if ($cmd -match '\s') { $cmd = "`"$cmd`"" }   # cmd.exe /c needs quotes around spaced paths
      $o.command = 'cmd.exe'
      $o.args = @('/d', '/c', $cmd) + @($s.args)
      if ($s.env) { $o.env = $s.env } else { $o.env = [ordered]@{} }
      $o.cwd = ''
    } else {
      $o.url = $s.url
      # Disabled server: never blank a credential the user already pasted. They are told to add the
      # key first and flip enabled afterwards, so a sync running in between must not erase it.
      $o.headers = if ($s.headers) { $s.headers } elseif (-not $s.enabled -and $old -and $old.headers) { $old.headers } else { [ordered]@{} }
    }
    $dsh.servers | Add-Member -NotePropertyName $n -NotePropertyValue ([pscustomobject]$o) -Force
  }
  Write-Json $dshPath $dsh

  if (-not $DryRun) {
    $dshUrl = Get-DshBaseUrl
    if (-not $dshUrl) {
      Warn 'DSH API not reachable — file written but not reloaded. Use Sync config & refresh status in Plugins > Built-in plugin configuration > MCP console.'
    } else {
      try {
        Invoke-RestMethod -Method Post -Uri "$dshUrl/api/dsh-mcp-console/refresh" -ContentType 'application/json' -Body '{}' -TimeoutSec 30 | Out-Null
        $after = Invoke-RestMethod "$dshUrl/api/dsh-mcp-console/servers" -TimeoutSec 30
        foreach ($n in $enabledNames) {
          $row = @($after.servers | Where-Object { $_.name -eq $n })
          if ($row.Count -eq 0) { Fail-Sync "dsh: $n missing after refresh"; continue }
          $r = $row[0]
          if ($r.error) { Fail-Sync "dsh: $n error: $($r.error)" }
          elseif ($r.status -notin @('running', 'connected')) { Fail-Sync "dsh: $n status $($r.status)" }
          else { Write-Host "dsh: $n $($r.status)" }
        }
        foreach ($n in $disabledNames) {
          $row = @($after.servers | Where-Object { $_.name -eq $n })
          if ($row.Count -eq 0) { Warn "dsh: disabled $n not listed (declared but absent)" } else { Write-Host "dsh: $n $($row[0].status) (disabled)" }
        }
        if (@($after.storeErrors).Count -gt 0) { Fail-Sync "dsh storeErrors: $(@($after.storeErrors) -join '; ')" }
      } catch {
        Fail-Sync "dsh refresh/verify failed at $dshUrl`: $($_.Exception.Message) (use Sync config & refresh status in the MCP console)"
      }
    }
  }

  # Credential-bearing configs and their backups: keep the newest 3 and disable inheritance on each
  # (the host default is an inherited Authenticated Users:Modify).
  if (-not $DryRun) {
    foreach ($f in @($claudeJson, $codexToml, $dshPath, $curPath)) {
      if (-not $f -or -not (Test-Path $f)) { continue }
      Prune-Backups $f 3
      Protect-CredentialFile $f
      $leaf = Split-Path $f -Leaf
      Get-ChildItem (Split-Path $f -Parent) -Filter "$leaf.bak-*" -File -ErrorAction SilentlyContinue |
        ForEach-Object { Protect-CredentialFile $_.FullName }
    }
  }
}

# =============================================================== skills
if ($Skills -and -not $Verify) {
  foreach ($t in $Tc.skills.targets) {
    if (-not (Test-Path $t)) { New-Item -ItemType Directory -Force -Path $t | Out-Null; Write-Host "created skill root: $t" }
  }
  $plan = Get-SkillPlan
  Write-Host "== skills: $($plan.Count) canonical =="
  Sync-SupportLinks
  foreach ($k in $plan.Keys) { Sync-SkillLink $k $plan[$k] }
}

if ($failures.Count -gt 0) {
  Write-Host "sync-agents: $($failures.Count) failure(s)" -ForegroundColor Red
  $failures | ForEach-Object { Write-Host "  - $_" }
  exit 1
}
if ($Verify) {
  Write-Host ("verify: {0} ok, {1} warn, {2} fail" -f $passes, $warns.Count, $failures.Count)
}
Write-Host 'sync-agents: done'
