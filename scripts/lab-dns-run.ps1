# Keeps lab-dns.js running under Task Scheduler; node's own crash exits are restarted by the task.
$node = 'C:\Program Files\nodejs\node.exe'
if (-not (Test-Path $node)) { $node = (Get-Command node).Source }
& $node 'C:\lab\scripts\lab-dns.js' *>> 'C:\lab\scripts\lab-dns.log'
