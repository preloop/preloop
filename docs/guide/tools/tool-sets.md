# Tool sets

A tool set groups tools from selected servers and can add its own rules. A support tool set can read issues and reply. An investigation tool set can read issues and search other servers while blocking writes. Only an assignment is a hard limit.

## Choose a tool set

1. Open **Tools**. The **Tool set** switcher starts at **All tools**, the account endpoint.
2. Choose **+ New tool set**. Enter a name, optionally select **Read-only**, and pick whole servers. The name supplies an endpoint slug, which you can edit under **Tool set settings**.
3. Choose **Create tool set**. Search the catalogue to include or exclude individual tools, review inherited account rules, and add tool set rules. Choose **Save changes**.
4. Choose **Connect an agent** to copy the selected tool set’s setup command or URL. For example, the Support tool set is available at `https://example.com/mcp/v1/sets/support`.

## Add rules to a tool set

Select **Read-only** to include only tools whose server explicitly advertises
`readOnlyHint: true`. A missing hint excludes the tool. A later scan updates
the read-only selection. Choose **Deny** or **Require approval** beside a tool
to tighten access for the tool set. **Allow within tool set** keeps account-wide approval
and denial rules in force. A tool set approval uses the account’s default workflow
when the account has no stricter rule. Calls requiring approval are blocked
when no workflow is available. If the tool set excludes or gates
`get_approval_status`, keep the original MCP call open. It waits for the
decision and rechecks access before running the approved operation.

Policy YAML includes the `tool_sets` section. Members and rules refer to
servers by name and tools by upstream name. Import updates matching slugs
and preserves their assignments.

## Enforce the limit for a caller

Open **Who uses this tool set** to assign an API key, sign-in client, member, team,
or agent. Member assignments apply to their clients and team assignments follow
current membership. When several assignments apply, each must permit the call.
A [custom agent](framework-agent.md) can receive its assignment during creation. Its **Agent credentials** card also lets administrators assign a tool set to an individual agent key.

Under **Settings → API keys**, choose the tool set in the key’s **Tool set** column. For a client that uses sign-in, open **Tools**, choose **All tools**, then select its tool set under **Connected clients**. A connection belongs to one signed-in member and client registration. Its binding survives token refresh and signing in again. Consent through a tool set URL selects only the endpoint. An administrator assigns the binding separately.

A bound key is a tool credential. Use it with MCP or with `POST /api/v1/tools/{tool_name}/exec`, which accepts the tool arguments as a JSON object and returns the MCP response envelope. Use your console login for account administration. The CLI’s `preloop tools exec` uses MCP directly.

A bound key or sign-in client sees the same tool set at the account endpoint. Selecting another tool set returns a “Tool set unavailable” error. A refused call appears in the audit timeline with reason `tool_set_denied`. Remove an assignment to release its limit. Other assignments continue to apply.

## Change or retire a tool set

Disabling a tool set leaves its callers bound and gives them an empty tool list. A newly discovered tool joins a whole-server selection automatically. Removing a server removes its memberships. A successful rescan removes individual selections for tools that vanished. To delete a tool set, remove all its assignments first.

## Read audit records and policies over MCP

An administrator can enable the built-in tools **search_audit_log** and **export_policy** on the Tools page. Both start disabled. Their calls use the usual tool rules, approval checks, and tool set membership, and require an administrator identity.

`search_audit_log` accepts a `filters` object with optional `start` and `end` timestamps, `tool`, `decision`, and `caller` (an exact caller ID). Use `offset` and `limit` to page through stored audit records. `export_policy` returns the same credential-redacted YAML as the policy export in the console.

## Who signs in to an upstream server?

With **Shared connection**, members with access use the account’s saved
credential. The server form shows which account shares it. With **Each member
signs in**, the discovery connection lists the tools and members connect
separately to call them. Both modes enforce each caller’s permissions, tool
sets and approval rules.
