# Govern your OpenCode agent: approvals on your phone, spend you can see

Your agent decides to run `kubectl delete deployment api`. You are not at the
keyboard. Right now it just runs.

`@preloop-ai/opencode-plugin` connects [OpenCode](https://opencode.ai) to
[Preloop](https://github.com/preloop/preloop), the open-source AI agent control
plane.

- **Dangerous commands wait for you instead of just running.** Native tool calls
  are gated in `tool.execute.before`, regardless of what OpenCode's own
  `permission` config says, so an `opencode.json` full of `"allow"` does not
  quietly opt you out. The one exception is the `safe_read_auto_allow` shortcut
  for read-only shell commands, on by default and
  [documented below](#how-approvals-flow).
- **Approve from wherever you actually are.** Push to phone or watch, Slack,
  Mattermost, email, an outbound webhook, or the Preloop console.
- **Nothing runs ungoverned when Preloop is down.** The gate fails closed by
  default; a timed-out approval denies the call.
- **Talk to an agent that is already running.** Send a turn into a live OpenCode
  session or abort it, from the console or the mobile apps.
- **A record of what the agent did, and who let it**, with per-agent spend and
  budget ceilings once the agent is also onboarded to Preloop.

It is Apache-2.0, and it works against either the open-source
[Preloop](https://github.com/preloop/preloop) control plane you host yourself,
or the hosted [Preloop Cloud](https://preloop.ai).

The plugin mirrors the contract of the other Preloop runtime plugins
(`@preloop-ai/openclaw-plugin`, `@preloop-ai/claude-plugin`,
`preloop-hermes-plugin`). Its only runtime dependency is the `ws` package,
used to authenticate the control WebSocket with an `Authorization` header.

## How approvals flow

1. The plugin reads the `preloop.control` block that
   `preloop agents onboard OpenCode --approvals` writes into
   `~/.config/opencode/opencode.json` (the same command adds the package to
   the `plugin` array; OpenCode installs npm plugins with Bun on startup).
2. It connects to `preloop.control.control_ws_url` with the durable runtime
   bearer token (sent as `Authorization: Bearer` on the WebSocket upgrade via
   the `ws` package, so the token never appears in proxy/access-log query
   strings), advertises presence/capabilities (`runtime: "opencode"`,
   `tool_approval: true`), sends heartbeats, and reconnects with backoff.
3. **Every native tool call is gated in `tool.execute.before`**, regardless
   of OpenCode's own `permission` config. A user whose `opencode.json` sets
   `bash`, `edit`, `webfetch`, ... to `"allow"` never sees a local prompt and
   OpenCode never raises `permission.asked`, so this hook is the only place
   the call can be intercepted. The plugin maps the OpenCode tool id to the
   Preloop native tool vocabulary (`bash` -> `Bash`, `edit` -> `Edit`,
   `write` -> `Write`, `read` -> `Read`, `glob` -> `Glob`, `grep` -> `Grep`,
   `list` -> `List`, `webfetch` -> `WebFetch`, `task` -> `Task`; MCP tools
   pass through by name), POSTs `{source: "opencode", tool_name, tool_input,
   session_id, cwd}` to Preloop's permission-check endpoint, and awaits the
   decision. Account tool rules decide first; unmatched calls are escalated
   to a human approver. On deny (or a fail-closed timeout) the hook throws
   `Preloop denied <tool>: <reason>`, which OpenCode reports to the model as
   the tool error.
   - Read-only tools (`read`, `glob`, `grep`, `list`) go through only when the
     backend says so; add an allow rule for them in the Preloop console if you
     do not want to approve file reads.
   - The one local shortcut is `safe_read_auto_allow` (default `true`): a
     `bash` command that consists solely of read-only commands (`ls`, `cat`,
     `git status`, `git log`, `rg`, ... and plain `|` pipelines of them) is
     allowed without a round trip, **including secret files** (`.env`,
     `~/.ssh/id_rsa`, `~/.aws/credentials`, and any other path `cat`/`head`/
     `tail` can read). The equivalent OpenCode `read` tool is still gated by
     Preloop. This mirrors the Preloop CLI hook's Cursor default; set
     `safe_read_auto_allow` to `false` to route those too.
   - Tools served by the Preloop MCP server (`preloop_*`) are skipped because
     Preloop already governs them server-side.
4. For users who keep OpenCode's `"ask"` permissions, the plugin also receives
   the `permission.asked` event through the plugin `event` hook and replies
   `"once"` (approved) or `"reject"` (denied) through the OpenCode SDK
   client. Decisions are deduped per tool call (session id + call id): a call
   the gate already decided is answered from that decision, so the operator
   is never asked twice for one call.
5. If no decision arrives within `approval_timeout_ms` (default 310 s) or the
   endpoint is unreachable, the configured fallback applies: fail closed
   (deny, the default) or fail open (approve) via
   `tool_approval_fail_open`. There is no local "ask" fallback for the gate:
   a timed-out approval denies the call.
6. The approver can
   [correct the arguments](https://docs.preloop.ai/guide/approvals/correct-a-call/)
   first. The plugin then runs the tool with the changed values and puts a line
   above the result that says what changed. This is not offered for `edit`,
   `write`, `read`, `task` and the MCP resource tools.

Operator `send_message` commands arriving over the control WebSocket are
deduped by `message_id` (the backend replays undelivered commands on
reconnect) and delivered into the targeted OpenCode session through the SDK
`client.session.chat` surface.

## Remote control

The plugin also steers the local OpenCode agent from the Preloop console, so an
operator can drive it remotely like `@preloop-ai/openclaw-plugin`,
`@preloop-ai/claude-plugin` and `preloop-hermes-plugin`:

- **Send a turn.** A `send_message` command is forwarded as a user prompt into
  the targeted OpenCode session. The plugin prefers the async SDK
  `client.session.chat(...)` surface and falls back to the documented blocking
  [`client.session.prompt({ path, body })`](https://opencode.ai/docs/sdk/)
  (`parts: [{ type: "text", text }]`), bounded by `turn_timeout_ms` (default
  300 s) so a hung turn cannot stall the acknowledgement forever. The session
  itself keeps running.
- **Stop or interrupt.** A `stop` or `interrupt` command (or a `send_message`
  with `payload.interrupt: true`) maps to
  [`client.session.abort({ path })`](https://opencode.ai/docs/sdk/), which
  aborts the running session.
- **Session targeting.** The target session id comes from the envelope
  (`target_session_id`, `session_reference`, `runtime_session_id`) with a
  fallback to `preloop.control.session_reference`. OpenCode sessions are
  addressed by their native session id. Inside a window the plugin steers
  existing sessions; the headless sidecar (below) also starts a new session
  when a prompt names none (`start_new_session`).
- **Follow-ups while a turn runs.** A prompt that arrives while the session is
  busy is never rejected and never turned into a note: it is queued FIFO per
  session, reported as `session_progress` `prompt_queued {command_id,
  position}`, started after the running turn (`prompt_dequeued
  {command_id}`), and its `command_result` is sent when its own turn ends.
- **Model and mode.** Presence carries `models` (OpenCode's provider/model
  list, ids like `example/model-a`), `modes` (OpenCode primary agents such as
  `build` and `plan`) and `current_model`. The active and configured models
  and their providers appear first. `set_model` / `set_mode` commands
  apply to the session's next turn and emit `model_changed` / `mode_changed`.
- **Attachments.** `send_message` may carry up to 5 `attachments` (10 MB
  each), downloaded with the agent bearer token. Images go to the model as
  OpenCode file parts (data URL + mime); other files are written to
  `<workspace>/.preloop/attachments/<id>-<name>` and referenced by path in
  the prompt text.
- **Progress.** `turn_completed {final_text}` when a turn ends and
  `waiting_input {reason: "permission" | "question", text}` when the agent
  blocks on an approval or a question.
- **Approval scope.** An approval with `scope: "session"` or `"always"` is
  answered with OpenCode's `always` reply (allowed for the rest of the
  session); `always` rules are also kept server-side.
- **Status events.** Every command emits a `command_result` frame on success
  (which the backend accepts as the command ack) or `command_error` on
  failure, mirroring the other runtime plugins. Replayed `message_id`s are
  acknowledged as completed duplicates without re-executing.

Presence also lists `capability_ids`, limited to what works with the current
client and config: `send_text_prompt`, `target_existing_session`,
`queue_prompt`, `attachments_image`, `attachments_file`, `interrupt`,
`set_model` / `set_mode` (when the catalog loaded), `start_new_session`
(sidecar only) and `approval_scope_session` / `approval_scope_always` (when
approvals are on). Voice, takeover and release are not offered.

### Headless sidecar

Without a window open, the sidecar keeps OpenCode reachable from Preloop:

```bash
node <package>/dist/index.js run --config ~/.config/opencode/opencode.json
# alias: preloop-opencode-plugin sidecar --config ~/.config/opencode/opencode.json
```

`preloop opencode sidecar run` installs and supervises this as a
launchd/systemd service. It runs in the foreground, logs to stdout, exits 78
on a fatal config error, and exits 75 when it should be restarted after a
plugin update (same maintenance socket protocol as the Claude sidecar, at
`~/.preloop/opencode-control.sock.update`).

It reads the same `preloop.control` block as the plugin, then starts
`opencode serve --hostname 127.0.0.1 --port <free port>` (with
`PRELOOP_OPENCODE_SIDECAR_CHILD=1`, so the plugin loaded inside that server
gates tools and bridges approvals but does not open its own Agent Control
connection), and drives it over the HTTP API and `/event` stream. Inputs:

| Setting | Env override | Default |
| --- | --- | --- |
| `--config <path>` | `PRELOOP_OPENCODE_CONTROL_CONFIG` | `~/.config/opencode/opencode.json` |
| `opencode_server_url` / `--server-url` | `PRELOOP_OPENCODE_SERVER_URL` | spawn a server |
| `opencode_server_port` / `--port` | `PRELOOP_OPENCODE_SERVER_PORT` | a free port |
| `opencode_bin` | `PRELOOP_OPENCODE_BIN` | `opencode` |
| `workspace_root` | `PRELOOP_OPENCODE_WORKDIR` | home directory |

When attaching to a server you started yourself, start it with
`PRELOOP_OPENCODE_SIDECAR_CHILD=1` (otherwise its plugin claims the
connection as a window), or set `PRELOOP_OPENCODE_SIDECAR_BRIDGE=1` on the
sidecar if that server does not load the plugin, so the sidecar bridges
approvals itself.

**Working directory.** A prompt with a `working_directory` runs its session
in that directory (`?directory=` on every OpenCode call for the session).
The directory follows the same rules as the Codex sidecar. It must be
absolute and must not be the filesystem root, your home directory or a
credential directory. It must also be authorized for writing in
`~/.preloop/runner.json` (`preloop runner dirs add <path>`). Without that
file it must be inside `workspace_root`. OpenCode publishes a session's
events only on its own directory's `/event` stream. So the sidecar opens a
stream per directory (up to 32) before it creates or prompts the session.
It validates the default directory when starting a session and keeps that
session in the same directory for follow-ups. The first prompt supplies the
native session title. Remote prompts return their assistant reply after the
turn, and follow-ups sent while it runs queue in order.
Turns there report `session_progress` like any other: `turn_started`,
`tool_start`/`tool_end`, `assistant_delta`, `waiting_input` and
`turn_completed`.

**One connection at a time: the window wins.** Each connected OpenCode window
writes `~/.preloop/opencode-windows/<pid>.json`. While any live window lock
exists the sidecar closes its Agent Control socket, and it reconnects within
a few seconds after the last window exits (stale locks are removed by pid
check). A window renders turns live, so steering goes through it when one is
open.

Remote steering can be disabled entirely by setting
`remote_control_enabled: false`; presence then advertises `text: false` and
`interrupt: false`, and steering commands are rejected while tool approvals keep
working. Capabilities are advertised truthfully: `text: true` only when the SDK
client exposes `session.chat` or `session.prompt`, and `interrupt: true` only
when `session.abort` is available.

### A note on OpenCode's plugin API

OpenCode documents a typed `permission.ask` hook, but as of 2026 the
permission system never triggers it (see anomalyco/opencode issues #7006
and #9229). The supported surface, used here, is the generic `event` hook
with `permission.asked` / `permission.replied` events plus an SDK reply,
which is the same integration path OpenCode's own ACP bridge uses.

## Install

The plugin is distributed via npm only (there is no OpenCode marketplace
listing). Add the package to `plugin` in your OpenCode config:

```json
{
  "$schema": "https://opencode.ai/config.json",
  "plugin": ["@preloop-ai/opencode-plugin"]
}
```

Or drop a shim into `.opencode/plugins/preloop.ts`:

```ts
export { PreloopPlugin as default } from "@preloop-ai/opencode-plugin";
```

## Configuration

Written by `preloop agents onboard OpenCode --approvals` under
`preloop.control` in `~/.config/opencode/opencode.json` (the CLI keeps its
MCP server entry in the legacy `~/.config/opencode/config.json`; OpenCode
also reads `opencode.json`, which is where this block lives):

```json
{
  "preloop": {
    "control": {
      "runtime": "opencode",
      "protocol": "preloop.agent_control.v1",
      "control_ws_url": "wss://example.preloop.ai/api/v1/agents/control/ws",
      "bearer_token": "<durable runtime token>",
      "runtime_principal_id": "<principal id>",
      "permission_check_url": "<optional; overrides the derived permission-check endpoint>",
      "session_reference": "<optional default session>",
      "tool_approval_enabled": true,
      "native_tool_approvals": "on",
      "safe_read_auto_allow": true,
      "tool_approval_fail_open": false,
      "approval_timeout_ms": 310000,
      "remote_control_enabled": true,
      "turn_timeout_ms": 300000
    }
  }
}
```

Set `PRELOOP_OPENCODE_CONTROL_CONFIG` to point at an alternative config file.

`native_tool_approvals` gates the `tool.execute.before` interception: `"off"`
disables it (the `permission.asked` bridge keeps working); unset or any other
value enables it. `preloop agents onboard OpenCode --approvals` writes `"on"`
and `preloop agents offboard OpenCode` removes the block and the `plugin`
entry. `safe_read_auto_allow` (default `true`) lets read-only shell commands
run without a round trip, including `cat`/`head`/`tail` of secret files
(`.env`, SSH keys, cloud credentials). Set it to `false` to send those
through Preloop too. The OpenCode `read` tool is not covered by this
shortcut and still goes to the backend.

`permission_check_url` is optional: when unset, the plugin derives
`<origin>/api/v1/agents/permission-check` from `control_ws_url`. Set it when a
proxy or non-standard deployment serves the permission-check endpoint at a
different URL.

## Manual Test Without Preloop CLI

```bash
npm install -g @preloop-ai/opencode-plugin
# add {"plugin": ["@preloop-ai/opencode-plugin"]} to ~/.config/opencode/opencode.json
preloop-opencode-plugin verify --config ~/.config/opencode/opencode.json
preloop-opencode-plugin run --config ~/.config/opencode/opencode.json
```

`verify` checks the configuration; it does not prove that OpenCode loaded
and invoked the plugin. Start `opencode`, check its logs for plugin load
errors, then test a scoped deny rule against canonical tool `Write` and a
synthetic file path. Confirm the tool reports `Preloop denied Write` and the
file remains absent. A matching policy deny need not create a human approval
prompt. Restore the temporary rule after the test.

The package root exposes only the plugin factory through `dist/plugin.js`.
OpenCode treats every root export as a factory, so implementation classes and
singleton objects stay in the internal `dist/index.js` module.

## Development

```bash
npm install
npm run build   # tsc -> dist/
npm test        # builds, then runs node --test against dist/
npx tsc --noEmit
```

### Operator notes

On OpenCode 1.18.32 the `experimental.chat.system.transform` plugin hook carries
pending operator notes before each model request, including requests with no
preceding tool call. It registers the native session, appends the rendered text
to the existing system context, then acknowledges the deferred claim. Failed
acknowledgments are retried before the next pull without inserting the previous
block twice. Note delivery fails open and does not change tool approvals.
`session.deleted` reports an authoritative session end; `session.idle` is
resumable and does not end receipts. Process exit has no verified plugin event,
so managed termination or the note TTL still applies when no end is observed.
Native tool approval hooks do not claim notes because they cannot insert model
context. Gateway routing remains another supported delivery point.
