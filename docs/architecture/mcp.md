# MCP Tool Integration

Editions: Preloop (open source). Contributor documentation for this repository.

Preloop exposes one MCP endpoint to AI clients and evaluates policy before any
tool call reaches the underlying tool. The first half of this page is for
users connecting a client; the second half ("MCP Implementation") is for
contributors and covers HTTP transport, dynamic tool filtering, and the MCP
request path inside the FastAPI app.

## What MCP means in Preloop

MCP gives AI clients a standard way to discover tools, inspect their schemas,
and call them. Without Preloop the path is:

```text
AI client -> MCP server -> tool executes
```

With Preloop there is a policy decision in the middle:

```text
AI client -> Preloop MCP endpoint -> policy evaluation -> allow / deny / require approval
```

## Endpoint and transport

The preferred endpoint is `https://YOUR_PRELOOP_URL/mcp` over Streamable HTTP.
Existing `/mcp/v1` configurations remain supported. Both accept modern discovery
and legacy initialization; see the [protocol compatibility matrix](mcp-protocol-compatibility.md).
`preloop agents onboard` currently writes the compatible `/mcp/v1` alias for
supported agents. To configure the preferred endpoint by hand:

```bash
claude mcp add \
  --transport http \
  --header "Authorization: Bearer YOUR_API_KEY" \
  preloop \
  https://YOUR_PRELOOP_URL/mcp
```

