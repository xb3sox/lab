#Requires -RunAsAdministrator
# Allow tailnet devices to reach services and DNS on this host over the Tailscale interface.
# Idempotent. Needed because the Tailscale interface is a Private-profile network and the
# existing inbound allows (Node.js/Docker) are Public-profile, so peers would be blocked.
$rule = 'lab-tailnet-in'
if (Get-NetFirewallRule -DisplayName $rule -ErrorAction SilentlyContinue) {
    Write-Host "rule '$rule' already present."
} else {
    New-NetFirewallRule -DisplayName $rule -Direction Inbound -InterfaceAlias 'Tailscale' `
        -Action Allow -Profile Private -Protocol Any -Description 'lab platform: tailnet inbound (Caddy 443, lab-dns 53)' | Out-Null
    Write-Host "added inbound allow on the Tailscale interface."
}
Get-NetFirewallRule -DisplayName $rule | Select-Object DisplayName,Enabled,Direction,Action,Profile
