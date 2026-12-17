# Choose an upstream connection mode

In the New UI, open **Tools → Servers** and choose **Connect a server** or
open a server and choose **More → Edit server**. In Classic, add an MCP
server in **Tools** or open **Connection → Edit connection**.

**Shared service connection** in New and **Shared connection** in Classic
use one provider credential across the account. This is the default for
existing servers.

Choose **Each member signs in** for a server using provider OAuth, a bearer
token, or an API key. The administrator's configured credential becomes the
**Discovery connection**. It lists tools for the account. Members sign in
under **Agents → Connections → My provider sign-ins** in New or **Tools →
Your connections** in Classic. A member without a connection gets a
[personal sign-in link](member-connections.md) before rule evaluation.

Tool settings, tool sets, access rules and approvals still apply account-wide.
The provider can deny operations for a particular member even when Preloop
lists the tool. The connection page shows each member's state and last use.
Choose **Revoke** to remove a member's provider credential and assignments.

## Agents and API keys

In New, open **Agents → Connections** and expand **Provider sign-ins** for
the agent or key. In Classic, open the agent's **Credentials** tab or the
API key's detail page. Select
**Assign connection** for the relevant server.

| Selection | Authority used by the provider |
| --- | --- |
| Unassigned | Calls are refused. |
| Owner | The current owner's connected provider account. |
| Named member | The chosen member's grant after they choose **Allow connection**. |
| Dedicated service connection | A separate credential supplied for this machine and server. |

An OAuth client or a key created during interactive MCP client setup uses the
signed-in member's connection. The key detail page shows that read-only binding.

An ordinary integration key without an interactive member binding needs an
explicit assignment, even if its owner has connected. A refused call links to the key's **Upstream
connections** section. An administrator can select **Owner** to use the owner's
connection. Older keys without a recorded interactive binding also need an
assignment. Flow execution keys also need an assignment unless they carry an
authenticated managed-agent binding with its own assignment.

Audit events and approval details identify the upstream mode and grant. Policy
exports carry the mode. Provider tokens, service grants and consent are local
to the instance. Switching back to **Shared connection** requires a new shared
credential or a fresh administrator OAuth sign-in. Switching modes clears member
and service grants.
