# Claude Code Reference

Editions: OSS, Cloud, Enterprise. Unless stated otherwise, everything on this page ships in OSS.

How to onboard Claude Code (Anthropic's agentic coding CLI) into Preloop's Safety Layer with the `preloop` CLI.

---

## Overview

Preloop governs Claude Code on two planes:

- **Tool calls**: a managed `preloop` MCP server entry routes governed tools through the **Preloop MCP Firewall**, where access rules (allow / deny / require_approval) and approval workflows apply.
- **Model traffic**: onboarding can rewrite Claude Code's environment so model calls go through the **Preloop Gateway** using a managed model alias, giving you cost analytics and budget controls.

Onboarding offers a **native tool-approval hook**, with Yes selected by default,
so calls that need approval wait for a person in Preloop.

## Before confirming gateway enrollment

Verified with Claude Code **2.1.332** using an isolated home and synthetic
credentials pointed at a local endpoint:

- The banner displays **API Usage Billing**. With a local claude.ai login still
  present, it warns that both claude.ai and `ANTHROPIC_API_KEY` are set.
  `/status` identifies the claude.ai token as not in use. The key written by
  Preloop authenticates to the gateway.
- `/status` reports that **remote managed settings and organization policy are
  not fetched** with a custom `ANTHROPIC_BASE_URL`.
- claude.ai connectors are disabled while custom API-key authentication is
  active. This does not describe MCP servers configured directly in Claude Code.

**Your subscription usage still pays for model calls through a
subscription-backed gateway route.** The banner describes the client's
authentication method; it does not identify the gateway's upstream credential.
Selecting an Anthropic API key upstream instead uses that key's billing.

Team and Enterprise administrators should review the missing cloud-delivered
controls and connectors before enrollment. Check `/status` on the version you
deploy. Anthropic documents [authentication precedence](https://code.claude.com/docs/en/authentication#authentication-precedence),
[custom URL restrictions on server-managed settings](https://code.claude.com/docs/en/server-managed-settings#platform-availability),
[organization-policy diagnostics](https://code.claude.com/docs/en/managed-settings),
and [connector authentication requirements](https://code.claude.com/docs/en/mcp#use-mcp-servers-from-claudeai).

## Organization-managed routing

When onboarding finds a non-empty Claude remote policy cache, it shows the
organization route before changing model routing. The review includes the JSON directly. Instances that
support organization delivery also have **Settings > Claude organization**
at the displayed Preloop console URL. Ask your Claude administrator
to review the suggested JSON and merge it into the existing policy under
[Organization settings > Claude Code > Managed settings](https://claude.ai/admin-settings/claude-code).
Replace the host placeholder with your Preloop gateway. Confirm routing and
per-seat authentication with your administrator before rollout.

Choose tool governance (`--governance-only`) to leave model routing to the
organization. To route this device locally, answer the policy question
explicitly or pass `--accept-claude-policy-loss`. A general `--yes` or
`PRELOOP_CONFIRM=1` does not accept this choice. File-based managed settings
can still apply on a locally routed device.

`preloop agents discover --inventory` shows the cached remote keys, device
policy keys and the restrictions on approvals, MCP or the plugin marketplace.
Compare the inventory with Claude Code's `/status` to see the sources used
by a running session.

## Native approval waits

The hook inherits the account's **Native tool approvals** mode, whose default
is **Enforce**. Shell commands, file edits, **Skill**, **ToolSearch**, and
**Agent** subagent calls can wait for a human when policy asks for approval.
Allow and deny rules still apply. Approve pending calls on the Preloop Console's
**Approvals** page. Frequent skill or subagent calls can repeatedly stop an
otherwise unattended session.

The selected approval workflow controls expiry. A newly installed Claude hook
has a **570-second approval expiry budget** and a **585-second hook deadline**,
including 15 seconds of HTTP headroom, within the **600-second host timeout**.
An earlier workflow timeout wins. A previously configured shorter hook cap is
preserved. Expiry denies the call.

For recording without human waits, set **Off: auto-approve (recorded)** under
the agent's **Native tool approvals** in the Console. Escalated calls are
recorded as auto-approved; deny rules still apply. Choosing No at onboarding
omits the native approval hook and its recording.

## Gateway evidence and offboarding

The Console reconciles the route with successful server-recorded gateway
requests authenticated by this agent's key since the current enrollment.
Client telemetry and validation claims cannot supply that evidence. The
original probe result remains available for diagnosis.

Offboard restores the original Claude control file and its permissions, or
removes it if this enrollment created it. Re-onboarding preserves the first
backup. If another process replaced the file, cleanup preserves it and reports
the conflict. Older enrollments without an ownership record cannot prove that
they created the file, so it is preserved. Claude enrollment does not install
a sidecar service; manually installed services remain operator-owned.
Offboard marks managed credentials revoked, records the revocation time and
reason, and includes the count in the lifecycle audit transaction.

---

## Prerequisites

- Claude Code installed, see [Anthropic's installation docs](https://docs.anthropic.com/en/docs/claude-code) (e.g. `npm install -g @anthropic-ai/claude-code`).
- Node.js 20 or newer on `PATH` for the Agent Control plugin, including when
  Claude Code itself uses a native installer. Verify `node --version` in the
  shell where you run onboarding. On macOS with Homebrew, run
  `brew install node@22`, then
  `export PATH="$(brew --prefix node@22)/bin:$PATH"`.
- The Preloop CLI:

```bash
curl -fsSL https://preloop.ai/install/cli | sh
```

The installer discovers local agents, walks you through login/signup, and offers to onboard everything it found. See the [CLI quickstart](../quickstart-cli.md) for the full flow.

<!-- TODO screenshot: `claude-cli-version.png` -->

## MCP servers missing in Claude

If `claude mcp list` connects to Preloop but `/mcp` inside Claude reports no
servers, check for `CLAUDE_CODE_SIMPLE` enabled (`1`, `true`, `yes`, or `on`) in
`~/.claude/settings.json`, the project's `.claude/settings.json` or
`.claude/settings.local.json`, or your shell environment. Simple mode disables
automatic MCP discovery and hooks.
Older Preloop CLI versions set this during model onboarding.

With a CLI version containing the simple-mode fix, re-onboard Claude Code to
remove the setting, then restart Claude. With an older CLI, remove
`CLAUDE_CODE_SIMPLE` from the settings manually and unset it in your shell;
re-onboarding with that CLI can reintroduce it. Verify `/mcp` shows Preloop and
its tools inside the restarted application. A successful gateway probe or
`claude mcp list` alone does not verify that the application loaded its tools.
Re-onboarding repairs the managed settings file; remove any overrides in other
settings files or your shell manually.

## Subscription credential recovery

Preloop refreshes an onboarded Claude subscription automatically. Re-onboarding
reuses a working server credential even when the local access token has not yet
expired: access-token expiry does not prove a rotating refresh token is usable.
The server also rejects re-imports of refresh tokens it has recently consumed.

### One refresh lineage, two holders

Onboarding with `--from-local` copies the Claude Code login (the macOS Keychain
entry `Claude Code-credentials`, or `~/.claude/.credentials.json`) into
Preloop and leaves the local login signed in. Both copies sit on one
single-use refresh lineage: a long-running Claude Code process can renew its
login on its own, and the Preloop gateway renews its stored copy. Whichever
holder refreshes second with the already-consumed token gets `invalid_grant`.

Onboarding records which local credential store it selected. Sync and offboard
write back to that store. File-based enrollment works while Keychain is locked.
For older enrollments without a recorded source, the manual `sync-credentials`
command can select a valid credentials file when Keychain is unavailable.
Automatic hooks stop and ask you to unlock Keychain or select the file explicitly;
a temporary lock must not switch the enrollment to a stale or unrelated file.
An explicitly enrolled Keychain login still requires Keychain access; unlock it
or reconnect the subscription.

Claude Code displays "API billing" for the gateway token after onboarding;
model calls still use your Anthropic subscription and appear at $0 spend in
the Preloop Console. If routing fails, try subscription sync or reconnect
before choosing a separately billed Anthropic API key.

The Preloop hooks keep both copies aligned. At `SessionStart`, on each
`UserPromptSubmit`, and before tool calls (`PreToolUse`/`PermissionRequest`),
the hook pushes the local login when its `expiresAt` is newer than the stamp in
the local enrollment state, so the gateway holds the live token before the
first model call. About every two minutes it also reads Preloop's rotation
marker (no token material) and, when Preloop's copy is newer and a local login
exists, writes it back into the same store, preserving fields Preloop does not
hold. When both changed, the copy that expires later wins. Each attempt is
bounded to 3 seconds and backs off for a minute after a failure; a failure is
logged once and never changes a hook decision. Flow runs with an
execution-scoped credential are skipped. The gateway refreshes 10 minutes
before expiry, ahead of the client's own refresh window, so a pulled bundle
normally reaches the local login before Claude Code would refresh it.

To reconcile by hand (no hooks installed, or after a gateway refresh error):

```bash
preloop agents sync-credentials "Claude Code"
```

It prints which direction ran and never prints tokens. If the enrollment's
Claude Code models point at more than one stored credential, the sync refuses
(one rotating token must live in one place) and asks you to run
`preloop agents reconnect "Claude Code" --from-local`, which merges them. Sync cannot revive a
lineage that the provider has already revoked on both sides: if the local login
is also signed out, sign in again and reconnect as below.

### Reconnect after revocation

If Anthropic rejects the grant with `invalid_grant` and `sync-credentials` does
not recover it, obtain a fresh subscription authorization without rebuilding
the enrollment:

```bash
preloop agents reconnect "Claude Code"
```

This opens Claude's subscription sign-in and replaces only the server credential.
If you already signed in with `claude auth login --claudeai`, use
`preloop agents reconnect "Claude Code" --from-local`. Identity, policy, gateway
configuration and backups are preserved. Update the Preloop CLI if the command
is missing from your installed release.

Independent hosts or Preloop instances should authorize separate provider grants.
Copying a login bundle between them creates competing refresh owners. Refresh
locks coordinate workers within one Preloop instance; they cannot coordinate a
native client or a separate instance holding a copy of the same provider grant.
Provider revocation still requires a new sign-in; transient refresh failures can
be retried without reconnecting.

---

## Onboard Claude Code

### Step 1: Discover

```bash
preloop agents discover
```

This scans standard configuration paths without mutating anything. For Claude Code it reads `~/.claude/settings.json` (primary) or `~/.claude/mcp-servers.json` (legacy fallback) and lists any MCP servers already configured there. Fresh or lightly-used installs are detected too: `~/.claude.json` or a `claude` binary on `PATH` count as install markers, and onboarding bootstraps the canonical `~/.claude/settings.json`.

### Step 2: Onboard

```bash
preloop agents onboard "claude code"
```

Or run `preloop agents discover` and accept the interactive onboarding prompt. Onboarding:

1. Creates (or locates) the managed agent identity in your Preloop account and issues a **durable credential** for it.
2. **Backs up** your existing Claude Code config next to the original so you can roll back at any time.
3. Adds a managed `preloop` MCP server entry to `~/.claude/settings.json`.
4. Configures supported Claude Code model routes through the Preloop Gateway (sets `env.ANTHROPIC_BASE_URL` to your Preloop gateway's `/anthropic` endpoint, `env.ANTHROPIC_API_KEY` to the managed credential, and lets stock Opus/Sonnet/Haiku selectors follow Claude Code defaults).
5. Sends a direct gateway route/accounting probe using managed configuration (disable with `--skip-live-validate`). It does not launch Claude Code or verify that Claude Code consumed its configuration.

Useful flags (see `preloop agents onboard --help`):

| Flag | Effect |
|------|--------|
| `--dry-run` | Preview the planned account and config changes without writing anything |
| `--yes` / `-y` | Skip confirmation prompts |
| `--all` | Onboard every discovered agent |
| `--approvals` | Also install the native tool-permission hook (see below) |
| `--pin-model-families` | Persist stock family pins when gateway autoregistration is disabled. API-key onboarding uses these pins by default. |
| `--skip-live-validate` | Skip the post-onboarding direct gateway probe |
| `--tags key=value` | Add key-value tags to the enrolled agent |

<!-- TODO screenshot: `claude-mcp-list-connected.png` -->

On subscription OAuth, stock families follow Claude Code defaults. With subscription OAuth and Claude family autoregistration enabled, new Anthropic releases need no manual refresh: after a Claude Code update, the gateway registers first-used identifiers against the agent's subscription credential. Custom models retain explicit mappings.

Fable follows the same rule on Claude Code 2.1.321 and later, the first build with a built-in fable default: with subscription OAuth and no `--pin-model-families`, onboarding and refresh write no `ANTHROPIC_DEFAULT_FABLE_MODEL` pair and no Fable custom model option, so `/model fable` asks for Claude Code's own newest Fable id and the gateway registers it on first use. On older Claude Code builds, API-key accounts, or with `--pin-model-families`, the Fable pair is kept; `preloop agents refresh` moves it to the newest Fable release the agent may use and prints a warning when a newer release exists that is not yet in the account catalog or the agent's allowed models.

If the agent's allowed models name an older release of a Claude family (for example `anthropic/claude-fable-5-1`), refresh and onboarding add the newer release they bind and print the addition. An allowed-models list that does not name the family is left alone. The gateway does not change allowed models on its own; a request for a newer release of an allowed family is denied with a 403 that names the allowed release and suggests `preloop agents refresh`.

Anthropic API-key credentials do not support this automatic registration. Onboarding therefore pins API-key routes to the registered family models and saves that choice for refresh. Run `preloop models sync` to populate new identifiers before selecting them. For subscription routes, use `--pin-model-families` when gateway family autoregistration is disabled. The choice persists across later runs; `preloop agents refresh "claude code" --pin-model-families=false` clears it. With explicit pins enabled, refresh verifies family upgrades against the live provider list.

### What gets written

After onboarding, `~/.claude/settings.json` contains a managed entry like:

```json
{
  "servers": {
    "preloop": {
      "url": "https://preloop.ai/mcp/v1",
      "transport": "http-streaming",
      "headers": {
        "Authorization": "Bearer <managed credential>"
      }
    }
  }
}
```

!!! note "Configuration file location"
    Preloop treats `~/.claude/settings.json` as Claude Code's primary configuration file. `~/.claude/mcp-servers.json` is only read as a legacy fallback when `settings.json` is absent. When the `claude` binary is on `PATH`, the CLI registers the managed server through `claude mcp add --scope user` instead of editing files directly.

!!! tip "Read-only settings file (containers, sandboxes)"
    Onboarding tests whether it can write these files before it changes anything, and honours `CLAUDE_CONFIG_DIR`. When a file is read-only, nothing is written: the CLI prints the exact merge for you to apply, the agent shows as **Waiting for local configuration**, and `preloop agents onboard --resume "Claude Code"` checks the change and makes one real request before it reports the agent as onboarded. See [Sandboxed and containerised agents](sandboxed-agents.md).

### Step 3: Check configuration and gateway evidence

```bash
preloop agents status "claude code"     # local + remote enrollment state
preloop agents validate "claude code"   # config validation
preloop agents validate "claude code" --live  # plus a direct gateway route/accounting probe
preloop agents list                     # all managed agents in your account
```

A successful direct probe verifies the gateway route and accounting; application behavior remains unverified. Only calls routed through the managed MCP entry reach Preloop.

You can also open **`https://preloop.ai/console/agents`**: Claude Code appears as a card with its onboarding state (`Fully onboarded`, `MCP proxy only`, `Model gateway only`, or `Incomplete`).

!!! note "Pro/Max subscriptions (OAuth) work too"
    If your Claude Code runs on a Pro/Max subscription instead of an API key, onboarding stores the OAuth credential and the gateway proxies that traffic **byte-faithfully**: Anthropic requires the exact Claude Code request shape, so Preloop forwards it untouched while still applying budgets, governance tool-stripping, and usage recording. Message-level context optimizations do not apply to this traffic, and the credential is bound to this agent's model: other agents cannot use it. If the post-onboarding live check is throttled or refused upstream, the agent shows an **unverified** badge until `preloop agents validate "claude code" --live` passes. Details: [Model Gateway → Subscription OAuth Passthrough](../concepts/model-gateway.md#subscription-oauth-passthrough).

---

## Native tool approvals (PreToolUse hook)

Claude Code has powerful native tools (shell, file edits) that never pass through an MCP server. To govern those too, onboard with:

```bash
preloop agents onboard "claude code" --approvals
```

(Interactive onboarding also offers this as a `Route Claude Code's native tool calls ... through Preloop approvals?` prompt.)

This installs a `PreToolUse` hook entry in `~/.claude/settings.json` that runs `preloop agents permission-hook --source claude_code` before each tool call, plus a per-agent credential under `~/.preloop/agents/`. Because Claude Code's `PreToolUse` fires on *every* tool call, the hook first evaluates your own Claude Code permission settings and only escalates calls that **would have prompted you**, those become Preloop approval requests you can answer from the [mobile apps](mobile-apps.md), watch, or web console. Calls your own config already allows proceed untouched.

If that hook cannot reach Preloop, see [If approvals cannot reach Preloop](../cli.md#if-approvals-cannot-reach-preloop).

<!-- TODO screenshot: `claude-cli-approval-flow.png` -->

---

## Using governed tools

Once onboarded, tools exposed through the managed `preloop` MCP server are subject to your account's access rules and approval workflows. When Claude Code invokes a tool that requires approval, the call blocks until you approve or deny it (dashboard, email, or mobile), then the result is returned to the agent as usual.

Multi-step workflows behave the same way: each governed tool call in the sequence creates its own approval request as your rules dictate.

<!-- TODO screenshot: `claude-multi-tool-workflow.png` -->

The always-available `request_approval` tool lets the agent explicitly ask for human sign-off with custom context, see [Built-in Tools](../tools/builtin.md).

---

## Rollback and offboarding

Onboarding always backs up the original config, so you can undo everything:

```bash
preloop agents restore "claude code"    # restore the most recent local backup
preloop agents offboard "claude code"   # restore config and remove managed enrollment
```

`offboard` removes the approval hooks and their Preloop key. It removes the model rows holding the copied Claude login by default. Pass `--remove-model=no` to keep them. If a saved flow still uses a model, change the flow before removing the model. Use `--remove-mcp-servers` to clean up imported MCP servers.

When the settings file is read-only, `offboard` prints the exact removal, changes nothing in Preloop until the block is gone, and reports `Offboarded` only for a file that no longer points at Preloop. See [offboarding a sandboxed agent](sandboxed-agents.md#offboarding).

Before cleanup, offboard restores the live subscription credential held by
Preloop. The ordinary four Claude model families share one credential and need
one recovery. If export or local write-back fails, offboard stops with the
local login and enrollment intact so you can retry. Distinct subscriptions
cannot replace one local login: recover them separately, or reconnect this
enrollment to one subscription before retrying offboard. A configuration backup
alone cannot recover a refresh token that has rotated.

The CLI prints the effective approval wait separately from the host hook
timeout. Claude Code caps the host timeout at 600 seconds, leaving up to 570
seconds for approval and 30 seconds for the hook to finish.

---

## Deliver through Claude organization managed settings

A Claude Team or Enterprise organization can route every seat through
Preloop without onboarding each device. Preloop connects the organization,
and the Claude admin pastes one JSON block into claude.ai.

1. In the Preloop console, open **Settings > Claude organization**. Enter
   the Claude organization ID and, optionally, the email domains to accept.
   You must be an account admin.
2. Copy the JSON the page shows. It looks like this:

   ```json
   {
     "env": {
       "ANTHROPIC_BASE_URL": "https://preloop.example.com/anthropic",
       "ANTHROPIC_CUSTOM_HEADERS": "X-Preloop-Claude-Org: <connection id>.<signature>"
     }
   }
   ```

3. In claude.ai, open **Organization settings > Claude Code > Managed
   settings** and paste it, merging it into any settings already there.

How it works:

- Every seat sends the `X-Preloop-Claude-Org` header from the pasted block.
  Its value is signed by the Preloop server and names one connection. Only
  admins of that Claude organization can put it in the org's managed
  settings, so it is what ties seats to your Preloop account. Requests
  without a valid header never trigger a lookup. Treat the value like a
  routing credential; disconnecting and reconnecting retires it.
- Claude Code sends each seat's own subscription OAuth token to the gateway.
  The gateway asks Anthropic which account and organization the token
  belongs to (cached for five minutes, keyed by a digest of the token). It
  then forwards the request to Anthropic with that same token. Usage stays
  on the seat's subscription and is attributed to the seat's email, linked
  to the Preloop member with that email.
- A base URL set in org managed settings does not stop Claude Code from
  fetching the organization's managed settings, so the organization's policy
  keeps applying. A base URL set in user settings does stop the fetch. Do
  not also onboard these devices with `preloop agents onboard`.
- A seat whose Claude organization differs from the connected one gets a
  401 saying so. A seat
  token is only ever sent to `api.anthropic.com`, and only Anthropic models
  are served on this route.
- Claude Code applies the org settings fully in interactive sessions after
  the user accepts the managed-settings prompt. A device's first `claude -p`
  run can still go to Anthropic directly.

What it does not cover yet: approval hooks and the Preloop MCP server run on
the device and authenticate with a Preloop credential there. The page offers
the hooks as an optional block. Add it only when every seat's device holds a
Preloop hook credential, because the hook denies tool calls without one. Do
not add `allowedMcpServers` just for Preloop: it is an allowlist and blocks
every server it does not name.

---

## Related

- [CLI quickstart](../quickstart-cli.md): the 60-second install-and-onboard flow
- [Sandboxed and containerised agents](sandboxed-agents.md): read-only configuration, Docker Compose, how the Claude login reaches a container
- [Safety Layer & Access Rules](../concepts/safety-layer.md): how rules are evaluated
- [AI Model Gateway](../concepts/model-gateway.md): what gateway routing gives you
- [Mobile Apps](mobile-apps.md): approve on the go

## Export a managed hook overlay

For an already onboarded device, operators can generate a reviewable, secret-free
hook overlay offline:

```bash
PRELOOP_DISABLE_TELEMETRY=true preloop agents managed-config claude-code \
  --output ./review-bundle --platform darwin \
  --cli-path /opt/preloop/bin/preloop --timeout 300
```

The output parent must already exist. The command creates only the requested
output directory and its `managed-settings.json`, `manifest.json`, and
`preview.txt`. Existing artifacts require `--overwrite`; symlink artifacts and
managed system target directories are refused. It does not read discovered
configuration or credentials, authenticate, contact a server, emit telemetry,
check for updates, enroll a device, or install the overlay. The command accepts
`darwin`, `windows`, and `linux` targets independently of the exporting host.
Use an absolute executable path on the target device; Windows requires a local
`.exe` path and the documented PowerShell hook support. The host timeout must
exceed the separately provisioned approval wait budget plus process headroom;
the exporter accepts 30–3600 seconds and does not query account defaults.

`manifest.json` includes `policy_revision_hash`: lowercase SHA-256 of the
exact UTF-8 bytes written to `managed-settings.json`, including two-space JSON
indentation and the final LF. The manifest and preview are excluded. Identical
rendered policy bytes produce the same revision; changing the executable path,
hook timeout or rendered shell invocation changes it.

Add `--register` to explicitly authenticate with the selected CLI account and
POST the revision and allowlisted manifest metadata to
`/api/v1/agents/managed-config/bundles`. This is the only network step; telemetry
and update checks remain disabled for this command. `--profile`, `--account`,
`--token`, and `--url` select the usual CLI session. Policy content and credentials
are never sent. The output is written first: if registration fails, the command
exits unsuccessfully and the exported bundle remains available for review. Retry
with `--overwrite --register`. The preview records that registration was requested;
the command result confirms success or failure. Without `--register`, the offline
behavior above applies.

Registration is idempotent for identical metadata. A new revision supersedes only
the same account/app/platform, retiring its previous generated expectations.
Changed metadata under the same revision and replays of retired revisions return
409. Registration is an operator declaration, not installation or verification.
The optional fleet generator must find workstation evidence for the matching app
and platform before writing expectations. `agents onboard` user configuration
alone generates none. `GET /api/v1/agents/managed-config/bundles` returns current
registrations and the active generated count (zero until a generator writes rows).
See the [storage and generator contract](../../architecture/managed-bundles.md).

The overlay emits only `hooks.PreToolUse`, with matcher `*`, invoking the existing
`agents permission-hook --source claude-code` adapter. Provision each executing
user/device's hook credential separately through the current
`preloop agents onboard "Claude Code" --approvals` workflow under an approved
credential-custody policy. Do not package a token or capture a subscription OAuth
credential for unattended rollout. Missing credentials deny under the existing
hook contract; this artifact supplies no model route, MCP allowlist, permission
rules, OTel settings, enrollment, Codex adapter, or Desktop bootstrap.

The vendor documents these file locations and hook behavior:

| Target | Managed settings location |
| --- | --- |
| macOS | `/Library/Application Support/ClaudeCode/managed-settings.json` |
| Linux / WSL | `/etc/claude-code/managed-settings.json` |
| Windows | `C:\Program Files\ClaudeCode\managed-settings.json` |

Review the [managed-settings delivery and precedence documentation](https://code.claude.com/docs/en/managed-settings)
and [command hook reference](https://code.claude.com/docs/en/hooks) against your
pinned app version. Lower user/project settings cannot remove managed hooks, but
another managed source can supersede this file. The manifest records vendor
semantics separately from runtime verification, which remains `unverified`.
Restart the application, inspect its effective managed source, and test harmless
allow/deny actions, missing/revoked credentials, outage behavior, conflicts,
alternate routes and rollback in staging before expanding rollout.

Synthetic export and adapter tests do not prove live application enforcement on
any OS or plan. Managed configuration is not device attestation: ordinary local
software remains controllable by local administrators. Protected resources need
independent enforcement when that threat is in scope.

For staged Jamf, Fleet, Intune and Kandji delivery, use the
[MDM recipes](../../operations/mdm-recipes.md) and review the
[coverage boundaries](../endpoint-coverage.md).
