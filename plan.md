# Local MCP servers through a runner

## Authority and data

The person at the machine selects a named entry from a known client file or
an explicit JSON file. Discovery lists safe names only. Add generates an
opaque entry UUID locally. The private file beside runner state holds the
command, arguments, environment or loopback endpoint and local headers.
Removing an entry revokes locally first. Never send local configuration,
child output streams, exceptions or raw transport errors as diagnostics.

Use an ordinary MCP server with transport `runner`, an empty URL, the existing
owner, a runner binding, a credential generation binding and private access
by default. Use the server UUID as the entry UUID. Require both the registered
owner's identity and runner proof at registration. Only a tool manager can
explicitly expand access after warning about the owner's machine and rights.
An account tool set cannot confer private access. A policy references an
existing binding and preserves prefix and rules. Import cannot enroll a
machine, move a binding or expand access.

## Protocol and failure

Version 1 uses the authenticated outbound websocket. Core NATS request/reply
addresses the account, runner and current socket generation. Each request
has a fresh ID, a short dispatch deadline, the opaque entry, and either
tools/list or tools/call with a tool name and JSON arguments. Only the API
worker holding that socket dispatches. Probe the socket before sending any
arguments. Recheck account, active owner, caller,
token and generation using CRUD. Reject obsolete responses. The runner
accepts no launch fields from the wire. Cap frames, concurrency (four MCP
slots independent of models), startup and total time. Return bounded error
codes. Never persist or replay an RPC. Missing peers fail with a machine
name, incompatible peers with upgrade guidance. Distinguish an offline
refusal from a lost reply after dispatch where effects may have occurred.

Use the existing MCP pool boundary for scans and calls, cached inventory for
listing, and the ordinary gateway for tool sets, approvals, prefixing,
sensitive data, live read checks and audit. No inbound port, general HTTP
proxy, shell interpretation, automatic discovery consent, remote install,
sampling, roots, elicitation, resource or prompt RPCs. Local servers are
trusted programs with the owner's permissions. Literal secret filtering
cannot sandbox a malicious program that deliberately encodes data.

## Threats and verification plan

| Threat | Test |
| --- | --- |
| Forged registration or launch parameters | Missing proof, wrong owner, unknown UUID, unknown fields and a removed entry fail closed |
| Redirect, proxy or DNS escape | Reject non-loopback, userinfo, redirects and proxy environment, verify HTTP never runs on backend |
| Secret in discovery, child logs, schema, error or result | Seed a unique environment value, inspect captured frames, output, logs, database and policy |
| Private tool leaked by caches, aliases, another agent or share | Alternate OAuth callers, accounts and tool sets, call by name directly and through discovery, verify explicit sharing and revocation |
| Direct access by a different tool manager | Request catalog hints, starter and suggested rules, configuration and rule IDs, sharing changes, OAuth and deletion for a private server. Expect 404 on each route |
| Stale privilege after approval or account changes | Disable owner, rotate token, remove runner and approve while offline, verify no invocation |
| Duplicate writes after disconnect | Sleep mid-call, reconnect on a second API worker, reject stale replies and check execution count |
| Blocking or abandoned process | Real stdio with junk, stuck initialization, exit, backoff, removal and shutdown, verify child cleanup |
| Resource exhaustion and starvation | Four concurrent slow calls, overflow, oversized data and independent model frames |
| Bypass of normal governance | Real runner websocket, Core NATS, two API workers, OAuth gateway, stdio and loopback HTTP scans and calls, prefix, rules, approvals, redaction, audit, code reads |
| Unsafe import or old peer | Round-trip references, reject rebinding, exercise missing version and unknown endpoint |

## Test locations

* `runner_mcp_test.go` exercises local selection, registration, token changes,
  process management, literal echo refusal, loopback HTTP, forged entries,
  unsupported methods, size limits and separate model capacity.
* `test_runner_mcp.py` under backend services covers principal types, policy
  import, code read eligibility, server deletion, inactive owners, token
  rotation, URL probes, old peers and a half-open connection.
* `scripts/test_runner_mcp.py` covers the live socket, two API workers, OAuth,
  both transports, access changes, a denied call, upstream redaction, audit,
  a held approval, concurrent calls, reconnect and a lost reply. The script
  searches captured frames, logs and a disposable database for a synthetic
  secret. Existing gateway tests exercise placeholder handling.
* `runner-server.test.ts` checks both presence states, the access warning
  and cancellation. Operation classification tests keep enrollment and
  sharing out of agent management operations.
