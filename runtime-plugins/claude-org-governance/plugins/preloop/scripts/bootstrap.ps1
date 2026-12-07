# Bootstrap starter (PowerShell twin of bootstrap.sh). Verifies the CLI download
# against the manifest the instance serves and refuses to run without it.
param([string]$Action = 'start')
. ([scriptblock]::Create([IO.File]::ReadAllText((Join-Path $env:CLAUDE_PLUGIN_ROOT 'scripts/lib.ps1'))))
$ErrorActionPreference = 'Continue'
if (-not (Test-Configured)) { exit 0 }
$D = Get-DataDir
$B = Get-BootstrapDir
$FsRoot = [string]$env:PRELOOP_BOOTSTRAP_FS_ROOT
$HomeDir = Get-HomeDir
if ($script:OnWindows) {
    $base = $env:LOCALAPPDATA
    if (-not $base) { $base = Join-Path $HomeDir 'AppData\Local' }
    $Target = Join-Path $base 'Preloop\bin\preloop.exe'
} else {
    $Target = Join-Path $HomeDir '.local/bin/preloop'
}

function Send-Status([string]$State, [string]$Reason, [string]$CliVersion) {
    try {
        [IO.File]::WriteAllText((Join-Path $D 'bootstrap-state'), $State)
        [IO.File]::WriteAllText((Join-Path $D 'bootstrap-reason'), $Reason)
    } catch { }
    $body = '{"bootstrap":{"state":"' + $State + '","reason":' + (ConvertTo-JsonString $Reason) +
        ',"cli_version":' + (ConvertTo-JsonString $CliVersion) + '}}'
    $script:LastStatus = (Invoke-Preloop 'POST' '/api/v1/claude-org/devices/status' $body).Status
}

# Skip posts a reason once per reason, plugin version and block revision; the
# server also stops answering `start` after a skip that does not pass on its
# own, which is what keeps a stateless device from posting it again.
function Skip([string]$Reason) {
    $key = "${Reason}:$($script:PluginVersion):$(Get-Opt 'REV')"
    $keyFile = Join-Path $D 'bootstrap-skip'
    if ((Read-Text $keyFile) -eq $key) { exit 0 }
    Send-Status 'skipped' $Reason ''
    if ($script:LastStatus -eq 200) { try { [IO.File]::WriteAllText($keyFile, $key) } catch { } }
    exit 0
}

function Test-WritableDir([string]$Path) {
    try {
        $probe = Join-Path $Path ".preloop-probe.$PID"
        [IO.File]::WriteAllText($probe, '')
        Remove-Item -LiteralPath $probe -Force
        return $true
    } catch { return $false }
}

if ($Action -eq 'remove') {
    if (Test-Path -LiteralPath $Target -PathType Leaf) {
        $removed = $false
        try {
            & $Target agents bootstrap --remove --quiet *> $null
            $removed = $? -and $LASTEXITCODE -eq 0
        } catch { }
        if (-not $removed) {
            Send-Status 'failed' 'remove_failed' ''
            exit 0
        }
    } else {
        if (Test-Path -LiteralPath (Join-Path $B 'installed-by-bootstrap')) {
            Remove-Item -LiteralPath $Target -Force -ErrorAction SilentlyContinue
        }
        Remove-Item -LiteralPath $B -Recurse -Force -ErrorAction SilentlyContinue
    }
    Send-Status 'offboarded' '' ''
    exit 0
}

# --- step 1: eligibility (no file outside the data dir yet) ---------------------
if ((Test-Path -LiteralPath (Join-Path $B 'opt-out')) -or (Test-Path -LiteralPath (Join-Path $D 'opt-out'))) {
    Send-Status 'opted_out' '' ''
    exit 0
}
if ($env:CLAUDE_CODE_REMOTE -eq 'true') { Skip 'container' }
foreach ($m in @("$FsRoot/.dockerenv", "$FsRoot/run/.containerenv")) {
    if (Test-Path -LiteralPath $m) { Skip 'container' }
}
if ($env:KUBERNETES_SERVICE_HOST -or $env:CI -or $env:CODESPACES) { Skip 'container' }
$ph = Get-PreloopHome
if (Test-Path -LiteralPath $ph -PathType Container) {
    if (-not (Test-WritableDir $ph)) { Skip 'read_only' }
} elseif (-not (Test-WritableDir $HomeDir)) { Skip 'read_only' }
# A read-only plugin data directory holds no device token for the CLI to
# exchange, and the environment is not one a resident service belongs in.
if (Test-Stateless) { Skip 'read_only' }
# PowerShell always has SHA-256 (.NET); no_sha_tool cannot occur here.
$os = Get-OsName
if ($os -eq 'windows') {
    if (-not (Get-Command schtasks.exe -ErrorAction SilentlyContinue)) { Skip 'no_service_manager' }
} elseif ($os -eq 'darwin') {
    if (-not (Get-Command launchctl -ErrorAction SilentlyContinue)) { Skip 'no_service_manager' }
} elseif (-not (Get-Command systemctl -ErrorAction SilentlyContinue)) { Skip 'no_service_manager' }
if ((Test-Path -LiteralPath (Join-Path $ph 'runner.json')) -and (Test-Path -LiteralPath (Join-Path $ph 'config.yaml'))) {
    Skip 'already_onboarded'
}

