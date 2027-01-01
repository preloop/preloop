<a id="tool-configuration-and-approval-workflow"></a>

# Tool Configuration and Approval Routes

Editions: Preloop (open source). Contributor documentation for this repository.

For setup and usage, see [Timeout decisions](../guide/approvals/timeout-decisions.md), [AI approvals](../guide/approvals/ai-approvals.md) and [Approval notifications](../guide/approvals/notifications.md).

![The Tools page, where each tool's approval route is configured](../images/reference/console-tools.png)

Tool configuration records which tools are enabled and whether they need a human in the loop. This chapter covers approval routes, the permission-check path for native tools, and `ask_user`.

`services/approval_window.py` resolves the person's deadline from the flow,
route, account and built-in defaults, in that order. Questions default to
seven days and approvals to one day. Notification scheduling uses the stored
`expires_at`. An agent can extend this window within the cap. Its separate
wait ends with a handoff, a continuation or a parked flow. Only the decision
path settles the request.

The 100-second blocking limit applies to MCP. On async routes and after
handoff, `services/approval_polling.py` derives the remaining time from
`expires_at` and the next interval from the age of the request. An approved
MCP call runs on a poll. A poll of a hook request only reads its decision.

Native hooks send an optional `hook_wait_seconds` excluding transport
headroom. The CLI reserves 30 seconds of its 600-second host timeout. The
server uses 570 seconds for older hooks and caps larger advertised budgets
at one hour to leave response time inside the default ingress timeout.
An earlier disconnect, deadline report or answer deadline ends the wait.
A late decision needs a retry in the original session to spend its grant.

Native approval requests record the hook's originating session and turn model in
reserved `_preloop_origin` metadata. The console list and detail, CLI pending
list, email, and push notifications show this identity so parallel processes
sharing a credential can be distinguished. A recorded origin session links to
its account-scoped session page. Missing identity reads as `Unknown`; the
credential's shared runtime session and an agent's configured model do not
stand in for the originating process. Codex reads only identity envelopes from
its exact session rollout using bounded reads, never transcript content or a
shared model configuration. MCP approvals retain authenticated runtime session
links and show an unknown turn model when no authoritative model is reported.

## Review held content

The authenticated approval detail shows the question, requester, matched rule
and held content. Model I/O and sensitive-data policy holds keep original
content encrypted on the pending request by default. The console reads it
through a decision-permission endpoint. Resolution removes the encrypted copy
in the same transaction. Slack DMs and decision-capable paired devices can
receive a bounded excerpt. Slack channels, webhook messages, email by default,
and public token views carry review metadata. Email excerpts require an account
opt-in. Notification delivery reads the pending original at send time and
doesn't store an excerpt in the notification queue. Provider retention can
outlast the decision. See
[approval notifications](../guide/approvals/notifications.md#policy-held-content)
for channel behavior and [sensitive data](../guide/sensitive-data.md) for
`approver_view` and reference-only rules.

## Corrected calls

A person can change the arguments of a held call before approving it.
`services/approval_edit.py` holds the rules. `approval_request.tool_args`
always holds what runs. `argument_edits` holds each correction with both
values, and its length is the `arguments_version` that votes name.

Editing is closed unless the path that raised the request stamped
`edit_binding`, so a path that never heard of corrections offers nothing. A
correction is checked against the tool's definition and judged by the rules
before the vote, then compared with the version under the vote's row lock. A
corrected MCP call is not patched into the waiting call. It is sent through the
ordinary `call_tool` as a new call by the same caller, claimed once, so rules,
budgets, credentials and sensitive-data checks run on the new values. Only an
approval for the same route covers it at that point. Any other verdict stops
the call.

| Path that runs an approved call | Corrected call |
| --- | --- |
| MCP call, waiting inline | Supported |
| MCP call that returned polling instructions, then `get_approval_status` | Supported |
| Async route, polled or repeated with the original arguments | Supported. The repeat joins the request by the original's digest |
| Flow run, waiting or parked and replayed | Supported. Replay compares the recorded call with the original and returns the changed one's result |
| MCP call an agent sends through its native hook | Supported when the hook can replace input |
| Native tool, hook waiting | Supported for hooks that send `accepts_updated_input` |
| Native tool, repeated after the hook gave up | Supported. The repeat of the original spends the late grant once and gets the changed input. An older hook is denied |
| Claude Code `permission_prompt` tool | Supported, except plans and questions |
| Code Mode: `execute` and every call inside its program | Not offered. The program already holds the original values |
| Tool sets and discovery tools | Not offered |
| Batch approval | Approves the version it names and changes nothing |
| `ask_user`, plans, proposals, owner consent, desktop control | Not offered. They have their own forms |
| Held content, reference-only and redacted arguments | Not offered |
| AI review, external decision service | Not offered |

## Reserved argument names

Preloop stores its own facts about a call (the hook that sent it, the
repository, retry fingerprints) next to the call's arguments, and clients leave
those names out. An agent must not be able to use one, or the approver would
decide on less than the tool receives.

- `preloop/utils/reserved_arguments.py` holds the only list. Run
  `python scripts/generate_reserved_arguments.py` after changing it; the console
  and the CLI use generated copies and a test fails when one differs.
- A call with a listed name, or any other top-level `_preloop_*` name, is
  refused before it runs. It is not renamed or cleaned, because a hook's harness
  runs the original input whatever Preloop stores. The message names the
  argument so the agent can send the call again without it.
- `ApprovalService.create_approval_request` enforces this for every route. The
  server passes its own stamps in `server_args`, never in `tool_args`.
- Clients hide only the exact names on the list. Nested names, a tool's own `_`
  names and unknown `_preloop_*` names on older requests are shown.
- A request is a question only when its tool is Preloop's own `ask_user`. An
  `is_question` argument is an ordinary argument.
- An agent's native tool or an MCP server's tool can also be named `ask_user`.
  `create_approval_request` records whose tool it is in
  `rule_context["tool_source"]`. Clients get such a call as `agent/ask_user` or
  `mcp/ask_user`, with the real name in `called_name`: the phone apps take the
  bare name for a question. The API and live updates do this. Webhooks keep the
  real name in `tool_name` and set `called_name` too. A rule or a filter made
  from a request uses `called_name` when it is set.
- `input_schema` and `items` describe an answer form only when Preloop's own
  `ask_user` or `request_approval` sends them (`is_asking_tool()`). On any other
  call they are arguments, are shown as such, and do not change how the call is
  decided.

Two names of one object that are the same name in another encoding (`é` as one
character or as two) are refused in the same places, at any depth. The iOS app
reads them as one name and would show one of the two values. This covers
canonical equivalence only: no client folds case or compatibility forms.

Older requests are not rewritten. Characters that hide or reverse text are
written out (`\u{202E}`) in the title, subtitle and body of every push, and
wherever the console draws a text of a call. The list is `HIDDEN_RANGES` in
`preloop.utils.visible_text`; run `python scripts/generate_hidden_characters.py`
after changing it. The console applies the rule only where it draws
(`frontend/src/utils/visible-text.ts`): the API, answers, copied text and rules
keep the text as it came.

## Check native approval readiness

Full CLI onboarding installs approval hooks for supported agents. New
accounts start with `native_tool_approvals: off` in account governance defaults.
The permission service uses that setting to record and auto-approve managed
agent escalations when no explicit rule requires approval. Existing accounts
keep their current setting and the enforcement fallback for an unset value.

The Tools native-mode control and agent page read `/account/approval-readiness`
before a run. This read follows the native route resolver's agent pin,
account pin, default and first-existing fallback without creating a route.
CRUD reads expand team recipients, current active membership, role permissions,
notification preferences and configured delivery channels. Missing destinations
are separate from the ability to decide in the console. Readiness does not
confirm delivery or operator presence and never changes enforcement.

Pending native requests read their stored route, including any AI escalation,
and display the request's `expires_at`. The preview window uses the same
account-capped resolver as request creation; a client or specific rule can choose
a different window. The AI evaluator applies approve/deny decisions when
`confidence >= threshold`; lower confidence and uncertain decisions use the
configured fallback. Zero is a valid threshold.

Tool registry names are resolved in batches within the account while route IDs
remain unchanged. Device views separately read current agent lifecycle and
reporter names through `/fleet/identities`; last-reported onboarded counts stay
labelled as observations. A failed or missing identity read says current enrollment
is unknown. Decommissioned agents retain their report history.

## How tool configuration and approvals fit together

Preloop includes comprehensive infrastructure for managing tool configurations and implementing human-in-the-loop approval routes for sensitive tool operations.

### Tool configuration models

**Database Models:**
- **`ToolConfiguration`**: Defines which tools are enabled for an account, their configuration parameters, and approval requirements
  - Links to an optional `ApprovalWorkflow` for tools requiring human approval
  - Supports both default (built-in) and proxied (external MCP server) tools
  - Stores tool-specific configuration in JSONB format

- **`ApprovalWorkflow`**: Defines rules for when and how tool executions require approval
  - `approval_type` selects the delivery mechanism (`manual`, `slack`, `mattermost`, `webhook`)
  - `timeout_decision` sets what happens when the request expires (`decline` by default, or `approve`). `timeout_decision_set` tells a chosen value from the default
  - Optional webhook integration for external approval systems
  - Supports route-specific settings (for example `timeout_seconds`, `approver_user_ids`, `approver_team_ids`, `approvals_required`, `close_on_decline`)

For individual Ask calls, an owner can set `decide_own_asks` on a membership
in account subject governance. Evaluation changes only the destination after
resolving the action. Delivery checks eligibility again and uses the existing
private member route with the original window. The request keeps the original
route reference in `rule_context.member_decision`. See
[approval delivery](../guide/approvals/notifications.md#per-user-preferences)
for the exceptions.

### Push notifications

`notification_dispatch.KINDS` records which notices wait for a reply.
`INBOX` and `NOTICES` map the console filters and registered core readers.
When adding a source, publish its stable Inbox key and revision in the
transaction that makes it visible. Use a single recipient for an assignment.
Otherwise `inbox_notifications` visits account members in pages and checks
the current Inbox permissions again at delivery. Retain the same decision
and redaction builders for each approval transport.

`notification_event` holds the source key and audience cursor.
`notification_delivery` has a unique key across account, item, member,
destination and phase. A correction, reminder or escalation gets its own
phase. Personal offsets come from the flow, route and account, per key.
They are compressed against the stored expiry. Neither the originating
client nor a background worker chooses a new deadline.

For grouped Inbox categories, `notification_summary` keeps a 30-second
window and the next UTC day per account, member and category. A router
waits for outstanding events through the cutoff, locks the window and
schedules one delivery per destination. Later arrivals join a fresh batch.
Only new events start a batch. Each send rechecks its members, omits
closed or inaccessible items and copies the transport outcome only to
included receipts. Plugins can register a filter, fixed titles and an
authorization predicate with `inbox_notifications.register_category`.

Routing, email, mobile push and other destinations run independently,
with one consumer per lane on each API replica.
The API worker claims due rows with `FOR UPDATE SKIP LOCKED`, commits a
lease and releases the connection before provider I/O. Only the matching
attempt can finish the lease. A refusal advances the other pending
destinations and permits one retry. Chat reconciles an existing provider
message in `chat_work` and records the post with its lease transition.
Ambiguous chat writes require inspection to avoid duplicating a post.
Shared webhook delivery remains in the signed endpoint outbox.

Receipts contain state and bounded reason codes. They exclude addresses,
device tokens, provider errors, tool arguments and question text.
The authenticated detail and Inbox reads select the viewer's own records.
Subscriptions for alerts without a response retain their incident and
recipient rules and have no escalation delay.


`notification_preferences` holds one row per person. `enable_mobile_push` applies
to every push; after that each kind has its own switch:

| Push | Switch |
| --- | --- |
| Approval, agent question, session waiting for input, policy notice | `notify_when_needed` |
| Reply finished | `notify_talk_turn_finished` |
| Worker question, worker failure | `notify_worker_questions`, `notify_worker_failures` |
| Flow failure | `notify_flow_failures` |
| Budget | `notify_budgets` |
| Delivery report | `notify_reports` |

An approval push says whether its text is the whole call. `shows_whole_call()` in
`push_notifications/whole_call.py` makes the comparison of the phone apps on the
text as sent. When it says no, the body starts with a fixed line and Approve and
Decline stay. Only a call the server masked or kept back, an answer form or an
external decision takes them away. The fields are described in
[the payload reference](../question-notification-payload.md).

`send_push_to_owners` takes the switch as `preference` and falls back to
`notify_when_needed`. Worker and report pushes come from extensions, which have
to name theirs. An escalated approval goes to every escalation contact with
mobile push on. `show_worker_text` says whether a push may show worker names and
questions.

`mobile_device_tokens` lists one entry per device. A device paired by QR code is
known by its API key, whose scopes name its push token: when the token changes,
the new one replaces the old one in the list and on the key, so removing the
device also revokes the key. After a password sign-in only the token identifies
the device. A token that APNs or FCM report as dead is removed by the send that
finds out, except for a token that APNs rejects although the app reported its
environment, which points at the server's configuration. The list keeps the 20
most recently registered tokens.

### Approval request lifecycle

```mermaid
graph TD
    subgraph "MCP Client"
        Client["MCP Client (Claude Code, etc.)"]
    end

    subgraph "Preloop API"
        MCPEndpoint["MCP Endpoint (/mcp/v1)"]
        DynamicMCP["DynamicMCPServer"]
        ApprovalCheck["Approval Check"]
    end

    subgraph "Approval System"
        ApprovalService["ApprovalService"]
        ApprovalDB["ApprovalRequest (DB)"]
        WebhookNotifier["Webhook Notifier"]
    end

    subgraph "External Systems"
        Slack["Slack/Mattermost"]
        CustomWebhook["Custom Approval System"]
    end

    Client --> MCPEndpoint
    MCPEndpoint --> DynamicMCP
    DynamicMCP --> ApprovalCheck

    ApprovalCheck -->|Requires Approval| ApprovalService
    ApprovalService --> ApprovalDB
    ApprovalService --> WebhookNotifier

    WebhookNotifier --> Slack
    WebhookNotifier --> CustomWebhook

    CustomWebhook -->|Approve/Decline| ApprovalService
    Slack -->|Approve/Decline| ApprovalService

    ApprovalService -->|Approved| DynamicMCP
    ApprovalService -->|Declined| Client
```

**Approval Flow:**
1. MCP client initiates a tool call through the `/mcp/v1` endpoint
2. `DynamicMCPServer` checks if the tool requires approval via `_check_approval_required()`
3. If approval is required:
   - `ApprovalService.create_and_notify()` creates an `ApprovalRequest` record
   - Webhook notifications are sent to configured channels (Slack, Mattermost, custom endpoints)
   - The service waits for approval with configurable timeout
4. Approver reviews request and responds via:
   - Public approval API endpoint (`/approval/{request_id}/decide`)
   - Direct API call to Preloop
5. On approval, tool execution proceeds; on decline, error is returned to client

**Approval links.** Emitted links point at the console SPA route `/console/approval/<id>` (token-free for in-session agent notices; email/webhook links append `?token=` so a signed-out recipient can still be answered through the public token endpoints). A bare `/approval/<id>` is served by a backend shim that redirects to the console page, keeping previously emitted links working. Every lifecycle transition is persisted as an `ApprovalEvent` (creation, per-channel notification fan-outs with recipients, opens, votes with actor and channel, escalations, AI/bypass resolutions, expiry) and rendered as a request history timeline on the console approval page and the public token page.

**API Endpoints:**
- `GET /api/v1/tools` - List tools for the account, with their configuration and rules
- `POST /api/v1/tool-configurations` - Create new tool configuration
- `GET /api/v1/tool-configurations/{id}` - Read one tool configuration
- `PUT /api/v1/tool-configurations/{id}` - Update tool configuration
- `DELETE /api/v1/tool-configurations/{id}` - Delete tool configuration
- `GET /api/v1/approval-routes` - List approval routes
- `POST /api/v1/approval-routes` - Create approval route
- `GET`, `PUT` and `DELETE /api/v1/approval-routes/{id}` read, edit and delete a route
- `POST /api/v1/approval-routes/slack-test` tests a Slack destination
- `POST /api/v1/approval-routes/{id}/webhook-secret/rotate` rotates the signing secret
- `GET /api/v1/approval-requests` - List approval requests
- `GET /api/v1/approval-requests/{id}/edit-form` - Arguments, types and version of a waiting call, for a [corrected approval](#corrected-calls)
- `GET /api/v1/approval-requests/{id}/history` - Request history timeline for one request (events for request creation, per-channel notification fan-outs, opens, votes with actor, escalations, resolution/expiry)
- `GET /approval/{id}/data` - Public endpoint for getting approval request details (token-based; includes the same timeline without actor identities)
- `POST /approval/{id}/decide` - Public endpoint for approval responses (token-based)
- `POST /approval/{id}/approve` and `/decline` - Token-based decision with the path naming the decision; the generic webhook payload carries these as `decision.approve_url` and `decision.decline_url`
- `POST /api/v1/approvals/{id}/expire` records that the authenticated hook stopped waiting. An outstanding request remains pending until its own deadline. A decision already recorded wins.
- `POST /api/v1/agents/permission-check` - Lets an onboarded agent raise an approval for one of its **native/built-in** tool calls (not just MCP tools), authenticated with the agent's managed-runtime credential. It uses `ApprovalService.create_and_notify` and polls the request until decided, returning `{"decision":"allow"|"deny","reason","request_id","timed_out","decided_by"}` (deny is the safe default). The response also includes `approval_outcome` for a resolved approval. `decided_by` carries the approver's display label or `AI review` for the CLI. Automatic policy approvals retain the `policy` label. The request may carry `approval_request_id`, an id the hook proposes for the approval this call creates (ignored when taken), so the hook can name the approval while the call is still held. `timed_out: true` marks an expired approval. It remains a deny in CLI and runtime adapters, including with fail-open enabled; it must not become a local prompt that could bypass a required central approval. Transport failures and timeouts fail closed by default. Timeouts always block. Explicit fail-open applies only to other eligible transport failures and HTTP 5xx responses. Pinned profiles always fail closed. HTTP 4xx, malformed replies, and invalid configuration always block. A local `preloop agents pause` (time-limited, max 24h, stored in `~/.preloop/approvals-pause.json`) makes the CLI hook skip this endpoint and return no decision until it expires or `preloop agents resume` runs; it is not audited server-side yet. The request's non-sensitive originating adapter travels as a `_preloop_source` marker inside `tool_args` so approver surfaces can distinguish e.g. a Cursor-originated `Write` from a Claude Code one without a schema migration. A client `deny` is honoured before native access rules so a Preloop allow cannot widen the host agent's policy. Rules then run before the hook's `client_decision` allow is honoured, and a matching rule wins (a blocked tool is denied without creating an approval). Only scoped rules whose stored `source` is `agent` or absent are honoured, so per-agent MCP rules named like native tools do not fire.

The deprecated `/api/v1/approval-workflows` paths keep their original operation IDs.
During the transition, REST accepts both spellings and returns both, including
`approval_route_id` and `approval_workflow_id`. Different values in one request
return HTTP 422 with `error_code` set to `approval_route_conflict`. Use
`reason_code` for hook outcomes and `issue_codes` for readiness diagnostics.
For example, `approval_route_missing` means no route is configured.

**What a decision does next.** `services/continuation.py` holds one plan for
MCP and native tool approvals, `ask_user` questions and worker questions.
Its actions are `reply`, `prompt`, `prompt_parent`, `resume`, `start`, then `hold`. `decide(facts)` is
pure, and the facts are read once per item. The Inbox and the single-request
read return the plan as `if_decided`. `approve_request` and `decline_request`
run it after the decision is committed, only inside a person's decision
(`PersonDecides`), never for an automatic decision, an expiry or a
cancellation, which is what Dismiss records. For a Slack or Mattermost button the broker binds the
connection, external identity and request to the signed decision route.
The server resolves the link again and checks the person's prompt permission,
visibility and owner consent. Only the original session can be prompted or
resumed. One-time links and batch decisions cannot wake a session. The continuation is claimed with one conditional update on
`rule_context.continuation` before anything is sent, and the receipt replaces
the claim, so a repeat reads the first receipt. Flow runs are left out: a
request with an `execution_id` has no plan.

For MCP, `services/mcp_approval_session.py` resolves Codex's `_meta.threadId`
under the enrolled principal. Claude Code supplies `_meta["claudecode/toolUseId"]`
and its PreToolUse hook reports that same ID, the tool and a digest of the
arguments. Missing or ambiguous evidence cannot select a session. A terminal
poll records pickup under the replay row lock, sharing the continuation claim
with prompt delivery. An active poll or working turn needs no prompt. A
prompt to an idle session or a resume tells it to collect the approved call
through the status tool. Only polling executes that call.

A hook-recorded approval of a session's native call stores the fingerprint of
the call under a reserved argument. When such a request is approved and no
caller waits on it, `services/session_grant.py` records a grant in
`rule_context.late_grant`. The permission check spends it with the conditional
update that unattended runs already use (`consume_native_grant`), for the same
agent, session, tool and fingerprint, within one hour. Deny rules and the
credential are checked before that point and the emergency stop right before
the spend; an unreadable halt state spends nothing. A waiting call that takes
the approval marks it used, so one approval never allows two runs.

For `ask_user` outside a flow run, the wait and the question are separate
(`services/approval_helper.py`). The request's expiry is moved to seven days
after creation, the end of the wait is recorded as `rule_context.wait_ended_at`
(also when the caller disconnects), and the tool returns `question_open`. The
same question from the same agent, found by a digest of its arguments, updates
the open request and raises `rule_context.asked_count`. Human items treat an
ended wait like a stopped caller, so `answer_is_owed` becomes true.

When a session ends, `left_by_ended_session`
(`models/crud/session_end_approvals.py`) selects the pending native calls it
left behind for expiry. `continuation.usable_after_end` keeps a call out of
that selection while a late approval could still allow it and the session can
be resumed or replaced.

**Approval outcomes for agents.** A completed MCP call that required approval
appends a separately labelled text block and includes the same decision in
`_meta["preloop.dev/approval-outcomes"]`. FastMCP string tools keep their
top-level `structuredContent.result` and add `approval_outcomes` alongside it.
Other declared output schemas keep the tool's fields unchanged. For upstream
structured results without a declared schema, the original object appears
under `tool_result` and the decisions under `approval_outcomes`. Asynchronous
or resumed calls use
`get_approval_status`, which returns `approval_outcome` alongside the existing
status and tool result. The decision gives the request ID, terminal state,
approver display label, UTC resolution time, and the number of seconds between
request and resolution. A comment or decline reason follows the route's
agent-visibility settings. Calls that skip approval keep their original result.

A call handed off for polling appends a `PendingApproval` to the same metadata,
with `status: "pending"`, the request ID and how to poll. It adds no text block
and does not set `isError`: supported agents read the existing
`pending_approval` text and poll, and an error would end their turn.
`structuredContent` gains `approval_outcomes` only where it already wraps the
text as `{"result": …}`.

**A caller that disconnects.** The wait records `rule_context.caller_left_at`
(`mark_caller_left`) and hands the call off to polling, as the end of the
blocking wait does. An approval then runs nothing. `left_call` finds that
request for an identical call (same agent, session, tool configuration, route
and argument digest) and `rejoin_call` takes it under a row lock, so the call
joins it or claims its approved run exactly once. `_can_poll_approval` lets
another key of the same named agent poll; every other part of the binding must
still match.

**Undo.** The console holds an approval in the browser (`approval-hold.ts`) and
sends it after five seconds, or at once with `keepalive` when the page goes
away. The server keeps no held state, so an approval it has received is always
final.

Native permission checks and the hook expiry endpoint return the same
`approval_outcome`. Claude Code and Codex PreToolUse carry it in
`additionalContext`. PermissionRequest of both carries refusals in its denial
message and delivers approvals on the next carrying PreToolUse hook of the agent
that asked. Subagents share the session id, so the CLI stores the hook's
`agent_id` with the held outcome (none means the main agent) and hands it over
only to a call with the same id, naming the tool and the call. An outcome whose
agent makes no further call is dropped after 24 hours. Operator notes still go
to the whole session.

**Claude Code's own prompts.** A check with `source=claude_code` and
`hook_event_name=PermissionRequest` means Claude Code itself is about to ask,
after `PreToolUse` was satisfied. Deny rules still decide. By default allow rules,
remembered approvals and approval on timeout do not, an AI review is stored as
advice, and the request goes to a person, whatever the route's fallback is.
`native_tool_approvals` does not apply: it is about calls that would otherwise
run, and Claude Code stops for this one in any case. Ordinary calls are still
approved automatically under `off`. The prompts have their own governance field,
`claude_code_prompts` (`ask`, `rules`, `auto` or `terminal`), resolved the same way: flow or
agent, then account default, then `ask`, because the hook exists only where
somebody installed it. With `terminal` and no rule that requires approval, the
endpoint creates no approval and returns `reason_code`
`claude_code_prompts_terminal`. With `rules`, a matching allow rule a person
wrote answers, or the AI review of the agent's own route when it approves;
the request is marked `ai_review_may_approve` for that. A deny or doubt from the
AI goes to a person. Default rules that nobody edited do not count. With `auto`,
the request is stored as approved with `auto_approved_reason`
`claude_code_prompts_auto` and nobody is notified. In both, a deny rule refuses, a rule
that requires approval asks a person, and an emergency stop refuses. In a flow
they act as `ask`. A route that hands approvals to an external service still
does so.

The CLI sends `accepts_prompt_answers: true`, and the server names an answer
nobody gave in `prompt_answered_by`: `rule`, `ai_review` or `auto_approve`. The
CLI passes on exactly these values. To a CLI that does not send the field, the
server returns no decision with `reason_code` `claude_code_prompts_old_cli`
where the setting would have answered, so Claude Code asks in its terminal. An
older server never sends `prompt_answered_by`, so a newer CLI accepts only a
person's answer there. Approval readiness reports the choice and, in
`claude_code_prompts_source`, what decided it. Governance updates that omit the
field keep the stored value, so older clients do not reset it. The approval's rule context carries
`approval_behavior: every_call` and `asked_locally_on_expiry`, so an expired
request reads as handed back to the terminal. When the hook closes such a
request it names Claude Code's `tool_use_id`. A `tool_end` activity with that
id in the same session proves that the call ran: `services/local_prompt_run.py`
stores `local_run` in the rule context and writes an `approval_tool_executed`
audit record with `answered_in: terminal`. The status stays `expired`. Without
that proof every surface says that nobody answered in Preloop, never that the
call did not run. The CLI passes on a decision
a named person made, an explicit deny rule, or an answer named in
`prompt_answered_by`; every other answer is no decision.

**Unanswered native calls.** The CLI sends `accepts_local_prompt: true` when a
person sits at the agent and the hook event can prompt: Claude Code `PreToolUse`
(not in `dontAsk`, `bypassPermissions`, print mode or the SDK), Codex
`PermissionRequest`, and Cursor's shell and MCP hooks. Unless the call belongs to
a flow or a runner session, names a protected tool, or any route of the account has
`timeout_decision_set`, the request is stored with `asked_locally_on_expiry` and
`asked_locally_by`. Nothing else about it changes: rules, remembered approvals,
votes and AI review decide as before. When it expires, the check and the expiry
endpoint still answer `deny` with `timed_out`, and add `ask_locally: true`. The
hook then returns `ask`, or no decision for Codex. A hook that does not know the
field denies. The refusal record uses `approval_handed_back` instead of
`approval_expired`, and both audit rows carry `asked_locally`.

**Standing approvals.** An approval for the session or for always is stored only
when every approver the route requires chose at least that scope. A wider choice
that not everyone made approves the one call, and `approval_scope` reports it.
While a request is open, `scope_limit` tells clients the widest scope that can
still be reached. Lookups count the recorded votes again, so a stored approval
with fewer votes than its route requires does not apply.

**Pending broadcasts.** `create_and_notify` sends the live `approval_created` broadcast only once a request is known to wait for a person. A request that a standing or time-boxed bypass, or an AI decision, resolves immediately is broadcast only with its resolution, so live surfaces never show it as pending. The creation webhook is enqueued as before. Approval timestamps (`requested_at`, `resolved_at`, `expires_at`) leave the API and the broadcast with a UTC offset.

**Repository identity on the permission hook.** The CLI hook observes its own `cwd` and resolves the repository it sits in before calling the endpoint: `git rev-parse --show-toplevel`, then `git remote get-url origin`, normalized to `host/owner/repo` with scheme, userinfo, credentials, a trailing `.git` and a trailing slash stripped (the host is lowercased; the owner and repository keep their case). This is a trusted observation of the hook's working directory, not a policy input, it adds no repository or path scope to rule evaluation. The endpoint stores it as a `_preloop_repository` marker beside `_preloop_source`, so approval cards can name the repository the call ran in. Native-hook approvals store the marker on the approval request; they do not write a tool-call activity in this slice: the timeline chip renders when a tool-call activity's metadata carries the marker. Identity is only ever derived from `cwd`, never from tool arguments, because MCP paths are caller-supplied. A work tree with no `origin`, and an origin that is not a host/owner/repo identity (a local path or a `file://` remote), is recorded as `no_remote` with an empty remote; outside a git work tree, or when git does not answer within a 500 ms budget, the field is omitted and the call proceeds (fail open). Linked worktrees resolve to the worktree root, and a nested `cwd` carries the path relative to that root.

**Agent questions (`ask_user`).** Beyond allow/deny gating, the built-in `ask_user` MCP tool lets an agent ask the operator a question with multiple-choice `options` and/or a free-text answer, routed through the same approval route, notification, and audit pipeline. The question payload (`is_question`, `question`, `options`, `allow_free_text`) rides in the approval request's `tool_args` JSONB (no schema migration) and is surfaced on `ApprovalRequestResponse` as computed fields. The operator's reply is submitted via the same decision endpoints, where `ApprovalDecision` now accepts `selected_option`/`answer_text` (precedence: `answer_text` > `selected_option` > `comment`); the resulting text is returned to the agent as the tool result. Mobile/watch render options as buttons plus an answer field. When the question was resolved through a synchronous approval, `ask_user`'s return carries an approval audit trailer (`[approval_id: ...; answered_by: ...; answered_at: ...; status: ...]`) so an agent transcribing the human's decision (e.g. interactive waiver collection in the security-audit presets) can cite the governed approval record instead of asserting one. `answered_by` is resolved to the approver's display name, with an unidentified-approver label if the account user is unavailable; the metadata is scoped to the current `require_approval` call (cleared on entry, consumed once) so a stale approval can never be misattributed to a later question, and runs without an approval record keep the legacy return format unchanged.

**Approval window and parked executions.** `resolve_approval_window` in
`services/approval_window.py` checks the flow, route and account in order.
A null override inherits. Defaults are seven days for built-in questions and
one day for approvals. The agent can extend the result up to the account cap.
The server stores `expires_at` before notification. A bounded agent wait can
end with a polling handoff or a continuation while the request remains open.

A window measured in days cannot be waited out in a container. When
`should_park` is already true at request creation (the window is longer than
`settings.approval_park_after_seconds`, 90 seconds), the execution is parked
immediately: `park_request_id` is written before the tool result is returned,
the orchestrator releases the container and sets `WAITING_FOR_HUMAN`, and the
tool call returns a `parked_for_human` result telling the agent it will resume
when the human answers. That park is a row write, so it stands even if the
tool result never reaches the agent. Windows at or under the threshold keep
the short in-process wait and only park if that wait elapses with the request
still pending. A parked run holds no container, no runner and no worker, and
the flow's `timeout_seconds` budget is paused (`parked_compute_seconds`
records the agent time already spent, and the resumed run gets the remainder).
An execution that ends failed, cancelled, or timed out cancels any approval
requests it still holds as pending, with a reason, so the console does not
show a question whose answer can no longer reach a run.

The decision resumes it. Every resolution path funnels through
`ApprovalService.update_approval_request`, which claims each parked execution
with a single conditional UPDATE (so a decision that arrives twice resumes once)
and creates a new execution carrying `_resume` plus the answer, exactly like the
PR-comment continuation. Harnesses with native session resume (Claude, Codex,
Gemini, OpenCode) continue the same session; others restart with the answer in
`payload.answers.<request_id>`. A private-runner host profile (the operator's
own Claude Code, Codex, Copilot or Cursor CLI on the runner host) has no
container checkpoint and the launch refuses `_resume` for it, so its park
resumes as a fresh run of the task: the continuation omits `_resume`, carries
the answer, records `_answers.restarted_fresh` and `_answers.resume_mode`, and
its prompt says how the run restarts. The agent is told this when it parks,
instead of being promised its session back: the `parked_for_human` result
carries `resume_mode` (`native_session`, `fresh_checkout`,
`authorized_directory` or `authorized_directory_dirty_ok`), and the native
hook's deny reason uses the same wording. A host profile that works in an
authorized directory reuses it as it is; without `allow_dirty` the agent is
told to commit or stash before stopping, because the runner refuses a dirty
directory (`workspace_dirty`). Parking stops the runner
job, and the runner then reports `complete` with `STOPPED`; that report only
releases the lease of a parked, resuming or about-to-park row
(`crud_flow_execution.holds_park`) and never ends the run. No harness can
inject a value as the return of a tool call in a session that was killed, so
the answer arrives as the next turn,
naming the request id and repeating the question.

A container run that was stopped before its session was saved, or that uses
native structured results (the schema cannot be kept on a resumed session),
starts cold. `_answers.session_lost` records it, the prompt opens by saying
that the task is partly done, and it lists what the parked runs posted and the
arguments of the approved call. The server does not rely on the agent reading
that. `services/chain_replay.py` compares each MCP call of a continuation with
the work of the runs before it, after the access rules, so a denied tool stays
denied:

| The call | What happens |
| --- | --- |
| Is the approved call, or the same verdict or post with other words, and has not run | The approved arguments run once through `get_approval_status`. No new request opens. |
| Is a verdict that was already posted, or an identical post | It is not sent. The agent is told, with the stored result when there is one. |
| Is another post on the same target, or an approved call that already ran | It is answered once. The same call sent again takes the normal path and its rules. |
| Failed after approval, or is anything else | Normal path. |

For tools of an external MCP server only identical arguments match an approved
call. An approval can be used by every later run of the same chain. Review
publication receipts and tool activity of the chain count for its last run.
When the last run ends, every parked run of the chain ends with it, and the
recovery pass closes rows whose continuation ended without closing them.

An expired window resumes the
run with an explicit `expired` answer so the agent finishes gracefully rather
than the platform reporting a missing result. `ExecutionMonitor` sweeps parked
rows once a minute for expiry, for decisions whose resume dispatch was lost, and
for the 50 percent and 90 percent window reminders.

**Native commands in unattended flow runs.** When the permission-check
credential is an execution-scoped flow token, the call comes from an
unattended run (a private-runner host profile), and a call that needs a human
never holds the hook. A Claude Code host profile runs the operator's onboarded
hook, which authenticates with the managed agent's key and reports
`PRELOOP_FLOW_EXECUTION_ID`; that id is treated the same way once
`native_flow_park.verified_host_execution` confirms a live execution in the
caller's account leased as a `host_exec` job to a runner the same user
registered. An unverified id is ignored and the call is handled as an ordinary
interactive approval. `request_agent_permission` creates the approval with the
execution id, the resolved approval window and a `_preloop_native_park`
marker (execution id and a fingerprint of the tool input without Preloop
markers or `cwd`), requests the park, and answers `deny` with `parked: true`
(`services/native_flow_park.py`). Further calls from a parked execution are
denied without a new request. On approval the normal resume runs and is told
the command has not run; the next call with the same fingerprint spends the
approval once (conditional update on `tool_result IS NULL`). Refused,
cancelled or expired native parks do not resume: `resume_parked_executions`
fails the parked row with `approval_denied` or `approval_timeout`. An approved
park resumes as a new execution linked by the parked row's
`resume_execution_id` (exposed on the execution detail). With direct artifact
upload on, the orchestrator treats a `_resume` without a feedback `thread_id`
as an authorized checkpoint resume only when that link names the execution
being prepared; any other `_resume` payload is still refused with
`checkpoint_resume_not_authorized`. If the resume fails, the parked row ends
`FAILED` with `resume_failed`. Lifecycle
audit rows (`parked`, `native_grant_consumed`, `expired`,
`execution_failed_closed`, plus the existing created/approved/denied) carry the
execution id. Hosted Codex containers install the Preloop `PreToolUse` hook
before Codex starts (`agents/codex_native_hook.py`): the CLI comes from the
image (`/opt/preloop/bin/preloop`) or a pinned, checksum-verified release, the
hook runs in `--require-flow-credential` mode with the execution's runtime
token (so approval-required calls park exactly as above), and the hook is
trusted by recording the `currentHash` Codex reports from `app-server`
`hooks/list` in the container's own `config.toml`. When an approval rule
applies, the orchestrator marks the launch `native_hook_required` and a hook
that cannot be installed fails the run before Codex starts with
`approval_unavailable`. Other hosted harnesses have no native hook: the
orchestrator refuses such a hosted launch with `approval_unavailable` when any enabled native tool
configuration (including agent-pinned ones) has a `require_approval` rule, or
a rule scoped to the flow or to an employee flow's target agent does (Codex in
the read-only sandbox, whose shell is disabled, excepted).

**Structured answers (`input_schema` / `items`).** A question that needs more than a word gets a shape instead of a text box. Both `ask_user` and `request_approval` accept an `input_schema` (a documented JSON Schema subset: `string`, `number`, `boolean`, `enum`, `array` of enums or of objects, `object` with named properties) and `items` (the rows the question is about: `id`, `title` (or its alias `label`; `title` wins), `description`, optional `severity`, `badges` and `href`). Both are normalized and validated when the tool is called, so a malformed schema fails at the source rather than in the browser. Extra string-valued keys on a row (`linkedin`, `lead_file`) are kept under `fields` (at most 12 keys, keys up to 64 characters, values up to 1000) and shown under the row before it is picked; other extra keys are dropped (and recorded in `tool_args.dropped_item_keys`). Neither refuses the question. The console renders a row's title, description and fields as escaped text with every http(s) URL linked (`target=_blank`, `rel=noopener noreferrer`, via `frontend/src/utils/linkify.ts`); no other scheme becomes a link. Item `id` values longer than 200 characters are refused by name. `severity` is display metadata: known values are lowercased, unknown values pass through. An enum is cross-checked against item ids only when at least one value overlaps; a plain multi-select next to a separate item table is allowed. The console renders the schema as a form (`frontend/src/components/answer-form.ts`): an item array becomes a table with a checkbox and per-row fields, booleans become switches, enums become radios or a select, scalars become typed inputs. The filled-in form is submitted as `ApprovalDecision.answer`, validated again server-side (422 with per-field `{path, message}` errors), stored in the new `approval_requests.structured_answer` JSONB column, and returned to the agent as JSON (`{"status", "answer", "answer_text", "approval_id", "answered_by", "answered_at"}`). Fields marked `x-autofill: author | date` are never typed by a human: the client drops them and the server stamps them from the decision record, so attribution stays a platform fact. Requests carrying a form are excluded from batch approval on both the client and the `POST /approval-requests/batch-approve` endpoint, because one shared comment cannot fill several forms. The legacy `options` / `allow_free_text` path is unchanged for callers that do not pass a schema; the mobile apps read the same `question_schema` / `question_items` / `has_answer_form` fields and can post `answer` when they add form rendering. A parked resume carries the same validated JSON in the `_answers_prompt` block, because there is no in-process tool result to return it on.

**Human items ("Needs you").** Behind the per-account flag `meta_data.human_items_enabled`, an `ask_user` question becomes a human item: the same `ApprovalRequest` row (same route, quorum, notifications and audit) with nullable item columns (`item_kind` decide/act/provide, declared `urgency`, `due_at`, `repo_key`, `last_polled_at`, `answered_via`, `dialog_shown`, `picked_up_at`, `defaulted_at`, `held_at`, `delivery_stale_at`, `terminal_token_hash`), all NULL for approvals and legacy rows. Model-supplied text (`blocks`, `source`, `continuation`, `default_option`, `apply_default_at_due`) stays in `tool_args`. The extra `ask_user` parameters are not part of the registered tool signature: a flagged account's `tools/list` advertises them and `DynamicFastMCP.call_tool` lifts them out of the arguments (as it does `justification`), so an unflagged account sees none of them (its schema is pinned by `tests/services/test_ask_user_backcompat.py`). A `continuation` of `resume` or `record` files the item and returns at once (`require_approval(file_only=True)`); such rows have no window deadline. Effective urgency is `now` only while a waiter read the item in the last 45 seconds (a token-bearing `GET /agents/items/{id}`, or the server-side wait loop, each stamping at most every 15 s), otherwise `today` (or `whenever` when declared); `ApprovalRequestResponse` exposes `effective_urgency` and `last_polled_at`. The CLI's local MCP bridge sends `X-Preloop-Ask-User: bridge` on `tools/list`, which then omits `ask_user` for a flagged account (filtered after the per-request cache read; `call_tool` is untouched), and uses `/agents/items` (agent credential, refused for unflagged accounts): `POST` files without blocking and returns a one-time token (only its hash is stored) and `terminal_answer_allowed` (false for a route requiring more than one approval, a form question, or `meta_data.human_items_terminal_answers: false`); `POST /{id}/terminal-answer` decides under the row lock with `answered_via="terminal"`, unverified, and is limited in `ApprovalService.record_terminal_answer` to one-approval `ask_user` rows because it skips the requester-credential rule and step-up; a loser gets `409` with the recorded answer and surface. There is no quorum bypass anywhere. An answered `resume` item, a `waiting` item whose caller is gone, and every applied default or correction get an `agent_control_command` row of kind `answer` (alive until acknowledged or 14 days); `/agents/notes/pending` offers it to every session of the item's user in the item's repository until `POST /{id}/ack` sets `picked_up_at`, the single truth for pickup, and flags it stale after 14 days. The delivered text carries exactly one provenance ("answered in Preloop by ...", which alone uses the operator-note framing; "answered in terminal, unverified"; or "default applied on ...; the person can still overrule it until ...") and the asking session's own brief, labelled as its own earlier plan. `POST /agents/items/expire` applies a permitted default to a past-due decide item (never under a route requiring more than one approval or to a form question; overrulable for 7 days; a later answer is delivered as a correction), leaves a decide item without one open and overdue, and holds act and provide items. The permission check denies agent tool calls that run `preloop answer`, an answering form of `preloop needs ack`, `preloop mcp-bridge`, or reach `/agents/items` directly; this is pattern based and best effort, not a security boundary.

**Defaults of unanswered questions.** `ask_user` accepts `default_option` for every account. `services/question_defaults.py` decides whether it may apply: the route's `question_defaults_on_timeout` (stored in `workflow_config`), then a route with `timeout_decision="approve"`, then the account governance default of the same name; unset is off, and the writes are closed to agent keys. An allowed question is stored with `timeout_decision="approve"` and `rule_context.default_on_timeout`, and its deadline is the call's window rather than the 7-day question window. The existing timeout sweep (or the next poll) settles it through `expire_if_overdue`, which reads the setting again under the row lock and then calls `ApprovalService.apply_item_default`, the same step that applies a human item's default at its due date. A refused default is recorded in `rule_context.default_refused` and named in the reply. The row gets `answered_via="default"`, `defaulted_at` and `auto_approved_reason="question_default"`, so no surface counts it as a human decision. A session whose wait had ended finds a note. A person can overrule for 7 days (`is_overrulable_default`); that clears `auto_approved_reason`, records `default_overruled` and delivers the answer as a correction, except to flow runs, where it is only recorded.

**Desktop control (`desktop_control`).** Taking control of a live desktop view (`POST /api/v1/desktop/views/{view_id}/control`) raises an approval with `tool_name="desktop_control"` when the account has another active user holding `decide_approvals`. `tool_args` carries the view, endpoint, agent, reason and `requested_by`. It is created with `create_approval_request` plus `send_notifications`, not `create_and_notify`, so no AI or bypass decision can stand in for a person, and `approve_request` (and the auto-approve paths) refuse it without a named user or from the requester. `update_approval_request` hands every settled request to `apply_control_decision` in `api/endpoints/desktop.py`: approved grants control for `min(view expiry, now + 600 s)` and publishes the relay's `mode` message; declined, cancelled or expired writes `desktop.control.denied`. Approvals expire lazily, so the requester's `GET /desktop/views/{view_id}` poll expires an overdue one. A single-admin account keeps the self-confirm with a reason.

**Local native defaults and lifecycle:** CLI onboarding installs permission hooks only with
`--approvals`. With no matching rule, recognized native reads return allow before
creating an approval; subject rules are evaluated even without a tool configuration.
The auto-created native route is not a first-use policy or a starter rule.
When the account has no approval route at all, an escalated call from a
Claude Code or Codex hook is not held: the endpoint answers
`native_hook_released` and the agent's own permission prompt decides, so a
fresh setup does not decline every shell command after the timeout. Matching
`require_approval` rules, flow executions and runtime plugins still create the
route and wait.
A pending native approval remains actionable in the console when email is the
only notification channel or no channel is configured. The hook waits for a
decision until its deadline. Decline and expiry deny the call. The request
carries a delivery warning for the Approvals page. Explicit
operator lifecycle changes stamp `native_hook_lifecycle` on the agent's bound API
keys in the same transaction: suspend releases reversibly, decommission/remove
release after revocation, and `suspend_block` keeps the gate blocking. Authentication
failures consult only this narrowly scoped instruction; they grant no MCP or gateway
access. Unknown keys and outages continue to fail closed. See
[local recovery](../guide/cli.md#console-lifecycle-and-local-recovery).

**Managed-agent linkage:** `ApprovalRequest` carries optional `managed_agent_id`, `runtime_session_id`, and `managed_agent_name` fields, populated from the runtime token context so approval surfaces can show which agent is asking. The endpoint and these identity columns are part of the open-source core. The per-agent native-tool interception adapters (Claude Code, Codex CLI, Cursor, OpenCode, OpenClaw, Hermes) and any future central per-agent/global policy UI live in Preloop Enterprise / the CLI.

**Route resolution.** Every account gets a default approval route seeded at signup with the account owner as approver (a startup repair pass heals legacy defaults and seeds accounts that missed it). Operators can additionally pin a specific approval route per managed agent from the Console's agent detail view (Tools & Governance → Native tool approvals); the pin is stored in the agent's subject-governance config (`approval_route_id`) and wins over the account default when the permission-check endpoint resolves a route.

**Account governance defaults.** `GET/PUT /api/v1/account/governance-defaults` stores account-wide native tool-approval defaults in the account's subject-governance metadata. Per-agent settings resolve through an explicit chain: explicit per-agent value → account default → enforce (fail-closed). Overrides are bidirectional: an agent can opt out of a permissive account default or relax a strict one, and the defaults response lists the per-agent override ids so the Console (Tools view: account panel; agent detail: inherit/override controls) can render effective state without N+1 lookups. When no native access rule matches, those defaults still decide whether the call is recorded and sent to a human.

**Local decision mirroring.** The CLI permission hooks compute a `client_decision` that mirrors, never widens, the host agent's own policy before raising an approval. The permission-check endpoint honours a client deny before native access rules for the same reason. Claude Code mirroring follows Claude's precedence (bypassPermissions → deny rules → ask rules → acceptEdits → allow rules → safe reads → ask); workspace `Write`/`Edit` in default permission mode deliberately stays "ask" because stock Claude Code prompts for them, so auto-allowing would swallow approvals the operator expects to see. Cursor keeps its own workspace-edit auto-allow because auto-applying edits *is* Cursor's default behavior; slash-rooted paths are treated as absolute on every host OS (Windows `filepath.IsAbs` alone would misroute `/etc/passwd` down the workspace-local branch).


**Runtime native policy delivery and wait budgets.** OpenClaw forwards locally
allowed intercepted calls as `client_decision: allow`; local denies remain
terminal. A matching native central rule can veto an allow or require approval;
without a matching rule the local allow does not create a human prompt. Hermes
has no mirrored local policy lists and sends intercepted calls as `ask`.
Coverage depends on the host actually invoking `before_tool_call` (OpenClaw) or
`pre_tool_call` (Hermes). Plugin-level off bypasses the gate; server-side native
approvals off only disables human escalation, so a matching require-approval rule
still applies.

Runtime route wait budgets default to 86400 seconds and accept integers from
30 to 86400 (`tool_approval_timeout_seconds` for OpenClaw,
`tool_approval.timeout_seconds` for Hermes). The maximum default accommodates
rule-selected routes whose timeout is not known before the blocking response.
HTTP waits add 15 seconds; Hermes' synchronous bridge adds another 15. Both
bundled nginx deployments give the exact permission-check endpoint 86460 seconds,
leaving ordinary API and gateway timeouts scoped separately. Route expiration
still determines the decision; these are transport ceilings, not changes to
route settings. Shorter configured waits may interrupt a pending decision and
follow the configured failure policy. Routes beyond 24 hours, external proxies
and host-level hook deadlines require separate deployment consideration.
