$ErrorActionPreference = 'Stop'
$log = 'C:\lab\scripts\set-pagefile-16g.log'
"start $(Get-Date -Format o)" | Set-Content $log
$size = [uint32]16384
try {
    $cs = Get-CimInstance Win32_ComputerSystem
    if ($cs.AutomaticManagedPagefile) {
        Set-CimInstance -InputObject $cs -Property @{ AutomaticManagedPagefile = $false }
        'automatic management: disabled' | Add-Content $log
    }
    $pf = Get-CimInstance Win32_PageFileSetting | Where-Object { $_.Name -like 'C:*' }
    if (-not $pf) {
        New-CimInstance -ClassName Win32_PageFileSetting -Property @{ Name = 'C:\pagefile.sys'; InitialSize = $size; MaximumSize = $size } | Out-Null
        'created pagefile setting 16384/16384' | Add-Content $log
    } else {
        Set-CimInstance -InputObject $pf -Property @{ InitialSize = $size; MaximumSize = $size }
        'updated pagefile setting 16384/16384' | Add-Content $log
    }
    Get-CimInstance Win32_PageFileSetting | ForEach-Object { "now: $($_.Name) init=$($_.InitialSize) max=$($_.MaximumSize)" } | Add-Content $log
    'OK (takes effect at next reboot)' | Add-Content $log
    exit 0
} catch {
    "ERROR: $($_.Exception.Message)" | Add-Content $log
    exit 1
}
