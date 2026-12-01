#Requires -Version 5.1
# Strengthen protection only on disposable GitHub-hosted Windows runners.
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

. "$PSScriptRoot/test-windows-defender.ps1"

function Enable-WindowsDefenderEventLog {
  $log = New-Object System.Diagnostics.Eventing.Reader.EventLogConfiguration 'Microsoft-Windows-Windows Defender/Operational'
  try {
    $log.IsEnabled = $true
    $log.SaveChanges()
  } finally { $log.Dispose() }
}

function Update-GitHubHostedDefenderSignature {
  # Defender can restart while protection is enabled on the hosted image.
  # Retry only RPC failure, service-unavailable, or another-install-in-progress
  # HRESULTs during startup; persistent errors and policy failures still fail.
  for ($attempt = 1; $attempt -le 3; $attempt++) {
    try {
      Update-MpSignature -ErrorAction Stop
      return
    } catch {
      if ($_.FullyQualifiedErrorId -notmatch '^HRESULT 0x(?:800706be|800106ba|80070652)(?:,|$)' -or $attempt -eq 3) {
        throw
      }
      Write-Warning "Defender signature update service is not ready; retrying ($attempt/3)."
      # 0x800706be is a wedged RPC server inside an already-running WinDefend.
      # Hosted images refuse to stop that service, so Restart-Service throws
      # CouldNotStopService and must not fail the job. 0x800106ba means the
      # service is still starting.
      if ($_.FullyQualifiedErrorId -match '^HRESULT 0x800706be(?:,|$)') {
        try {
          Restart-Service -Name WinDefend -Force -ErrorAction Stop
        } catch {
          $stopped = $_.FullyQualifiedErrorId -match 'CouldNotStopService' -or
            $_.Exception.Message -match 'cannot be stopped'
          if (-not $stopped) { throw }
          Write-Warning "WinDefend cannot be stopped on this hosted image; retrying the signature update."
        }
      } elseif ($_.FullyQualifiedErrorId -match '^HRESULT 0x800106ba(?:,|$)') {
        Start-Service -Name WinDefend -ErrorAction Stop
      }
      # 0x80070652 means Windows Update already owns the installer. Leave the
      # running service alone and retry after the competing update completes.
      Start-Sleep -Seconds (5 * $attempt)
    }
  }
}

function Wait-DefenderProtectionActive {
  <#
  .SYNOPSIS
    Poll until Defender reports every protection switch on, within a bound.
  .DESCRIPTION
    Set-MpPreference returns before the engine applies the change, so real-time
    protection can still read as off a second later. The poll only waits; it
    never decides. Assert-DefenderCoverage runs afterwards and still fails
    closed if a switch stays off past the bound.
  #>
  param(
    [ValidateRange(1, 120)][int]$MaxPolls = 30,
    [ValidateRange(1, 10)][int]$IntervalSeconds = 2
  )
  $switches = @('AMServiceEnabled', 'AntivirusEnabled', 'RealTimeProtectionEnabled', 'BehaviorMonitorEnabled', 'IoavProtectionEnabled', 'OnAccessProtectionEnabled')
  for ($poll = 1; $poll -le $MaxPolls; $poll++) {
    $status = Get-MpComputerStatus -ErrorAction Stop
    $off = @($switches | Where-Object { $status.$_ -ne $true })
    if ($off.Count -eq 0) {
      if ($poll -gt 1) { Write-Host "Defender protection active after $poll status checks." }
      return
    }
    # Record why it is still off, so a runner that never recovers can be diagnosed.
    $details = foreach ($name in @('AMRunningMode', 'IsTamperProtected', 'AMProductVersion')) {
      $property = $status.PSObject.Properties[$name]
      if ($property) { "$name=$($property.Value)" }
    }
    Write-Host "Waiting for Defender ($poll/$MaxPolls): $($off -join ', ') off; $($details -join ', ')"
    if ($poll -lt $MaxPolls) { Start-Sleep -Seconds $IntervalSeconds }
  }
}

function Initialize-GitHubHostedDefender {
  if ($env:GITHUB_ACTIONS -ne 'true' -or $env:RUNNER_ENVIRONMENT -ne 'github-hosted' -or $env:OS -ne 'Windows_NT') {
    throw 'Protection setup is restricted to disposable GitHub-hosted Windows runners.'
  }
  # Hosted build images disable protection and exclude build drives by default.
  # Reverse those settings before any release executables are downloaded.
  Start-Service -Name WinDefend -ErrorAction Stop
  Set-MpPreference -DisableRealtimeMonitoring $false -DisableBehaviorMonitoring $false `
    -DisableIOAVProtection $false -DisableScriptScanning $false -DisableBlockAtFirstSeen $false `
    -MAPSReporting Advanced -SubmitSamplesConsent SendSafeSamples -ErrorAction Stop
  $preferences = Get-MpPreference -ErrorAction Stop
  foreach ($name in @('ExclusionPath', 'ExclusionExtension', 'ExclusionProcess', 'ExclusionIpAddress')) {
    $values = @($preferences.$name | Where-Object { $_ })
    if ($values.Count -gt 0) {
      $parameters = @{ ErrorAction = 'Stop' }
      $parameters[$name] = $values
      Remove-MpPreference @parameters
    }
  }
  # GitHub's hosted-compute agent runs a provisioning daemon from the runner
  # temp directory that current signatures flag (actions/runner-images#15272).
  # Without this one exclusion Defender can remove the agent and the job hangs.
  # Release artifacts never live under this path; the gate accepts no other.
  Add-MpPreference -ExclusionPath (Get-RunnerAgentDefenderExclusion) -ErrorAction Stop
  Write-Host "Defender path exclusions: $(@((Get-MpPreference -ErrorAction Stop).ExclusionPath | Where-Object { $_ }) -join ', ')"
  Enable-WindowsDefenderEventLog
  Update-GitHubHostedDefenderSignature
  # When signatures are already current the update returns in well under a
  # second, and an immediate check can see real-time protection still off.
  Wait-DefenderProtectionActive
  Assert-DefenderCoverage | Format-List AMRunningMode, AMEngineVersion, AMProductVersion, AntivirusSignatureVersion, RealTimeProtectionEnabled
}

if ($MyInvocation.InvocationName -ne '.') { Initialize-GitHubHostedDefender }
