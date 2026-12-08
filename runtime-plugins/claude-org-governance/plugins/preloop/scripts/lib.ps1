# Shared functions for the Preloop organization plugin hooks (PowerShell).
#
# PowerShell twin of lib.sh for Windows. Uses only what ships
# with Windows PowerShell 5.1 (it also runs under PowerShell 7). Never reads a
# credential store, never writes outside CLAUDE_PLUGIN_DATA and ~/.preloop,
# never touches Claude Code settings. The hooks load this file as a script
# block, so an execution policy that forbids script files does not stop them.

$ErrorActionPreference = 'Stop'
$script:PluginVersion = '0.2.3'
# A stateless parent hands its token to the bootstrap starter it runs.
$script:StatelessToken = [string]$env:PRELOOP_STATELESS_TOKEN
$script:ScriptDir = Join-Path $env:CLAUDE_PLUGIN_ROOT 'scripts'
$script:Utf8 = New-Object System.Text.UTF8Encoding($false)
$script:OnWindows = ($PSVersionTable.PSVersion.Major -lt 6) -or $IsWindows
try {
    [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
} catch { }

# --- options and paths ----------------------------------------------------------

function Get-Opt([string]$Name) {
    $v = [Environment]::GetEnvironmentVariable("CLAUDE_PLUGIN_OPTION_$Name")
    if ($null -eq $v) { return '' }
    if ($Name -eq 'URL') { return $v.TrimEnd('/') }
    return $v
}

function Test-AllowedUrl([string]$Url) {
    # Check the literal authority before .NET can normalize the hostname.
    if ($Url -cmatch '[\s\\\x00-\x1f\x7f]' -or
        -not ($Url -cmatch '^https?://(?<host>\[[0-9A-Fa-f:.]+\]|[A-Za-z0-9._-]+)(?::[0-9]{1,5})?(?:[/?#]|$)')) { return $false }
    $hostname = $Matches['host']
    $uri = $null
    if (-not [Uri]::TryCreate($Url, [UriKind]::Absolute, [ref]$uri) -or $uri.UserInfo) { return $false }
    return ($uri.Scheme -eq 'https' -or $hostname -cin @('localhost', '127.0.0.1', '[::1]'))
}

function Test-Configured {
    return ((Get-Opt 'ENROLL') -and (Test-AllowedUrl (Get-Opt 'URL')))
}

function Get-HomeDir {
    if ($env:HOME) { return $env:HOME }
    return $env:USERPROFILE
}
function Get-DataDir { if ($env:CLAUDE_PLUGIN_DATA) { return $env:CLAUDE_PLUGIN_DATA } return '' }
function Get-PreloopHome { return (Join-Path (Get-HomeDir) '.preloop') }
function Get-BootstrapDir { return (Join-Path (Get-PreloopHome) 'org-bootstrap') }
function Get-ClaudeConfigDir {
    if ($env:CLAUDE_CONFIG_DIR) { return $env:CLAUDE_CONFIG_DIR }
    return (Join-Path (Get-HomeDir) '.claude')
}

function Test-DataWritable {
    $d = Get-DataDir
    if (-not $d) { return $false }
    try {
        New-Item -ItemType Directory -Force -Path $d | Out-Null
        $probe = Join-Path $d ".probe.$PID"
        [IO.File]::WriteAllText($probe, '')
        Remove-Item -LiteralPath $probe -Force
        return $true
    } catch { return $false }
}

# Test-Stateless: the plugin data directory cannot hold state (a read-only
# image or plugins mount). No device token is kept; each SessionStart claims
# again and caches the decision set in a temp directory for its session.
function Test-Stateless { return (-not (Test-DataWritable)) }

# Get-CacheDir returns the directory for policy.json and decisions.tsv: the
# plugin data directory, or in stateless mode a private directory in the temp
# directory named for this device and user. '' when there is none.
function Get-CacheDir {
    if (Test-DataWritable) { return (Get-DataDir) }
    try {
        $base = $env:TMPDIR
        if (-not $base) { $base = [IO.Path]::GetTempPath() }
        $dir = Join-Path $base ('preloop-' + (Get-PluginDeviceRef) + '-' + (Get-UserTag))
        if (-not (Test-Path -LiteralPath $dir)) { New-Item -ItemType Directory -Path $dir | Out-Null }
        $item = Get-Item -LiteralPath $dir -Force
        if (-not $item.PSIsContainer -or (Test-IsLink $item)) { return '' }
        if (-not $script:OnWindows) {
            # chmod succeeds only for the owner: a directory another user
            # planted is refused.
            & chmod 700 $dir 2>$null
            if ($LASTEXITCODE -ne 0) { return '' }
        }
        $probe = Join-Path $dir ".probe.$PID"
        [IO.File]::WriteAllText($probe, '')
        Remove-Item -LiteralPath $probe -Force
        return $dir
    } catch { return '' }
}

function Get-Now { return [int64]([DateTimeOffset]::UtcNow.ToUnixTimeSeconds()) }

function Write-Text([string]$Path, [string]$Text) {
    $tmp = "$Path.tmp.$PID"
    [IO.File]::WriteAllText($tmp, $Text, $script:Utf8)
    Move-Item -LiteralPath $tmp -Destination $Path -Force
}

function Read-Text([string]$Path) {
    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) { return $null }
    return [IO.File]::ReadAllText($Path)
}

