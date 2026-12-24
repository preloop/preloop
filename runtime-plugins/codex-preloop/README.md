# Reach your Codex CLI sessions from anywhere

A Codex CLI session you started this morning is still running. You are not at
that keyboard, and there is no way to see it or say anything to it.

`@preloop-ai/codex-plugin` is the Preloop Agent Control sidecar for Codex CLI.
It connects Codex to [Preloop](https://github.com/preloop/preloop), the
open-source AI agent control plane, so that:

- **You can see which sessions are alive**, from the Preloop console and the
  mobile apps.
- **You can talk to them.** Send a message that starts a thread in
  `workspace_root`, continue an owned thread, resume a persisted thread by
  id, or interrupt the current turn. Operator text lands as an auditable user
  turn, never a hidden system prompt.
- **Approvals keep working without it.** Tool approvals stay on the Codex
  hook path, so stopping the sidecar never leaves anything ungoverned.

It uses the same `preloop.agent_control.v1` protocol as the Claude Code
sidecar. Apache-2.0.

Status: prototype (issue preloop/preloop#830). CLI onboarding that installs
this package is a separate change.

## Why a sidecar

Hermes and OpenClaw load Preloop's plugin in-process. Codex CLI has no
equivalent in-process extension API for message injection, so this package
runs as a long-lived sidecar daemon that owns the Agent Control WebSocket
and drives Codex through
[`@openai/codex-sdk`](https://www.npmjs.com/package/@openai/codex-sdk).

The session layer is behind a `CodexClient` interface (`startThread`,
`resumeThread`, `run` with an `AbortSignal`). Headless Talk turns use a
private stdio `codex app-server` for token streaming. If it cannot
initialize, the sidecar uses the SDK.

## What it does

- **Owned threads (full steering).** `send_message` with `start_new_session`
  calls `startThread({ workingDirectory })`. When
  `metadata.workspace.mode` is `persistent_checkout`, that directory is the
  prepared `<workspace_root>/<repository_slug>` checkout. `clone_less` and a
  missing `workspace` use the selected working directory or `workspace_root`.
  The sidecar validates the directory before starting a new Talk session.
  If the default is unsafe, select an authorized working directory.
  A follow-up to an owned thread uses its existing directory. An unknown `target_session_id` or `metadata.session_id`
  calls `resumeThread`. `interrupt` aborts the in-flight run with an
  `AbortController`. The turn result reports `status: "interrupted"` and
  keeps any partial reply. `usage` is included in result metadata when Codex
  provides it. A persistent
  checkout also reports `metadata.workspace_path` on `command_result` and
  on `event/session_activity`.
- **Live terminal sessions (shared app-server daemon).** An interactive
  `codex` that runs on the shared `codex app-server` daemon (Codex CLI
  0.163.0 starts it unless run with `--no-daemon`; `preloop codex sidecar
  enable --app-server-daemon` starts it explicitly) can be talked to live.
  Every 5 s the sidecar lists the daemon's loaded, non-ephemeral threads and
  reports them in `reachable_session_ids`. It also advertises verified live
  terminal targets separately in `daemon_thread_ids` for the current connection.
  Commands marked with `metadata.daemon_thread_id` must match that exact live
  thread. The plugin checks membership again before delivery and rejects
  unavailable targets without launching or resuming an SDK session.
  A `send_message` for one of them
  becomes `turn/start` when the thread is idle, or `turn/steer` when a turn
  is running, so the terminal shows the line and the reply as if typed.
  `interrupt` becomes `turn/interrupt`. While subscribed, command starts and
  ends (with exit code), reply deltas, reasoning titles, turn bounds and
  token usage are sent as `event/session_progress` with the thread id as
  `session_source_id`; per-token deltas are merged and sent at most every
  250 ms. Such a thread is never resumed through the SDK, and
  the sidecar never answers its approval prompts. See
  [docs/app-server-spike.md](docs/app-server-spike.md).
- **Observed sessions (presence).** The sidecar tails
  `~/.codex/sessions/**/*.jsonl` and reports `session_activity` (session id,
  cwd, last role, tail-window turn count, mtime). Summaries only; transcripts
  are not uploaded. The parser understands Codex rollout records
  (`session_meta`, `event_msg` / `task_started`, `response_item`,
  `turn_context`). A file it cannot parse still counts as presence via mtime.
- **Approvals stay on the hook path (fail-closed).** Tool approvals are
  handled by the hook installed at `~/.codex/hooks.json` by
  `preloop agents onboard "Codex CLI" --approvals`. The sidecar advertises
  `tool_approval` but does not reimplement it, and it does **not** set
  `approvalPolicy` to `never`. Stopping the sidecar never ungoverns
  anything. Auth and model routing are inherited from `~/.codex/config.toml`
  and `~/.codex/auth.json` written by enrollment. This package does not
  read or write either file.
- **No remote turn without an active hook.** Codex runs a hook only after
  you trust it (`/hooks` in Codex). Headless Codex (`codex exec` and the
  app-server) runs with approval setting `never` and skips an untrusted hook
  without a warning. So before each remote turn the sidecar asks Codex
  (`hooks/list`) whether the Preloop `PreToolUse` hook is trusted and
  enabled for the turn's directory. If the hook is in `hooks.json` but not
  active, the prompt is refused with `codex_approval_hook_inactive`. The
  sidecar never computes or writes a trust hash.
- **Remote-control capabilities.** The `capabilities` presence frame carries
  `capability_ids` (only what this sidecar implements), `models`, `modes` and
  `current_model`; `session_mode` frames repeat the last three.
  - *Models* come from `model/list` on the shared daemon or a private
    stdio app-server. The sidecar includes the configured `codex_model` when
    present (and `set_model` is not advertised when
    the list is empty).
  - *Modes* are Codex sandbox modes: `read-only`, `workspace-write`, and
    `danger-full-access` only when `codex_allow_full_access` is true. The
    approval setting is never changed.
  - `set_model` / `set_mode` apply from the next turn (a running turn keeps
    its settings) and emit `model_changed` / `mode_changed` progress events.
    A daemon thread gets them as `turn/start` overrides; an owned SDK thread
    is resumed by id with the new thread options.
  - *Prompts during a turn* are never rejected. A daemon thread gets them
    steered into the running turn; an owned SDK thread queues them FIFO and
    emits `prompt_queued {command_id, position}` and `prompt_dequeued`.
  - *Attachments* (at most 5, 10 MB each) are downloaded with the agent
    bearer token into `<workspace>/.preloop/attachments/<id>-<name>`. Images
    are also sent as image input; every saved path is listed in the prompt.
  - *Waiting for the user:* a daemon approval request or question emits
    `waiting_input {reason: "permission" | "question", text}`. The sidecar
    still does not answer it.
  - `approval_scope_session` / `approval_scope_always` are advertised because
    approvals go through Preloop (the hook) and the server enforces scope.

## Honest limitations

- `interrupt` only aborts a turn the sidecar itself started or a turn of a
  terminal session on the shared app-server daemon. A terminal session that
  runs its own embedded app server (`codex --no-daemon`) is observe-only;
  interrupting it fails with a clear error.
- Turn count in `session_activity` is the number of `task_started` events
  in the tail window (at most 64KB), not a full-file count.

## Configuration

The sidecar reads `~/.codex/preloop-control.json` (its own file;
`~/.codex/config.toml` stays reserved for Codex). Keys match the Claude
sidecar's control file, plus the Codex-specific keys below. A nested
`"control"` block and a flat file are both accepted.

```json
{
  "control": {
    "enabled": true,
    "protocol": "preloop.agent_control.v1",
    "runtime": "codex",
    "control_ws_url": "wss://app.preloop.ai/api/v1/agents/control/ws",
    "bearer_token": "agt_...",
    "managed_agent_id": "...",
    "runtime_principal_id": "codex-...",
    "runtime_principal_name": "Codex CLI",
    "workspace_root": "/path/to/default/workspace",
    "workspace_repositories_max": 20,
    "workspace_fetch_timeout_ms": 120000,
    "codex_model": "optional-model-id",
    "codex_sandbox_mode": "workspace-write",
    "codex_path": ""
  }
}
```

Optional keys shared with the Claude sidecar: `permission_mode` (accepted
for schema compatibility; not applied to Codex), `transcript_dir` (default
`~/.codex/sessions`), `observer_enabled`, `observer_poll_ms`,
`turn_timeout_ms` (optional wall-clock deadline for Talk in milliseconds,
for example `300000` for five minutes; omit it to allow long interactive
turns. Flow and employee turns retain their execution limits),
`workspace_repositories_max` (how many persistent checkouts to keep,
default 20; only clean directories are evicted), and
`workspace_fetch_timeout_ms` (git fetch and clone timeout, default
120000). `workspace_root` is the parent of those checkouts. A persistent
flow with `metadata.workspace.mode` of `persistent_checkout` clones
`<workspace_root>/<repository_slug>` once using the host's git
credentials (the message never carries a token), fetches on that run
and on later runs, then checks the commit out detached and runs the
thread with `workingDirectory` set to that checkout. `clone_less` and a
missing `workspace` keep the `cwd` / `workspace_root` behaviour. A
password in the clone URL is refused. `ssh://git@host/...` is allowed.
A dirty tree fails the command instead of being reset. This sidecar does
not create a git worktree. `spawn_worktree: true` fails the command
before git runs. A persistent turn that leaves uncommitted edits fails
the next run on that repository; commit or clean before the next turn.
A second `persistent_checkout` for the same repository while a turn is
still running can check out another commit in that directory. That
matches the Claude sidecar. This sidecar has no worktree, so wait for
the turn to finish. The sidecar records `preloop.managedcheckout` in
git config so a later process still knows the tree is its own. The
resolved path is
`metadata.workspace_path` on `command_result` and on
`event/session_activity`.

Codex-specific keys:

| Key | Default | Meaning |
| --- | --- | --- |
| `codex_model` | unset | Passed as `model` to `startThread` / `resumeThread`. |
| `codex_sandbox_mode` | `workspace-write` | Also allows `read-only`. `danger-full-access` is refused unless `codex_allow_full_access` is `true`. |
| `codex_allow_full_access` | unset | Explicit opt-in for `danger-full-access`. |
| `codex_path` | unset | Override of the `codex` binary the SDK spawns (`codexPathOverride`). |
| `codex_app_server_enabled` | `true` | Use app-server for token streaming in Talk and for shared terminal sessions. |
| `codex_app_server_poll_ms` | `5000` | How often the daemon's loaded threads are listed. |
| `codex_home` | `$CODEX_HOME` or `~/.codex` | Where the daemon control socket lives. |

`verify` exits 0 for a valid file and non-zero with a message naming the
problem otherwise (missing required key, wrong `runtime`, or a refused
sandbox mode).

## Usage

```bash
preloop agents onboard "Codex CLI"
preloop codex sidecar enable
preloop update
preloop codex sidecar status
```

The service uses an absolute plugin entry under `~/.preloop/runtime-plugins/`.
The status command reports the loaded plugin version and path.

## Development

```bash
npm install
npm run build
npm test
```

Tests use Node's built-in test runner with a fake Codex client. No network
and no Codex install are required.