Appending `/discovery` to an account or tool set URL opts that connection into
[discovery mode](../guide/tools/external-mcp.md#discovery-mode-for-agents).
The HTTP rewrite preserves the selected slug and marks the request context.
DynamicFastMCP presents two tools on the wire. Search uses the filtered list
and its caller-specific server names. Dispatch unwraps the target once before
the normal checks. Internal lookups for authorization and approval replay
still use the filtered catalogue.

## Caller scope and built-in tool names

OAuth authentication supplies the registered client ID as the `mcp_oauth`
runtime principal ID. The account's subject governance store keys client
rules by the pair of membership and registration IDs used by tool sets.
Token rotation and label changes preserve that identity. Both rule editors
validate the caller and lock the account on apply. Preview and live
evaluation use the same ordering. A matching scoped rule runs first.
Before requesting approval, the evaluator checks whether the ordered
general rules would deny the call. A denial wins and only the final
decision is audited.
New restrictions carry `inherit_on_miss` so a miss continues to the
authenticated member's rules, general rules and account defaults. The
member key comes from the authenticated user ID. A member can propose a
restriction for themselves. Owner approval rechecks the member, tools and
workflow under lock before saving the decision and rule together.

With `propose_rule_changes`, a policy and tool reader can also choose any
active account member, connected MCP client or account agent. These drafts
use the policy proposal queue. A policy manager can apply them after the
server rechecks the proposer's grants, caller and reviewed revision.
The queue audits submission and decision in their respective transactions.

A tool rule's optional `approval_behavior` can be `every_call`, which
prevents issuing and consuming scope grants, or `attended_only`, which
denies unattended calls during evaluation. Both are stored on scoped rules
and round-trip with general rules in the policy document.

The account column `prefix_builtin_tools` defaults to false. DynamicFastMCP
projects names from the caller's filtered catalogue for listing and discovery.
Only a visible built-in can supply a prefixed alias. The gateway resolves that
alias before tool set, justification and policy checks. The cache, approval
records and tool configurations retain canonical names. The signed-in
profile carries the preference so both consoles can display the exposed
spelling without granting access to account governance settings.

The account column `mcp_connection_note` holds an optional note of up to
2,000 characters. The caller's context carries it, and a FastMCP middleware
adds it as `instructions` to that caller's own `initialize` or
`server/discover` result. The server object is shared by all accounts and
never holds a note. Discovery endpoints also append it to the `search_tools`
description. `PUT /api/v1/account/connection-note` needs `manage_tools`,
writes an audit entry and refuses agent and runtime credentials.

## What happens on a tool call

1. **Authentication.** The client presents an API key or runtime credential.
2. **Tool filtering.** Preloop lists only the tools this caller should see.
3. **Policy evaluation.** Ordered access rules decide allow, deny, or require
   approval.
4. **Execution or approval.** Allowed calls run. Approval-gated calls wait for
   the configured workflow. Denied calls return an MCP error the agent can act
   on.

```mermaid
sequenceDiagram
    participant Client as MCP Client
    participant Preloop as Preloop
    participant Rules as Access Rules
    participant Route as Approval Route
    participant Tool as Target Tool

    Client->>Preloop: tools/call(...)
    Preloop->>Rules: Evaluate ordered rules

    alt allow
        Rules->>Tool: Execute
        Tool-->>Preloop: Result
        Preloop-->>Client: Result
    else deny
        Rules-->>Preloop: Deny with message
        Preloop-->>Client: Error
    else require approval
        Rules->>Route: Create approval request
        Route-->>Preloop: Pending / approved / declined
        Preloop-->>Client: Blocking or async response
    end
```

## Management bridge

The bridge compares each installed OpenAPI method, path and operation ID with
`backend/preloop/catalog/operation_classes.yaml`. New operations require an
explicit review. A missing or mismatched review prevents dispatch. Changes to
the personal console switch are reserved for the person using the console.

The host must supply live admission for `preloop_find_operations` and
`preloop_call`. Both stay unavailable without the agent flag, account opt-in,
new console choice and verified owner session. An authorized write also needs
a server-side plan for reading, projecting and locking its targets. Protected
changes wait for the required decisions, then recheck authority and target
versions before applying the change and recording the receipts.

Each read row in the table ends with its kind: `plain`, `content` or
`closed`. A read without one is closed. Discovery lists every operation the
person's role allows, with its class and read kind. Operations reserved for a
person are listed too, marked `person_only` with the console form that does
the same thing and no schema, and are refused on every path. A write outside
the turn's grant is not rejected outright: the host may preview it as a review
card or answer with a form offer. Script mode keeps refusing such writes. See
[what the agent may read and change](flows.md#what-the-agent-may-read-and-change).

## Built-in tools and external MCP servers

One endpoint serves two kinds of tools. Built-in tools are Preloop's own (for
example `request_approval`, `get_approval_status`, and the issue tools that
appear once a tracker is connected). External tools come from MCP servers you
add on the Tools page and are proxied through Preloop. Both are governed by
the same access rules and approval routes. See
[Built-in Tools](../guide/tools/builtin.md) and
[External MCP Tools](../guide/tools/external-mcp.md).

The tool list is not static. It depends on the caller (API key or managed
agent, see [Subject-Scoped Governance](../guide/concepts/subject-scoped-governance.md)),
the connected trackers, the registered MCP servers, and per-tool enablement.
If an available built-in and an external tool share a name, Preloop lists
and calls the built-in under that name. Add a prefix to the external server
to expose both. When the built-in is disabled, an available external tool
can use the bare name and retains its own rules and approval route.

## Policy proposals and replay

[Management tools](../guide/tools/management.md) use the governed MCP dispatcher.
Proposal diffs and replay evidence live separately from executable tool approvals.
Only the console decision routes can commit a reviewed change. They lock the
account policy, repeat validation and commit the rules, status and audit entry
together. Delivery links carry no decision token.

The approval expiry job locks one due proposal at a time, skips locked rows
and commits the reminder claim before delivery. It checks chat and webhook
receipts by ID and records accepted and failed deliveries per channel.
Only the delivery indicator appears in proposal responses.

An individual tool proposal binds the selected tool identities, ordered rules,
defaults and approval routes. A caller proposal also compares saved and proposed
access for that caller. The preview includes all rules. New conditional
proposals on the same tool can apply in either order when their conditions
are independent. Edits track the original rule by ID. A change to that rule
still causes a conflict.
Broader imports and older proposals without this evidence still need their
original base. Declining with a reason records it in the proposal and audit
log and emails the proposer when their notification settings allow it.

For a caller rule in conflict, **Request an update** declines the old
proposal and keeps the feedback in the proposer's list until expiry or
resubmission. For a new rule or an unchanged original, the proposer can
submit the saved change with `POST /api/v1/policies/proposals/{pid}/resubmit`.

When the original rule has changed, **Reopen the rule** loads its current
revision and prefills the proposed edit. After checking the edit, the
proposer sends `POST /api/v1/policies/proposals` with the old proposal ID in
`replaces` and the current `rule_revision` in `scoped_rule` or `member_rule`.
A stale revision returns 409 and leaves the original proposal intact.
If the rule is gone, neither recovery action is available. The proposer can
check the remaining rules and start a new proposal.

Both routes lock the original proposal, recheck permissions and validate
the change against current rules. They queue a new proposal and retire any
live conflict in one transaction. The new proposal needs independent approval.

A batch of tool edits shares one proposal, expiry and decision. General
rules use the policy import transaction. Caller rules use one explicit list
of tool IDs and one caller. Review rechecks the caller, route and tools
before staging the entire list in the account transaction. The proposer
cannot apply or decline a batch, even if they later gain review access.

The console reads member summaries at `GET /api/v1/policies/proposals/mine`.
Withdrawal at `POST /api/v1/policies/proposals/{pid}/withdraw` locks the
proposal by account and proposer before checking its status and expiry.
It shares the review lock, so only one transition can commit. A withdrawn
proposal leaves the pending queue and remains available through its link.
MCP list and get expose the caller's console summaries alongside that
credential's history. Simulation still requires the original credential.

## Blocking and async approval

With blocking approval the tool call waits while the workflow runs and
returns the final result in the same call. With
[async approval](../guide/approvals/async-approvals.md) the call returns at
once with a pending state and a request id, and the agent polls
`get_approval_status` until there is a decision and a result.

A policy-gated tool is an ordinary tool protected by access rules: the agent
calls it and Preloop decides whether approval is needed. `request_approval` is
different: the agent asks for approval as a deliberate step, useful when an
action spans several steps or the agent wants to give context first.

Related: [Safety Layer](../guide/concepts/safety-layer.md),
[Policy-as-Code](../guide/concepts/policy-as-code.md).

## REST APIs as tools

A server with transport `rest-api` has no MCP server behind it.
`rest_api_operation` holds what the API document offers. A review publishes the
selected operations as ordinary `mcp_tool` rows, and `RestApiClient` replaces the
MCP session as the last hop. Rules, approvals, tool sets, credentials and audit
do not know the difference. The published definition, the read-only switch and
the address are checked again right before the request is sent.
`rest_api_service.spec_base_urls` keeps the servers the document names, and every
answer about one service warns when its address has another host. See
[REST APIs as tools](../guide/tools/rest-api.md) for setup and limits.

## MCP Implementation
The MCP server is implemented directly within the FastAPI application using a custom
extension of FastMCP. This provides several advantages:
- **HTTP Transport:** Natively supports HTTP-based MCP clients via StreamableHTTP,
enabling secure remote access.
- **Unified Authentication:** Leverages the same JWT authentication as the rest of the
API.
- **Code Reusability:** Directly calls internal services and CRUD operations, reducing
code duplication.
- **Scalability:** Benefits from the same deployment and scaling infrastructure as the
main API.
### Dynamic Tool Filtering
The MCP server implements per-user dynamic tool filtering using `DynamicFastMCP`, a
custom subclass of FastMCP:

**Implementation Details:**
- **`DynamicFastMCP`** (`preloop/services/dynamic_fastmcp.py`): Extends FastMCP and
overrides `list_tools()` and `call_tool()` methods
- **Tool Visibility:** Default tools (get_issue, create_issue, update_issue, search,
add_comment, estimate_compliance, improve_compliance) are only visible when the
authenticated account has one or more trackers configured. A tool whose definition
sets `default_enabled: false`, such as the two compliance tools, additionally needs
an explicit enable on the Tools page or a flow allow-list entry
- **User Context Propagation:** Uses Python's `ContextVar` for async-safe user context
storage across request boundaries
- **Authentication:** `PreloopBearerAuthBackend` validates JWT tokens and injects user
context into the request scope
- **Middleware:** `UserContextMiddleware` extracts authenticated user info and stores
it in a ContextVar for access during tool listing and execution
- **StreamableHTTP Transport:** Uses FastMCP's proven `http_app
(transport="streamable-http")` implementation for bidirectional streaming
- **Endpoint:** Mounted at `/mcp/v1` with full authentication and lifespan management.
  `/mcp` is internally rewritten to that mount before routing, without a redirect.
  The URL suffix is independent of the negotiated protocol and SDK major version.

**Listing cost:**
The stored definitions of an account's external tools are kept in memory per
process (`preloop/services/mcp_catalogue.py`). They describe tools and carry no
credentials and no permission. Each listing first asks PostgreSQL for the row
versions of the account's inventories and tool settings, so a rescan or a
changed setting shows on the next request of every replica. Tool sets, rules,
grants, member OAuth inventories, restricted runtimes and flow allow-lists are
evaluated per request and never cached there. The Python wrapper that calls an
external tool is built when the tool is called, not when it is listed.

**Member inventories:**
A listing or search asks each per-member OAuth server which tools the caller's
sign-in includes (`preloop/services/member_inventory.py`). Every request first
resolves the caller's connection and checks its grant. Only the upstream answer
is shared: equal concurrent questions are asked once, and an answer is reused for
up to 30 seconds while the account, member, connection and server are unchanged.
A reconnect, revocation, token rotation or server change leads to a new question,
on every replica. Each server has 5 seconds. A server that fails or takes longer
keeps its stored tools listed, as unknown is not the same as empty, and never
holds back the others. Failures are not remembered.

**One call, one server:**
A `tools/call` contacts only the server it calls. The SDK runs `tools/list`
before a modern call to compare its `Mcp-Param-*` headers with the tool's schema.
`DynamicFastMCP` answers that lookup with the called tool alone, and only if its
schema declares `x-mcp-header`. Dispatch checks the called server's live inventory
on its own session, whatever a listing showed.
Dispatch still selects the route from the caller's whole catalogue, but resolves
justification settings for the called tool only. A listing never reuses that
catalogue.

**Garbage collection:**
A full Python collection stops every thread, the event loop included. At the end
of startup the API exempts all objects loaded so far (`gc.freeze`), so a full
collection walks only what requests created. Work that creates objects for every
tool on every call makes full collections more frequent; reuse the catalogue's
shared entries instead.

**Tool Registration:**
All built-in tools are registered in `preloop/services/initialize_mcp.py` using
FastMCP's `@mcp.tool()` decorator, then filtered at runtime based on user context.
Tools whose advertised schema must match the REST catalogue exactly take their
description and JSON schema from `preloop/tools/builtin_defs.py` and are added with
`FunctionTool.from_function`, so `preloop/api/endpoints/tools.py`,
`initialize_mcp.py` and `dynamic_mcp_server.py` cannot drift apart.

### Session search tool

`search_sessions` lets an agent query the runtime session corpus before
repeating work it already did. It is default-off, scoped to the calling agent's
own sessions unless an operator grants the account wide scope, and its answer is
size-capped so a search cannot flood a context window. The tool definition lives
in `preloop/tools/builtin_defs.py`, the scope and cap rules in
`preloop/services/agent_session_search.py`, and the guide is at
[docs/guide/agent-session-search.md](../guide/agent-session-search.md). Every
call it makes is audited with the agent as the actor; what the row carries is
described in
[docs/guide/session-search-audit.md](../guide/session-search-audit.md).

### Artifact deposit tool

`deposit_artifact` lets an agent that only has the Preloop MCP URL store a file,
image, transcript or text on its own runtime session (#1081). The session comes
from the session-bound key, never an argument; a key without one gets the tool
error `artifact_no_session`. The input is one MCP `ContentBlock` (`text`,
`image`, `audio`, `resource`, or a `resource_link` to an artifact of the same
session, which copies it with new labels as a child). Storage, the `artifact`
timeline row and every error code are the deposit service
(`preloop/services/artifact_deposit.py`); the MCP adapter is
`preloop/services/artifact_mcp_tools.py`. The result is a `CallToolResult` with
one `resource_link` block (absolute URI under `PRELOOP_URL`) and the artifact
descriptor as `structuredContent`. Errors are tool errors whose text starts
with the deposit API's code string. Default-off: enable it on the Tools page or
list it in a flow's `allowed_mcp_tools`.

### Artifact read tools

`search_artifacts` and `get_artifact` (#1104) are the read half of
`deposit_artifact`, for example for a scheduled evaluator. Both are
default-off. Scope follows `search_sessions`: `own` (default) is the artifacts
of sessions the calling agent identity (`runtime_principal_id`) ran, across
runs (for a flow execution, whose principal is the execution id: every
execution of the same flow); `account` needs the `artifact_search.account_scope` grant in the
governance store (read in core by `account_scope_granted`, written by the Preloop Enterprise plugins) and
is refused as `account_scope_not_granted` without it. `get_artifact` answers an
id outside the caller's scope with `artifact_not_found`. Results use the shared
MCP mapping (`preloop/services/artifact_shapes.py`): `ResourceLink` blocks for
search hits, an `EmbeddedResource` (text up to `max_bytes`, small binaries up to
1 MiB) or a `ResourceLink` for a read, with `truncated` in
`_meta["preloop.dev/artifact"]`. Every call writes an audit row
(`resource_type` `runtime_session_artifact`, action `query` or `read`, actor
`source` `mcp`). Code: `preloop/services/agent_artifact_read.py`; guide:
[docs/guide/artifacts.md](../guide/artifacts.md#reading-artifacts-from-an-agent).

### Outcomes and `report_outcome`

An account defines **outcomes**, units of delivered work the Overview counts
next to pull and merge requests, issues and published files
(`/api/v1/outcomes/definitions`, at most 50 per account). A definition
matches one of three things:

- `tool_call`: a succeeded governed MCP call of one tool (and optionally one
  server), with up to five top-level argument equality filters. Matching runs
  in `_persist_tool_call_activity` right after the activity row is written,
  because argument values exist only in memory there; they are compared and
  never stored. A call a built-in kind already counts is skipped, so
  nothing counts twice: a work action the Delivery card counts (an opened,
  merged or updated pull/merge request or issue) or a `deposit_artifact`
  that stores a document or generated file. Comments, reviews and other
  deposits (screenshots, recordings, traces) can be outcomes. A definition
  on a tool whose every call on that server is a built-in output is refused
  (`already_builtin`).
- `flow_result`: a finished run of one flow with a listed status and
  matching top-level `result` keys, next to each
  `record_execution_finished_safely` call site. Runs whose `result.pr_url`
  is a pull or merge request are left to the built-in kinds.
- `reported`: an agent calls `report_outcome(type, reference, summary)`.
  Default-off; the first reported definition of an account turns it on
  unless the account already set it. A report is self-reported unless an
  approved approval request carries the call's correlation id.

Each match is one `outcome_event` row (unique per definition and source, so
live matching and the 30-day backfill are idempotent). Matching failures are
logged and never change a tool result, an activity row or a run. Code:
`preloop/services/outcome_matching.py`; reads in
`preloop/models/crud/overview_pulse.py`, which also splits each session's or
run's priced gateway spend evenly over the outputs it produced
(`attributed_spend`).

### Issue tools

`get_issue` and `update_issue` carry the issue triage surface. There are no separate
triage tools: triage is an option on the standard pair.

`get_issue(issue, include=None)` returns the synchronized issue. `include` accepts:

| Value | Added to the response |
| --- | --- |
| `label_catalog` | `label_catalog`, `complexity_scheme`, `risk_scheme`, `readiness_scheme` |
| `revision` | `expected_revision`, `provider_issue` |

Any `include` entry also sets `triage_limitations` and `concurrency`, and makes the
call read the tracker live rather than only the local snapshot. An unknown entry is
a 422. Without `include`, `get_issue` performs no provider read and the triage fields
stay `None`.

`update_issue` keeps its metadata parameters and adds `expected_revision`,
`assessment`, `complexity_label`, `risk_label` and `readiness_label`. A triage write needs both `expected_revision`
and `assessment`, returns the triage receipt instead of the plain update response,
and may not be combined with `description`, `status`, `priority`, `assignee`,
`labels`, `add_reaction` or `remove_reaction`; `title` is allowed. The triage write
is GitHub and GitLab only.

A person who calls `get_issue`, `update_issue` (including the triage write),
`add_comment` on an issue, `create_issue` or `create_pull_request`, including through
a personal API key or a flow run, needs the matching role permission: `view_issues`
to read, `edit_issues` to update or comment, and `create_issues` to open an issue or
pull request. An agent that signs in with its own managed credential is not a
member and holds no role. For these calls its tool selection and approval rules
decide, and it never inherits its creator's roles. The REST issue routes still ask every
caller for the role when roles are enforced.

Triage writes record a server-written receipt on the issue. Flow trigger suppression
keys on that receipt, not on which tools a flow selected, so any flow that produces a
matching write is suppressed and a lookalike event without a receipt is not.

**Benefits:**
- Zero performance overhead for tool registration (happens once at startup)
- Dynamic filtering happens only during tool list requests
- Full compatibility with FastMCP's StreamableHTTP implementation
- Backward compatible with existing authentication infrastructure

## Database session lifetime

Native MCP tool functions own a lazy database session per invocation through
`_with_tool_db`. The dependency generator remains alive until the tool finishes,
and the session closes on success, error, or cancellation. FastMCP invokes these
functions directly, so FastAPI does not manage their database dependencies.

Successful calls commit any remaining active transaction without expiring loaded
ORM attributes. Errors and cancellation roll back before cleanup; failed
rollbacks invalidate the connection. Database exceptions, including those wrapped
by HTTP errors, return a generic message without SQL or bound parameters. Error
classification uses exception types and chains, not provider message text.
Compliance batch tools also roll back and sanitize database failures caught per
item, so the next item can use the session normally.

This boundary does not make external tracker writes or earlier CRUD commits
atomic: database rollback cannot undo them. Check the provider outcome before
retrying a write after a database failure.

Pull request and comment tools resolve tracker configuration and identifiers,
then close their read transaction before awaiting external tracker operations.
The tracker factory currently constructs clients without network I/O. Proxied
MCP tools likewise snapshot server configuration and release the database session
before connecting or calling a remote tool. Database writes after a provider
response can reopen the invocation's session and are still covered by final
cleanup. Concurrent provider waits therefore do not each reserve a database
connection on these paths.

## MCP Flow (Integrated HTTP)
1.  **MCP Client Request:** An MCP client (e.g., Claude Code) sends a tool request using streamable HTTP transport to the MCP server (e.g., `/mcp/v1`). The request includes the standard MCP payload and an `Authorization: Bearer <token>` header.
2.  **Preloop API Server:**
    *   Authenticates the request using the JWT token.
    *   Routes the request to the appropriate MCP tool endpoint.
    *   Validates the incoming MCP parameters against the Pydantic schema for that tool.
    *   Executes the tool logic, interacting with other Preloop services and `preloop.models` as needed.
    *   Formats the result into the standard MCP JSON response format.
3.  **MCP Client:** Receives the HTTP response containing the tool's output.

The `preloop tools list|describe|exec` CLI commands reuse this same `/mcp/v1` surface, so the backend remains the single source of truth for tool visibility and policy enforcement.

## Flow agent browsers

A flow agent that drives Chromium inside an execution environment does not
send that traffic through this MCP endpoint. Origin enforcement for that
browser is the egress proxy, documented in
[Browser access for flow agents](../guide/flows/browser-access.md). Tool
filtering and `allowed_mcp_tools` on this page are not a network boundary.

## Governed usage rows

Each governed tool call writes one `runtime_session_activity` row. `status` is `succeeded`, `refused` (a policy or approval denial), or `failed` (the handler or the upstream server errored). Older rows may still say `success`; readers treat any status that starts with `succ` as success. The row does not store the argument payload. `metadata.arguments_summary` is key names and sizes, and `metadata.arguments_hash` distinguishes same-shape calls for loop detection. `metadata.started_at` is the call start, so a timeline can match a parsed "detected" marker (stamped at start) to the row (stamped at end) for calls longer than a few seconds. The execution detail's `mcp_usage_logs` entries expose `status`, `summary`, `error`, and `arguments_summary` rather than the raw metadata object.

## API-key scopes and delegated grants

API-key scopes are retained in MCP request context: `mcp:read` permits
discovery and resource/prompt reads, while `mcp:write` permits tool invocation.
These checks precede dispatch and preserve the independent account, runtime,
tool-list and policy limits. REST and console channels confine MCP-only keys;
discovery, telemetry and enrollment credentials retain their narrow surfaces.
See [agent credential boundaries](../security/agent-isolation.md).

MCP calls with delegated-grant introspection resolve the prefix/first-wins server
through CRUD once and copy its dispatch configuration before releasing the DB.
The exact forwarded bearer/OAuth token is checked with RFC 7662 before access
rules, after approval waits, and after client connection waits. A call keeps the
same owner/configuration throughout; asynchronous approval replay starts a fresh
snapshot and grant check. Inactive grants, missing scopes and unavailable
introspection have separate denial reasons. Only explicit fail-open allows an
unavailable result. Hash-keyed bounded caches limit revocation delay to the
configured TTL (at most 300 seconds); expiry shortens it. Safe grant metadata
flows into policy and tool-call audits, whose account-scoped consent index is
built concurrently. Synthetic simulation does no introspection HTTP. See
[Delegated grants](../guide/grant-introspection.md).

## Flow state

`get_flow_state` and `put_flow_state` (default off) give a flow execution
key/value JSON storage that outlives the run (`flow_state` table, one row per
flow and key). The flow comes from the execution-bound credential. Each call
re-reads the key binding and the flow's current `allowed_mcp_tools`. Writes
carry a version for compare-and-set and are capped at 256 KB per value and 32
keys per flow. Keys under `preloop.` are written only by platform features
(the CI health ledger); runs can read them. Owners use
`/api/v1/flows/{flow_id}/state`. See [Flow state](../guide/flows/flow-state.md).

## CI health collector

`ci_health_report` (default off, flow executions only) reads GitHub Actions or
GitLab CI on the server with the tracker's stored credential, after the same
repository and tracker-scope checks as `get_pull_request`. Code lives in
`services/ci_health/`:

- `providers.py`: the adapters behind the `CiProvider` protocol.
- `transport.py`: GET only, a shared request budget and rate-limit floor,
  and tail-capped log streaming.
- `signatures.py`: pytest, go test, vitest, jest and JUnit.
- `aggregate.py`: the per-workflow and per-job numbers.
- `ledger.py`: the failure ledger, stored as reserved flow state
  `preloop.ci_health` with compare-and-set.

Completed runs' jobs and log findings are cached in process. See
[CI health collector](../guide/flows/ci-health.md).

## Current flow definitions and change proposals

Every ordinary flow execution can call `list_flow_executions` with an empty
`request` to see its own earlier runs. A page contains up to 25 summaries.
The default window is 14 days, with a maximum of 90. Use `next_before` as
the next request's `before`. Each page uses the calling run's start time as
the window end. The aggregate covers the whole window. The success rate
uses finished runs and the no-op rate uses finished runs with a recorded
`early_stop` boolean. The failure rate uses runs with an end time and a
success or failure status. It excludes skips, stops and unfinished runs.
Missing observations return null. Cost is in USD as recorded. Each run
carries `model_requests`, the number of model gateway
requests it made (one per model turn, the count `max_turns` is enforced on). A delivery without a matching publisher acknowledgement remains
unconfirmed. The summary includes the run's revision, failure category,
bounded result text, explicit early-stop marker, recorded action count and
reported action, issue and pull request counts. Missing counts remain null.
The summary excludes logs, workspace contents and raw results.
With `review_thresholds`, the tool flags a high failure rate or a high
early-stop rate among successful runs with recorded markers. An early-stop
flag prompts inspection of the result and the flow's expected deliverable.
With `compact: true` the tool returns only the window's aggregates, the run
counts by status (`by_status`), failure counts by category
(`failure_categories`), `successful_runs`,
`successful_runs_with_recorded_action` and the review signals, with no run
summaries, so a reviewer can screen many flows cheaply. `inspect_flows` with
a `flow_id` and `include_prompt: false` returns the definition without its
prompt and reports the prompt's length as `prompt_chars`.

To review another flow, grant the history and inspection tools and choose
**May review flows** under the reviewing flow's **Governance** section.
The default scope covers flows with exactly the same single trigger project.
An operator can select a project, specific flows or the account. Project and
account scopes accept an exclusion list (`exclude_flow_ids`, for example
canary or other reviewer flows) and skip disabled flows unless
`include_disabled` is set. Selected flows are reviewed whether enabled or
not. A flow can never review itself. All reads
check account, resource visibility and the applicable tracker scope.
Restricted CI reviews retain their isolated execution policy.

The disabled **Weekly flow review** preset runs on Mondays at 07:00 UTC.
Choose a model, configure its scope and enable the flow to begin. It reviews
14 days of history and reconciles previous decisions in flow state. It
screens every flow with one compact history call and skips flows without
runs in the window. Only flagged flows (a review signal, or a share of
successful runs without a reported action at or above
`no_action_rate_threshold`; logged commands and tool calls do not count)
get run pages and a definition
read; for those it reads the current prompt to identify which output is due
and checks successful runs for evidence that they delivered it. An early stop
on a quiet trigger can be expected. A result that explicitly skipped work
the prompt required counts against the no-action threshold. Missing result
or delivery evidence is reported as unknown. Failure findings include the
top recorded categories and examples.

Edit the schedule payload to adjust the review thresholds. The failure
threshold accepts 0 through 1. The no-action threshold accepts values
above 0 through 1. The minimum applies to completed runs for the failure
check and to successes with an explicit `early_stop` marker for the
history tool's early-stop signal. To assess usefulness, the reviewer uses
the newest assessable successes where output was due and can use evidence
from run results without that marker.

| Schedule input | Default | Finding |
| --- | --- | --- |
| `minimum_runs` | `10` | Minimum sample for either check. |
| `failure_rate_threshold` | `0.20` | The failure rate exceeds the threshold. |
| `no_action_rate_threshold` | `1.0` | The share of eligible successes without the required action meets or exceeds the threshold. |
| `window_days` | `14` | History window and proposal evaluation window. |
| `max_flows_per_run` | `20` | Flows reviewed per run; the rest, least recently reviewed first, wait for the next run. |
| `max_pages_per_flow` | `1` | Pages of 10 run summaries read for a flagged flow. |

The defaults keep a review of 20 flows well under 1M tokens. The preset runs
in the read-only sandbox: no shell and no writes except its own flow state
(`put_flow_state`) and change proposals (`propose_flow_change`), which a
person approves before anything changes. Codex, which refuses any write
that needs approval under the read-only sandbox, is configured to allow
exactly those two tools (`READ_ONLY_SANDBOX_FLOW_WRITES`); Preloop's own
approval rule still applies to them.

The preset submits up to three concrete proposals per run. Its final
report lists every reviewed flow, citing evidence for each finding and
giving the disposition when it proposes no change. The agent reports
through its final answer and confirms completion in the execution log.
A proposal names the target and its exact configuration revision.
The server verifies cited execution IDs and computes the named metric.
With only execution IDs, it records runs per day for the follow-up.
Prompts, model bindings, schedules, trigger subscriptions, existing tool
grants, run limits and public preset links are reviewable. The proposer
cannot change its own authority.

Open **Flows → Review proposals** to read the diff and evidence. Accepting
applies a new revision in the same transaction as the decision and audit
record. Only a signed-in console session can change the review scope or
decide a proposal: API keys, paired channel actions and `preloop` CLI login
tokens get 403. A changed base marks the proposal stale. Rejection records the note.
Historical proposals with unverified evidence remain readable as stale.
The proposer reads its decisions with `list_flow_change_decisions`. After
the evaluation window closes, the tool computes the same metric over an
equal window starting at application. The comparison describes an observed
change and carries the sample size.

## Inbound OAuth client connections

`GET /api/v1/connected-mcp-clients` groups active access and refresh tokens by
account, membership and OAuth client registration. Account administrators can
inspect their account's connections. Other members see their own. First use,
last use and tool-call counts come from observations across token rotations.
HTTP activity refreshes the timestamp at most once per minute between tool
calls. Tool dispatch increments the counter on the outer invocation.

`DELETE /api/v1/connected-mcp-clients/{user_id}/{client_id}` revokes the
membership's access and refresh tokens and consumes its unused authorization
codes. Revocation and token issuance serialize on the same identity lock.

## MCP presentation contract v1

The endpoint on each client connection selects presentation. Keep the existing
URL to preserve native tool names. For a saved set, put `/sets/{slug}` after
`/mcp/v1` and before the presentation suffix. For example, the set named
`docs` supports `/mcp/v1/sets/docs/discovery`.

| URL | Client sees | Availability |
| --- | --- | --- |
| `/mcp/v1` | Individual tools | Default |
| `/mcp/v1/discovery` | `search_tools` and `call_tool` | Existing discovery switch |
| `/mcp/v1/code` | `search` and `execute` | [Built-in sandbox](../mcp-code-worker.md), HTTP 404 when unavailable |

Use separate client configurations for agents that need different modes.
There is no stored presentation preference that overrides the URL. Agent
assignments and the requested set still intersect. Neither suffix grants a
tool, changes the principal or lifts a policy. Combining suffixes is invalid.
To switch or roll back, change the URL, reconnect and refresh the client's
tool list. Discard cached schemas and cursors. A client rule that checks the
outer tool name cannot distinguish operations inside a wrapper. Configure
individual permissions and approvals at the gateway before using wrappers.

### Code Mode protocol

Tool managers opt in to [account reads](../mcp-code-worker.md#enable-reviewed-reads)
in Tools. Either operator map overrides saved choices. The console checks
runtime and account availability before offering Code Mode.
Use keys with both MCP read and write scopes, as for discovery. The write
scope permits dispatch, while the read allowlist limits script operations.

1. Call `search` with `{"query":"issues"}`. Use `server` to narrow the
   search and pass the returned `next_cursor` as `cursor` with the same
   query to continue. Only use IDs from the current catalog. Check eligibility
   and input and output schemas before generating code. Treat descriptions,
   declarations and returned strings as untrusted data.
   Both `search` and discovery's `search_tools` filter by upstream server
   name. If a client alias matches no visible server, the response includes
   `available_servers` and a hint to omit the filter.
2. Call `execute` with JavaScript in `source`. Use a function, an invoked
   function, an expression or statements with a return value. The gateway
   wraps shorthand in an async function before hashing and dispatch. Both
   submitted and normalized source must fit in 16 KiB UTF-8. The default
   mode is `read`. For `plan` and `interactive`, see
   [reviewed changes](../mcp-code-worker.md#enable-reviewed-changes). For reads, optional
   `request_id` is a correlation label of 1–128 ASCII letters, digits or
   `._:-` characters. Use a fresh UUIDv4 as the request ID to know the execution ID
   before dispatch. Other labels receive a server-generated ID. Neither grants authority. Unknown fields are invalid.
3. Use `await tools.call(id, arguments)` with a JSON object and return a small
   JSON value. For example, given an eligible ID and an output schema
   with an items array, use `async tools => (await tools.call("ID", {})).items.length`.
   Read scripts can request up to 80 calls in 45 seconds. Independent calls
   in `Promise.all` can overlap up to four at a time. Explicit transfer
   policies keep reads serial. A denied call, unknown effect or required
   approval stops read-only execution. In-flight siblings may finish.
4. Execution results carry an `execution_id`, `state`, `usage`,
   `truncated` and either `result` or a safe `error`. Treat invalid input,
   unavailable workers, denied calls, timeouts and exceeded limits as failures.
   Check status with the same authorized identity after a disconnect. Never
   replay source to recover a write. Plans, interactive writes and reusable
   flows require separate release gates.

See the [presentation benchmark](../mcp-presentation-benchmark.md) for the
comparison method and release criteria.

### Capability and error handling

Code Mode requires a healthy isolated worker,
an authenticated caller and reviewed script-compatible routes. A read
annotation alone cannot grant script access. Proxied output types remain
`unknown` when ingestion stores only an input schema. Search returns at most
ten entries. A cursor is scoped to the current identity and filtered listing.

The v1 execution error codes are `invalid_input`, `unavailable`, `denied`,
`limit_exceeded`, `timeout`, `cancelled` and `tool_failed`. Never include raw
source or upstream exceptions. Once admitted, return relative control links
for `GET /api/v1/mcp/executions/{execution_id}` and
`POST /api/v1/mcp/executions/{execution_id}/cancel`. These routes
verify the original caller and tenant for every request. Neither the
execution ID nor the link is a credential.
