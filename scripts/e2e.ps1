<#
.SYNOPSIS
  One runner for the lab's web, desktop and Android automation. Host-side only.
.DESCRIPTION
  -Verify   versions + MCP registration + live DSH status (no UI; writes no run dir or summary —
            version probes may still touch tool caches)
  -Web      Playwright suite against the live Caddy vhosts (real CA verification, Allure results)
  -Desktop  agent-desktop UIA smoke; SKIPs instead of touching a Notepad the user has open
  -Android  opt-in: boot/reuse a device, Maestro flow, Appium/UiAutomator2 session
  -Report   single-file Allure report; fails on zero results or any failed/broken test
  -All      everything: verify + web + desktop + Android + report
.EXAMPLE
  pwsh -File C:\lab\scripts\e2e.ps1 -Verify
  pwsh -File C:\lab\scripts\e2e.ps1 -Web -Report
#>
[CmdletBinding()]
param(
  [switch]$Verify,
  [switch]$Web,
  [switch]$Desktop,
  [switch]$Android,
  [switch]$All,
  [switch]$Report,
  [switch]$KeepEmulator,
  [int]$KeepDays = 14
)

$ErrorActionPreference = 'Stop'
$Root     = 'C:\lab'
$LabTools = Join-Path $env:LOCALAPPDATA 'Programs\lab-tools'
$Sdk      = Join-Path $env:LOCALAPPDATA 'Android\Sdk'
$E2ERoot  = 'D:\lab-data\reports\e2e'
$Run      = Join-Path $E2ERoot (Get-Date -Format 'yyyyMMdd-HHmmss')
$Avd      = 'Pixel_8_API35'   # Pixel 8 / API 35: both Maestro and UiAutomator2 work; API 36 breaks Appium, API 34 is unbootable here
$Summary  = Join-Path $Run 'summary.json'

# One manifest, one origin resolution (scripts/lib-agent-env.ps1) — shared with sync-agents.ps1.
. (Join-Path $Root 'scripts\lib-agent-env.ps1')
$Toolchain = try { Get-AgentToolchain -Repo $Root } catch { Write-Warning "manifest: $($_.Exception.Message)"; $null }
$DshUrl    = Get-DshBaseUrl

if ($All) { $Verify = $true; $Web = $true; $Desktop = $true; $Android = $true; $Report = $true }
if (-not ($Verify -or $Web -or $Desktop -or $Android)) { $Verify = $true }
# -Verify alone must write no run dir, summary.json or retention prune (probes may touch tool caches).
$VerifyOnly = $Verify -and -not ($Web -or $Desktop -or $Android -or $Report)

# Ambient state first: what a fresh session actually sees (before we inject tool paths).
$ambientMaestro = Get-Command maestro -ErrorAction SilentlyContinue
$ambientJava = Get-Command java -ErrorAction SilentlyContinue

# process-local env so nothing depends on a new shell
$env:JAVA_HOME    = Join-Path $LabTools 'jdk21'
$env:ANDROID_HOME = $Sdk
$env:ANDROID_SDK_ROOT = $Sdk
$env:PATH = @(
  (Join-Path $LabTools 'jdk21\bin'),
  (Join-Path $LabTools 'maestro\bin'),
  (Join-Path $Sdk 'platform-tools'),
  (Join-Path $Sdk 'emulator'),
  $env:PATH
) -join ';'
# The running shell can predate an install (winget writes the User PATH, not this process).
# Probe what a fresh terminal would see, or a just-installed tool reports as missing forever.
$userPath = [Environment]::GetEnvironmentVariable('PATH', 'User')
if ($userPath) { $env:PATH = "$env:PATH;$userPath" }
$RootCa = 'D:\lab-data\exports\root.crt'
if (Test-Path $RootCa) { $env:NODE_EXTRA_CA_CERTS = $RootCa } else { Remove-Item Env:NODE_EXTRA_CA_CERTS -ErrorAction SilentlyContinue }

if (-not $VerifyOnly) {
  New-Item -ItemType Directory -Force -Path $Run, "$Run\allure-results", "$Run\android", "$Run\desktop", "$Run\test-results" | Out-Null
  $env:ALLURE_RESULTS_DIR = "$Run\allure-results"
  $env:PLAYWRIGHT_OUTPUT_DIR = "$Run\test-results"
  $env:E2E_OUT = "$Run\android"
}

