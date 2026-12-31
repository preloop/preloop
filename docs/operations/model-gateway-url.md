# Check which gateway URL an agent calls

Editions: Preloop (open source), Preloop Cloud, Preloop Enterprise. Unless stated otherwise, everything on this page ships in open-source Preloop.

The *model gateway* is the Preloop service that proxies agent model traffic
(`/openai`, `/anthropic`, `/gemini`) to the upstream provider.

Every agent that routes model traffic through Preloop is told one base URL,
and a wrong one fails the same way each time: `404 Not Found` from
`POST .../openai/v1/responses`, no upstream call, no tokens billed, a flow
execution that ends with nothing useful in it. The URL is chosen in two
places, and they answer different questions.

## Where the value comes from

A model row may carry its own URL in `meta_data.gateway.url`. `preloop agents
onboard` writes it, and it wins over everything below. The console never
writes that field, and since it also preserves whatever is already there, a
row onboarded by the CLI keeps its URL when someone later edits the model or
re-enables gateway routing.

When the row has no URL,
`preloop.services.model_runtime_resolver.default_model_gateway_url()` picks
one, highest precedence first:

| Source | Meaning |
| --- | --- |
| `PRELOOP_EXECUTION_GATEWAY_URL` | The endpoint reachable from a dedicated execution cluster |
| `PRELOOP_MODEL_GATEWAY_URL` | An explicit URL used when no dedicated execution gateway is configured |
| `PRELOOP_MODEL_GATEWAY_URL_K8S` | The in-cluster URL. The chart renders this on the API and worker pods |
| `PRELOOP_API_SERVICE_HTTP_ENDPOINT` under Kubernetes | The API Service, with the gateway Service substituted (below) |
| `http://host.docker.internal:8000/openai/v1` | The single-node fallback |

Both development and release Compose set `PRELOOP_MODEL_GATEWAY_URL` to
`http://host.docker.internal:8001/openai/v1` when it is unset or empty.
The gateway listens on port `8000` inside its container and publishes host
port `8001`. Host port `8000` belongs to the API.

If you change the published port or use another gateway, set
`PRELOOP_MODEL_GATEWAY_URL` in the Compose `.env` file to a URL reachable
from agent containers. Compose also forwards `PRELOOP_EXECUTION_GATEWAY_URL`,
which takes precedence when set.

## In a Kubernetes deployment: the gateway Service, not the API Service

The chart splits the image by role. API pods run
`PRELOOP_SERVICE_ROLE=api` and never mount `/openai/v1`; the gateway pods
run `PRELOOP_SERVICE_ROLE=gateway` and serve nothing else. So
`http://<release>-api:80/openai/v1` is a 404 by construction, and agent Jobs
pointed at it fail on their first model call.

The chart therefore sets `PRELOOP_MODEL_GATEWAY_URL_K8S` on the API
Deployment and on every worker pool, which are the pods that launch agent
Jobs. By default it renders `http://<release>-gateway:80/openai/v1`; a
deployment whose gateway lives elsewhere sets `gateway.inClusterUrl` in
values. As a backstop for pods that predate the env var, the resolver swaps a
trailing `-api` in the API Service host for `-gateway` before appending
`/openai/v1`. That swap is skipped only when `PRELOOP_SERVICE_ROLE` is
explicitly `all`, which means one process is serving both surfaces and the
API Service really does answer gateway routes.

To check a live deployment:

```sh
kubectl set env deploy/<release>-api --list | grep MODEL_GATEWAY
kubectl get svc <release>-gateway
```

## For a runner: the public URL

A self-hosted runner (`preloop runner`, and the ephemeral runner behind the
`run-flow` action) executes outside the cluster and cannot resolve any
in-cluster Service name. `preloop.agents.runner_launch` overrides the
resolved URL with `${PRELOOP_URL}/openai/v1`, expanded by the runner from the
control-plane origin it is already authenticated against, so the same model
row works in both places without a per-row URL.

The two paths in one line: agent Jobs get the in-cluster gateway Service,
runners get the public origin, and an explicit `meta_data.gateway.url`
overrides both.

## Model endpoints on localhost or a private network

The gateway refuses a model `api_endpoint` that points at the Preloop process
itself or at an internal network. On create, on update, and again before
every upstream call, it rejects:

- `localhost`, loopback (`127.0.0.0/8`, `::1`), and hostnames that resolve
  there;
- private ranges (`10.0.0.0/8`, `172.16.0.0/12`, `192.168.0.0/16`, IPv6
  ULA), including hostnames such as `host.docker.internal` that resolve to a
  private Docker address;
- link-local (`169.254.0.0/16`, which includes cloud metadata, and
  `fe80::/10`) and the unspecified address. These are refused even when
  allowlisted.

A self-hosted install whose model server is on the LAN, or on the same host
for a native single-host setup, opts that range back in with a
comma-separated list of CIDRs:

```bash
MODEL_ENDPOINT_ALLOWED_CIDRS=192.168.1.0/24
# native single-host setup with LM Studio on the same machine
MODEL_ENDPOINT_ALLOWED_CIDRS=127.0.0.0/8,::1/128
```

Preloop Cloud leaves it empty. Upgrading a self-hosted install whose saved
model uses a LAN or `host.docker.internal` endpoint requires setting this
variable; until then those calls return 400. A saved row that is refused can
still be renamed or disabled; replacing its endpoint, or allowlisting the
range, makes it callable again.

The hostname check is best-effort against DNS rebinding: the upstream client
resolves the name again and the connection is not pinned to the checked
address. A hostname that does not resolve is not refused, since there is
nothing to dial.

## Related

- [Expose Preloop with TLS](tls.md): proxy routes for `/openai/`, `/anthropic/` and `/gemini/`
- [Install the open-source stack](installation.md)
