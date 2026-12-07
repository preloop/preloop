# Background job (PowerShell twin of inventory.sh): claim, list, report, refresh
# caches, start or remove the bootstrap. Names, scopes and hashes only.
param([string]$Trigger = 'session_start')
. ([scriptblock]::Create([IO.File]::ReadAllText((Join-Path $env:CLAUDE_PLUGIN_ROOT 'scripts/lib.ps1'))))
$ErrorActionPreference = 'Continue'
if (-not (Test-Configured)) { exit 0 }
# Read-only plugin data: claim for this run only, cache in a temp directory
# (when one is writable) and say so in the report.
$Stateless = Test-Stateless
$HttpTimeout = 10
if ($Stateless) { $HttpTimeout = 4 }
if (-not (Initialize-Device)) { exit 0 }
$D = Get-CacheDir
$DataDir = Get-DataDir

$lock = ''
if ($D) {
    $lock = Join-Path $D 'inventory.lock'
    try { New-Item -ItemType Directory -Path $lock -ErrorAction Stop | Out-Null }
    catch {
        $at = Read-Text (Join-Path $lock 'at')
        if ($at -match '^\d+$' -and (Get-Now) - [int64]$at -le 300) { exit 0 }
    }
    [IO.File]::WriteAllText((Join-Path $lock 'at'), [string](Get-Now))
}

