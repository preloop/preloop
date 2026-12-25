# Expose Preloop with TLS

Editions: Preloop (open source), Preloop Enterprise. Preloop Cloud handles TLS for you.

!!! tip "Let the installer do it"
    The simplest path is to re-run the installer with an `https://` public URL
    (`curl -fsSL https://preloop.ai/install/oss | PRELOOP_URL=https://preloop.example.com sh`).
    It sets up an nginx + certbot proxy with a Let's Encrypt certificate for
    you. See [Install the open-source stack](installation.md). Use this page only
    if you want to run your own reverse proxy (then set `PRELOOP_SKIP_TLS=1`).

The installer starts Preloop on local HTTP ports:

- Console: `http://localhost:3000`
- API: `http://localhost:8000`
- Model gateway: `http://localhost:8001`

For a public deployment, keep those services on local ports and terminate TLS in a
host reverse proxy. This keeps the Docker Compose stack simple while letting you
use standard web-server tooling for certificates, redirects, request limits, and
access logs.

The examples below assume a single public hostname:

```text
https://preloop.example.com
```

## Update the installer's TLS proxy

If the installer set up the TLS proxy for you, re-run the installer to replace the generated NGINX 1.27 proxy with
the pinned 1.30.7 image. HTTP/2 stays enabled. If you manage the proxy image
yourself, update it separately. Kubernetes installations also need a patched
ingress controller when that controller terminates HTTP/2. Updating the
console image alone leaves that external TLS endpoint on its existing build.

## Prerequisites

- A Linux host with ports `80` and `443` reachable from the internet.
- DNS `A` or `AAAA` records for your hostname pointing at the host.
- Docker Compose stack installed with `curl -fsSL https://preloop.ai/install/oss | sh`.
- Nginx and Certbot installed on the host.

On Ubuntu or Debian:

```bash
sudo apt-get update
sudo apt-get install -y nginx certbot python3-certbot-nginx
```

## Set Preloop's public URL

Set `PRELOOP_URL` to the public HTTPS origin in `~/.preloop-oss/.env`. The
Compose file passes it to the `api`, `gateway`, `scheduler`, and `worker`
services. Do not edit `docker-compose.yaml`: the installer replaces it on
every upgrade.

```bash
PRELOOP_URL=https://preloop.example.com
```

`PRELOOP_URL` is used for OAuth metadata, MCP resource URLs, webhook registration,
approval links, email links, Agent Control WebSocket URLs, and gateway metadata. Use
the public URL users and agents will actually open.

Apply the change:

```bash
cd ~/.preloop-oss
docker compose up -d
```

## Configure the nginx reverse proxy

Create `/etc/nginx/sites-available/preloop`:

```nginx
server {
    listen 80;
    server_name preloop.example.com;

    client_max_body_size 25m;

    location / {
        proxy_pass http://127.0.0.1:3000;
        proxy_http_version 1.1;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
    }

    location /api/ {
        proxy_pass http://127.0.0.1:8000;
        proxy_buffer_size 32k;
        proxy_buffers 4 32k;
        proxy_busy_buffers_size 64k;
        proxy_http_version 1.1;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
    }

    location /mcp {
        proxy_pass http://127.0.0.1:8000;
        proxy_http_version 1.1;
        proxy_buffering off;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
    }

    location /.well-known/ {
        proxy_pass http://127.0.0.1:8000;
        proxy_http_version 1.1;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
    }

    location /oauth/ {
        proxy_pass http://127.0.0.1:8000;
        proxy_http_version 1.1;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
    }

    location /approval/ {
        proxy_pass http://127.0.0.1:8000;
        proxy_http_version 1.1;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
    }

    location /openai/ {
        proxy_pass http://127.0.0.1:8001;
        proxy_http_version 1.1;
        proxy_buffering off;
        proxy_read_timeout 3600s;
        proxy_send_timeout 3600s;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
    }

    location /anthropic/ {
        proxy_pass http://127.0.0.1:8001;
        proxy_http_version 1.1;
        proxy_buffering off;
        proxy_read_timeout 3600s;
        proxy_send_timeout 3600s;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
    }

    location /gemini/ {
        proxy_pass http://127.0.0.1:8001;
        proxy_http_version 1.1;
        proxy_buffering off;
        proxy_read_timeout 3600s;
        proxy_send_timeout 3600s;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
    }
}
```

Enable and validate it:

```bash
sudo ln -s /etc/nginx/sites-available/preloop /etc/nginx/sites-enabled/preloop
sudo nginx -t
sudo systemctl reload nginx
```

