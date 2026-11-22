#!/usr/bin/env pwsh
<#
.SYNOPSIS
  Encrypted-at-rest archive of every gitignored secret the lab needs to be recoverable.

.DESCRIPTION
  Builds a tar.gz of an explicit ALLOWLIST (never "all of exports"), encrypts it with
  AES-256-GCM using a PBKDF2-SHA256 key derived from the restic repository password, and
  writes it into the nightly staging directory so scripts/backup-offsite.ps1 ships it
  off-host inside the restic repository.

  The repository password file itself is NEVER included: it is the key, not the payload.
  Recovery therefore needs exactly one secret kept offline: D:\lab-data\exports\restic-pass.txt.

  Container format (little-endian where numeric):
    bytes 0..7    magic "LABSEC01"
    bytes 8..11   version (uint32, currently 1)
    bytes 12..15  PBKDF2 iterations (uint32)
    bytes 16..31  salt (16)
    bytes 32..43  nonce (12)
    bytes 44..N   AES-256-GCM ciphertext
    last 16       GCM tag
  The first 16 bytes are also the GCM associated data, so the header cannot be altered.

.PARAMETER Mode
  Secrets (default) = allowlist -> staging. Paths = -Paths -> -Out. Decrypt = -In -> -Dest.

.EXAMPLE
  pwsh -File C:\lab\scripts\lab-secrets.ps1
.EXAMPLE
  pwsh -File C:\lab\scripts\lab-secrets.ps1 -Mode Decrypt -In D:\lab-data\backups\staging\secrets-X.tar.gz.aes -Dest C:\Users\me\restore
#>
[CmdletBinding()]
param(
    [ValidateSet('Secrets', 'Paths', 'Decrypt')][string]$Mode = 'Secrets',
    [string]$PasswordFile = 'D:\lab-data\exports\restic-pass.txt',
    [string]$OutDir = 'D:\lab-data\backups\staging',
    [string]$Out = '',
    [string[]]$Paths = @(),
    [string]$PathsFile = '',
    [string]$In = '',
    [string]$Dest = ''
)

$ErrorActionPreference = 'Stop'
$lab = 'C:\lab'
$magic = [Text.Encoding]::ASCII.GetBytes('LABSEC01')
$version = 1
$iterations = 600000

function Get-Key([string]$password, [byte[]]$salt, [int]$iter) {
    $kdf = [Security.Cryptography.Rfc2898DeriveBytes]::new($password, $salt, $iter, [Security.Cryptography.HashAlgorithmName]::SHA256)
    try { return $kdf.GetBytes(32) } finally { $kdf.Dispose() }
}

function Protect-Bytes([byte[]]$plain, [string]$password) {
    $salt = New-Object byte[] 16; $nonce = New-Object byte[] 12
    [Security.Cryptography.RandomNumberGenerator]::Fill($salt)
    [Security.Cryptography.RandomNumberGenerator]::Fill($nonce)
    $key = Get-Key $password $salt $iterations
    $cipher = New-Object byte[] $plain.Length
    $aad = [byte[]]($magic + [BitConverter]::GetBytes([int]$version) + [BitConverter]::GetBytes([int]$iterations))
    $gcm = [Security.Cryptography.AesGcm]::new($key, 16)
    try {
        $tag = New-Object byte[] 16
        $gcm.Encrypt($nonce, $plain, $cipher, $tag, $aad)
    } finally { $gcm.Dispose(); [Array]::Clear($key, 0, $key.Length) }
    return , [byte[]]($aad + $salt + $nonce + $cipher + $tag)
}

function Unprotect-Bytes([byte[]]$blob, [string]$password) {
    if ([Text.Encoding]::ASCII.GetString($blob, 0, 8) -ne 'LABSEC01') { throw 'not a lab-secrets archive (bad magic)' }
    $ver = [BitConverter]::ToInt32($blob, 8)
    if ($ver -ne 1) { throw "unsupported version $ver" }
    $iter = [BitConverter]::ToInt32($blob, 12)
    [byte[]]$salt = $blob[16..31]
    [byte[]]$nonce = $blob[32..43]
    [byte[]]$tag = $blob[($blob.Length - 16)..($blob.Length - 1)]
    [byte[]]$cipher = $blob[44..($blob.Length - 17)]
    $key = Get-Key $password $salt $iter
    $plain = New-Object byte[] $cipher.Length
    [byte[]]$aad = $blob[0..15]
    $gcm = [Security.Cryptography.AesGcm]::new($key, 16)
    try { $gcm.Decrypt($nonce, $cipher, $tag, $plain, $aad) } finally { $gcm.Dispose(); [Array]::Clear($key, 0, $key.Length) }
    return , $plain
}

if (-not (Test-Path -LiteralPath $PasswordFile -PathType Leaf)) { throw "password file missing: $PasswordFile" }
$password = (Get-Content -LiteralPath $PasswordFile -Raw).Trim()
if ($password.Length -lt 24) { throw 'password file looks wrong (too short)' }

# ---------------------------------------------------------------- decrypt
if ($Mode -eq 'Decrypt') {
    if (-not $In -or -not $Dest) { throw 'Decrypt needs -In and -Dest' }
    $blob = [IO.File]::ReadAllBytes($In)
    $plain = Unprotect-Bytes $blob $password
    New-Item -ItemType Directory -Force -Path $Dest | Out-Null
    $tar = Join-Path $Dest 'payload.tar.gz'
    [IO.File]::WriteAllBytes($tar, $plain)
    [Array]::Clear($plain, 0, $plain.Length)
    Write-Host "decrypted -> $tar ($([math]::Round((Get-Item $tar).Length / 1KB)) KB)"
    exit 0
}

