#Requires -RunAsAdministrator
# Remote Desktop is currently reachable from the tailnet: RDP is enabled for the Private profile
# and the Tailscale interface is Private. Pick one:
#   -Mode Disable  (default) turn RDP off
#   -Mode LanOnly  keep RDP, but only from the LAN subnet
param([ValidateSet('Disable','LanOnly')][string]$Mode = 'Disable')

$ts = 'HKLM:\System\CurrentControlSet\Control\Terminal Server'
if ($Mode -eq 'Disable') {
    Set-ItemProperty $ts -Name fDenyTSConnections -Value 1
    Write-Host 'RDP disabled (fDenyTSConnections=1).'
} else {
    $lan = (Get-NetIPAddress -AddressFamily IPv4 -InterfaceAlias 'Wi-Fi' -ErrorAction SilentlyContinue).IPAddress
    if (-not $lan) { throw 'no Wi-Fi IPv4 address found; pass the subnet manually' }
    $subnet = ($lan -replace '\.\d+$', '.0') + '/24'
    Set-ItemProperty $ts -Name fDenyTSConnections -Value 0
    foreach ($r in Get-NetFirewallRule -Group '@FirewallAPI.dll,-28752' -ErrorAction SilentlyContinue) {
        Set-NetFirewallRule -Name $r.Name -RemoteAddress $subnet
    }
    Write-Host "RDP kept, restricted to $subnet."
}
(Get-ItemProperty $ts).fDenyTSConnections