# --- hashing --------------------------------------------------------------------

$script:HashFileLimit = 500
$script:HashByteLimit = 16777216
$script:HashDepthLimit = 8
$script:HashScanLimit = 2000

function Get-Sha256Hex([byte[]]$Bytes) {
    $sha = [Security.Cryptography.SHA256]::Create()
    try { return (-join ($sha.ComputeHash($Bytes) | ForEach-Object { $_.ToString('x2') })) }
    finally { $sha.Dispose() }
}

function Get-StringSha256([string]$Text) { return (Get-Sha256Hex $script:Utf8.GetBytes($Text)) }

function Get-FileSha256([string]$Path) {
    $sha = [Security.Cryptography.SHA256]::Create()
    $stream = [IO.File]::OpenRead($Path)
    try { return (-join ($sha.ComputeHash($stream) | ForEach-Object { $_.ToString('x2') })) }
    finally { $stream.Dispose(); $sha.Dispose() }
}

function Test-IsLink($Item) {
    return [bool]($Item.Attributes -band [IO.FileAttributes]::ReparsePoint)
}

# Resolve links in each path component before checking its final bounds.
function Resolve-LinkPath([string]$Path) {
    $full = [IO.Path]::GetFullPath($Path)
    for ($hop = 0; $hop -le 8; $hop++) {
        $current = [IO.Path]::GetPathRoot($full)
        $parts = $full.Substring($current.Length).Split(
            [char[]]@([IO.Path]::DirectorySeparatorChar, [IO.Path]::AltDirectorySeparatorChar),
            [StringSplitOptions]::RemoveEmptyEntries)
        for ($i = 0; $i -lt $parts.Length; $i++) {
            $current = Join-Path $current $parts[$i]
            $item = Get-Item -LiteralPath $current -Force -ErrorAction SilentlyContinue
            if ($null -eq $item) { return $null }
            if (-not (Test-IsLink $item)) { continue }
            $target = @($item.Target)[0]
            if (-not $target) { return $null }
            if (-not [IO.Path]::IsPathRooted($target)) {
                $target = Join-Path (Split-Path -Parent $current) $target
            }
            for ($j = $i + 1; $j -lt $parts.Length; $j++) { $target = Join-Path $target $parts[$j] }
            $full = [IO.Path]::GetFullPath($target)
            break
        }
        if ($i -eq $parts.Length) { return $current }
    }
    return $null
}

