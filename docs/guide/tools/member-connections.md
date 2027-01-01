# Connect your own upstream account

In the New UI, open **Tools → Servers** and choose a server’s **Connections**
tab. To review all your sign-ins, open **Agents → Connections → My provider
sign-ins**. In Classic, open **Tools → Your connections**.

## Personal provider sign-in

Choose **Everyone in the account** and **Each member signs in** when your
team needs the same tools but each person should use their own provider
permissions. For a tool only you and your personal agents need, choose
[Only me](external-mcp.md) when adding the server. Hiding a team server
only changes your list. It leaves the connection and permissions in place.

**Discovery** lets Preloop list tools for the account. Even when the server
is active, check **Your connection** to see whether you can sign in or
need to reconnect.

| Your connection | Next step |
| --- | --- |
| Not connected | Choose **Sign in**. |
| Sign-in in progress | Finish in the original browser or choose **Start again**. |
| Needs sign-in | Choose **Reconnect**. The provider ended or did not renew your sign-in. |
| Sign-in not completed | Choose **Retry** after checking the points below. |
| Connected | Check the provider account when shown. Tool access and approval rules still apply. |
| Status unavailable | Refresh or open the server’s connections to check access. |

Finish provider authorization in the browser where you started. For API key
or bearer authentication, enter your own provider credential. Saving discovery
or connecting a dedicated service does not sign you in. The catalog’s
**Connected** filter checks your own sign-in for individual connections.
A separate scan error can still prevent a tool from being available.

After checking the connection, return to your MCP client and retry the refused
call yourself. Preloop does not replay it when you return from sign-in.

## If the provider does not send you back

You sign in at the provider, so you need your own account there. If your team
shares an organization or workspace at the provider, your account needs access
to it. Preloop waits 10 minutes and then shows **Sign-in not completed**. If the
provider showed an error page, ask your administrator.

An administrator opens the server's **Connections**. After two unfinished
sign-ins in a row, a notice names the member. If the provider shows an error
instead of its sign-in page, it may no longer recognise Preloop's registration.
Choose **Register again**, then ask the member to retry. People who are signed in
stay signed in. A client ID entered by hand is not replaced. Change it under
**Edit connection**.

Signing in again on a working connection keeps it in use until the new sign-in
completes.

Use **Reconnect** after revocation or expiry. **Disconnect** removes your
grant and its machine assignments. If an administrator asks to use your
connection for a named agent or key, review its name beside the server
and choose **Allow connection** to consent.

## Why a call was refused

A refused call returns a `code` that names the one thing to fix:

| Code | Meaning | What to do |
| --- | --- | --- |
| `upstream_sign_in_required` | You have no grant for this server. | Open the `connect_url` and sign in. |
| `upstream_authorization_incomplete` | Sign-in started but the provider never finished authorizing it. | Open the `connect_url` and complete or restart sign-in. |
| `upstream_reconnect_required` | The provider rejected, expired or revoked your grant. | Open the `connect_url` and reconnect. |
| `upstream_retry_later` | Another request is still refreshing your grant. | Retry shortly. Reconnecting is not needed. |
| `upstream_assignment_required` | The caller is an agent or an ordinary API key with no explicit assignment. | An administrator assigns a connection (`assignment_url` for keys). |
| `upstream_consent_required` | An agent or key is assigned to a member's connection that the member has not approved. | That member chooses **Allow connection**. |
| `upstream_member_unavailable` | The selected grant belongs to someone who is no longer an active member. | An administrator reassigns the agent or key. |

Your personal sign-in authorizes you through the browser or an interactive
MCP client key. Another member, an ordinary integration key or an agent
cannot inherit that sign-in. Preloop never falls back to an
administrator's or the discovery credential for a per-member server.
