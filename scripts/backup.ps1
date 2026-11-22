param([int]$KeepDays = 7)
# Nightly local backup: Postgres logical dump + consistent SQLite copies + named volume tarballs
# + host-directory tarballs + the encrypted secrets archive + a portable git bundle.
# Fails loudly: any docker/tar error stops the run and sets a non-zero exit.
# scripts/backup-offsite.ps1 ships this staging directory off-host (restic, encrypted).
$ErrorActionPreference = 'Stop'
function Assert-Exit([string]$what) {
    if ($LASTEXITCODE -ne 0) { throw "$what failed (exit $LASTEXITCODE)" }
}

$stamp = Get-Date -Format 'yyyyMMdd-HHmm'
$out = 'D:\lab-data\backups\staging'
New-Item -ItemType Directory -Force -Path $out | Out-Null
$py = Join-Path $PSScriptRoot 'sqlite-backup.py'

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

# 1b. dump-time row counts: the restore drill compares against THESE, not against live
#     counters that legitimately move between 03:00 and the drill.
$counts = [ordered]@{
    stamp    = $stamp
    captured = (Get-Date).ToString('u')
    dbs      = ((docker exec postgres psql -U postgres -tAc "select datname from pg_database where datistemplate=false order by 1") -join ',').Trim()
    chunks   = ((docker exec postgres psql -U postgres -d factory -tAc "select count(*) from rag_chunks") -join '').Trim()
    sources  = ((docker exec postgres psql -U postgres -d factory -tAc "select count(*) from rag_sources") -join '').Trim()
    workflows = ((docker exec postgres psql -U n8n -d n8n -tAc "select count(*) from workflow_entity") -join '').Trim()
    vector   = ((docker exec postgres psql -U postgres -d factory -tAc "select extversion from pg_extension where extname='vector'") -join '').Trim()
}
$countsFile = Join-Path $out "counts-$stamp.json"
$counts | ConvertTo-Json | Set-Content -LiteralPath $countsFile -Encoding utf8
Write-Host "counts -> $countsFile (dbs=$($counts.dbs) chunks=$($counts.chunks) sources=$($counts.sources) workflows=$($counts.workflows))"

