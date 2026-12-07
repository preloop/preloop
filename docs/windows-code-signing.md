# Sign Windows CLI releases with SignPath Foundation

Editions: Preloop (open source), Preloop Cloud, Preloop Enterprise. Unless stated otherwise, everything on this page ships in the open source Preloop.

> **Code signing policy (user-facing):** see
> [code-signing-policy.md](./code-signing-policy.md).
> Free code signing provided by [SignPath.io](https://about.signpath.io/),
> certificate by [SignPath Foundation](https://signpath.org/).

This page is for maintainers. It explains how the release workflow signs the
Windows CLI and how it checks each build with Microsoft Defender. *Authenticode*
is the Windows code signing format. [SignPath Foundation](https://signpath.org/)
signs open source projects for free.

## Current state

- The CI setup is complete. Signing starts working as soon as the SignPath
  secrets and variables from [step 3](#3-add-github-actions-secrets-and-variables)
  exist on the repository.
- Until then, releases publish **unsigned** Windows binaries. Final tags still
  require a passing [Defender scan](#defender-release-validation).
- The repository variable `SIGNPATH_SIGNING_REQUIRED` decides whether an
  unsigned release is allowed:
    - Unset, or anything other than `true`: a missing credential gives a
      warning and an unsigned release.
    - `true`: the `Check SignPath configuration` step **fails the release** when
      the SignPath secrets or variables are missing, so signing cannot quietly
      stop.
- Set `SIGNPATH_SIGNING_REQUIRED=true` only in
  [step 4](#4-verify-on-the-next-tag-then-make-signing-required), after the
  first signed release is checked. If you set it before SignPath approval,
  every release fails.

The CI setup lives in `.github/workflows/release.yml` (the `sign-windows-cli`
job) and `.signpath/artifact-configurations/windows-cli.xml`.

## What the workflow does

Once the SignPath secrets and variables are set on `preloop/preloop`:

1. Release builds embed PE version metadata (`CompanyName`, `ProductName` and
   so on).
2. The Windows `*.exe` artifacts are uploaded to GitHub Actions.
3. SignPath signs them with Authenticode.
4. The signed binaries pass the required Defender validation.
5. The signed binaries and `SHA256SUMS` are attached to the GitHub release.

No private key is stored in GitHub. SignPath keeps the certificate in a
hardware security module (HSM).

## One-time setup for maintainers

These steps cannot be done from the code alone.

### 1. Apply to SignPath Foundation

1. Open [SignPath Foundation](https://signpath.org/).
2. Apply with the repository that publishes releases:
   `https://github.com/preloop/preloop`.
3. Describe the product (the Preloop CLI) and why it needs signing (Defender
   and SmartScreen false positives on unsigned Go binaries).
4. Wait for approval. This often takes one to two weeks.

Only an organization owner or maintainer with authority over the repository can
do this.

### 2. Configure the SignPath project

After approval, in the SignPath UI:

1. Create or open an organization and note its **Organization ID** (a UUID).
2. Create a project, for example with the slug `preloop`.
3. Link **Trusted Build System > GitHub.com** for `preloop/preloop`.
4. When asked, install the **SignPath GitHub App** on the `preloop`
   organization or repository.
5. Add an **Artifact Configuration**:
    - Slug: `windows-cli`
    - XML: copy it from [`.signpath/artifact-configurations/windows-cli.xml`](https://github.com/preloop/preloop/blob/main/.signpath/artifact-configurations/windows-cli.xml)
6. Add a **Signing policy**, for example with the slug `release-signing`:
    - Limit it to tag builds (`refs/tags/v*`) if your policy requires it.
    - Give submitter permission to the bot or user that owns the API token.

### 3. Add GitHub Actions secrets and variables

Add them at `https://github.com/preloop/preloop/settings/secrets/actions`:

| Kind | Name | Value |
|------|------|-------|
| **Secret** | `SIGNPATH_API_TOKEN` | SignPath API token that can submit signing requests |
| **Variable** | `SIGNPATH_ORGANIZATION_ID` | SignPath organization UUID |
| **Variable** | `SIGNPATH_PROJECT_SLUG` | For example `preloop` |
| **Variable** | `SIGNPATH_SIGNING_POLICY_SLUG` | For example `release-signing` |
| **Variable** | `SIGNPATH_ARTIFACT_CONFIGURATION_SLUG` | Optional. The workflow defaults to `windows-cli`. |

Optional:

| Kind | Name | Purpose |
|------|------|---------|
| **Secret** | `VIRUSTOTAL_API_KEY` | Upload the Windows CLI binaries to VirusTotal on each tagged release |

### 4. Verify on the next tag, then make signing required

1. Tag a release (`vX.Y.Z`) as usual.
2. Check that the `Sign Windows CLI` job runs and does not skip SignPath.
3. On a Windows machine, run:

    ```powershell
    Get-AuthenticodeSignature .\preloop-windows-amd64.exe
    # Status should be Valid after SignPath is enabled
    ```

4. Set the repository **variable** `SIGNPATH_SIGNING_REQUIRED=true`. From then
   on, a release with missing SignPath credentials fails instead of publishing
   unsigned binaries.

Until step 3 is done, the workflow prints a warning and publishes **unsigned**
binaries, but only after the Defender check passes and only while
`SIGNPATH_SIGNING_REQUIRED` is not `true`.

## Status checklist

| Priority | Item | Status |
|----------|------|--------|
| **P0** | Fix `detect_arch` for Git Bash `i686` and WOW64 | Done in `scripts/install-cli.sh` |
| **P0** | Ship the PowerShell installer as the Windows install path | Done: `scripts/install-cli.ps1` and docs |
| **P1** | Authenticode-sign Windows release binaries (SignPath) | Wired. Turn on with the secrets on this page. |
| **P1** | Embed PE version info (`go-winres`) | Done in the release `build-cli` job |
| **P1** | Scan each Windows release on VirusTotal | Wired. Needs the optional `VIRUSTOTAL_API_KEY`. |
| **P1** | Submit Microsoft WDSI false positives when flagged | Manual (see below); the portal cannot be automated |
| **P2** | Docs: Windows install, Defender recovery, checksums | Done: [windows-cli.md](./windows-cli.md) and `SECURITY.md` |
| **P2** | `go install` or build-from-source fallback | Done: root `README.md` and `cli/README.md` |

## After each Windows release

When `VIRUSTOTAL_API_KEY` is set, the release workflow uploads
`preloop-windows-*.exe` to VirusTotal. The job is read-only and does not change
the release notes.

After each Windows release, especially while SignPath reputation is still
building:

1. Read the VirusTotal job output and look up each released binary by its
   SHA-256 hash. If the secret is not set, upload the files by hand.
2. If Microsoft flags a binary, submit a false positive at
   [WDSI file submission](https://www.microsoft.com/en-us/wdsi/filesubmission)
   with the GitHub release URL and the source repository.
3. Keep PE metadata and signing on. Reputation builds up over signed releases.

For install paths and Defender recovery steps for users, see
[windows-cli.md](./windows-cli.md).

## Defender release validation

The `validate-windows-cli` job scans the finalized Windows AMD64 and ARM64
binaries after the signing job. For final tags, `release-audit` requires the
scan to pass before publication. For prerelease tags such as `v1.1.0-rc.12`,
the scan still runs and a scan failure is advisory.

### Runner setup

Before it downloads the release files, the job runs
`scripts/prepare-windows-defender.ps1` on its throwaway GitHub-hosted runner.
The script:

- turns on Defender protections,
- removes the exclusions the hosted build image ships with,
- refuses to run anywhere else, and fails if policy blocks turning protection
  on,
- waits up to 60 seconds for Defender to apply the change, because Defender
  applies it in the background.

The idle-gated nightly runs the Windows security workflow, which exercises this
setup and the real scanner.

The setup adds exactly one exclusion,
`%SystemDrive%\Users\*\AppData\Local\Temp\provjobd.exe*`, for GitHub's
hosted-runner provisioning daemon
([actions/runner-images#15272](https://github.com/actions/runner-images/issues/15272)).

### What the validation checks

`scripts/test-windows-defender.ps1`:

1. Updates Defender intelligence.
2. Requires active antivirus, real-time, behavior, cloud and download
   protection, with no exclusions other than the runner one above. It refuses
   artifacts under that excluded path.
3. Scans both executables.
4. On AMD64, with telemetry off, runs `version`, `--help` and
   `agents discover --inventory`. The last one is offline discovery. It must
   print JSON and does not depend on the server version.
5. Watches the unchanged files for ten minutes.

The job fails on any of these:

- a threat event or remediation that names the artifact directory, a
  `preloop-windows-*.exe` file, a process started from one, or no path at all;
- loss of real-time protection;
- a missing or changed file;
- a failed command;
- required protection that is not available.

Other detections are recorded under `unrelated_detections` in the report and
raised as workflow warnings. Active exclusions are recorded as
`defender_exclusions`.

The workflow never turns protection off and never removes Mark of the Web. The
validation script does not change security settings. The setup script only
makes them stricter. A runner that cannot meet these rules blocks the release
instead of reporting a clean scan.

### The report

The `windows-defender-report` Actions artifact keeps the JSON evidence and the
scan and command logs, even when the job fails. The report records file hashes,
Authenticode status, OS, Defender engine, platform and signature versions,
timestamps and detected threats.

Limits:

- ARM64 coverage is a static scan on an AMD64 machine. The job does not run the
  ARM64 binary natively.
- It does not prove SmartScreen reputation or acceptance by a corporate EDR
  (endpoint detection and response) tool.
- Future Defender intelligence may give a different verdict.
- Signing identifies the publisher. It does not guarantee a clean malware
  verdict.

### Reproduce the check locally

On a throwaway AMD64 Windows host with Defender already on:

```powershell
$env:PRELOOP_DISABLE_TELEMETRY = 'true'
./scripts/test-windows-defender.ps1 -ArtifactDirectory ./windows-artifacts `
  -ReportPath ./windows-defender-report/result.json -ObservationSeconds 600
```

The directory must contain the final `preloop-windows-amd64.exe` and
`preloop-windows-arm64.exe`. Keep the report. If you suspect a false positive,
submit it to Microsoft with the exact release hash. Never bypass a failed check.

## Related

- [Code signing policy](code-signing-policy.md)
- [Release verification](release-verification.md)
- [Windows CLI](windows-cli.md)
