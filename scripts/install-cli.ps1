#Requires -Version 5.1
<#
.SYNOPSIS
  Install the Preloop CLI on Windows.

.DESCRIPTION
  Downloads the matching preloop-windows-* binary from GitHub Releases into
  %LOCALAPPDATA%\Preloop\bin after verifying its SHA256 against the release
  checksums, and adds the directory to the user PATH.

  Recommended install (PowerShell):

    irm https://preloop.ai/install/cli.ps1 | iex

  For a self-hosted instance (installs the CLI version it accepts):

    $env:PRELOOP_URL = 'https://preloop.example.com'
    irm https://preloop.ai/install/cli.ps1 | iex

  Or pin a version:

    $env:PRELOOP_VERSION = '1.2.3'
    irm https://preloop.ai/install/cli.ps1 | iex

  Environment overrides:
    PRELOOP_REPO      GitHub repo (default: preloop/preloop)
    PRELOOP_VERSION   Semver without leading v (default: the version the
                      PRELOOP_URL instance accepts, else latest)
    INSTALL_DIR       Install directory (default: %LOCALAPPDATA%\Preloop\bin)
    PRELOOP_URL       Control plane URL for subsequent login
    PRELOOP_CONFIRM   If 1/true, skip interactive prompts

.NOTES
  Prefer this script over the bash installer under Git Bash. 32-bit Git Bash
  reports architecture as i686 and previously failed; PowerShell reads the
  real PROCESSOR_ARCHITECTURE.
#>

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

function Test-PreloopConfirm {
  $value = [string]$env:PRELOOP_CONFIRM
  if ([string]::IsNullOrWhiteSpace($value)) { return $false }
  switch ($value.Trim().ToLowerInvariant()) {
    { $_ -in @('1', 'y', 'yes', 'true', 'on') } { return $true }
    default { return $false }
  }
}

function Read-PreloopInput {
  param([string]$Prompt)
  Write-Host "$Prompt`: " -NoNewline
  $answer = [Console]::ReadLine()
  if ($null -eq $answer) {
    throw "Input closed; setup stopped without accepting prompt defaults."
  }
  return $answer
}

function Get-PreloopArch {
  $arch = $env:PROCESSOR_ARCHITECTURE
  $wow64 = $env:PROCESSOR_ARCHITEW6432
  if (-not [string]::IsNullOrWhiteSpace($wow64)) {
    $arch = $wow64
  }
  switch -Regex ($arch) {
    '^(AMD64|X86_64)$' { return 'amd64' }
    '^(ARM64|AARCH64)$' { return 'arm64' }
    default {
      throw @"
Unsupported Windows architecture: $arch

Preloop ships 64-bit Windows builds only (amd64 / arm64).
Download from https://github.com/preloop/preloop/releases if you need a manual install.
"@
    }
  }
}

function Get-LatestPreloopVersion {
  param([Parameter(Mandatory = $true)][string]$Repo)
  $release = Invoke-RestMethod -Uri "https://api.github.com/repos/$Repo/releases/latest"
  $tag = [string]$release.tag_name
  if ([string]::IsNullOrWhiteSpace($tag)) {
    throw "Could not determine the latest Preloop release from GitHub."
  }
  return $tag.TrimStart('v')
}

function Ensure-UserPathEntry {
  param([Parameter(Mandatory = $true)][string]$Directory)
  $userPath = [Environment]::GetEnvironmentVariable('Path', 'User')
  if ([string]::IsNullOrWhiteSpace($userPath)) {
    $userPath = ''
  }
  $parts = @($userPath -split ';' | Where-Object { $_ -ne '' })
  if ($parts -contains $Directory) {
    return $false
  }
  $newPath = if ($userPath.Trim() -eq '') { $Directory } else { "$Directory;$userPath" }
  [Environment]::SetEnvironmentVariable('Path', $newPath, 'User')
  $env:Path = "$Directory;$env:Path"
  return $true
}

function Get-InstanceClientVersion {
  <#
    The newest CLI version the instance accepts (max_client_version from its
    public /api/v1/version), or $null when it cannot be reached or reports no
    bound. Sends no X-Client-* headers, so it is not a CLI check-in.
  #>
  param([Parameter(Mandatory = $true)][string]$InstanceUrl)
  try {
    $info = Invoke-RestMethod -Uri ($InstanceUrl.TrimEnd('/') + '/api/v1/version') -TimeoutSec 10
  } catch {
    return $null
  }
  # Under StrictMode a missing property throws, so read it through PSObject:
  # an instance that reports no bound keeps the default version.
  $accepted = ''
  if ($null -ne $info) {
    $bound = $info.PSObject.Properties['max_client_version']
    if ($bound) { $accepted = [string]$bound.Value }
  }
  if ($accepted -match '^v?[0-9]+\.[0-9]+\.[0-9]+([-+][0-9A-Za-z.+-]+)?$') {
    return $accepted.TrimStart('v')
  }
  return $null
}