# 2. consistent SQLite copies. A live SQLite file tarred mid-write is a torn copy: copy the
#    db + wal + shm together in a throwaway container, VACUUM INTO one file, verify integrity,
#    then tar the result. The authoritative restore path for these stores is this tar.
$sqliteDir = Join-Path $out "_sqlite-$stamp"
New-Item -ItemType Directory -Force -Path $sqliteDir | Out-Null
$sqliteTargets = @(
    @{ Src = 'core_kumadata';     Db = 'kuma.db';     Out = 'kuma.db' },
    @{ Src = 'core_vaultdata';    Db = 'db.sqlite3';  Out = 'vaultwarden-db.sqlite3' },
    @{ Src = 'D:/lab-data/open-webui'; Db = 'webui.db'; Out = 'open-webui.db' }
)
foreach ($t in $sqliteTargets) {
    $mount = if ($t.Src -like 'D:/*') { "$($t.Src):/data:ro" } else { "$($t.Src):/data:ro" }
    docker run --rm -v $mount -v "${sqliteDir}:/out" -v "${py}:/sqlite-backup.py:ro" python:3.12-slim `
        python /sqlite-backup.py "/data/$($t.Db)" "/out/$($t.Out)" 2>&1 | ForEach-Object { Write-Host "  $_" }
    if ($LASTEXITCODE -ne 0) { throw "sqlite copy failed for $($t.Src)/$($t.Db)" }
}
$sqliteTar = "$out\sqlite-$stamp.tar.gz"
& "$env:SystemRoot\System32\tar.exe" -czf $sqliteTar -C (Split-Path $sqliteDir -Parent) (Split-Path $sqliteDir -Leaf)
Assert-Exit 'tar sqlite'
Remove-Item $sqliteDir -Recurse -Force
Write-Host "sqlite -> $sqliteTar ($([math]::Round((Get-Item $sqliteTar).Length/1KB)) KB)"

# 3. volume tarballs. pgdata is skipped on purpose: a live Postgres data dir
#    tars inconsistently. Restore path is the logical dump above.
$vols = (docker volume ls --format '{{.Name}}') |
    Where-Object { $_ -match '^(core|work|heavy)_' -and $_ -notmatch 'caddy_config|_pgdata$' }
foreach ($v in $vols) {
    $name = "vol-$v-$stamp.tar.gz"
    docker run --rm -v "${v}:/data:ro" -v "D:/lab-data/backups/staging:/backup" alpine:3.20 tar czf "/backup/$name" -C /data .
    Assert-Exit "tar $v"
    Write-Host "vol -> $out\$name ($([math]::Round((Get-Item "$out\$name").Length/1KB)) KB)"
}

# 4. host directories that are not Docker volumes.
#    Two caches are excluded on purpose (both re-downloadable, both were most of the staging size):
#    D:\lab-data\whisper (ggml-small.bin, 465 MB) and D:\lab-data\open-webui\cache (embedding
#    models, 888 MB - also the dir that made the nightly tar fail with "Cannot stat" mid-write).
#    For open-webui only webui.db (+ uploads/vector_db) matters.
foreach ($dir in @('D:\lab-data\temporal', 'D:\lab-data\media\postiz',
        'D:\lab-data\objects\data', 'D:\lab-data\objects\meta',
        'D:\lab-data\media\content-factory', 'D:\lab-data\media\comfyui',
        'D:\lab-data\changedetection', 'D:\lab-data\phoenix',
        'D:\lab-data\perplexica', 'D:\lab-data\open-webui', 'D:\lab-data\media\twenty',
        'D:\lab-data\searxng')) {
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

# 5. encrypted secrets archive (gitignored .env files, caddy hashes, garage rpc secret,
#    operator credentials). Encrypted with the restic repository password; the password
#    file itself is never inside it. See docs/OPERATIONS.md -> Recovery.
$secrets = Join-Path $out "secrets-$stamp.tar.gz.aes"
& pwsh -NoProfile -File (Join-Path $PSScriptRoot 'lab-secrets.ps1') -Out $secrets 2>&1 | ForEach-Object { Write-Host "  $_" }
Assert-Exit 'secrets archive'
if (-not (Test-Path $secrets)) { throw 'secrets archive missing after build' }
Write-Host "sec -> $secrets ($([math]::Round((Get-Item $secrets).Length/1KB)) KB)"

# 6. portable git bundle: the repo is private on GitHub, but a local bundle survives
#    "the working tree was deleted" without a network round-trip.
$bundle = "$out\repo-$stamp.bundle"
& git -C C:\lab bundle create $bundle --all 2>&1 | Out-Null
if ($LASTEXITCODE -ne 0) { throw 'git bundle failed' }
Write-Host "git -> $bundle ($([math]::Round((Get-Item $bundle).Length/1KB)) KB)"

# 7. prune - completeness guarded. Never delete an older generation unless the newest one
#    contains every artifact class, and never delete the newest generation at all.
$files = @(Get-ChildItem $out -File)
$stamps = @($files | ForEach-Object { if ($_.Name -match '-(?<s>\d{8}-\d{4})\.') { $Matches.s } } | Sort-Object -Unique)
if ($stamps.Count -eq 0) { throw 'no stamped artifacts found in staging' }
$newest = $stamps[-1]
$required = @('pg-', 'counts-', 'sqlite-', 'secrets-', 'repo-', 'vol-', 'dir-')
$missing = @($required | Where-Object { $p = $_; -not ($files | Where-Object { $_.Name.StartsWith($p) -and $_.Name -like "*$newest*" }) })
if ($missing.Count -gt 0) {
    Write-Warning "prune skipped: newest generation $newest is incomplete (missing: $($missing -join ', '))"
} else {
    $cutoff = (Get-Date).AddDays(-$KeepDays)
    $old = @($files | Where-Object { $_.LastWriteTime -lt $cutoff -and $_.Name -notlike "*$newest*" })
    foreach ($f in $old) { Remove-Item $f.FullName -Force }
    Write-Host "pruned $($old.Count) file(s) older than $KeepDays days"
}
Write-Host "done: $($vols.Count) volumes + dump + sqlite + secrets + bundle, kept $KeepDays days"
exit 0
