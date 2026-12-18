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

Members sign in under **Agents → Connections → My provider sign-ins** in New or **Tools →
Your connections** in Classic. A member without a connection gets a
[personal sign-in link](member-connections.md) before rule evaluation.

Tool settings, tool sets, access rules and approvals still apply account-wide.
The provider can deny operations for a particular member even when Preloop
lists the tool. The connection page shows each member's state and last use.
Choose **Revoke** to remove a member's provider credential and assignments.

## Agents and API keys

An account administrator can review provider assignments for each server.
In New, open **Agents → Connections** and expand the provider assignments
for an eligible key. In Classic, open an agent’s **Credentials** tab or
select a key under **Settings → API keys**. Each server lists the current
choice, connection state and last use. **Tools → Connection** lists both
members and machines for that server.

- **Use own connection** with a restricted API key or scoped bearer token
  issued for this caller. For OAuth, sign in with a dedicated provider account.
  Check the provider-reported identity and confirm the account before use.
  **Identity unverified** means the provider supplied no username.
- **Assign member** to act on a member’s behalf. That member must sign in and
  allow the request under **Tools → Your connections**. Reassigning requires
  fresh consent. A legacy owner assignment works only for the same active owner.
- **Replace** changes the selection. **Disconnect** removes the assignment and
  any dedicated credential from Preloop. Revoke reusable credentials at the
  provider too. A member’s own sign-in remains available to that member.

Anyone who can run the caller can exercise the selected provider permissions.
An unassigned agent or ordinary key cannot use its creator’s sign-in or the
discovery credential. A key bound to a managed agent uses the agent’s selection. Interactive
client keys and personal OAuth clients use the signed-in member’s connection.

An ordinary integration key without an interactive member binding needs an
explicit assignment. A refused call can link directly to the assignment
without exposing key activity or governance. A flow execution key also needs
an assignment unless it has an authenticated managed-agent binding.

Tool-call audit events show the upstream identity separately from the caller.
Policy exports carry the mode. Provider tokens, service grants and consent are
local to the instance. Before switching modes, review the affected callers.
Changing modes removes individual grants, assignments and pending sign-ins.
Switching to **Shared connection** requires a new shared credential or a fresh
administrator OAuth sign-in.
