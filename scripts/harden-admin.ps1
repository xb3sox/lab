#Requires -RunAsAdministrator
# Phase 1 hardening. Idempotent. Reversible (see bottom).
$ErrorActionPreference = 'Stop'

# 1. RDP: disable default LAN-open rules, allow only from Tailscale CGNAT range 100.64.0.0/10
Disable-NetFirewallRule -DisplayGroup 'Remote Desktop'
Get-NetFirewallRule -DisplayName 'RDP via Tailscale only' -ErrorAction SilentlyContinue | Remove-NetFirewallRule
New-NetFirewallRule -DisplayName 'RDP via Tailscale only' `
  -Direction Inbound -Action Allow -Protocol TCP -LocalPort 3389 `
  -RemoteAddress 100.64.0.0/10 -Profile Any | Out-Null

# 2. Never sleep/hibernate on AC (24/7 platform)
powercfg /change standby-timeout-ac 0
powercfg /change hibernate-timeout-ac 0

# 3. Apply new .wslconfig caps (warns: restarts Docker Desktop)
wsl --shutdown

Write-Host 'OK: RDP limited to Tailscale, sleep disabled on AC, WSL restarted.'
Write-Host ''
Write-Host 'Revert:'
Write-Host "  Enable-NetFirewallRule -DisplayGroup 'Remote Desktop'"
Write-Host "  Remove-NetFirewallRule -DisplayName 'RDP via Tailscale only'"
Write-Host "  powercfg /change standby-timeout-ac 30"
