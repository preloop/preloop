# PreToolUse and UserPromptExpansion (PowerShell twin of pre-tool-use.sh).
# No network: the decision comes from the cached set.
param([string]$ExpectedEvent = 'PreToolUse')
. ([scriptblock]::Create([IO.File]::ReadAllText((Join-Path $env:CLAUDE_PLUGIN_ROOT 'scripts/lib.ps1'))))
if (Test-OrgHooksDefer) { exit 0 }
if (-not (Test-Configured)) { exit 0 }
$stdinText = [Console]::In.ReadToEnd()
$env:PRELOOP_PLUGIN_HOOK_EVENT = $ExpectedEvent
Invoke-CliHandoff 'pre-tool-use' $stdinText
if (Test-DiscoveryOff) { exit 0 }
if (Test-CliHooksPresent) { exit 0 }

$event = ''
$kinds = @()
$id = ''
try { $in = $stdinText | ConvertFrom-Json } catch { $in = $null }
if ($null -ne $in) { $event = [string]$in.hook_event_name }

function Write-Deny([string]$Reason) {
    if (-not $Reason) { $Reason = "Blocked by your organization's Preloop policy." }
    if ($ExpectedEvent -eq 'UserPromptExpansion') {
        [Console]::Out.Write('{"decision":"block","reason":' + (ConvertTo-JsonString $Reason) + "}`n")
    } else {
        [Console]::Out.Write('{"hookSpecificOutput":{"hookEventName":"PreToolUse","permissionDecision":"deny","permissionDecisionReason":' +
            (ConvertTo-JsonString $Reason) + "}}`n")
    }
    exit 0
}

function Stop-Unchecked {
    if ((Get-FailMode) -eq 'closed') {
        Write-Deny "Preloop could not check this extension against your organization's policy."
    }
    exit 0
}

# The hook registration supplies the event even when stdin cannot be read.
if ($event -cne $ExpectedEvent) { Stop-Unchecked }

# The invoked name as the server's call_target reads it: surrounding
# whitespace trimmed, leading slashes dropped, first word only.
function Get-InvokedName([string]$Value) {
    return ((([string]$Value).Trim().TrimStart('/')) -split '\s+', 2)[0]
}

if ($event -eq 'UserPromptExpansion') {
    if ($in.expansion_type -ne 'slash_command') { exit 0 }
    $id = Get-InvokedName $in.command_name
    $kinds = @('skill', 'command')
} elseif ($event -eq 'PreToolUse') {
    $tool = [string]$in.tool_name
    $input_ = $in.tool_input
    if ($tool -eq 'Skill' -or $tool -eq 'SlashCommand') {
        $id = [string](Get-Field $input_ 'skill')
        if (-not $id) { $id = [string](Get-Field $input_ 'command') }
        $id = Get-InvokedName $id
        $kinds = @('skill', 'command')
    } elseif ($tool -eq 'Agent' -or $tool -eq 'Task') {
        $id = ([string](Get-Field $input_ 'subagent_type')).Trim()
        $kinds = @('subagent')
    } elseif ($tool.StartsWith('mcp__')) {
        $id = ($tool.Substring(5) -split '__', 2)[0]
        if ($id.StartsWith('plugin_')) { exit 0 }
        $kinds = @('mcp_server')
    } else { exit 0 }
}

if (-not $id -or $kinds.Count -eq 0) { exit 0 }
if (-not (Test-CacheFresh)) { Start-KickInventory; Stop-Unchecked }

$r = Find-Decision $kinds $id
if ($r[0] -eq 'deny') { Write-Deny $r[1] }
if ($r[0] -eq 'allow') { exit 0 }
if ((Get-DecisionsHeader 'truncated') -eq '1') { Stop-Unchecked }
if ((Get-DecisionsHeader 'unknown') -eq 'deny') { Write-Deny 'Not approved by your organization.' }
exit 0