try {
    $ext = New-Object 'System.Collections.Generic.List[string]'
    $completeness = [ordered]@{
        skill = 'complete'; command = 'complete'; subagent = 'complete'; plugin = 'complete'
        hook = 'failed'; mcp_server = 'failed'
    }
    function Add-Ext([string]$Kind, [string]$Id, [string]$Scope, [string]$ProjectRef,
        [string]$Version, $Hash) {
        if ($ext.Count -ge 200 -or -not $Id -or $Id -match '[\x00-\x1f\x7f]' -or
            $script:Utf8.GetByteCount($Id) -gt 128) {
            $completeness[$Kind] = 'partial'
            return
        }
        $ext.Add('{"kind":"' + $Kind + '","id":' + (ConvertTo-JsonString $Id) +
            ',"scope":"' + $Scope + '","project_ref":' + (ConvertTo-JsonString $ProjectRef) +
            ',"version":' + (ConvertTo-JsonString $Version) + ',"content_hash":' +
            (ConvertTo-JsonString $Hash[0]) + ',"content_hash_status":"' + $Hash[1] + '"}')
    }

    function Get-FrontName([string]$Path, [string]$Fallback) {
        try { $lines = [IO.File]::ReadAllLines($Path) } catch { return $Fallback }
        if ($lines.Count -eq 0 -or $lines[0].TrimEnd("`r") -ne '---') { return $Fallback }
        for ($i = 1; $i -lt $lines.Count; $i++) {
            $l = $lines[$i].TrimEnd("`r")
            if ($l -eq '---') { break }
            if ($l -match '^name:[ \t]*(.*)$') {
                $n = $Matches[1].Trim('"', "'")
                if ($n) { return $n }
            }
        }
        return $Fallback
    }

    function Invoke-ScanConfig([string]$Dir, [string]$Scope, [string]$ProjectRef, [string]$Root) {
        foreach ($sub in @(@('skills', 'skill'), @('commands', 'command'), @('agents', 'subagent'))) {
            $p = Join-Path $Dir $sub[0]
            $kind = $sub[1]
            $dirItem = Get-Item -LiteralPath $p -Force -ErrorAction SilentlyContinue
            if ($null -eq $dirItem) { continue }
            if (-not $dirItem.PSIsContainer -or (Test-IsLink $dirItem)) {
                $completeness[$kind] = 'partial'
                continue
            }
            try { $entries = @(Get-ChildItem -LiteralPath $p -Force -ErrorAction Stop | Sort-Object Name) }
            catch { $completeness[$kind] = 'partial'; continue }
            foreach ($e in $entries) {
                $id = $e.Name
                if ($kind -ne 'skill') {
                    if ($e.Extension -ne '.md') { continue }
                    $id = [IO.Path]::GetFileNameWithoutExtension($e.Name)
                } elseif ($id.StartsWith('.') -or $id -ceq 'synced') {
                    # Housekeeping folders (.trash, synced) are not skills; the
                    # CLI skips the same names (tests/skill-exclusions/cases.json).
                    continue
                }
                $full = $e.FullName
                $bound = $p
                if (Test-IsLink $e) {
                    if ($kind -eq 'subagent' -or -not (Test-Path -LiteralPath $full)) {
                        $completeness[$kind] = 'partial'
                        continue
                    }
                    $full = Resolve-EntryLink $full $p $Dir $Root
                    if (-not $full) {
                        $completeness[$kind] = 'partial'
                        Add-Ext $kind $id $Scope $ProjectRef '' @('', 'unreadable')
                        continue
                    }
                    if (-not (Get-PathBelow $full (Resolve-LinkPath $p))) { $bound = $full }
                }
                if ($kind -eq 'skill') {
                    if (-not (Test-Path -LiteralPath $full -PathType Container)) { continue }
                    $hash = Get-TreeHash $full $bound
                } else {
                    if ([IO.Path]::GetExtension($full) -ne '.md' -or
                        -not (Test-Path -LiteralPath $full -PathType Leaf)) { continue }
                    if ($kind -eq 'subagent') { $id = Get-FrontName $full $id }
                    $hash = Get-OneFileHash $full
                }
                Add-Ext $kind $id $Scope $ProjectRef '' $hash
            }
        }
    }

    $cfg = Get-ClaudeConfigDir
    Invoke-ScanConfig $cfg 'user' '' (Get-HomeDir)
    $proj = $env:CLAUDE_PROJECT_DIR
    if ($proj -and (Test-Path -LiteralPath (Join-Path $proj '.claude') -PathType Container)) {
        $abs = (Get-Item -LiteralPath $proj).FullName.TrimEnd('\', '/')
        Invoke-ScanConfig (Join-Path $proj '.claude') 'project' (Get-ProjectRef $abs) $abs
    }

    $installedPath = Join-Path $cfg 'plugins/installed_plugins.json'
    if (Get-Item -LiteralPath $installedPath -Force -ErrorAction SilentlyContinue) {
        $installed = $null
        try { $installed = Read-Json $installedPath } catch { }
        if ($installed.plugins -isnot [pscustomobject]) { $completeness.plugin = 'partial' }
        else {
            foreach ($prop in $installed.plugins.PSObject.Properties) {
                if ($prop.Value -isnot [array] -or $prop.Value.Count -ne 1) {
                    $completeness.plugin = 'partial'
                }
                if ($prop.Value -isnot [array] -or $prop.Value.Count -eq 0) { continue }
                $rec = $prop.Value[0]
                if ($rec -isnot [pscustomobject]) { $completeness.plugin = 'partial'; continue }
                $ver = ''
                if ($rec.version -is [string] -and $rec.version -notmatch '[\x00-\x1f\x7f]') { $ver = $rec.version }
                $path = ''
                foreach ($name in @('installPath', 'installLocation')) {
                    $value = Get-Field $rec $name
                    if ($value -is [string] -and $value -and $value -notmatch '[\x00-\x1f\x7f]') { $path = $value; break }
                }
                if (-not $ver -and -not $path) { $completeness.plugin = 'partial'; continue }
                $hash = @('', 'unreadable')
                if ($path -and (Test-Path -LiteralPath $path -PathType Container)) {
                    $m = Read-Json (Join-Path $path '.claude-plugin/plugin.json')
                    if ($m -and $m.version) { $ver = [string]$m.version }
                    $hash = Get-TreeHash $path $path
                }
                Add-Ext 'plugin' $prop.Name 'user' '' $ver $hash
            }
        }
    }

    $ccVersion = ''
    if (Get-Command claude -ErrorAction SilentlyContinue) {
        try { $ccVersion = ((& claude --version 2>$null) -join ' ').Split(' ')[0] } catch { }
    }
    $bootState = Read-Text (Join-Path $DataDir 'bootstrap-state')
    if (-not $bootState) { $bootState = 'none' }
    $body = '{"schema":"preloop.plugin-report.v1","session_id":' + (ConvertTo-JsonString $env:CLAUDE_CODE_SESSION_ID) +
        ',"rev":' + (ConvertTo-JsonString (Get-Opt 'REV')) + ',"plugin_version":"' + $script:PluginVersion +
        '","claude_code_version":' + (ConvertTo-JsonString $ccVersion) + ',"trigger":"' + $Trigger +
        '","kind_completeness":' + ($completeness | ConvertTo-Json -Compress) + ',"extensions":[' +
        ($ext -join ',') + '],"bootstrap":{"state":"' + $bootState + '","reason":' +
        (ConvertTo-JsonString (Read-Text (Join-Path $DataDir 'bootstrap-reason'))) + ',"cli_version":null}'
    # Only a stateless device sends the flag: a server from before it
    # rejects unknown report fields.
    $statelessField = ''
    if ($Stateless) { $statelessField = ',"stateless":true' }
    $body += $statelessField + '}'
    if ($env:PRELOOP_PLUGIN_TEST_CAPTURE) { [IO.File]::WriteAllText($env:PRELOOP_PLUGIN_TEST_CAPTURE, $body) }

    $r = Invoke-Preloop 'POST' '/api/v1/claude-org/devices/report' $body '' $HttpTimeout
    if ($r.Status -eq 422 -and $statelessField) {
        # An older server: send the same report without the flag.
        $r = Invoke-Preloop 'POST' '/api/v1/claude-org/devices/report' ($body.Substring(0, $body.Length - $statelessField.Length - 1) + '}') '' $HttpTimeout
    }
    if ($r.Status -ne 200) { exit 0 }
    $resp = $r.Body | ConvertFrom-Json
    $action = [string](Get-Field $resp 'bootstrap.action')
    function Start-Bootstrap {
        if ($action -eq 'start' -or $action -eq 'remove') {
            $env:PRELOOP_STATELESS_TOKEN = $script:StatelessToken
            & (Get-PowerShellExe) -NoProfile -NonInteractive -ExecutionPolicy Bypass -File (Join-Path $script:ScriptDir 'bootstrap.ps1') $action
        }
    }
    if (-not $D) {
        # Nowhere to cache the policy or decision set: PreToolUse follows the
        # built-in fail mode. The starter still reports its skip.
        Start-Bootstrap
        exit 0
    }
    $old = Get-Policy
    $oldRev = ''
    $decAt = $null
    if ($old) { $oldRev = [string]$old.revision; $decAt = $old.decisions_at }
    $rev = [string](Get-Field $resp 'decisions.revision')
    $tsv = Join-Path $D 'decisions.tsv'
    if ((Get-Field $resp 'policy.discovery') -eq $false) {
        Remove-Item -LiteralPath $tsv -Force -ErrorAction SilentlyContinue
        $rev = ''; $decAt = $null
    } elseif ($rev -and ($rev -ne $oldRev -or -not (Test-Path -LiteralPath $tsv))) {
        $dec = Invoke-Preloop 'GET' '/api/v1/claude-org/devices/decisions' '' '' $HttpTimeout 'text/tab-separated-values'
        if ($dec.Status -eq 200 -and $dec.Body.StartsWith('#preloop.decisions.v1')) {
            Write-Text $tsv $dec.Body
            $decAt = Get-Now
        } else { $rev = $oldRev }
    } elseif (Test-Path -LiteralPath $tsv) { $decAt = Get-Now }

    function Pick($v, $default) { if ($null -eq $v -or "$v" -eq '') { return $default } return $v }
    $policy = '{"discovery":' + (Format-JsonScalar ((Get-Field $resp 'policy.discovery') -ne $false)) +
        ',"fail_mode":' + (ConvertTo-JsonString (Get-Field $resp 'policy.fail_mode')) +
        ',"decision_max_age_s":' + (Pick (Get-Field $resp 'policy.decision_max_age_s') 86400) +
        ',"unknown_policy":' + (ConvertTo-JsonString (Get-Field $resp 'policy.unknown_policy')) +
        ',"allow_opt_out":' + (Format-JsonScalar ((Get-Field $resp 'policy.allow_opt_out') -ne $false)) +
        ',"notice_pending":' + (Format-JsonScalar ((Get-Field $resp 'policy.notice.pending') -eq $true)) +
        ',"org_name":' + (ConvertTo-JsonString (Get-Field $resp 'policy.notice.org_name')) +
        ',"notice_mode":' + (ConvertTo-JsonString (Get-Field $resp 'policy.notice.mode')) +
        ',"revision":' + (ConvertTo-JsonString $rev) + ',"decisions_at":' + (Pick $decAt 'null') +
        ',"bootstrap_action":' + (ConvertTo-JsonString (Get-Field $resp 'bootstrap.action')) +
        ',"bootstrap_mode":' + (ConvertTo-JsonString (Get-Field $resp 'bootstrap.mode')) + "}`n"
    Write-Text (Join-Path $D 'policy.json') $policy

    Start-Bootstrap
} finally {
    if ($lock) { Remove-Item -LiteralPath $lock -Recurse -Force -ErrorAction SilentlyContinue }
}
exit 0
