# Choose an upstream connection mode

In the New UI, open **Tools → Servers** and choose **Connect a server** or
open a server and choose **More → Edit server**. In Classic, add an MCP
server in **Tools** or open **Connection → Edit connection**.

A member who may not connect servers sees **Ask for a server** on that page in
New. The request, with one line why, waits in the Inbox of everyone who may
connect servers. **Connect** opens the form filled in, and **Decline** needs a
reason. The member sees the answer on Home and under **Tools → Servers**.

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
For OAuth servers, tool lists and search results show only tools the provider
advertises to your sign-in when Preloop can retrieve that list. If the list
is unavailable or takes longer than 5 seconds, Preloop keeps the account
catalogue visible and checks your sign-in again when you call a tool. A change
the provider makes to your tools can take 30 seconds to show. The connection page shows each member's state and last use.
Choose **Revoke** to remove a member's provider credential and assignments.

## Agents and API keys

An account administrator can review provider assignments for each server.
In New, open **Agents → Connections** and expand the provider assignments
for an eligible key. In Classic, open an agent’s **Credentials** tab or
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

Starting a replacement sign-in immediately removes the old assignment, even
if you cancel at the provider. To finish an interrupted sign-in for the same
assignment, use its retry action. A rejected dedicated key shows **Needs
replacement**. Choose **Replace** and enter a fresh key or explicitly choose
a dedicated account. If a save fails without a clear result, refresh and check
the assignment before taking another action.

For OAuth servers in **Each member signs in** mode, open **More options**
on the sign-in step to find **Header for agents' own API keys**. This setting
applies to agents and other callers using a dedicated API key. Members who
sign in and the discovery connection continue to use OAuth.

Leave `Authorization` unless the provider’s documentation names another
header. The default sends `Authorization: Bearer <key>`. A custom name
such as `X-API-Key` sends the raw key in that header. **More options** opens
automatically when you edit a server with a saved custom header.
Clearing the field restores the default. Changing only this header preserves
existing grants and sign-ins in progress. Servers configured with **API key
header** as their authentication method still use the raw key in
`auth_config.key_name` (default `X-API-Key`), even if that name is
`Authorization`.

Anyone who can run the caller can exercise the selected provider permissions.
An unassigned agent or ordinary key cannot use its creator’s sign-in or the
discovery credential. A key bound to a managed agent uses the agent’s selection. Interactive
client keys and personal OAuth clients use the signed-in member’s connection.

An ordinary integration key without an interactive member binding needs an
explicit assignment. A refused call can link directly to the assignment
without exposing key activity or governance. A flow execution key also needs
an assignment unless it has an authenticated managed-agent binding.

Tool-call audit events show the upstream identity separately from the caller.
Policy exports carry the mode and agent key header. Provider credentials and
consent stay local to the instance. Before switching modes, review the affected callers.
Changing modes removes individual grants, assignments and pending sign-ins.
Switching to **Shared connection** requires a new shared credential or a fresh
administrator OAuth sign-in. A switch to shared OAuth takes effect only
after successful sign-in. Other saved edits survive cancellation. Changes to
the provider URL, authentication method, client or scopes can remove individual
connections even when the mode stays the same. Review these changes separately.

## Upgrading an instance

Apply migrations before starting readers that use the new columns. Upgrade
the console, API, gateway and workers together before assigning dedicated keys
on OAuth servers. Older readers can mistake a key for a provider sign-in.
Changing a console preference cannot make mixed versions compatible.

An older console may show a generic save error when you try to sign in again
for an existing dedicated connection. The updated API returns `409` if that
request omits the assignment ID and supplies no new key. It leaves the
assignment intact. Refresh in the updated console and check the current method
and state. Use the retry action for an interrupted sign-in. Choose **Replace**
only when you intend to remove the existing credential.

## Reviewed connection API

Use the following operations under `/api/v1` from an interactive session.
Keep the review fields from the same server and caller. A successful read or
preview does not establish which server will handle the write.

- **Connect a server** in the guided dialog with `create_mcp_servers`.
  Preview the name, URL and optional tool prefix with `POST /mcp-servers/check`
  without credentials. Send the reviewed settings to
  `POST /mcp-servers/reviewed/create` with explicit `auth_type` and
  `connection_mode`. Individual sign-in requires an account administrator.
  The API checks the name and prefix before connection validation and again
  under lock before saving. A conflict returns `409`. Choose a different name
  or prefix and review again. Automatic discovery requires
  `manage_mcp_servers` and waits for sign-in on OAuth servers.
  A `201` response identifies the saved server. Check discovery separately
  and retry a failed scan on that same server. If the receipt is missing or
  does not match, refresh **Tools** or ask an account admin to check for
  the server before creating another. On `404` or `405`, reopen the dialog
  after updating the API. Older versions can ignore `?reviewed=true` on
  the ordinary `POST /mcp-servers` used by Classic and API clients.
- **Assign, replace or disconnect** with
  `PUT /upstream-connections/{server_id}/assignments/{kind}/{principal_id}/reviewed`.
  An account administrator supplies `expected_grant_revision` from the connection
  list and `expected_assignment_id` from the caller. Use an explicit JSON `null`
  for a first assignment. Both fields are required for agents (`agent`) and
  standalone keys (`key`). Use `mode: member` with `user_id`, `owner` for the
  current owner as a member, `service` for dedicated access, or `unassigned`
  to disconnect. Member selection requires fresh consent. For a service, send
  a fresh `token` to install or rotate a key or bearer token. Only OAuth
  servers allow a service without a token to start dedicated sign-in.
  Success returns `204` and a fresh `X-Assignment-Id` except on disconnect.
- **Start or resume dedicated sign-in** with `POST` to the same reviewed
  address followed by `/authorize-token`. Send the current assignment ID and
  server revision in the two expectation fields. This returns `200` with a
  short-lived `authorize_token` bound to the connection, assignment and server
  revision. The browser authorization step checks them again before setup.
  An older handler rejects the reviewed ticket with `401`. Refresh and start
  sign-in again on the current assignment. After returning, check the account and
  submit its current `authorization_id` to the existing caller `/confirm`
  endpoint. A superseded or already confirmed authorization returns `422`.
- **Edit server settings** with `PUT /mcp-servers/{server_id}/reviewed` and
  `expected_grant_revision` from server detail. The usual server edit rights
  apply. Individual connections require account administration. To switch
  modes or reset individual grants, include `expected_connection_review`
  from the `review` field of `GET /upstream-connections/{server_id}/mode-change`.
  Disabling a server with individual connections also requires this review.
  A header-only edit needs the server revision alone. The guided editor also
  sends the inventory preview's `revision` as the `impact_revision` query
  parameter. If either review is stale, reopen the server and check the new
  impact. Success returns the updated server with `200`.

Missing required IDs or malformed fields return `422`. A stale expectation
or missing review for a reset returns `409` before replacement. An unavailable
caller, connection or reviewed route can return `404`. Refresh in an updated
console and verify the current method, assignment, header and status. If the
response or assignment receipt was lost, the change may already have taken
effect. If sign-in stopped after a successful save, use **Sign in** on that
disconnected assignment. Never automatically repeat a write or fall back to
an unreviewed route.

The original endpoints remain available. Older tabs and API callers can
still send unguarded edits, including a changed header, a new credential,
a member selection or a disconnect. An intentional header change and a stale
form restoring its earlier header can send identical requests. Reopen older
forms on a compatible version before editing.
