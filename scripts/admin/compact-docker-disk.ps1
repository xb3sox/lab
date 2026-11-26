# Compact Docker Desktop's sparse disk. Windows only reclaims the whitespace after
# the vhdx is detached, so this stops Docker (all containers stop), compacts, restarts.
# Needs an elevated shell (Optimize-VHD). Log: .compact-docker-disk.log in this folder.
param(
  [string]$Vhd = 'C:\Users\basem\AppData\Local\Docker\disk\docker_data.vhdx',
  [int]$StartTimeoutSec = 300
)
$ErrorActionPreference = 'Stop'
$log = Join-Path $PSScriptRoot '.compact-docker-disk.log'
Start-Transcript -Path $log -Force | Out-Null

function Wait-Engine([int]$sec) {
  $deadline = (Get-Date).AddSeconds($sec)
  docker desktop start *> $null
  while ((Get-Date) -lt $deadline) {
    docker info *> $null
    if ($LASTEXITCODE -eq 0) { return $true }
    Start-Sleep -Seconds 5
  }
  return $false
}

$before = (Get-Item $Vhd).Length
Write-Host ("before : {0:N2} GB" -f ($before / 1GB))

Write-Host 'stopping Docker Desktop...'
docker desktop stop *> $null
wsl --shutdown
for ($i = 0; $i -lt 60; $i++) {
  try { Get-DiskImage -ImagePath $Vhd | Out-Null; break } catch { Start-Sleep -Seconds 2 }
}

Write-Host 'compacting...'
Optimize-VHD -Path $Vhd -Mode Full
$after = (Get-Item $Vhd).Length
Write-Host ("after  : {0:N2} GB (reclaimed {1:N2} GB)" -f ($after / 1GB), (($before - $after) / 1GB))

Write-Host 'starting Docker Desktop...'
if (Wait-Engine $StartTimeoutSec) { Write-Host 'engine: up' } else { Write-Host 'engine: NOT up - start Docker Desktop manually' }
docker ps --format '{{.Names}}	{{.Status}}' | Sort-Object
Stop-Transcript | Out-Null
