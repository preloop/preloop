# Choose an upstream connection mode

In **Tools**, add an MCP server or open its **Connection → Edit connection**
form. **Shared connection** uses one provider credential across the account
and is the default for existing servers.

Choose **Each member signs in** for a server using provider OAuth, a bearer
token, or an API key. The administrator's configured credential becomes the
**Discovery connection**. It lists tools for the account. Members can connect
immediately under **Tools → Your connections**. A call missing its required
connection returns a sign-in link before rule evaluation.

Tool settings, tool sets, access rules and approvals still apply account-wide.
The provider can deny operations for a particular member even when Preloop
lists the tool. The connection page shows each member's state and last use.
Choose **Revoke** to remove a member's provider credential and assignments.

## Agents and API keys

Open the agent's **Credentials** tab, or the API key's detail page, and select
**Assign connection** for the relevant server.

| Selection | Authority used by the provider |
| --- | --- |
| Unassigned | Calls are refused. |
| Owner | The current owner's connected provider account. |
| Named member | The chosen member's grant after they allow this assignment in **Your connections**. |
| Dedicated service connection | A separate credential supplied for this machine and server. |

These assignment choices apply to machine credentials. An interactive MCP client
key is bound to the signed-in member. Its detail page shows that read-only binding. Older keys without recorded interactive provenance need an
assignment. Flow execution keys also need an assignment unless they carry an
authenticated managed-agent binding with its own assignment.

Audit events and approval details identify the upstream mode and grant. Policy
exports carry the mode. Provider tokens, service grants and consent are local
to the instance. Switching back to **Shared connection** requires a new shared
credential or a fresh administrator OAuth sign-in. Switching modes clears member
and service grants.
