# SessionStart (PowerShell twin of session-start.sh). No network in the hook.
. ([scriptblock]::Create([IO.File]::ReadAllText((Join-Path $env:CLAUDE_PLUGIN_ROOT 'scripts/lib.ps1'))))
if (Test-OrgHooksDefer) { exit 0 }
if (-not (Test-Configured)) { exit 0 }
Invoke-CliHandoff 'session-start' ''
# Every notice due goes into one systemMessage: the hook prints one document.
# A headless run shows none and leaves them for an interactive session.
$out = Get-PendingNotices
if ($out) { [Console]::Out.Write('{"systemMessage":' + (ConvertTo-JsonString $out) + "}`n") }
if (Test-Stateless) {
    # Read-only plugin data: claim, report and fetch the decision set now,
    # within the hook's timeout, so this session's checks have a cache. No
    # notice: it cannot be recorded as shown.
    & (Get-PowerShellExe) -NoProfile -NonInteractive -ExecutionPolicy Bypass -File (Join-Path $script:ScriptDir 'inventory.ps1') 'session_start' *> $null
    exit 0
}
Start-Detached 'inventory.ps1' @('session_start')
exit 0
