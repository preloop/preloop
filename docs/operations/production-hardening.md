# Harden a production install

Editions: Preloop (open source), Preloop Enterprise. Preloop Cloud is hardened for you.

Use this checklist before you expose a self-hosted Preloop to users. Each item
links to a page with the details.

## Checklist

- [ ] **Serve over TLS.** Put Preloop behind HTTPS and set its public URL.
  See [Expose Preloop with TLS](tls.md).
- [ ] **Keep rate limiting on.** Review the default limits for your traffic.
  See [Configure request rate limiting](rate-limiting.md).
- [ ] **Turn on MFA.** Ask users, and admins first, to enrol an
  authenticator app. See [Run authenticator (MFA) sign-in](mfa.md).
- [ ] **Keep secrets out of values files.** With Helm, create a Kubernetes
  Secret yourself and set `existingSecret` to its name. The chart then does
  not create its own Secret. Some features have their own `existingSecret`
  (for example `slackOAuth.existingSecret`).
- [ ] **Opt out of telemetry if you need to.** Set
  `PRELOOP_DISABLE_TELEMETRY=true` on the server (in `.env` for
  `docker-compose.release.yaml`) and for the CLI.
- [ ] **Turn off query-string tokens for Agent Control.** Agent Control
  WebSockets accept `?token=` by default, and the token then shows up in
  access logs. Once all clients send `Authorization: Bearer`, set
  `AGENT_CONTROL_ALLOW_QUERY_TOKEN=false` (default `true`).
- [ ] **Review security headers.** With Helm, `securityHeaders.hsts` sends
  Strict-Transport-Security on HTTPS requests (on by default).
  `securityHeaders.csp.mode` defaults to `report-only`. Move it to `enforce`
  after you check the browser console for violations. See
  [Configure HSTS](tls.md#strict-transport-security-hsts).
- [ ] **Block internal addresses if people you do not know can sign up.** Set
  `OUTBOUND_BLOCK_PRIVATE_TARGETS=true` (Helm `outbound.blockPrivateTargets`),
  so members cannot point Preloop at services on your network. See
  [Keep Preloop away from internal addresses](outbound-addresses.md).
- [ ] **Rotate and scope database credentials.** See
  [Database credentials](database-credentials.md).
- [ ] **Pool database connections.** On Helm, put PgBouncer in front of
  PostgreSQL. See [Deploy PgBouncer](pgbouncer.md).
- [ ] **Firewall the published ports.** `docker-compose.release.yaml`
  publishes `8000` (API), `8001` (gateway) and `3000` (console) on all host
  interfaces. Allow only your reverse proxy to reach them, or bind them to
  `127.0.0.1`. PostgreSQL and NATS are not published.
- [ ] **Set up monitoring.** See [Monitor Preloop health](monitoring-and-health.md).

## Related

- [Install Preloop](installation.md)
- [Upgrade Preloop](upgrade.md)
- [Monitor Preloop health](monitoring-and-health.md)
