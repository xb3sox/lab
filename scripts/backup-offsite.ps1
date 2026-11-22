#!/usr/bin/env pwsh
<#
.SYNOPSIS
  Encrypted offsite copy of the nightly backup staging directory, using restic.
.DESCRIPTION
  Copies D:\lab-data\backups\staging (what scripts/backup.ps1 produced: pg_dumpall plus the volume
  and host-dir tars) to a restic repository on a USB drive, then applies a retention policy.
  restic encrypts the repository itself, so the drive is unreadable without the password file.

  This is the offsite half that does not exist yet: docs/ARCHITECTURE.md -> Step 9, trap 14. It
  never replaces scripts/backup.ps1 - it copies that script's output off the machine.
.PARAMETER Repo
  Repository target. Either a directory on a mounted drive (for example E:\restic-lab) or an rclone
  backend (rclone:<remote>:<path>, for example rclone:gdrive:lab-restic). rclone is preferred for
  cloud targets: restic needs rename/fsync semantics that a DriveFS/FUSE mount does not reliably give.
.PARAMETER Source
  Directory to back up. Default D:\lab-data\backups\staging.
.PARAMETER PasswordFile
  Repository password. Default D:\lab-data\exports\restic-pass.txt (a secret file: inheritance
  disabled like the other files in that directory).
.PARAMETER Init
  Initialise the repository first. Only on a fresh drive - this is not idempotent with a wrong path.
.PARAMETER Check
  Run `restic check --read-data-subset=5%` after the backup.
.PARAMETER DryRun
  Print the resolved plan and exit without writing anything.
.EXAMPLE
  pwsh C:\lab\scripts\backup-offsite.ps1 -Repo E:\restic-lab -Init
.EXAMPLE
  pwsh C:\lab\scripts\backup-offsite.ps1 -Repo E:\restic-lab -Check
.NOTES
  Retention: 7 daily, 4 weekly, 6 monthly. restic is the only encryption layer - age and SOPS are
  not needed, because every blob in the repository is already encrypted with the password file.
  Create the password file once, randomly, and never print or move it:
    $p = -join ((48..57)+(65..90)+(97..122) | Get-Random -Count 48 | % {[char]$_})
    Set-Content -Path D:\lab-data\exports\restic-pass.txt -Value $p -NoNewline
    icacls D:\lab-data\exports\restic-pass.txt /inheritance:r /grant:r "BUILTIN\Administrators:(F)" "NT AUTHORITY\SYSTEM:(F)" "$env:USERNAME:(F)"
  Lose that file and the drive's contents are unrecoverable.
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$Repo,
    [string]$Source = 'D:\lab-data\backups\staging',
    [string]$PasswordFile = 'D:\lab-data\exports\restic-pass.txt',
    [switch]$Init,
    [switch]$Check,
    [switch]$DryRun
)

$ErrorActionPreference = 'Stop'

function Resolve-Restic {
    $onPath = Get-Command restic -ErrorAction SilentlyContinue
    if ($onPath) { return $onPath.Source }
    # winget installs a portable exe that keeps its upstream name; the package dir is on the User PATH.
    $candidates = @()
    $candidates += Get-ChildItem "$env:LOCALAPPDATA\Microsoft\WinGet\Packages" -Recurse -Depth 2 `
        -Filter 'restic*_windows_amd64.exe' -ErrorAction SilentlyContinue |
        Select-Object -ExpandProperty FullName
    $candidates += Get-ChildItem "$env:LOCALAPPDATA\Programs\lab-tools\restic" -Recurse -Filter 'restic.exe' `
        -ErrorAction SilentlyContinue | Select-Object -ExpandProperty FullName
    $hit = $candidates | Where-Object { $_ -and (Test-Path -LiteralPath $_) } | Select-Object -Last 1
    if ($hit) { return $hit }
    throw 'restic not found. Install it (`winget install restic.restic`) and open a new shell, or drop restic.exe in %LOCALAPPDATA%\Programs\lab-tools\restic.'
}

$restic = Resolve-Restic

if (-not (Test-Path -LiteralPath $Source -PathType Container)) { throw "source directory not found: $Source" }
$sourceFiles = @(Get-ChildItem -LiteralPath $Source -File -Recurse -ErrorAction SilentlyContinue)
if ($sourceFiles.Count -eq 0) { throw "source directory is empty: $Source - run scripts\backup.ps1 first" }

if (-not (Test-Path -LiteralPath $PasswordFile -PathType Leaf)) {
    throw "password file not found: $PasswordFile`nCreate it once with the recipe in this script's .NOTES (it is a secret)."
}

# The target must exist before restic touches anything. An rclone backend is addressed as
# rclone:<remote>:<path> and is validated by rclone itself, so the drive-letter check is skipped.
if ($Repo -match '^rclone:') {
    $env:RESTIC_REPOSITORY = $Repo
} else {
    $drive = Split-Path -Path $Repo -Qualifier
    if (-not $drive -or -not (Test-Path -LiteralPath "$drive\")) {
        throw "drive for repository '$Repo' is not connected. Plug the offsite drive in and re-run."
    }
    # No secret on the command line: restic reads both values from the environment.
    $env:RESTIC_REPOSITORY = (Resolve-Path -LiteralPath (Split-Path -Path $Repo -Parent) -ErrorAction SilentlyContinue)?.ProviderPath
    $env:RESTIC_REPOSITORY = if ($env:RESTIC_REPOSITORY) { Join-Path $env:RESTIC_REPOSITORY (Split-Path -Path $Repo -Leaf) } else { $Repo }
}
$env:RESTIC_PASSWORD_FILE = (Resolve-Path -LiteralPath $PasswordFile).ProviderPath

& $restic cat config *> $null
$initialised = ($LASTEXITCODE -eq 0)

Write-Host ("offsite: repo={0} source={1} ({2} files) restic={3}" -f `
        $env:RESTIC_REPOSITORY, $Source, $sourceFiles.Count, (& $restic version | Select-Object -First 1)) -ForegroundColor DarkGray
Write-Host ("initialised={0}" -f $initialised) -ForegroundColor DarkGray

if ($DryRun) {
    if ($initialised) {
        & $restic snapshots --latest 1 --compact
    }
    Write-Host 'dry run: nothing written.' -ForegroundColor Yellow
    exit 0
}

if ($Init -and -not $initialised) {
    & $restic init
    if ($LASTEXITCODE -ne 0) { throw 'restic init failed.' }
    $initialised = $true
}
if (-not $initialised) {
    throw "repository is not initialised: $env:RESTIC_REPOSITORY`nRun once with -Init on an empty drive."
}

& $restic backup $Source --tag lab-nightly
if ($LASTEXITCODE -ne 0) { throw 'restic backup failed.' }

& $restic forget --keep-daily 7 --keep-weekly 4 --keep-monthly 6 --prune
if ($LASTEXITCODE -ne 0) { throw 'restic forget/prune failed.' }

if ($Check) {
    & $restic check --read-data-subset=5%
    if ($LASTEXITCODE -ne 0) { throw 'restic check failed.' }
}

& $restic snapshots --latest 1 --compact
if ($LASTEXITCODE -eq 0) {
    Write-Host 'offsite: backup OK' -ForegroundColor Green
    exit 0
}
throw 'restic snapshots failed after the backup.'
