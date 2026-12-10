# Tool sets

A tool set gives an agent a shorter tool list. Binding the agent’s API key or signed-in client to the set makes that selection a hard limit on every MCP endpoint.

## Choose a surface

1. Open **Tools → Tool sets → Create tool set**. Enter a name and a slug such as `support`. The slug forms the last part of the endpoint URL.
2. Select whole servers to include their current and future tools. To select a single tool, search for it and check its server name. An individual selection follows the upstream name when the server’s prefix changes.
3. Leave **Include all enabled built-in tools** selected to keep the built-ins ordinarily available to the caller. Clear it to select built-ins individually. Save the set.
4. Choose **Connect an agent** on its row and use the setup command or URL. For a service at `https://example.com`, the support endpoint is `https://example.com/mcp/v1/sets/support`.

An unbound client can switch back to the account endpoint or choose another set. Existing tool settings, flow restrictions, access rules, and approval workflows still apply inside each set.

## Enforce the limit for a caller

Under **Settings → API keys**, choose the set in the key’s **Tool set** column. For a client that uses sign-in, open **Tools → Connect an agent → Connected clients** and select its set. A connection belongs to one signed-in member and client registration. Its binding survives token refresh and signing in again. Consent through a set URL currently selects only the endpoint; an administrator assigns the binding separately.

A bound key is a tool credential. Use it with MCP or with `POST /api/v1/tools/{tool_name}/exec`, which accepts the tool arguments as a JSON object and returns the MCP response envelope. Use your console login for account administration. The CLI’s `preloop tools exec` uses MCP directly.

A bound caller sees the same set at the account endpoint. Selecting another set returns a tool-set-unavailable error. A refused call appears in the audit timeline with reason `tool_set_denied`. Set **Tool set** to **None · all tools** to restore the credential’s ordinary scope and policies.

## Change or retire a set

Disabling a set leaves its callers bound and gives them an empty tool list. A newly discovered tool joins a whole-server selection automatically. Removing a server removes its memberships. A successful rescan removes individual selections for tools that vanished. To delete a set, unbind its keys and clients first.

## Read audit records and policies over MCP

An administrator can enable the built-in tools **search_audit_log** and **export_policy** on the Tools page. Both start disabled. Their calls use the usual tool rules, approval checks, and set membership, and require an administrator identity.

`search_audit_log` accepts a `filters` object with optional `start` and `end` timestamps, `tool`, `decision`, and `caller` (an exact caller ID). Use `offset` and `limit` to page through stored audit records. `export_policy` returns the same credential-redacted YAML as the policy export in the console.