## Issue a certificate

Use Certbot's Nginx integration:

```bash
sudo certbot --nginx -d preloop.example.com
```

Choose the redirect option when prompted so plain HTTP redirects to HTTPS.
Certbot installs a renewal timer automatically on most Linux distributions.

Check renewal status:

```bash
systemctl list-timers | grep certbot
sudo certbot renew --dry-run
```

## Verify the setup

From a different machine:

```bash
curl -fsSL https://preloop.example.com/api/v1/health
curl -fsSL https://preloop.example.com/api/v1/version
```

Then open:

```text
https://preloop.example.com
```

For CLI and agent onboarding, target the public origin:

```bash
PRELOOP_URL=https://preloop.example.com preloop login --headless
```

## Notes

- Keep Postgres and NATS unexposed. Only the reverse proxy needs public ports.
  The release Compose file publishes ports `3000`, `8000` and `8001` on all
  interfaces, so block them at the host firewall (or the cloud security group)
  and allow only `80` and `443` from the internet.
- Gateway routes can stream for a long time, so the example disables proxy
  buffering and raises read/send timeouts for `/openai/`, `/anthropic/`, and
  `/gemini/`.
- If you use separate hostnames for console, API, and gateway, update
  `PRELOOP_URL` and the proxy routes consistently so OAuth, MCP, approval links,
  Agent Control WebSocket URLs, and model gateway URLs point at reachable public URLs.

On a public TLS install, `/openai/`, `/anthropic/`, and `/gemini/` should go
from the edge proxy straight to the gateway. To split that hop from the
Preloop process itself, measure HTTP to port 8001 and HTTPS on the public
origin with the same script: [Gateway overhead](../guide/concepts/gateway-overhead.md).

## Configure Strict-Transport-Security (HSTS) {#strict-transport-security-hsts}

Preloop sends `Strict-Transport-Security` on responses to requests that arrived
over HTTPS: the request carries `X-Forwarded-Proto: https` (the reverse proxy
example above sets it), or the connection scheme itself is `https`. Plain HTTP
requests never get the header. The console nginx adds it for everything it
serves and proxies, and drops any copy from upstream so a response carries
exactly one. The API and model gateway add it themselves for traffic that
reaches them directly, unless the response already has one.

This is on by default. Installs that upgrade to this release and serve HTTPS
start sending a one-year policy.

| Env var (Compose: `console`, `api`, `gateway`) | Helm value | Default | Meaning |
|---|---|---|---|
| `HSTS_ENABLED` | `securityHeaders.hsts.enabled` | `true` | Master switch. `false` sends no header. |
| `HSTS_MAX_AGE` | `securityHeaders.hsts.maxAge` | `31536000` | Policy lifetime in seconds. |
| `HSTS_INCLUDE_SUBDOMAINS` | `securityHeaders.hsts.includeSubDomains` | `false` | Appends `; includeSubDomains`. |
| `HSTS_PRELOAD` | `securityHeaders.hsts.preload` | `false` | Appends `; preload`. |

With Docker Compose, set them in `.env` next to `docker-compose.yaml`; the
shipped Compose files forward them to the `console`, `api` and `gateway`
services. Helm passes `securityHeaders.hsts` to all three.

!!! warning
    A browser that has seen the header refuses plain HTTP for the host until
    `max-age` expires, and turning HSTS off later does not clear policies
    browsers already cached. For a first rollout on a host that may go back to
    HTTP, start with a short `HSTS_MAX_AGE` (for example `300`) and raise it
    once HTTPS is stable.

    `includeSubDomains` applies the policy to every subdomain of the host,
    including ones Preloop does not serve. Enable it only when all of them
    serve HTTPS. `preload` asks browsers to hard-code the policy and is
    difficult to undo; it requires `includeSubDomains` and a `max-age` of at
    least `31536000`. The API refuses to start and `helm template` fails when
    `preload` is set without both. Preloop never submits a domain to the
    preload list.

Check it:

```bash
curl -sI https://preloop.example.com/ | grep -i strict-transport-security
curl -sI https://preloop.example.com/api/v1/health | grep -i strict-transport-security
```

## Related

- [Install the open-source stack](installation.md)
- [Which gateway URL an agent calls](model-gateway-url.md)
- [Gateway overhead](../guide/concepts/gateway-overhead.md)
- [Quick Start: CLI onboarding](../guide/quickstart-cli.md)
- [What Preloop includes](../guide/functionality.md)
