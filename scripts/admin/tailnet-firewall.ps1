#Requires -RunAsAdministrator
# Allow tailnet devices to reach exactly two things on this host: DNS (53/udp) and Caddy (443/tcp).
# Idempotent. Do NOT use -Protocol Any: that also opens SMB 445/139/135, which are currently blocked.
# Peer source is restricted to the Tailscale CGNAT range (100.64.0.0/10).
$rules = @(
    @{ Name = 'lab-tailnet-dns';   Proto = 'UDP'; Port = 53  },
    @{ Name = 'lab-tailnet-https'; Proto = 'TCP'; Port = 443 }
)
foreach ($r in $rules) {
    if (Get-NetFirewallRule -DisplayName $r.Name -ErrorAction SilentlyContinue) {
        Write-Host "rule '$($r.Name)' already present."
        continue
    }
    New-NetFirewallRule -DisplayName $r.Name -Direction Inbound -InterfaceAlias 'Tailscale' `
        -Action Allow -Profile Private -Protocol $r.Proto -LocalPort $r.Port `
        -RemoteAddress 100.64.0.0/10 `
        -Description "lab platform: tailnet $($r.Proto)/$($r.Port) only" | Out-Null
    Write-Host "added $($r.Name) ($($r.Proto)/$($r.Port), remote 100.64.0.0/10)."
}
# remove the earlier any-port rule if it was ever created
if (Get-NetFirewallRule -DisplayName 'lab-tailnet-in' -ErrorAction SilentlyContinue) {
    Remove-NetFirewallRule -DisplayName 'lab-tailnet-in'
    Write-Host 'removed the old any-port rule lab-tailnet-in.'
}
Get-NetFirewallRule -DisplayName 'lab-tailnet-*' | Select-Object DisplayName,Enabled,Direction,Action,Profile