$now = Get-Now
$hold = $false
$failed = Read-Text (Join-Path $D 'bootstrap-failed')
$fManifest = ''
if ($failed) {
    $f = $failed.TrimEnd("`n").Split("`t")
    $fManifest = $f[2]
    if ($f[1] -eq 'checksum_mismatch' -or $f[1] -eq 'binary_guarded') { $hold = $true }
    elseif ($now - [int64]$f[0] -lt 21600) { exit 0 }
}

$m = Invoke-Preloop 'GET' '/api/v1/claude-org/devices/cli-manifest' ''
$mHash = Get-StringSha256 $m.Body
function Fail([string]$Reason, [string]$Step) {
    [IO.File]::WriteAllText((Join-Path $D 'bootstrap-failed'), "$(Get-Now)`t$Reason`t$mHash`n")
    Write-BootstrapLog $Step 'failed' $Reason
    Send-Status 'failed' $Reason ''
    Remove-Item -LiteralPath (Join-Path $B 'lock') -Recurse -Force -ErrorAction SilentlyContinue
    exit 0
}
if ($hold -and $fManifest -eq $mHash) { exit 0 }

$manifest = $null
if ($m.Status -eq 200) { try { $manifest = $m.Body | ConvertFrom-Json } catch { } }
if ($null -eq $manifest -or $manifest.schema -ne 'preloop.cli-manifest.v1') {
    [IO.File]::WriteAllText((Join-Path $D 'bootstrap-failed'), "$now`tno_manifest`t`n")
    Send-Status 'failed' 'no_manifest' ''
    exit 0
}
$platform = "$os-$(Get-ArchName)"
$asset = Get-Field $manifest "assets.$platform"
$assetUrl = [string](Get-Field $asset 'url')
$assetSha = ([string](Get-Field $asset 'sha256')).ToLowerInvariant()
$minVersion = [string]$manifest.min_version
if (-not $assetUrl -or $assetSha.Length -ne 64) { Skip 'unsupported_platform' }
if (-not (Test-AllowedUrl $assetUrl)) {
    Skip 'unsupported_platform'
}

# --- step 2: lock ---------------------------------------------------------------
try { New-Item -ItemType Directory -Force -Path $B | Out-Null } catch { Skip 'read_only' }
$lock = Join-Path $B 'lock'
$candidate = Join-Path $B "lock.pending.$PID"
$tookOver = $false
try {
    try {
        # Publish a nonempty directory so a simultaneous move cannot replace it.
        [void][IO.Directory]::CreateDirectory($candidate)
        [IO.File]::WriteAllText((Join-Path $candidate 'at'), [string](Get-Now))
        [IO.File]::WriteAllText((Join-Path $candidate 'pid'), [string]$PID)
    } catch { Skip 'read_only' }
    try { [IO.Directory]::Move($candidate, $lock) }
    catch {
        try { $at = Read-Text (Join-Path $lock 'at') } catch { exit 0 }
        $unstamped = $at -notmatch '^\d+$'
        if ($unstamped) {
            $item = Get-Item -LiteralPath $lock -ErrorAction SilentlyContinue
            if ($null -eq $item) { exit 0 }
            $at = ([DateTimeOffset]$item.LastWriteTimeUtc).ToUnixTimeSeconds()
        }
        if ($now - [int64]$at -le 900) { exit 0 }
        $retired = Join-Path $B "retired-locks/$at"
        try {
            [void][IO.Directory]::CreateDirectory($retired)
            if ($unstamped) { [void][IO.Directory]::CreateDirectory((Join-Path $lock 'retiring')) }
            # Keep the retired directory so a delayed contender for this stamp
            # cannot rename the new lock.
            [IO.Directory]::Move($lock, (Join-Path $retired 'lock'))
            [IO.Directory]::Move($candidate, $lock)
        } catch { exit 0 }
        $tookOver = $true
    }
} finally {
    Remove-Item -LiteralPath $candidate -Recurse -Force -ErrorAction SilentlyContinue
}
if ($tookOver) { Write-BootstrapLog 'lock' 'taken_over' '' }
Send-Status 'running' '' ''

