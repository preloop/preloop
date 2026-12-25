# Signed releases and verification

Editions: Preloop (open source), Preloop Cloud, Preloop Enterprise. Unless stated otherwise, everything on this page ships in the open source Preloop.

Version tags published by `scripts/release.sh` run the GitHub Actions
[Release workflow](https://github.com/preloop/preloop/blob/main/.github/workflows/release.yml),
which uses GitHub OIDC and Sigstore to sign build provenance for the attached
release assets. No developer signing key or additional repository secret is
needed. See the [historical release exception](#historical-release-exception)
for v0.16.0.

The provenance covers CLI binaries, Python packages, the Helm chart, installers,
Compose configuration, SBOMs, and `SHA256SUMS`. The attached
`preloop-v<version>.intoto.jsonl` bundle contains the signed statement, its
certificate, and transparency evidence. The workflow verifies every staged
payload and the manifest before creating the GitHub release; a verification
failure stops publication. Checksums cover every payload, excluding the
manifest itself and the bundle generated afterward.

This attestation proves the asset digest and the GitHub workflow identity. It
is not a promise that the source or dependencies are free of vulnerabilities.
It does not cover GitHub's automatically generated source archives or container
images referenced by the Compose file. The Python source distribution attached
by the workflow is covered. Windows Authenticode is separate: it is applied only
when SignPath is configured. See [the code signing policy](code-signing-policy.md).

## Publishing through release.sh

Follow the [protected-branch release process](releasing.md). Start from a clean
checkout and prepare a release PR:

```bash
./scripts/release.sh 0.17.1 --yes --open-pr
```

Review the version/changelog changes, run release validation, and merge the PR.
Check out its exact merge commit and run `--finalize --target-commit SHA --push-tag`
with the same version. Pushing the `v*` tag
starts the release workflow, including automatic attestation. The helper
refuses to push unless `create-release` in this checkout attests
`release-assets/*`, stages `preloop-v<version>.intoto.jsonl`, and passes
release notes through a file. That job creates a draft only after the signed
bundle is on disk, then publishes the draft only after GitHub lists
`preloop-v<version>.intoto.jsonl` among the release assets. A failed upload
stays a draft. After the push the helper watches the tag run. The
`main` run for the same commit does not count: that run skips Create Release
and still finishes green. The helper exits non-zero if that tag run fails or
the published release is missing the bundle or another required asset.
Running the helper only to prepare files does not publish or sign a release.
Its annotated Git tag is not itself a cryptographic signature; the workflow
signs artifact provenance.

Verify a downloaded asset with the commands below. Keep tag creation restricted
to trusted maintainers and protect changes to `.github/workflows/release.yml`:
a signing identity can attest malicious artifacts if its build workflow is
compromised.

## Verify a downloaded asset

Use a current [GitHub CLI](https://cli.github.com/) with `gh attestation verify`.
This example verifies the Linux AMD64 binary from
[v0.17.1](https://github.com/preloop/preloop/releases/tag/v0.17.1).
For another release with a provenance bundle, get the tag and its expected
commit from a trusted source, such as that release's verification notes.

```bash
RELEASE_TAG=v0.17.1
RELEASE_COMMIT=b46315580acb3b45cfad7590ca6829d0cef9374d
mkdir -p release-check
cd release-check
gh release download "$RELEASE_TAG" --repo preloop/preloop \
  --pattern preloop-linux-amd64 \
  --pattern "preloop-${RELEASE_TAG}.intoto.jsonl"
gh attestation verify ./preloop-linux-amd64 \
  --bundle "./preloop-${RELEASE_TAG}.intoto.jsonl" \
  --repo preloop/preloop \
  --signer-workflow preloop/preloop/.github/workflows/release.yml \
  --source-ref "refs/tags/${RELEASE_TAG}" \
  --source-digest "$RELEASE_COMMIT" \
  --deny-self-hosted-runners
```

Replace the binary filename to verify another attached asset. A successful exit
validates the artifact digest, signature, trust chain, and expected identity.
Modification of a byte, a bundle from another release, or an unexpected signer
causes verification to fail. An expired network request is a failure to verify,
not a reason to bypass verification. The bundle is local, but the CLI may still
need network access to obtain Sigstore trust roots.

For bulk checksum validation, first verify `SHA256SUMS` using the same command,
then run `sha256sum --check SHA256SUMS` (Linux) or
`shasum -a 256 --check SHA256SUMS` (macOS) after downloading the payloads. Plain
checksums without a trusted signature establish file consistency, not publisher
identity. The installers do not currently enforce these attestations; perform
this verification before executing a downloaded installer or binary.

## Install scripts stop on a failed check

`install-cli.sh` and `install-cli.ps1` verify the binary against the
release's `SHA256SUMS`. A mismatch deletes the download and exits 1 in every
case. When the check cannot run (the `SHA256SUMS` file cannot be fetched,
it has no line for the asset, or no SHA-256 tool is installed) the installer
also exits 1, naming the escape `PRELOOP_INSTALL_ALLOW_UNVERIFIED=1`; with
it set, it installs with a warning. The override never accepts a mismatch.

## The CLI manifest an instance pins

Each release renders `cli-manifest.json` (`preloop.cli-manifest.v1`) from
`SHA256SUMS` and the six CLI binaries with `scripts/render-cli-manifest.sh`
and bakes it into the backend image; the release job checks the baked file
against the published `SHA256SUMS` again before the release is created. A
missing asset or a hash that differs fails the release.

An instance serves it at `GET /install/cli-manifest.json` and, for plugin
devices, `GET /api/v1/claude-org/devices/cli-manifest`. Both answer 404 on a
development build. The organization plugin's bootstrap starter and the
inventory-only runner's daily self-update download the asset for their
platform and refuse it unless its SHA-256 (and, for the runner, its size)
equals the manifest. An asset entry may carry
`"signature": {"kind": "apple-notarized" | "authenticode", "identity": ...}`.
Where the platform tool exists (`codesign` on macOS,
`Get-AuthenticodeSignature` on Windows), an asset that fails the signature
check, or is signed by another identity, is refused the same way. The hash
pin comes from the instance, never from the host the binary is downloaded
from.

An operator can pin a different build (for example a hotfix) without an
instance release. To do that, set `PRELOOP_CLI_MANIFEST_FILE` to a file with
the same schema. A file that does not validate is never served, and the error
is logged.

### Check a downloaded binary against the instance

For example, to check a Linux x86-64 download before running it, use the
same instance that the [organization owner selected](guide/clients/claude-organization.md).
Choose the platform and filename for your device. This example needs `jq`
and GNU `sha256sum`.

```bash
set -e
manifest=$(curl -fsS https://preloop.example.com/install/cli-manifest.json)
expected=$(printf '%s' "$manifest" | jq -er '.assets["linux-amd64"].sha256')
printf '%s  %s\n' "$expected" preloop-linux-amd64 | sha256sum --check -
```

Require an `OK` result. If it differs, check the manifest version and download
source. Do not execute the binary.

### Images built outside the release workflow

The manifest is a build output (it is not in git), so an image built from a
checkout of the release tag, such as a downstream distribution that adds its
own plugins, ships without it and answers 404. Organization devices then
report `failed: no_manifest`. Render it in that build, before the image is
assembled:

```sh
sh scripts/fetch-cli-manifest.sh "$(cat VERSION)" \
  backend/preloop/static/installers/cli-manifest.json
```

The script downloads the release's `SHA256SUMS` and the six CLI binaries and
renders with `render-cli-manifest.sh`, so the file is byte-identical to the
one in the release image and fails on any hash that differs.

On Kubernetes, the Helm chart can serve one without a new image: put the file
in a ConfigMap, mount it with `extraVolumes`/`extraVolumeMounts`, and point
`PRELOOP_CLI_MANIFEST_FILE` at it in `extraEnv`.

## OpenSSF Scorecard

The [Signed-Releases check](https://github.com/ossf/scorecard/blob/main/docs/checks.md#signed-releases)
does not read this workflow file or the GitHub Attestations API. Scorecard
v5.5.0 scores up to the last five GitHub releases that have assets. A release
scores 10 when one asset name ends in `.intoto.jsonl`, and 8 for
`.asc`, `.minisig`, `.sig`, `.sign`, or `.sigstore`. `SHA256SUMS` and
Windows Authenticode do not count. The aggregate is the floor of the average.

## Historical release exception

[v0.15.0](https://github.com/preloop/preloop/releases/tag/v0.15.0) shipped with
`preloop-v0.15.0.intoto.jsonl`. [v0.16.0](https://github.com/preloop/preloop/releases/tag/v0.16.0)
shipped without a build-provenance bundle after the Create Release job failed
before attestation. Its `preloop-v0.16.0-historical-endorsement.json` and
`preloop-v0.16.0-historical-endorsement.sigstore` record a later endorsement
of the published assets. That signature establishes endorsement of those bytes
only. Original build provenance requires verifiable evidence from the build.

[v0.17.0](https://github.com/preloop/preloop/releases/tag/v0.17.0) shipped with
its build-provenance bundle. The current workflow writes release notes to a file
and checks that the bundle is attached before publishing the draft.

Continue attaching provenance to each real release. Do not manufacture releases
just to move the scoring window. Re-signing a historical binary today can prove
that today's signer endorsed those bytes, but cannot establish how or where the
old binary was built. Do not label that endorsement as original build provenance
or silently replace historical assets. Historical provenance should only be
published when its actual build evidence is available and verifiable.
