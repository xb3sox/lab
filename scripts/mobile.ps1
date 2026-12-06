# Android automation and testing: Maestro flows (mobile/flows/*.yaml) over adb. Host-side only.
#   lab.ps1 mobile up [-Avd <name>] | devices | test [<flow>] [-Tags <t>] | studio | down
param(
    [Parameter(Position = 0)][ValidateSet('up', 'devices', 'test', 'studio', 'down')][string]$Action = 'devices',
    [Parameter(Position = 1)][string]$Flow = '',
    [string]$Avd = 'Pixel_8_API35',
    [string]$Tags = ''
)
$ErrorActionPreference = 'Stop'
$sdk = Join-Path $env:LOCALAPPDATA 'Android\Sdk'
$adb = Join-Path $sdk 'platform-tools\adb.exe'
$emulator = Join-Path $sdk 'emulator\emulator.exe'
$maestro = Join-Path $env:LOCALAPPDATA 'Programs\lab-tools\maestro\bin\maestro.bat'
$env:JAVA_HOME = Join-Path $env:LOCALAPPDATA 'Programs\lab-tools\jdk21'
$env:MAESTRO_CLI_NO_ANALYTICS = '1'
$env:Path = "$(Split-Path $adb);$env:JAVA_HOME\bin;$env:Path"
$flows = Join-Path $PSScriptRoot '..\mobile\flows' | Resolve-Path
foreach ($t in $adb, $maestro) { if (-not (Test-Path $t)) { throw "missing $t (see mobile/README.md)" } }

function Get-Devices { @(& $adb devices | Select-Object -Skip 1 | Where-Object { $_ -match '\tdevice$' } | ForEach-Object { ($_ -split '\t')[0] }) }

switch ($Action) {
    'devices' { & $adb devices -l; exit 0 }
    'up' {
        if ((Get-Devices).Count) { Write-Host "mobile: device already attached: $((Get-Devices) -join ', ')"; exit 0 }
        # Headless and throwaway: no window, no audio, no snapshot written back, GPU via the host card.
        Start-Process $emulator -ArgumentList "-avd $Avd -no-window -no-audio -no-boot-anim -no-snapshot-save -gpu host" -WindowStyle Hidden
        & $adb wait-for-device
        for ($i = 0; $i -lt 90; $i++) {
            if ((& $adb shell getprop sys.boot_completed 2>$null) -match '1') { Write-Host "mobile: $Avd booted"; exit 0 }
            Start-Sleep -Seconds 2
        }
        throw "mobile: $Avd did not finish booting in 3 min"
    }
    'down' {
        foreach ($d in Get-Devices | Where-Object { $_ -like 'emulator-*' }) { & $adb -s $d emu kill | Out-Null; Write-Host "mobile: stopped $d" }
        exit 0
    }
    'studio' { & $maestro studio; exit $LASTEXITCODE }
    'test' {
        if (-not (Get-Devices).Count) { throw 'mobile: no device. Run: lab.ps1 mobile up (or plug in a phone with USB debugging)' }
        $target = if ($Flow) { Join-Path $flows.Path "$($Flow -replace '\.ya?ml$', '').yaml" } else { $flows.Path }
        if (-not (Test-Path $target)) { throw "mobile: no flow $target" }
        $out = Join-Path 'D:\lab-data\reports\mobile' (Get-Date -Format 'yyyyMMdd-HHmmss')
        New-Item -ItemType Directory -Path $out -Force | Out-Null
        $a = @('test', $target, '--format', 'junit', '--output', (Join-Path $out 'junit.xml'), '--test-output-dir', $out)
        if ($Tags) { $a += @('--include-tags', $Tags) }
        & $maestro @a
        $code = $LASTEXITCODE
        Write-Host "mobile: exit $code, report $out"
        exit $code
    }
}
exit 0
