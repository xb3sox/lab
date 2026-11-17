# Desktop smoke via agent-desktop (UIA tree). Needs an interactive, unlocked session.
# Exit codes: 0 = PASS, 2 = SKIP (unsafe to run now), 1 = FAIL. scripts/e2e.ps1 maps them.
# Safety rules: only a Notepad window this run created is touched; a pre-existing Notepad means
# SKIP, because targeting by app name can bind to the user's unsaved document.
param([string]$OutDir = 'D:\lab-data\reports\e2e\desktop')

$ErrorActionPreference = 'Stop'
New-Item -ItemType Directory -Force -Path $OutDir | Out-Null

function Fail($m) { Write-Output "FAIL desktop: $m"; exit 1 }
function Skip($m) { Write-Output "SKIP desktop: $m"; exit 2 }
function Step($m) { Write-Output "step: $m" }

# Returns the raw JSON envelope text (never an array: an empty array would collapse to $null).
function Get-WindowJson {
  try { return (agent-desktop list-windows --app Notepad.exe 2>&1 | Out-String) } catch { return $null }
}
function Parse-Windows([string]$raw) {
  if (-not $raw) { return @() }
  try { return @(($raw | ConvertFrom-Json).data | Where-Object { $_ }) } catch { return @() }
}

try {
  $preRaw = Get-WindowJson
  if (-not $preRaw) { Skip 'cannot enumerate windows (agent-desktop failed)' }
  $pre = Parse-Windows $preRaw
  if ($pre.Count -gt 0) { Skip "$($pre.Count) Notepad window(s) already open — refusing to touch user data" }
  $preIds = @($pre | ForEach-Object { $_.id })

  $launch = agent-desktop launch Notepad.exe --no-attach --timeout 20000 2>&1 | Out-String
  $lj = try { $launch | ConvertFrom-Json } catch { $null }
  if (-not ($lj -and $lj.ok)) { Fail "launch not ok: $launch" }
  $procId = $lj.data.pid
  Step "notepad launched pid=$procId"

  # Our window = a window id that did not exist before launch.
  $win = $null
  for ($i = 0; $i -lt 15 -and -not $win; $i++) {
    Start-Sleep -Seconds 1
    $win = @(Parse-Windows (Get-WindowJson) | Where-Object { $preIds -notcontains $_.id }) | Select-Object -First 1
  }
  if (-not $win) { Fail 'no new Notepad window appeared (launch may have merged into another instance)' }
  Step "window $($win.id) '$($win.title)'"

  $snap = agent-desktop snapshot --window-id $win.id --include-bounds -i --compact 2>&1 | Out-String
  $json = try { $snap | ConvertFrom-Json } catch { $null }
  if (-not ($json -and $json.ok)) { Fail "snapshot not ok: $($snap.Substring(0,[Math]::Min(300,$snap.Length)))" }
  $snap | Set-Content "$OutDir\notepad-snapshot.json" -Encoding utf8
  Step "snapshot ok refs=$($json.data.ref_count)"
  if (-not ($json.data.tree.role -eq 'window')) { Fail 'snapshot root is not a window' }

  $png = Join-Path $OutDir 'notepad.png'
  $null = agent-desktop screenshot $png --window-id $win.id 2>&1 | Out-String
  if (-not (Test-Path $png) -or (Get-Item $png).Length -lt 1000) { Fail 'screenshot not written' }
  Step "screenshot ok $([math]::Round((Get-Item $png).Length/1KB)) KB"

  # Close that window only, through its own ref (never `close-app`, which quits every Notepad).
  $stack = [System.Collections.Generic.Stack[object]]::new()
  $stack.Push($json.data.tree)
  $closeRef = $null
  while ($stack.Count -gt 0 -and -not $closeRef) {
    $n = $stack.Pop()
    if ($n.role -eq 'button' -and $n.name -eq 'Close' -and $n.ref_id) { $closeRef = $n.ref_id; break }
    foreach ($c in @($n.children)) { if ($c) { $stack.Push($c) } }
  }
  if (-not $closeRef) { Fail 'no Close button in our window snapshot' }
  $clicked = agent-desktop click $closeRef 2>&1 | Out-String
  $cj = try { $clicked | ConvertFrom-Json } catch { $null }
  if (-not ($cj -and $cj.ok)) { Fail "close click failed: $($clicked.Substring(0,[Math]::Min(200,$clicked.Length)))" }

  $closed = $false
  for ($i = 0; $i -lt 8 -and -not $closed; $i++) {
    Start-Sleep -Seconds 1
    $closed = -not (@(Parse-Windows (Get-WindowJson) | Where-Object { $_.id -eq $win.id }).Count -gt 0)
  }
  if (-not $closed) { Fail "window $($win.id) still open after Close click" }
  Step 'our notepad window closed'

  Write-Output 'PASS desktop'
  exit 0
} catch {
  Fail $_.Exception.Message
}

