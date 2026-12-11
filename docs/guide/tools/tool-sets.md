# Gateways

A gateway groups tools from selected servers and can add its own rules. A support gateway can read issues and reply. An investigation gateway can read issues and search other servers while blocking writes. Only an assignment is a hard limit.

## Choose a gateway

1. Open **Tools**. The **Gateway** switcher starts at **Default**, the account endpoint.
2. Choose **+ New gateway**. Enter a name, optionally select **Read-only**, and pick whole servers. The name supplies an endpoint slug, which you can edit under **Gateway settings**.
3. Choose **Create gateway**. Search the catalogue to include or exclude individual tools, review inherited account rules, and add gateway rules. Choose **Save changes**.
4. Choose **Connect an agent** to copy the selected gateway’s setup command or URL. For example, the Support gateway is available at `https://example.com/mcp/v1/gateways/support`. Existing `/mcp/v1/sets/support` URLs continue to work.

## Add rules to a gateway

Select **Read-only** to include only tools whose server explicitly advertises
`readOnlyHint: true`. A missing hint excludes the tool. A later scan updates
the read-only selection. Choose **Deny** or **Require approval** beside a tool
to tighten access for the gateway. **Allow within gateway** keeps account-wide approval
and denial rules in force. A gateway approval uses the account’s default workflow
when the account has no stricter rule. Calls requiring approval are blocked
when no workflow is available. If the gateway excludes or gates
`get_approval_status`, keep the original MCP call open. It waits for the
decision and rechecks access before running the approved operation.

Policy YAML includes the `tool_sets` section. Members and rules refer to
servers by name and tools by upstream name. Import updates matching slugs
and preserves their assignments.

## Enforce the limit for a caller

Open **Who uses this gateway** to assign an API key, sign-in client, member, team,
or agent. Member assignments apply to their clients and team assignments follow
current membership. When several assignments apply, each must permit the call.
A [custom agent](framework-agent.md) can receive its assignment during creation. Its **Agent credentials** card also lets administrators assign a gateway to an individual agent key.

Under **Settings → API keys**, choose the gateway in the key’s **Gateway** column. For a client that uses sign-in, open **Tools → Connect an agent → Connected clients** and select its gateway. A connection belongs to one signed-in member and client registration. Its binding survives token refresh and signing in again. Consent through a gateway URL currently selects only the endpoint; an administrator assigns the binding separately.

A bound key is a tool credential. Use it with MCP or with `POST /api/v1/tools/{tool_name}/exec`, which accepts the tool arguments as a JSON object and returns the MCP response envelope. Use your console login for account administration. The CLI’s `preloop tools exec` uses MCP directly.

A bound key or sign-in client sees the same gateway at the account endpoint. Selecting another gateway returns a gateway-unavailable error. A refused call appears in the audit timeline with reason `tool_set_denied`. Remove an assignment to release its limit. Other assignments continue to apply.

## Change or retire a gateway

Disabling a gateway leaves its callers bound and gives them an empty tool list. A newly discovered tool joins a whole-server selection automatically. Removing a server removes its memberships. A successful rescan removes individual selections for tools that vanished. To delete a gateway, remove all its assignments first.

## Read audit records and policies over MCP

An administrator can enable the built-in tools **search_audit_log** and **export_policy** on the Tools page. Both start disabled. Their calls use the usual tool rules, approval checks, and gateway membership, and require an administrator identity.

`search_audit_log` accepts a `filters` object with optional `start` and `end` timestamps, `tool`, `decision`, and `caller` (an exact caller ID). Use `offset` and `limit` to page through stored audit records. `export_policy` returns the same credential-redacted YAML as the policy export in the console.

## Who signs in to an upstream server?

A server connection belongs to the account. A second member with access uses
the saved upstream credential. The server’s connection form shows which
account shares it. Preloop still evaluates each caller’s permissions, gateways and approval rules.
