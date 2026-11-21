<#
.SYNOPSIS
  Shared helpers for the agent toolchain. Dot-source; do not run.
.DESCRIPTION
  One manifest (config/agents/toolchain.json) and one DSH origin resolution, used by
  scripts/sync-agents.ps1 and scripts/e2e.ps1. Keeping both here is what stops the two
  scripts drifting apart on paths and ports (they did: 64371 hardcoded after the GUI moved
  to 65162).
#>

function Expand-AgentTokens {
  param($Node, [hashtable]$Map)

  if ($null -eq $Node) { return $Node }
  if ($Node -is [string]) {
    $s = $Node
    foreach ($k in $Map.Keys) { $s = $s.Replace($k, $Map[$k]) }
    return $s
  }
  if ($Node -is [System.Management.Automation.PSCustomObject]) {
    $o = [ordered]@{}
    foreach ($p in $Node.PSObject.Properties) { $o[$p.Name] = Expand-AgentTokens $p.Value $Map }
    return [pscustomobject]$o
  }
  if ($Node -is [System.Collections.IList]) {
    $a = @()
    foreach ($i in $Node) { $a += Expand-AgentTokens $i $Map }
    return $a
  }
  return $Node
}

function Get-AgentToolchain {
  param([string]$Repo = 'C:\lab')

  $path = Join-Path $Repo 'config\agents\toolchain.json'
  if (-not (Test-Path $path)) { throw "missing manifest: $path" }

  # Parse first, expand after: substituting paths into raw JSON text breaks its escapes.
  $tc = Get-Content $path -Raw | ConvertFrom-Json
  $map = @{
    '{{LAB}}'         = $Repo
    '{{LAB_TOOLS}}'   = (Join-Path $env:LOCALAPPDATA 'Programs\lab-tools')
    '{{ANDROID_SDK}}' = (Join-Path $env:LOCALAPPDATA 'Android\Sdk')
    '{{USERPROFILE}}' = $env:USERPROFILE
  }
  $tc = Expand-AgentTokens $tc $map
  if (-not $tc.servers) { throw "manifest has no servers: $path" }
  $tc
}

# The GUI origin moves between launches; never hardcode it again.
function Get-DshBaseUrl {
  param([int]$TimeoutSec = 3)

  $candidates = [System.Collections.Generic.List[string]]::new()
  if ($env:DSH_WEB_URL) { $candidates.Add($env:DSH_WEB_URL.TrimEnd('/')) }

  try {
    $ids = @(Get-Process -ErrorAction SilentlyContinue |
      Where-Object { $_.ProcessName -in @('DeepSeek Harness', 'deepseek-harness', 'dsh') } |
      Select-Object -ExpandProperty Id)
    if ($ids.Count -gt 0) {
      $ports = @(Get-NetTCPConnection -State Listen -ErrorAction SilentlyContinue |
        Where-Object { $_.OwningProcess -in $ids } |
        Select-Object -ExpandProperty LocalPort -Unique | Sort-Object)
      foreach ($p in $ports) { $candidates.Add("http://127.0.0.1:$p") }
    }
  } catch { }

  foreach ($c in $candidates) {
    try {
      $r = Invoke-RestMethod "$c/api/dsh-mcp-console/servers" -TimeoutSec $TimeoutSec
      if ($null -ne $r.servers) { return $c }
    } catch { }
  }
  $null
}

# Skill source of truth for one directory entry: a junction resolves to its real target,
# so links never point at another link. Untyped on purpose: a stray FILE with a skill's name
# in a target root must not throw a parameter-binding error.
function Resolve-SkillSource {
  param($Dir)

  if ($null -eq $Dir) { return $null }
  if ($Dir -isnot [System.IO.DirectoryInfo]) { return $Dir.FullName }
  if ($Dir.LinkType -in @('Junction', 'SymbolicLink')) {
    $t = @($Dir.Target)
    if ($t.Count -gt 0) {
      $raw = [string]$t[0]
      if ([System.IO.Path]::IsPathRooted($raw)) { return [System.IO.Path]::GetFullPath($raw) }
      return [System.IO.Path]::GetFullPath((Join-Path $Dir.Parent.FullName $raw))
    }
  }
  $Dir.FullName
}
