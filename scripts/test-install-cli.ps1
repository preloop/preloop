#Requires -Version 5.1
<#
.SYNOPSIS
  Run offline Windows installer regression tests without external modules.
.DESCRIPTION
  Uses a harmless locally compiled executable and mocked downloads. Each case
  runs the actual installer in a child Windows PowerShell. Temporary files and
  the original user PATH are restored even when an assertion fails.
#>
[CmdletBinding()]
param(
  [string]$Case,
  [string]$Fixture,
  [string]$TestRoot,
  [string]$Installer = (Join-Path $PSScriptRoot 'install-cli.ps1')
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$env:PRELOOP_DISABLE_TELEMETRY = 'true'

if ($Case) {
  $env:PRELOOP_VERSION = '1.1.0-rc.1'
  $env:PRELOOP_REPO = 'example/fixture'
  $env:PRELOOP_CONFIRM = if ($Case.StartsWith('success-stdin-')) { '' } else { '1' }
  $env:PROCESSOR_ARCHITECTURE = 'AMD64'
  $env:PROCESSOR_ARCHITEW6432 = ''
  $env:INSTALL_DIR = Join-Path $TestRoot 'install'
  $env:USERPROFILE = Join-Path $TestRoot 'profile'
  $env:PRELOOP_TEST_EXECUTION_LOG = Join-Path $TestRoot 'executed.txt'
  # Cases named *override* set the escape for an unverifiable download
  # (#2867); a mismatch must still stop.
  $env:PRELOOP_INSTALL_ALLOW_UNVERIFIED = if ($Case.Contains('override')) { '1' } else { '' }
  $fixtureHash = (Get-FileHash -LiteralPath $Fixture -Algorithm SHA256).Hash
  $env:PRELOOP_TEST_LOOKUP_LOG = Join-Path $TestRoot 'lookups.txt'
  if ($Case.StartsWith('success-instance-')) {
    # The target instance is a mock; nothing is contacted.
    if ($Case -eq 'success-instance-account') {
      # No PRELOOP_URL: the installed CLI's active account names the instance.
      Remove-Item Env:PRELOOP_URL -ErrorAction SilentlyContinue
      $env:PRELOOP_TEST_ACCOUNT_URL = 'https://preloop.example.com'
    } else {
      $env:PRELOOP_URL = 'https://preloop.example.com/'
    }
    # Only the explicit case keeps the pinned version; the others must look it up.
    if ($Case -ne 'success-instance-explicit') { $env:PRELOOP_VERSION = '' }
  }

  if ($Case -eq 'no-compatible-release') { $env:PRELOOP_VERSION = '' }

  function Invoke-RestMethod {
    param([string]$Uri, [int]$TimeoutSec)
    Add-Content -LiteralPath $env:PRELOOP_TEST_LOOKUP_LOG -Value $Uri
    if ($Uri -eq 'https://preloop.example.com/api/v1/version') {
      if ($Case -eq 'success-instance-unbounded') {
        # min 1.0.0 and no maximum. The installer must not use this.
        return [pscustomobject]@{
          server_version = '9.9.9'
          min_client_version = '1.0.0'
          max_client_version = ''
        }
      }
      if ($Case -in @('success-instance-version', 'success-instance-account')) {
        return [pscustomobject]@{ server_version = '1.1.0-rc.1'; max_client_version = '1.1.0-rc.1' }
      }
      throw 'Fixture instance is unreachable.'
    }
    if ($Uri -eq 'https://api.github.com/repos/example/fixture/releases?per_page=10&page=1') {
      return [pscustomobject]@{ tag_name = 'v1.2.4'; assets = @([pscustomobject]@{ name = 'preloop-linux-amd64' }) }
    }
    if ($Uri -eq 'https://api.github.com/repos/example/fixture/releases?per_page=10&page=2') {
      if ($Case -eq 'no-compatible-release') { return }
      return [pscustomobject]@{ tag_name = 'v1.2.3-rc.12'; assets = @([pscustomobject]@{ name = 'preloop-windows-amd64.exe' }) }
    }
    throw "Unexpected request: $Uri"
  }

  function Invoke-WebRequest {
    param([string]$Uri, [string]$OutFile, [switch]$UseBasicParsing)
    if ($Case -eq 'no-compatible-release') { throw "Unexpected download: $Uri" }
    $expectedTag = if ($Case.StartsWith('success-instance-') -and $Case -ne 'success-instance-explicit') {
      'v1.2.3-rc.12'
    } else {
      'v1.1.0-rc.1'
    }
    if (-not $Uri.StartsWith("https://github.com/example/fixture/releases/download/$expectedTag/")) {
      throw "Installer requested $Uri; expected $expectedTag."
    }
    if ($Uri.EndsWith('/SHA256SUMS')) {
      $valid = "$fixtureHash  preloop-windows-amd64.exe"
      $sumsCase = $Case -replace '^success-override-', '' -replace '-override$', ''
      switch ($sumsCase) {
        'unavailable' {
          Set-Content -LiteralPath $OutFile -Value 'partial response' -Encoding ASCII
          throw 'Fixture checksum download failed.'
        }
        'malformed' { $content = 'not-a-hash  preloop-windows-amd64.exe' }
        'missing' { $content = "$fixtureHash  preloop-linux-amd64" }
        'empty' { $content = '' }
        'duplicate' { $content = "$valid`n$valid" }
        'duplicate-malformed' { $content = "$valid`ninvalid  preloop-windows-amd64.exe" }
        'mismatch' { $content = (('0' * 64) + '  preloop-windows-amd64.exe') }
        'success-binary' { $content = "$($fixtureHash.ToLowerInvariant()) *preloop-windows-amd64.exe`n$fixtureHash  preloop-linux-amd64`n" }
        default { $content = $valid }
      }
      Set-Content -LiteralPath $OutFile -Value $content -Encoding ASCII
    } else {
      Copy-Item -LiteralPath $Fixture -Destination $OutFile
      Set-Content -LiteralPath $OutFile -Stream Zone.Identifier -Value "[ZoneTransfer]`r`nZoneId=3" -Encoding ASCII
      if ($Case -eq 'binary-unavailable') { throw 'Fixture binary download failed after partial write.' }
    }
  }

  function Unblock-File { throw 'Installer must not remove download-zone metadata.' }
  function Add-MpPreference { throw 'Installer must not change Defender preferences.' }
  function Set-MpPreference { throw 'Installer must not change Defender preferences.' }
  function Remove-MpPreference { throw 'Installer must not change Defender preferences.' }

  & $Installer
  exit 0
}

function Assert-True {
  param([bool]$Condition, [string]$Message)
  if (-not $Condition) { throw $Message }
}

$root = Join-Path ([IO.Path]::GetTempPath()) ('preloop-installer-tests-' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $root | Out-Null
$originalUserPath = [Environment]::GetEnvironmentVariable('Path', 'User')
$originalTemp = $env:TEMP
$originalTmp = $env:TMP
$fixturePath = Join-Path $root 'fixture.exe'
$passed = 0
try {
  # Compile a benign program that only records invocation and prints a version.
  Add-Type -TypeDefinition @'
using System;
using System.IO;
public static class InstallerFixture {
    public static int Main(string[] args) {
        File.AppendAllText(Environment.GetEnvironmentVariable("PRELOOP_TEST_EXECUTION_LOG"), string.Join(" ", args) + "\n");
        if (string.Join(" ", args) == "accounts current") {
            Console.WriteLine("API URL: " + Environment.GetEnvironmentVariable("PRELOOP_TEST_ACCOUNT_URL"));
            return 0;
        }
        Console.WriteLine("preloop installer test fixture");
        return 0;
    }
}
'@ -OutputAssembly $fixturePath -OutputType ConsoleApplication
  $expectedHash = (Get-FileHash -LiteralPath $fixturePath -Algorithm SHA256).Hash
  $cases = @('success', 'success-binary', 'unavailable', 'malformed', 'missing', 'empty', 'duplicate', 'duplicate-malformed', 'mismatch', 'binary-unavailable', 'success-stdin-closed', 'success-stdin-pipe',
    'success-instance-version', 'success-instance-unreachable', 'success-instance-unbounded', 'success-instance-account', 'success-instance-explicit',
    'success-override-unavailable', 'success-override-missing', 'mismatch-override', 'no-compatible-release')
  foreach ($testCase in $cases) {
    $caseRoot = Join-Path $root $testCase
    $installDir = Join-Path $caseRoot 'install'
    $downloadDir = Join-Path $caseRoot 'downloads'
    New-Item -ItemType Directory -Path $installDir, $downloadDir -Force | Out-Null
    $target = Join-Path $installDir 'preloop.exe'
    [IO.File]::WriteAllText($target, 'previous installation must survive verification failures')
    if ($testCase -eq 'success-instance-account') {
      # An installed CLI configured for a self-hosted instance.
      Copy-Item -LiteralPath $fixturePath -Destination $target -Force
    }
    $previousHash = (Get-FileHash -LiteralPath $target -Algorithm SHA256).Hash
    $profileDir = Join-Path $caseRoot 'profile'
    $clientDir = Join-Path $profileDir '.preloop'
    New-Item -ItemType Directory -Path $clientDir -Force | Out-Null
    if ($testCase -eq 'success-instance-account') {
      Set-Content -LiteralPath (Join-Path $clientDir 'config.yaml') -Value "api_url: 'https://preloop.example.com'"
    }
    Set-Content -LiteralPath (Join-Path $clientDir 'client_id') -Value 'synthetic-client-id'
    Set-Content -LiteralPath (Join-Path $profileDir 'agent-config.json') -Value '{"mcpServers":{}}'
    $before = @(Get-ChildItem -LiteralPath $profileDir -Recurse -File | ForEach-Object {
      "$($_.FullName)|$((Get-FileHash -LiteralPath $_.FullName).Hash)|$($_.LastWriteTimeUtc.Ticks)"
    })
    $env:TEMP = $downloadDir
    $env:TMP = $downloadDir
    $arguments = @('-NoProfile', '-NonInteractive', '-File', "`"$PSCommandPath`"", '-Case', $testCase,
      '-Fixture', "`"$fixturePath`"", '-TestRoot', "`"$caseRoot`"", '-Installer', "`"$Installer`"")
    if ($testCase.StartsWith('success-stdin-')) {
      $info = New-Object System.Diagnostics.ProcessStartInfo
      $info.FileName = "$PSHOME\powershell.exe"
      $info.Arguments = $arguments -join ' '
      $info.UseShellExecute = $false
      $info.RedirectStandardInput = $true
      $info.RedirectStandardOutput = $true
      $info.RedirectStandardError = $true
      $process = [Diagnostics.Process]::Start($info)
      if ($testCase -eq 'success-stdin-pipe') { $process.StandardInput.WriteLine("y`ny`ny") }
      $process.StandardInput.Close()
      $stdout = $process.StandardOutput.ReadToEnd()
      $stderr = $process.StandardError.ReadToEnd()
      $process.WaitForExit()
      Set-Content -LiteralPath (Join-Path $caseRoot 'stdout.txt') -Value $stdout
      Set-Content -LiteralPath (Join-Path $caseRoot 'stderr.txt') -Value $stderr
      Assert-True ($stdout.Contains('Onboarding skipped')) "$testCase did not explain skipped onboarding."
      $after = @(Get-ChildItem -LiteralPath $profileDir -Recurse -File | ForEach-Object {
        "$($_.FullName)|$((Get-FileHash -LiteralPath $_.FullName).Hash)|$($_.LastWriteTimeUtc.Ticks)"
      })
      Assert-True (($before -join "`n") -eq ($after -join "`n")) "$testCase changed fixture home."
    } else {
      $process = Start-Process -FilePath "$PSHOME\powershell.exe" -ArgumentList $arguments -Wait -PassThru -NoNewWindow `
        -RedirectStandardOutput (Join-Path $caseRoot 'stdout.txt') `
        -RedirectStandardError (Join-Path $caseRoot 'stderr.txt')
    }
    $success = $testCase.StartsWith('success')
    if ($testCase.StartsWith('success-instance-')) {
      $stdout = Get-Content -LiteralPath (Join-Path $caseRoot 'stdout.txt') -Raw
      $lookupLog = Join-Path $caseRoot 'lookups.txt'
      $lookups = if (Test-Path -LiteralPath $lookupLog) { Get-Content -LiteralPath $lookupLog -Raw } else { '' }
      switch ($testCase) {
        'success-instance-version' {
          Assert-True ($lookups.Contains('releases?per_page=10&page=2')) "$testCase did not look past the first release page."
          Assert-True (-not $lookups.Contains('/api/v1/version')) "$testCase asked the instance for a CLI version."
          Assert-True (-not $stdout.Contains('did not report')) "$testCase warned that the instance omitted a version."
          Assert-True (-not $stdout.Contains('accepts.')) "$testCase claimed the instance chose the CLI."
        }
        'success-instance-unreachable' {
          Assert-True ($lookups.Contains('releases?per_page=10&page=2')) "$testCase did not look past the first release page."
          Assert-True (-not $stdout.Contains('did not report')) "$testCase warned about an unreachable instance."
        }
        'success-instance-unbounded' {
          Assert-True ($lookups.Contains('releases?per_page=10&page=2')) "$testCase did not look past the first release page."
          Assert-True (-not $lookups.Contains('/api/v1/version')) "$testCase used the unbounded version response."
          Assert-True (-not $stdout.Contains('did not report')) "$testCase treated an empty maximum as no answer."
        }
        'success-instance-account' {
          Assert-True ($lookups.Contains('releases?per_page=10&page=2')) "$testCase did not look past the first release page."
          Assert-True (-not $lookups.Contains('/api/v1/version')) "$testCase asked the account's instance for a CLI version."
          Assert-True ($stdout.Contains('Preloop instance: https://preloop.example.com (PRELOOP_CONFIRM)')) "$testCase did not sign in to the account's instance."
        }
        'success-instance-explicit' {
          Assert-True ($lookups -eq '') "$testCase looked up a version despite PRELOOP_VERSION."
          Assert-True (-not $stdout.Contains('Installing CLI 1.1.0-rc.1')) "$testCase printed an instance version note."
        }
      }
    }
    $stderr = Get-Content -LiteralPath (Join-Path $caseRoot 'stderr.txt') -Raw
    if ($testCase -eq 'no-compatible-release') {
      $lookupLog = Join-Path $caseRoot 'lookups.txt'
      $lookups = Get-Content -LiteralPath $lookupLog -Raw
      Assert-True ($lookups.Contains('releases?per_page=10&page=2')) "$testCase did not check the next release page."
      Assert-True ($stderr -match 'Could not find a published Preloop release with preloop-windows-amd64.exe') "$testCase did not explain the missing build."
    }
    Assert-True (($process.ExitCode -eq 0) -eq $success) "$testCase unexpected exit $($process.ExitCode): $stderr"
    Assert-True (Test-Path -LiteralPath $target) "$testCase removed the installed file."
    $actualHash = (Get-FileHash -LiteralPath $target -Algorithm SHA256).Hash
    $executionLog = Join-Path $caseRoot 'executed.txt'
    if ($testCase.StartsWith('success-override-')) {
      $stdoutText = Get-Content -LiteralPath (Join-Path $caseRoot 'stdout.txt') -Raw
      Assert-True ("$stdoutText$stderr" -match 'without verification') "$testCase did not warn that the download is unverified."
    }
    if ($success) {
      Assert-True ($actualHash -eq $expectedHash) "$testCase did not install the verified binary."
      Assert-True (Test-Path -LiteralPath $executionLog) "$testCase did not execute the verified binary."
      $expectedCalls = if ($testCase -eq 'success-instance-account') { "accounts current`nversion" } else { 'version' }
      Assert-True (((Get-Content -LiteralPath $executionLog -Raw).Trim() -replace "`r", '') -eq $expectedCalls) "$testCase invoked an unexpected command."
      $zone = Get-Content -LiteralPath $target -Stream Zone.Identifier -Raw
      Assert-True ($zone -match 'ZoneId=3') "$testCase removed download-zone metadata."
    } else {
      Assert-True ($actualHash -eq $previousHash) "$testCase replaced the previous installation."
      Assert-True (-not (Test-Path -LiteralPath $executionLog)) "$testCase executed an unverified binary."
      Assert-True ([Environment]::GetEnvironmentVariable('Path', 'User') -eq $originalUserPath) "$testCase changed the user PATH."
    }
    Assert-True (@(Get-ChildItem -LiteralPath $downloadDir -Force).Count -eq 0) "$testCase left downloaded temporary files behind."
    [Environment]::SetEnvironmentVariable('Path', $originalUserPath, 'User')
    $passed++
    Write-Host "PASS $testCase"
  }
  Write-Host "$passed Windows installer regression cases passed."
} catch {
  Write-Warning "Installer test failed. Case artifacts: $root"
  throw
} finally {
  [Environment]::SetEnvironmentVariable('Path', $originalUserPath, 'User')
  $env:TEMP = $originalTemp
  $env:TMP = $originalTmp
  if ($passed -eq $cases.Count) { Remove-Item -LiteralPath $root -Recurse -Force }
}
