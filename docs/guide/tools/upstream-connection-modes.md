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

- **Use own connection** lets a caller use a restricted credential. On an
  OAuth server, choose **Sign in with a dedicated account** or **Use an API
  key**. For a sign-in, check the provider-reported identity and confirm the
  account before use. **Identity unverified** means the provider supplied no
  username. For a key, paste only the key or scoped token issued for this
  caller. The row shows which method is active.
- **Assign member** to act on a member’s behalf. That member must sign in and
  allow the request under **Tools → Your connections**. Reassigning requires
  fresh consent. A legacy owner assignment works only for the same active owner.
- **Replace** changes the selection. **Disconnect** removes the assignment and
  any dedicated credential from Preloop. Revoke reusable credentials at the
  provider too. A member’s own sign-in remains available to that member.

For OAuth servers in **Each member signs in** mode, set **Agent key header**
under **Connection mode** in the server form. The default `Authorization`
sends `Authorization: Bearer <key>`. Enter a custom header name such as
`X-API-Key` to send `X-API-Key: <key>`. This setting applies to all dedicated
keys on that server. Discovery and member calls continue to use OAuth.

Anyone who can run the caller can exercise the selected provider permissions.
An unassigned agent or ordinary key cannot use its creator’s sign-in or the
discovery credential. A bound agent uses the agent’s selection. Interactive
client keys and personal OAuth clients use the signed-in member’s connection.

Tool-call audit events show the upstream identity separately from the caller.
Policy exports carry the mode and agent key header. Provider credentials and
consent stay local to the instance. Before switching modes, review the affected callers.
Changing modes removes individual grants, assignments and pending sign-ins.
Switching to **Shared connection** requires a new shared credential or a fresh
administrator OAuth sign-in.
