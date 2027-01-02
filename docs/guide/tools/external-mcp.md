# Prelooping External MCP Tools

Editions: Preloop, Preloop Cloud, Preloop Enterprise. Unless stated otherwise, everything on this page ships in open-source Preloop.

Add external MCP servers to Preloop and wrap their tools with approval routes.

---

## Overview

**External MCP tools** are tools provided by MCP servers you connect to Preloop. Unlike built-in tools, these come from:

- Example MCP servers (like `example-mcp.preloop.ai`)
- Third-party MCP servers (Anthropic, community, vendors)
- Your own custom MCP servers

For a server on your computer, use the [runner](runner-mcp.md). It supports stdio and loopback HTTP.

If Preloop says that a server uses an internal address, the operator has [blocked
internal addresses](../../operations/outbound-addresses.md). Connect that server through a
runner, or ask the operator to allow its network.

An API without an MCP server can be added directly. See [REST APIs](rest-api.md).

**Key benefit:** Preloop ANY tool from ANY MCP server - deployment, database, filesystem, payment, etc.

!!! note "Tools Page Layout"
    External MCP servers are listed **above** built-in tools in the Tools page. The same **access rules** system (allow/deny/require_approval, CEL conditions, priority ordering) applies to all tool types: built-in tools, tools of MCP servers and operations of [REST APIs](rest-api.md).

---

## Why External MCP Tools?

### Unlimited Tool Integration

Built-in tools (create_issue, update_issue) are limited to what Preloop provides. External tools let you:

- **Deploy to production** - Wrap deployment tools with approval
- **Modify databases** - Require approval before DROP/ALTER
- **Process payments** - Approve large transactions
- **Modify infrastructure** - Approve firewall/scaling changes
- **ANY operation** - If a tool is exposed over MCP, Preloop can govern it

### Real-World Examples

Preloop uses **access rules**: ordered rules that evaluate to **deny**, **allow**, or **require_approval**. Rules use [CEL expressions](../approvals/cel-expressions.md) to match on tool arguments. The first matching rule wins (priority-based evaluation).

**Deployment Tools:**

```yaml
tools:
  - name: deploy_to_production
    source: my-deploy-server
    approval_route: "deploy-approval"
    conditions:
      - expression: 'args.environment == "production"'
        action: require_approval
        description: "Production deploys need human approval"
      - expression: 'args.environment == "staging"'
        action: allow
        description: "Staging deploys are safe"
```

**Database Tools:**

```yaml
tools:
  - name: drop_table
    source: db-mcp-server
    approval_route: "db-approval"
    conditions:
      - expression: 'args.database.startsWith("prod_")'
        action: require_approval
        description: "Production DB changes need approval"
      - expression: 'args.database.startsWith("test_")'
        action: allow
        description: "Test databases are safe"
      - expression: "true"
        action: deny
        description: "Block all other databases by default"
```

**Payment Tools:**

```yaml
tools:
  - name: process_refund
    source: payment-mcp-server
    approval_route: "finance-approval"
    conditions:
      - expression: "args.amount > 1000"
        action: require_approval
        description: "High-value refunds need approval"
      - expression: "args.amount <= 1000"
        action: allow
        description: "Small refunds are auto-approved"
```

---

## Adding External MCP Servers

### Step 1: Open Tools

1. Open **Tools** in the sidebar
2. Click **Add MCP server**

### Step 2: Configure Server

For a server URL or a REST API, choose **Who can use this server**.

- **Everyone in the account** is the default. Existing URL and REST
  registrations keep this setting, including servers that show who added
  them. With a shared connection, other members and their agents can use
  the saved credentials through Preloop. Choose
  [Each member signs in](member-connections.md) to give everyone the same
  tools with separate provider accounts.
- **Only me** keeps the tools out of the team directory. Use it for your
  own account or tools that only your agents need. Account rules, default
  decisions, redaction, approvals, audit and plan limits still apply.
  Account owners and administrators can review the name, host, owner and
  last use, remove a registration or turn off private servers for members.
  This oversight gives them no access to the tools or credentials.

In **Tools**, filter by **Team** or **Only me**. In **Manage servers**,
choose **Hide** to tidy your own view. Open **Hidden** to find those
servers again and choose **Show** to restore them. Hiding leaves access
unchanged. Two people can register the same URL or name privately. If a
team tool has the same name, it takes priority. Add a prefix to call both.

To change a server you added, open **Manage servers** and choose **Share**
or **Make private**. Review the affected rules, tool sets, flows and
agents before confirming. Making it private stops shared callers, including
flows. The original rules remain attached if you share it again. Remove
any shares with other accounts before making this change.

These can use your private servers:

- your OAuth sign-in
- a personal MCP client key issued while you were signed in (API purpose
  `mcp_client`)
