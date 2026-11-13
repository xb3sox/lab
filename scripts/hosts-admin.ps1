#Requires -RunAsAdministrator
# Point lab.internal hostnames at loopback for desktop browser access.
$hosts = "$env:SystemRoot\System32\drivers\etc\hosts"
$block = @'
# --- lab platform ---
127.0.0.1 kuma.lab.internal
127.0.0.1 vault.lab.internal
# --- end lab platform ---
'@
$current = Get-Content $hosts -Raw
if ($current -match 'kuma\.lab\.internal') {
    Write-Host 'hosts entries already present.'
} else {
    Add-Content -Path $hosts -Value "`r`n$block"
    Write-Host 'hosts entries added.'
}
Get-Content $hosts | Select-String 'lab.internal'
