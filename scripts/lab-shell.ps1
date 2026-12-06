# Shell helper: `lab <command>` from any folder, with Tab completion. Loaded by one line in $PROFILE:
#   . C:\lab\scripts\lab-shell.ps1
function lab {
    param([Parameter(Position = 0)][string]$Cmd = 'help', [Parameter(ValueFromRemainingArguments)][string[]]$Rest = @())
    if ($PSVersionTable.PSEdition -eq 'Core') { & C:\lab\lab.ps1 $Cmd @Rest }
    else { pwsh -NoProfile -File C:\lab\lab.ps1 $Cmd @Rest }   # Windows PowerShell 5: hand over to pwsh 7
}

$labCommands = 'status', 'list', 'audit', 'up', 'down', 'stop', 'start', 'restart', 'logs', 'pull', 'check', 'lint',
'test', 'open', 'kuma', 'sync', 'mobile', 'backup', 'offsite', 'drill', 'secrets', 'scan', 'tasks', 'tick', 'nightly', 'help'

Register-ArgumentCompleter -CommandName lab -ParameterName Cmd -ScriptBlock {
    param($c, $p, $word)
    $labCommands | Where-Object { $_ -like "$word*" } | ForEach-Object { [Management.Automation.CompletionResult]::new($_) }
}

Register-ArgumentCompleter -CommandName lab -ParameterName Rest -ScriptBlock {
    param($c, $p, $word, $ast, $bound)
    $stackish = 'up', 'down', 'stop', 'start', 'restart', 'logs', 'pull', 'status'
    $opts = switch ($bound.Cmd) {
        { $stackish -contains $_ } {
            $svc = Get-ChildItem C:\lab\compose\platform, C:\lab\compose\automation, C:\lab\compose\publishing -Recurse -Filter compose.yaml |
                Select-String '^  ([a-z0-9-]+):\s*$' | ForEach-Object { $_.Matches[0].Groups[1].Value }
            @('platform', 'automation', 'publishing', 'all', 'searxng', 'postiz') + $svc + $(if ($_ -eq 'status') { '-Stats' })
        }
        'open'   { 'lab', 'kuma', 'vault', 'n8n', 'llm', 'search', 'postiz' }
        'mobile' { 'up', 'devices', 'test', 'studio', 'down' }
        'sync'   { 'n8n' }
        'test'   { '-SkipLive' }
        default  { @() }
    }
    $opts | Select-Object -Unique | Where-Object { $_ -like "$word*" } | ForEach-Object { [Management.Automation.CompletionResult]::new($_) }
}
