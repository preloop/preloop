# ConfigChange (PowerShell twin of config-change.sh): background re-inventory,
# at most once per 60 s.
. ([scriptblock]::Create([IO.File]::ReadAllText((Join-Path $env:CLAUDE_PLUGIN_ROOT 'scripts/lib.ps1'))))
if (Test-OrgHooksDefer) { exit 0 }
if (-not (Test-Configured)) { exit 0 }
Invoke-CliHandoff 'config-change' ''
if (-not (Test-DataWritable)) { exit 0 }
$stamp = Join-Path (Get-DataDir) 'config-change.at'
$last = 0
$t = Read-Text $stamp
if ($t -match '^\d+$') { $last = [int64]$t }
if ((Get-Now) - $last -lt 60) { exit 0 }
[IO.File]::WriteAllText($stamp, [string](Get-Now))
Start-Detached 'inventory.ps1' @('config_change')
exit 0
