# Connect your own upstream account

In the New UI, open **Agents → Connections → My provider sign-ins**.
In Classic, open **Tools → Your connections**.

## Personal provider sign-in

Choose **Connect** beside the server
you want to use. For provider sign-in, finish authorization in the browser
where you started. For API key or bearer authentication, enter your own
provider credential.

Return to your MCP client and repeat the refused call. A connected server
shows **Connected**, with the provider's account name when available.
The team shares its tool list and approval rules. Your provider permissions
determine which operations succeed.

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
