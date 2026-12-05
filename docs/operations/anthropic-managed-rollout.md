# Roll out a managed Claude Code hook overlay

Editions: Preloop (open source), Preloop Cloud and Preloop Enterprise. Provider-side services such as Enterprise inference hooks need their own vendor entitlements.

Last source review: 2026-10-10. MDM tenant rollout and real application
enforcement are still unverified on macOS, Windows and Linux.

This page covers how to export a Claude Code *managed settings* overlay (a
system-level settings file that users cannot override) with the Preloop CLI,
deliver it with an MDM tool (mobile device management, such as Jamf or Intune),
and test it before you expand.

## Versions and control ownership

A Team plan pilot can use the vendor's
[server-managed settings](https://code.claude.com/docs/en/server-managed-settings)
and [remote MCP configuration](https://code.claude.com/docs/en/mcp), subject to
the current platform and plan rules. Server-managed settings are available on
Team and Enterprise. They can deliver hooks, `allowManagedPermissionRulesOnly`
and `managedMcpServers` (remote HTTP or SSE, in Claude Code v2.1.259 or later).
Check **Platform availability** in the live vendor instructions before you pick
devices or publish commands.

The client applies these settings. They are not enforced on the provider side:

- the first settings fetch can fail open,
- the user may need to approve them,
- a custom provider or base URL can skip the fetch.

Test the settings in effect, a first fetch during an outage, and alternate
routes on the pinned application version. Enterprise inference hooks are a
separate, optional control with their own entitlement. You do not need them
for a managed Claude Code pilot.

| Pilot choice | Entitlement and benefit | What you still need to prove |
| --- | --- | --- |
| Team managed Code settings and an approved remote MCP server | Team or Enterprise settings and connector eligibility; uses the organization's Claude Code usage | Client-applied settings, resource and network boundaries, and real application acceptance |
| Team self-hosted beta runner | Team or Enterprise beta enabled by an owner; same organization Claude Code usage as hosted sessions | Isolated runner, restricted authority, replay and revocation tests |
| Enterprise provider inference hook | Eligible Enterprise organization and Owner setup | Full inspection, tool and failure settings, and a pilot on each covered surface |
| Console API key or API federation route | Separate API entitlement and billing | Proves nothing about subscription or Enterprise hook coverage |

Preloop tool governance or an owner-run VM does not by itself mean API-rate
billing. Confirm the real inference route and the organization's allowance and
rate limits with the vendor. Changing the model base URL can change both how
settings behave and how you are billed.

The CLI command that exports the overlay, `preloop agents managed-config
claude-code`, first shipped in Preloop v1.0.0. Check the published binary and
release notes before you use a fleet recipe. For Claude Desktop, follow the
[Desktop routing guide](../guide/clients/claude-desktop.md). The Claude Code
overlay does not configure Desktop.

Keep these settings and credentials apart:

| Setting or credential | Owner and purpose | What it does not prove |
| --- | --- | --- |
| Managed Claude Code file (contains no secrets) | MDM or admin delivers the reviewed `PreToolUse` overlay | Enrollment, model route, credential custody or live enforcement |
| Per-user or per-device hook credential | Separately approved Preloop onboarding | Report-only identity or inference provider authority |
| Report-only collector credential | Discovery reporting only | Tool execution, model access or an enforcement result |
| Inference credential or helper | Dedicated gateway or model path | Device attestation, or coverage of every local or cloud tool path |
| Provider-side Enterprise hook | Anthropic organization owner | Unmanaged or personal subscriptions, or unrelated API traffic |
| Device app, network or resource policy | Endpoint and resource administrator | Full coverage of browser or remote cloud sessions |

Never put an account-wide admin token, a subscription OAuth bundle or a signing
secret in an MDM package. A report row means the item was installed,
configured or observed, as that signal defines it. A successful collection
never makes it governed or enforced.

## Export and review the overlay offline

With the CLI installed and an existing parent directory for the output:

```bash
PRELOOP_DISABLE_TELEMETRY=true preloop agents managed-config claude-code \
  --output ./review-bundle --platform darwin \
  --cli-path /opt/preloop/bin/preloop --timeout 300
```

Flags:

- `--output`: the bundle directory. It is never a managed system path.
- `--platform`: `darwin`, `windows` or `linux` (use `linux` for WSL). Defaults
  to the current OS.
- `--cli-path`: the absolute path of the Preloop executable on the target
  device. For Windows, use a reviewed local `.exe` path.
- `--timeout`: hook timeout in seconds, 30 to 3600 (default 300). It must be
  longer than the approval wait you configured plus process start time.
- `--overwrite`: replace existing bundle files.
- `--register`: also register the bundle revision with your account. This
  needs you to be signed in.

Review `managed-settings.json`, `manifest.json` and `preview.txt` in the output
directory. The export does not install, enroll, sign in or read existing
credentials. It writes only `hooks.PreToolUse` with matcher `*`, which calls
the existing Preloop permission hook. See
[Export a managed hook overlay](../guide/clients/claude-code.md#export-a-managed-hook-overlay)
for the file details.

Do not install the overlay until each user who will run the app has their own
hook credential, set up through your approved onboarding process (the manifest
names `preloop agents onboard "Claude Code" --approvals`). If the credential is
missing, the hook denies. Tests cover the exported file format. Whether a real
app honors it is still unverified.

## Stage MDM delivery

These are delivery recipes for operators. They are not verified integrations
with a vendor tenant. See the detailed [staged templates](mdm-recipes.md).
Vendor tenant checks are tracked in
[#1181](https://github.com/preloop/preloop/issues/1181), and application pilot
checks in [#1182](https://github.com/preloop/preloop/issues/1182). The
[endpoint coverage and threat model guide](../guide/endpoint-coverage.md)
explains the limits. This page coordinates those efforts and does not close
them.

| Platform and delivery | What to stage | Evidence the tenant and app must show |
| --- | --- | --- |
| Jamf Pro, macOS | Deliver the reviewed CLI binary and a root-owned reviewed managed file with supported package or script tools. Provision each app user's credential separately. | Effective source, ownership, restart, and harmless allow, deny, outage and rollback on a pinned macOS and app version |
| Fleet, macOS and Linux | Deliver the reviewed file with supported GitOps, package or script tools. Schedule collection as the intended app user. | Real Fleet tenant delivery and per-user inventory. Record the Linux distribution. |
| Intune, macOS | Deliver the Claude Code file with supported package or script tools. For Desktop, use its documented preference payload. | Effective managed source, and app user access to the helper and credential |
| Intune, Windows | Deploy the CLI and the reviewed file with a supported Win32 app or script. Desktop uses its documented machine registry policy. | Local `.exe` path, PowerShell hook support, execution context and app restart |
| Kandji, macOS | Use supported custom package or script delivery with reviewed file ownership and separate user custody. | Tenant entitlement, repeatable delivery, source precedence and rollback |
| Linux or WSL host you manage | The admin installs only the reviewed root-owned file and schedules app user collection separately. | Distribution, desktop or runtime package and a real app result. None verified yet. |

Jamf managed-file delivery is not the same as Jamf's optional native AI
Governance policy. Check that product's entitlement, platform and API
requirements before you choose it. Preloop has no native Jamf API client. Not
every Jamf Pro tenant includes it, and a platform name in this table does not
mean a finished vendor integration.

Use the vendor's [managed settings reference](https://code.claude.com/docs/en/managed-settings)
to confirm which source wins in your pinned app version. The export targets
these paths:

| OS | Managed settings path |
| --- | --- |
| macOS | `/Library/Application Support/ClaudeCode/managed-settings.json` |
| Windows | `C:\Program Files\ClaudeCode\managed-settings.json` |
| Linux and WSL | `/etc/claude-code/managed-settings.json` |

Keep unrelated organization and vendor keys. Use protected ownership and
permissions. User and project settings cannot remove managed hooks, but another
managed source can replace the file. Restart the app and check which source is
in effect before the pilot. Do not turn the export into an unattended
onboarding job for all users.

For discovery reporting, follow the
[report-only token and data minimization rules](../guide/agent-discovery-reporting.md).
Run discovery as the intended app user: a root-only inventory does not prove
that user's settings were checked. Record incomplete scans honestly and never
print credentials. The CLI also supports
[unattended enrollment](../guide/cli.md#unattended-enrollment) for selected
app MCP setup. It does not supply hook or model credentials, and live MDM
acceptance is still pending.

## Run the pilot and know the limits

Start with one synthetic test device and one harmless action. Record the OS,
distribution or build, app, CLI, server and MDM versions, the overlay hash and
the source in effect. Then check:

- allow,
- explicit deny,
- whole-batch deny with no side effects,
- unknown identity,
- missing or revoked credential,
- outage,
- changed policy,
- a second covered client,
- a direct-route attempt,
- drift,
- rollback.

Link the results to the [acceptance matrix](anthropic-acceptance.md). Expand
only after the named owner reviews the real application results.

Local administrators can change local software. Managed defaults do not prove
device identity and do not resist an administrator. That boundary comes from
resource, network and provider services you control from outside the device.
Personal browser accounts, unmanaged devices, remote cloud sessions and
API-to-API traffic need their own controls and tests.

The overlay does not include a Codex adapter, Desktop setup, model route, MCP
allowlist, enrollment or OpenTelemetry settings. The export writes Linux and WSL
paths, but **no Linux distribution has a verified rollout result** yet.

## Roll back

Before you deploy, record the old managed source and its hash, ownership, app
version, credential owners and your independent resource controls. To roll
back:

1. Remove or restore only this rollout's managed keys, using the MDM's
   reviewed rollback tool.
2. Restore the approved app user backup and restart the app. Do not overwrite
   unrelated organization policy or import personal OAuth state.
3. Revoke retired device and hook credentials. Do not replace revoked
   authority automatically.
4. Disable report-only collection separately if needed. It is independent of
   inference and tool control.
5. Check the rollback with harmless app actions and capture the restored
   source.

A failed drift or rollback test stops the rollout.

## Screenshots

MDM and app setting captures are waiting for authorized test tenants and
devices. Capture each delivery policy, the managed source in effect, the
permission and credential health, a denied harmless action and the rollback.
Record the exact OS, app and MDM versions. Preloop UI captures, when they
exist, are labelled as local synthetic fixtures and do not validate a vendor
tenant. See the [screenshot provenance checklist](anthropic-acceptance.md#screenshots).
