$ErrorActionPreference = 'Stop'
$repo = Split-Path -Parent $PSScriptRoot
$source = Join-Path $repo 'apps/content-factory'
$compose = Get-Content -Raw -LiteralPath (Join-Path $repo 'compose/core/compose.yaml')
$postgres = [regex]::Match($compose, '(?m)^\s+image:\s+(pgvector/pgvector@sha256:[0-9a-f]{64})\s*$').Groups[1].Value
if (-not $postgres) { throw 'Could not find the pinned lab Postgres image.' }

$db = 'lab-api-test-' + [guid]::NewGuid().ToString('N')
$dbId = $null
$testsPassed = $false
try {
    $dbArgs = @('--detach', '--rm', '--pull', 'never', '--name', $db, '--network', 'none',
        '--cap-drop', 'ALL', '--cap-add', 'CHOWN', '--cap-add', 'DAC_OVERRIDE', '--cap-add', 'FOWNER',
        '--cap-add', 'SETUID', '--cap-add', 'SETGID', '--security-opt', 'no-new-privileges',
        '-e', 'POSTGRES_DB=lab_api_test', '-e', 'POSTGRES_HOST_AUTH_METHOD=trust', $postgres)
    $dbId = docker run @dbArgs
    if ($LASTEXITCODE -ne 0) { throw 'Could not start the disposable Postgres container.' }

    $deadline = (Get-Date).AddSeconds(45)
    do {
        docker exec $dbId pg_isready -h 127.0.0.1 -U postgres -d lab_api_test *> $null
        if ($LASTEXITCODE -eq 0) { break }
        if ((Get-Date) -ge $deadline) { throw 'Disposable Postgres was not ready within 45 seconds.' }
        Start-Sleep -Milliseconds 500
    } while ($true)

    # Both containers share an isolated loopback. No live sockets, ports, or credentials are used.
    $testArgs = @('--rm', '--pull', 'never', '--network', "container:$dbId", '--cap-drop', 'ALL',
        '--security-opt', 'no-new-privileges', '--mount', "type=bind,source=$source,target=/fixture,readonly",
        '-e', 'LAB_DISPOSABLE_API_TEST=1', '-e', 'DATABASE_URL=postgresql://postgres@127.0.0.1/lab_api_test',
        '-e', 'API_TOKEN=api-test-fixture', '-e', 'LITELLM_KEY=api-test-fixture', '-e', 'LITELLM_URL=http://127.0.0.1:9',
        '--entrypoint', 'python', 'content-factory:0.1.0', '-B', '/fixture/test_postgres_api.py')
    docker run @testArgs
    if ($LASTEXITCODE -ne 0) { throw 'PostgreSQL API tests failed.' }
    $testsPassed = $true
}
finally {
    if ($dbId) {
        docker stop $dbId *> $null
        if ($LASTEXITCODE -ne 0) {
            if ($testsPassed) { throw 'Could not stop the disposable Postgres container.' }
            Write-Warning 'Postgres cleanup could not be confirmed after the test failure.'
        }
    }
}