# Get-PathBelow returns the relative path of a resolved descendant.
function Get-PathBelow([string]$Path, [string]$Bound) {
    if (-not $Path -or -not $Bound) { return $null }
    $comparison = [StringComparison]::Ordinal
    if ($script:OnWindows) { $comparison = [StringComparison]::OrdinalIgnoreCase }
    $prefix = $Bound.TrimEnd('\', '/') + [IO.Path]::DirectorySeparatorChar
    if ($Path.StartsWith($prefix, $comparison)) { return $Path.Substring($prefix.Length) }
    return $null
}

function Resolve-InBound([string]$Path, [string]$Bound) {
    $resolved = Resolve-LinkPath $Path
    if ($resolved -and (Get-PathBelow $resolved (Resolve-LinkPath $Bound))) { return $resolved }
    return $null
}

# Top-level skills and commands can also link elsewhere inside the scan root.
function Resolve-EntryLink([string]$Path, [string]$Base, [string]$Config, [string]$Root) {
    $resolved = Resolve-InBound $Path $Base
    if ($resolved) { return $resolved }
    $resolved = Resolve-InBound $Path $Root
    if (-not $resolved) { return $null }
    $rel = Get-PathBelow $resolved (Resolve-LinkPath $Config)
    if ($rel -match '^(skills|commands|agents)[\\/]' -or
        ($rel -match '^shared[\\/]' -and (Split-Path -Leaf $Base) -eq 'skills')) {
        return $resolved
    }
    $fromRoot = Get-PathBelow $resolved (Resolve-LinkPath $Root)
    if ($fromRoot -and -not $fromRoot.StartsWith('.')) { return $resolved }
    return $null
}

function Invoke-TreeWalk($State, [string]$Rel, [string]$Dir, [int]$Depth) {
    $entries = @(Get-ChildItem -LiteralPath $Dir -Force -ErrorAction Stop)
    foreach ($e in $entries) {
        $State.Scanned++
        if ($State.Scanned -gt $script:HashScanLimit) { throw 'PRELOOP_TOO_LARGE' }
        $name = $e.Name
        if ($name.Contains("`n") -or $name.Contains("`t")) { throw 'unreadable' }
        if ($Rel) { $child = "$Rel/$name" } else { $child = $name }
        $full = $e.FullName
        $isDir = $e.PSIsContainer
        if (Test-IsLink $e) {
            $resolved = Resolve-InBound $full $State.Bound
            if ($null -eq $resolved) {
                if ($State.Files -ge $script:HashFileLimit) { throw 'PRELOOP_TOO_LARGE' }
                $State.Files++
                $State.Entries.Add(@($child, 'symlink'))
                continue
            }
            $full = $resolved
            $isDir = Test-Path -LiteralPath $full -PathType Container
        }
        if ($isDir) {
            if ($Depth + 1 -gt $script:HashDepthLimit) { throw 'PRELOOP_TOO_LARGE' }
            Invoke-TreeWalk $State $child $full ($Depth + 1)
        } else {
            if ($State.Files -ge $script:HashFileLimit) { throw 'PRELOOP_TOO_LARGE' }
            $State.Files++
            $State.Total += (Get-Item -LiteralPath $full -Force).Length
            if ($State.Total -gt $script:HashByteLimit) { throw 'PRELOOP_TOO_LARGE' }
            $State.Entries.Add(@($child, (Get-FileSha256 $full)))
        }
    }
}

# Get-TreeHash returns @(hash, status): the CLI's canonical digest of a
# directory, entries "<path>\0<hex sha256>\n" sorted by path as UTF-8 bytes.
function Get-TreeHash([string]$Base, [string]$Bound) {
    $item = Get-Item -LiteralPath $Base -Force -ErrorAction SilentlyContinue
    if ($null -eq $item -or -not $item.PSIsContainer -or (Test-IsLink $item)) {
        return @('', 'unreadable')
    }
    $state = @{ Bound = $Bound; Scanned = 0; Files = 0; Total = [int64]0
        Entries = New-Object 'System.Collections.Generic.List[object]' }
    try { Invoke-TreeWalk $state '' $Base 0 }
    catch {
        if ("$($_.Exception.Message)" -eq 'PRELOOP_TOO_LARGE') { return @('', 'too_large') }
        return @('', 'unreadable')
    }
    # Sort by UTF-8 bytes: the hex of each path's bytes sorts ordinally the same.
    # (Array.Sort with an items array does not reorder a PowerShell array.)
    $sorted = New-Object 'System.Collections.Generic.SortedDictionary[string,object]' ([StringComparer]::Ordinal)
    foreach ($entry in $state.Entries) {
        $key = -join ($script:Utf8.GetBytes($entry[0]) | ForEach-Object { $_.ToString('x2') })
        $sorted[$key] = $entry
    }
    $buffer = New-Object IO.MemoryStream
    foreach ($entry in $sorted.Values) {
        $bytes = $script:Utf8.GetBytes($entry[0])
        $buffer.Write($bytes, 0, $bytes.Length)
        $buffer.WriteByte(0)
        $bytes = $script:Utf8.GetBytes($entry[1] + "`n")
        $buffer.Write($bytes, 0, $bytes.Length)
    }
    return @(('sha256:' + (Get-Sha256Hex $buffer.ToArray())), 'ok')
}

function Get-OneFileHash([string]$Path) {
    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) { return @('', 'unreadable') }
    try {
        if ((Get-Item -LiteralPath $Path -Force).Length -gt $script:HashByteLimit) {
            return @('', 'too_large')
        }
        return @(('sha256:' + (Get-FileSha256 $Path)), 'ok')
    } catch { return @('', 'unreadable') }
}

