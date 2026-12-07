# SessionStart (PowerShell twin of session-start.sh). No network in the hook.
. ([scriptblock]::Create([IO.File]::ReadAllText((Join-Path $env:CLAUDE_PLUGIN_ROOT 'scripts/lib.ps1'))))
if (Test-OrgHooksDefer) { exit 0 }
if (-not (Test-Configured)) { exit 0 }
Invoke-CliHandoff 'session-start' ''
# Every notice due goes into one systemMessage: the hook prints one document.
$out = ''
if (Test-DataWritable) {
    $p = Get-Policy
    if ($p -and $p.notice_pending -eq $true) {
        $d = Get-DataDir
        $key = "$($p.notice_mode):$($p.org_name)"
        if ((Read-Text (Join-Path $d 'notice-shown')) -ne $key) {
            $msg = "Your organization ($($p.org_name)) uses Preloop to inventory AI agents and their extensions on this device."
            if ($p.notice_mode -eq 'auto') {
                $msg += " A small background service is being installed for your user account. Details and opt-out: $(Get-Opt 'URL')/docs/org-device"
            }
            $out = $msg
            [IO.File]::WriteAllText((Join-Path $d 'notice-shown'), $key)
        }
    }
}
if ((Test-DataWritable) -and (Test-Path -LiteralPath (Join-Path (Get-DataDir) 'claim-failed'))) {
    # A claim that could not be sent is said once per reason.
    $d = Get-DataDir
    $why = Read-Text (Join-Path $d 'claim-failed')
    if ((Read-Text (Join-Path $d 'claim-failed-shown')) -ne $why) {
        $detail = 'the signed-in Claude account could not be read (claude auth status)'
        if ($why -eq 'claude_not_found') {
            $detail = 'the Claude Code command (claude) was not found on PATH or in its usual install locations'
        }
        $fail = "Preloop could not register this device for your organization: $detail. Details: ~/.preloop/logs/org-bootstrap.jsonl"
        if ($out) { $out += ' ' + $fail } else { $out = $fail }
        [IO.File]::WriteAllText((Join-Path $d 'claim-failed-shown'), $why)
    }
}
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