$results = [System.Collections.Generic.List[object]]::new()
function Record($name, $status, $detail) {
  $results.Add([pscustomobject]@{ Suite = $name; Result = $status; Detail = $detail })
  Write-Host ("[{0}] {1} — {2}" -f $status, $name, $detail)
}
function Save-Summary([string]$status) {
  [pscustomobject]@{
    status = $status
    run    = $Run
    started = $script:startedAt
    finished = (Get-Date).ToString('o')
    results = @($results)
  } | ConvertTo-Json -Depth 6 | Set-Content $Summary -Encoding utf8
}
$script:startedAt = (Get-Date).ToString('o')
if (-not $VerifyOnly) { Save-Summary 'running' }

function Get-CmdVersion([string]$cmd, [string[]]$cmdArgs) {
  if (-not (Get-Command $cmd -ErrorAction SilentlyContinue)) { return $null }
  try {
    $global:LASTEXITCODE = -1
    $out = @(& $cmd @cmdArgs 2>&1)
    # A probe that fails is not a version string: a broken required tool must not record PASS.
    if ($LASTEXITCODE -ne 0 -and $LASTEXITCODE -ne -1) { return $null }
    $line = @($out | Where-Object { $_ } | Select-Object -First 1)
    if ($line.Count -gt 0) { ([string]$line[0]).Trim() } else { $null }
  } catch { $null }
}

function Stop-Tree([int]$processId) {
  if (-not $processId) { return }
  & taskkill /T /F /PID $processId 2>&1 | Out-Null
  if (Get-Process -Id $processId -ErrorAction SilentlyContinue) { Stop-Process -Id $processId -Force -ErrorAction SilentlyContinue }
}

function Test-PortOpen([int]$port) {
  try { $c = [System.Net.Sockets.TcpClient]::new(); $c.Connect('127.0.0.1', $port); $c.Close(); $true } catch { $false }
}

# Run sections; a throw becomes a FAIL row instead of killing the run silently.
function Invoke-Section([string]$name, [scriptblock]$body) {
  try { & $body }
  catch { Record $name 'FAIL' $_.Exception.Message }
}

