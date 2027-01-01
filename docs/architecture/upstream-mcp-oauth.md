# Upstream MCP OAuth lifecycle

The external MCP client uses `services/upstream_mcp_oauth.py`. This is separate
from Preloop's inbound MCP authorization server. Apply the additive
`20261110_upstream_mcp_oauth` migration before running this application version.
Drain old application workers before accepting new OAuth setup/refresh requests:
they cannot read the new encrypted references. Downgrading removes the new
connection records and their references; grants created by this lifecycle then
need reconnecting. Existing bearer/API-key connections are unchanged; existing OAuth grants remain
usable and are moved into encrypted storage on their next refresh or reconnect.

A server in member sign-in mode uses the administrator's grant for discovery.
Each member or assigned service connection has its own authorization transaction,
refresh lease and upstream client. The account-wide catalogue and approval rules
still govern calls. [Upstream connection modes](../guide/tools/upstream-connection-modes.md)

## Discovery and authorization

Preloop checks the MCP endpoint for a 401 challenge with an unauthenticated
GET. If GET returns 405, it sends one empty POST. For a non-root path ending in
`/` that redirects or returns no challenge, Preloop tries once without the
last slash, keeping the query. If that URL challenges, a successful account
sign-in saves it for tool calls. Discovery never follows cross-origin redirects.

An explicit `resource_metadata` challenge selects the metadata location.
Otherwise Preloop tries the path-specific `/.well-known/oauth-protected-resource`
location, then the origin location. Either location can advertise the exact
MCP endpoint. For example, root metadata can identify
`https://api.example.com/mcp` for that transport. The normalized scheme,
host and port must match, as must the path and query. A trailing slash on
a non-root path matters. The metadata URL can omit the transport query.
If it includes a query, it must match the transport query.

For compatibility, the final metadata URL can also identify the origin or
a parent resource covering the endpoint at a complete path boundary.
Root metadata can therefore identify `https://api.example.com` for the
same transport. An empty path and `/` are equivalent at the origin. A
parent audience with a query requires that query on both the transport and
metadata URLs. Parent matching is an exception to the exact request URL
match in RFC 9728 section 3.3. Authorization and token requests use the
advertised spelling. MCP calls keep the transport path and query.