- an agent you onboarded with `preloop agents onboard` after
  `preloop login`, at every `--level`
- an agent you connected for yourself through Agent Access

An agent counts as you only while you own it, you created its only active
key, it is not shared with another account, and **Sessions started by
others** is not set to **Allow**. With **Ask me first**, you approve each
new session another person starts. Sessions already running are not
affected by that setting. Preloop checks this on every call. Agents
set up with an enrollment token, a device rollout, a plain API key or by
another person do not count as you, and neither do flows. A general
account key cannot act as you. Keep personal credentials to yourself.

If an agent cannot use them, its page says why under **Your private
servers**. Only you see this line. Agents onboarded before Preloop recorded
the sign-in cannot prove it: open the agent's page while signed in and
choose **Only I use this agent**, or run `preloop agents onboard` again.

The console form has these fields:

- **Server Name**: a descriptive name (e.g., "Deployment Server")
- **Server URL**: the MCP server endpoint
- **Tool layout** appears when a catalog server offers multiple endpoints. For PostHog, choose **Separate read and write tools** to save the endpoint URL with `?split_writes=true`.
- **Transport**: HTTP Streaming (fixed in the console; the API field `transport` defaults to `http-streaming`)
- **Authentication Type**: None, Bearer Token or OAuth 2.0

Click **Add** to save the server. The API also accepts `auth_type: api_key` and a `status` of `active`, `error` or `disabled`.


### Step 3: Scan for Tools

After adding the server:

1. Click **Scan for tools** on the server
2. Preloop discovers available tools
3. Tools appear in your tools list
4. Each tool shows its source server

![The Tools page with an external MCP server, its tools and the rules on each tool](../../assets/screenshots/guide/tools.png)

### Let reads run without approval

Choose **Review server preset** on the server page in New or in the
server’s actions menu under **Tools → MCP tools** in Classic. You can also
review **Server preset · All enabled tools** in **Tool access** after
discovery. Filters do not limit which tools you review.

1. Check **Run without approval**. Only tools the provider explicitly
   marks read-only (`readOnlyHint: true`) start here.
2. Check **Need approval**. The preview distinguishes a provider’s
   `readOnlyHint: false` from a missing hint. Both require approval by
   default. If you have verified that a lookup is safe for every call,
   choose **Run without approval** beside that tool. **Undo** restores
   its default. Names and descriptions never grant this exception.
3. For an execute tool, check whether the preview says every script
   needs approval. Choose [**Inspect scripts on this tool**](code-call-inspection.md)
   to run verified reads and ask for writes or unreadable scripts.
   When you review the server again, **Keep saved script rules** means
   both rules stay in place while you change other tools.
4. Check the default approval route and any rules to replace. Choose
   **Apply preset**. If an earlier rule decides every script, review
   its action and confirm **Remove and save** or cancel the change.

If the enabled tools or their read-only hints change before you apply,
review the refreshed list and choose your exceptions again.

---

## Example: Adding the Example MCP Server

Preloop hosts an example MCP server for testing:

### Configuration

```yaml
Server Name: Example MCP Server
Server URL: https://example-mcp.preloop.ai/mcp
Transport: HTTP Streaming
Authentication Type: None
```

### Available Tools

After scanning, you'll see:

- **`pay(recipient, amount)`** - Send payment (simulated)
- **`rollback_deployment(environment)`** - Rollback deployment (simulated)
- **`get_random_number(min, max)`** - Generate random number
- **`calculate_fibonacci(n)`** - Calculate fibonacci number
- **`reverse_text(text)`** - Reverse text
- **`count_words(text)`** - Count words
- **`slow_fibonacci(n)`** - Fibonacci with progress updates

### Testing

Perfect for testing the approval flow:

```python
# In Claude Code or other MCP client
result = pay(recipient="alice@example.com", amount=1000)
# Approval request sent!
```

---

## Running Your Own MCP Server

### Custom MCP Server

Build your own MCP server to expose custom tools. Use a [runner](runner-mcp.md) for a local server or deploy it to a URL Preloop can reach.

**Example server.py:**


```python
from mcp.server import MCPServer
from mcp.types import Tool

server = MCPServer()

@server.tool()
def deploy_to_staging(version: str, dry_run: bool = False):
    """Deploy application to staging environment"""
    if dry_run:
        return {"status": "dry_run", "version": version}

    # Your deployment logic here
    result = run_deployment(version, "staging")

    return {
        "status": "success",
        "version": version,
        "environment": "staging",
        "url": f"https://staging.acme.com"
    }

@server.tool()
def rollback_deployment(environment: str):
    """Rollback to previous deployment"""
    # Your rollback logic
    return {"status": "rolled_back", "environment": environment}

if __name__ == "__main__":
    server.run(host="0.0.0.0", port=8001)
```

