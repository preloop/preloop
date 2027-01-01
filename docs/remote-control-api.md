# Remote control API contract

Status: contract for the remote control parity work. Web console, iOS and
Android clients build against this document. Every endpoint lives under
`/api/v1` and uses the normal bearer authentication. Fields marked *new* are
added by this work; everything else already exists and keeps its shape.

The contract applies to every controllable agent kind (`claude_code`, `codex`,
`opencode`, and the others listed by `control_capabilities`). Clients never
branch on agent kind; they branch on capabilities.

## 1. Agent capabilities

`GET /api/v1/agents` and `GET /api/v1/agents/control` return, per
agent:

| Field | Type | Notes |
| --- | --- | --- |
| `control_capabilities` | `string[]` | Built from what the agent's plugin reports in its `hello`/`capabilities` event, intersected with what the server supports. No hardcoded list. |
| `control_online` | `bool` | A control channel is connected now. |
| `control_offline_reason` | `string \| null` | *new*. `null` when online. Otherwise one of `agent_inactive`, `not_installed`, `never_connected`, `sidecar_stopped`, `disconnected` (OpenCode reports `sidecar_stopped` only when neither an OpenCode window nor its headless sidecar is connected). Clients must show unknown values as-is. Clients show it next to the agent and in Talk. |
| `control_models` | `{id, label}[]` | *new*. Models the plugin reports as selectable, at most 50. The current model is always included and listed first, even when the plugin reports it past the 50th entry. Empty when `set_model` is not a capability. |
| `control_modes` | `{id, label}[]` | *new*. Modes (for example `default`, `plan`, `accept_edits`, `full_auto`) the plugin reports. |
| `control_current_model` | `string \| null` | *new*. Model the plugin reports as active. |
| `control_current_mode` | `string \| null` | *new*. Mode the plugin reports as active (presence key `current_mode`). `null` until the plugin reports one; clients then rely on `mode_changed`. |

Capability ids (a client shows a control only when its id is present):

`send_text_prompt`, `send_voice_transcript`, `target_existing_session`,
`start_new_session`, `interrupt`, `request_takeover`, `release`,
`queue_prompt`, `set_model`, `set_mode`, `attachments_image`,
`attachments_file`, `approval_scope_session`, `approval_scope_always`.

When the plugin has not reported yet (old plugin), the server falls back to
the minimal set `send_text_prompt`, `target_existing_session`,
`queue_prompt`. `queue_prompt` is always present. `approval_scope_session`
and `approval_scope_always` are added by the server for every
control-enabled agent, because the server enforces them.

## 2. Prompts: always a prompt, never a note

`POST /api/v1/agents/{agent_id}/control/prompts` (body unchanged:
`message`, optional `runtime_session_id`/`session_reference`, *new* optional
`attachment_ids: string[]`).

Response (202) adds *new* `delivery: "immediate" | "queued"`:

- `immediate`: the agent is idle and online; the prompt starts a turn now.
- `queued`: a turn is running, or the agent is offline. The prompt is stored
  and delivered in order when the turn ends or the agent reconnects.
  `queue_position` (*new*, 1-based) and, when offline,
  `control_offline_reason` are set. While no sidecar is connected the server
  does not know its features, so an offline agent never answers "the
  sidecar needs an update"; that 409 only comes from a connected sidecar that
  lacks a feature. Clients show one offline state ("Offline. Your message
  is sent when the agent reconnects"), not one banner per reason.

`note_id` is always `null` from this endpoint. A follow-up typed into Talk is
never converted into a note. The only errors are 4xx for an agent that cannot
be controlled at all (`409 control_unsupported`) or invalid input.

Queued prompts:

- `GET /api/v1/agents/{agent_id}/control/queue?runtime_session_id=` *new*
  returns `{items: [{command_id, runtime_session_id, text, created_at, position}]}`.
- `DELETE /api/v1/agents/{agent_id}/control/queue/{command_id}` *new* cancels
  a queued prompt that has not been delivered (204; 409 if it already left
  the queue).

## 3. Session commands: model and mode

`POST /api/v1/agents/{agent_id}/control/commands` with *new* command types:

```json
{"type": "set_model", "runtime_session_id": "…", "model": "<id from control_models>"}
{"type": "set_mode",  "runtime_session_id": "…", "mode":  "<id from control_modes>"}
```

202 with the usual `AgentControlCommandResponse`. Applied before the next
turn if a turn is running. The result arrives as a `session_progress` event of
kind `model_changed` / `mode_changed`.

## 4. Attachments

`POST /api/v1/agents/{agent_id}/control/attachments` *new*, multipart field
`file`. Images (`image/png`, `image/jpeg`, `image/gif`, `image/webp`) need
`attachments_image`; anything else needs `attachments_file`. Limit 10 MB per
file, 5 files per prompt. Returns
`{attachment_id, filename, content_type, kind, size}` (`kind` is `image` or
`file`). Pass the ids in
`attachment_ids` on the prompt. Unused attachments expire after 24 hours.

`GET /api/v1/agents/{agent_id}/control/attachments/{attachment_id}/preview`
*new* serves an attached image to a signed-in viewer of the agent's sessions
(the viewer's own bearer token, permission `view_runtime_sessions`), for the
thumbnail under a sent prompt. Images only, with the stored `content_type`
(`image/png`, `image/jpeg`, `image/gif` or `image/webp`). It returns 404 for a
file that is not an image, an unknown or another account's attachment, or one
that has expired (24 hours after upload); clients then show the filename.

## 5. Approvals with scope

`POST /api/v1/approval-requests/{request_id}/approve` accepts *new*
`scope: "once" | "session" | "always"` (default `once`):

- `once`: this call only.
- `session`: every later call of the same tool is auto-approved for the rest
  of this runtime session.
- `always`: every later call of this tool on this agent is auto-approved;
  listed by `GET /api/v1/agents/{agent_id}/approval-grants` and revoked with
  `DELETE /api/v1/agents/{agent_id}/approval-grants/{grant_id}`.

Both are tool-wide. They are refused (400) for questions and notes, for
requests without an agent (or, for `session`, without a session), and for a
request raised by a rule on the call's arguments; such a rule is also never
satisfied by an existing grant. Clients offer the buttons only where they
apply.

On a route that needs several approvers, each vote carries its own scope and
the narrowest one counts. The approval stands for later calls only when every
required approver chose it; otherwise the call is approved once, and
`approval_scope` in the answer says so. While the request waits for more
votes, `scope_limit` names the widest scope still possible, so a client can
hide the rest. A grant that fewer people chose than the route now requires
does not apply, and the next call asks.

`deny` is unchanged. A client offers `session`/`always` only when the agent
has `approval_scope_session`/`approval_scope_always`.

## 6. Live session stream: `session_progress` with `seq`

Account WebSocket topic `session_progress`, payload per event:

```json
{"runtime_session_id": "…", "seq": 1042, "kind": "assistant_delta", "…": "…"}
```

- `seq` is assigned by the server, per runtime session, strictly increasing
  by 1. A gap means the client missed events.
- Kinds: `turn_started`, `turn_completed`, `assistant_delta`, `status_title`,
  `tool_start`, `tool_end`, `usage`, *new* `waiting_input`, `prompt_queued`,
  `prompt_dequeued`, `model_changed`, `mode_changed`, `file_edit` (carries
  `path` and a unified `diff`, capped at 64 KB); `diff_truncated: true` when cut).
- Client-facing fields: `tool_start` and `tool_end` carry `call_id` (pair
  them by it), `tool_name` and `status`; `turn_completed` carries `final_text`;
  `waiting_input` carries `reason` and `text`; `prompt_queued` and
  `prompt_dequeued` carry `queued_command_id` and `position` (`prompt_dequeued`
  adds `reason: sent|cancelled`). A top-level `command_id` on an event always
  means the command whose turn is running.
- Resume: `GET /api/v1/runtime-sessions/{id}/progress?after_seq=N` *new*
  returns `{runtime_session_id, events: [...], latest_seq, reset}` for events after `N` still in the
  replay window (last 2000 events or 1 hour). If `N` is older than the
  window the response has `reset: true` and the client reloads the thread.

Clients: keep `last_seq` per session; on reconnect or on a gap, call resume.

## 7. Push notifications

New categories, same payload shape as `APPROVAL_REQUEST` (APNs `category`,
FCM `data.category`), with `managed_agent_id` and `runtime_session_id` for
deep-linking into Talk:

| Category | When |
| --- | --- |
| `TALK_TURN_FINISHED` (`talk_turn_finished`) | A turn started from a remote client finished. (Suppressing it while the user is viewing the session is not implemented yet; clients should drop a push for the session already on screen.) Body: first line of the final reply. |
| `TALK_WAITING_INPUT` (`talk_waiting_input`) | The agent is blocked on the user (question, plan approval) outside the approval-request flow. |

Users can switch each category off in notification preferences.

## 8. Sessions across agents

`GET /api/v1/agent-sessions?status=live|recent|all&limit=50&cursor=` *new*

```json
{"items": [{
  "runtime_session_id": "…", "managed_agent_id": "…", "agent_kind": "codex",
  "agent_name": "…", "title": "…", "live": true, "status": "running|waiting_input|idle|ended",
  "last_activity_at": "…", "latest_seq": 1042, "queued_prompts": 0,
  "control_online": true, "control_offline_reason": null
}], "next_cursor": null}
```

Live sessions first, then recent ones (last 7 days) by `last_activity_at`
descending. `managed_agent_id` is `null` when the session's agent no longer
exists (its `control_offline_reason` is then `not_installed`); clients must
accept that row rather than fail the page. Only conversations are listed: a session with no prompt, reply
or transcript row (an agent's onboarding or presence session) is left out.
`title` is the session title, or, when it has none, the first line of the
first prompt (at most 120 characters). `status` is `ended` only when the
session cannot take another prompt: a Claude Code or Codex session whose
process exited (for example because its sidecar restarted) is resumed by the
next prompt and is listed as `idle`. `cursor` is the opaque `next_cursor` from the previous page.
`managed_agent_id=` limits the list to one agent (404 when it is not the
caller's); with it, `status=all` also reaches past the 7-day window, so
`status=all&limit=1&managed_agent_id=…` is that agent's latest conversation. This is the
sessions-first home for mobile and web.

## 9. Session timeline rows

Clients render the thread from the session's activity rows
(`activity_type: "agent_control_message"`, `items[]` of the session detail).
Render by `metadata.role` and `metadata.kind`, never by `title` alone:

| Row | `metadata` | `title` | Render as |
| --- | --- | --- | --- |
| Prompt typed in Talk | `kind: "operator_command"`, no `role` | `Operator message` | User bubble. `status` `queued`/`pending` or `prompt_delivery: "queued"` means it waits behind the running turn. |
| Agent reply | `role: "assistant"`, `source: "agent_control_result"` | `Assistant message` | Assistant message. Stored once per turn. |
| Text the agent wrote between tool calls | `role: "assistant"`, `source: "agent_control_progress"` | `Assistant message` | Assistant message. |
| Interrupt | `kind: "interrupt"` | `Interrupted` | One "Interrupted" divider, never a bubble. |

A prompt row that carried files has
`metadata.attachments: [{attachment_id, filename, content_type, kind, preview_url}]`.
`kind` is `image` or `file`; `preview_url` is the relative preview path above
for images and `null` for files. Load it from the same origin with the
viewer's token and show the filename when it fails.

Not stored any more: the streamed copy of the final reply (the server drops
progress rows that repeat the reply when the result arrives), the
turn-summary line ("Turn completed in N ms; tokens: N"; still broadcast to
live viewers as a `command_progress` of kind `summary`), and the runtime's
"interrupted" acknowledgement of an interrupt (a partial reply returned on
interrupt is kept as an agent reply). Sessions recorded before this
change may still hold such rows.

## 10. Plugin wire (server <-> claude/codex/opencode plugins)

- Presence `capabilities` frame (and the `session_mode` frame when the values
  change) carries `capability_ids: string[]` (section 1 ids the plugin
  supports), `models: [{id,label}]`, `modes: [{id,label}]`,
  `current_model: string|null` and `current_mode: string|null`. The server
  builds `control_capabilities` from `capability_ids`; the older `capabilities` dict stays for old servers.
- Model and mode: the server sends `{type:"command", name:"set_model"|"set_mode",
  message_id, payload:{runtime_session_id, model|mode}}`. The plugin answers
  with `command_ack` and `command_result`, then emits `model_changed {model}` or
  `mode_changed {mode}`.
- Prompts are always forwarded. A plugin accepts a prompt during a running
  turn, queues it locally (or injects it into the turn when the runtime allows),
  and emits `prompt_queued {command_id, position}` and later
  `prompt_dequeued {command_id}`. It never answers `turn_in_progress`.
- Attachments: the prompt payload carries
  `attachments: [{attachment_id, filename, content_type, size, url}]`. The
  plugin fetches `url`
  (`GET /api/v1/agents/{id}/control/attachments/{attachment_id}/content`) with
  its agent token. Images go to the model as images; other files are written
  to the workspace and referenced by path.
- Approvals: the decision the hook or plugin reads includes
  `scope: once|session|always`. The server enforces session and always scopes
  on the hook path; a runtime-native approval maps `session` to its own
  session-wide accept.
- Progress kinds from plugins: `turn_completed {final_text}` and
  `waiting_input {reason: "question"|"plan_approval"|"permission", text}`.
