# UserPromptSubmit (PowerShell twin of user-prompt-submit.sh): shows a one-time
# notice that came due after SessionStart. Local files only, no network.
. ([scriptblock]::Create([IO.File]::ReadAllText((Join-Path $env:CLAUDE_PLUGIN_ROOT 'scripts/lib.ps1'))))
if (Test-OrgHooksDefer) { exit 0 }
if (-not (Test-Configured)) { exit 0 }
$out = Get-PendingNotices
if ($out) { [Console]::Out.Write('{"systemMessage":' + (ConvertTo-JsonString $out) + "}`n") }
exit 0
