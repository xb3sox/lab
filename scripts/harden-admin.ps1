#Requires -RunAsAdministrator
# Restrict RDP to Tailscale only. One change, no side effects.
Set-NetFirewallRule -DisplayGroup 'Remote Desktop' -RemoteAddress 100.64.0.0/10
Get-NetFirewallRule -DisplayGroup 'Remote Desktop' |
    Select-Object DisplayName, Enabled, @{n='RemoteAddress';e={$_.RemoteAddress -join ','}} |
    Format-Table -Auto

# Revert: Set-NetFirewallRule -DisplayGroup 'Remote Desktop' -RemoteAddress Any
