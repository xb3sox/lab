# One-time Garage bootstrap: single-node layout, one key, one bucket.
# Run after `docker compose up -d garage` in compose/core.
$ErrorActionPreference = 'Continue'
$node = (docker exec garage /garage status 2>$null | Select-String -Pattern '^[0-9a-f]{16}' | Select-Object -First 1).ToString().Split(' ')[0]
if (-not $node) { throw 'garage not up yet' }
"node id: $node"
docker exec garage /garage layout assign -z dc1 -c 200G $node 2>&1 | Select-Object -Last 1
docker exec garage /garage layout apply --version 1 2>&1 | Select-Object -Last 1
docker exec garage /garage key create app-key 2>&1 | Select-Object -Last 3
docker exec garage /garage bucket create apps 2>&1 | Select-Object -Last 1
docker exec garage /garage bucket allow --read --write --owner apps --key app-key 2>&1 | Select-Object -Last 1
"=== key info ==="
docker exec garage /garage key info app-key 2>&1 | Select-String 'Key ID|Secret|Permissions'