**Deploy your server to a public URL:**

- AWS Lambda + API Gateway
- Google Cloud Run
- Heroku
- Your own infrastructure with HTTPS

**Then add to Preloop:**

```yaml
Name: Custom Deployment Server
URL: https://your-mcp-server.example.com
Transport: streamable-http
Auth Type: bearer
Token: your_secret_token_here
Status: active
```

See [MCP Server Development](https://spec.modelcontextprotocol.io/) for full guide.

---

## Authentication

### No Authentication

Public servers or local development:

```yaml
Auth Type: none
```

### Bearer Token

Most common for production:

```yaml
Auth Type: bearer
Token: your_secret_token_here
```

Server receives:
```
Authorization: Bearer your_secret_token_here
```

### API Key

Key sent as a custom header (defaults to `X-API-Key`):

```yaml
Auth Type: api_key
API Key: your_api_key
Key Name: X-API-Key  # optional, header name override
```

Server receives:

```
X-API-Key: your_api_key
```

### OAuth

OAuth access token, sent as a bearer token:

```yaml
Auth Type: oauth
Access Token: your_oauth_access_token
```

Server receives:

```
Authorization: Bearer your_oauth_access_token
```

### Preloop identity headers

Every request Preloop sends to an upstream MCP server (discovery,
initialize, `tools/list`, `tools/call`, and the connection test) identifies
Preloop, so a server owner can tell that a request arrived through a Preloop
gate and join their own access record with the Preloop audit row:

| Header | Sent | Value |
|--------|------|-------|
| `User-Agent` | Always | `Preloop/<version>`, the same value Preloop sends to model providers |
| `X-Preloop-Correlation-Id` | On the session that serves a proxied tool call | The `correlation_id` written to the `policy_allow`, `policy_deny` and `tool_call` audit rows for that call. A call replayed after approval carries the id of the call that paused (from its `approval_created` row), or none if that row is missing. Scans and connection tests carry none. |
| `X-Preloop-Instance` | Only when the server sets `send_instance_id: true` | A stable, non-secret id for this installation: a one-way hash of the installation id created at first start, or the value of `PRELOOP_INSTANCE_ID` when set. Never the account id. |

Preloop never forwards headers from the calling agent to the upstream; only
the headers above and the configured authentication are sent. Authentication
headers are unchanged and win if a name collides.

Per-server settings in `auth_config` (booleans). They are header preferences,
not credentials: changing them keeps an OAuth connection.

```yaml
send_identity_headers: false  # remove all three headers for this server
send_instance_id: true        # add X-Preloop-Instance (off by default)
```

The headers are self-asserted. They are not an attestation: any client can
send them, so use them to correlate records, not to authenticate the caller.

---

## Prelooping External Tools

Once tools are discovered, you control access using **access rules**. Each rule has:

- **Action**: `deny`, `allow`, or `require_approval`
- **Condition**: A [CEL expression](../approvals/cel-expressions.md) that matches on the tool's arguments (e.g., `args.amount > 1000`)
- **Priority**: Rules with a lower priority value are evaluated first
- **Approval route**: For `require_approval` rules, which route to use (human or AI-driven)
- **Description**: Human-readable explanation of the rule

!!! tip "Rule Evaluation"
    Rules are evaluated in **priority order** (lowest priority value first). The first matching rule determines the action, so a rule after one for every call never applies. The console says so before you save such a rule and offers to put it first. If no rules match, the tool's default behavior applies.

### Option 1: Via Web UI

1. Find the tool on the **Tools** page
2. Click the tool to expand it
3. Choose **Add a rule** in the decision ladder.
4. Choose **Conditions** to build a condition or **Expression** to enter
   an expression such as `args.amount > 500`.
5. Choose whether to allow, deny or require approval. For approval, select
   a route or create one with human approvers or an AI reviewer where available.
6. Select **Check rule**, add a description and choose **Save rule**.
7. To change rule priority, drag the reorder handle or focus it and press
   **Alt + Up** or **Alt + Down**.


### Choose who a rule applies to

When adding a tool rule, open **Scope → Applies to** in Classic or
**Applies to** in the new rule editor. Leave **All callers** selected for
a general rule. To scope a rule, pick **A specific member**, **A specific agent** or
**A specific connected MCP client**, then select the caller. Connected clients
can select MCP tools. Member rules also apply to native calls by agents
acting for that member. The member follows the signed-in account user
across clients and agents. **Test as** changes only the preview.

A **Tool default** row means the tool has a pinned approval route and no
stored rule. Choose **Add member rule** or **Propose rule** to start a
caller exception. The default stays in place for other callers.

If you can view tools and rules but cannot edit tool rules directly,
choose **A specific member → Me** and **Propose change**. A different
account owner must approve this personal proposal. With **Propose rule
changes**, you can propose rules for other members, agents and clients.
A different rule manager reviews proposals on that path. **Change
rules** alone lets you edit model rules. Direct tool edits also
require **Manage tools**.

In **Describe a change**, phrases such as “Allow search for my user only”
open a scoped draft. Confirm the tool, caller and conditions before saving.

For clients with the same name, check the signed-in member and the last
eight characters of the registration ID. The rule follows that member and
the full registration ID, even after a token refresh or a rename. A new
registration needs its own rule.

Choose **Allow**, **Ask** or **Deny**. Verify the **Only** label in
**Check**. Caller rules run in order before general rules. A miss continues
to the general rules. A matching **Allow** skips general **Ask** rules and
the tool’s default route for that caller only. A matching general
**Deny** still blocks the call, even after an earlier general **Ask**.
A scoped rule cannot grant access outside the caller’s tool sets.

For **Ask**, choose a route or select **Who decides? → The member this
rule applies to**. The member needs permission to view and decide requests.
Their Inbox and personal notification settings handle those requests.
They can decide their own calls but cannot approve their own rule proposal.

To cover a member's calls without listing each tool, sign in as an account
owner. Open the member under **People → Access** or **Settings → Users** in
Classic and turn on **Let this member decide their own Ask calls**. It starts
off. This removes the second reviewer for the member's calls and calls by
their agents, including tool and account defaults and rules that name another
reviewer. **Test as** shows who would decide.

Allow, Deny and the approval behaviors below stay in force. Account-wide
new tool reviews, external consent, escalation routes and routes requiring
multiple approvals or stages keep their usual reviewers. If the member
cannot sign in, view requests or decide them, the usual route applies.
See [approval delivery](../approvals/notifications.md#per-user-preferences)
for timeouts and history.

Choose an **Approval behavior**.

- **Use route defaults** keeps the existing approval settings.
- **Ask on every call** ignores saved session and always grants and prevents
  saving a new grant from the request.
- **Ask, never from unattended runs** denies Preloop flows and executions
  and calls explicitly marked unattended without sending a request. Preloop
  cannot distinguish scheduled tasks in external MCP clients from interactive
  calls unless the client sends an explicit unattended signal.

### Option 2: Via Policy-as-Code (YAML)

Define rules declaratively in a YAML policy file:

```yaml
version: "1.0"
metadata:
  name: "Payment Protection"
  description: "Access rules for payment tools"

approval_routes:
  - name: "finance-human"
    timeout_seconds: 600
    approvals_required: 1

  - name: "finance-ai"
    approval_type: ai_driven
    ai_model: gpt-5.4
    ai_guidelines: "Approve refunds under $5000 with valid reason"
    ai_confidence_threshold: 0.85
    ai_fallback_behavior: escalate

tools:
  - name: "pay"
    source: example-mcp.preloop.ai/mcp
    approval_route: "finance-human"
    conditions:
      # Rule 1 (highest priority): Block payments to internal accounts
      - expression: 'args.recipient.endsWith("@internal.acme.com")'
        action: deny
        description: "Block payments to internal accounts"

      # Rule 2: Large payments need human approval
      - expression: "args.amount > 5000"
        action: require_approval
        description: "High-value payments need human review"

      # Rule 3: Medium payments can use AI approval
      - expression: "args.amount > 500"
        action: require_approval
        description: "Medium payments reviewed by AI"

      # Rule 4: Small payments auto-approved
      - expression: "args.amount <= 500"
        action: allow
        description: "Small payments are safe"
```

When no rule matches an MCP call, `defaults.unknown_tools` chooses `allow`
(the backward-compatible default), `deny`, or `require_approval`. Approval
requires a resolvable `defaults.default_approval_route`. Rules use the exposed
name and selected server, including any prefix; a colliding name on another
server cannot authorize this call. See [Unlisted tools](../concepts/policy-as-code.md#unlisted-tools).

Apply with the CLI:

```bash
preloop policy apply payment-protection.yaml
```

### Option 3: Via API

```bash
# Create an access rule for a tool
curl -X POST https://preloop.ai/api/v1/tool-configurations/{config_id}/access-rules \
  -H "Authorization: Bearer YOUR_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{
    "action": "require_approval",
    "condition_type": "cel",
    "condition_expression": "args.amount > 1000",
    "approval_route_id": "your_workflow_id",
    "priority": 100,
    "description": "Large payments need approval"
  }'
```

---

## Prefix built-in tools

In Classic, open **Tools → MCP tools** and choose **Edit server** on the
**Built-in** group. In the new console, open **Tools → Preloop tools →
Edit server**. Turn on **Prefix built-in MCP tools with
`preloop_`** and refresh the tool list in your clients. The setting is off
by default and applies to the whole account, including tool set endpoints.

When enabled, the console, MCP listings and `search_tools` show `preloop_search` in place
of `search`. Direct calls and `call_tool` accept either spelling. Keep
using `search` in rules and tool sets. Already prefixed built-ins keep
their names. Upstream prefixes are independent. If an upstream tool has
the same public name as a visible built-in, change the upstream prefix to
expose both. Turning the setting off removes the extra built-in aliases.

## Write a note for agents

Many agents see only tool names until they search for a tool. If a service
sits behind another MCP server with generic tool names, the agent may not
know to look there. A note for agents says it once for the whole account, so
you do not have to repeat it in every agent's prompt.

1. Open **Tools** and choose **Note for agents**. In Classic, the button is
   on the same page, beside **Connect an agent**. You need permission to
   manage tools.
2. Write a short plain-text note, up to 2,000 characters. Put the most
   important part first. For example: "For meeting notes, check both Recorder
   and Archive. They are behind the Hub server, so search for its tools
   first."
3. Choose **Save note**. Agents pick up a change when they reconnect. Save an
   empty note to remove it.

Everyone who connects to the account can read the note, so do not put
secrets in it. Changes are recorded in the audit log. The note is guidance
for the agent. It does not enable tools or change rules.

Preloop sends the note as the MCP server `instructions` on the main, tool set
and discovery endpoints. The client decides what to do with it. Claude Code
loads it when a session starts, but some clients ignore server instructions.
[Discovery endpoints](#discovery-mode-for-agents) therefore repeat the note
in the description of `search_tools`.

To set the note through the API, send `{"note": "..."}` to
`PUT /api/v1/account/connection-note`. Agent and runtime credentials cannot
change it through this endpoint.

To let an agent help maintain the note, an account administrator can enable
either built-in tool in **Tools**. Both start off, including for existing
accounts.

| Tool | Member permission | What it does |
| --- | --- | --- |
| `get_connection_note` | `view_tools` | Reads the current note and its character limit. |
| `update_connection_note` | `manage_tools` | Asks a person to replace the entire note. Pass `note` and a plain-text `reason` of 1 to 200 characters. An empty note removes it. |

For example, an agent can call `update_connection_note` with
`{"note":"Check Recorder and Archive for meeting notes.","reason":"Include both sources."}`.

Choose an approval route that reaches someone who can manage tools. If no
rule or tool route applies, Preloop uses the account's default route. Without
a route the call fails. The normal approval window applies. Preloop saves
the request and applies it once on approval, even if the agent disconnects.
A waiting call gets the result. If the tool returns a pending request, use
`get_approval_status` with its `request_id` to read the result later.

Even **Allow** requires human review for this edit. A web page can trick an
agent into passing instructions to every other agent. Neither automatic
approval nor the setting that lets members decide their own Ask calls
grants permission to change the note. A routed tool manager must approve each
change. In a linked Slack message, **Approve** opens a form with both notes
and the reason. **Decline** works directly. Other linked chats keep their
usual buttons or commands. Follow the link in a summary or email for the
full comparison.

At approval, Preloop checks that the proposer can still manage tools and
the tool is still enabled. If someone edited the note during review, Preloop
leaves it alone and tells both the reviewer and the agent. Read it again
and submit a new request. Agents receive a saved edit on their next connection.

## Tool Discovery

### Discovery mode for agents

If a client loads hundreds of tools at startup, give it a discovery URL.
The agent sees only `search_tools` and `call_tool` when tools are available.
It can look up schemas as it works, even if the client never refreshes its
tool list.

1. In the New UI, open **Agents → Connections → Connect an agent** for
   personal setup or an existing agent key. For client commands, open
   **Tools → More → Connect an agent**. In Classic, choose **All tools**
   or an enabled [tool set](tool-sets.md) in **Tools**, then **Connect an agent**.
2. Turn on **Discovery mode** for the selected endpoint. The switch starts
   off. You can also use it beside a saved set's URL, in guided connection
   setup or on a [managed agent](framework-agent.md) receipt with MCP access.
3. Copy the updated URL or setup command. Keep the assigned set in the path
   and supply any credential separately. Full CLI onboarding is independent
   of this switch.

Discovery mode changes how the client finds tools. It does not scan upstream
servers, enable tools or change assignments. An unavailable set needs an
administrator's attention. A key needs both `mcp:read` and `mcp:write` for
discovery and tool calls.

The setting travels with the URL. Use `https://example.com/mcp/v1/discovery`
for the account or `https://example.com/mcp/v1/sets/support/discovery` for
a set. Remove `/discovery` to return to the full visible list. Existing
connections stay as configured.

For example, to find meeting notes across several servers, the agent can
call `search_tools` with `{"query": "meeting notes"}`. Preloop matches words
in tool names, parameter names, descriptions and server names. It recognizes
common word forms such as `meeting` and `meetings`. If no words match, it
suggests tools with similar spelling from the same visible list. Add `"server": "Archive"` to limit the search to that server. An empty
query browses all visible tools. Each page contains up to ten matches with
their names, servers, descriptions and input schemas. Pass `next_offset` as
`offset` with the same query to continue until `next_offset` is null.

If the search returns `find_notes`, the agent can call `call_tool` with
arguments like these, following the returned schema.

```json
{
  "name": "find_notes",
  "arguments": {
    "topic": "planning",
    "justification": "Prepare the agenda for the next meeting"
  }
}
```

Search grants no access. Each call checks the target tool's current rules,
assignments, read-only limits and upstream identity. Approval requests and
audit entries identify the target tool. If the result is `pending_approval`,
follow the polling interval and use `call_tool` with
`{"name":"get_approval_status","arguments":{"request_id":"<request_id>"}}`.
Use the returned request ID and avoid resubmitting the original call.

### Automatic Discovery

When you click **Scan for tools** (or **Refresh tools** on a server that
already has tools), Preloop:

1. Connects to MCP server
2. Calls `tools/list` method
3. Receives tool schemas
4. Parses tool names, descriptions, arguments
5. Lists them on the **Tools** page

### Manual Refresh

Tools don't update automatically. To refresh:

1. Go to **Tools**
2. Find your MCP server
3. Click **Refresh tools** (the circular-arrow button), or run
   `preloop mcp-servers scan <server>`
4. New tools appear, and tools that changed get their new description and
   arguments

**Recommended:** Refresh after changing your MCP server's tools, especially
their arguments. The next call through Preloop uses the refreshed arguments,
with no restart. A call that still uses arguments the stored schema does not
declare is refused with a message naming the unknown arguments and pointing
at this refresh.

### Tool Filtering

Preloop shows different tools to different users based on:

- **RBAC** - User role and permissions
- **MCP Server Status** - Active vs inactive
- **Tool Configuration** - Enabled vs disabled

---

## Same Tool Name on Two Servers

Two MCP servers in one account can expose a tool with the same name, for example `search` or `read_scope`. Preloop never renames tools on its own: agents are prompted with tool names, and policies and tool configuration are keyed by them.

- **The oldest server owns the name.** Among the account's active servers, the one created first (then the lower id) owns a name. Agents see the name once, calls go to that server, and that server's tool configuration applies.
- **The newer server's tool is shadowed.** It is marked `shadowed`, hidden from agents and not callable. Preloop recomputes this when a server is added, updated, scanned or deleted. When the owner is deleted or disabled, the next oldest server takes the name over.
- **Where you see it.** A warning badge on the server and a **Shadowed** badge on the tool in **Tools**, the warning list in the server's edit dialog, `warnings` in the API responses of create, update, scan, get and list (and per tool in `GET /api/v1/mcp-servers/{id}/tools`), `warning:` lines from `preloop mcp-servers list|tools|scan|add|update`, and one `configuration_change` audit event (`config_type: mcp_tool_collision`, action `shadowed` or `unshadowed`) per collision set, with the server ids and tool names.

The warning reads:

```text
Tool 'read_scope' on MCP server 'newer' is shadowed by MCP server 'older', which was added earlier and exposes the same name. Agents see and call only the tool from 'older'. Set a tool prefix on this server to expose both.
```

### Exposing both: an explicit tool prefix

Set **Tool prefix** on a server (console form, `tool_prefix` in the API, or `--tool-prefix` in the CLI) to expose its tools as `<prefix>_<tool>`:

```bash
preloop mcp-servers update newer --tool-prefix crm   # read_scope becomes crm_read_scope
preloop mcp-servers update newer --tool-prefix ""    # clear it
```

Agents call the published name, such as `crm_read_scope`. Preloop binds the tool configuration, rules, and approval routes to the server ID and upstream name (`read_scope`). Adding, editing, or clearing a prefix keeps these settings. Update any agent prompts that mention the previous published name.

A prefix accepts up to 32 lowercase letters, digits, or underscores. The published tool name must be at most 128 characters from `A-Z a-z 0-9 _ - .`. The console shows a warning for invalid names. After a successful rescan, Tools and Policies also identify rules whose upstream tool is missing. If the upstream introduces a replacement under a new name, review its behavior before assigning rules to it.

Servers shared into the account by another account rank after the account's own servers.

## Tool Output Filters

Some MCP tools return verbose JSON results full of fields your agent never uses: raw HTML, embedded metadata, duplicate URLs. Every one of those fields is paid for again on each subsequent model call as session context. **Tool output filters** strip named top-level fields from a tool's JSON results on the proxy hot path, *before* the result reaches the calling agent, without modifying the upstream tool.

How a filter works:

- Each filter names a **tool** and a list of **dropped fields** (top-level keys to remove from each result object).
- Filters are **account-scoped**. Optionally narrow one to a specific MCP **server** and/or a specific **managed agent**; left unset, it matches any server and applies account-wide.
- When several filters match the same call, the union of their dropped fields is stripped.
- Filtering only applies to results that parse as a JSON object (or a list of objects). Non-JSON output passes through unchanged, and any filtering error leaves the original result intact: filters can trim a result, never break it.

!!! cloud "Cloud and Enterprise"
    Filter enforcement runs in open-source Preloop. Creating and managing filters is part of the cost-optimization tooling in **Preloop Cloud** and **Preloop Enterprise**: the Console's session-optimization suggestions open a filter dialog prefilled with a tool's droppable fields, and the billing API exposes CRUD at `/api/v1/billing/cost/output-filters` (`GET` list, `POST` create, `DELETE /{filter_id}`).

---

## Common External Tool Types

### 1. Deployment Tools

**Examples:** `deploy_to_production`, `rollback_deployment`, `scale_service`

**Access rules strategy:**

```yaml
tools:
  - name: deploy_to_production
    source: deploy-server
    approval_route: "deploy-approval"
    conditions:
      - expression: 'args.environment == "production"'
        action: require_approval
        description: "Production deploys always need approval"
      - expression: 'args.environment == "staging"'
        action: allow
        description: "Staging deploys are safe"
      - expression: "true"
        action: deny
        description: "Block unknown environments"
```

### 2. Database Tools

**Examples:** `drop_table`, `alter_schema`, `backup_database`

**Access rules strategy:**

```yaml
tools:
  - name: drop_table
    source: db-server
    approval_route: "db-critical"
    conditions:
      - expression: 'args.database.startsWith("prod_")'
        action: require_approval
        description: "Production tables need approval"
      - expression: 'args.database.startsWith("test_")'
        action: allow
        description: "Test tables are safe"
      - expression: "true"
        action: deny
        description: "Block everything else"

  - name: backup_database
    source: db-server
    conditions:
      - expression: "true"
        action: allow
        description: "Backups are always safe"
```

### 3. Infrastructure Tools

**Examples:** `modify_firewall`, `scale_cluster`, `rotate_credentials`

**Access rules strategy:**

```yaml
tools:
  - name: modify_firewall
    source: infra-server
    approval_route: "security-review"
    conditions:
      - expression: "true"
        action: require_approval
        description: "All firewall changes need review"
```

### 4. Payment Tools

**Examples:** `process_payment`, `issue_refund`, `void_transaction`

**Access rules strategy, tiered by amount with AI + human approval:**

```yaml
approval_routes:
  - name: "finance-ai"
    approval_type: ai_driven
    ai_model: gpt-5.4
    ai_guidelines: "Approve refunds with valid justification"
    ai_confidence_threshold: 0.9
    ai_fallback_behavior: escalate

  - name: "finance-human"
    timeout_seconds: 600
    approvals_required: 2

tools:
  - name: process_payment
    source: payment-server
    approval_route: "finance-human"
    conditions:
      # High-value: 2 human approvers
      - expression: "args.amount > 10000"
        action: require_approval
        description: "High-value payments: human review"
      # Medium-value: AI review
      - expression: "args.amount > 500"
        action: require_approval
        description: "Medium payments: AI review"
      # Small: auto-approve
      - expression: "args.amount <= 500"
        action: allow
        description: "Small payments are safe"
```

### 5. Filesystem Tools

**Examples:** `read_file`, `write_file`, `delete_file`

**Access rules strategy:**

```yaml
tools:
  - name: write_file
    source: fs-server
    approval_route: "file-approval"
    conditions:
      # Block credentials
      - expression: 'args.path.endsWith(".env") || args.path.endsWith(".pem")'
        action: deny
        description: "Never modify credential files"
      # System files need approval
      - expression: 'args.path.startsWith("/etc/") || args.path.startsWith("/var/")'
        action: require_approval
        description: "System files need human review"
      # Everything else is fine
      - expression: "true"
        action: allow
        description: "Other files are safe"

  - name: delete_file
    source: fs-server
    approval_route: "file-approval"
    conditions:
      - expression: "true"
        action: require_approval
        description: "All deletes need approval"
```

---

## Security Considerations

### 1. Verify Server Trust

Only connect to trusted MCP servers:

- Your own servers
- Official vendor servers
- Community servers with good reputation

**Never connect to:**

- Unknown/suspicious servers
- Servers over HTTP (not HTTPS)
- Servers without authentication

### 2. Use Strong Authentication

```yaml
# Bad - no auth for sensitive tools
Auth Type: none

# Good - require authentication
Auth Type: bearer
Token: <use_secure_secret_manager>
```

### 3. Principle of Least Privilege

Only expose tools that are needed:

```python
# On MCP server side - don't expose dangerous tools
@server.tool()
def read_config():
    """Safe - read-only"""
    return load_config()

# Don't expose unless absolutely needed
# @server.tool()
# def delete_all_data():
#     """Dangerous - don't expose"""
```

### 4. Audit External Tool Usage

Monitor all external tool calls:

- Who called what tool
- With what arguments
- Approved or declined
- Result or error

Tool calls are recorded in each runtime session's timeline (**Audit > Sessions**). **Audit > All events** lists them account-wide in every edition.

#### Upstream errors

A refused upstream call is recorded as a `tool_call` with status
`upstream_error`. The audit details distinguish these cases:

| Upstream response | `details.error_code` | Agent and audit reason |
| --- | --- | --- |
| HTTP 403 with `insufficient_scope` in `WWW-Authenticate` or the JSON body | `insufficient_scope` | The token does not cover this call. Includes `Required scope: ...` when the challenge or body supplies `scope`. |
| Other HTTP 401 or 403 | `http_401` or `http_403` | Authentication or authorization was rejected; configure or reconnect authentication, then rescan. |
| Other HTTP failure | `http_<status>` | The existing bounded upstream failure reason. |

Scope evidence is redacted for labelled credentials and bounded to the same
200-character audit reason limit. An insufficient-scope error does not advise
reconnecting or rescanning. Search it with
`GET /api/v1/audit-logs?error_code=insufficient_scope`; the grouped endpoint also
accepts `error_code`. The filter is exact and account-scoped.

The opt-in [external approval hand-off](../grant-introspection.md#approval-after-an-upstream-scope-refusal)
uses the same scope-refusal parser. Its initial refused-attempt audit row keeps
the missing-scope reason before approval begins.

### 5. Rotate Credentials

```bash
# Rotate MCP server tokens quarterly
1. Generate new token on MCP server
2. Update in Preloop: Tools > Edit server (pencil icon) > new token
3. Test connection
4. Revoke old token
```

---

## Advanced Patterns

### Pattern 1: Multi-Environment Setup

```yaml
# Development: no rules, everything allowed
Name: Deploy (Dev)
URL: https://deploy-dev.acme.com
Status: active

# Staging: AI approval for low friction
Name: Deploy (Staging)
URL: https://deploy-staging.acme.com
Status: active
# Tools use AI-driven approval route

# Production: human approval, 2 reviewers
Name: Deploy (Prod)
URL: https://deploy-prod.acme.com
Status: active
# Tools use human approval route with approvals_required: 2
```

### Pattern 2: Layered Rules

Combine deny, allow, and require_approval rules on a single tool. CEL string matching is case-sensitive, so match the forms your tools actually emit:

```yaml
tools:
  - name: query_database
    source: db-server
    approval_route: "db-review"
    conditions:
      # Always block DROP/DELETE
      - expression: 'args.query.contains("DROP") || args.query.contains("DELETE")'
        action: deny
        description: "Block destructive queries"
      # Approve writes to production
      - expression: 'args.query.startsWith("INSERT") || args.query.startsWith("UPDATE")'
        action: require_approval
        description: "Write queries need approval"
      # Allow reads
      - expression: 'args.query.startsWith("SELECT")'
        action: allow
        description: "Read queries are safe"
```

---

## OAuth connections

Choose **OAuth 2.0** when adding a server. Preloop discovers the protected
resource and authorization server, then opens provider consent. If public
registration is unavailable, enter the provider's pre-registered client ID and
optional client secret. Enter the exact issuer when several authorization
servers are advertised, and configure any scopes your integration requires.

The server shows **Disconnected**, **Connecting**, **Connected**, or **Reconnect
required**. Access tokens refresh automatically before expiry. Use **Reconnect**
when a grant expires, is rejected, or a token exchange cannot be confirmed.
**Disconnect** removes Preloop's local grant; it does not revoke provider-side
consent. **Cancel connection** also invalidates pending browser authorization.
Secret fields remain write-only when editing a connection.

If a read-only call times out or loses its response, Preloop retries once in
a fresh session. The provider must mark the tool as read-only or a matching
rule must verify the call as read-only. For writes and other calls, Preloop
does not retry. The outcome may be unknown, so check the provider for the
result before invoking the tool again.
For self-hosted callback, network, and migration settings, see the
[upstream OAuth architecture](../../architecture/upstream-mcp-oauth.md).

## Review signed-in clients

Open **Tools → Connected clients** to see inbound MCP
sign-ins, the associated users, first and last observed use, and tool-call
counts. Policy managers can expand the scoped rule count to review the tool,
condition and decision or remove a rule. Usage starts when the instance begins recording it. Existing grants
may show no observed use yet. **Revoke** ends that client's authorization for
the displayed user. It can connect again by signing in.
