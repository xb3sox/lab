# Restore drill: load the newest nightly dump into a throwaway pgvector instance and prove the data
# comes back. Exits non-zero on any failure. Leaves the live stack untouched.
#   C:\lab\scripts\restore-drill.ps1                 # newest dump
#   C:\lab\scripts\restore-drill.ps1 -DumpPath ...   # explicit dump
param(
  [string]$DumpPath = '',
  [string]$Image = 'pgvector/pgvector@sha256:b513c48566e4777cd3370451400000c78eda6a08131d68f4c31d4a76f27bd8fd',
  [string]$Container = 'pg-drill'
)
$ErrorActionPreference = 'Stop'

if (-not $DumpPath) {
  $DumpPath = (Get-ChildItem 'D:\lab-data\backups\staging\pg-*.sql.gz' | Sort-Object LastWriteTime | Select-Object -Last 1).FullName
}
if (-not (Test-Path $DumpPath)) { throw "dump not found: $DumpPath" }
Write-Host "drill from: $DumpPath"

$work = Join-Path $env:TEMP ("restore-drill-" + [guid]::NewGuid().ToString('N').Substring(0, 8))
New-Item -ItemType Directory -Path $work -Force | Out-Null
try {
  & "$env:SystemRoot\System32\tar.exe" -xzf $DumpPath -C $work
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
  Write-Host "sql: $([math]::Round((Get-Item $sql).Length/1KB)) KB, filtered current-role drop(s): $dropped"

  # live expectations, captured before the restore
  $live = @{}
  $live['dbs'] = (docker exec postgres psql -U postgres -tAc "select datname from pg_database where datistemplate=false order by 1") -join ','
  $live['chunks'] = (docker exec postgres psql -U postgres -d factory -tAc "select count(*) from rag_chunks").Trim()
  $live['sources'] = (docker exec postgres psql -U postgres -d factory -tAc "select count(*) from rag_sources").Trim()
  $live['workflows'] = (docker exec postgres psql -U n8n -d n8n -tAc "select count(*) from workflow_entity").Trim()

  docker rm -f $Container 2>&1 | Out-Null
  docker run -d --name $Container -e POSTGRES_PASSWORD=drill -e POSTGRES_DB=postgres $Image | Out-Null
  if ($LASTEXITCODE -ne 0) { throw 'scratch container failed to start' }
  $ready = $false
  for ($i = 0; $i -lt 40; $i++) {
    Start-Sleep -Seconds 2
    if ((docker exec $Container pg_isready -U postgres 2>&1) -match 'accepting connections') { $ready = $true; break }
  }
  if (-not $ready) { throw 'scratch postgres never became ready' }

  docker cp $filtered "${Container}:/tmp/drill.sql" | Out-Null
  docker exec $Container psql -U postgres -v ON_ERROR_STOP=1 -q -f /tmp/drill.sql 2>&1 | Select-Object -Last 4 | ForEach-Object { Write-Host $_ }
  if ($LASTEXITCODE -ne 0) { throw 'restore failed' }

  $got = @{}
  $got['dbs'] = (docker exec $Container psql -U postgres -tAc "select datname from pg_database where datistemplate=false order by 1") -join ','
  $got['chunks'] = (docker exec $Container psql -U postgres -d factory -tAc "select count(*) from rag_chunks").Trim()
  $got['sources'] = (docker exec $Container psql -U postgres -d factory -tAc "select count(*) from rag_sources").Trim()
  $got['workflows'] = (docker exec $Container psql -U n8n -d n8n -tAc "select count(*) from workflow_entity").Trim()
  $vec = (docker exec $Container psql -U postgres -d factory -tAc "select extversion from pg_extension where extname='vector'").Trim()

  $bad = @()
  foreach ($k in 'dbs', 'chunks', 'sources', 'workflows') {
    if ($live[$k] -ne $got[$k]) { $bad += "$k live=$($live[$k]) restored=$($got[$k])" }
  }
  if (-not $vec) { $bad += 'pgvector extension missing after restore' }

  Write-Host "restored: dbs=[$($got['dbs'])] vector=$vec chunks=$($got['chunks']) sources=$($got['sources']) workflows=$($got['workflows'])"
  if ($bad.Count) { $bad | ForEach-Object { Write-Host "FAIL $_" }; throw 'restore drill mismatch' }
  Write-Host 'RESTORE DRILL PASSED'
}
finally {
  docker rm -f $Container 2>&1 | Out-Null
  Remove-Item $work -Recurse -Force -ErrorAction SilentlyContinue
}
exit 0
