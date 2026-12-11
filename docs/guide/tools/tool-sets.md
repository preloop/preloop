# Tool sets

A tool set groups tools from selected servers and can add its own rules. A support group can read issues and reply. An investigation group can read issues and search other servers with writes blocked. Only an assignment is a hard limit.

## Choose a surface

1. Open **Tools → Tool sets → Create tool set**. Enter a name and a slug such as `support`. The slug forms the last part of the endpoint URL.
2. Select whole servers to include their current and future tools. To select a single tool, search for it and check its server name. An individual selection follows the upstream name when the server’s prefix changes.
3. Leave **Include all enabled built-in tools** selected to keep the built-ins ordinarily available to the caller. Clear it to select built-ins individually. Save the set.
4. Choose **Connect an agent** on its row and use the setup command or URL. For a service at `https://example.com`, the support endpoint is `https://example.com/mcp/v1/sets/support`.

An unbound client can switch back to the account endpoint or choose another set. Existing tool settings, flow restrictions, access rules, and approval workflows still apply inside each set.

## Add rules to a set

Select **Read-only** to include only tools whose server explicitly advertises
`readOnlyHint: true`. A missing hint excludes the tool. A later scan updates
the read-only selection. Choose **Deny** or **Require approval** beside a tool
to tighten access for the set. **Allow within set** keeps account-wide approval
and denial rules in force. A set approval uses the account’s default workflow
when the account has no stricter rule. Calls requiring approval are blocked
when no workflow is available.

Policy YAML includes the `tool_sets` section. Members and rules refer to
servers by name and tools by upstream name. Import updates matching slugs
and preserves their assignments.

## Enforce the limit for a caller

Open **Who uses this set** to assign an API key, sign-in client, member, team,
or agent. Member assignments apply to their clients and team assignments follow
current membership. When several assignments apply, each must permit the call.
A [custom agent](framework-agent.md) can receive its assignment during creation. Its **Agent credentials** card also lets administrators assign a set to an individual agent key.

Under **Settings → API keys**, choose the set in the key’s **Tool set** column. For a client that uses sign-in, open **Tools → Connect an agent → Connected clients** and select its set. A connection belongs to one signed-in member and client registration. Its binding survives token refresh and signing in again. Consent through a set URL currently selects only the endpoint; an administrator assigns the binding separately.

A bound key is a tool credential. Use it with MCP or with `POST /api/v1/tools/{tool_name}/exec`, which accepts the tool arguments as a JSON object and returns the MCP response envelope. Use your console login for account administration. The CLI’s `preloop tools exec` uses MCP directly.

A bound key or sign-in client sees the same set at the account endpoint. Selecting another set returns a tool-set-unavailable error. A refused call appears in the audit timeline with reason `tool_set_denied`. Remove an assignment to release its limit. Other assignments continue to apply.

## Change or retire a set

Disabling a set leaves its callers bound and gives them an empty tool list. A newly discovered tool joins a whole-server selection automatically. Removing a server removes its memberships. A successful rescan removes individual selections for tools that vanished. To delete a set, remove all its assignments first.

## Read audit records and policies over MCP

An administrator can enable the built-in tools **search_audit_log** and **export_policy** on the Tools page. Both start disabled. Their calls use the usual tool rules, approval checks, and set membership, and require an administrator identity.

`search_audit_log` accepts a `filters` object with optional `start` and `end` timestamps, `tool`, `decision`, and `caller` (an exact caller ID). Use `offset` and `limit` to page through stored audit records. `export_policy` returns the same credential-redacted YAML as the policy export in the console.


## Who signs in to an upstream server?

A server connection belongs to the account. A second member with access uses
the saved upstream credential. The server’s connection form shows which
account shares it. Preloop still evaluates each caller’s permissions, tool
sets and approval rules.
