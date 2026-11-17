<#
.SYNOPSIS
  Render config/agents/mcp-servers.json into every installed agent, and link the shared skill.
.DESCRIPTION
  Single source of truth -> Claude Code (user scope), Cursor (~/.cursor/mcp.json),
  Codex (via `codex mcp`), VS Code (C:\lab\.vscode\mcp.json), DSH (~/.dsh/dsh-mcp.json +
  refresh API). Unmanaged entries are preserved. Idempotent (stable key order).

  Safety: preflight before any write; backup every file it or a CLI mutates (repo backups go to
  %LOCALAPPDATA%\Programs\lab-tools\agent-backups); restore on failed write; a server whose
  secret source cannot be resolved aborts the run instead of being written without its headers;
  secret values are redacted from any message. Exit 1 if any target failed.
.EXAMPLE
  pwsh -File C:\lab\scripts\sync-agents.ps1 -Mcp -Skills
  pwsh -File C:\lab\scripts\sync-agents.ps1 -Mcp -DryRun
#>
[CmdletBinding()]
param(
  [switch]$Mcp,
  [switch]$Skills,
  [switch]$DryRun
)

$ErrorActionPreference = 'Stop'
if (-not $Mcp -and -not $Skills) { $Mcp = $true; $Skills = $true }

$Repo      = 'C:\lab'
$ConfigDir = Join-Path $Repo 'config\agents'
$Src       = Get-Content (Join-Path $ConfigDir 'mcp-servers.json') -Raw | ConvertFrom-Json
$LabTools  = Join-Path $env:LOCALAPPDATA 'Programs\lab-tools'
$Android   = Join-Path $env:LOCALAPPDATA 'Android\Sdk'
$Stamp     = Get-Date -Format 'yyyyMMdd-HHmmss'
$failures  = [System.Collections.Generic.List[string]]::new()
$secrets   = [System.Collections.Generic.List[string]]::new()

function Expand-Tpl([string]$s) {
  if (-not $s) { return $s }
  $s.Replace('{{LAB_TOOLS}}', $LabTools).Replace('{{ANDROID_SDK}}', $Android)
}

# Never echo a credential: replace every known secret value in a message.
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