Preloop resolves the selected `authorization_servers` issuer through RFC 8414
or OIDC metadata, whose issuer must match exactly. Several advertised issuers
require an explicit `auth_config.issuer`. Explicit metadata never falls back to
contradictory legacy metadata. Legacy servers may advertise authorization-server metadata
at their MCP path or origin when protected-resource metadata is absent.
One explicit compatibility mapping applies before discovery: Google's
remote MCP servers advertise `https://accounts.google.com/` while Google's
metadata reports `https://accounts.google.com`, so the slashed form is read
as the unslashed one (#2699). Every other issuer must match exactly; trailing
slashes are not stripped in general.

Setup accepts a pre-registered `client_id`, optional write-only `client_secret`,
`token_endpoint_auth_method` (`none`, `client_secret_post`, `client_secret_basic`),
`scope` or `scopes`, and optional `authorization_params`: extra string query
parameters for the authorization request, such as
`{"access_type": "offline", "prompt": "consent"}`. They cannot set
`response_type`, `client_id`, `redirect_uri`, `state`, `code_challenge`,
`code_challenge_method`, `resource` or `scope`. When the issuer is
`https://accounts.google.com`, `access_type=offline` and `prompt=consent` are
sent by default so Google returns a refresh token; `authorization_params`
overrides either value.

When neither `scope` nor `scopes` is configured, Preloop uses the Bearer
challenge's `scope` for the verified protected resource. If the resource lists
supported scopes, every requested scope must appear there. Preloop never
requests the entire supported list just because it is advertised. For example,
Inngest rejects a missing scope with `invalid_scope`. Its challenge includes
write permissions. Configure a narrower scope to restrict the request.

Without a configured client ID, setup prefers a verified public client ID
metadata document when the issuer advertises support for one. It falls back to
advertised RFC 7591 dynamic registration when the document is unavailable.
If the issuer rejects the automatically selected document with
`invalid_client`, `invalid_client_metadata` or `unauthorized_client` on a
verified callback or during code exchange, Preloop tries registration once.
The browser starts a new authorization with fresh state, cookie and PKCE.
User denials, scope errors and provider pages that never return to the
callback do not trigger this retry.

### When the provider forgets the registered client

A provider can drop a dynamically registered client. It then refuses token
refreshes with `invalid_client`, and its authorization page shows an error
without returning the browser, so Preloop never hears about it.

- A refused refresh stores a fixed code in `sign_in_error`, for example
  `refresh_invalid_client` or `refresh_invalid_grant`. Provider text is not kept.
- The server's connection records whether its client came from dynamic
  registration (`dcr`) or was entered by an administrator (`manual`). When the
  provider answers `invalid_client` for a `dcr` client, the next sign-in on that
  server registers again before leaving for the provider. One worker holds a
  45 second claim; concurrent sign-ins wait for its client.
- A client ID entered by an administrator is never replaced. Servers connected
  before this record existed have an unknown origin and are not replaced
  automatically either.
- **Register again** (`POST /api/v1/mcp-servers/{id}/oauth/register-client`)
  lets an administrator replace a client of `dcr` or unknown origin, for
  providers that only show an error page.

The new client is stored encrypted next to the saved one and applies to every
new sign-in. Existing grants keep refreshing with the client they were issued
to. The administrator's next completed sign-in makes the new client the saved
one. Each record names the server URL and client, so it stops applying when an
administrator changes either.

Preloop keeps an automatically selected document URL with the grant for
refresh. A reconnect or a new member sign-in selects the client again.
Existing saved `client_id` values remain pinned because older grants did
not record how the ID was chosen. Clear the client ID in Advanced settings
to enable automatic selection for those connections.

Configure the external HTTPS `PRELOOP_URL` and allow anonymous GET requests to
`/api/v1/mcp-servers/oauth/client.json` through the reverse proxy. The issuer
must be able to fetch that URL. Preloop checks that it serves the matching
client document and exact callback before redirecting the browser.

The client home page is the configured public site (`PRELOOP_URL`). The
frontend serves the brand mark at `/images/mcp-client.png` on that same site.
For white-label builds, set `branding.mcp_client_logo` in `brands.yaml` to a
path under the frontend public directory. Use a square PNG of at least 256
pixels per side and under 100,000 bytes. The default is `/images/favicon.png`.

Vercel MCP uses the public document. Its dynamic registration endpoint
requires approved redirect URIs. Leave `response_mode` unset for a browser
redirect and keep S256 PKCE enabled.

A dynamic registration succeeds when its returned `redirect_uris` includes the
callback and the client uses a compatible `token_endpoint_auth_method` (`none`,
`client_secret_post`, or `client_secret_basic`). Confidential registration
credentials are stored in the encrypted `SecretReference` when the connection
completes. Authorization uses S256 PKCE, a state nonce, the exact configured
callback URI, and resource indicators on both authorization and token requests.
Set `PRELOOP_URL` to the external console origin to configure the callback URI.

The ten-minute transaction stores hashed state/browser nonces, account and user
identity, the user's authentication generation, server configuration version,
issuer, redirect URI, and encrypted PKCE/context. An HttpOnly, SameSite=Lax cookie
binds the callback to the initiating browser (Secure on HTTPS). CRUD locks the
server and consumes the transaction once, before token exchange, on any worker.
Expired transactions are removed when another sign-in starts and by a pass that
API processes run every minute. Expiration is always enforced even before
physical cleanup. Deletion, disconnect, or a
configuration replacement invalidates obsolete state. Credential completion
compares the version again so an in-flight exchange cannot undo replacement.

Signing in again on a working connection does not interrupt it. The attempt gets
its own identifier, and the grant in use keeps serving and refreshing until the
new one is stored. An abandoned, expired or refused attempt leaves it unchanged.

## Audit

| Action | Written when |
| --- | --- |
| `mcp_sign_in_started` | The browser is sent to the provider |
| `mcp_sign_in_returned` | The provider's answer passes the state and browser checks |
| `mcp_sign_in_failed` | A step fails, with a fixed `stage` and `reason` |
| `mcp_sign_in_expired` | Ten minutes pass without an answer |
| `mcp_client_registered` | A replacement client is saved (`automatic` or by an administrator) |

Rows name the person, the server and whether the connection belongs to a
`member`, a `service` or the `server`. They never contain a URL, code, state,
token, client ID or provider text. Expired attempts are also logged as warnings.

## Storage and refresh

`upstream_mcp_oauth_connection` owns a tenant-scoped `SecretReference` using the
existing local encrypted backend. The secret contains the grant and registration
credentials. `mcp_server.auth_config` retains public configuration.
`GET /api/v1/mcp-servers` returns that public OAuth configuration without
write-only credential markers and batches connection-state reads without
decrypting credentials. Before editing, clients must fetch
`GET /api/v1/mcp-servers/{id}` to obtain the redacted credential markers; the
console does this when opening the edit form. Submit those markers with the
edited configuration to preserve stored secrets. A write-only edit merges the
markers under the server lock, so a stale browser response cannot restore
tokens superseded by a refresh. Policy snapshots do not copy new OAuth grants.

Before every MCP session, the pool reads the current connection version.
Tokens expiring within 60 seconds require refresh; absent expiry is treated as
unknown. CRUD claims a bounded lease in a short transaction, releases the DB
before the token request, then commits the complete rotated pair and expiry
atomically. A missing replacement refresh token retains the previous value;
missing expiry clears the previous expiry. Other workers wait for the winning
version. A stale completion cannot overwrite a new version or disconnect.
Configured introspection checks the resolved token again before a session.

A refresh POST has a 15-second deadline and is never retried automatically.
Once started, a refresh is stored even if the request that needed it ends first.
Invalid grants, malformed responses, timeouts, and expired abandoned leases
require reconnecting because the token might already have been consumed. An
explicit rate limit releases the lease with a cooldown. At most one recovery
refresh is allowed for an explicit authentication rejection during session
setup, before dispatch. A lost response to a read-only call permits one retry
in a fresh session with the current credential and another authorization check.
For other calls, connection loss or timeout returns an **unknown outcome**.
Check the remote result before deciding to invoke the tool again.

Immediately before dispatch, Preloop records the member connection's last use.
This also updates its modification time. A recent modification time alone
does not establish that the credential rotated.

## Network and privacy boundaries

Discovery has a 45-second total budget, 15 seconds per request, at most two
transient retries, and three redirects with loop detection. `Retry-After` must
fit the remaining budget. Every outbound destination and redirect is validated.
DNS results are checked and the connection is pinned to a checked IP while
preserving HTTP Host and TLS SNI/certificate validation. Ambient proxy settings
and credentials are disabled. Token/registration POST redirects are refused.

HTTPS public addresses are the default. Explicit local development can allow
private or loopback CIDRs through `MCP_OAUTH_ALLOWED_CIDRS`; HTTP requires this
operator opt-in. Link-local, unspecified, multicast, and reserved addresses stay
blocked. When a private address is refused, the check answers 422 with
`detail.code: private_address` and sends nothing to it. The console then names
this setting and offers to connect without the check, through the same create
call and permission as any other client. Every other blocked address gets the
general refusal without a code. With `OUTBOUND_BLOCK_PRIVATE_TARGETS` on, every
internal address gets `detail.code: internal_address` instead, without an offer
to skip the check. This setting is independent of model-gateway
network exceptions.

Metadata and registration never receive the MCP bearer. Errors omit provider
bodies. Application access logs redact OAuth callback/authorize queries and error
telemetry excludes these routes. Configure any external reverse proxy to omit
query strings for these routes too.

## Console and disconnect

Before redirecting the browser, Preloop records **Sign-in not completed**
and the registration method on the saved server. A personal sign-in leaves
the discovery connection unchanged. **Retry** replaces the pending transaction
immediately. A successful callback clears the diagnostic. When the provider
returns an error, the initiating browser can read its description and follow
the link back to Tools. Provider text stays out of the server record.

Cancel or disconnect clears
local access/refresh grants and pending transactions and invalidates pooled
credentials. Encrypted client registration remains available for reconnect.
Disconnect intentionally makes no upstream revocation request; revocation is
not part of this local operation. Disabling an OAuth server drops its grant the
same way, so it reads as disconnected and needs a reconnect after re-enabling.

Every write goes through `crud_mcp_server`, including policy apply: OAuth secrets
never reach the `auth_config` JSONB column, and switching a server away from
OAuth keeps only the public fields of its old configuration. A snapshot
round-trip re-applies the exported public configuration without touching the
stored grant.

All automated coverage uses synthetic providers and a local PostgreSQL database.
Real-provider authenticated compatibility remains a separately authorized release
gate. This lifecycle continues to use the MCP SDK 1.x transport API.