function Get-TargetInstanceUrl {
  <#
    The instance this install will sign in to, when known before the download:
    PRELOOP_URL, or the active account of an installed and configured CLI.
  #>
  param([Parameter(Mandatory = $true)][string]$InstallDir)
  if (-not [string]::IsNullOrWhiteSpace($env:PRELOOP_URL)) {
    return $env:PRELOOP_URL.Trim()
  }
  $config = Join-Path $env:USERPROFILE '.preloop\config.yaml'
  $existing = Join-Path $InstallDir 'preloop.exe'
  if (-not (Test-Path -LiteralPath $config) -or -not (Test-Path -LiteralPath $existing)) {
    return $null
  }
  try {
    $env:DISABLE_VERSION_CHECK = '1'
    $lines = & $existing accounts current 2>$null
  } catch {
    return $null
  } finally {
    Remove-Item Env:DISABLE_VERSION_CHECK -ErrorAction SilentlyContinue
  }
  foreach ($line in @($lines)) {
    if ([string]$line -match '^API URL: (\S+)$') { return $Matches[1] }
  }
  return $null
}

$repo = if ([string]::IsNullOrWhiteSpace($env:PRELOOP_REPO)) { 'preloop/preloop' } else { $env:PRELOOP_REPO.Trim() }
$arch = Get-PreloopArch
$installDir = if ([string]::IsNullOrWhiteSpace($env:INSTALL_DIR)) {
  Join-Path $env:LOCALAPPDATA 'Preloop\bin'
} else {
  $env:INSTALL_DIR.Trim()
}

# A CLI only works with an instance whose client range includes it. When the
# CLI will talk to a particular instance, install the version that instance
# accepts. An explicit PRELOOP_VERSION always wins.
# The same target is the sign-in default below, so the CLI installed for an
# existing account's instance also signs in there rather than to Cloud.
$instanceTarget = Get-TargetInstanceUrl -InstallDir $installDir
if ($instanceTarget) { $instanceTarget = $instanceTarget.TrimEnd('/') }
$instanceVersion = $null
$versionTarget = $null
if ([string]::IsNullOrWhiteSpace($env:PRELOOP_VERSION) -and $instanceTarget) {
  $versionTarget = $instanceTarget
  $instanceVersion = Get-InstanceClientVersion -InstanceUrl $versionTarget
}
$version = if ($instanceVersion) { $instanceVersion } elseif ([string]::IsNullOrWhiteSpace($env:PRELOOP_VERSION)) { Get-LatestPreloopVersion -Repo $repo } else { $env:PRELOOP_VERSION.Trim().TrimStart('v') }
if ($instanceVersion) {
  Write-Host "Installing CLI $version, the version $versionTarget accepts."
} elseif ($versionTarget) {
  Write-Host "Installing CLI ${version}: $versionTarget did not report the CLI version it accepts."
}

$asset = "preloop-windows-$arch.exe"
$tag = "v$version"
$url = "https://github.com/$repo/releases/download/$tag/$asset"
$checksumsUrl = "https://github.com/$repo/releases/download/$tag/SHA256SUMS"
$target = Join-Path $installDir 'preloop.exe'

Write-Host "Installing Preloop CLI $version ($arch)..."
Write-Host "  source: $url"
Write-Host "  target: $target"

