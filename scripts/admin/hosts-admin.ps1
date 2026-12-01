#Requires -RunAsAdministrator
# Point lab.internal hostnames at loopback. Idempotent. Add new names to $names.
$names = @(
    'kuma.lab.internal',
    'vault.lab.internal',
    'llm.lab.internal',
    'n8n.lab.internal',
    'factory.lab.internal',
    'lab.internal',
    'search.lab.internal',
    'chat.lab.internal',
    'postiz.lab.internal'
)
$hosts = "$env:SystemRoot\System32\drivers\etc\hosts"
$lines = @(Get-Content $hosts)
# Matches the bare `lab.internal` too (the old pattern missed it, so every run appended another copy).
$pattern = '^127\.0\.0\.1\s+((?:[a-z0-9-]+\.)*lab\.internal)\s*$'

# Drop lab entries that are no longer in $names and duplicate lab entries; keep everything else.
$seen = @{}
$dupes = 0
$kept = foreach ($line in $lines) {
    $m = [regex]::Match($line, $pattern, 'IgnoreCase')
    if ($m.Success) {
        $n = $m.Groups[1].Value.ToLower()
        if ($names -notcontains $n) { continue }
        if ($seen.ContainsKey($n)) { $dupes++; continue }
        $seen[$n] = $true
    }
    $line
}
# Detect presence by exact name, not substring: "lab.internal" is inside every other name.
$present = @($kept | ForEach-Object { $m = [regex]::Match($_, $pattern, 'IgnoreCase'); if ($m.Success) { $m.Groups[1].Value } })
$missing = @($names | Where-Object { $present -notcontains $_ })
$stale = @($lines | ForEach-Object { $m = [regex]::Match($_, $pattern, 'IgnoreCase'); if ($m.Success -and $names -notcontains $m.Groups[1].Value) { $m.Groups[1].Value } })

if (-not $missing -and -not $stale -and -not $dupes) {
    Write-Host 'all hosts entries present and no stale lab entries.'
} else {
    if ($stale) { Write-Host ("removed stale: " + ($stale -join ', ')) }
    if ($dupes) { Write-Host "removed $dupes duplicate lab entries" }
    $out = $kept
    foreach ($n in $missing) { $out += "127.0.0.1 $n" }
    Set-Content -Path $hosts -Value $out -Encoding utf8
    if ($missing) { Write-Host ("added: " + ($missing -join ', ')) }
}
Get-Content $hosts | Select-String 'lab.internal'