# ---------------------------------------------------------------- collect payload
if ($Mode -eq 'Paths') {
    if ($PathsFile) {
        if (-not (Test-Path -LiteralPath $PathsFile)) { throw "paths file missing: $PathsFile" }
        $Paths = @(Get-Content -LiteralPath $PathsFile | Where-Object { $_.Trim() } | ForEach-Object { $_.Trim() })
    }
    $items = @($Paths | Where-Object { $_ -and (Test-Path -LiteralPath $_) })
    if ($items.Count -eq 0) { throw 'no existing paths in -Paths' }
    $label = 'export'
} else {
    # explicit allowlist: secrets the lab cannot regenerate. restic-pass.txt is deliberately absent.
    $items = @(
        (Join-Path $lab 'compose\core\.env'),
        (Join-Path $lab 'compose\work\.env'),
        (Join-Path $lab 'compose\apps\content-factory\.env'),
        (Join-Path $lab 'compose\apps\postiz\.env'),
        (Join-Path $lab 'compose\apps\searxng\.env'),
        (Join-Path $lab 'compose\apps\twenty\.env'),
        (Join-Path $lab 'compose\apps\umami\.env'),
        (Join-Path $lab 'compose\apps\open-webui\.env'),
        (Join-Path $lab 'config\caddy\auth.caddyfile'),
        (Join-Path $lab 'config\garage\garage.toml'),
        'D:\lab-data\exports\app-basic-auth.txt',
        'D:\lab-data\exports\vault-account.txt',
        'D:\lab-data\exports\kuma-admin.txt',
        'D:\lab-data\exports\postiz-admin.txt',
        'D:\lab-data\exports\telegram-bot.txt',
        'D:\lab-data\exports\telegram-chat.txt',
        'D:\lab-data\exports\healthchecks-ping.txt',
        'D:\lab-data\exports\kuma-push.json',
        'D:\lab-data\exports\root.crt',
        'D:\lab-data\exports\ca-bundle.pem',
        'D:\lab-data\exports\caddy-root.crt',
        'D:\lab-data\exports\intermediate.crt'
    ) | Where-Object { Test-Path -LiteralPath $_ }
    $label = 'secrets'
    if ($items.Count -lt 10) { throw "allowlist resolved only $($items.Count) files - refusing a partial secret archive" }
}

# stage the payload in a temp dir, preserving a readable relative layout
$stamp = Get-Date -Format 'yyyyMMdd-HHmm'
$tmp = Join-Path $env:TEMP ("labsec-" + [guid]::NewGuid().ToString('N').Substring(0, 8))
New-Item -ItemType Directory -Path $tmp -Force | Out-Null
try {
    $map = @()
    $i = 0
    foreach ($p in $items) {
        $i++
        if ($p.StartsWith($lab, [StringComparison]::OrdinalIgnoreCase)) {
            $rel = $p.Substring($lab.Length).TrimStart('\')
        } elseif ($p.StartsWith('D:\lab-data\', [StringComparison]::OrdinalIgnoreCase)) {
            $rel = 'lab-data\' + $p.Substring('D:\lab-data\'.Length)
        } else { $rel = "misc\$([IO.Path]::GetFileName($p))" }
        $dst = Join-Path $tmp $rel
        New-Item -ItemType Directory -Force -Path (Split-Path $dst -Parent) | Out-Null
        Copy-Item -LiteralPath $p -Destination $dst -Force
        $map += $rel
    }
    $manifest = @(
        "lab $label archive",
        "created $((Get-Date).ToString('u'))",
        "host $env:COMPUTERNAME",
        "restore: pwsh -File C:\lab\scripts\lab-secrets.ps1 -Mode Decrypt -In <this file> -Dest <dir>",
        "payload files ($($map.Count)):",
        ($map | Sort-Object | ForEach-Object { "  $_" })
    )
    Set-Content -LiteralPath (Join-Path $tmp 'MANIFEST.txt') -Value $manifest -Encoding utf8

    $tar = Join-Path (Split-Path $tmp -Parent) ("labsec-" + [guid]::NewGuid().ToString('N').Substring(0, 8) + ".tar.gz")
    & "$env:SystemRoot\System32\tar.exe" -czf $tar -C $tmp .
    if ($LASTEXITCODE -ne 0) { throw 'tar failed' }

    $plain = [IO.File]::ReadAllBytes($tar)
    $blob = Protect-Bytes $plain $password
    [Array]::Clear($plain, 0, $plain.Length)

    if (-not $Out) {
        New-Item -ItemType Directory -Force -Path $OutDir | Out-Null
        $Out = Join-Path $OutDir ("$label-$stamp.tar.gz.aes")
    }
    New-Item -ItemType Directory -Force -Path (Split-Path $Out -Parent) | Out-Null
    [IO.File]::WriteAllBytes($Out, $blob)
    [Array]::Clear($blob, 0, $blob.Length)

    $sha = (Get-FileHash -LiteralPath $Out -Algorithm SHA256).Hash
    Write-Host ("{0}: {1} files -> {2} ({3} KB) sha256={4}" -f $label, $map.Count, $Out, [math]::Round((Get-Item $Out).Length / 1KB), $sha.Substring(0, 16))
}
finally {
    Remove-Item -LiteralPath $tmp -Recurse -Force -ErrorAction SilentlyContinue
    if ($tar -and (Test-Path -LiteralPath $tar)) { Remove-Item -LiteralPath $tar -Force -ErrorAction SilentlyContinue }
}
exit 0