New-Item -ItemType Directory -Force -Path $installDir | Out-Null
$tmp = Join-Path ([System.IO.Path]::GetTempPath()) ("preloop-install-" + [guid]::NewGuid().ToString('N') + '.exe')
$checksumsTmp = Join-Path ([System.IO.Path]::GetTempPath()) ("preloop-checksums-" + [guid]::NewGuid().ToString('N'))
try {
  Invoke-WebRequest -Uri $url -OutFile $tmp -UseBasicParsing

  # Require one unambiguous checksum before replacing or executing the CLI.
  # A failed download or verification leaves any existing installation intact.
  # A mismatch always stops. When SHA256SUMS cannot be downloaded or has no
  # entry for this asset, PRELOOP_INSTALL_ALLOW_UNVERIFIED=1 installs with a
  # warning, as in install-cli.sh.
  $allowUnverified = $env:PRELOOP_INSTALL_ALLOW_UNVERIFIED -eq '1'
  $sumsAvailable = $true
  try {
    Invoke-WebRequest -Uri $checksumsUrl -OutFile $checksumsTmp -UseBasicParsing
  } catch {
    if (-not $allowUnverified) {
      throw "Could not download SHA256SUMS, so the download cannot be verified. Installation stopped. Retry later, or set PRELOOP_INSTALL_ALLOW_UNVERIFIED=1 to install without verification."
    }
    Write-Warning "Could not download SHA256SUMS; continuing without verification (PRELOOP_INSTALL_ALLOW_UNVERIFIED=1)."
    $sumsAvailable = $false
  }
  if ($sumsAvailable) {
    $expectedHashes = @()
    foreach ($line in Get-Content -LiteralPath $checksumsTmp) {
      if ([string]::IsNullOrWhiteSpace($line)) { continue }
      if ($line -notmatch '^\s*([0-9A-Fa-f]{64})\s+\*?(\S+)\s*$') {
        throw "Malformed release SHA256SUMS; installation stopped."
      }
      if ($Matches[2] -ceq $asset) { $expectedHashes += $Matches[1] }
    }
    if ($expectedHashes.Count -eq 0 -and $allowUnverified) {
      Write-Warning "SHA256SUMS has no checksum for $asset; continuing without verification (PRELOOP_INSTALL_ALLOW_UNVERIFIED=1)."
    } else {
      if ($expectedHashes.Count -ne 1) {
        throw "Expected exactly one SHA256 checksum for $asset; found $($expectedHashes.Count). Installation stopped. Set PRELOOP_INSTALL_ALLOW_UNVERIFIED=1 to install without verification."
      }
      $actualHash = (Get-FileHash -LiteralPath $tmp -Algorithm SHA256).Hash
      if (-not $actualHash.Equals($expectedHashes[0], [StringComparison]::OrdinalIgnoreCase)) {
        throw "SHA256 verification failed for $asset; installation stopped."
      }
      Write-Host "  SHA256 verified"
    }
  }

  # Preserve download-zone metadata and let Windows security evaluate the file.
  Move-Item -Force -LiteralPath $tmp -Destination $target
} finally {
  if (Test-Path -LiteralPath $tmp) {
    Remove-Item -Force -LiteralPath $tmp -ErrorAction SilentlyContinue
  }
  if (Test-Path -LiteralPath $checksumsTmp) {
    Remove-Item -Force -LiteralPath $checksumsTmp -ErrorAction SilentlyContinue
  }
}

$pathAdded = Ensure-UserPathEntry -Directory $installDir
Write-Host "Installed preloop $version to $target"
if ($pathAdded) {
  Write-Host "Added $installDir to your user PATH. Open a new terminal for it to take effect."
} else {
  Write-Host "$installDir is already on your user PATH."
}

# Seed client_id for adoption telemetry (random UUID, no user data).
$preloopDir = Join-Path $env:USERPROFILE '.preloop'
$clientIdFile = Join-Path $preloopDir 'client_id'
if (-not (Test-Path -LiteralPath $clientIdFile)) {
  New-Item -ItemType Directory -Force -Path $preloopDir | Out-Null
  [guid]::NewGuid().ToString('D') | Set-Content -LiteralPath $clientIdFile -Encoding ascii
}

Write-Host ""
Write-Host "If Microsoft Defender flags preloop.exe, leave protection enabled and report"
Write-Host "the detection name, release version, and SHA256 for investigation."
Write-Host "Details: https://github.com/preloop/preloop/blob/main/docs/windows-cli.md"

& $target version

$cloudUrl = 'https://preloop.ai'
$targetUrl = if (-not [string]::IsNullOrWhiteSpace($env:PRELOOP_URL)) { $env:PRELOOP_URL.Trim() } elseif ($instanceTarget) { $instanceTarget } else { $cloudUrl }
$env:PRELOOP_URL = $targetUrl

if (Test-PreloopConfirm) {
  Write-Host "Preloop instance: $targetUrl (PRELOOP_CONFIRM)"
  Write-Host "Skipped interactive login. Run: preloop login --url $targetUrl"
  exit 0
}

Write-Host ""
if ([Console]::IsInputRedirected -or -not [Environment]::UserInteractive) {
  Write-Host "Onboarding skipped: stdin is not a terminal; run 'preloop agents onboard' from a terminal after 'preloop login'."
  exit 0
}

Write-Host "The CLI connects your agents to a Preloop control plane."
Write-Host "  Preloop Cloud: $cloudUrl (default)"
Write-Host "  Self-hosted:   e.g. http://localhost:8000"
$custom = Read-PreloopInput "Preloop instance URL [$targetUrl]"
if (-not [string]::IsNullOrWhiteSpace($custom)) {
  $targetUrl = $custom.Trim()
  $env:PRELOOP_URL = $targetUrl
}
Write-Host "Preloop instance: $targetUrl"

$auth = Read-PreloopInput "Sign in (or sign up) now? [Y/s/n]"
if ([string]::IsNullOrWhiteSpace($auth)) { $auth = 'y' }
switch -Regex ($auth.Trim().ToLowerInvariant()) {
  '^(y|yes|l|login)$' {
    & $target login
  }
  '^(s|signup|register|r)$' {
    & $target signup
  }
  default {
    Write-Host "Skipped authentication. When ready, run: preloop login --url $targetUrl"
  }
}

Write-Host ""
Write-Host "You're done when:"
Write-Host "  [ ] You are authenticated (preloop auth status)"
Write-Host "  [ ] Your agents are discovered and onboarded (preloop agents discover)"
Write-Host "  [ ] You have tested an approval path, if your policies require one"
