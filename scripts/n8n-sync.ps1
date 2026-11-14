# Source of truth for n8n workflows is the repo. This imports the committed JSONs into the running
# instance by id (so an import updates instead of duplicating), re-activates them, restarts n8n and
# fails if the live row set does not match. Run after ANY change to apps/verify/workflow-*.json.
# Never edit workflows in the n8n UI: that is how live/committed drift happened on 2026-11-14.
$ErrorActionPreference = 'Stop'

$workflows = @(
  @{ Path = 'C:\lab\apps\verify\workflow-verify-live.json'; Id = 'vIsSWirr6zZe0s8d'; Name = 'verify-live' },
  @{ Path = 'C:\lab\apps\verify\workflow-rag-daily.json';   Id = 'VXsUQNzrQdCqbXqC'; Name = 'rag-daily'   }
)

foreach ($w in $workflows) {
  if (-not (Test-Path $w.Path)) { throw "missing $($w.Path)" }
  $json = Get-Content $w.Path -Raw | ConvertFrom-Json
  if ($json.id -ne $w.Id) { throw "$($w.Path): id must be $($w.Id) or the import creates a duplicate" }
  docker cp $w.Path 'n8n:/tmp/n8n-sync.json' | Out-Null
  docker exec n8n n8n import:workflow --input=/tmp/n8n-sync.json | Out-Null
  if ($LASTEXITCODE -ne 0) { throw "import failed for $($w.Name)" }
  docker exec n8n n8n update:workflow --id=$($w.Id) --active=true | Out-Null
  Write-Host "imported + activated: $($w.Name) ($($w.Id))"
}

docker restart n8n | Out-Null
Start-Sleep -Seconds 20

foreach ($w in $workflows) {
  $rows = docker exec postgres psql -U n8n -d n8n -tAc "select id,active from workflow_entity where name='$($w.Name)'" 2>&1
  $lines = @($rows | Where-Object { $_ -match '\|' })
  if ($lines.Count -ne 1) { throw "$($w.Name): expected 1 live row, found $($lines.Count)" }
  if ($lines[0] -notmatch "\|t$") { throw "$($w.Name): live row is not active" }
  Write-Host "verified: $($w.Name) single row, active"
}
Write-Host 'n8n workflows match the repo.'
