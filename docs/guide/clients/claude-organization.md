# Set up Preloop for a Claude organization

Editions: Preloop (open source), Preloop Cloud, Preloop Enterprise.

If your team signs in to Claude Code with Claude Team or Enterprise, start in
**Settings > Claude organization**. A Claude owner pastes one block of managed
settings. Members get the plugin when they start Claude Code. They can report
extensions and use extension controls without installing the CLI or signing in
to Preloop. Members who want the Preloop MCP tools sign in once through `/mcp`.

## Before you start

- You need an account admin in Preloop (`manage_account`) and an **Owner** in
  claude.ai. Find your Claude organization UUID in the Claude admin console.
  Check which email domains should be allowed. The connection and reporting
  work in open source. Some fleet findings and compliance views require
  Cloud or Enterprise.
- Use Claude Code 2.1.259 or newer for managed MCP servers. With a saved
  organization login, 2.1.315 or newer accepts delivery without a security
  prompt if `forceLoginOrgUUID` permits this organization. The plugin image
  tests pin Claude Code 2.1.332. Check `claude --version` on a pilot seat.
- Make sure seats can reach the Preloop HTTPS address and GitHub. Start with
  a test group where your plan allows it. On Team, saving affects the whole
  organization. Save the existing settings and version securely first.
- For API keys, cloud-provider logins or a custom base URL set on the device,
  use [CLI onboarding](../cli.md#agents) or [MDM](../../operations/mdm-recipes.md).
  A seat that never starts Claude Code with the organization login will not
  report through this channel.

## Compose and paste the block

1. In Preloop, open **Settings > Claude organization**. Enter the organization
   UUID and allowed domains, then connect. If another account already has
   this organization, check which account should receive reports before
   accepting the transfer warning. After moving seats, confirm reports in
   the new account before the previous admin disables the old connection
   and requests removal from its devices.
2. Choose what to deliver. For a first inventory, select **Discovery and
   enforcement** and **Plugin only**. Review the choices below before enabling
   a background install on personal machines.
3. Compare **What claude.ai will ask you to review** with your choices. Use
   **Copy** to include the actual keys. The preview masks them. Keep the
   clipboard and the original JSON private.
4. In claude.ai, open **Organization settings > Claude Code > Managed
   settings > Manage**. Merge the block with any settings you already use.
   Review the MCP servers, code and plugins, commands, environment variables
   and installation restrictions in the save dialog. If those differ from
   what you expect, check the merged JSON before saving.
5. Start a session on the pilot device. In Preloop, refresh **Check that it
   took effect** and compare the device's block revision and last report with
   the time you saved. Check the extensions on Compliance.

![Delivery options for tools, discovery, background installation and failure handling](../../assets/screenshots/guide/claude-organization-composer.png)

| Choice | What each seat gets |
| --- | --- |
| Tools | A managed Preloop MCP server. The first time Claude asks for authentication, run `/mcp`, select **preloop** and sign in. |
| Discovery and enforcement | Managed hooks and one plugin from [preloop/claude-plugins](https://github.com/preloop/claude-plugins). The plugin inventories Claude extensions and checks calls against cached decisions. |
| Model routing | Requests go through Preloop on the seat's own subscription, with usage and budgets attributed to the seat. The delivered settings still apply, but Claude Code stops fetching the organization's separate policy from claude.ai. Check `/status` before rolling out routing. |
| Apply approvals in managed settings too | A snapshot of plugin, marketplace, hook and MCP restrictions. Copy and paste again when these change. |
| Claude Code telemetry | Evidence of what sessions loaded. **Include tool details** can send commands and tool inputs to the endpoint. Preloop drops them on arrival. With details off, names can be redacted. [Telemetry and retention](claude-telemetry-ingest.md#from-a-claude-organization) |

**Saving replaces the whole configuration.** Keep unrelated entries. Merge
objects such as `env`, `managedMcpServers` and `enabledPlugins` by key. Combine
hook groups for an event deliberately, avoiding duplicate Preloop entries.
For example, if you already set a language and provide a documentation server,
merging a tools-only block for your instance gives this single object.

```json
{
  "language": "English",
  "managedMcpServers": {
    "docs": {"type": "http", "url": "https://docs.example.com/mcp"},
    "preloop": {"type": "http", "url": "https://preloop.example.com/mcp/v1"}
  }
}
```

A [provided MCP server](https://code.claude.com/docs/en/managed-mcp#how-provided-servers-load)
skips the MCP allowlist check. Verify its URL before saving.
For discovery, keep all the generated hooks, plugin options and environment
variables together. Do not copy a masked preview or paste two JSON objects.

## What happens on a seat

1. Claude Code fetches managed settings at startup or on its next periodic
   check, usually within an hour. Restart to check sooner. Use `/status` and
   `claude doctor` to confirm the remote source.
2. Claude installs the selected plugin. The block registers its hooks too.
   The plugin defers to those hooks to avoid checking a call twice. In a
   fresh or headless session, settings can arrive after plugin loading.
   The block can use cached or seeded scripts immediately. A sync flag in
   the block alone cannot guarantee first-session installation. For headless
   images set `CLAUDE_CODE_SYNC_PLUGIN_INSTALL=1` before launch or use a seed.
3. At session start the plugin claims the device, posts inventory and caches
   decisions. If a headless start missed the hooks, the first unchecked
   extension call can start inventory. Until decisions arrive, the configured
   failure policy applies. A settings or skills change can trigger another
   scan, at most once per minute.
4. The device appears as **Claimed**. If the admin chose automatic installation,
   check again after a minute or two for **Plugin + agent**. The first full
   inventory replaces the plugin inventory on the same device. Subsequent
   hooks hand off to the enrolled CLI. The runner scans daily by default,
   even when the editor is closed, while the user service is running.

![Devices with plugin-only coverage and a verified device with a background agent](../../assets/screenshots/guide/claude-organization-devices.png)

### Choose whether to install the Preloop agent

- **Plugin only** runs during Claude sessions. It lists skills, commands,
  subagents and installed plugins.
- **Show developers a command to run** is normally preselected on first use.
  This mode leaves installation to the developer. The interactive notice
  announces inventory. Share the [bootstrap command](../cli.md#organization-bootstrap)
  with the device's user if they want background scans.
- **Install automatically, with a notice to the developer** downloads a CLI
  and starts an inventory-only service where supported. The service reports
  other agents such as Cursor, plus richer extension inventory for Claude Code
  and Codex. It cannot run flows or grant itself execution consent.

A self-hosted operator can preselect automatic installation for a pilot
organization with `CLAUDE_ORG_AUTO_BOOTSTRAP_PILOT`. Check **Developers may
opt a device out** before sharing the block.

The first interactive session with a pending notice shows the following for
automatic installation. Offer mode shows the first sentence. A headless
session leaves the notice pending for an interactive session.

> Your organization (Example Team) uses Preloop to inventory AI agents and their extensions on this device. A small background service is being installed for your user account. Details and opt-out: https://preloop.example.com/docs/org-device

### Files, processes and network access

Endpoint protection may see `claude` start a shell, then `curl` on Unix or
PowerShell on Windows, followed by `preloop agents bootstrap`. The user service
runs `preloop runner fg --org-bootstrap`. The plugin contacts the configured
instance for enrollment, policy, reports and a [pinned CLI manifest](../../release-verification.md#the-cli-manifest-an-instance-pins).
GitHub hosts the marketplace and the usual release downloads, which can
redirect to GitHub's release asset host. The bootstrap checks the download's
SHA-256 against the instance's manifest before execution. No administrator
rights, browser login or import of subscription credentials is required.
Bootstrap does not write Claude Code user settings, MCP entries or project files.

| Platform | CLI installed by bootstrap | Per-user service definition |
| --- | --- | --- |
| macOS | `~/.local/bin/preloop` | `~/Library/LaunchAgents/ai.preloop.runner.plist` (launchd label `ai.preloop.runner`) |
| Linux | `~/.local/bin/preloop` | `~/.config/systemd/user/preloop-runner.service` (systemd user session) |
| Windows | `%LOCALAPPDATA%\Preloop\bin\preloop.exe` | Task Scheduler logon task `PreloopRunner-<user>`, launcher `%USERPROFILE%\.preloop\runner-task.ps1`, definition `%USERPROFILE%\.preloop\runner-task.xml` |

On macOS and Linux, state lives in `~/.preloop/org-bootstrap/state.json`,
runner state under `~/.preloop/org-bootstrap/runner/` and the local log at
`~/.preloop/logs/org-bootstrap.jsonl`. On Windows the paths are
`%USERPROFILE%\.preloop\org-bootstrap\state.json`,
`%USERPROFILE%\.preloop\org-bootstrap\runner\` and
`%USERPROFILE%\.preloop\logs\org-bootstrap.jsonl`. The service writes
`~/.preloop/runner.log` on macOS and `%USERPROFILE%\.preloop\runner.log`
on Windows. On Linux use `journalctl --user -u preloop-runner.service`.
Without a persistent user session the Linux service can stop at logout.

Run `preloop agents bootstrap --status` for the state and recent steps.
If allowed, `preloop agents bootstrap --opt-out` records the choice with
Preloop, removes the bootstrap service, its credentials and owned binary,
and keeps the log and an `org-bootstrap/opt-out` marker. It needs a valid
device token and a reachable server. The organization plugin still applies.

### Optional local approvals and Agent Control

Automatic installation alone leaves Claude settings untouched. To add
built-in tool approvals and Agent Control, invite the member as a
**Developer** or grant equivalent permissions, verify the device and choose
**Set up approvals and Agent Control on verified devices** under automatic
installation. Paste the updated block. A claim or inventory report alone
cannot authorize this change.

The member needs Node.js 20 or newer and must run `preloop login` for the
same account. Start an interactive session to refresh policy. On the next
interactive start, the notice includes the following text.

> Your organization enables Preloop tool approvals and Agent Control on verified devices. Setup uses your signed-in Preloop account. If needed, run preloop login and restart Claude Code. Run preloop claude for remote control.

The CLI uses that login to set up a local device credential, MCP, approval
hooks and Agent Control. It keeps organization routing and leaves model
credentials alone. Restart Claude Code to load the hooks. Existing local
enrollments, opted-out devices and custom configuration directories need
[manual review](claude-code.md#local-setup-through-claude-organization-settings).
Clearing the checkbox stops future setup. [Offboard the local agent](claude-code.md#rollback-and-offboarding)
separately. The CLI stays on disk when local hooks depend on it.

## Inventory, identity and access

The claim includes the seat email when available, organization, hashed
device and user references, OS and architecture. The plugin can provide
hostname and OS user for display. It reports session and version information,
extension names, scopes, versions, content hashes and scan completeness.
It sends hashed project references. The plugin inventory carries no prompts,
file bodies, hook commands, environment values, OAuth tokens or home paths.
The runner adds [device and agent details](../agent-discovery-reporting.md#what-is-sent)
and can upload redacted extension text when policy allows. Routing, MCP and
telemetry each send their own data.

Every seat can read the block. The enrollment key (`env.PRELOOP_ORG_ENROLL`)
can call `POST /api/v1/claude-org/devices/claim` and
`POST /api/v1/claude-org/devices/plugin-missing`. The second route reports
a missing install and hashed host reference. The key cannot read account
data, submit inventory directly or call the gateway. A member can make a
false claim and report with the resulting device token. Claims are rate
limited and capped. The separate telemetry ingest key can submit events but
cannot read data or verify a device. A member could forge those events too.

- **Claimed** means the device supplied the identity. A matching active
  member is linked by email. [Seat invitations](claude-code.md#invite-one-claude-seat)
  are separate from verification.
- **Verified (gateway)** requires a validated routed request on the same
  connection and session with a matching email. For **Verified (admin)**,
  confirm the device independently and choose **Verify**.
- **Reject** an unfamiliar claim to invalidate its token and prevent another
  claim with that identity. A contradictory routed identity also causes
  rejection. Use **Offboard** to remove a legitimate install.

## What is enforced

The extension hooks check skills, slash commands (including typed commands),
custom subagents and MCP server calls. An installed plugin can supply many
definitions. An inventory entry alone does not mean Claude loaded it or a
hook can stop it. **Loaded** counts distinct seats with load evidence in the last 90 days.
Zero means the account has evidence but none for that extension in the
window. A blank cell means the account has no evidence. Telemetry never
makes an enforcement decision.

With runtime denial enabled (**Block**), an unapproved or undecided reported
extension can be refused, including one with changed pinned content.
An approved plugin can cover its definitions. A name absent from the cache,
such as a built-in command, normally passes. The CLI can also refuse a new
local definition before its first report. Under **Warn**, undecided extensions
are reported. Separate discovery rules can still deny calls.

The shell uses the last reported hash. The CLI rechecks pinned local skills,
commands and subagents at invocation. Neither needs a synchronous server
decision. A fresh cached denial still applies during an outage. When the
cache is missing or stale, **Allow** fails open and **Block extensions until
it can** fails closed. The strict plugin also asks Claude to block on decision
hook failure. These are client-side checks. A disabled or missing hook
cannot guarantee enforcement. The extension matcher leaves built-in Bash
and Edit calls alone. Built-in tool approvals need separately provisioned
[CLI approval hooks](claude-code.md#native-approval-waits). Claude Code hooks
time out. A person may need to approve and the developer may need to retry.

For managed restrictions, review `enabledPlugins`, `deniedMcpServers`,
`strictKnownMarketplaces`, `blockedMarketplaces` and `allowManagedHooksOnly`
when present. Preserve the Preloop marketplace. A root-owned overlay may
lose precedence to server-managed settings. Verify the effective source and
try a harmless disallowed plugin on a pilot seat. Re-paste for overlay or
block changes, including switching to strict. Ordinary runtime decisions
refresh from the server without a new paste.

## Read-only and ephemeral environments

A read-only plugins directory can leave Claude running without the plugin.
Check `claude plugin list` for `preloop@preloop` or `preloop-strict@preloop`.
Use the [image recipes](sandboxed-agents.md#organization-delivery-in-read-only-images).
For an organization login, bake a seed into the image and mount an empty
writable tmpfs on `~/.claude/plugins` so Claude can register the marketplace.
For a fully read-only mount use the directory marketplace and pre-create
the plugin data directory. Supply options at runtime. Never bake keys into
the image.

When plugin data is unwritable, each session claims again without keeping
a token, reports **Read-only environment** and caches decisions in private
temporary storage. Without writable temporary storage the failure policy
applies. Containers, CI and remote environments skip the resident install.
Where there is no stable machine ID, set `PRELOOP_DEVICE_REF` per image pool.
The same connection, device reference and OS user reuse one row even at the
five-device seat limit. Different hostnames can consume separate slots.
Allow for claim rate limits before enabling this in high-volume CI.

## Rotate, revoke and offboard

- **Rotate** issues a replacement key. Copy and save the new block immediately.
  The previous enrollment key has seven days of overlap. The telemetry key
  rotates with it. Check the device revisions before the overlap expires.
- **Revoke** stops current and previous enrollment keys and the associated
  ingest keys immediately. Existing device tokens remain separate. Offboard
  devices if their access must end too.
- To retire one device, choose **Offboard** in its row. Keep the device
  online and confirm it changes from **Offboarding** to **Offboarded**.
  An offline device can be marked offboarded by the server after 30 days.
  That state alone cannot prove local removal.

To stop organization discovery everywhere, follow this order.

1. Clear **Discovery and enforcement** in Preloop. Keep the existing Claude
   block in place for now. New claims stop. The plugin files and any
   installed services are still on disk.
2. Choose **Offboard all devices**. Allow the next runner poll or plugin
   contact to remove the service, local credential and bootstrap state.
   Only a matching bootstrap-owned binary is removed. An independently
   installed CLI and the local bootstrap log remain.
3. Remove the generated hooks, enrollment variables, plugin options,
   enablement and unneeded marketplace entries in claude.ai. Remove any
   unwanted routing, MCP, telemetry and overlay entries too. Preserve other
   settings. Claude can leave disabled plugin files and caches on disk.
   Verify the settings source and service list after restart.

## Troubleshooting

| Symptom or reported reason | What to check |
| --- | --- |
| No device | Check the organization login, domain, capacity, network and `claude plugin list`. Check the missing-plugin count. Compare the seat list with the Claude roster. |
| Custom base URL | Run `preloop agents status "Claude Code"`. A local `ANTHROPIC_BASE_URL` can prevent fetching the block. Remove the shell override or use `preloop agents offboard "Claude Code" --local-only` to restore a previous local enrollment, then restart and check `/status`. |
| Older block | Merge the latest copied block and save it again. Check after a new session. Plugin code updates can take several minutes interactively and may never arrive in headless sessions. Rebuild seeded images. |
| Windows without Git Bash | Check Windows PowerShell 5.1, script policy and Task Scheduler. Test a known denied skill and confirm ordinary Bash calls are unaffected where available. |
| `container` | Expected skip for containers, CI, Codespaces and remote sessions. Use the image recipe. |
| `read_only` | Check the home and plugin data mounts. Allow private temporary storage for decisions. |
| `unsupported_platform` | Compare the OS and architecture with the manifest assets. |
| `no_sha_tool` | Provide `shasum`, `sha256sum` or the supported PowerShell runtime. |
| `no_service_manager` | Check launchd, a systemd user session or Windows Task Scheduler. |
| `already_onboarded` | Check the existing user runner before changing the device. |
| `runner_forbidden` | Review the account runner policy or keep plugin-only coverage. |
| `binary_guarded` | An older binary is write-protected. Ask its owner to update it. |
| `no_manifest` | Use a release image with a CLI manifest or configure the operator override. |
| `download_failed` | Check access to the release host and its redirects. |
| `checksum_mismatch` | Stop. Check the release against the instance manifest before retrying. |
| `exchange_failed` | Check connection status, the device claim and runner eligibility. |
| `service_install_failed` | Check user service permissions, endpoint protection and the bootstrap log. |
| `offline` | Restore access to the instance, including trusted TLS certificates. |
| `other` | Inspect the local bootstrap log for the step that failed. |

Most failures retry after six hours. A checksum mismatch or guarded binary
waits for a manifest or policy change.
