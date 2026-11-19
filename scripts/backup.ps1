param([int]$KeepDays = 7)
# Nightly local backup: Postgres logical dump + named volume tarballs.
# Fails loudly: any docker/tar error stops the run and sets a non-zero exit.
$ErrorActionPreference = 'Stop'
function Assert-Exit([string]$what) {
    if ($LASTEXITCODE -ne 0) { throw "$what failed (exit $LASTEXITCODE)" }
}

$stamp = Get-Date -Format 'yyyyMMdd-HHmm'
$out = 'D:\lab-data\backups\staging'
New-Item -ItemType Directory -Force -Path $out | Out-Null

# 1. logical dump: consistent, restorable without the container.
#    Written inside the container then copied out: PowerShell redirection
#    re-encodes the stream and corrupts the dump (verified by restore drill).
$sql = Join-Path $out "pg-$stamp.sql"
docker exec postgres pg_dumpall -U postgres --clean --if-exists -f /tmp/lab-dump.sql
Assert-Exit 'pg_dumpall'
docker cp postgres:/tmp/lab-dump.sql $sql
Assert-Exit 'copy dump'
docker exec postgres rm -f /tmp/lab-dump.sql
if ((Get-Item $sql).Length -lt 1000) { throw "dump suspiciously small: $((Get-Item $sql).Length) bytes" }
if (-not ((Get-Content $sql -TotalCount 3) -join ' ' -match 'PostgreSQL database cluster dump')) { throw 'dump header missing' }
$dump = "$out\pg-$stamp.sql.gz"
& "$env:SystemRoot\System32\tar.exe" -czf $dump -C $out "pg-$stamp.sql"
Assert-Exit 'tar dump'
Remove-Item $sql -Force
Write-Host "db  -> $dump ($([math]::Round((Get-Item $dump).Length/1KB)) KB)"

# 2. volume tarballs. pgdata is skipped on purpose: a live Postgres data dir
#    tars inconsistently. Restore path is the logical dump above.
$vols = (docker volume ls --format '{{.Name}}') |
    Where-Object { $_ -match '^(core|work|heavy)_' -and $_ -notmatch 'caddy_config|_pgdata$' }
foreach ($v in $vols) {
    $name = "vol-$v-$stamp.tar.gz"
    docker run --rm -v "${v}:/data:ro" -v "D:/lab-data/backups/staging:/backup" alpine:3.20 tar czf "/backup/$name" -C /data .
    Assert-Exit "tar $v"
    Write-Host "vol -> $out\$name ($([math]::Round((Get-Item "$out\$name").Length/1KB)) KB)"
}

# 3. host directories that are not Docker volumes.
#    Two caches are excluded on purpose (both re-downloadable, both were most of the staging size):
#    D:\lab-data\whisper (ggml-small.bin, 465 MB) and D:\lab-data\open-webui\cache (embedding
#    models, 888 MB - also the dir that made the nightly tar fail with "Cannot stat" mid-write).
#    For open-webui only webui.db (+ uploads/vector_db) matters.
foreach ($dir in @('D:\lab-data\temporal', 'D:\lab-data\media\postiz',
        'D:\lab-data\objects\data', 'D:\lab-data\objects\meta',
        'D:\lab-data\media\content-factory', 'D:\lab-data\media\comfyui',
        'D:\lab-data\changedetection', 'D:\lab-data\phoenix',
        'D:\lab-data\perplexica', 'D:\lab-data\open-webui', 'D:\lab-data\media\twenty')) {
    if (Test-Path $dir) {
        $leaf = Split-Path $dir -Leaf
        $name = "dir-$leaf-$stamp.tar.gz"
        $exclude = @()
        if ($leaf -eq 'open-webui') { $exclude = @('--exclude', 'open-webui/cache') }
        & "$env:SystemRoot\System32\tar.exe" -czf "$out\$name" @exclude -C (Split-Path $dir -Parent) $leaf
        Assert-Exit "tar $dir"
        Write-Host "dir -> $out\$name"
    }
}
# 4. prune
Get-ChildItem $out -File | Where-Object { $_.LastWriteTime -lt (Get-Date).AddDays(-$KeepDays) } | Remove-Item -Force
Write-Host "done: $($vols.Count) volumes + 1 dump, kept $KeepDays days"
exit 0
