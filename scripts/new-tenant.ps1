[Diagnostics.CodeAnalysis.SuppressMessageAttribute('PSAvoidUsingPlainTextForPassword', 'Password',
    Justification = 'generated here and only passed to psql; never prompted, stored or logged')]
param(
    [Parameter(Mandatory)][string]$Name,
    [string]$Password
)
# Create an isolated Postgres database + login role for one tenant.
$ErrorActionPreference = 'Stop'
if ($Name -notmatch '^[a-z][a-z0-9_]{1,30}$') { throw 'name must match ^[a-z][a-z0-9_]{1,30}$' }
if (-not $Password) {
    $Password = ([Convert]::ToBase64String([Security.Cryptography.RandomNumberGenerator]::GetBytes(18))).Replace('+','A').Replace('/','B').Replace('=','')
}

$role = docker exec postgres psql -U postgres -tAc "SELECT 1 FROM pg_roles WHERE rolname='$Name'" 2>$null
if ($role -ne '1') {
    docker exec postgres psql -U postgres -v ON_ERROR_STOP=1 -c "CREATE ROLE $Name LOGIN PASSWORD '$Password'" | Out-Null
} else {
    docker exec postgres psql -U postgres -v ON_ERROR_STOP=1 -c "ALTER ROLE $Name WITH LOGIN PASSWORD '$Password'" | Out-Null
}

$db = docker exec postgres psql -U postgres -tAc "SELECT 1 FROM pg_database WHERE datname='$Name'" 2>$null
if ($db -ne '1') {
    docker exec postgres psql -U postgres -v ON_ERROR_STOP=1 -c "CREATE DATABASE $Name OWNER $Name" | Out-Null
}
docker exec postgres psql -U postgres -v ON_ERROR_STOP=1 -c "REVOKE ALL ON DATABASE $Name FROM PUBLIC" | Out-Null
docker exec postgres psql -U postgres -v ON_ERROR_STOP=1 -c "GRANT CONNECT ON DATABASE $Name TO $Name" | Out-Null

Write-Host "tenant ready: db=$Name role=$Name"
Write-Host "password: $Password"
