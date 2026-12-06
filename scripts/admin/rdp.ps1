#Requires -RunAsAdministrator
# Remote Desktop: who may connect, plus hardening. Idempotent; run elevated.
#   -Mode TailnetOnly (default) RDP only from tailnet peers (100.64.0.0/10)
#   -Mode LanOnly               RDP only from the local Wi-Fi /24
#   -Mode Disable               RDP off
# When RDP stays on: NLA + TLS + high encryption, 5-try/15-min lockout, warnings for autologon and BitLocker.
param([ValidateSet('Disable', 'LanOnly', 'TailnetOnly')][string]$Mode = 'TailnetOnly')

$ts = 'HKLM:\System\CurrentControlSet\Control\Terminal Server'
if ($Mode -eq 'Disable') {
    Set-ItemProperty $ts -Name fDenyTSConnections -Value 1
    Write-Host 'RDP disabled.'
    exit 0
}

$scope = '100.64.0.0/10'
if ($Mode -eq 'LanOnly') {
    $lan = (Get-NetIPAddress -AddressFamily IPv4 -InterfaceAlias 'Wi-Fi' -ErrorAction SilentlyContinue).IPAddress
    if (-not $lan) { throw 'no Wi-Fi IPv4 address found' }
    $scope = ($lan -replace '\.\d+$', '.0') + '/24'
}
Set-ItemProperty $ts -Name fDenyTSConnections -Value 0
foreach ($r in Get-NetFirewallRule -Group '@FirewallAPI.dll,-28752' -ErrorAction SilentlyContinue) {
    Set-NetFirewallRule -Name $r.Name -RemoteAddress $scope
}

$rdpTcp = "$ts\WinStations\RDP-Tcp"
Set-ItemProperty $rdpTcp -Name UserAuthentication -Value 1   # NLA
Set-ItemProperty $rdpTcp -Name SecurityLayer -Value 2        # TLS only
Set-ItemProperty $rdpTcp -Name MinEncryptionLevel -Value 3   # high
net accounts /lockoutthreshold:5 /lockoutduration:15 /lockoutwindow:15 | Out-Null

$wl = Get-ItemProperty 'HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion\Winlogon'
if ($wl.AutoAdminLogon -eq '1' -or $wl.DefaultPassword) { Write-Warning 'autologon is configured: remove AutoAdminLogon/DefaultPassword' }
$bl = Get-BitLockerVolume -MountPoint 'C:' -ErrorAction SilentlyContinue
if ($bl -and $bl.ProtectionStatus -ne 'On') { Write-Warning 'BitLocker is off on C: (Enable-BitLocker -MountPoint C: -EncryptionMethod XtsAes256 -TpmProtector)' }

Write-Host "RDP on, restricted to $scope, hardened."
