#!/usr/bin/env pwsh
<#
.SYNOPSIS
  Run one shell command in a throwaway container with exactly one host directory mounted.
.DESCRIPTION
  The isolation wrapper for code an agent generated: no network unless -Network, no ports, no
  docker socket, every capability dropped, read-only root filesystem, memory and PID caps, and the
  container is removed on exit. The only writable host path is -Path.

  The image must already be present on this host - the script never pulls, so a moving tag cannot
  enter the sandbox by accident. The command runs through the image's /bin/sh.
.PARAMETER Path
  Host directory mounted at /work. Must exist and must not be a drive root.
.PARAMETER Image
  Local image reference, for example python:3.12-slim or alpine:3.21.
.PARAMETER Command
  Shell command line run inside the container as `/bin/sh -c <Command>`.
.PARAMETER Network
  Opt in to container networking. Default: none. Never pass this for code you have not read.
.PARAMETER Memory
  Memory limit. Default 2g.
.PARAMETER Cpus
  CPU limit. Default 2.
.EXAMPLE
  pwsh C:\lab\scripts\sandbox-run.ps1 -Path C:\temp\probe -Image alpine:3.21 -Command 'id; ls -1 /work'
.EXAMPLE
  pwsh C:\lab\scripts\sandbox-run.ps1 -Path C:\lab\apps\content-factory -Image python:3.12-slim `
    -Command 'python -c "import os;print(os.access(chr(47)+chr(119)+chr(111)+chr(114)+chr(107), os.W_OK))"'
.NOTES
  Exit code is the container's. Nothing is written outside -Path; /tmp is a container tmpfs.
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$Path,
    [Parameter(Mandatory)][string]$Image,
    [Parameter(Mandatory)][string]$Command,
    [switch]$Network,
    [string]$Memory = '2g',
    [int]$Cpus = 2
)

$ErrorActionPreference = 'Stop'

if (-not (Get-Command docker -ErrorAction SilentlyContinue)) { throw 'docker is not on PATH.' }

# The image must be local: a pull here would decide the sandbox contents at run time.
& docker image inspect $Image --format '{{.Id}}' 2>$null | Out-Null
if ($LASTEXITCODE -ne 0) {
    throw "image '$Image' is not present locally. Install it deliberately first (pin a digest), then retry."
}

$resolved = (Resolve-Path -LiteralPath $Path).ProviderPath
if ($resolved -match '^[A-Za-z]:\\?$') { throw "-Path must be a project directory, not a drive root ($resolved)." }
if (-not (Test-Path -LiteralPath $resolved -PathType Container)) { throw "-Path is not a directory: $resolved" }

$networkMode = if ($Network) { 'bridge' } else { 'none' }

$dockerArgs = @(
    'run', '--rm', '--init'
    '--network', $networkMode
    '--cap-drop', 'ALL'
    '--security-opt', 'no-new-privileges'
    '--pids-limit', '128'
    '--memory', $Memory
    '--cpus', "$Cpus"
    '--read-only'
    '--tmpfs', '/tmp:rw,size=256m'
    '--mount', "type=bind,source=$resolved,target=/work"
    '--workdir', '/work'
    '--label', 'lab.sandbox=1'
    $Image, '/bin/sh', '-c', $Command
)

Write-Host ("sandbox: image={0} path={1} network={2} mem={3} cpus={4}" -f `
        $Image, $resolved, $networkMode, $Memory, $Cpus) -ForegroundColor DarkGray
& docker @dockerArgs
exit $LASTEXITCODE