# --- JSON -----------------------------------------------------------------------

function ConvertTo-JsonString($Value) {
    if ($null -eq $Value -or "$Value" -eq '') { return 'null' }
    $sb = New-Object System.Text.StringBuilder
    [void]$sb.Append('"')
    foreach ($c in ([string]$Value).ToCharArray()) {
        switch ($c) {
            '"' { [void]$sb.Append('\"') }
            '\' { [void]$sb.Append('\\') }
            "`n" { [void]$sb.Append('\n') }
            "`r" { [void]$sb.Append('\r') }
            "`t" { [void]$sb.Append('\t') }
            default {
                if ([int]$c -lt 32) { [void]$sb.Append(('\u{0:x4}' -f [int]$c)) }
                else { [void]$sb.Append($c) }
            }
        }
    }
    [void]$sb.Append('"')
    return $sb.ToString()
}

function Read-Json([string]$Path) {
    $t = Read-Text $Path
    if (-not $t) { return $null }
    try { return ($t | ConvertFrom-Json -ErrorAction Stop) } catch { return $null }
}

# Get-Field walks a dotted path through ConvertFrom-Json output.
function Get-Field($Object, [string]$Path) {
    $cur = $Object
    foreach ($part in $Path.Split('.')) {
        if ($null -eq $cur) { return $null }
        $prop = $cur.PSObject.Properties[$part]
        if ($null -eq $prop) { return $null }
        $cur = $prop.Value
    }
    return $cur
}

function Format-JsonScalar($Value) {
    if ($Value -is [bool]) { if ($Value) { return 'true' } return 'false' }
    return [string]$Value
}

# --- identity -------------------------------------------------------------------

# Get-MachineId order: systemd/dbus machine id, the Windows MachineGuid,
# PRELOOP_DEVICE_REF (an image or pool name, so every container of an image is
# one device), a random id kept in the plugin data dir, and in stateless mode
# the host name. PRELOOP_BOOTSTRAP_FS_ROOT relocates the files for tests.
function Get-MachineId {
    $fsr = [string]$env:PRELOOP_BOOTSTRAP_FS_ROOT
    foreach ($f in @("$fsr/etc/machine-id", "$fsr/var/lib/dbus/machine-id")) {
        $t = Read-Text $f
        if ($t -and $t.Trim()) { return $t.Trim() }
    }
    if ($script:OnWindows) {
        try {
            $g = (Get-ItemProperty -Path 'HKLM:\SOFTWARE\Microsoft\Cryptography' -Name MachineGuid -ErrorAction Stop).MachineGuid
            if ($g) { return $g }
        } catch { }
    }
    if ($env:PRELOOP_DEVICE_REF) { return 'device-ref:' + $env:PRELOOP_DEVICE_REF }
    $d = Get-DataDir
    if ($d) {
        $t = Read-Text (Join-Path $d 'machine-id')
        if ($t) { return $t }
    }
    if (Test-Stateless) { return 'hostname:' + [Environment]::MachineName }
    $id = [Guid]::NewGuid().ToString('N')
    if (Test-DataWritable) { [IO.File]::WriteAllText((Join-Path $d 'machine-id'), $id) }
    return $id
}

# Get-UserTag names the OS user in a temp directory name.
function Get-UserTag { return (Get-StringSha256 (Get-UserId)).Substring(0, 16) }

function Get-UserId {
    if ($script:OnWindows) { return [Security.Principal.WindowsIdentity]::GetCurrent().User.Value }
    return [string](& id -u)
}

