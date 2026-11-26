#Requires -RunAsAdministrator
# Remote Desktop is reachable from the tailnet today: RDP is enabled for the Private profile and the
# Tailscale interface is Private. Pick a mode:
#   -Mode TailnetOnly (recommended) keep RDP, only tailnet devices (100.64.0.0/10) may connect
#   -Mode LanOnly                   keep RDP, only the local LAN subnet may connect
#   -Mode Disable                   turn RDP off entirely
param([ValidateSet('Disable','LanOnly','TailnetOnly')][string]$Mode = 'TailnetOnly')

$ts = 'HKLM:\System\CurrentControlSet\Control\Terminal Server'
$rdpRules = Get-NetFirewallRule -Group '@FirewallAPI.dll,-28752' -ErrorAction SilentlyContinue

if ($Mode -eq 'Disable') {
    Set-ItemProperty $ts -Name fDenyTSConnections -Value 1
    Write-Host 'RDP disabled (fDenyTSConnections=1).'
} else {
    if ($Mode -eq 'LanOnly') {
        $lan = (Get-NetIPAddress -AddressFamily IPv4 -InterfaceAlias 'Wi-Fi' -ErrorAction SilentlyContinue).IPAddress
        if (-not $lan) { throw 'no Wi-Fi IPv4 address found' }
        $scope = ($lan -replace '\.\d+$', '.0') + '/24'
    } else {
        $scope = '100.64.0.0/10'   # Tailscale CGNAT range: tailnet peers only
    }
    Set-ItemProperty $ts -Name fDenyTSConnections -Value 0
    foreach ($r in $rdpRules) { Set-NetFirewallRule -Name $r.Name -RemoteAddress $scope }
    Write-Host "RDP kept, restricted to $scope."
}

(Get-ItemProperty $ts).fDenyTSConnections
$rdpRules | Select-Object DisplayName,Enabled,Direction,Action
