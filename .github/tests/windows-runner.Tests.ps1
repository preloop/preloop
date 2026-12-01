BeforeAll {
  . "$PSScriptRoot/../scripts/check-windows-runner.ps1"
}

Describe 'Disposable Defender infrastructure classification' {
  It 'retries unavailable protection and known service HRESULTs' {
    Test-RetryableDefenderSetup -Message 'Defender coverage unavailable: AntivirusEnabled is not enabled.' -ErrorId '' | Should -BeTrue
    Test-RetryableDefenderSetup -Message 'RPC unavailable' -ErrorId 'HRESULT 0x800706be,Update-MpSignature' | Should -BeTrue
  }
  It 'does not retry policy failures, detections or unknown exceptions' {
    foreach ($message in @('Defender exclusions prevent an unqualified validation: ExclusionPath.', 'Malware detected in preloop.exe', 'unknown error', 'Defender must be in Normal mode.')) {
      Test-RetryableDefenderSetup -Message $message -ErrorId 'Unknown' | Should -BeFalse
    }
  }
  It 'retries the exact message seen when real-time protection never started' {
    Test-RetryableDefenderSetup -Message 'Defender coverage unavailable: RealTimeProtectionEnabled is not enabled.' -ErrorId 'Defender coverage unavailable: RealTimeProtectionEnabled is not enabled.' | Should -BeTrue
  }
  It 'does not retry near-miss coverage messages or other HRESULTs' {
    foreach ($message in @('Defender coverage unavailable: SomethingElse is not enabled.', 'Defender coverage unavailable: RealTimeProtectionEnabled is not enabled. extra', 'Defender antivirus signatures are stale.', 'Defender protection disabled: DisableRealtimeMonitoring.')) {
      Test-RetryableDefenderSetup -Message $message -ErrorId 'Unknown' | Should -BeFalse
    }
    Test-RetryableDefenderSetup -Message 'access denied' -ErrorId 'HRESULT 0x80070005,Update-MpSignature' | Should -BeFalse
  }
}
