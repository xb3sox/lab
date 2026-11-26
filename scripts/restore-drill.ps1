# Restore drill: prove the newest backup generation actually comes back.
#  1. Postgres: load the dump into a throwaway pgvector container and compare against the
#     DUMP-TIME counters captured by backup.ps1 (counts-<stamp>.json), never against live
#     counters that legitimately move between 03:00 and the drill.
#  2. SQLite: open the consistent copies from sqlite-<stamp>.tar.gz and run integrity_check.
#  3. Secrets: decrypt secrets-<stamp>.tar.gz.aes and assert the recovery-critical material
#     is present and that the restic password is NOT inside it.
#  4. Repo bundle: `git bundle verify` on repo-<stamp>.bundle.
# Exits non-zero on any failure. Leaves the live stack untouched.
#   C:\lab\scripts\restore-drill.ps1                 # newest generation
#   C:\lab\scripts\restore-drill.ps1 -Stamp 20261122-0419
param(
  [string]$Stamp = '',
  [string]$Staging = 'D:\lab-data\backups\staging',
  [string]$Image = 'pgvector/pgvector@sha256:b513c48566e4777cd3370451400000c78eda6a08131d68f4c31d4a76f27bd8fd',
  [string]$Container = 'pg-drill'
)
$ErrorActionPreference = 'Stop'
$staging = $Staging

if (-not $Stamp) {
  $Stamp = (Get-ChildItem $staging -Filter 'pg-*.sql.gz' | Sort-Object LastWriteTime |
    Select-Object -Last 1).Name -replace '^pg-', '' -replace '\.sql\.gz$', ''
}
if (-not $Stamp) { throw 'no pg-*.sql.gz generation found in staging' }
Write-Host "generation: $Stamp"

$dump = Join-Path $staging "pg-$Stamp.sql.gz"
$countsPath = Join-Path $staging "counts-$Stamp.json"
$sqliteTar = Join-Path $staging "sqlite-$Stamp.tar.gz"
$secretsArc = Join-Path $staging "secrets-$Stamp.tar.gz.aes"
$bundle = Join-Path $staging "repo-$Stamp.bundle"
foreach ($p in @($dump, $countsPath, $sqliteTar, $secretsArc)) {
  if (-not (Test-Path $p)) { throw "incomplete generation $Stamp - missing $(Split-Path $p -Leaf)" }
}
$expect = Get-Content -LiteralPath $countsPath -Raw | ConvertFrom-Json