function Backup($path) {
  if (-not (Test-Path $path)) { return $null }
  if ($path.StartsWith($Repo, [StringComparison]::OrdinalIgnoreCase)) {
    # A timestamped .bak inside the repo is clutter and one slip from being committed.
    $rel = $path.Substring($Repo.Length).TrimStart('\')
    $b = Join-Path (Join-Path $LabTools 'agent-backups') ("$rel.$Stamp.bak")
    New-Item -ItemType Directory -Force -Path (Split-Path $b) | Out-Null
  } else {
    $b = "$path.bak-$Stamp"
  }
  Copy-Item $path $b -Force
  Write-Host "backup: $b"
  $b
}

function Write-Json($path, $obj) {
  $text = $obj | ConvertTo-Json -Depth 20
  $null = $text | ConvertFrom-Json   # validate before replacing
  if ($DryRun) { Write-Host "DRY  write $path"; return }
  if ((Test-Path $path) -and ((Get-Content $path -Raw).Trim() -eq $text.Trim())) {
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

# Secret headers are never stored in the repo. They come from DSH, the one place that owns them.
function Get-StitchHeaders {
  $dsh = Join-Path $HOME '.dsh\dsh-mcp.json'
  if (-not (Test-Path $dsh)) { return @{} }
  $j = Get-Content $dsh -Raw | ConvertFrom-Json
  $h = $j.servers.stitch.headers
  if (-not $h) { return @{} }
  $o = [ordered]@{}
  $h.PSObject.Properties | ForEach-Object { $o[$_.Name] = $_.Value; $secrets.Add([string]$_.Value) }
  $o
}

$stitchHeaders = Get-StitchHeaders

# ---------- preflight: nothing is written unless every target can work ----------
if ($Mcp) {
  foreach ($c in 'claude', 'codex') {
    if (-not (Get-Command $c -ErrorAction SilentlyContinue)) { throw "sync-agents: missing CLI '$c'" }
  }
}

# ---------- canonical server objects ----------
$servers = [ordered]@{}
foreach ($p in $Src.servers.PSObject.Properties) {
  $s = $p.Value
  $e = [ordered]@{ name = $p.Name; transport = $s.transport; enabled = [bool]$s.enabled }
  if ($s.command) { $e.command = Expand-Tpl $s.command }
  if ($s.transport -eq 'stdio') {
    # always an array: an absent args field used to render as [null]
    $e.args = @($s.args | Where-Object { $_ -ne $null } | ForEach-Object { Expand-Tpl $_ })
  }
  if ($s.env) {
    $envH = [ordered]@{}
    $s.env.PSObject.Properties | ForEach-Object { $envH[$_.Name] = Expand-Tpl $_.Value }
    $e.env = $envH
  }
  if ($s.url) { $e.url = $s.url }
  if ($s.headerSource) {
    if (-not $stitchHeaders -or $stitchHeaders.Count -eq 0) {
      # Writing {} here would destroy the only copy of the credential.
      throw "sync-agents: $($p.Name) declares headerSource but no headers were found in DSH — refusing to write an unauthenticated server"
    }
    $e.headers = $stitchHeaders
  }
  # a stdio command that does not exist registers a server that dies at handshake
  if ($e.transport -eq 'stdio') {
    $cmd = [string]$e.command
    if ($cmd -and -not (Test-Path $cmd) -and -not (Get-Command $cmd -ErrorAction SilentlyContinue)) {
      Fail-Sync "$($p.Name): command not found ($cmd) — server would fail at startup"
    }
  }
  $servers[$p.Name] = $e
}
$managedNames = @($servers.Keys | Sort-Object)

if ($Mcp) {
  Write-Host "== MCP: $($servers.Count) managed servers =="

  # ---------- Claude Code (user scope) ----------
  $claudeJson = Join-Path $HOME '.claude.json'
  Backup $claudeJson | Out-Null
  $claudeBackup = "$claudeJson.bak-$Stamp"
  foreach ($n in $managedNames) {
    $s = $servers[$n]
    if ($s.transport -eq 'stdio') {
      $j = @{ type = 'stdio'; command = $s.command; args = @($s.args); env = $(if ($s.env) { $s.env } else { @{} }) } | ConvertTo-Json -Compress -Depth 10
    } else {
      $j = @{ type = 'http'; url = $s.url; headers = $(if ($s.headers) { $s.headers } else { @{} }) } | ConvertTo-Json -Compress -Depth 10
    }
    if ($DryRun) { Write-Host "DRY  claude add $n"; continue }
    & claude mcp remove $n -s user 2>&1 | Out-Null
    # shortcut: the JSON (with the header value) is an argv string, visible in local process listings.
    # Acceptable on this single-user host; to change that, write ~/.claude.json directly.
    $LASTEXITCODE = -1
    $out = & claude mcp add-json $n $j -s user 2>&1 | Out-String
    if ($LASTEXITCODE -ne 0) {
      if (Test-Path $claudeBackup) { Copy-Item $claudeBackup $claudeJson -Force }
      Fail-Sync "claude: $n failed (entry restored): $(Redact $out.Trim())"
    } else { Write-Host "claude: $n" }
  }

  # ---------- Cursor (secret rendered as an env placeholder, like VS Code) ----------
  $curPath = Join-Path $HOME '.cursor\mcp.json'
  $cur = if (Test-Path $curPath) { Get-Content $curPath -Raw | ConvertFrom-Json } else { [pscustomobject]@{ mcpServers = [pscustomobject]@{} } }
  if (-not $cur.mcpServers) { $cur | Add-Member -NotePropertyName mcpServers -NotePropertyValue ([pscustomobject]@{}) }
  foreach ($n in $managedNames) {
    $s = $servers[$n]
    $entry = if ($s.transport -eq 'stdio') {
      [ordered]@{ command = $s.command; args = @($s.args); env = $(if ($s.env) { $s.env } else { @{} }) }
    } else {
      $hh = [ordered]@{}
      if ($s.headers) { foreach ($k in $s.headers.Keys) { $hh[$k] = '${env:STITCH_API_KEY}' } }
      [ordered]@{ url = $s.url; headers = $hh }
    }
    $cur.mcpServers | Add-Member -NotePropertyName $n -NotePropertyValue ([pscustomobject]$entry) -Force
  }
  Write-Json $curPath $cur

  # ---------- Codex (CLI only; config.toml stays owned by codex) ----------
  $codexToml = Join-Path $HOME '.codex\config.toml'
  Backup $codexToml | Out-Null
  $codexBackup = "$codexToml.bak-$Stamp"
  foreach ($n in $managedNames) {
    $s = $servers[$n]
    if ($s.transport -ne 'stdio') {
      # `codex mcp add` has no arbitrary-header flag (only --bearer-token-env-var), so an
      # authenticated HTTP server would 401 forever.
      Write-Host "codex: $n SKIPPED (streamable-http needs arbitrary headers codex cannot set)"
      continue
    }
    if ($DryRun) { Write-Host "DRY  codex add $n"; continue }
    & codex mcp remove $n 2>&1 | Out-Null
    $a = @('mcp', 'add', $n)
    if ($s.env) { foreach ($k in $s.env.Keys) { $a += @('--env', "$k=$($s.env[$k])") } }
    $a += '--'; $a += $s.command; if ($s.args) { $a += @($s.args) }
    $LASTEXITCODE = -1
    $out = & codex @a 2>&1 | Out-String
    if ($LASTEXITCODE -ne 0) {
      if (Test-Path $codexBackup) { Copy-Item $codexBackup $codexToml -Force }
      Fail-Sync "codex: $n failed (config restored): $(Redact $out.Trim())"
    } else { Write-Host "codex: $n" }
  }

  # ---------- VS Code (workspace file, inside the repo: no credential may land here) ----------
  $vsPath = Join-Path $Repo '.vscode\mcp.json'
  $vs = if (Test-Path $vsPath) { Get-Content $vsPath -Raw | ConvertFrom-Json } else { [pscustomobject]@{ servers = [pscustomobject]@{}; inputs = @() } }
  if (-not $vs.servers) { $vs | Add-Member -NotePropertyName servers -NotePropertyValue ([pscustomobject]@{}) }
  $keepEnv = @('JAVA_HOME', 'ANDROID_HOME', 'MAESTRO_CLI_NO_ANALYTICS')
  foreach ($n in $managedNames) {
    $s = $servers[$n]
    $venv = [ordered]@{}
    if ($s.env) { foreach ($k in $keepEnv) { if ($s.env.Keys -contains $k) { $venv[$k] = $s.env[$k] } } }
    $entry = if ($s.transport -eq 'stdio') {
      [ordered]@{ type = 'stdio'; command = $s.command; args = @($s.args); env = $venv }
    } else {
      $hh = [ordered]@{}
      if ($s.headers) { foreach ($k in $s.headers.Keys) { $hh[$k] = '${env:STITCH_API_KEY}' } }
      [ordered]@{ type = 'http'; url = $s.url; headers = $hh }
    }
    $vs.servers | Add-Member -NotePropertyName $n -NotePropertyValue ([pscustomobject]$entry) -Force
  }
  Write-Json $vsPath $vs

  # ---------- DSH (cmd.exe /d /c wrapper + refresh API) ----------
  $dshPath = Join-Path $HOME '.dsh\dsh-mcp.json'
  $dsh = if (Test-Path $dshPath) { Get-Content $dshPath -Raw | ConvertFrom-Json } else { [pscustomobject]@{ version = 1; servers = [pscustomobject]@{} } }
  if (-not $dsh.servers) { $dsh | Add-Member -NotePropertyName servers -NotePropertyValue ([pscustomobject]@{}) }
  foreach ($n in $managedNames) {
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
      $o.headers = $s.headers
    }
    $dsh.servers | Add-Member -NotePropertyName $n -NotePropertyValue ([pscustomobject]$o) -Force
  }
  Write-Json $dshPath $dsh

  if (-not $DryRun) {
    try {
      Invoke-RestMethod -Method Post -Uri 'http://127.0.0.1:64371/api/dsh-mcp-console/refresh' -ContentType 'application/json' -Body '{}' -TimeoutSec 30 | Out-Null
      $after = Invoke-RestMethod 'http://127.0.0.1:64371/api/dsh-mcp-console/servers' -TimeoutSec 30
      foreach ($n in $managedNames) {
        $row = @($after.servers | Where-Object { $_.name -eq $n })
        if ($row.Count -eq 0) { Fail-Sync "dsh: $n missing after refresh"; continue }
        $r = $row[0]
        if ($r.error) { Fail-Sync "dsh: $n error: $($r.error)" }
        elseif ($r.status -notin @('running', 'connected', 'disabled')) { Fail-Sync "dsh: $n status $($r.status)" }
        else { Write-Host "dsh: $n $($r.status)" }
      }
      if (@($after.storeErrors).Count -gt 0) { Fail-Sync "dsh storeErrors: $(@($after.storeErrors) -join '; ')" }
    } catch {
      Fail-Sync "dsh refresh/verify failed: $($_.Exception.Message) (use Sync config & refresh status in the MCP console)"
    }
  }
}

if ($Skills) {
  $skillSrc = Join-Path $Repo 'skills\lab-automation'
  foreach ($t in @((Join-Path $HOME '.agents\skills'), (Join-Path $HOME '.claude\skills'), (Join-Path $HOME '.cursor\skills'), (Join-Path $HOME '.codex\skills'))) {
    $link = Join-Path $t 'lab-automation'
    if (-not (Test-Path $t)) { Write-Host "skip (no dir): $t"; continue }
    # A broken junction makes Test-Path false and New-Item throw; resolve it first.
    $existing = Get-Item $link -Force -ErrorAction SilentlyContinue
    if ($existing) {
      if ($existing.LinkType -eq 'Junction' -or $existing.LinkType -eq 'SymbolicLink') {
        if ($existing.Target -eq $skillSrc) { Write-Host "exists: $link"; continue }
        if ($DryRun) { Write-Host "DRY  relink $link"; continue }
        [System.IO.Directory]::Delete($link)  # removes the link, not the target
      } else {
        Write-Host "exists (real dir, left alone): $link"; continue
      }
    }
    if ($DryRun) { Write-Host "DRY  junction $link -> $skillSrc"; continue }
    try {
      New-Item -ItemType Junction -Path $link -Target $skillSrc -ErrorAction Stop | Out-Null
      Write-Host "linked: $link"
    } catch {
      Fail-Sync "junction $link failed: $($_.Exception.Message)"
    }
  }
}

if ($failures.Count -gt 0) {
  Write-Host "sync-agents: $($failures.Count) failure(s)" -ForegroundColor Red
  $failures | ForEach-Object { Write-Host "  - $_" }
  exit 1
}
Write-Host 'sync-agents: done'

