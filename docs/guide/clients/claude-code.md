# Claude Code Reference

Editions: Preloop (open source), Preloop Cloud, Preloop Enterprise. Unless stated otherwise, everything on this page ships in open-source Preloop.

How to onboard Claude Code (Anthropic's agentic coding CLI) into Preloop's Safety Layer with the `preloop` CLI.

---

## Overview

Preloop governs Claude Code on two planes:

- **Tool calls**: a managed `preloop` MCP server entry routes governed tools through the **Preloop MCP Firewall**, where access rules (allow / deny / require_approval) and approval routes apply.
- **Model traffic**: onboarding can rewrite Claude Code's environment so model calls go through the **Preloop Gateway** using a managed model alias, giving you cost analytics and budget controls.

Onboarding offers a **native tool-approval hook**, with Yes selected by default,
so calls that need approval wait for a person in Preloop.

## Before confirming gateway enrollment

With Claude Code pointed at the Preloop gateway, expect the following:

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

## Choosing a subscription seat

When a model already has a subscription login, onboarding compares its seat
with the Claude account signed in on this machine. The review shows masked
addresses and the stored plan when available.

If the accounts differ, press Enter to use this machine’s own login, or choose
the stored login. An automated onboarding uses this machine’s seat by default.
Pass `--stored-login` to select the account’s stored seat. Preloop remembers
the choice for the enrolled agent and compares again when the local identity
changes. A matching account reuses the stored login. When the CLI cannot read
either identity, it reports that and follows the existing model selection.

## Local setup through Claude organization settings

A Claude Team seat and an inventory report alone do not authorize local setup.
In Preloop, invite the member as **Developer** or give them equivalent access
to manage their agents and report discovery. Verify the seat and enable
discovery, automatic installation and **Set up approvals and Agent Control on
verified devices**. Copy the updated managed settings into Claude Code.
The member needs Node.js 20+ and a Preloop CLI login for the same account
(`preloop login` once). Start a new interactive Claude Code session with the
updated CLI to refresh policy. On the next interactive start, Claude Code
shows a notice and the CLI applies setup in the background. Restart Claude
Code after setup to load the hooks. For live
steering, launch with `preloop claude`.

The session hook checks the current policy and the device and member identities.
It uses the member's login to install a device credential, local MCP, native
approval hooks and Agent Control. It leaves model credentials alone. Existing
local setups, opted-out devices, custom Claude configuration directories and
policies blocking local changes require manual review. Disabling automatic setup
stops future installations. Offboard an existing local agent separately.

## Organization-managed routing

When the cached organization route matches this Preloop instance, onboarding
defaults to keeping it. A matching setting alone does not prove a successful
request. If a local gateway probe succeeds but its usage receipt is delayed,
Preloop keeps the configuration unverified and checks accounting again in the
background for about a minute. A scheduled worker also checks recent pending
receipts once a minute for up to 15 minutes, including after an API restart.
These checks do not send another model request.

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

The hook inherits the account's **Native tool approvals** mode. New accounts
start with **Off: auto-approve (recorded)**. Existing accounts keep their
setting. An unset account setting falls back to **Enforce**. Shell commands,
file edits, **Skill**, **ToolSearch**, and
**Agent** subagent calls can wait for a human when policy asks for approval.
Allow and deny rules still apply. Approve pending calls on the Preloop Console's
**Approvals** page. Frequent skill or subagent calls can repeatedly stop an
otherwise unattended session.

The selected approval route controls expiry. A newly installed Claude hook
has a **570-second approval expiry budget** and a **585-second hook deadline**,
including 15 seconds of HTTP headroom, within the **600-second host timeout**.
An earlier workflow timeout wins. A previously configured shorter hook cap is
preserved. Expiry denies the call.

For recording without human waits, set **Off: auto-approve (recorded)** under
the agent's **Native tool approvals** in the Console. Escalated calls are
recorded as auto-approved, and explicit rules still apply. Use
`--no-approvals` to skip or remove the native approval hook during full onboarding.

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

Claude Code renews the login in its macOS Keychain entry
`Claude Code-credentials` or `~/.claude/.credentials.json`. Full onboarding
sends the current access token and expiry to the gateway. With model routing
enabled, Preloop hooks publish a newer local login and pull any newer gateway
rotation into the selected store. Within ten minutes of expiry, a hook can ask
the gateway to renew the shared grant and return the new pair. When the gateway
already has a refresh token, it can also renew on the first request after expiry.

To sync immediately, run:

```bash
preloop agents sync-credentials "Claude Code"
```

### Recover an older enrollment

Update Preloop CLI to let hooks renew an enrollment whose gateway copy only has
an access token. The hook can supply the refresh token from a matching local
login. A file-based enrollment can use its file while Keychain is locked. A Keychain
enrollment also syncs a renewal that Claude Code saved to the credentials file
because it could not write the Keychain.
For an older enrollment without a recorded source, run the sync command to
select the credentials file explicitly, or unlock Keychain.

Offboard checks every model sharing the grant. If a saved flow uses one, move
the flow to another model and retry. A server-held grant is sealed for delivery
to the enrolled machine before local installation. Retry a failed transfer on
that machine. The server removes the model family and credential together.
Console removal requires this hand-back while the agent holds a subscription.

Claude Code displays "API billing" for the gateway token after onboarding.
Model calls still use the subscription and appear at $0 spend in the Preloop
Console.

### Reconnect after revocation

If the gateway asks you to renew your subscription credentials, sign in and
update the existing enrollment with one command:

```bash
preloop agents reconnect "Claude Code"
```

After Claude sign-in, this publishes the new login to the existing enrollment.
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
3. Adds a managed `preloop` MCP server entry to Claude Code's user MCP file, `~/.claude.json`, and removes any project-scoped `preloop` entry from the current project's `.mcp.json`.
4. Configures supported Claude Code model routes through the Preloop Gateway (sets `env.ANTHROPIC_BASE_URL` to your Preloop gateway's `/anthropic` endpoint, `env.ANTHROPIC_API_KEY` to the managed credential, and lets stock Opus/Sonnet/Haiku selectors follow Claude Code defaults).
5. Sends a direct gateway route/accounting probe using managed configuration (disable with `--skip-live-validate`). It does not launch Claude Code or verify that Claude Code consumed its configuration.

Useful flags (see `preloop agents onboard --help`):

| Flag | Effect |
|------|--------|
| `--dry-run` | Preview the planned account and config changes without writing anything |
| `--yes` / `-y` | Skip confirmation prompts |
| `--all` | Onboard every discovered agent |
| `--approvals` | Choose native tool governance with MCP and approval hooks |
| `--no-approvals` | Skip or remove the approval hook in full onboarding |
| `--pin-model-families` | Persist stock family pins when gateway autoregistration is disabled. API-key onboarding uses these pins by default. |
| `--skip-live-validate` | Skip the post-onboarding direct gateway probe |
| `--tags key=value` | Add key-value tags to the enrolled agent |

### How Claude releases are selected

With family autoregistration enabled (the default), a managed agent allowed `anthropic/claude-opus-5-5` can immediately use `claude-opus-5-6` or `claude-opus-5-6[1m]`. Pick the model in Claude Code or let the `opus` selector choose it. No refresh, restart or re-enrollment is needed.

The same rule applies to every Claude family, including new ones. A versioned Claude alias allows that release and newer versions of that family. It grants no older versions, previews or other families. To block a release, or to stop following new ones, see [New model releases and blocked models](../concepts/subject-scoped-governance.md#new-model-releases-and-blocked-models). To pin one exact release, enter its AI model ID in **Allowed models** instead of the release alias. Independent API key, flow, gateway subject and shared-owner restrictions still apply.

On subscription OAuth, onboarding leaves stock selectors with Claude Code, including Fable from Claude Code 2.1.321 onward. Older builds retain a Fable mapping. API-key onboarding and `--pin-model-families` retain family mappings. The SessionStart hook checks managed version pins against the live model list. Before moving a pin it sends a synthetic token-count request through the agent’s gateway to check routing and policy without generating a response. It keeps existing pins if discovery fails and leaves custom mappings and local overrides alone.

On first use the gateway registers a missing model against the subscription credential. For native Anthropic API keys it requires a bound older model in the same family and positive upstream verification. Usage and pricing follow the new model. A context-window selector is passed through to Anthropic and priced against the base release.

### What gets written

After onboarding, `~/.claude.json` contains a managed user-scoped entry like:

```json
{
  "mcpServers": {
    "preloop": {
      "type": "http",
      "url": "https://preloop.example.com/mcp/v1",
      "headers": {
        "Authorization": "Bearer <managed credential>"
      }
    }
  }
}
```

Full onboarding writes the gateway `env` settings and the native approval
hook to `~/.claude/settings.json`.

!!! note "Configuration file location"
    Preloop treats `~/.claude/settings.json` as Claude Code's primary configuration file. `~/.claude/mcp-servers.json` is only read as a legacy fallback when `settings.json` is absent. The managed MCP server is registered at user scope by editing `~/.claude.json` directly; the CLI does not run `claude mcp add`.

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

You can also open the **Agents** page in the Preloop Console (`/console/agents`): Claude Code appears as a card with its onboarding state (`Fully onboarded`, `Own model login`, `MCP only`, `Gateway only`, `Waiting for local configuration`, or `Incomplete`). `Own model login` means model routing was turned off at onboarding (for example `--level native`): tools go through Preloop and Claude Code keeps its own Claude login.

!!! note "Pro/Max subscriptions (OAuth) work too"
    If your Claude Code runs on a Pro/Max subscription instead of an API key, onboarding stores the OAuth credential and the gateway proxies that traffic **byte-faithfully**: Anthropic requires the exact Claude Code request shape, so Preloop forwards it untouched while still applying budgets, governance tool-stripping, and usage recording. Message-level context optimizations do not apply to this traffic, and the credential is bound to this agent's model: other agents cannot use it. If the post-onboarding live check is throttled or refused upstream, the agent shows an **unverified** badge until `preloop agents validate "claude code" --live` passes. Details: [Model Gateway → Subscription OAuth Passthrough](../concepts/model-gateway.md#subscription-oauth-passthrough).

---

## Native tool approvals (PreToolUse hook)

Full onboarding installs the native approval hook for Claude Code. Use
`preloop agents onboard "Claude Code" --level native` for MCP and approval
hooks without model routing, or `--no-approvals` to skip the hooks in full
onboarding.

Onboarding adds a `PreToolUse` hook in `~/.claude/settings.json` that runs
`preloop agents permission-hook --source claude_code` before tool calls, and
stores a per-agent credential under `~/.preloop/agents/`. Preloop evaluates
explicit rules and handles calls that would have prompted you according to the
effective native approval setting. You can answer calls that require human
approval from the [mobile apps](mobile-apps.md), watch, or web console.

If that hook cannot reach Preloop, see [If approvals cannot reach Preloop](../cli.md#if-approvals-cannot-reach-preloop).

### Prompts Claude Code raises itself (PermissionRequest hook)

Claude Code asks for confirmation on some calls even with
`--dangerously-skip-permissions`, and even after the `PreToolUse` hook allowed
them. Examples are removing files with a wildcard after a `cd`, and shell
syntax its parser cannot read. Onboarding therefore also installs a
`PermissionRequest` hook, which asks the same question in Preloop.

The approval shows the agent, the session, the tool and the whole command, and
says that Claude Code asked. Claude Code does not pass on the warning text it
shows in the terminal, so read the command.

| Situation | What happens |
| --- | --- |
| Main conversation | The terminal prompt and the approval are open together. The first answer wins. A terminal answer closes the approval. In bypass mode Claude Code blocks the call itself after its two minute countdown. |
| Background agent | Claude Code shows no terminal prompt until the hook ends. During that wait the prompt can be answered **only in Preloop**. |
| Nobody answers in time | The approval expires, the call is not denied, and Claude Code asks in the terminal. |
| How that is recorded | "Not answered in Preloop", because Preloop does not see the terminal's answer. When Claude Code reports that the call ran, the approval says "Allowed in the terminal". This needs a CLI and a server that both have this feature. |
| Preloop unreachable, or the connection is lost while waiting | No decision. Claude Code asks in the terminal. |
| Native approvals off, on the agent or for the account | Still asked in Preloop. Other calls are approved automatically, as before. |
| **Claude Code's own prompts** set to another choice | See [Who answers these prompts](#who-answers-these-prompts). |
| No approval route | A person cannot be asked in Preloop. Claude Code asks in the terminal. |
| `claude -p`, Agent SDK, flow runs | Not asked in Preloop. Claude Code refuses the call at once and tells the model how to rephrase it. |

An answer covers one call: permission changes that Claude Code suggests are
never applied. If your rules also required an approval for the call before
Claude Code raised its prompt, you are asked twice, because the first approval
did not cover Claude Code's own warning.

#### Who answers these prompts

Native approvals do not decide about these prompts. They have their own
setting, **Claude Code's own prompts**, below **Native tool approvals** on the
agent's Tools & governance tab (**Rules** in the New UI). On the approval of
such a prompt, **Change how these prompts are answered** opens it.

| Choice | What answers the prompt |
| --- | --- |
| **Ask in Preloop** | A person, on the agent's approval route. This is what happens when nobody chose anything. |
| **Follow my rules** | An allow rule a person wrote that matches the call, or the AI review of the agent's approval route when it approves. A person is asked about everything else, also when the AI denies or is not sure. |
| **Approve automatically** | Preloop, at once. Nobody is notified. The call is listed under **Decided** and in the audit log as approved automatically. |
| **Leave in the terminal** | Only Claude Code asks, in its terminal. |

!!! warning "Approve automatically runs risky calls unseen"
    Claude Code raises these prompts for calls it finds risky, such as removing
    files with a wildcard. With this choice they run without anyone seeing them
    first. Add deny rules for what must never run.

These hold for every choice:

- A deny rule refuses the call.
- A rule that requires approval asks a person, even if its route has an AI
  review. The AI's view is added to the approval.
- An emergency stop and a paused agent stop the call.
- Flow runs and `claude -p` work as in the table above.

These do not answer a prompt under **Follow my rules**: rules that Preloop
created and nobody edited, the safe-read defaults, an earlier approval, and a
route that approves on timeout. A person is asked. While a time-boxed bypass is
active, nobody is asked in Preloop and the prompt appears in the terminal.

**Account default.** An administrator can set it with
`PUT /api/v1/account/governance-defaults` and
`{"claude_code_prompts": "ask"}`, or `rules`, `auto` or `terminal`. An agent's
own choice wins over it. Changing either needs permission to manage policies.
On one machine, use the opt-out below.

**The installed CLI matters.** **Follow my rules** and **Approve automatically**
need a CLI that knows them. With an older CLI, a prompt these choices would
have answered stays in the terminal; the others are asked in Preloop as before.
Run `preloop update` on the machine.

Questions (`AskUserQuestion`) and plan approval are not forwarded by this hook.

**How long it waits.** The approval route of the agent decides; the hook sets
no limit of its own below 30 days. The default is 5 minutes. To answer
background agents hours later, open **Approval routes** in the console and set
the route's timeout, for example to `43200` seconds for 12 hours. The timeout
applies to every approval on that route. A proxy in front of Preloop can end
the wait earlier; the bundled Helm chart allows 24 hours.

**Check it.** `preloop agents status "Claude Code"` says whether the hook is
installed, which choice applies and whether the agent or the account made it,
and which route and timeout apply. It also says when the installed CLI does not
know the choice made on the server.

**Already onboarded?** Add only this hook:

```bash
preloop agents approvals enable "Claude Code"
```

The command asks nothing and changes nothing else: the agent keeps its key,
model, MCP servers and console control. The offer in `preloop update` does the
same. Then restart running Claude Code sessions to use the hook.

!!! warning "Turns off a Claude Code override"
    Claude Code ignores `CLAUDE_CODE_EVEN_MORE_DANGEROUSLY_SKIP_PERMISSIONS=1`
    while any `PermissionRequest` hook is installed, so the prompts it had
    silenced come back. To keep the override and these prompts in the terminal
    only, run `preloop agents approvals enable "Claude Code" --no-claude-prompts`,
    or onboard with `--no-claude-prompts`. The choice is remembered until you
    run the command without the flag. Other approvals keep working.

Settings delivered through a Claude organization contain only the `PreToolUse`
hook.

---

## Using governed tools

Once onboarded, tools exposed through the managed `preloop` MCP server are subject to your account's access rules and approval routes. When Claude Code invokes a tool that requires approval, the call blocks until you approve or deny it (dashboard, email, or mobile), then the result is returned to the agent as usual.

Multi-step workflows behave the same way: each governed tool call in the sequence creates its own approval request as your rules dictate.

The always-available `request_approval` tool lets the agent explicitly ask for human sign-off with custom context, see [Built-in Tools](../tools/builtin.md).

---

## Rollback and offboarding

Onboarding always backs up the original config, so you can undo everything:

```bash
preloop agents restore "claude code"    # restore the most recent local backup
preloop agents offboard "claude code"   # restore config and remove managed enrollment
```

`offboard` removes the approval hooks and their Preloop key. Hand-back removes every model sharing the subscription login. Pass `--remove-model=no` to keep other models. If a saved flow still uses a model, change the flow before removing the model. Use `--remove-mcp-servers` to clean up imported MCP servers.

When the settings file is read-only, `offboard` prints the exact removal, changes nothing in Preloop until the block is gone, and reports `Offboarded` only for a file that no longer points at Preloop. See [offboarding a sandboxed agent](sandboxed-agents.md#offboarding).

Before cleanup, offboard restores the live subscription credential held by
Preloop. The ordinary four Claude model families share one credential and need
one recovery. If export or local write-back fails, offboard stops with the
local login and enrollment intact so you can retry. Distinct subscriptions
require separate recovery destinations. Recover each one before retrying offboard. A configuration backup
alone cannot recover a refresh token that has rotated.

The CLI prints the effective approval wait separately from the host hook
timeout. The `PreToolUse` hook gets 600 seconds: up to 570 seconds for approval
and 30 seconds for the hook to finish. The `PermissionRequest` hook follows the
approval route's timeout instead.

---

## Deliver through Claude organization managed settings

A Claude Team or Enterprise organization can deliver the Preloop MCP server
to every member through server-managed settings. Model routing is optional
and uses each seat's Claude subscription.

![Settings > Claude organization with the organization ID and allowed email domains](../../assets/screenshots/guide/claude-org.png)

1. In Preloop, open **Settings > Claude organization** as an account admin.
   Enter the Claude organization ID and any email domains to accept for
   model routing. If another Preloop account already has the organization
   connected, Preloop warns you first and connects only after you choose
   **Connect anyway**. To move seats, apply the new account's managed
   settings in Claude. After confirming the seats report to the new account,
   have an admin of the previous account disable its connection to retire
   its credentials and request offboarding of its devices.
2. Select **Tools** for Preloop MCP tool rules, approvals, and audit.
   Select **Discovery and enforcement** to include the organization plugin
   and choose its bootstrap and failure behavior. **Apply approvals in
   managed settings too** includes the current extension restrictions.
   Select **Model routing** to send model requests through Preloop.
   With routing on, Claude Code stops fetching the organization's own
   policy from claude.ai (`/status` shows "Organization policy: not fetched
   with a custom ANTHROPIC_BASE_URL"), so organization-level controls set in
   claude.ai stop applying to routed seats. Selecting **Tools** includes this
   MCP entry.

   ```json
   {
     "managedMcpServers": {
       "preloop": {
         "type": "http",
         "url": "https://preloop.example.com/mcp/v1"
       }
     }
   }
   ```

3. As an organization owner, open **Organization settings > Claude Code**
   in claude.ai and click **Manage** under **Managed settings**.
   Saving replaces the whole configuration. Merge the selected block into
   your existing settings before saving.
   The provided server skips the MCP allowlist check.
   [Managed MCP server precedence](https://code.claude.com/docs/en/managed-mcp#how-provided-servers-load)
4. Members restart Claude Code and sign in to Preloop once from `/mcp`.
   They sign in with their own Preloop account.
5. Check that it took effect under **Check that it took effect** on the same
   page. The seat list includes plugin claims and routed seats. A seat email
   matches an active Preloop member in this account regardless of case. The
   member owns the discovered Claude Code agent and its inventory. A device
   keeps its **Claimed** identity until a matching routed session or an admin
   verifies it. Joining the account also links inventory already reported.
   **Devices** shows the block revision at the last report. Re-copy and
   paste the block after a change to the managed approvals or enrollment key.
6. To invite a member, follow [Invite one Claude seat](#invite-one-claude-seat).

Claude Code v2.1.259 or later supports `managedMcpServers`. With a saved
Team or Enterprise login, Claude Code v2.1.315 or later applies the delivered
settings without a security prompt when the machine's
`forceLoginOrgUUID` is unset or permits that organization. Use `/status`
to check effective policy sources and `claude doctor` to check the remote
fetch outcome. [Verify settings delivery](https://code.claude.com/docs/en/server-managed-settings#verify-settings-delivery)

A custom `ANTHROPIC_BASE_URL` exported in the shell skips the organization
settings fetch. Claude Code waits for confirmation from Anthropic before
using a cached managed MCP server or cached routing environment variables.
[Claude Code server-managed settings](https://code.claude.com/docs/en/server-managed-settings)

**Tools** delivers the Preloop MCP tools. **Model routing** adds per-seat
metering. **Discovery and enforcement** adds a Claude Code plugin that reports
the seat's Claude extensions when a session starts. The Preloop CLI adds
background reporting between sessions and inventory across supported agents.

After the first inventory report, the Agents page shows **Organization managed**
for a device without a separate local enrollment. This confirms that the
Claude organization plugin reported inventory. MCP sign-in, model routing
and Agent Control each have their own setup. Running the CLI just to clear
this status is unnecessary.

For built-in tools, enable [local setup](#local-setup-through-claude-organization-settings)
or install the CLI and provision a Preloop hook credential on each device. If you use the **Optional: approval
hooks** download, merge it into the managed settings after provisioning those
credentials. The hooks deny tool calls when the credential is missing.

By default, the first time an admin selects discovery, **Show developers a
command to run** is selected. A self-hosted operator can set
`CLAUDE_ORG_AUTO_BOOTSTRAP_PILOT` to the pilot's Claude organization UUID
to preselect automatic CLI installation for that organization. The admin can
change the choice before copying the block.

### Invite one Claude seat

Under **Seat invitations**, leave **Automatically invite Claude Team members
who are not in Preloop yet** off (the default). Check **Invitation role**,
then find the seat’s email address and click **Invite** in the row marked
**Not in Preloop**.

If **Invite** is disabled, check that the connection is **Enabled** and wait
for any update to finish. For a **Claimed** seat, verify the device first or
select **Invite claimed seats too** only if you recognize the reported
address. This choice applies to both manual and automatic invitations.

Both methods use the selected role and share a limit of ten invitations per
connection per hour. Verified account domains take precedence. If the account
has none, set **Fallback invitation domains** (initially the connection’s
allowed domains).

To cancel, click **Revoke** under **Pending seat invitations**. To resend
the email, find the pending invitation in your console.

- In Classic, open **Settings > People & access > Invitations** and choose
  **Resend invitation** from the row’s menu.
- In New, open **People > Invitations** and click **Resend**.

### Install the organization plugin

The organization plugin reports installed skills, commands, subagents and
plugins to Preloop and checks cached extension decisions as they are invoked.
Seats can use it without installing the Preloop CLI.

1. In Preloop, open **Settings > Claude organization** and copy the managed
   settings block for the organization plugin. The block registers the
   `preloop/claude-plugins` marketplace, enables one plugin and supplies the
   connection's enrollment options.
2. In claude.ai, open **Organization settings > Claude Code > Managed
   settings** and merge the block into the organization's settings. Keep the
   enrollment key in the managed settings.
3. Have members restart Claude Code. Check that the selected Preloop plugin
   appears under `/plugin` and that the devices report to Preloop.

The default `preloop` plugin permits an extension when it cannot check a
decision and has no cached fail-mode policy. Choose `preloop-strict` to block
in that situation and when a decision hook crashes or times out. Both plugins
apply fresh cached allow and deny decisions, and a cached organization policy
sets the fail mode when the decision data is unavailable. Enable one build
per organization.

### Headless runs, containers and read-only plugin directories

Claude Code applies the organization's managed settings after it has loaded
its plugins. Hooks that only the plugin registers would therefore miss
`claude -p` and other headless runs, the first session of a fresh container
(the plugin installs in the background and Claude Code asks for
`/reload-plugins`), and seats that cannot install plugins at all. The block
from Preloop registers the plugin's hooks itself, and Claude Code runs those
in all three cases:

| Seat | What happens |
|---|---|
| Interactive session, plugin installed | The block's hooks run the plugin's scripts. The plugin's own registration steps aside (`PRELOOP_ORG_HOOKS=1`), so each call is checked once. |
| `claude -p`, or the first session of a fresh container | Extension calls are checked once the plugin's files are on disk. Until then they follow **If Preloop cannot be reached**, and the first call starts the inventory. |
| Image with the plugin baked in (`CLAUDE_CODE_PLUGIN_SEED_DIR`) | Checked from the first call: the block's hooks also look in the seed directory. |
| `~/.claude/plugins` read-only, plugin not in the image | Not checked. The seat tells the developer, and **Settings > Claude organization** lists it as "plugin could not install (read-only)". |

`CLAUDE_CODE_SYNC_PLUGIN_INSTALL` in the block does not help a first run:
Claude Code reads it only in headless runs, and before the organization's
settings arrive. To make `claude -p` wait for the plugin in a container, set
`CLAUDE_CODE_SYNC_PLUGIN_INSTALL=1` in the image's environment, or bake the
plugin into the image. A container whose `~/.claude/plugins` must stay
read-only needs the plugin in the image's seed directory, or the Preloop CLI
([Sandboxed and containerised agents](sandboxed-agents.md)).

Under **Block** (Settings > Compliance), an extension that a seat reported
and nobody has decided on yet is refused with the same wording as on the CLI
route, and a link to its page in **Extensions**. Built-in subagents and
commands that no seat reports are not affected. A definition created during
a session is checked from the next report, at most a minute after the change.
Under **Warn** it runs and is reported.

### Seat model routing

The routing block adds `ANTHROPIC_BASE_URL` and an
`X-Preloop-Claude-Org` header via `ANTHROPIC_CUSTOM_HEADERS`. The signed
header identifies the connection, and Anthropic's OAuth profile confirms
that the request's bearer belongs to the connected organization. Treat the
signed value like a routing credential. Disconnecting and reconnecting
retires the old value. Remove the delivered routing settings in claude.ai
when disconnecting an organization.

Preloop forwards native Claude model requests only to Anthropic using the
verified seat's own token. The connection's and seat's applicable model
allowlists and budgets still apply. The gateway meters usage and attributes it
to the seat's email, linking it to a Preloop member with that email when
available. Subscription usage records tokens and any available API-equivalent
cost. Use a price override if you want to charge that usage against a Preloop
dollar budget.

Routing refusals with a known connection appear under **Audit > Gateway
requests**. Reload **Settings > Claude organization** to see how many routing
failures are in the retained audit history, the latest error, and when it
occurred.

### Organization devices

Turning on discovery for a connection
(`PATCH /api/v1/account/claude-org-connections/{id}` with
`"discovery_enabled": true`) creates an org enrollment key (`enro_`). The
initial response includes the key. An admin can copy the active key again
from the composed managed settings block. A connection enabled before the
composer was available needs a key rotation to enable re-copy. The plugin
on each seat uses this key to claim a device token of its own.

Each device has an identity state:

- `claimed`: enrolled, identity not confirmed yet.
- `verified`: a routed model request from the same Claude Code session
  carried the same seat email, or an admin verified it.
- `rejected`: the same session showed a different email, or an admin
  rejected it. Its token stops working and it cannot claim again.

When the seat email matches an active member of the Preloop account, that
member owns the device: its runner, its Claude Code agent and its
extension reports are credited to them in Device fleet, Compliance, the
device, extension and agent pages and the Compliance export. Until the
identity is verified, the member is shown with a **claimed** badge. When no
member matches, or the identity is rejected, the admin who connected the
organization is credited instead. Once a machine enrolls through the
organization, an earlier attended enrollment on it no longer credits its
owner.

A seat email may be missing when the plugin could not read it. Such a
device can be verified by an admin. If it later claims with a seat email,
it keeps that verification and records the email.

Limits: five devices per seat email and `max_devices` per connection
(1,000 by default, set on the connection).

The admin routes live under
`/api/v1/account/claude-org-connections/{id}`:

| Route | Effect |
|---|---|
| `GET devices` | List devices with seat, member and states; filter by state |
| `POST devices/{device}/verify`, `POST devices/{device}/reject` | Confirm or refuse a device |
| `POST devices/{device}/offboard`, `POST devices/offboard-all` | Ask devices to remove the plugin's bootstrap; a device that has not confirmed after 30 days is offboarded anyway |
| `POST enrollment-key/rotate` | Issue a new key; the previous one keeps working for seven days |
| `POST enrollment-key/revoke` | Stop both keys at once; device tokens keep working |

Disabling or deleting the connection stops the enrollment keys and every
device token, and marks devices `offboarding`. If the connection is enabled
again, devices offboarding because of the connection can claim again with
the new key and start over. A pending admin offboard still applies.

### Organization plugin policy

With discovery on, the Preloop plugin on each seat reports the device's
skills, commands, plugins and MCP servers to
`POST /api/v1/claude-org/devices/report`. The rows appear in Compliance
next to the ones the CLI reports. It reads its allow and deny decisions from
`GET /api/v1/claude-org/devices/decisions`. Four connection fields control
the plugin. Until the Settings page shows them, set them with
`PATCH /api/v1/account/claude-org-connections/{id}`:

| Field | Values (default) | Effect |
|---|---|---|
| `bootstrap_mode` | `off`, `offer`, `auto` (`auto`) | Whether the plugin installs the Preloop CLI on a seat that has none |
| `hook_fail_mode` | `open`, `closed` (`open`) | What the plugin's hooks do when no fresh decision is available |
| `allow_device_opt_out` | `true`, `false` (`true`) | Whether a member can opt a device out of the CLI install |
| `decision_max_age_seconds` | 300 to 604800 (86400) | How long a device may use cached decisions |

The decisions are empty unless the account denies unapproved extensions at
runtime. A set longer than 2,000 lines keeps its deny lines first and is
marked `truncated=1`.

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
the exporter accepts 30 to 3600 seconds (default 300) and does not query account defaults.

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
