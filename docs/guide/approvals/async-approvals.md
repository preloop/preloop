# Async Approvals

Editions: Preloop, Preloop Cloud, Preloop Enterprise. Unless stated otherwise, everything on this page ships in open-source Preloop.

Reference-only approvals have different replay and original-argument rules.
See [Sensitive-data handling](../sensitive-data.md#reference-only-records-and-verification)
before enabling asynchronous replay for sensitive tool calls.

An async approval gives a person time to answer without keeping one tool call
open for the entire approval window. A quick decision can reach the agent in
the same call.

---

## Overview

A blocking MCP call waits up to the route’s `blocking_wait_seconds` (default
and maximum 100 seconds). While waiting, Preloop sends progress notifications to clients
that supply a progress token. Clients decide whether progress extends their
timeout. Set the blocking limit below your client’s timeout to allow time for
the response to arrive.

If the request is still pending at the limit, a replayable call returns the
same polling instructions as an async call. The approval keeps its original
deadline. Gates that require the live original call, including held content,
continue to require that caller. Managed flows can also park for a decision.

With **async approval mode**, a replayable MCP call waits up to **40 seconds**
or the route’s `blocking_wait_seconds`, whichever is shorter. If approved
during that wait, the call runs and returns its result. Otherwise an open
request returns `pending_approval` and a `request_id`. Each
`get_approval_status(request_id)` check on that open request can wait for
the same short period, up to the original deadline. Both waits send progress
when the client supplies a progress token.

This short wait does not change parked flows, restricted runtimes, questions,
file-only requests or gates that require the original caller.

```
Agent ──▶ call tool ──▶ Preloop returns {status: "pending_approval", request_id: "..."}
Agent ──▶ get_approval_status(request_id) ──▶ {status: "pending", remaining_seconds: 280}
Agent ──▶ get_approval_status(request_id) ──▶ {status: "approved", tool_result: {...}}
```

---

## Configuration

### Via Policy YAML

Enable async approval on an approval route:

```yaml
version: "1.0"
metadata:
  name: async-deploy-review

approval_routes:
  - name: "deploy-review"
    timeout_seconds: 600
    approvals_required: 1
    async_approval: true
    wake_after_approval: true

tools:
  - name: "bash"
    source: mcp
    approval_route: "deploy-review"
    conditions:
      - expression: "args.command.contains('deploy')"
        action: require_approval
```

### Via Web UI

1. Open **Inbox → Approval routes** (Classic: **Audit → Approvals → Approval routes**) and edit a route or choose **Create route** (Classic: **New route**)
2. Turn on **Enable Async Approvals**
3. Choose **Review routing**, then **Save route**. In Classic, choose **Create route** or **Save Changes**.

In either console, **Wake the asking session on this route** controls one
route. **Allow session wake across the account** saves immediately and can
disable waking for every route. Both switches default to on. The server
checks both settings again when a person decides. Turning either off keeps
polling available.

An MCP endpoint alone cannot wake a client. To add the Preloop MCP entry,
approval hooks and remote control, run the command for your client, then
restart it.

```bash
preloop agents onboard codex-cli --level native --agent-control
preloop agents onboard claude-code --level native --agent-control
```

In Codex, review and trust the Preloop hooks in `/hooks`. For Claude Code,
use an up-to-date Preloop CLI so its permission hook reports the tool use ID.
Keep Claude Code running or enable `preloop claude sidecar enable`. See
[Remote control sidecars](../cli.md#remote-control-sidecars). Older clients
can keep polling. A missing or ambiguous session identity leaves the request
unlinked.

---

## Polling Flow

### 1. Tool Call Waits Briefly

Wait for the original response on synchronous routes. Restricted runtimes
also wait inline for registry approvals and when the polling builtin is hidden.
Only start polling when the original call returns `pending_approval`, as in
this example.

```json
{
  "status": "pending_approval",
  "request_id": "8f14e45f-…",
  "message": "To be notified, call get_approval_status(request_id='8f14e45f-…', wake_url='<your HTTPS webhook>') once and collect the result with get_approval_status when notified, or use a timer with get_approval_status.",
  "poll_interval_seconds": 15,
  "timeout_seconds": 600,
  "channels": ["email", "mobile_push"]
}
```

Note the agent-facing status string is `pending_approval`; on subsequent polls the stored request status is `pending`.

A script does not have to read that text. The same result carries the pending
state in the metadata where decided calls carry their decision,
`_meta["preloop.dev/approval-outcomes"]`:

```json
[
  {
    "required": true,
    "request_id": "8f14e45f-…",
    "status": "pending",
    "poll_tool": "get_approval_status",
    "poll_interval_seconds": 15,
    "timeout_seconds": 600
  }
]
```

If any entry has `status: "pending"`, the call has not run. In both responses,
`timeout_seconds` is the remaining answer window, including after a blocking
call hands off. The request keeps the same deadline across polls and retries.

### 2. Agent Polls for Decision

**If your agent can watch a webhook**, start watching a private HTTPS URL
and register it once with the original credential and session. For example,
after a tool returns pending, call `get_approval_status` with these arguments.

```json
{
  "request_id": "8f14e45f-ea15-4f69-9a7d-9e3be70a9000",
  "wake_url": "https://example.com/hooks/approval-ready"
}
```

Registration returns `{"wake":"registered"}` with collection instructions.
It never runs the held call. The first registration wins. Approval, decline,
expiry or cancellation makes a single notification due on the next outbound
worker pass, even if the request was already closed. The POST body contains
only these two fields.

```json
{"request_id":"8f14e45f-ea15-4f69-9a7d-9e3be70a9000","status":"decided"}
```

Return a 2xx response promptly. Deduplicate by the `Idempotency-Key` header.
A lost response or worker restart can cause another attempt with the same key,
up to four attempts in total. When notified, call `get_approval_status` with
just the original `request_id` to collect the result. Never resubmit the tool.
Both consoles show the subscription and its delivery receipt on the request.
Delivery means the receiver accepted the POST. The agent still has to collect.

Agent webhooks are enabled by default because only the requester can opt in
and only a public HTTPS destination can receive this minimal message. Preloop
checks DNS at registration and on every attempt, pins the checked address,
ignores redirects and response bodies, and erases the encrypted URL after
delivery or final failure. Each account can start 10 registrations per minute
and have 50 outstanding. The same account and route switches described above
control both webhooks and session wake (`wake_after_approval`). Either switch
blocks registration and queued deliveries. For requests routed to the member
who asked, the original approval route’s setting still applies.

A registered webhook takes the place of a remote session prompt. If the
session has already claimed delivery, registration is unavailable. Use
`get_approval_status` without `wake_url` to check the decision.

**Without a webhook**, or if registration fails, use a timer and call
`get_approval_status(request_id)` with the original credential and session.
Keep the turn open if the client cannot schedule a later check. For longer
waits use the latest `poll_interval_seconds`. Check every 15 seconds for the first five minutes
from creation, every minute through the first hour, then every five minutes.
Make a final check at the deadline if the decision is still pending. If the
agent stops polling, approval alone does not run the tool. A client without
the status tool needs an operator to check the request.

If the caller disconnects while it waits, the call does not run on its own. The
request stays open, says that the caller disconnected, and the call runs when
the agent polls with the `request_id`. An identical call from the same agent and session,
with the same tool, arguments and route, joins the open request instead of
creating a second one, and the approved call runs once. This holds for one
hour after the approval. A call that differs in any of these asks for its own
approval. When an agent's key is replaced, the agent's new key can poll the
requests that its old key made. No other key can.

Restricted runtimes receive their own status and, on completion, the stored
result or execution error. The pending message omits approver identities and
the status response has an empty event list. Other clients can receive a
timeline like this one.

```json
{
  "request_id": "8f14e45f-…",
  "status": "pending",
  "tool_name": "bash",
  "events": [
    {"timestamp": "2026-07-17T20:00:01Z", "type": "notification_sent", "detail": "…"}
  ],
  "remaining_seconds": 280
}
```

`remaining_seconds` is present only while the request is pending. Once any approver has voted, `approvals_received` is included.

### 3. Human Decides

The human approves or declines via mobile app, email, Slack, or web UI.
New routes enable **One denial closes the request**. Existing routes
keep their voting rule until edited. With this setting off, one of two named
approvers can decline while a request needing one approval stays pending.
The poll response includes `decline_count`, and the console shows the voter
who can still act. A route configured to approve at timeout always lets
a decline stop the request.

After handoff, the call runs on a status check that sees approval. Until
then the new console shows **Approved, not run yet**, and API responses for the
request carry `awaiting_poll: true`.

An approver can [change the arguments](correct-a-call.md) before approving. The
poll then runs the changed call, and its answer says what changed.

In the console, an approval from the Inbox or a request's page is held for five
seconds, with **Undo** beside it. The server has no decision until then, so
nothing runs and nobody is told. Leaving or closing the page sends the approval
at once. If the browser crashes in those seconds, the request stays open. A
denial is sent at once, and so is an approval of a request that is about to
expire. Approvals from a phone, a notification, Slack or the command line, and
approvals by a rule or a timeout, are never held.

### 4. Agent Receives Result

On the next poll after approval, the tool executes and the response includes its result:

```json
{
  "request_id": "8f14e45f-…",
  "status": "approved",
  "tool_name": "bash",
  "events": [
    {"timestamp": "2026-07-17T20:02:15Z", "type": "vote", "detail": "…", "comment": "Looks good, ship it."}
  ],
  "approvals_received": 1,
  "tool_result": {
    "text": "Deployment completed successfully."
  }
}
```

Approver comments appear as `comment` entries in the event log. If declined, `status` is `"declined"` and no `tool_result` is present. If a concurrent poll is already executing the tool, the response reports `status: "executing"`: poll again for the cached result. If execution failed, the poll returns `tool_execution_error` instead of re-running the tool.

---

## State Transitions

```
┌─────────┐
│ pending  │──── human approves ───▶ approved ──▶ tool executes ──▶ result cached
│         │──── human declines ───▶ declined
│         │──── request cancelled ─▶ cancelled
│         │──── timeout reached ──▶ expired
└─────────┘
```

| State | Description |
|-------|-------------|
| `pending` | Waiting for human decision (reported as `pending_approval` in the initial tool response) |
| `approved` | Human approved; tool result available |
| `executing` | Computed status while another poll is running the approved tool: poll again |
| `declined` | Human declined; tool not executed |
| `cancelled` | Request was cancelled or [dismissed](#dismiss-a-request-without-deciding-it); tool not executed |
| `expired` | Timeout reached without a decision, or the session that asked ended |

**Idempotency:** Once a tool result is cached on an approved request, subsequent polls return the same cached result without re-executing the tool.

---

## What a decision does next

A decision is worth taking only when something can use it. When a person
approves, declines or answers, Preloop continues the work that was waiting.
This applies to MCP calls handed off for polling, native tool approvals,
`ask_user` questions and questions from supervised workers. The Inbox item says what will happen
before the person decides.

### Continuation actions

The first action that applies is the default. The others are offered as
alternatives.

| Order | `action` | When it applies |
|---|---|---|
| 1 | `reply` | The session that asked is still waiting or running. It reads the decision itself. |
| 2 | `prompt` | An MCP call returned polling instructions and the turn ended. Remote control can prompt the idle session that asked. |
| 3 | `prompt_parent` | A worker asked, and the session that started it can take a prompt now without anybody typing. |
| 4 | `resume` | The session that asked has ended, has its own harness session id and a recorded start directory, and its agent's Agent Control plugin runs on the same machine. |
| 5 | `start` | The session cannot be resumed, but its agent can start a new session in the same directory. The first prompt holds the task, the question or call, and the decision. |
| 6 | `hold` | Nothing can start now. The decision is kept, and the item says for whom and until when. |

For a managed MCP call, a working or polling session receives no extra
prompt. A prompt or resume after approval tells the same session to call
`get_approval_status(request_id=...)` to run the approved call and collect
its result. Never resubmit the tool call. A decline tells the session to
continue without the call and includes the reason when the route allows it.
If the client has only an MCP endpoint, the request explains how to set up
remote control and the client must keep polling.

Approve and decline both continue the work, with or without a comment. A
declined call is not run: the session is told so and goes on without it. Only
**Dismiss** continues nothing. A dismissed, expired or cancelled request never
resumes or starts a session.

Text that an agent wrote is quoted in the prompt as agent text. The person's
comment or answer is kept apart from it. When the person left no comment, the
prompt says that there was none.

### See and choose what happens

An open item carries the plan as `if_decided`. It is on the waiting rows of
`GET /api/v1/console/inbox` for a reader who may decide them, and on
`GET /api/v1/approval-requests/{id}` while the request is pending:

```json
{
  "action": "resume",
  "session_id": "5b0c6c0e-0000-4000-8000-000000000001",
  "name": "docs",
  "host": "example-host",
  "reason": "The session that asked has ended and is resumed.",
  "until": null,
  "alternatives": [
    {"action": "start", "session_id": null, "name": "Example agent"},
    {"action": "hold", "session_id": null, "name": "Record only"}
  ]
}
```

The last alternative is always **Record only**. To choose an alternative, send
`continue_with` with the decision:

```http
POST /api/v1/approval-requests/{id}/approve
{"comment": "Use the staging branch", "continue_with": {"action": "start"}}
```

`continue_with` takes an `action` and, where the item names one, a
`session_id`. Without it the default is used, so a one-tap Approve or Decline
does what the item showed. `{"action": "hold"}` means record only: the decision
is stored and nothing is sent, queued, resumed or started. A value the item does
not list is refused with HTTP 422. `/approve`, `/decline` and `/decide` all
accept it.

### The receipt

The response of a decision carries a `continuation` receipt, and so does every
later read of the request:

| Field | Meaning |
|---|---|
| `action` | The action Preloop took |
| `session_id`, `name`, `host` | The session and machine it was done for, when there is one |
| `state` | `sent`, `queued` (it waits for a machine, a turn or a later session), `started` or `failed` |
| `reason` | Why, in words a person can read |
| `fallback_from` | The actions that were tried first and failed |
| `until` | For `hold`: when the kept decision stops waiting |

A resume that fails can fall back to `start` once if the plan offers it.
A handed-off MCP call belongs to the original session, so it never starts a
replacement. The same restriction applies to chat buttons. If no session can start either, the
receipt becomes `hold` and names both failed actions in `fallback_from`. The
decision itself stays as the person took it.

A request is continued exactly once. It is claimed before anything is sent. A
repeat, a retry or a second person gets HTTP 400 with `detail` and, when the
first decision continued the work, the first receipt under `continuation`.
Nothing is sent again.

### A late approval allows one call

The CLI permission hook holds a native call for up to 9 minutes 30 seconds,
or until the request closes. A shorter host budget takes precedence. The
Claude Code MCP permission prompt has a separate 25-second default wait.
When a hook or prompt reports pending, follow the same polling schedule.
A status check only reports the decision for these calls. After approval the
agent must repeat the exact call in its session. The MCP permission prompt
can collect its decision for ten minutes after approval.

For a native hook with a managed session, the call cannot run by itself. The
approval then allows the exact call that was shown, once:

- the same tool with the same arguments,
- from the same agent and the same session,
- within one hour of the decision.

A call with changed arguments asks again. So does a second use, a call after the
hour, and a call from another session. A new session that replaces the ended one
(`start`) asks again as well, because the approval was for the earlier session.
An emergency stop, a rule that now denies the call and a revoked agent
credential all win over the approval: they are checked first.

Choosing **Record only** stores the approval without allowing the call. A
declined call is never allowed later.

### Who may resume or start a session

A decision resumes or starts a session only for a signed-in person who could
already start a session of that agent: they hold the permission to send prompts
to agents, may see the agent and the session, and are the agent's owner or the
owner allows others to start its sessions (`others_may_start_sessions`).
Resuming goes through the same check. When the person may not, their decision is
still recorded, `if_decided` is `hold`, and its `reason` says why.

A Slack or Mattermost button can prompt or resume only the session that
asked. Preloop rechecks the linked member, active account, visibility,
permission to prompt and owner consent when the deciding vote arrives.
The updated message reports delivery or why the decision was kept.

Chat commands, one-time links, batch decisions, agent keys and flow credentials
never prompt, resume or start a session. A caller that is still waiting reads
such a decision as before. Otherwise it is kept, and a late approval of a native
call still allows that exact call once in its own session.

Sending a decision to a session that is still open, as a prompt or a note,
needs the same permission to send prompts to agents. Without it the decision is
kept and the item says why.

A decision that nobody took continues nothing: an approval by timeout or by a
bypass, or a decision by an AI reviewer. That stays true when a person presses
a button a moment after the timeout approved.

### What the session is told

The session that continues reads the call as it was shown, the decision, and
the person's comment. Three cases are kept apart in its prompt:

- Text the person typed with the decision is given as their own words.
- Text that Preloop recorded for them, such as the label of a chat button or a
  reason picked from a list, is given as recorded, not as typed.
- When the approval route hides comments from the agent
  (`expose_comment_to_agent` is off), the session is told that a comment exists
  and is not shown. A waiting caller already reads comments this way.

An answer to a question is the thing that was asked for, so it is always given.

Nothing crosses an account, and a worker is only resumed or restarted on the
machine it ran on. See [Spawning workers](../spawning-workers.md#answer-a-workers-question).

### Flow runs and ended sessions

Flow runs keep their own rules. A parked run resumes with the decision as
before, and a finished run is not started again by a late answer. Their items
carry no `if_decided`.

The same holds for an item whose agent asked only for a record of the answer
(`continuation.mode` is `record`). The agent does not wait for it, so the
answer is stored and nothing is sent, resumed or started.

When a session ends, Preloop closes the native calls its permission hook left
waiting, with the reason that the session ended. A call stays open only while a
decision could still resume the session or start a new one in its place.

---

## Dismiss a request without deciding it

A request can outlive its use. **Dismiss** in the Inbox and on Home closes it
without an answer. Press `E` on a selected row, or choose **Select several** to
dismiss many at once.

- A dismissal never starts, resumes or prompts a session or a run.
- An agent that still waits is told that nobody decided, that this is not an
  approval, and not to ask again. A flow run that is parked on the request ends
  as cancelled.
- The request keeps the status `cancelled` and records who dismissed it. An old
  link, email or Slack message can no longer approve it, and says so.
- A closed approval or question cannot be reopened. A dismissed worker item or
  notice can be restored under **Dismissed**.

Whoever may decide a request may dismiss it. An agent credential cannot.
**Decline** is different: it is an answer, and the agent receives it. For a
question, use **Decline to answer** in the **More** menu.

When a session ends, its pending permission-hook calls expire with the reason
"the session ended", because nothing can use a decision on them. Requests that a
later session can still use stay open.

Worker questions and failures that need nobody any more move to **Earlier**,
below the Inbox list, each with its reason: the pull requests are closed, the
worker exited normally, or the item is older than seven days. They are in no
other count.

---

## Client Configuration

[Codex MCP tools](https://developers.openai.com/codex/mcp/) have a default
timeout of 60 seconds. The 40-second cap leaves room for setup, execution and
the response. Slow tools can still time out. Choose a lower blocking limit
for clients with shorter timeouts or calls that need more time to execute.

If you are using **synchronous** (blocking) approval mode instead, you may need to increase your MCP client timeout. See the timeout guidance in your MCP client reference page, such as [Claude Code](../clients/claude-code.md).

---

## API Reference

### `get_approval_status` (MCP tool)

Called by the agent to poll approval status.

| Parameter | Type | Required | Description |
|-----------|------|----------|-------------|
| `request_id` | string | Yes | The approval request ID returned by the original tool call |
| `wake_url` | string | No | Register one private HTTPS notification. Omit when collecting. |

### REST Endpoints

| Endpoint | Description |
|----------|-------------|
| `GET /api/v1/approval-requests/{id}` | Get approval request details (authenticated) |
| `POST /api/v1/approval-requests/{id}/approve` | Approve a request (body optional: `{"comment": "..."}`), also [with changed arguments](correct-a-call.md#from-the-api) |
| `GET /api/v1/approval-requests/{id}/edit-form` | Arguments and their types, to change them before approving |
| `POST /api/v1/approval-requests/{id}/decline` | Decline a request (body optional: `{"comment": "..."}`) |
| `POST /api/v1/approval-requests/{id}/decide` | Approve or decline (`{"approved": true\|false}` required) |
| `POST /api/v1/console/inbox/dismiss` | Close up to 200 Inbox items without deciding them (`{"items": [{"id": "approval:{id}", "revision": "..."}]}`). Each result is `dismissed`, `already_decided`, `changed`, `forbidden` or `not_found` |
| `GET /approval/{id}/data?token={token}` | Public token-based access |
| `POST /approval/{id}/approve?token={token}` | Public token-based approve (the webhook `decision.approve_url`) |
| `POST /approval/{id}/decline?token={token}` | Public token-based decline (the webhook `decision.decline_url`) |
| `POST /approval/{id}/decide?token={token}` | Public token-based decision (`{"action": "approve"\|"decline"}`) |

The three authenticated decision routes also take the optional `continue_with`
and return the `continuation` receipt. The token-based routes record the
decision and never resume or start a session. See
[What a decision does next](#what-a-decision-does-next).

---

## Best Practices

- **Allow time to answer.** Leave the route timeout blank to inherit the account setting.
- **Use with agentic flows.** Async approval is ideal for automated flow executions where the agent runs unattended.
- **Combine with justification.** Require agents to explain *why* they need the tool: reviewers see the justification in the approval notification. See [Per-Tool Justification](justification.md).
- **Monitor via WebSocket.** Subscribe to the `approvals` topic for real-time approval status updates in the UI.

!!! tip "Native tool calls too"
    Approvals are not limited to MCP tools. Onboarded agents can route their native tool calls (shell commands, file edits) through Preloop approvals, see [Native Tool Approvals](ai-approvals.md#native-tool-approvals).

## Investigate a refused native tool call

The agent permission-check endpoint records refusals as
`agent_permission_denied`, including known credentials rejected with 401/403
before policy evaluation. Audit details contain the principal, tool target,
`reason_code`, a plain `message`, and an attempt `count`. For example:

```http
GET /api/v1/audit-logs?action=agent_permission_denied&reason_code=api_key_scope_denied
GET /api/v1/audit-logs/grouped?reason_code=tool_blocked
```

Use a human credential with `view_audit_logs`. Useful reasons include
`key_inactive`, `key_expired`, `api_key_scope_denied`, `runtime_binding_invalid`,
`session_ended`, `execution_ended`, `agent_inactive`, `client_policy_denied`,
`tool_blocked`, `approval_unavailable`, `approval_denied`, `approval_expired`, `approval_handed_back`,
and `approval_pending`. `permission_denied` identifies a refusal from an access
rule and retains its bounded, redacted explanation. Different explanations have
separate counters. Approver comments are excluded; approval lifecycle records
remain available separately.

Identical refusals share one row per principal, tool, reason, and UTC minute.
`details.count` counts all attempts, while the API's `total` counts rows. The row
is visible immediately, and its final count joins the hash chain after the minute
closes. Retries in later minutes cannot edit sealed evidence. Tool names are
bounded and redacted; tool arguments and credentials are never copied into the
refusal record. Unknown credentials have no trusted account attribution.

Ending an already-ended runtime session returns its existing summary without
another lifecycle audit row or session-ended event. A turn's Stop event does not
end the conversation. Native terminal hooks suppress successful repeat delivery;
failed delivery can be retried safely.

## What a native permission check records

A native permission check records one policy row for the decision that took
effect. The row's action and status are that decision: `policy_allow` /
`allow` when the command runs, `policy_deny` / `deny` when a rule blocks it,
and `policy_require_approval` / `require_approval` when an approval is created
or the run is parked. A pre-tool check that evaluates a tool configuration
with an approval route and no access rules, then allows the command
without creating an approval, records allow. `details` keeps
`evaluated_decision` (`require_approval`) and `not_applied_reason`
(`legacy_tool_approval_not_applied_to_native_checks`). A permission request
that still asks for approval, and a permission prompt, keep that row as
approval required. A permission request whose client already allowed the
command records allow and creates no approval. A subject-scoped rule
stored for a different tool source is dropped before evaluation and
does not produce an approval-required row. Rows already in the log are
not rewritten.