$work = Join-Path $env:TEMP ("restore-drill-" + [guid]::NewGuid().ToString('N').Substring(0, 8))
New-Item -ItemType Directory -Path $work -Force | Out-Null
$bad = @()
try {
  # ---------------------------------------------------------------- 1. Postgres
  & "$env:SystemRoot\System32\tar.exe" -xzf $dump -C $work
  if ($LASTEXITCODE -ne 0) { throw 'untar failed' }
  $sql = (Get-ChildItem $work -Filter '*.sql' | Sort-Object Length -Descending | Select-Object -First 1).FullName
  if (-not $sql) { throw 'no .sql inside the dump archive' }

  # pg_dumpall --clean emits `DROP ROLE IF EXISTS postgres;` (cannot drop the role you are connected as)
  # and `CREATE ROLE postgres;` (already exists in a fresh cluster). Both are skipped; everything else
  # restores verbatim.
  $filtered = Join-Path $work 'filtered.sql'
  Get-Content $sql | Where-Object {
    $_ -notmatch '^DROP ROLE IF EXISTS postgres;' -and $_ -notmatch '^CREATE ROLE postgres;'
  } | Set-Content $filtered -Encoding utf8
  $dropped = (Select-String -Path $sql -Pattern '^(DROP ROLE IF EXISTS postgres|CREATE ROLE postgres);' | Measure-Object).Count
  Write-Host "postgres: $([math]::Round((Get-Item $sql).Length/1KB)) KB, filtered current-role drop(s): $dropped"

  docker rm -f -v $Container 2>&1 | Out-Null   # -v: drop the anonymous PGDATA volume too
  docker run -d --name $Container -e POSTGRES_PASSWORD=drill -e POSTGRES_DB=postgres $Image | Out-Null
  if ($LASTEXITCODE -ne 0) { throw 'scratch container failed to start' }
  $ready = $false
  for ($i = 0; $i -lt 40; $i++) {
    Start-Sleep -Seconds 2
    if ((docker exec $Container pg_isready -U postgres 2>&1) -match 'accepting connections') { $ready = $true; break }
  }
  if (-not $ready) { throw 'scratch postgres never became ready' }

  docker cp $filtered "${Container}:/tmp/drill.sql" | Out-Null
  docker exec $Container psql -U postgres -v ON_ERROR_STOP=1 -q -f /tmp/drill.sql 2>&1 | Select-Object -Last 3 | ForEach-Object { Write-Host "  $_" }
  if ($LASTEXITCODE -ne 0) { throw 'restore failed' }

  $got = @{
    dbs       = ((docker exec $Container psql -U postgres -tAc "select datname from pg_database where datistemplate=false order by 1") -join ',').Trim()
    chunks    = ((docker exec $Container psql -U postgres -d factory -tAc "select count(*) from rag_chunks") -join '').Trim()
    sources   = ((docker exec $Container psql -U postgres -d factory -tAc "select count(*) from rag_sources") -join '').Trim()
    workflows = ((docker exec $Container psql -U postgres -d n8n -tAc "select count(*) from workflow_entity") -join '').Trim()
    vector    = ((docker exec $Container psql -U postgres -d factory -tAc "select extversion from pg_extension where extname='vector'") -join '').Trim()
  }
  Write-Host "restored: dbs=[$($got.dbs)] vector=$($got.vector) chunks=$($got.chunks) sources=$($got.sources) workflows=$($got.workflows)"
  foreach ($k in 'dbs', 'chunks', 'sources', 'workflows', 'vector') {
    if ([string]$expect.$k -ne [string]$got[$k]) { $bad += "$k dump-time=$($expect.$k) restored=$($got[$k])" }
  }

  # ---------------------------------------------------------------- 2. SQLite copies
  $sqliteDir = Join-Path $work 'sqlite'
  New-Item -ItemType Directory -Force -Path $sqliteDir | Out-Null
  & "$env:SystemRoot\System32\tar.exe" -xzf $sqliteTar -C $sqliteDir
  if ($LASTEXITCODE -ne 0) { throw 'sqlite tar failed' }
  $checkPy = Join-Path $work 'chk.py'
  @'
import sqlite3, sys, glob, os
bad = 0
for db in sorted(glob.glob(os.path.join(sys.argv[1], "**", "*.db"), recursive=True) + glob.glob(os.path.join(sys.argv[1], "**", "*.sqlite3"), recursive=True)):
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    r = con.execute("PRAGMA integrity_check").fetchone()[0]
    t = con.execute("select count(*) from sqlite_master where type='table'").fetchone()[0]
    con.close()
    print(f"  {os.path.basename(db)}: integrity={r} tables={t}")
    if r != "ok" or t == 0: bad += 1
sys.exit(1 if bad else 0)
'@ | Set-Content -LiteralPath $checkPy -Encoding utf8
  $pyExe = (Get-Command python -ErrorAction SilentlyContinue).Source
  if ($pyExe) {
    & $pyExe $checkPy $sqliteDir
    if ($LASTEXITCODE -ne 0) { $bad += 'sqlite integrity check failed' }
  } else {
    docker run --rm -v "${sqliteDir}:/d:ro" -v "${checkPy}:/chk.py:ro" python:3.12-slim python /chk.py /d
    if ($LASTEXITCODE -ne 0) { $bad += 'sqlite integrity check failed (container)' }
  }

  # ---------------------------------------------------------------- 3. Secrets archive
  $secDir = Join-Path $work 'secrets'
  $out = & pwsh -NoProfile -File 'C:\lab\scripts\lab-secrets.ps1' -Mode Decrypt -In $secretsArc -Dest $secDir 2>&1
  if ($LASTEXITCODE -ne 0) { throw "secrets archive failed to decrypt: $out" }
  $secTar = Join-Path $secDir 'payload.tar.gz'
  & "$env:SystemRoot\System32\tar.exe" -xzf $secTar -C $secDir
  if ($LASTEXITCODE -ne 0) { $bad += 'secrets payload tar failed' }
  $secFiles = @(Get-ChildItem $secDir -Recurse -File | Where-Object { $_.Name -notin @('payload.tar.gz') })
  $need = @('.env', 'auth.caddyfile', 'garage.toml', 'N8N' )  # presence checks below
  $found = @{
    coreEnv   = @($secFiles | Where-Object { $_.FullName -match 'compose\\core\\\.env$' }).Count
    workEnv   = @($secFiles | Where-Object { $_.FullName -match 'compose\\work\\\.env$' }).Count
    caddyAuth = @($secFiles | Where-Object { $_.Name -eq 'auth.caddyfile' }).Count
    garage    = @($secFiles | Where-Object { $_.Name -eq 'garage.toml' }).Count
    manifest  = @($secFiles | Where-Object { $_.Name -eq 'MANIFEST.txt' }).Count
  }
  foreach ($k in $found.Keys) { if ($found[$k] -lt 1) { $bad += "secrets archive missing $k" } }
  if (@($secFiles | Where-Object { $_.Name -match 'restic-pass' }).Count -gt 0) { $bad += 'secrets archive illegally contains the restic password' }
  $workEnvText = if ($found.workEnv -ge 1) { Get-Content (@($secFiles | Where-Object { $_.FullName -match 'compose\\work\\\.env$' })[0].FullName) -Raw } else { '' }
  if ($workEnvText -notmatch 'N8N_ENCRYPTION_KEY=') { $bad += 'n8n encryption key not in the archived .env' }
  Write-Host "secrets: $($secFiles.Count) files restored (encryption key present: $($workEnvText -match 'N8N_ENCRYPTION_KEY='))"

  # ---------------------------------------------------------------- 4. Repo bundle
  if (Test-Path $bundle) {
    $verify = & git -C C:\lab bundle verify $bundle 2>&1
    if ($LASTEXITCODE -ne 0) { $bad += "git bundle verify failed: $($verify -join ' ')" }
    else { Write-Host "bundle: $((($verify | Select-Object -First 1) -join ''))" }
  } else { $bad += 'repo bundle missing' }

  if ($bad.Count) { $bad | ForEach-Object { Write-Host "FAIL $_" }; throw 'restore drill mismatch' }
  Write-Host 'RESTORE DRILL PASSED'
}
finally {
  docker rm -f -v $Container 2>&1 | Out-Null   # -v: drop the anonymous PGDATA volume too
  Remove-Item $work -Recurse -Force -ErrorAction SilentlyContinue
}
exit 0
