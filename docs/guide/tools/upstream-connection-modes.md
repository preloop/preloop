# Choose an upstream connection mode

In **Tools**, add an MCP server or open its **Connection → Edit connection**
form. **Shared connection** uses one provider credential across the account
and is the default for existing servers.

Choose **Each member signs in** for a server using provider OAuth, a bearer
token, or an API key. The administrator's configured credential becomes the
**Discovery connection**. It lists tools for the account. Members can connect
immediately under **Tools → Your connections**. A member without a connection gets a sign-in
link before rule evaluation.

Tool settings, tool sets, access rules and approvals still apply account-wide.
The provider can deny operations for a particular member even when Preloop
lists the tool. The connection page shows each member's state and last use.
Choose **Revoke** to remove a member's provider credential and assignments.

## Agents and API keys

As an administrator, open **Agents → Credentials → Upstream connections** or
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
discovery credential. A bound agent uses the agent’s selection. Interactive
client keys and personal OAuth clients use the signed-in member’s connection.

Tool-call audit events show the upstream identity separately from the caller.
Policy exports carry the mode. Provider tokens, service grants and consent are
local to the instance. Before switching modes, review the affected callers.
Changing modes removes individual grants, assignments and pending sign-ins.
Switching to **Shared connection** requires a new shared credential or a fresh
administrator OAuth sign-in.
