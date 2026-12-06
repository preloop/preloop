# Preloop Runtime Plugins

This directory contains standalone, open-source runtime plugins for external
agents. These are not Preloop EE server plugins and should not live under the
top-level `plugins/` directory.

Runtime plugins are responsible for the agent-side Preloop exposure contract:

- read the CLI-written `preloop.control` configuration
- keep the Agent Control WebSocket connected
- advertise runtime capabilities and presence
- route operator text or voice-transcript turns into the native agent runtime
- emit command results and status events back to Preloop

The packages here are intentionally structured so they can be published from
this repository first, then split into dedicated standalone repositories later
without changing their package names.

Packages:

- `hermes-preloop`: `preloop-hermes-plugin` (PyPI), in-process Hermes plugin
- `openclaw-preloop`: `@preloop-ai/openclaw-plugin` (npm), in-process
  OpenClaw plugin
- `claude-preloop`: `@preloop-ai/claude-plugin` (npm), sidecar daemon for
  Claude Code (no in-process plugin API; built on the Claude Agent SDK)
- `claude-org-governance`: the `preloop` and `preloop-strict` Claude Code
  plugins an organization enables on every seat from claude.ai (inventory,
  extension decisions, bootstrap starter). Shell and PowerShell hooks only, no
  node. Published to the marketplace repository `preloop/claude-plugins`; see
  [its README](claude-org-governance/README.md).
- `codex-preloop`: `@preloop-ai/codex-plugin` (npm), sidecar daemon for
  Codex CLI (bin `preloop-codex-plugin`; built on `@openai/codex-sdk`;
  config `~/.codex/preloop-control.json`)
- `opencode-preloop`: `@preloop-ai/opencode-plugin` (npm), in-process
  OpenCode plugin (permission prompts bridged via OpenCode's plugin
  `event` hook; remote steering via the SDK `session.chat`/`session.prompt`
  and `session.abort` surfaces)

- `harness-preloop`: `@preloop-ai/harness-plugin` (npm), Pi extensions and
  DeepSeek Harness Cordis plugins for MCP, approvals, lifecycle hooks, and
  active-session remote control. Also used by ephemeral flow workers.

- `nanobot-preloop`: standalone pinned Nanobot SDK process, owned bounded
  conversations, gateway model/MCP routing and enforced native approvals.
  See [setup and limits](nanobot-preloop/README.md).

- `browser-use-preloop`: `preloop-browser-use` (pip install from this
  path), a Browser Use `on_step_end` callback that reports each step and
  its screenshot to the runtime session timeline. See
  [the README](browser-use-preloop/README.md).

- `skyvern-preloop`: `preloop-skyvern` (pip install from this path),
  `preloop-skyvern-import` CLI and a webhook handler that import a Skyvern
  task's steps, screenshots, HAR, trace and recording into a runtime
  session. See [the README](skyvern-preloop/README.md).
