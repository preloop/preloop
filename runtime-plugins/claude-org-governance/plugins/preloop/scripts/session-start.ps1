# SessionStart (PowerShell twin of session-start.sh). No network in the hook.
. ([scriptblock]::Create([IO.File]::ReadAllText((Join-Path $env:CLAUDE_PLUGIN_ROOT 'scripts/lib.ps1'))))
if (-not (Test-Configured)) { exit 0 }
Invoke-CliHandoff 'session-start' ''
if (Test-DataWritable) {
    $p = Get-Policy
    if ($p -and $p.notice_pending -eq $true) {
        $d = Get-DataDir
        $key = "$($p.notice_mode):$($p.org_name)"
        if ((Read-Text (Join-Path $d 'notice-shown')) -ne $key) {
            $msg = "Your organization ($($p.org_name)) uses Preloop to inventory AI agents and their extensions on this device."
            if ($p.notice_mode -eq 'auto') {
                $msg += " A small background service is being installed for your user account. Details and opt-out: $(Get-Opt 'URL')/docs/org-device"
            } elseif ($p.notice_mode -eq 'offer') {
                $msg += " To also cover other agents and scans while Claude Code is closed, run: $($p.notice_command)"
            }
            [Console]::Out.Write('{"systemMessage":' + (ConvertTo-JsonString $msg) + "}`n")
            [IO.File]::WriteAllText((Join-Path $d 'notice-shown'), $key)
        }
    }
}
Start-Detached 'inventory.ps1' @('session_start')
exit 0
