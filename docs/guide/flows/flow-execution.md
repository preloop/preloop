# Flow Execution

Editions: Preloop, Preloop Cloud, Preloop Enterprise. Unless stated otherwise, everything on this page ships in open-source Preloop.

Monitor, debug, and manage flow executions. To create a flow first, see [Creating flows](creating-flows.md).

---

## Overview

Every time a flow triggers, an **execution** is created. An execution represents a single run of a flow, from trigger to completion.

**Execution Lifecycle:**

```
PENDING → INITIALIZING → STARTING → RUNNING → SUCCEEDED | FAILED | STOPPED
```

If a tool call requires approval, the execution stays `RUNNING` while it waits: there is no separate waiting-for-approval state.

**Key Features:**

- Real-time log streaming
- Complete audit trail
- Tool call tracking
- Approval integration
- Retry of failed/stopped executions
- Error debugging

---

## View executions

![The Flow executions page with runs, their status, model and cost](../../assets/screenshots/guide/executions.png)

### All executions

Open **Flows**, then go to `/console/flows/executions` to see every run across
all flows. To see the runs of one flow only, add `?flow_id=<flow-id>` (the
flow inventory card links there).

While runs are active, the **Flows** page also shows an **In flight** section
with up to five of them.

### Runs of one flow

1. Open **Flows** and select a flow.
2. The **Recent executions** section lists its last 10 runs.
3. A summary line above it shows the run count, runs in progress, estimated
   cost, the failure rate and average duration of recent finished runs, and
   when the flow last succeeded.

Open a run and select **Timeline** in either console. If a notification
failed, follow **Started by** to the earlier run. Its trigger shows what
came in. **On success** or **On failure** means the earlier result started
the next flow. **Agent called** means the agent chose the next flow.
**Retry** and **Resume** lead to separate attempts.

Choose **Open approval** for the request and its decision. A name appears
only for a recorded vote you can see. **Allowed · outcome unknown** means
the permission check passed. **Approved · call failed** means the tool
reported a failure after approval. Expand **Run receipt** to check what the
provider accepted. A review receipt confirms the post for the run, even
when several calls mention the same pull request.

Follow **Started next** to inspect a failed child. **Run tree and totals**
keeps deeper branches and usage together. Use **Show more starts** for
another page. The trail shows only work you can open. **Trigger unavailable**
means the starting event could not be shown. If the trail read fails, the
other Timeline events stay available and **Retry** reloads the trail.

### Real-time updates

Execution pages update in real time over a WebSocket connection. Status
changes, new log lines and new runs appear without a page refresh.

---

## Execution States

### PENDING

**Meaning:** Execution created, waiting to start

**What's Happening:**

- Waiting for available agent slot
- Loading flow configuration

**Next State:** INITIALIZING

---

### INITIALIZING

**Meaning:** Preparing the execution environment

**What's Happening:**

- Provisioning the isolated container
- Resolving model and MCP configuration

**Next State:** STARTING

---

### STARTING

**Meaning:** Container is starting up

**What's Happening:**

- Installing/configuring the agent CLI
- Running git clone and custom init commands

**Next State:** RUNNING

---

### RUNNING

**Meaning:** Agent is actively executing

**What's Happening:**

- Agent reading prompt
- Calling tools
- Processing results
- May pause for approvals: the execution stays RUNNING while a prelooped tool call waits on human approval

**Next States:** SUCCEEDED, FAILED, or STOPPED

---

### SUCCEEDED

**Meaning:** Execution completed successfully

**What's Happening:**

- Agent finished all tasks
- All tool calls succeeded
- Prompt goals achieved

**Final State:** Yes

---

### FAILED

**Meaning:** Execution failed

**Common Causes:**

