# Claude Team in Docker Compose

Editions: Preloop (open source), Preloop Cloud, Preloop Enterprise.

This guide sets up Claude Code agents that run in Docker Compose for a team on a Claude Team (or Enterprise) plan, with Preloop governing every tool call. The setup has these properties:

- **Your settings file stays yours.** `~/.claude/settings.json` is bind-mounted read-only and owned by another user. Tool governance never changes it, so there is no manual step.
- **The subscription stays the model credential.** By default Preloop governs tools only. Model calls go from Claude Code to Anthropic on the member's Team seat, as before.
- **The controls are in the image.** The image owner bakes the Preloop hook bundle and the account's extension restrictions into Claude Code's managed settings at build time. They are root-owned, so the agent user cannot edit or remove them. One setting still switches every hook off, managed ones included: `CLAUDE_CODE_SIMPLE`. Onboarding removes it from `settings.json`, and `status --check` fails while it is set in the environment or in any settings file.
- **Each role checks itself.** `preloop agents status --check` is the container healthcheck. It exits non-zero when a control is not in force.

The files are in [`examples/claude-team-compose`](https://github.com/preloop/preloop/tree/main/examples/claude-team-compose): a `Dockerfile`, a `docker-compose.yml` with two roles (`orchestrator` and `reviewer`), a sample read-only `settings/settings.json`, and a `managed/` directory for the extension overlay.

For [organization delivery](claude-organization.md), choose the
[seed or read-only directory recipe](sandboxed-agents.md#organization-delivery-in-read-only-images)
before building. Supply the connection options at runtime.

## What the image contains

| Path | What | Who writes it |
|------|------|---------------|
| `/usr/local/bin/preloop` | The Preloop CLI, at the fixed path the hooks call | Image build |
| `/etc/claude-code/managed-settings.json` | The Preloop hook bundle: a `PreToolUse` hook on every tool that runs `preloop agents permission-hook` | Image build (`preloop agents managed-config claude-code`, offline, needs no account) |
| `/etc/claude-code/managed-settings.d/50-preloop-extensions.json` | The account's extension restrictions (denied plugins and MCP servers, sideload flags, and so on) | Image owner, exported into `managed/` before the build (optional) |
| `~/.claude/settings.json` | Your settings, read-only | You, on the host |
| `~/.preloop` (volume) | The agent's Preloop key and the hook's credential | `preloop agents onboard` inside the container |
| home directory (volume) | Claude's login, `~/.claude.json` with the Preloop MCP entry, the work tree | Claude Code and onboarding |

By default the CLI is built from the checkout the example sits in, which always matches the docs you are reading. To use a published release instead, set `PRELOOP_CLI=release` and `PRELOOP_VERSION` (for example `PRELOOP_CLI=release PRELOOP_VERSION=1.2.0 docker compose build`). The download is checked against the release's `SHA256SUMS`, and the build fails on a mismatch. The release must include `preloop agents status --check`.

## 1. Image owner: build the image

Optionally, export the account's extension restrictions first. This needs a Preloop login with permission to manage agents:

```bash
cd examples/claude-team-compose
preloop agents managed-config claude-code-extensions --platform linux --output managed
```

Review `managed/preview.txt`. Only `managed/50-preloop-extensions.json` is installed in the image. If the restrictions include *managed hooks only*, the hook bundle in the image keeps Preloop's own hook working.

Then build:

```bash
docker compose build
```

Rebuild the image whenever the account's restrictions change. Until you do, `status --check` fails with `overlay ... is not the account's current revision`, and the containers report unhealthy. To deliver the current revision without a rebuild, run the sync as root with an onboarded role's Preloop login: `docker compose exec -u 0 -e HOME=/home/agent <role> preloop agents enforcement sync`. Root needs that `HOME` to read the role's `~/.preloop`; alternatively pass `-e PRELOOP_TOKEN=<token>`. Recreating the container from the image undoes it.

## 2. Each role: sign in and onboard once

```bash
docker compose up -d
docker compose exec orchestrator claude                 # /login with the member's Team seat, then /exit
docker compose exec orchestrator preloop login --headless
docker compose exec orchestrator preloop agents onboard "Claude Code" --level native
```

`--level native` is tool governance: the Preloop MCP server plus the approval hook. Onboarding writes the agent key and the hook's credential to `~/.preloop` and the MCP entry to `~/.claude.json`. It finds the hook already in managed settings, so it adds no second hook to user settings (with `--verbose` it says so). Nothing in `settings.json` changes, so the review does not mention a manual change, and onboarding finishes in one confirmation even though the file is read-only:

```text
Review setup (native)
  [x] Claude Code
  e edit setup   ? explain
Set up 1 agent? [Y/n/e]:
Set up native for Claude Code.
Undo: preloop agents offboard "Claude Code"
```

Until a role is onboarded, the managed hook has no credential and refuses every tool call: `Preloop approval hook denied by default: no Preloop credential found for Claude Code`. Repeat for the `reviewer` role. Each role gets its own agent identity and key in Preloop.

## 3. Check each role

```bash
docker compose exec orchestrator preloop agents status --check
```

```text
Claude Code (native)
  ok    hooks    approval hook registered in managed /etc/claude-code/managed-settings.json
  ok    mcp      connected to https://preloop.example.com/mcp/v1, 14 tools
  ok    overlay  revision 25d597859a34 delivered to /etc/claude-code/managed-settings.d/50-preloop-extensions.json and effective
  off   routing  model calls use the agent's own login or key
```

![The Agents page, where each onboarded role appears as its own Claude Code agent](../../assets/screenshots/guide/agents.png)

| Check | `ok` means | Fails when |
|-------|-----------|------------|
| `hooks` | The approval hook is registered in a settings file Claude Code loads, and its credential is present | The hook is missing, its credential is missing, `CLAUDE_CODE_SIMPLE` is set, or *managed hooks only* is on while the hook sits in user settings |
| `mcp` | The agent's Preloop MCP entry connects with the agent's own key and lists tools | The entry is missing or the connection fails (key revoked, Preloop unreachable) |
| `overlay` | The managed overlay is the account's current revision, readable by the agent user, and usable by Claude Code | It is missing, stale, unreadable or invalid, or the account's restrictions cannot be delivered automatically |
| `routing` | `off`: model calls use the agent's own login. `on`: they go through the Preloop gateway | Onboarded with routing, but `ANTHROPIC_BASE_URL` no longer points at the gateway |

`off` is not a failure: a control that is not part of the setup is reported, not counted. The exit status is 1 when any check fails, so the image's `HEALTHCHECK` (and `docker compose ps`) shows a role as unhealthy until it is onboarded and stays that way while a control is not in force. Before onboarding, the check reports `not onboarded on this machine`. Add `--json` for a machine-readable result.

## Opting into model routing

If you want model calls to go through the Preloop gateway too (spend limits, per-request audit), onboard with `--level spend`. Routing changes `settings.json` (the gateway URL and model names), so on the read-only file onboarding hands you one prepared file to copy and one command to finish:

```text
Manual step for Claude Code
  File:  /home/agent/.claude/settings.json (read-only file system)
  Do:    copy this prepared file over it (it keeps the file's other settings):
         /home/agent/.preloop/manual-setup/<agent>/settings.json
  ...
  Finish:  preloop agents onboard --resume "Claude Code"
```

Copy it out of the container (`docker compose cp orchestrator:/home/agent/.preloop/manual-setup/<agent>/settings.json ./settings/settings.json`). Write over the file in place rather than replacing it, because a single-file bind mount follows the original inode. Then run the `Finish` command. After that, `status --check` reports `routing` as `on`. See [Sandboxed and containerised agents](sandboxed-agents.md) for the other forms of the change and what each does not enable.

## Delivering the organization plugin instead

This page bakes the Preloop hook bundle into the image. If your organization
delivers the Preloop plugin from claude.ai instead, and the containers'
`~/.claude/plugins` is read-only or ephemeral, see
[Organization delivery in read-only images](sandboxed-agents.md#organization-delivery-in-read-only-images)
and `examples/claude-org-plugin-image`.

## What this does not cover

- The managed overlay is what Claude Code reads on start. A container started before a rebuild keeps the old overlay until it is recreated.
- The hook bundle governs tool calls (`PreToolUse`). The session-lineage, note-delivery and activity hooks that onboarding adds to a writable `settings.json` are not in the bundle, so console session titles and activity for these roles are thinner.
- `status --check` checks configuration and connectivity. It does not start Claude Code, so it does not prove that a given Claude Code version honours managed settings. Run one governed tool call after an upgrade.
- A seat-funded gateway request (routing on a Team seat with no API-key spend) depends on the subscription transfer described in [Claude Code](claude-code.md) and was not part of the tests for this example.