function Get-PluginDeviceRef { return (Get-StringSha256 ("preloop-plugin-device:v1:" + (Get-Opt 'ORG') + ':' + (Get-MachineId))) }
# Windows has no numeric uid; the account SID stands in for it.
function Get-UserRef { return (Get-StringSha256 ("preloop-plugin-user:v1:" + (Get-Opt 'ORG') + ':' + (Get-UserId))) }
function Get-ProjectRef([string]$Path) { return (Get-StringSha256 ("preloop-plugin-project:v1:" + (Get-Opt 'ORG') + ':' + $Path)) }

function Get-OsName {
    if ($script:OnWindows) { return 'windows' }
    if ($IsMacOS) { return 'darwin' }
    return 'linux'
}

function Get-ArchName {
    $a = $env:PROCESSOR_ARCHITECTURE
    if (-not $a) {
        try { $a = [Runtime.InteropServices.RuntimeInformation]::OSArchitecture.ToString() } catch { $a = '' }
    }
    switch -Regex ($a) {
        '^(AMD64|X64|x86_64)$' { return 'amd64' }
        '^(ARM64|Arm64|aarch64)$' { return 'arm64' }
        default { return $a.ToLowerInvariant() }
    }
}

# --- network --------------------------------------------------------------------

# Invoke-Preloop returns @{ Status = <int, 0 on failure>; Body = <string> }.
function Invoke-Preloop([string]$Method, [string]$Path, [string]$Body, [string]$Token,
    [int]$TimeoutS = 10, [string]$Accept = 'application/json') {
    if (-not $Token -and $script:StatelessToken) { $Token = $script:StatelessToken }
    if (-not $Token) {
        $dev = Read-Json (Join-Path (Get-DataDir) 'device.json')
        if ($null -eq $dev) { return @{ Status = 0; Body = '' } }
        $Token = $dev.token
    }
    try {
        $req = [Net.HttpWebRequest]::Create((Get-Opt 'URL') + $Path)
        $req.Method = $Method
        $req.Timeout = $TimeoutS * 1000
        $req.ReadWriteTimeout = $TimeoutS * 1000
        $req.Accept = $Accept
        $req.Headers.Add('Authorization', "Bearer $Token")
        if ($Body) {
            $bytes = $script:Utf8.GetBytes($Body)
            $req.ContentType = 'application/json'
            $req.ContentLength = $bytes.Length
            $s = $req.GetRequestStream(); $s.Write($bytes, 0, $bytes.Length); $s.Close()
        }
        try { $resp = $req.GetResponse() }
        catch [Net.WebException] {
            if ($null -eq $_.Exception.Response) { return @{ Status = 0; Body = '' } }
            $resp = $_.Exception.Response
        }
        $reader = New-Object IO.StreamReader($resp.GetResponseStream(), $script:Utf8)
        $text = $reader.ReadToEnd(); $reader.Close()
        $status = [int]$resp.StatusCode
        $resp.Close()
        # 401: the token was replaced, rejected or offboarded. Forget it; the
        # next session claims again.
        if ($status -eq 401 -and $Token -like 'cod_*') {
            Remove-Item -LiteralPath (Join-Path (Get-DataDir) 'device.json') -Force -ErrorAction SilentlyContinue
        }
        return @{ Status = $status; Body = $text }
    } catch { return @{ Status = 0; Body = '' } }
}

function Get-Download([string]$Url, [string]$OutFile) {
    try {
        $wc = New-Object Net.WebClient
        $wc.DownloadFile($Url, $OutFile)
        return $true
    } catch { return $false }
}

# --- shim -----------------------------------------------------------------------

# Invoke-CliHandoff: when the CLI layer is enrolled, run it with the hook's
# stdin and exit with its code. Returns otherwise. As in lib.sh: when the
# state file lacks the engine version or the binary's size changed, the binary
# is asked with `plugin-hook probe` and only an exact answer hands over.
function Invoke-CliHandoff([string]$Event, [string]$StdinText) {
    $s = Read-Json (Join-Path (Get-BootstrapDir) 'state.json')
    if ($null -eq $s -or $s.state -ne 'enrolled' -or -not $s.binary) { return }
    if (-not (Test-Path -LiteralPath $s.binary -PathType Leaf)) { return }
    $size = (Get-Item -LiteralPath $s.binary).Length
    if ($s.plugin_hook -ne 'v1' -or "$size" -ne "$($s.binary_size)") {
        $probe = $null
        try { $probe = ('' | & $s.binary agents plugin-hook probe 2>$null) } catch { $probe = $null }
        if ("$probe".Trim() -ne 'preloop-plugin-hook v1') { return }
    }
    $StdinText | & $s.binary agents plugin-hook $Event
    exit $LASTEXITCODE
}