1. Tool call failed (e.g., invalid arguments, server error)
2. Approval declined or approval request timed out
3. Agent error (e.g., unable to parse response)
4. MCP tool call timed out (default 600 seconds)
5. Out of API credits
6. A run limit stopped it (see [Failure categories set by the platform](#failure-categories-set-by-the-platform))

**Next Steps:**

- Check execution logs for error details
- Review tool call history
- Fix issue and click **Retry**

**Final State:** Yes (retryable)

---

### SKIPPED

**Meaning:** The flow's pre-check ran before the execution was dispatched and
found nothing to do. No agent started, nothing was billed, and no webhook,
comment or alert was sent.

**What you see:** a neutral **Skipped** chip, and on the execution page a
**Pre-check** panel with the reason, the rule that decided and each check's
result. Consecutive skips with the same reason fold into one execution with a
count. The executions list hides skips by default (**Hide skipped**). See
[Pre-check](flow-triggers.md#pre-check-skip-a-tick-when-there-is-nothing-to-do).

**Final State:** Yes

---

### STOPPED

**Meaning:** Stopped by a user

**How to Stop:**

1. Go to the execution details page.
2. Click **Cancel run**.
3. Confirm with **Cancel run**.

**Effect:**

- Agent stops
- Any in-progress tool calls may complete
- Execution marked as STOPPED

**Final State:** Yes (retryable)

---

## Read the execution details page

The details page lives at `/console/flows/executions/<execution-id>`. It shows
the status, timing and trigger at the top, and these tabs:

| Tab | What it shows |
|---|---|
| **Timeline** | The steps of the run in order, including tool calls and approval waits. |
| **Output** | **Summary**, **Result**, **Actions taken**, and, when the run failed, **Error**, **Why it stopped** and **Container exit**. |
| **Report** | The run's report, when the flow produces one. |
| **Transcript** | The agent conversation. |
| **Logs** | Streaming container and agent logs. |
| **Input** | **Trigger event** and **Resolved prompt** (the prompt after template variables were filled in). |

### Logs

The log panel shows up to 1,000 loaded lines at a time. Use **Earlier lines**
and **Later lines** to browse them, or **Load previous logs** to fetch older
history. Search and **Copy logs** include all loaded lines. Pause following
live output to keep your place while reading.

### Approvals

If the agent called a tool that requires approval, the run waits in `RUNNING`
until someone responds. Open the request from **Approvals** in the console to
see who approved or declined and why. See
[Async approvals](../approvals/async-approvals.md).

---

### Gateway Events and Metrics

For flows using a gateway-enabled model, you can inspect the model traffic and resource usage of an execution:

- **Gateway events** - Every model request/response routed through the Preloop gateway for this execution:
  ```
  GET /api/v1/flows/executions/{execution_id}/gateway-events
  ```
- **Metrics** - Aggregated execution metrics:
  ```
  GET /api/v1/flows/executions/{execution_id}/metrics
  ```

Both are also surfaced on the execution details page.

---

### Error details

If the run failed, the **Output** tab shows **Error** and **Why it stopped**.

**Example Error Messages (illustrative):**

**Tool Execution Error:**
```
Tool 'pay' failed with error: Invalid recipient email address
```

**Approval Declined:**
```
Approval request declined by alice@example.com
Reason: Amount exceeds budget for this month
```

**Tool Call Timeout:**
```
Tool call timed out after 600 seconds
```

**API Error:**
```
OpenAI API error: Rate limit exceeded
```

### Failure categories set by the platform

Some failures are decided by Preloop rather than by the agent. The execution
records one of these categories:

| Category | When |
|---|---|
| `default_limit_reached` | The instance default ceiling stopped the run. There are no built-in default ceilings: a flow runs without a token, turn or cost ceiling unless it sets `agent_config.limits` or the operator sets `PRELOOP_DEFAULT_MAX_TOTAL_TOKENS`, `PRELOOP_DEFAULT_MAX_TURNS` or `PRELOOP_DEFAULT_MAX_USD`. |
| `budget_exceeded` | A flow or account budget stopped the run. The category is kept even when the agent then fails on a call refused because the execution was closed. |
| `model_stream_idle` | The run reached its time limit and the agent log reported a silent model stream, or a completed model call lasted longer than the effective stream idle bound. For a recorded call, the execution message gives its duration and HTTP status. Lower `agent_config.stream_idle_timeout_seconds` for a supported harness to retry silent streams sooner, or try a different model or provider. |
| `model_transient` | A provider error interrupted the run, or the run reached its time limit after a recorded model call returned a 5xx. For a timed-out run, the execution message shows the call duration, HTTP status and idle bound. Check the provider or try a different model. |
| `timeout` | The run reached its time limit without recorded model-call or log evidence of a provider stall. Review `timeout_seconds` when the work needs a longer budget. |
| `repeated_upstream_failure` | The last model calls failed the same way (same request, error class and status). The gateway refuses the next call with HTTP 424 before contacting the provider, instead of retrying until the timeout. |
| `gateway_bypassed` | A private-runner Codex or Claude Code run produced model output without a gateway request. A flow can opt out with `agent_config.allow_unmetered_host_model: true` (never in read-only review). |
| `approval_denied`, `approval_timeout` | A command matched a `require_approval` rule, the run parked on an approval request, and the request was refused or expired. On approval the run resumes with that command allowed once. |
| `approval_unavailable` | An approval-required rule applies but the hosted harness could not install the Preloop hook that enforces it. |
| `hook_binding_invalid` | A hosted Codex run's native hook credential would be refused by `POST /api/v1/agents/permission-check`, so the run ended before the container started. No model call was made. |
| `review_publication_incomplete` | The flow requires a delivered review (`git_clone_config.review_publication.required`) and the code host never accepted one. See [Pull request review](pull-request-review.md#review-delivery-check). |

---

## Agent Runtimes

Each flow execution runs inside an isolated container. The agent type determines the CLI tool, configuration, and execution lifecycle.

### Supported Agents

The `agent_type` values the runtime accepts are `codex`, `gemini`, `opencode`,
`openhands`, `aider`, `pi` and `deepseek`. The most common ones:

| Agent | CLI | MCP Integration | Key Feature |
|-------|-----|-----------------|-------------|
| **Codex** | `codex exec` | Preloop MCP server | Fast non-interactive coding |
| **Gemini CLI** | `gemini` | MCP server via `settings.json` | Google ecosystem, stream-json output |
| **OpenCode** | `opencode run` | MCP server via `opencode.json` | Lightweight multi-provider agent |

### Execution Lifecycle

Every agent script follows the same lifecycle inside the container:

1. **Environment setup**: install CLI, configure model access, and set up MCP server connection
2. **Initialization commands**: git clone, custom init commands from the flow
3. **`PRELOOP_AGENT_EXEC_START` sentinel**: printed to stdout to signal the orchestrator that the agent is about to start. Success/failure detection is suppressed until this marker is seen, preventing false positives from setup output.
4. **Agent execution**: the CLI runs with the flow's prompt
5. **Exit code capture**: the container exits with the agent's exit code
6. **Post-execution sleep**: optional debug window (`AGENT_POST_EXEC_SLEEP` env var)

### MCP Server Connection

All agents connect to the Preloop MCP server for tool access. The connection is configured via environment variables injected into the container:

| Variable | Description |
|----------|-------------|
| `PRELOOP_MCP_URL` | Preloop MCP server URL (set automatically) |
| `PRELOOP_API_TOKEN` | Short-lived runtime token for authenticated MCP and gateway access |

Tools available to the agent are restricted to the flow's configured tool list. Approval rules and justification requirements are enforced server-side by the MCP server.

### Model Gateway Access

When a flow uses a gateway-enabled AI model, the agent does not need to talk directly to the upstream model provider. Instead, Preloop can inject managed gateway settings so model traffic flows through the Preloop control plane.

- **Gateway-enabled path**: the agent receives a managed base URL, model alias, and short-lived bearer token
- **Direct-provider path**: the agent uses provider-specific access when a gateway route is unavailable or intentionally disabled
- **Shared observability**: gateway requests are attributed to the account, flow, flow execution, runtime session, and runtime principal in one usage ledger

---

## Monitoring Executions

Use the **Flows** page (**In flight**), the executions list and each flow's
summary line (see [View executions](#view-executions)). For model traffic and
spend, open **Overview** (the console home page).

---

## Debugging Failed Executions

### Step 1: Review Error Message

1. Go to the execution details page.
2. Open the **Output** tab and read **Error** and **Why it stopped**.

### Step 2: Check Agent Logs

1. Open the **Logs** tab
2. Look for ERROR or WARNING messages
3. Find where execution stopped
4. Identify which tool call failed

If the flow uses a gateway-enabled model, also review the execution's gateway events and linked runtime session activity to confirm whether the failure happened during model routing, budget enforcement, upstream provider communication, or tool execution after model output.

**Common Log Patterns:**

**Tool Not Found:**
```
[ERROR] Tool 'deploy_production' not found in allowed tools
```
**Fix:** Edit the flow and add `deploy_production` to its allowed tools.

**Invalid Arguments:**
```
[ERROR] Tool 'pay' failed: required argument 'amount' missing
```
**Fix:** Update prompt template to provide 'amount' argument

**Approval Declined:**
```
[WARNING] Approval declined by approver: Reason: Budget exceeded
```
**Fix:** Adjust approval route or amount

### Step 3: Check Tool Calls

1. Open the **Timeline** tab.
2. Find the failed tool call.
3. Compare the arguments sent with what the tool expects.

### Step 4: Review Trigger Data

1. Open the **Input** tab and check **Trigger event**
2. Verify template variables resolved correctly
3. Ensure all required data was present

**Example Issue:**
```
Prompt Template: Amount: ${{trigger_event.payload.amount}}
Trigger Payload: {"payment": 1500}  # Wrong key!
Result: Amount: $ (empty value)
```
**Fix:** Update prompt to use `{{trigger_event.payload.payment}}`

### Step 5: Test with Simpler Case

1. Click **Run now** on the flow (this is a real run and spends real credits)
2. Provide minimal test data
3. See if it succeeds with simple input
4. Gradually add complexity

---

## Performance Optimization

### Reduce Execution Time

**1. Limit Tool Access**
- Only enable tools this flow needs
- Agent spends less time choosing tools
- Faster decision making

**2. Optimize Prompt**
- Be specific about which tool to use
- Provide clear success criteria
- Avoid ambiguous instructions

**Before (slow):**
```
Process the payment somehow and update the system.
```

**After (fast):**
```
1. Use the pay tool to send payment
2. Use the update_contract tool to mark contract as paid
3. Report the transaction ID
```

**3. Use Faster Models**
- GPT-5.4-mini is faster than GPT-5.4
- Claude Sonnet is faster than Claude Opus
- Test different models for your use case

**4. Reduce Prompt Length**
- Remove unnecessary context
- Keep it concise but complete
- Agent processes shorter prompts faster

**5. Parallel Tool Calls**
- If agent supports it, allow parallel execution
- Multiple independent tools can run simultaneously

---

## Retrying Executions

You can run a finished execution again from the executions list or the run page.

**From the UI:**

On a failed run, choose **Run again** to repeat the original event with the
current flow settings. Confirm only if it is safe to post another review or
comment. In the executions list and Classic, the same action is **Retry run**
after a failure and **Run again** after a success.

Choose **Fix and run again** to change the prompt, model or limit, reconnect a
tracker, or check a rule first. The run page puts this action first when it
can offer a fix for the recorded cause. Otherwise **Run again** comes first.

If you already fixed the problem, choose **Already fixed elsewhere**. Tracker
and rule findings are advisory when you retry without saving changes. If a
repository check blocks an edit, choose **Run without this change** to drop
the draft and review a retry with the current settings. The usual permissions,
runner requirements and spending limits still apply.

**From the API:**

```bash
curl -X POST 'https://<your-preloop-host>/api/v1/flows/executions/{execution_id}/retry' \
  -H 'Authorization: Bearer YOUR_API_KEY'
```

**How it works:**

- The new execution uses the same trigger and may post another review or comment.
  From the CLI, use `preloop flow retry <execution-id>`.
- Each retry creates a new execution linked by `retry_of_execution_id` and
  records the requester in the audit log. Duplicate webhook deliveries can still
  be skipped. The flow page shows recent same-commit skips and links to the run
  that already covers the commit.
- At the account's running limit, the new execution stays queued until a slot
  opens. Account and flow spend limits also apply.
- For a stopped PR repair, use **Retry run** on the latest failed or timed-out
  repair. This [manual retry](durable-implementation-feedback.md#retry-a-stopped-repair)
  leaves automatic turns unchanged. For a thread stopped because its flow was
  disabled, enable the flow and open the publishing run's follow-up preview.
- For a conversation continuation, send the request again in
  the conversation. To repeat a paused run that continued with an approval or
  child results, retry the original run from the start.
- Read-only reviews require their configured tracker event or restricted CI
  identity. Account operators who can edit flows can use
  [Recover GitHub App review](restricted-ci.md#recover-a-failed-github-app-review)
  on an eligible failed App review.

---

## Recovering lifecycle updates

To observe startup without missing an event between trigger and subscription,
connect to `/api/v1/ws/flows/{flow_id}/lifecycle` using Bearer authentication, wait
for `connected`, and then trigger the flow. This account-authorized route sends
only that flow's lifecycle events, each bounded to 8 KiB. It excludes logs,
results and tool arguments. Send text `ping` every 30 seconds to keep it open.

Track the largest `seq` for each execution. The flow stream uses
`sequence_domain: lifecycle`; a jump greater than one or `resync_required` means
re-read `/api/v1/flow-executions/{execution_id}/lifecycle?sequence_domain=lifecycle`.
Suppress older or duplicate events. Refresh after reconnect and at a bounded
idle deadline as well, because a missing last event has no successor to reveal
the gap. Read the normal execution/result and paginated logs endpoints for
retained details. Sequence cursors detect transport gaps; they do not establish
successful completion or publication.

For an already known execution, `/api/v1/ws/flow-executions/{execution_id}` sends
its database snapshot after subscription, before live events. Its `seq` uses the
full `execution` domain, so use the recovery endpoint without the lifecycle query
parameter. See [realtime architecture](../../architecture/realtime.md) for cursor
ordering, authorization, rollout and retention limits.