# --- steps 4 to 6 ---------------------------------------------------------------
$tmp = Join-Path $B "preloop.download.$PID"
Write-BootstrapLog 'download' 'started' ''
if (-not (Get-Download $assetUrl $tmp)) {
    Remove-Item -LiteralPath $tmp -Force -ErrorAction SilentlyContinue
    Fail 'download_failed' 'download'
}
if ((Get-FileSha256 $tmp) -ne $assetSha) {
    Remove-Item -LiteralPath $tmp -Force -ErrorAction SilentlyContinue
    Fail 'checksum_mismatch' 'verify'
}
# An optional platform signature (#2867): an authenticode signature is
# checked where Get-AuthenticodeSignature exists, and a failure is refused
# like a hash mismatch. apple-notarized is checked by the POSIX starter.
$signature = Get-Field $asset 'signature'
if ($signature -and [string]$signature.kind -eq 'authenticode' -and (Get-Command Get-AuthenticodeSignature -ErrorAction SilentlyContinue)) {
    $sig = Get-AuthenticodeSignature -LiteralPath $tmp
    $subject = if ($sig.SignerCertificate) { $sig.SignerCertificate.Subject } else { '' }
    if ($sig.Status -ne 'Valid' -or -not ([string]$signature.identity) -or $subject -ne [string]$signature.identity) {
        Remove-Item -LiteralPath $tmp -Force -ErrorAction SilentlyContinue
        Fail 'checksum_mismatch' 'verify'
    }
}
Write-BootstrapLog 'verify' 'ok' ''

function Test-VersionGe([string]$A, [string]$B) {
    $x = $A.TrimStart('v') -split '[.-]'
    $y = $B.TrimStart('v') -split '[.-]'
    $n = [Math]::Max($x.Count, $y.Count)
    for ($i = 0; $i -lt $n; $i++) {
        $va = 0; $vb = 0
        if ($i -lt $x.Count) { [void][int]::TryParse($x[$i], [ref]$va) }
        if ($i -lt $y.Count) { [void][int]::TryParse($y[$i], [ref]$vb) }
        if ($va -gt $vb) { return $true }
        if ($va -lt $vb) { return $false }
    }
    return $true
}

function Install-Binary {
    New-Item -ItemType Directory -Force -Path (Split-Path -Parent $Target) | Out-Null
    $staged = "$Target.new.$PID"
    Copy-Item -LiteralPath $tmp -Destination $staged -Force
    if (-not $script:OnWindows) { & chmod 755 $staged }
    Move-Item -LiteralPath $staged -Destination $Target -Force
}

function Test-FileWritable([string]$Path) {
    if ($script:OnWindows) { return -not (Get-Item -LiteralPath $Path).IsReadOnly }
    $mode = [int](Get-Item -LiteralPath $Path).UnixFileMode
    return (($mode -band 0x80) -ne 0)
}

if (Test-Path -LiteralPath $Target -PathType Leaf) {
    $have = ''
    try {
        foreach ($tok in ((& $Target version 2>$null) -join ' ').Split(' ')) {
            if ($tok -match '^v?\d+\.\d+') { $have = $tok; break }
        }
    } catch { }
    if ($have -and $minVersion -and (Test-VersionGe $have $minVersion)) {
        Remove-Item -LiteralPath $tmp -Force
        Write-BootstrapLog 'install' 'kept_existing' ''
    } elseif (-not (Test-FileWritable $Target)) {
        Remove-Item -LiteralPath $tmp -Force
        Fail 'binary_guarded' 'install'
    } else {
        try { Install-Binary } catch { Remove-Item -LiteralPath $tmp -Force; Fail 'service_install_failed' 'install' }
        Remove-Item -LiteralPath $tmp -Force
        Write-BootstrapLog 'install' 'replaced' ''
    }
} else {
    try { Install-Binary } catch { Remove-Item -LiteralPath $tmp -Force; Fail 'service_install_failed' 'install' }
    Remove-Item -LiteralPath $tmp -Force
    [IO.File]::WriteAllText((Join-Path $B 'installed-by-bootstrap'), '')
    Write-BootstrapLog 'install' 'installed' ''
}

& $Target agents bootstrap --url (Get-Opt 'URL') --device-token-file (Join-Path $D 'device.json') --quiet *> $null
$rc = $LASTEXITCODE
if ($rc -ne 0) { Fail 'exchange_failed' 'exchange' }
Remove-Item -LiteralPath (Join-Path $D 'bootstrap-failed') -Force -ErrorAction SilentlyContinue
# The CLI reported enrolled to the server; keep the local copy in step.
try {
    [IO.File]::WriteAllText((Join-Path $D 'bootstrap-state'), 'enrolled')
    [IO.File]::WriteAllText((Join-Path $D 'bootstrap-reason'), '')
} catch { }
Write-BootstrapLog 'exchange' 'ok' ''
Remove-Item -LiteralPath $lock -Recurse -Force -ErrorAction SilentlyContinue
exit 0