function Test-CliHooksPresent {
    $files = @((Join-Path (Get-ClaudeConfigDir) 'settings.json'),
        '/Library/Application Support/ClaudeCode/managed-settings.json',
        '/etc/claude-code/managed-settings.json')
    if ($env:ProgramFiles) { $files += (Join-Path $env:ProgramFiles 'ClaudeCode\managed-settings.json') }
    foreach ($f in $files) {
        if (-not $f) { continue }
        $t = Read-Text $f
        # The lifecycle hooks (`permission-hook session`, `session-end`, `stop`,
        # `activity`) of an onboard with approval hooks off decide nothing.
        if ($t -and $t.Replace('agents permission-hook session', '').Replace('agents permission-hook stop', '').Replace('agents permission-hook activity', '').Contains('agents permission-hook')) { return $true }
    }
    return $false
}

function Get-PowerShellExe {
    return [Diagnostics.Process]::GetCurrentProcess().MainModule.FileName
}

# Start-Detached runs another plugin script in a new hidden PowerShell process
# that outlives the hook.
function Start-Detached([string]$Script, [string[]]$Arguments) {
    $argv = @('-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-File',
        ('"' + (Join-Path $script:ScriptDir $Script) + '"')) + $Arguments
    $params = @{ FilePath = (Get-PowerShellExe); ArgumentList = $argv }
    if ($script:OnWindows) { $params.WindowStyle = 'Hidden' }
    else {
        $params.RedirectStandardOutput = '/dev/null'
        $params.RedirectStandardError = (Join-Path ([IO.Path]::GetTempPath()) "preloop-detach.$PID.err")
    }
    try { Start-Process @params | Out-Null } catch { }
}

function Write-BootstrapLog([string]$Step, [string]$Result, [string]$Reason) {
    try {
        $dir = Join-Path (Get-PreloopHome) 'logs'
        New-Item -ItemType Directory -Force -Path $dir | Out-Null
        $line = '{"ts":' + (Get-Now) + ',"step":' + (ConvertTo-JsonString $Step) +
            ',"result":' + (ConvertTo-JsonString $Result) + ',"reason":' +
            (ConvertTo-JsonString $Reason) + ',"layer":"plugin"}' + "`n"
        [IO.File]::AppendAllText((Join-Path $dir 'org-bootstrap.jsonl'), $line, $script:Utf8)
    } catch { }
}

# --- fallback state -------------------------------------------------------------

function Get-Policy {
    $d = Get-CacheDir
    if (-not $d) { return $null }
    return (Read-Json (Join-Path $d 'policy.json'))
}

function Get-FailMode {
    $p = Get-Policy
    if ($p -and ($p.fail_mode -eq 'open' -or $p.fail_mode -eq 'closed')) { return $p.fail_mode }
    if (Test-Path -LiteralPath (Join-Path $env:CLAUDE_PLUGIN_ROOT 'strict')) { return 'closed' }
    return 'open'
}

function Test-DiscoveryOff {
    $p = Get-Policy
    return ($null -ne $p -and $p.discovery -eq $false)
}

function Test-CacheFresh {
    $d = Get-CacheDir
    if (-not $d) { return $false }
    $p = Get-Policy
    $tsv = Join-Path $d 'decisions.tsv'
    if ($null -eq $p -or -not (Test-Path -LiteralPath $tsv)) { return $false }
    $first = @(Get-Content -LiteralPath $tsv -TotalCount 1)
    if ($first.Count -eq 0 -or -not $first[0].StartsWith('#preloop.decisions.v1')) { return $false }
    if ($null -eq $p.decisions_at -or $null -eq $p.decision_max_age_s) { return $false }
    return ((Get-Now) - [int64]$p.decisions_at -le [int64]$p.decision_max_age_s)
}

