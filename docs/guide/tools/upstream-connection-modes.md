# Choose an upstream connection mode

In the New UI, open **Tools → Servers** and choose **Connect a server** or
open a server and choose **More → Edit server**. In Classic, add an MCP
server in **Tools** or open **Connection → Edit connection**.

**Shared service connection** in New and **Shared connection** in Classic
use one provider credential across the account. This is the default for
existing servers.

Choose **Each member signs in** for a server using provider OAuth, a bearer
token, or an API key. The administrator's configured credential becomes the
**Discovery connection**. It lists tools for the account. Saving that
connection and completing a tool scan are separate steps. Check the last scan
and any error on the server. An administrator with edit permission can
reconnect discovery from the editor. Scanning also requires permission to
manage servers. Disconnecting discovery leaves personal sign-ins separate.

Members sign in
under **Agents → Connections → My provider sign-ins** in New or **Tools →
Your connections** in Classic. A member without a connection gets a
[personal sign-in link](member-connections.md) before rule evaluation.

Tool settings, tool sets, access rules and approvals still apply account-wide.
The provider can deny operations for a particular member even when Preloop
lists the tool. The connection page shows each member's state and last use.
Choose **Revoke** to remove a member's provider credential and assignments.

## Agents and API keys

An account administrator can choose **Assign connection** for each server.
In New, open **Agents → Connections** and expand **Provider sign-ins** for
an eligible key. In Classic, open the agent's **Credentials** tab or the
key's detail page. A key bound to a managed agent uses the agent's assignment.
Check the agent directly if you need to change that binding.

| Selection | Authority used by the provider |
| --- | --- |
| Unassigned | Calls are refused. |
| Owner | The current owner's connected provider account. |
| Named member | The chosen member's grant after they choose **Allow connection**. |
| Dedicated service connection | A separate credential supplied for this machine and server. |

An OAuth client or a key created during interactive MCP client setup uses the
signed-in member's connection. The key detail page shows that read-only binding.

An ordinary integration key without an interactive member binding needs an
explicit assignment, even if its owner has connected. A refused call can
link to the key’s **Upstream connections** section. Key details are restricted
to the owner. If you cannot assign a connection there, ask an account
administrator to review the intended caller and server. An administrator
can select **Owner** to use the owner's connection. Older keys without a recorded interactive binding also need an
assignment. Flow execution keys also need an assignment unless they carry an
authenticated managed-agent binding with its own assignment.

Audit events and approval details identify the upstream mode and grant. Policy
exports carry the mode. Provider tokens, service grants and consent are local
to the instance. Switching back to **Shared connection** requires a new shared
credential or a fresh administrator OAuth sign-in. Switching modes clears member
and service grants.