try {
  # ---------------------------------------------------------------- verify
  if ($Verify) {
    Write-Host "`n== verify =="
    Invoke-Section 'verify' {
      # CLI probes come from config/agents/toolchain.json — one list, no second copy here.
      if ($Toolchain) {
        foreach ($k in $Toolchain.cli) {
          $v = Get-CmdVersion $k.command @($k.args)
          $status = if ($v) { 'PASS' } elseif ($k.required) { 'FAIL' } else { 'WARN' }
          Record "tool:$($k.name)" $status $(if ($v) { $v } else { if ($k.required) { 'required, not on PATH' } else { 'optional, not installed' } })
        }
      } else {
        Record 'tool:manifest' 'FAIL' 'config/agents/toolchain.json missing or invalid'
      }
      # A fresh terminal inherits the User PATH; this run injects tool dirs itself.
      Record 'tool:ambient-path' $(if ($ambientJava -and $ambientMaestro) {'PASS'} else {'WARN'}) `
        "java=$(if($ambientJava){'yes'}else{'no'}) maestro=$(if($ambientMaestro){'yes'}else{'no'}) (User env has both; open a new terminal to inherit)"

      $adb = Join-Path $Sdk 'platform-tools\adb.exe'
      $emu = Join-Path $Sdk 'emulator\emulator.exe'
      Record 'tool:android-sdk' $(if ((Test-Path $adb) -and (Test-Path $emu)) {'PASS'} else {'FAIL'}) $Sdk
      Record 'tool:chrome' $(if (Test-Path 'C:\Program Files\Google\Chrome\Application\chrome.exe') {'PASS'} else {'FAIL'}) 'chrome'
      Record 'tool:android-studio' $(if (Test-Path 'C:\Program Files\Android\Android Studio\bin\studio64.exe') {'PASS'} else {'FAIL'}) 'android studio'
      $avdIni = Join-Path $HOME ".android\avd\$Avd.ini"
      Record "avd:$Avd" $(if (Test-Path $avdIni) {'PASS'} else {'FAIL'}) $avdIni
      $drivers = (& appium driver list --installed 2>&1 | Out-String)
      $driverLine = @($drivers -split "`n" | Where-Object { $_ -match 'uiautomator2' } | Select-Object -First 1)
      Record 'appium:uiautomator2' $(if ($drivers -match 'uiautomator2') {'PASS'} else {'FAIL'}) ([string]$driverLine).Trim()
      $pw = (& npx --yes playwright --version 2>&1 | Out-String).Trim()
      Record 'playwright' $(if ($pw -match '\d+\.\d+\.\d+') {'PASS'} else {'FAIL'}) $pw

      # MCP + skills: driven by the manifest, so a server or a skill cannot be verified in one
      # agent and forgotten in another.
      if ($Toolchain) {
        $enabled  = @($Toolchain.servers.PSObject.Properties | Where-Object { $_.Value.enabled } | ForEach-Object { $_.Name })
        $disabled = @($Toolchain.servers.PSObject.Properties | Where-Object { -not $_.Value.enabled } | ForEach-Object { $_.Name })
        $craph = & claude mcp list 2>&1 | Out-String
        $cx    = & codex mcp list 2>&1 | Out-String

        $curPath = Join-Path $HOME '.cursor\mcp.json'
        $curNames = @()
        if (Test-Path $curPath) {
          try { $curNames = @((Get-Content $curPath -Raw | ConvertFrom-Json).mcpServers.PSObject.Properties.Name) } catch { Record 'mcp:cursor-file' 'FAIL' "invalid $curPath" }
        } else { Record 'mcp:cursor-file' 'FAIL' "missing $curPath" }

        $vsNames = @()
        $vsPath = Join-Path $Root '.vscode\mcp.json'
        if (Test-Path $vsPath) {
          try { $vsNames = @((Get-Content $vsPath -Raw | ConvertFrom-Json).servers.PSObject.Properties.Name) } catch { Record 'mcp:vscode-file' 'FAIL' "invalid $vsPath" }
        } else { Record 'mcp:vscode-file' 'FAIL' "missing $vsPath" }

        foreach ($s in $enabled) {
          $line = @($craph -split "`n" | Where-Object { $_ -match "(?m)^\s*$([regex]::Escape($s)):" } | Select-Object -First 1)
          $okClaude = $line.Count -gt 0 -and ($line[0] -match 'Connected')
          Record "mcp:claude:$s" $(if ($okClaude) {'PASS'} else {'FAIL'}) $(if ($line.Count) { ([string]$line[0]).Trim() } else { 'not registered' })

          $srvDef = $Toolchain.servers.$s
          $expectCodex = ($srvDef.transport -eq 'stdio') -or ($null -ne $srvDef.codex)
          if ($expectCodex) {
            Record "mcp:codex:$s" $(if ($cx -match "(?m)^$([regex]::Escape($s))\s") {'PASS'} else {'FAIL'}) 'registered'
          } else {
            Record "mcp:codex:$s" 'WARN' 'streamable-http: no codex bridge declared, so it is not registered there'
          }

          Record "mcp:cursor:$s" $(if ($curNames -contains $s) {'PASS'} else {'FAIL'}) 'present'
          Record "mcp:vscode:$s" $(if ($vsNames -contains $s) {'PASS'} else {'FAIL'}) 'present'
        }

        foreach ($s in $disabled) {
          $seen = @()
          if ($craph -match "(?m)^\s*$([regex]::Escape($s)):") { $seen += 'claude' }
          if ($cx -match "(?m)^$([regex]::Escape($s))\s") { $seen += 'codex' }
          if ($curNames -contains $s) { $seen += 'cursor' }
          if ($vsNames -contains $s) { $seen += 'vscode' }
          Record "mcp:disabled:$s" $(if ($seen.Count -eq 0) {'PASS'} else {'FAIL'}) $(if ($seen.Count) { "still registered: $($seen -join ', ')" } else { 'absent everywhere' })
        }

        foreach ($u in $Toolchain.unmanaged) {
          $present = switch ($u.agent) {
            'claude' { $craph -match "(?m)^\s*$([regex]::Escape($u.server)):" }
            'codex'  { $cx -match "(?m)^$([regex]::Escape($u.server))\s" }
            'cursor' { $curNames -contains $u.server }
            default  { $false }
          }
          if ($present) { Record "mcp:unmanaged:$($u.agent):$($u.server)" 'WARN' 'agent-local, not owned by the manifest' }
        }

        # skills: every canonical skill junctioned into every agent root
        $plan = [ordered]@{}
        foreach ($r in @($Toolchain.skills.labOwnedRoot, $Toolchain.skills.thirdPartyRoot)) {
          if (-not (Test-Path $r)) { continue }
          foreach ($d in Get-ChildItem $r -Directory -Force) {
            $src = Resolve-SkillSource $d
            if (-not $plan.Contains($d.Name)) { $plan[$d.Name] = $src }
          }
        }
        $bad = @()
        foreach ($n in $plan.Keys) {
          foreach ($t in $Toolchain.skills.targets) {
            $link = Join-Path $t $n
            $it = Get-Item $link -Force -ErrorAction SilentlyContinue
            $ok = $false
            if ($it) {
              if ($it.FullName -eq $plan[$n]) { $ok = $true }
              elseif ($it.LinkType -in @('Junction', 'SymbolicLink')) { $ok = ((Resolve-SkillSource $it) -eq $plan[$n]) }
            }
            if (-not $ok) { $bad += "$n@$($t.Replace($env:USERPROFILE, '~'))" }
          }
        }
        Record 'skills' $(if ($bad.Count -eq 0) {'PASS'} else {'FAIL'}) $(if ($bad.Count) { $bad[0..([Math]::Min(5, $bad.Count - 1))] -join ', ' } else { "$($plan.Count) skills x $($Toolchain.skills.targets.Count) roots" })

        # pack-level references/ and agents/ that skills reach with ../../ paths
        $badSupport = @()
        foreach ($s in @($Toolchain.skills.support)) {
          if (-not $s) { continue }
          $want = [System.IO.Path]::GetFullPath([string]$s.source)
          foreach ($t in @($s.targets)) {
            $it = Get-Item $t -Force -ErrorAction SilentlyContinue
            if (-not $it) { $badSupport += "missing $t"; continue }
            if ($it.LinkType -notin @('Junction', 'SymbolicLink')) { $badSupport += "not a link $t"; continue }
            if ((Resolve-SkillSource $it) -cne $want) { $badSupport += "wrong target $t" }
          }
        }
        if (@($Toolchain.skills.support).Count -gt 0) {
          Record 'skills-support' $(if ($badSupport.Count -eq 0) {'PASS'} else {'FAIL'}) $(if ($badSupport.Count) { $badSupport -join ', ' } else { "$(@($Toolchain.skills.support).Count) pack file links resolve" })
        }

        $stitchKey = [Environment]::GetEnvironmentVariable('STITCH_API_KEY', 'User')
        Record 'mcp:stitch-key' $(if ($stitchKey) {'PASS'} else {'WARN'}) 'STITCH_API_KEY must be set in the User environment'
      }

      # live DSH status (its own reload owns reality; the file alone proves nothing)
      if (-not $DshUrl) {
        Record 'dsh:api' 'WARN' 'DSH API not reachable (closed?) — live MCP status unknown'
      } else {
        try {
          $dsh = Invoke-RestMethod "$DshUrl/api/dsh-mcp-console/servers" -TimeoutSec 10
          if ($Toolchain) {
            foreach ($s in $enabled) {
              $row = @($dsh.servers | Where-Object { $_.name -eq $s })
              $okDsh = $row.Count -gt 0 -and -not $row[0].error -and $row[0].status -in @('running', 'connected')
              Record "dsh:$s" $(if ($okDsh) {'PASS'} else {'FAIL'}) $(if ($row.Count) { "$($row[0].status) $($row[0].error)" } else { 'missing' })
            }
          }
          Record 'dsh:store-errors' $(if (@($dsh.storeErrors).Count -eq 0) {'PASS'} else {'FAIL'}) (@($dsh.storeErrors) -join '; ')
        } catch { Record 'dsh:api' 'WARN' "request failed at $DshUrl — live MCP status unknown" }
      }
    }
  }

  # ---------------------------------------------------------------- web
  if ($Web) {
    Write-Host "`n== web =="
    Invoke-Section 'web' {
      Push-Location $Root
      try {
        $global:LASTEXITCODE = -1
        $out = & npx playwright test 2>&1 | Out-String
        $code = $global:LASTEXITCODE
        $out | Set-Content "$Run\web.log" -Encoding utf8
        $allureCount = @(Get-ChildItem $env:ALLURE_RESULTS_DIR -File -Filter '*-result.json' -ErrorAction SilentlyContinue).Count
        if ($code -eq 0 -and $allureCount -gt 0) {
          Record 'web:suite' 'PASS' "playwright tests/web (allure results: $allureCount)"
        } else {
          $tail = ($out -split "`n" | Where-Object { $_ -match 'failed|Error|✘' } | Select-Object -First 3) -join ' | '
          Record 'web:suite' 'FAIL' ("exit=$code allureResults=$allureCount " + $tail)
        }
      } finally { Pop-Location }
    }
  }

  # ---------------------------------------------------------------- desktop
  if ($Desktop) {
    Write-Host "`n== desktop =="
    Invoke-Section 'desktop' {
      $global:LASTEXITCODE = -1
      $out = & pwsh -NoProfile -File (Join-Path $Root 'tests\desktop\desktop.ps1') -OutDir "$Run\desktop" 2>&1 | Out-String
      $code = $global:LASTEXITCODE
      $out | Set-Content "$Run\desktop.log" -Encoding utf8
      $out.Trim() -split "`n" | ForEach-Object { Write-Host "  $_" }
      $detail = (@($out -split "`n" | Where-Object { $_ -match '^(PASS|FAIL|SKIP)' } | Select-Object -First 1) -as [string]).Trim()
      switch ($code) {
        0 { Record 'desktop:suite' 'PASS' $detail }
        2 { Record 'desktop:suite' 'SKIP' $detail }
        default { Record 'desktop:suite' 'FAIL' "exit=$code $detail" }
      }
    }
  }

  # ---------------------------------------------------------------- android (opt-in)
  if ($Android) {
    Write-Host "`n== android =="
    $adbExe = Join-Path $Sdk 'platform-tools\adb.exe'
    $emuExe = Join-Path $Sdk 'emulator\emulator.exe'
    $ourPids = [System.Collections.Generic.List[int]]::new()
    $script:owned = $false
    $script:serial = $null
    $script:flow = $null
    $script:appium = $null

    try {
      function Get-Devices {
        @((& $adbExe devices 2>&1) | Where-Object { $_ -match '^(emulator-\d+)\s+(device|offline|unauthorized|booting)' } |
          ForEach-Object { $p = $_ -split '\s+'; [pscustomobject]@{ serial = $p[0]; state = $p[1] } })
      }

      # ----- emulator (inline try/catch: a throw here must not abort the cleanup below)
      try {
        $devices = Get-Devices
        $present = @($devices | Where-Object { $_.serial -match '^emulator-' })
        if ($present.Count -gt 0) {
          # A device is already there: never start a second emulator on the same AVD, never kill it.
          $script:serial = $present[0].serial
          if ($present[0].state -ne 'device') {
            & $adbExe -s $script:serial reconnect offline 2>&1 | Out-Null
            for ($i = 0; $i -lt 6; $i++) {
              Start-Sleep -Seconds 5
              if ((Get-Devices | Where-Object serial -eq $script:serial).state -eq 'device') { break }
            }
          }
          $boot = (& $adbExe -s $script:serial shell getprop sys.boot_completed 2>&1 | Out-String).Trim()
          if ($boot -ne '1') { throw "$script:serial is $($present[0].state) and never reports boot_completed (pre-existing device; left untouched)" }
          Record 'android:emulator' 'PASS' "reused running $script:serial (not ours; will not be killed)"
          $script:flow = Join-Path $Root 'tests\android\flows\settings-reuse.yaml'
        } else {
          $attempts = @(
            @{ tag = 'auto-gpu'; args = @('-avd', $Avd, '-no-snapshot', '-no-audio', '-no-boot-anim', '-gpu', 'auto'); secs = 240 },
            @{ tag = 'swiftshader'; args = @('-avd', $Avd, '-no-snapshot', '-no-audio', '-no-boot-anim', '-gpu', 'swiftshader_indirect'); secs = 180 }
          )
          foreach ($a in $attempts) {
            if ($script:serial) { break }
            Write-Host "booting AVD $Avd [$($a.tag)] up to $($a.secs)s"
            $emuProc = Start-Process -FilePath $emuExe -ArgumentList $a.args -WindowStyle Minimized -PassThru -ErrorAction Stop
            $ourPids.Add($emuProc.Id)
            $deadline = (Get-Date).AddSeconds($a.secs)
            while ((Get-Date) -lt $deadline) {
              Start-Sleep -Seconds 5
              $d = Get-Devices | Where-Object { $_.serial -match '^emulator-' -and $_.state -eq 'device' } | Select-Object -First 1
              if ($d) {
                $boot = (& $adbExe -s $d.serial shell getprop sys.boot_completed 2>&1 | Out-String).Trim()
                if ($boot -eq '1') { $script:serial = $d.serial; $script:owned = $true; break }
              }
            }
            if (-not $script:serial) { Stop-Tree $emuProc.Id; $ourPids.Remove($emuProc.Id) | Out-Null; Start-Sleep -Seconds 3 }
          }
          if ($script:serial) {
            Record 'android:emulator' 'PASS' "booted $script:serial (owned by this run)"
            $script:flow = Join-Path $Root 'tests\android\flows\settings-smoke.yaml'
          } else {
            throw "boot_completed not reached (auto GPU + swiftshader). Try: emulator -avd $Avd -wipe-data, then -accel off"
          }
        }
      } catch { Record 'android:emulator' 'FAIL' $_.Exception.Message }

      # UiAutomator2 9.2.1 does not reliably install its settings helper on this host (sessions then
      # fail with "Activity class io.appium.settings/.Settings does not exist"). Install it ourselves
      # on an emulator we own; on a reused device we never install anything.
      if ($script:serial -and $script:owned) {
        $settingsApk = @(Get-ChildItem "$HOME\.appium\node_modules\appium-uiautomator2-driver" -Recurse -Filter 'settings_apk-debug.apk' -ErrorAction SilentlyContinue | Select-Object -First 1)
        if ($settingsApk.Count -gt 0) {
          $inst = & $adbExe -s $script:serial install -r -g $settingsApk[0].FullName 2>&1 | Out-String
          Record 'android:settings-apk' $(if ($inst -match 'Success') {'PASS'} else {'FAIL'}) ($inst.Trim())
        } else { Record 'android:settings-apk' 'WARN' 'settings_apk-debug.apk not found in the uiautomator2 driver' }
      }

      if ($script:serial -and $script:flow) {
        $env:ANDROID_DEVICE = $script:serial

        try {
          $mOutDir = "$Run\android\maestro"
          New-Item -ItemType Directory -Force -Path $mOutDir | Out-Null
          $xml = "$Run\android\maestro.xml"
          $global:LASTEXITCODE = -1
          $mout = & maestro --device $script:serial test --test-output-dir $mOutDir --format JUNIT --output $xml $script:flow 2>&1 | Out-String
          $mexit = $global:LASTEXITCODE
          $mout | Set-Content "$Run\android\maestro.log" -Encoding utf8
          $png = @(Get-ChildItem $mOutDir -Recurse -File -Filter 'settings-smoke*.png' -ErrorAction SilentlyContinue)
          if ($mexit -eq 0 -and (Test-Path $xml) -and $png.Count -gt 0) {
            Record 'android:maestro' 'PASS' "$(Split-Path $script:flow -Leaf) on $script:serial (junit + $($png.Count) screenshot)"
          } else {
            $errs = (@($mout -split "`n" | Where-Object { $_ -match 'FAILED|Assertion|Error' } | Select-Object -First 2) -join ' | ')
            Record 'android:maestro' 'FAIL' ("exit=$mexit junit=$(Test-Path $xml) png=$($png.Count) " + $errs)
          }
        } catch { Record 'android:maestro' 'FAIL' $_.Exception.Message }

        try {
          if (Test-PortOpen 4723) { throw 'port 4723 already in use (another Appium?) — refusing to hijack and kill it' }
          $appiumCmd = Join-Path $env:APPDATA 'npm\appium.cmd'
          if (-not (Test-Path $appiumCmd)) { throw "appium.cmd not found at $appiumCmd" }
          $script:appium = Start-Process -FilePath $appiumCmd -ArgumentList @('--port', '4723', '--log-level', 'info') `
            -RedirectStandardOutput "$Run\android\appium.log" -RedirectStandardError "$Run\android\appium.err.log" -PassThru -WindowStyle Hidden
          $ready = $false
          for ($i = 0; $i -lt 40; $i++) {
            Start-Sleep -Seconds 1
            try { $r = Invoke-RestMethod 'http://127.0.0.1:4723/status' -TimeoutSec 2; if ($r.value.ready) { $ready = $true; break } } catch { }
          }
          if (-not $ready) { throw 'appium server not ready on 4723' }
          $global:LASTEXITCODE = -1
          $out = & node (Join-Path $Root 'tests\android\appium-smoke.mjs') 2>&1 | Out-String
          $aexit = $global:LASTEXITCODE
          $out | Set-Content "$Run\android\appium-smoke.log" -Encoding utf8
          $line = (@($out -split "`n" | Where-Object { $_ } | Select-Object -Last 1) -as [string]).Trim()
          if ($aexit -eq 0) { Record 'android:appium' 'PASS' $line }
          else { Record 'android:appium' 'FAIL' ("exit=$aexit " + $line) }
        } catch { Record 'android:appium' 'FAIL' $_.Exception.Message }
      }
    } finally {
      if ($script:appium) {
        Stop-Tree $script:appium.Id
        for ($i = 0; $i -lt 10 -and (Test-PortOpen 4723); $i++) { Start-Sleep -Seconds 1 }
        if (Test-PortOpen 4723) { Write-Warning 'appium still listening on 4723 after cleanup' }
      }
      if ($script:owned -and $script:serial -and -not $KeepEmulator) {
        & $adbExe -s $script:serial emu kill 2>&1 | Out-Null
        for ($i = 0; $i -lt 15; $i++) {
          Start-Sleep -Seconds 1
          if (-not (Get-Process -Name 'qemu-system-x86_64', 'emulator' -ErrorAction SilentlyContinue)) { break }
        }
      }
      if ($script:owned -and -not $KeepEmulator) { foreach ($p in $ourPids) { Stop-Tree $p } }
    }
  }

  # ---------------------------------------------------------------- report
  if ($Report) {
    Write-Host "`n== report =="
    Invoke-Section 'report' {
      $resultFiles = @(Get-ChildItem $env:ALLURE_RESULTS_DIR -File -Filter '*-result.json' -ErrorAction SilentlyContinue)
      if ($resultFiles.Count -eq 0) { throw "no test results in $env:ALLURE_RESULTS_DIR — run -Web first" }
      $bad = 0
      foreach ($f in $resultFiles) {
        try { if ((Get-Content $f.FullName -Raw | ConvertFrom-Json).status -in @('failed', 'broken')) { $bad++ } } catch { $bad++ }
      }
      Push-Location $Root
      try {
        $global:LASTEXITCODE = -1
        $rout = & allure generate $env:ALLURE_RESULTS_DIR --clean --single-file -o "$Run\allure-report" 2>&1 | Out-String
        $rexit = $global:LASTEXITCODE
        $rout | Set-Content "$Run\allure.log" -Encoding utf8
        $html = "$Run\allure-report\index.html"
        if ($rexit -ne 0 -or -not (Test-Path $html) -or (Get-Item $html).Length -lt 100000) { throw "allure generate failed (exit=$rexit)" }
        if ($bad -gt 0) { throw "$bad of $($resultFiles.Count) results failed/broken — report is not evidence of success" }
        Record 'report:allure' 'PASS' "$html ($($resultFiles.Count) results, $([math]::Round((Get-Item $html).Length/1KB)) KB)"
      } finally { Pop-Location }
    }
  }
} catch {
  Record 'runner' 'FAIL' $_.Exception.Message
} finally {
  $fails = @($results | Where-Object { $_.Result -eq 'FAIL' })
  $warns = @($results | Where-Object { $_.Result -eq 'WARN' })
  $skips = @($results | Where-Object { $_.Result -eq 'SKIP' })

  if (-not $VerifyOnly) {
    # retention: keep the newest runs, never touch diagnostics/manual
    try {
      $cut = (Get-Date).AddDays(-$KeepDays)
      Get-ChildItem $E2ERoot -Directory -ErrorAction SilentlyContinue |
        Where-Object { $_.Name -match '^\d{8}-\d{6}$' -and $_.LastWriteTime -lt $cut } |
        ForEach-Object { Remove-Item $_.FullName -Recurse -Force -ErrorAction SilentlyContinue }
    } catch { Write-Warning "retention: $($_.Exception.Message)" }
    Save-Summary $(if ($fails.Count -gt 0) { 'failed' } elseif ($skips.Count -gt 0) { 'passed-with-skips' } else { 'passed' })
  }

  Write-Host "`n== summary $(if ($VerifyOnly) { '(verify only, nothing written)' } else { "($Run)" }) =="
  $results | Format-Table -AutoSize | Out-String | Write-Host
  Write-Host ("PASS {0}  WARN {1}  SKIP {2}  FAIL {3}" -f @($results | Where-Object Result -eq 'PASS').Count, $warns.Count, $skips.Count, $fails.Count)
  if ($fails.Count -gt 0) { exit 1 }
  exit 0
}