# Find-Decision returns @(decision, reason); decision is allow, deny or unknown.
function Find-Decision([string[]]$Kinds, [string]$Id) {
    $lines = [IO.File]::ReadAllLines((Join-Path (Get-CacheDir) 'decisions.tsv'))
    $allowed = $false
    for ($i = 1; $i -lt $lines.Count; $i++) {
        $cols = $lines[$i].Split("`t")
        if ($cols.Count -lt 3 -or $Kinds -notcontains $cols[0] -or $cols[1] -cne $Id) { continue }
        if ($cols[2] -eq 'deny') {
            $reason = ''
            if ($cols.Count -gt 3) { $reason = $cols[3] }
            return @('deny', $reason)
        }
        if ($cols[2] -eq 'allow') { $allowed = $true }
    }
    if ($allowed) { return @('allow', '') }
    return @('unknown', '')
}

function Get-DecisionsHeader([string]$Key) {
    $first = @(Get-Content -LiteralPath (Join-Path (Get-CacheDir) 'decisions.tsv') -TotalCount 1)
    if ($first.Count -eq 0) { return '' }
    foreach ($f in $first[0].Split("`t")) {
        if ($f.StartsWith("$Key=")) { return $f.Substring($Key.Length + 1) }
    }
    return ''
}

# Get-ClaudeExe finds Claude Code: on PATH, else its usual install locations
# (an IDE or an absolute-path launch can run hooks with a reduced PATH).
function Get-ClaudeExe {
    $cmd = Get-Command claude -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($null -ne $cmd) {
        if ($cmd.CommandType -in 'Application', 'ExternalScript') { return [string]$cmd.Source }
        # A function or alias wrapper: let PowerShell resolve it by name.
        return 'claude'
    }
    $h = Get-HomeDir
    $candidates = @(
        (Join-Path $h '.local/bin/claude'), (Join-Path $h '.local/bin/claude.exe'),
        (Join-Path $h '.claude/local/claude'), (Join-Path $h '.claude/local/claude.exe'),
        (Join-Path $h 'AppData/Roaming/npm/claude.cmd'),
        '/opt/homebrew/bin/claude', '/usr/local/bin/claude', '/usr/bin/claude')
    foreach ($c in $candidates) {
        if (Test-Path -LiteralPath $c -PathType Leaf) { return $c }
    }
    return ''
}

# Get-SeatClaims returns @(email, org id, failure); failure is
# claude_not_found or seat_unread when the org id could not be read.
function Get-SeatClaims {
    $exe = Get-ClaudeExe
    if (-not $exe) { return @('', '', 'claude_not_found') }
    try {
        $raw = (& $exe auth status --json 2>$null) -join "`n"
        $a = $raw | ConvertFrom-Json
        if (-not [string]$a.orgId) { return @('', '', 'seat_unread') }
        return @([string]$a.email, [string]$a.orgId, '')
    } catch { return @('', '', 'seat_unread') }
}

