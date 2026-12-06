# Source of truth for n8n workflows is git. Imports the COMMITTED JSON (git show HEAD:<path>) by id,
# re-activates, restarts n8n, then proves live == committed: one active row per workflow AND the node
# parameters + connections read back from Postgres must match the committed file (scripts/n8n-diff.cjs).
# Run after committing any change to apps/n8n/workflow-*.json. Never edit workflows in the n8n UI:
# that is how the live rag-daily alert branch got inverted on 2026-11-14.
$ErrorActionPreference = 'Stop'
$repo = 'C:\lab'

$workflows = @(
  # error-handler first: every other workflow points its settings.errorWorkflow at it, and publish validates that.
  @{ Rel = 'apps/n8n/workflow-error-handler.json'; Id = 'e9h8NdLr7Qa2Xb4Z'; Name = 'error-handler' }
)

$tmp = Join-Path $env:TEMP ("n8n-sync-" + [guid]::NewGuid().ToString('N').Substring(0,8))
New-Item -ItemType Directory -Path $tmp -Force | Out-Null

foreach ($w in $workflows) {
  $committed = & git -C $repo show "HEAD:$($w.Rel)"
  if ($LASTEXITCODE -ne 0) { throw "git show failed for $($w.Rel) (is it committed?)" }
  $obj = ($committed -join "`n") | ConvertFrom-Json
  if ($obj.id -ne $w.Id) { throw "$($w.Rel): id must be $($w.Id) or the import creates a duplicate" }
  $local = Join-Path $tmp "$($w.Name).json"
  Set-Content -Path $local -Value $committed -Encoding utf8
  docker cp $local 'n8n:/tmp/n8n-sync.json' | Out-Null
  docker exec n8n n8n import:workflow --input=/tmp/n8n-sync.json | Out-Null
  if ($LASTEXITCODE -ne 0) { throw "import failed for $($w.Name)" }
  # n8n 2.x replaced active/inactive with publish/unpublish; update:workflow is deprecated and
  # publishing validates node params, so a bad workflow fails here instead of going silently inactive.
  docker exec n8n n8n publish:workflow --id=$($w.Id) | Out-Null
  if ($LASTEXITCODE -ne 0) { throw "publish failed for $($w.Name) (run: docker exec n8n n8n publish:workflow --id=$($w.Id))" }
  Write-Host "imported + published: $($w.Name) ($($w.Id))"
}

# Anything published but not listed above (retired, restored from an old backup, made in the UI) is
# unpublished, never deleted, so its history stays in n8n.
$keep = @($workflows | ForEach-Object { $_.Id })
$active = @(docker exec postgres psql -U n8n -d n8n -tAc 'select id from workflow_entity where active' |
  ForEach-Object { $_.Trim() } | Where-Object { $_ })
foreach ($id in ($active | Where-Object { $keep -notcontains $_ })) {
  docker exec n8n n8n unpublish:workflow --id=$id 2>&1 | Out-Null
  if ($LASTEXITCODE -ne 0) { throw "unpublish failed for $id" }
  Write-Host "unpublished (not in repo): $id"
}

docker restart n8n | Out-Null
Start-Sleep -Seconds 20

$failed = $false
foreach ($w in $workflows) {
  $rows = docker exec postgres psql -U n8n -d n8n -tAc "select id,active from workflow_entity where name='$($w.Name)'" 2>&1
  $lines = @($rows | Where-Object { $_ -match '\|' })
  if ($lines.Count -ne 1) { Write-Host "FAIL $($w.Name): expected 1 live row, found $($lines.Count)"; $failed = $true; continue }
  if ($lines[0] -notmatch "\|t$") { Write-Host "FAIL $($w.Name): live row not active"; $failed = $true; continue }

  $committedFile = Join-Path $tmp "$($w.Name).json"
  # settings/pinData come from Postgres too; 'active' is asserted above via SQL, so the diff ignores it.
  $sql = 'select json_build_object(''nodes'', nodes, ''connections'', connections, ''settings'', settings, ''pinData'', "pinData")::text from workflow_entity where id=''' + $w.Id + ''''
  $liveRaw = docker exec postgres psql -U n8n -d n8n -tAc $sql 2>&1
  $liveFile = Join-Path $tmp "$($w.Name).live.json"
  Set-Content -Path $liveFile -Value ($liveRaw -join "`n") -Encoding utf8
  $diff = & node 'C:\lab\scripts\n8n-diff.cjs' $committedFile $liveFile 2>&1
  if ($LASTEXITCODE -ne 0) { Write-Host "FAIL $($w.Name): live workflow differs from committed"; $diff | ForEach-Object { Write-Host "   $_" }; $failed = $true; continue }
  Write-Host "verified: $($w.Name) single active row, live == committed"
}
Remove-Item $tmp -Recurse -Force -ErrorAction SilentlyContinue
if ($failed) { throw 'n8n workflows do not match the repo' }
Write-Host 'n8n workflows match the repo.'
exit 0
