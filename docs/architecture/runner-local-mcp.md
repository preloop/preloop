# Runner MCP transport

The [setup guide](../guide/tools/runner-mcp.md) covers local consent and access.
The transport joins the [runner websocket](runner-local-models.md) to the
ordinary [MCP gateway](mcp.md) at the client pool.

## Registration and authority

The CLI selects one local entry, resolves the executable on the machine,
generates a UUID and persists the approved configuration atomically with
owner-only permissions. The registration request to
`POST /runners/{runner_id}/mcp` contains the ID, display name and a proof of
the current runner credential. Registration also authenticates the user and
checks the runner's account, owner, capabilities and lifecycle. The UUID
identifies the server and the local entry. The proof binds it to the runner,
name and current credential. The server stores a generation digest.

A runner MCP row has an empty URL, no upstream credentials, transport
`runner`, an owner and a runner ID. Normal create and update cannot supply
or change the binding. Account access defaults off. The dedicated access
endpoint requires interactive management authority and an explicit
acknowledgement from the sharing member to enable it. Cross-account resource
shares cannot extend this grant. Policy documents carry reference IDs,
the tool prefix and rules. They cannot restore local launch settings.

The account catalogue stores descriptions. Gateway listing filters the
winning server for each exposed name by principal before building the caller's
tool surface. Private calls require the owner's personal identity. Shared
calls still require the same account. Dispatch uses a per-invocation client
with the selected identity and current connection. Rules, grant checks,
approvals, placeholders, read eligibility, response filters and audit execute
in the existing pipeline. An approval pins the connection generation and the local settings revision.

`PUT /runners/{runner_id}/mcp` requires the owner's edit permission and
a separate proof bound to the local name, ID, runner and replacement action.
The API returns a new opaque revision and clears the successful scan time.
The CLI signs the revised entry and replaces it atomically. A lost response
leaves mismatched revisions, so dispatch fails closed until an update succeeds.
The bridge checks the revision before dispatch and on receipt. The runner
retires the old process and rejects stale requests. Publication checks the
revision under the server lock, so an earlier scan cannot enable a replacement.
Only updated entries include a revision on the wire.

## Protocol version 1

A supporting runner advertises `mcp_proxy_version: 1`. The API holding its
socket subscribes to
`preloop.runner_mcp.<account UUID>.<runner UUID>.<connection generation>`.
Core NATS request/reply has no persistent queue, reconnect buffer or retry.
An API worker rechecks the owner, server binding, token and current connection
before sending and before accepting a result.

Before dispatch the API sends an opaque `mcp_probe`. A runner has two
seconds to acknowledge with `mcp_ready`. An unresponsive socket receives no
arguments. After the acknowledgement the API rechecks authorization.

The socket request has type `mcp_request`, a fresh `request_id` and an `mcp`
object with `version`, `entry`, an expiry in Unix seconds and either
`tools/list` with an optional cursor or `tools/call` with a name and arguments.
The CLI checks the allowlist and expiry again after initialization. It originates the local MCP handshake.
Only a result or fixed error code returns in `mcp_response`. The bridge
allowlists scan reasons. Unknown errors retain the generic warning.
A tool call with an uncertain result is never retried. Clients cannot
request launch options or a network destination. The runner refuses
server-to-client requests. Sampling, elicitation, roots, resources and prompts
are out of scope.

The runner has four MCP slots separate from model traffic. RPCs are limited
to 512 KiB per direction, five seconds for initialization and 30 seconds for
an operation. A scan can read up to 16 pages and 1,000 tools. Stdio uses a
process group per active entry, bounded newline framing, request IDs and
a single reader. Failures back off from one to 30 seconds. Shutdown and
removal stop and reap the child. HTTP uses the loopback-only dialer and
local headers without redirects. Neither transport forwards child diagnostics.
Use trusted servers. Secret echo checks cannot detect arbitrary encodings.

## Failures and verification

Stored presence and the live NATS subject keep offline failures out of
unrelated listings. Sleep and disconnect close the bridge. A lost already
dispatched call reports an uncertain outcome. A stale connection cannot
satisfy or repeat that request. A missing capability requires a runner upgrade.
The CLI reports registration failure against an older API. No minimum CLI
version changes.

Run the isolated acceptance rig in `scripts/test_runner_mcp.py` with a
disposable local database, NATS and a compiled CLI test binary. It launches
two API processes, a real runner session and two local MCP servers. The
OAuth test client exercises scans, direct tool calls, access checks, concurrent
requests, sleep, approval, reconnect and audit.
