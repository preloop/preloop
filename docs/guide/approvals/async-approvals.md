# Async Approvals

Editions: Preloop, Preloop Cloud, Preloop Enterprise. Unless stated otherwise, everything on this page ships in open-source Preloop.

Reference-only approvals have different replay and original-argument rules.
See [Sensitive-data handling](../sensitive-data.md#reference-only-records-and-verification)
before enabling asynchronous replay for sensitive tool calls.

After reading this page you can switch an approval route to non-blocking mode, so agents get a `request_id` back immediately and poll for the decision instead of holding an MCP connection open.

---

## Overview

A blocking MCP call waits up to the route’s `blocking_wait_seconds` (default
100 seconds). While waiting, Preloop sends progress notifications to clients
that supply a progress token. Clients decide whether progress extends their
timeout. Set the blocking limit below your client’s timeout to allow time for
the response to arrive.

If the request is still pending at the limit, a replayable call returns the
same polling instructions as an async call. The approval keeps its original
deadline. Gates that require the live original call, including held content,
continue to require that caller. Managed flows can also park for a decision.

With **async approval mode**, a replayable tool call returns immediately with a `pending_approval` status and a `request_id`. The agent then polls `get_approval_status(request_id)` until the human decides, at which point the tool executes and the result is returned in the poll response.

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
    async_approval: true          # ← enables async mode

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

---

## Polling Flow

### 1. Tool Call Returns Immediately

Wait for the original response on synchronous routes. Restricted runtimes
also wait inline for registry approvals and when the polling builtin is hidden.
Only start polling when the original call returns `pending_approval`, as in
this example.

```json
{
  "status": "pending_approval",
  "request_id": "8f14e45f-…",
  "message": "Approval request sent via email, mobile_push. Poll the approval status by calling get_approval_status(request_id='8f14e45f-…')",
  "poll_interval_seconds": 15,
  "timeout_seconds": 600,
  "channels": ["email", "mobile_push"]
}
```

Note the agent-facing status string is `pending_approval`; on subsequent polls the stored request status is `pending`.

### 2. Agent Polls for Decision

Call `get_approval_status(request_id)` with the original credential and session
at the returned interval while the status is `pending` or `executing`. If
polling becomes unavailable, stop and ask an operator to check the request.
Resubmitting the operation can create a duplicate.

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

An approval does not run the call. It runs when the agent polls again. Until
then the new console shows **Approved, not run yet**, and API responses for the
request carry `awaiting_poll: true`.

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
parent session took the question up, the worker exited normally, or the item is
older than seven days. They are in no other count.

---

## Client Configuration

Because the tool call returns immediately in async mode, **no client timeout increase is needed**. The agent polls at its own pace.

If you are using **synchronous** (blocking) approval mode instead, you may need to increase your MCP client timeout. See the timeout guidance in your MCP client reference page, such as [Claude Code](../clients/claude-code.md).

---

## API Reference

### `get_approval_status` (MCP tool)

Called by the agent to poll approval status.

| Parameter | Type | Required | Description |
|-----------|------|----------|-------------|
| `request_id` | string | Yes | The approval request ID returned by the original tool call |

### REST Endpoints

| Endpoint | Description |
|----------|-------------|
| `GET /api/v1/approval-requests/{id}` | Get approval request details (authenticated) |
| `POST /api/v1/approval-requests/{id}/approve` | Approve a request (body optional: `{"comment": "..."}`) |
| `POST /api/v1/approval-requests/{id}/decline` | Decline a request (body optional: `{"comment": "..."}`) |
| `POST /api/v1/approval-requests/{id}/decide` | Approve or decline (`{"approved": true\|false}` required) |
| `POST /api/v1/console/inbox/dismiss` | Close up to 200 Inbox items without deciding them (`{"items": [{"id": "approval:{id}", "revision": "..."}]}`). Each result is `dismissed`, `already_decided`, `changed`, `forbidden` or `not_found` |
| `GET /approval/{id}/data?token={token}` | Public token-based access |
| `POST /approval/{id}/approve?token={token}` | Public token-based approve (the webhook `decision.approve_url`) |
| `POST /approval/{id}/decline?token={token}` | Public token-based decline (the webhook `decision.decline_url`) |
| `POST /approval/{id}/decide?token={token}` | Public token-based decision (`{"action": "approve"\|"decline"}`) |

---

## Best Practices

- **Set reasonable timeouts.** 10 minutes (`timeout_seconds: 600`) works for most routes.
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
