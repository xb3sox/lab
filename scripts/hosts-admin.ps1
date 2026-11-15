#Requires -RunAsAdministrator
# Point lab.internal hostnames at loopback. Idempotent. Add new names to $names.
$names = @(
    'kuma.lab.internal',
    'vault.lab.internal',
    'llm.lab.internal',
    'n8n.lab.internal',
    'comfy.lab.internal'
    'factory.lab.internal'
    'postiz.lab.internal'
    'lab.internal',
    'twenty.lab.internal',
    'search.lab.internal',
    'chat.lab.internal',
    'stats.lab.internal',
    'watch.lab.internal',
    'ask.lab.internal'
)
$hosts = "$env:SystemRoot\System32\drivers\etc\hosts"
$current = Get-Content $hosts -Raw
$missing = $names | Where-Object { $current -notmatch [regex]::Escape($_) }

if (-not $missing) {
    Write-Host 'all hosts entries already present.'
} else {
    Add-Content -Path $hosts -Value ("`r`n# --- lab platform ---")
    foreach ($n in $missing) { Add-Content -Path $hosts -Value "127.0.0.1 $n" }
    Write-Host ("added: " + ($missing -join ', '))
}
Get-Content $hosts | Select-String 'lab.internal'

