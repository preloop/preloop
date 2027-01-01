# Keep Preloop away from internal addresses

Editions: Preloop, Preloop Enterprise. This page is for the operator of an
installation.

Account members choose many of the addresses that Preloop connects to. Examples
are a tool server, a model endpoint or a self-hosted GitLab. By default Preloop
connects to any of them, because a self-hosted installation often uses servers
on its own private network.

**If people you do not know can sign up, turn the block on.** Otherwise a
member can point Preloop at services that only your network can reach.

## Turn it on

With Helm:

```yaml
outbound:
  blockPrivateTargets: true
```

Without Helm, set `OUTBOUND_BLOCK_PRIVATE_TARGETS=true` on every backend
process: the API, the gateway and the workers.

Preloop then refuses loopback, private, link-local, shared (`100.64.0.0/10`),
reserved and cluster-internal addresses. IPv6 forms that contain such an IPv4
address are refused too.

The check runs on each new connection, not only when someone saves an address.
Preloop resolves the name once, checks every answer and connects to a checked
one. A DNS answer that changes later cannot move the connection. A redirect to
an internal address is refused.

## Allow your own networks

Name the networks that members may still use:

```yaml
outbound:
  blockPrivateTargets: true
  allowedCidrs: "10.20.0.0/16,192.168.5.10/32"
```

The variable is `OUTBOUND_ALLOWED_CIDRS`. Link-local and cloud metadata
addresses are refused even inside a network you name.

Some features also have their own list. They need it with and without the block:

| Setting | Needed for a private |
| --- | --- |
| `MODEL_ENDPOINT_ALLOWED_CIDRS` | model endpoint or Mattermost server |
| `MCP_OAUTH_ALLOWED_CIDRS` | sign-in address of a tool server |
| `REST_API_ALLOWED_CIDRS` | REST API added as tools |

## What it covers

- Tool servers: scans, health checks, calls and sign-in discovery
- Model endpoints, including audio and session search models
- GitLab and Jira addresses, both new and saved
- Identity provider documents for the gateway
- Git reads and backports that the backend makes itself
- Webhooks, including those on approval routes

It includes the two older switches, `WEBHOOK_BLOCK_PRIVATE_TARGETS` and
`TRACKER_BLOCK_PRIVATE_TARGETS`. Each of them still works alone for its own
feature.

It does not cover flow containers, which have their own network policy, or
addresses that only an operator can set.

## Before you turn it on

- **Saved addresses are checked too.** A tool server, tracker or model on a
  private network stops working until you allow its network.
- **Proxies are not used.** Preloop connects directly and ignores `HTTP_PROXY`
  and `HTTPS_PROXY` for these requests, because a proxy would resolve the name
  again. If your installation can only reach the internet through a proxy, keep
  the block off and restrict the proxy instead.
- **Git remotes must use HTTP or HTTPS.** Branch lookups and backports that the
  backend makes over `ssh://` or `git://` are refused. Flow containers are not
  affected.
- **Private identity providers need a named network.**
  `GATEWAY_IDP_ALLOW_PRIVATE_ISSUERS` alone is no longer enough.

## What members see

A member who adds a blocked address reads that it is an internal address, with a
link to the runner guide. The answer is the same whether or not something
listens there.

[A server on a member's computer](../guide/tools/runner-mcp.md) still works. The runner
makes that connection, so the address never passes through the backend.
