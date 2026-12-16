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

## Grant access in one step

On **Tools**, choose **Grant access**, or open `/console/tools?setup=access`. Pick a person or an agent, then an existing tool set or individual tools for a new one. For a new tool set you choose between strict read-only and reads allowed with changes requiring approval, which covers built-in tools too. Whole servers and built-in tools need their own checkbox. Before anything changes, the wizard lists every step and shows which tools are included or excluded, and why.

- **Person**: pick a member or invite an email address with an explicit role and an optional team. An invitation stays pending and grants nothing until it is accepted. Assign the tool set after the person joins. Everyone on the tool set shares its policy, while each person connects their own account to each upstream server.
- **Agent**: pick an agent or register one. The wizard creates a dedicated credential, limits it to the tool set and shows the credential once, along with the endpoint. If the credential cannot be limited, it is revoked and not shown. No model configuration is needed.

A failed step can be retried without repeating the steps that already succeeded. **Revoke** removes what the grant added: the credential, the invitation or a newly added role. If the grant replaced an earlier tool set assignment, the plan says so and **Revoke** restores it. Otherwise the new assignment is kept, because removing it would widen access.

## Enforce the limit for a caller

Open **Who uses this tool set** to assign an API key, sign-in client, member, team,
or agent. Member assignments apply to their clients and team assignments follow
current membership. When several assignments apply, each must permit the call.
A [custom agent](framework-agent.md) can receive its assignment during creation. Its **Agent credentials** card also lets administrators assign a tool set to an individual agent key.

Under **Settings → API keys**, choose the tool set in the key’s **Tool set** column. For a client that uses sign-in, open **Tools**, choose **All tools**, then select its tool set under **Connected clients**. A connection belongs to one signed-in member and client registration. Its binding survives token refresh and signing in again. Consent through a tool set URL selects only the endpoint. An administrator assigns the binding separately.

A bound key is a tool credential. Use it with MCP or with `POST /api/v1/tools/{tool_name}/exec`, which accepts the tool arguments as a JSON object and returns the MCP response envelope. Use your console login for account administration. The CLI’s `preloop tools exec` uses MCP directly.

A bound key or sign-in client sees the same tool set at the account endpoint. Selecting another tool set returns a “Tool set unavailable” error. A refused call appears in the audit timeline with reason `tool_set_denied`. Remove an assignment to release its limit. Other assignments continue to apply.

## Preview effective access

In the new console, open **Connected clients** at `/console/agents/connections`.
For administrators, **Preview effective access** shows what the
MCP endpoint would decide for one member, agent or sign-in client calling one
tool with sample arguments. **Preview** on a client row selects that client. The
result is **Allowed**, **Approval required**, **Blocked** or **Cannot tell yet**.
It names the controlling check, the tool set assignments (including sets a
client inherits from its member or teams when it has no binding of its own),
the Preloop and upstream credential type, and the approval workflow a held call
would use.

The preview runs the runtime checks in order: membership or agent state, the
tool and its server, the intersected tool sets, tool enablement, upstream
connection selection, sensitive-data rules and access rules, including
agent-specific rules. It never calls the upstream tool, records an audit event,
starts an approval or returns argument values or credentials. A rule that cannot
read the arguments it needs makes the result **Cannot tell yet**, never
**Allowed**.

Only account administrators can preview, and every member, agent, server and
tool set must belong to the same account.

A screen that edits a tool set can preview unsaved settings through
`POST /api/v1/effective-access/preview`. A proposed set applies the same
server-ownership and inventory checks as saving it, and replaces that set's
saved settings for the preview only. With `assign`, the preview treats the
subject as directly assigned to the set in place of its current direct
assignment. A proposed result is labelled **Proposed change, not saved**.

The preview cannot know what the upstream service will allow. Upstream
permissions, OAuth scopes and grant introspection are checked only when a call
runs. Sensitive-data rules that need a classifier show **Cannot tell yet**,
because the preview does not run the classifier. Servers shared from another account, and their owner's rules, are not
previewed.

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
