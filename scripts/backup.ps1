param([int]$KeepDays = 7)
# Nightly local backup: Postgres dump + every named volume, into D:\lab-data\backups\staging.
$ErrorActionPreference = 'Stop'
$stamp = Get-Date -Format 'yyyyMMdd-HHmm'
$out = 'D:\lab-data\backups\staging'
New-Item -ItemType Directory -Force -Path $out | Out-Null

# 1. logical database dump (all roles + all databases)
$dump = Join-Path $out "pg-$stamp.sql.gz"
docker exec postgres pg_dumpall -U postgres --clean --if-exists 2>$null |
    ForEach-Object { "$_" } | Out-String |
    ForEach-Object { [IO.File]::WriteAllText("$out\pg-$stamp.sql", $_) }
& "$env:SystemRoot\System32\tar.exe" -czf $dump -C $out "pg-$stamp.sql"
Remove-Item "$out\pg-$stamp.sql" -Force
Write-Host "db  -> $dump ($([math]::Round((Get-Item $dump).Length/1KB)) KB)"

# 2. named volume tarballs
$vols = (docker volume ls --format '{{.Name}}') | Where-Object { $_ -match '^(core|work|heavy)_' -and $_ -notmatch 'caddy_config|_pgdata$' }
foreach ($v in $vols) {
    $tar = Join-Path $out "vol-$v-$stamp.tar.gz"
    docker run --rm -v "${v}:/data:ro" -v "D:/lab-data/backups/staging:/backup" alpine:3.20 `
        tar czf "/backup/$(Split-Path $tar -Leaf)" -C /data . | Out-Null
    Write-Host "vol -> $tar ($([math]::Round((Get-Item $tar).Length/1KB)) KB)"
}

# 3. prune old
Get-ChildItem $out -File | Where-Object { $_.LastWriteTime -lt (Get-Date).AddDays(-$KeepDays) } | Remove-Item -Force
Write-Host "done: $($vols.Count) volumes + 1 dump, kept $KeepDays days"
