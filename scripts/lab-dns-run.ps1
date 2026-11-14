# Keeps lab-dns.js running under Task Scheduler; node's own crash exits are restarted by the task.
$log = 'C:\lab\scripts\lab-dns.log'
# log records every queried name; cap it so it cannot grow without bound
if ((Test-Path $log) -and (Get-Item $log).Length -gt 5MB) {
    Move-Item $log "$log.1" -Force
}
$node = 'C:\Program Files\nodejs\node.exe'
if (-not (Test-Path $node)) { $node = (Get-Command node).Source }
& $node 'C:\lab\scripts\lab-dns.js' *>> $log