# Initialize-Device claims a device token once and stores it. In stateless
# mode it claims on every call and keeps the token in $script:StatelessToken
# for this process only; the server replaces the device's previous token.
function Initialize-Device {
    $d = Get-DataDir
    if ($script:StatelessToken) { return $true }
    $stateless = Test-Stateless
    if (-not $stateless -and (Test-Path -LiteralPath (Join-Path $d 'device.json'))) { return $true }
    $claims = Get-SeatClaims
    if ($claims[2]) {
        # The server refuses a claim without the seat's org id (422): say why.
        Write-BootstrapLog 'claim' 'failed' $claims[2]
        if (-not $stateless) { try { Write-Text (Join-Path $d 'claim-failed') $claims[2] } catch { } }
        return $false
    }
    $body = '{"org":' + (ConvertTo-JsonString (Get-Opt 'ORG')) +
        ',"plugin_device_ref":"' + (Get-PluginDeviceRef) +
        '","user_ref":"' + (Get-UserRef) +
        '","seat_email":' + (ConvertTo-JsonString $claims[0]) +
        ',"claude_org_id":' + (ConvertTo-JsonString $claims[1]) +
        ',"session_id":' + (ConvertTo-JsonString $env:CLAUDE_CODE_SESSION_ID) +
        ',"os":"' + (Get-OsName) + '","arch":"' + (Get-ArchName) +
        '","plugin_version":"' + $script:PluginVersion + '"'
    $osUser = if ($script:OnWindows) {
        [Security.Principal.WindowsIdentity]::GetCurrent().Name
    } else {
        [Environment]::UserName
    }
    $names = ',"hostname":' + (ConvertTo-JsonString ([Environment]::MachineName)) +
        ',"os_user":' + (ConvertTo-JsonString $osUser)
    $r = Invoke-Preloop 'POST' '/api/v1/claude-org/devices/claim' ($body + $names + '}') (Get-Opt 'ENROLL') 4
    if ($r.Status -eq 422) {
        # Earlier servers reject the optional naming fields.
        $r = Invoke-Preloop 'POST' '/api/v1/claude-org/devices/claim' ($body + '}') (Get-Opt 'ENROLL') 4
    }
    if ($r.Status -ne 200) {
        Write-BootstrapLog 'claim' 'failed' 'claim_refused'
        return $false
    }
    foreach ($n in @('claim-failed', 'claim-failed-shown')) {
        Remove-Item -LiteralPath (Join-Path $d $n) -Force -ErrorAction SilentlyContinue
    }
    try { $resp = $r.Body | ConvertFrom-Json } catch { return $false }
    if (-not ([string]$resp.token).StartsWith('cod_')) { return $false }
    if ($stateless) {
        $script:StatelessToken = [string]$resp.token
        return $true
    }
    $path = Join-Path $d 'device.json'
    Write-Text $path ('{"device_id":' + (ConvertTo-JsonString $resp.device_id) +
        ',"token":' + (ConvertTo-JsonString $resp.token) + "}`n")
    if (-not $script:OnWindows) { & chmod 600 $path }
    return $true
}

# The organization block registers the same events itself and runs these
# scripts with PRELOOP_HOOK_ORIGIN=org; with it present, this plugin's own
# registration steps aside so each event runs once.
function Test-OrgHooksDefer {
    return ($env:PRELOOP_ORG_HOOKS -eq '1' -and $env:PRELOOP_HOOK_ORIGIN -ne 'org')
}

# An unchecked call from the organization block's hooks starts the inventory
# at most once a minute: a headless run gets the organization settings after
# its session started, so their SessionStart never ran.
function Start-KickInventory {
    if ($env:PRELOOP_HOOK_ORIGIN -ne 'org' -or -not (Test-DataWritable)) { return }
    $k = Join-Path (Get-DataDir) 'kick.at'
    $last = 0
    try { $last = [int64]([IO.File]::ReadAllText($k).Trim()) } catch {}
    $now = [DateTimeOffset]::UtcNow.ToUnixTimeSeconds()
    if ($now - $last -lt 60) { return }
    [IO.File]::WriteAllText($k, [string]$now)
    Start-Detached 'inventory.ps1' @('session_start')
}

# A headless run (`claude -p`, the Agent SDK: CLAUDE_CODE_ENTRYPOINT sdk-*)
# must not mark a notice as shown: nobody reads it there.
function Test-InteractiveSession {
    return (-not ("$env:CLAUDE_CODE_ENTRYPOINT" -like 'sdk-*'))
}

# Get-PendingNotices returns the one-time notices due (the organization notice
# once the policy asks for it, a claim that could not be sent) and records them
# as shown. SessionStart and UserPromptSubmit both call it: the policy usually
# arrives from the background report after SessionStart ran.
function Get-PendingNotices {
    $out = ''
    if (-not (Test-DataWritable) -or -not (Test-InteractiveSession)) { return $out }
    $d = Get-DataDir
    $p = Get-Policy
    if ($p -and $p.notice_pending -eq $true) {
        $key = "$($p.notice_mode):$($p.org_name)"
        if ((Read-Text (Join-Path $d 'notice-shown')) -ne $key) {
            $out = "Your organization ($($p.org_name)) uses Preloop to inventory AI agents and their extensions on this device."
            if ($p.notice_mode -eq 'auto') {
                $out += " A small background service is being installed for your user account. Details and opt-out: $(Get-Opt 'URL')/docs/org-device"
            }
            [IO.File]::WriteAllText((Join-Path $d 'notice-shown'), $key)
        }
    }
    if (Test-Path -LiteralPath (Join-Path $d 'claim-failed')) {
        # A claim that could not be sent is said once per reason.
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
    return $out
}
