# Agent Control Runtime Adapters

Editions: Preloop (open source), Preloop Cloud, Preloop Enterprise. Unless stated otherwise, everything on this page ships in open-source Preloop.

**Agent Control** is Preloop's live operator channel for enrolled agents such as OpenClaw and Hermes. Operators on web, mobile, or watch can send audited text (and voice-originated transcripts) to a running local agent. The agent must load a **runtime plugin** that owns the long-lived WebSocket to Preloop.

---

## Architecture

```text
Operator (console / mobile / watch)
        │
        ▼
Preloop API  POST /api/v1/agents/{id}/control/commands
        │
        ▼
Agent Control bus  (NATS when available, local fallback otherwise)
        │
        ▼
Runtime plugin  WS /api/v1/agents/control/ws
        │
        ▼
Native agent runtime  (OpenClaw / Hermes session)
```

MCP firewall and model gateway traffic are unchanged. Agent Control adds presence, operator messages, interrupts, and status, not a bypass around policy enforcement.

---

## An existing custom Codex profile

On Linux or macOS, sign in to the same Preloop instance and copy the managed agent UUID from Agents. Use a private, owner-only credential file containing the profile's durable Codex agent key. The selected home must contain its existing `config.toml`.

```bash
export CODEX_HOME="$HOME/.codex-work"
preloop agents control enable "Codex CLI" \
  --agent-id "$AGENT_ID" \
  --credential-file "$HOME/.preloop/work/permission_hook.json"
```

The CLI verifies the credential against that registration and writes a private copy to `$CODEX_HOME/preloop-control.json`. The service retains the profile across restarts. Look for **Agent Control online** on that agent and send a harmless prompt in Talk. Live steering requires an active thread in the profile's shared Codex daemon.

Each OS user can run one Codex sidecar service. Keep the same absolute `CODEX_HOME` when refreshing it. Finish any active work and run `preloop codex sidecar disable` before switching profiles or repeating setup after rotating the credential. Disabling keeps the local control file.

## The `preloop.control` Contract

Managed onboarding writes a configuration block (YAML for Hermes, JSON for OpenClaw) with fields such as:

| Field | Purpose |
|-------|---------|
| `control_ws_url` | WebSocket URL, typically `wss://…/api/v1/agents/control/ws` |
| `bearer_token` | Durable runtime credential for the enrolled agent |
| `runtime_principal_id` | Stable identity for presence and attribution |
| `managed_agent_id` | Link back to the console Agents view |
| `adapter_package` | Marketplace package name for the runtime plugin |

The CLI provisions this block during `preloop agents onboard`. Validation reports `control_config_written`, `control_plugin_installed`, `control_plugin_verified`, and `control_channel_configured` separately so MCP/gateway onboarding can succeed even when the plugin is not yet loaded.

---

## Standalone Runtime Plugins

Preloop ships open-source runtime plugins under `runtime-plugins/` in the main repository. They are **not** server-side EE plugins.

| Runtime | Package | Install path |
|---------|---------|--------------|
| OpenClaw | `@preloop-ai/openclaw-plugin` | `preloop agents install-plugin openclaw` or `openclaw plugins install @preloop-ai/openclaw-plugin` |
| Hermes | `preloop-hermes-plugin` | `preloop agents install-plugin hermes` or `pip install preloop-hermes-plugin` |

Each plugin:

- reads the CLI-written `preloop.control` configuration
- connects to the Agent Control WebSocket with reconnect/backoff
- advertises capabilities (text, voice transcript, interrupt, session modes)
- maps `send_message` commands into the native runtime
- emits command results and presence/heartbeat events back to Preloop

Hermes embeds the reusable Python client from `preloop.integrations.agent_control`. OpenClaw ships a standalone TypeScript plugin with the same wire protocol.

See the package READMEs and [PUBLISHING.md](https://github.com/preloop/preloop/tree/main/runtime-plugins/PUBLISHING.md) for marketplace release steps.

---

## Recommended Onboarding Flow

```bash
preloop agents onboard openclaw    # or hermes
preloop agents install-plugin openclaw
preloop agents validate openclaw
```

Restart the agent runtime after installing the plugin. When the plugin connects and sends presence, Talk controls in the console and mobile apps become available for that agent.

If native plugin installation fails (for example OpenClaw requires a newer Node version), the CLI can fall back to Preloop's managed Agent Control sidecar so validation can still confirm control readiness.

For Codex CLI and OpenCode, `preloop agents onboard` also installs and starts the Agent Control sidecar service (launchd on macOS, a systemd user unit on Linux), so Talk connects without a manual step. The OpenCode sidecar runs `opencode serve` in the background, so OpenCode can be driven from the console and mobile without an open OpenCode window; an open window with the Preloop plugin still reports its own sessions. Re-onboarding leaves a running service alone and reinstalls one that is installed but not running, replacing a stale launchd job or resetting a failed systemd unit first.

`preloop update` maintains the runtime for agents already configured for remote control. It can recreate a missing sidecar service and restore the OpenCode plugin registration. To turn on remote control for an agent, run `preloop agents control enable "<agent>"`. Check the service with `preloop <codex|opencode|claude> sidecar status`.

Pass `--no-sidecar` to onboarding to skip the Codex and OpenCode sidecar service and run `preloop codex sidecar enable` or `preloop opencode sidecar enable` later. If the plugin did not install or the service does not start, onboarding prints that command instead; on platforms without launchd or systemd it prints `preloop codex sidecar run` (or `preloop opencode sidecar run`). `preloop update` never reinstalls a sidecar you turned off with `sidecar disable`; only `sidecar enable` or `preloop agents control enable` clears that.

---

## Runtime Responsibilities

A loaded adapter must:

- keep the WebSocket open while the agent session is available for operator contact
- send heartbeat/status/presence envelopes so Preloop shows online state
- receive `send_message` commands from operator surfaces
- treat each operator message as an **audited user turn** in the active session, not a hidden system prompt or policy bypass
- route resulting tool calls and model calls through the configured MCP firewall and model gateway

Operator voice on mobile/watch uses native STT, then posts a normalized transcript through the same command surface.

---

## Protocol Summary

- **Wire protocol:** `preloop.agent_control.v1`
- **Runtime connect:** `WS /api/v1/agents/control/ws?token=…`
- **Operator send:** `POST /api/v1/agents/{agent_id}/control/commands`
- **Presence:** capability advertisement on connect; heartbeat/status envelopes while online
- **Commands:** `send_message` with text or `voice_transcript` input modes; optional interrupt flag

---

## Related

- [OpenClaw integration](openclaw.md)
- [Hermes reference](../hermes.md)
- [Mobile apps](../clients/mobile-apps.md)
- [Runtime Sessions](../concepts/runtime-sessions.md)
- [What Preloop includes](../functionality.md)
