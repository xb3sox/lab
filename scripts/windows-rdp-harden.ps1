#Requires -RunAsAdministrator
# Harden RDP on this host before using it over the tailnet (security review, 2026-11-14).
# Run once per RDP-capable Windows host. Idempotent. Does NOT disable RDP.
$rdpTcp = 'HKLM:\SYSTEM\CurrentControlSet\Control\Terminal Server\WinStations\RDP-Tcp'

# NLA required (auth happens before the session exists) + TLS-only + strong encryption
Set-ItemProperty $rdpTcp -Name UserAuthentication  -Value 1
Set-ItemProperty $rdpTcp -Name SecurityLayer       -Value 2
Set-ItemProperty $rdpTcp -Name MinEncryptionLevel  -Value 3

# lockout: 5 bad passwords, 15 min window, 15 min lockout
net accounts /lockoutthreshold:5 /lockoutduration:15 /lockoutwindow:15 | Out-Null

# fail if someone configured autologon (a stored password defeats the point)
$winlogon = Get-ItemProperty 'HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion\Winlogon'
if ($winlogon.AutoAdminLogon -eq '1' -or $winlogon.DefaultPassword) {
    Write-Warning 'autologon is configured; remove AutoAdminLogon/DefaultPassword before relying on RDP'
}

# BitLocker is what makes a stolen laptop unreadable; only report, never silently enable
$bl = Get-BitLockerVolume -MountPoint 'C:' -ErrorAction SilentlyContinue
if ($bl -and $bl.ProtectionStatus -ne 'On') {
    Write-Warning 'BitLocker is off on C:. Enable it manually: Enable-BitLocker -MountPoint C: -EncryptionMethod XtsAes256 -TpmProtector'
}

Write-Host 'RDP hardening applied:'
Get-ItemProperty $rdpTcp | Select-Object UserAuthentication, SecurityLayer, MinEncryptionLevel
net accounts | Select-String 'Lockout'
Get-LocalGroupMember -Group 'Remote Desktop Users' -ErrorAction SilentlyContinue | Select-Object Name,ObjectClass
