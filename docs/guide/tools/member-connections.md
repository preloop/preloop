# Connect your own upstream account

Open **Tools → Your connections**. Choose **Connect** beside the server
you want to use. For provider sign-in, finish authorization in the browser
where you started. For API key or bearer authentication, enter your own
provider credential.

Return to your MCP client and repeat the refused call. A connected server
shows **Connected**, with the provider's account name when available.
The team shares its tool list and approval rules. Your provider permissions
determine which operations succeed.

Use **Reconnect** after revocation or expiry. **Disconnect** removes your
grant and its machine assignments. If an administrator asks to use your
connection for a named agent or key, review its name in **Your connections**
and choose **Allow connection** to consent.

## Why a call was refused

A refused call returns a `code` that names the one thing to fix:

| Code | Meaning | What to do |
| --- | --- | --- |
| `upstream_sign_in_required` | You have no grant for this server. | Open the `connect_url` and sign in. |
| `upstream_authorization_incomplete` | Sign-in started but the provider never finished authorizing it. | Open the `connect_url` and complete or restart sign-in. |
| `upstream_reconnect_required` | The provider rejected, expired or revoked your grant. | Open the `connect_url` and reconnect. |
| `upstream_retry_later` | The provider is rate limiting token refresh, or a refresh is in progress. | Retry later. Reconnecting does not help. |
| `upstream_assignment_required` | The caller is an agent or an ordinary API key with no explicit assignment. | An administrator assigns a connection (`assignment_url` for keys). |
| `upstream_consent_required` | An agent or key is assigned to a member's connection that the member has not approved. | That member chooses **Allow connection**. |
| `upstream_member_unavailable` | The selected grant belongs to someone who is no longer an active member. | An administrator reassigns the agent or key. |

Your personal sign-in authorizes only you, through the browser or the
interactive MCP client key created for you. It never authorizes another
member, a scoped API key you own or an agent. Preloop never falls back to an
administrator's or the discovery credential for a per-member server.
