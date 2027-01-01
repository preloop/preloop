# Preloop Helm Chart

This Helm chart deploys Preloop, an event-driven automation platform with built-in human-in-the-loop safety.

## Prerequisites

- Kubernetes 1.19+
- Helm 3.2.0+
- PV provisioner support in the underlying infrastructure (if persistence is enabled)
- PostgreSQL with PGVector extension (either deployed as part of this chart or externally)

## Installing the Chart

To install the chart with the release name `preloop`:

```bash
# Add the Preloop Helm repository (if available)
# helm repo add preloop https://charts.preloop.ai
# helm repo update

# Install the chart from local path. The JWT signing key is required: the
# chart refuses to install with an empty or placeholder value.
helm install preloop ./helm/preloop \
  --set environment.jwtSecret="$(openssl rand -hex 32)"
```

The command deploys Preloop on the Kubernetes cluster in the default configuration. The [Parameters](#parameters) section lists the parameters that can be configured during installation.

Installing on Azure Kubernetes Service? Start from one of the tier overlays
(`values-aks-small.yaml`, `values-aks-medium.yaml`, `values-aks-large.yaml`)
and read [Reference sizing for Helm on AKS](../../docs/operations/sizing-aks.md)
for node pools, Azure Database for PostgreSQL with pgvector, NATS storage
and what to monitor.

Alternatively, keep the key out of Helm values entirely by creating a
Kubernetes Secret and pointing `existingSecret` at it; see
[Application secrets](#application-secrets).

## Private cluster

This section is the Kubernetes install path for a cluster with no public
LoadBalancer and with model traffic leaving Preloop only to endpoints you
already operate. **Docker Compose** (the OSS installer) and **this Helm
chart** are the supported install surfaces. This repository does not ship
Terraform modules.

A copy-paste overlay lives in [`values-private-cluster.yaml`](values-private-cluster.yaml).
Install with:

```bash
# Create secrets first (examples below). Then:
helm install preloop ./helm/preloop -f ./helm/preloop/values-private-cluster.yaml
```

OTLP export is off by default (`otlp.enabled: false`). See
[OTLP parameters](#otlp-parameters) and `docs/guide/observability-otlp.md`.

### Checklist

1. **Service**: keep `service.type: ClusterIP`. Do not require a public
   LoadBalancer. Reach the console and gateway through Ingress (or a mesh).
2. **Images**: override `image.repository` / `console.repository` to your
   registry and set `imagePullSecrets`.
3. **TLS**: terminate TLS on Ingress (or the mesh). The chart renders a
   console Ingress and a gateway Ingress (`/openai`, `/anthropic`, `/gemini`).
4. **Postgres**: use an existing server (`database.external: true`) and put
   `DATABASE_URL` in a Secret (`database.urlFromSecret`). In-cluster
   CloudNativePG (`database.enabled: true`, `database.external: false`) is
   for development.
5. **NATS**: in-cluster (`nats.enabled: true`) or an existing server
   (`nats.enabled: false` and `nats.url`). This chart does not deploy Redis.
6. **App secrets**: `SECRET_KEY` (jwt-secret) via `existingSecret` or a
   Secret the chart creates from values you pass at install time. Do not
   commit real keys to git. Create the first admin user in the console; do
   not put bootstrap passwords in values files.
7. **Private CA**: mount the CA with `extraVolumes` / `extraVolumeMounts`
   and set `SSL_CERT_FILE` and `REQUESTS_CA_BUNDLE` in `extraEnv`.
8. **Egress** still required: your container registry, DNS, and (optional)
   public provider APIs if a model is not pointed at an internal upstream.
   An OTLP collector is optional and is not configured by this chart yet.

### ClusterIP and ingress

```yaml
service:
  type: ClusterIP
  port: 8000

ingress:
  enabled: true
  className: nginx
  annotations:
    cert-manager.io/cluster-issuer: private-ca-issuer
  hosts:
    - host: preloop.internal
      paths:
        - path: /
          pathType: Prefix
  tls:
    - secretName: preloop-tls
      hosts:
        - preloop.internal
```

TLS can also terminate at a service mesh. In that case leave `ingress.tls`
empty and configure the mesh separately; pods still listen on ClusterIP.

### Private registry

```bash
kubectl create secret docker-registry registry-pull \
  --docker-server=registry.internal \
  --docker-username=acme \
  --docker-password='<token>'
```

```yaml
image:
  repository: registry.internal/acme/preloop
  tag: "1.0.0"
  pullPolicy: IfNotPresent
console:
  repository: registry.internal/acme/console
  tag: "1.0.0"
imagePullSecrets:
  - name: registry-pull
```

### Existing Postgres

Prefer a Secret for the connection string (including `sslmode=verify-full`
and a password). The URL never belongs in git.

```bash
kubectl create secret generic preloop-db \
  --from-literal=database-url='postgresql://preloop:<password>@postgres.internal:5432/preloop?sslmode=verify-full'
```

```yaml
database:
  enabled: true
  external: true
  urlFromSecret:
    name: preloop-db
    key: database-url
  externalDatabase:
    host: postgres.internal
    port: 5432
    database: preloop
    sslMode: verify-full
```

`sslMode` is appended only when `urlFromSecret.name` is empty and the chart
builds `DATABASE_URL` from `externalDatabase.*`. For development, keep
`database.external: false` to deploy in-cluster CloudNativePG.

### Credentials in pod specs

The chart does not render `DATABASE_URL` or `SMTP_PASSWORD` as literal
environment values. Both are read with a `secretKeyRef`, either from an
operator Secret (`database.urlFromSecret`, `config.smtp.passwordSecret`) or
from the Secret the chart builds from values (`<release>-credentials`).
Deployments carry a `checksum/credentials` annotation, so a credential
change made through chart values still rolls the pods. The annotation
hashes only the chart-managed Secret. Operator-managed Secrets
(`database.urlFromSecret`, `config.smtp.passwordSecret`) are not hashed:
after rotating one of those, restart the deployments yourself
(`kubectl rollout restart deployment -l app.kubernetes.io/instance=<release>`).

Rotating an already-exposed credential, moving the application off the
Postgres superuser, and turning `database.cnpg.enableSuperuserAccess` off
are covered in `docs/operations/database-credentials.md`.

### Application secrets

```bash
kubectl create secret generic preloop-app \
  --from-literal=jwt-secret="$(python -c 'import secrets; print(secrets.token_urlsafe(32))')"
```

```yaml
existingSecret: preloop-app
environment:
  jwtSecret: ""
```

When `existingSecret` is set, the chart does not create a Secret. The named
Secret must contain `jwt-secret` (mapped to `SECRET_KEY`). Enable optional
features only if that Secret also has the matching keys (`encryption-key`,
`openai-api-key`, and so on).

AI model API keys are **not** Helm values. Store them as Preloop AI-model
secrets in the console (or the API) after install.

### Private CA for upstream TLS

Mount your CA and point Python TLS env vars at it. Completions and model
discovery then trust that bundle **for OpenAI-compatible (custom
`api_base`) upstreams**. Public OpenAI, Anthropic, OpenRouter, and
other cloud providers keep the default trust store (certifi / system
roots). An `openai-compatible` or `custom` model whose endpoint is
`https://openrouter.ai/api/v1` is treated as OpenRouter, not as a custom
upstream. httpx treats a `verify` path as the sole CA bundle, so a file
that contains only your internal CA would break those public APIs if it
were applied globally.

If a custom upstream and a public provider must share one file, the
bundle has to include public roots as well as your CA. Prefer keeping
the private CA for the custom endpoint only.

`PRELOOP_SSL_VERIFY=false` is the same scope: it skips verification on
custom OpenAI-compatible upstreams only, not on public clouds. Prefer a
mounted CA.

```bash
kubectl create secret generic private-ca --from-file=ca.crt=./acme-ca.crt
```

```yaml
extraVolumes:
  - name: private-ca
    secret:
      secretName: private-ca
extraVolumeMounts:
  - name: private-ca
    mountPath: /etc/ssl/private-ca
    readOnly: true
extraEnv:
  - name: SSL_CERT_FILE
    value: /etc/ssl/private-ca/ca.crt
  - name: REQUESTS_CA_BUNDLE
    value: /etc/ssl/private-ca/ca.crt
  - name: CURL_CA_BUNDLE
    value: /etc/ssl/private-ca/ca.crt
```

Those env vars are applied to API, gateway, workers, and jobs. They
change TLS only for OpenAI-compatible upstreams (and discovery against
those endpoints). As a last resort, `PRELOOP_SSL_VERIFY=false` skips
TLS verification on those custom upstreams; prefer a mounted CA.

### OpenAI-compatible upstream

Agents still authenticate to Preloop. They call Preloop `/openai/v1`
(and `/anthropic`, `/gemini`). Preloop then calls **your** OpenAI-compatible
endpoint as the model provider. There is no bypass-the-gateway mode.

In the console, open **AI models** and create a model:

1. Provider: **OpenAI-compatible**.
2. Endpoint (api base): `https://gateway.internal/v1`.
3. Model identifier: the id your upstream lists (for example `llama-3`).
4. API key: stored as a Preloop AI-model secret, not in Helm values.

A test completion through Preloop:

```bash
curl -sS https://preloop.internal/openai/v1/chat/completions \
  -H "Authorization: Bearer <preloop-api-key>" \
  -H "Content-Type: application/json" \
  -d '{"model":"llama-3","messages":[{"role":"user","content":"ping"}]}'
```

Preloop resolves that alias to the model record whose `api_endpoint` is
`https://gateway.internal/v1` and sends the provider request there.

### Resources (small production)

Chart defaults are sized for a small production instance. Raise them under
load with `--set` or a values overlay. For node pool and database sizing
derived from these values, see
[Reference sizing for Helm on AKS](../../docs/operations/sizing-aks.md).

| Component | Default request | Default limit |
|-----------|-----------------|---------------|
| API | `50m` CPU / `512Mi` | `2` CPU / `2Gi` |
| Gateway | `100m` CPU / `768Mi` | `1` CPU / `2Gi` |
| Worker | `50m` CPU / `512Mi` | `2` CPU / `2Gi` |
| Console | `50m` CPU / `64Mi` | `200m` CPU / `256Mi` |

```bash
helm upgrade preloop ./helm/preloop \
  --set api.resources.requests.cpu=500m \
  --set api.resources.limits.memory=4Gi \
  --set gateway.resources.requests.memory=512Mi
```

Agents launched as Jobs call the gateway Service directly. The chart renders
`PRELOOP_MODEL_GATEWAY_URL_K8S` on the API and worker pods as
`http://<release>-gateway:80/openai/v1`; the API Service is not usable for
that traffic because API pods run `PRELOOP_SERVICE_ROLE=api` and do not serve
`/openai/v1`. Point `gateway.inClusterUrl` elsewhere if your gateway is not
the one this chart deploys. See
[docs/operations/model-gateway-url.md](../../docs/operations/model-gateway-url.md).

Gateway HPA is on by default (`gateway.autoscaling`, min 2 / max 5). Memory
target is 90% of an honest 768Mi request: idle RSS on hosted clusters is
~650Mi, so a 256Mi request pinned HPA at maxReplicas even with idle CPU.
API HPA is off until you set `autoscaling.enabled: true`.

Flow-execution workers babysit hosted agent Jobs. One process may run
`flowExecution.maxInflight` monitors at once (default 10) and uses
`flowExecution.databasePool` so those short-lived sessions are not squeezed
through the generic worker 2+4 pool. `flowExecution.maxRunningPerAccount`
(default 5) is the instance-wide fairness cap injected as
`FLOW_EXECUTION_MAX_RUNNING_PER_ACCOUNT` on that same worker. It bounds
hosted compute only: an execution assigned to one of the account's private
runners is bounded by that runner's own concurrency.

The dedicated flow pool rolls one replacement at a time with zero unavailable
replicas. Its readiness file appears after JetStream subscription. SIGTERM
stops admission and hands active monitors to peers at their next poll wait.
The agent continues running. `flowExecution.drainSeconds` (default 180) gives
launch and finalization time to finish independently of flow timeouts.
Outside Helm, set `FLOW_EXECUTION_DRAIN_SECONDS` explicitly. Its default
of zero cancels handlers immediately.
Allow capacity for terminating pods and database connections alongside the
new pool. Kubernetes termination grace reserves at least another 90 seconds
to release and redispatch remaining claims. A forced delete or node loss bypasses this drain.

Upgrade the first time with the old pool idle and new dispatch paused. Apply
only backward-compatible migrations during rolling upgrades. Wait for old
controllers to exit before removing columns or retiring runtime credentials.

The stale-claim reaper (`flowExecution.reclaimIntervalSeconds`, default 5)
runs on one replica per interval: the pass is held under a database lease,
so replica count no longer multiplies the number of re-dispatches. An
execution nobody claims is republished on a doubling delay up to
`flowExecution.redispatchBackoffMaxSeconds` (default 900), and a pass that
finds flow tasks already queued undelivered publishes nothing. Each pass
logs one summary line with its counts.

## Request rate limiting

Use `extraEnv` to configure the shared request limiter. This is the supported
Helm interface: it uses the same environment settings as native deployments,
keeps defaults in the backend, and accepts new rules without chart changes.
PostgreSQL is the default store, so API replicas share each identity's budget.

```yaml
extraEnv:
  - name: RATE_LIMIT_BACKEND
    value: "postgres"
  - name: RATE_LIMIT_ENABLED
    value: "true"
  - name: RATE_LIMIT_AUTH_LOGIN_IP
    value: "10/60"
```

The example preserves the login rule's default. Merge these entries into any
existing `extraEnv` list because Helm replaces lists when applying overlays.
See [request rate limiting](../../docs/operations/rate-limiting.md) for all
rules, defaults, legacy setting names, trusted proxies, and fallback behavior.

## Uninstalling the Chart

To uninstall/delete the `preloop` deployment:

```bash
helm uninstall preloop
```

## Parameters

### Common parameters

| Name                | Description                                                                                         | Value           |
|---------------------|-----------------------------------------------------------------------------------------------------|-----------------|
| `replicaCount`      | Number of replicas                                                                                 | `1`             |
| `image.repository`  | Preloop image repository                                                                        | `ghcr.io/preloop/preloop` |
| `image.tag`         | Preloop image tag. `latest` is the latest stable release, not main.                            | `latest`        |
| `image.pullPolicy`  | Preloop image pull policy                                                                       | `Always`  |
| `imagePullSecrets`  | Secret names for pulling images                                                                    | `[]`            |
| `existingSecret`    | Existing Secret name for `jwt-secret` (chart skips creating its Secret)                            | `""`            |
| `extraEnv`          | Extra env vars on API, gateway, workers, and jobs                                                  | `[]`            |
| `extraEnvFrom`      | Extra envFrom entries on those pods                                                                | `[]`            |
| `extraVolumes`      | Extra volumes (for example a private CA Secret)                                                    | `[]`            |
| `extraVolumeMounts` | Extra volume mounts on those pods                                                                  | `[]`            |
| `nameOverride`      | String to partially override the name template                                                     | `""`            |
| `fullnameOverride`  | String to fully override the name template                                                         | `""`            |

### Service parameters

| Name                       | Description                                              | Value       |
|----------------------------|----------------------------------------------------------|-------------|
| `service.type`             | Service type                                             | `ClusterIP` |
| `service.port`             | Service port                                             | `8000`      |

### Ingress parameters

| Name                       | Description                                              | Value       |
|----------------------------|----------------------------------------------------------|-------------|
| `ingress.enabled`          | Enable ingress record generation                         | `false`     |
| `ingress.className`        | IngressClass that will be used                           | `""`        |
| `ingress.annotations`      | Annotations for the ingress record                        | `{}`        |
| `ingress.hosts`            | Hosts configuration for the ingress record               | See values.yaml |
| `ingress.tls`              | TLS configuration for the ingress record                 | `[]`        |

### Database parameters

| Name                               | Description                                           | Value       |
|------------------------------------|-------------------------------------------------------|-------------|
| `database.enabled`                 | Deploy PostgreSQL instance                            | `true`      |
| `database.external`                | Use external PostgreSQL instance                      | `false`     |
| `database.pgbouncer.enabled`       | Deploy a CNPG PgBouncer Pooler (not used by the app; see docs/operations/pgbouncer.md) | `false` |
| `database.pgbouncer.instances`     | PgBouncer pods                                        | `2`         |
| `database.pgbouncer.poolMode`      | `transaction` or `session`                            | `transaction` |
| `database.pgbouncer.parameters`    | PgBouncer parameters (`default_pool_size`, `max_client_conn`, ...) | `{default_pool_size: "20", max_client_conn: "400"}` |
| `database.externalDatabase.host`   | External PostgreSQL host                             | `""`        |
| `database.externalDatabase.port`   | External PostgreSQL port                             | `5432`      |
| `database.externalDatabase.user`   | External PostgreSQL user                             | `""`        |
| `database.externalDatabase.password` | External PostgreSQL password                       | `""`        |
| `database.externalDatabase.database` | External PostgreSQL database                       | `""`        |
| `database.externalDatabase.sslMode`  | Optional libpq sslmode on a chart-built URL        | `""`        |
| `database.urlFromSecret.name`        | Secret containing DATABASE_URL                     | `""`        |
| `database.urlFromSecret.key`         | Key inside that Secret                             | `database-url` |
| `database.cnpg.enableSuperuserAccess` | Keep the postgres superuser password enabled     | `true`      |
| `database.cnpg.storage.resizeInUseVolumes` | Let CloudNativePG grow an in-use volume when `storage.size` increases | `true` |
| `database.postgresql.auth.username` | PostgreSQL username                                 | `postgres`  |
| `database.postgresql.auth.password` | PostgreSQL password                                 | `postgres`  |
| `database.postgresql.auth.database` | PostgreSQL database                                 | `preloop` |
| `database.postgresql.service.port`  | PostgreSQL service port                             | `5432`      |
| `database.postgresql.persistence.enabled` | Enable PostgreSQL persistence                | `true`      |
| `database.postgresql.persistence.size`   | PostgreSQL persistence size                    | `1Gi`       |
| `database.postgresql.pgvector.enabled`   | Enable PGVector extension                      | `true`      |
| `database.cnpg.resilience.enabled`       | Enable database resilience settings (timeouts) | `false`     |
| `database.cnpg.resilience.statement_timeout` | Kill queries running longer than this (ms) | `300000`    |
| `database.cnpg.resilience.idle_in_transaction_session_timeout` | Kill idle transactions (ms) | `300000` |
| `database.cnpg.resilience.lock_timeout`  | Maximum time to wait for a lock (ms)           | `60000`     |
| `database.cnpg.logging.enabled`          | Enable slow query logging                      | `false`     |
| `database.cnpg.logging.log_min_duration_statement` | Log queries slower than this (ms) | `1000`      |
| `database.cnpg.queryAnalysis.enabled`    | Enable pg_stat_statements and auto_explain     | `false`     |
| `database.cnpg.queryAnalysis.autoExplainMinDuration` | Log EXPLAIN for queries slower than (ms) | `1000` |

### Schema migration parameters

The `pre-upgrade` hook runs against the pods that are still serving. See
[Schema migrations run against live pods](#schema-migrations-run-against-live-pods).

| Name                               | Description                                           | Value       |
|------------------------------------|-------------------------------------------------------|-------------|
| `migrationJob.lockTimeout`         | Per-session lock_timeout for the migration connection | `5s`        |
| `migrationJob.concurrentLockTimeoutSeconds` | Lock wait for explicit concurrent-index blocks only | `60` |
| `migrationJob.concurrentStatementTimeoutSeconds` | Whole-statement limit for concurrent-index blocks | `120` |
| `migrationJob.maxAttempts`         | Attempts at `upgrade head` before the Job fails       | `20`        |
| `migrationJob.retryMinSeconds`     | Lower bound of the jittered backoff between attempts  | `3`         |
| `migrationJob.retryMaxSeconds`     | Upper bound of the jittered backoff between attempts  | `15`        |
| `migrationJob.backoffLimit`        | Pod-level Job retries (for a crashed container)       | `2`         |

### Environment parameters

| Name                           | Description                                           | Value       |
|--------------------------------|-------------------------------------------------------|-------------|
| `environment.host`             | Server host                                           | `0.0.0.0`   |
| `environment.port`             | Server port                                           | `8000`      |
| `environment.debug`            | Enable debug mode                                     | `false`     |
| `api.registrationAltcha.enabled` | Require [local proof of work](#registration-proof-of-work) for public password registration | `false` |
| `environment.jwtSecret`        | JWT signing key. Required unless `existingSecret` is set; empty and placeholder values refuse to install | `""` (fails closed) |
| `environment.jwtAlgorithm`     | JWT algorithm                                         | `HS256`     |
| `environment.jwtExpireMinutes` | JWT expiration time in minutes                        | `60`        |
| `environment.requireEmailVerification` | Require a verified email before a password user may sign in (`REQUIRE_EMAIL_VERIFICATION`) | `false` |
| `environment.logLevel`         | Log level                                             | `INFO`      |
| `environment.logFormat`        | Log format                                            | `json`      |
| `environment.skipExecutionRecovery` | Skip recovering orphaned executions on startup  | `false`     |
| `environment.hosted`           | Set only on the hosted service. Rendered as `PRELOOP_HOSTED=1` on every workload that runs the backend (API, gateway, workers, scheduler, monitor, chat worker, jobs) | `false` |
| `environment.hostedMeterObserveOnly` | Hosted service only. The meter of built-in models records and refuses nothing (`PRELOOP_HOSTED_METER_OBSERVE_ONLY`) | `false` |
| `environment.hostedMeterRefusalsStart` | Hosted service only, read while observe-only is on: the UTC date (`YYYY-MM-DD`) from which the meter refuses again without another deploy (`PRELOOP_HOSTED_METER_REFUSALS_START`) | `""` |
| `environment.prepaidCreditsEnabled` | Hosted service only. Credit for built-in models can be bought and is drawn on (`BILLING_PREPAID_CREDITS_ENABLED`), on the same workloads as `environment.hosted` | `false` |
| `gateway.inClusterUrl`         | In-cluster gateway URL for agents and workers (`PRELOOP_MODEL_GATEWAY_URL_K8S`). Empty means the gateway Service this chart deploys | `""` |
| `gateway.databaseUrlSecret`    | Optional Secret for the gateway `DATABASE_URL` (`database-url` key). Empty keeps `database.urlFromSecret`. Migration and init jobs stay on the owner Secret | `""` |

### OTLP parameters

Optional OpenTelemetry OTLP export for gateway completions and MCP tool calls.
Disabled by default. The same values are injected into the API and gateway
deployments. See `docs/guide/observability-otlp.md`.

| Name | Description | Value |
|------|-------------|-------|
| `otlp.enabled` | Enable OTLP export | `false` |
| `otlp.endpoint` | OTLP endpoint URL | `""` |
| `otlp.protocol` | `http/protobuf` or `grpc` | `http/protobuf` |
| `otlp.headers` | Header string `key=value,key2=value2` stored on the chart Secret | `""` |
| `otlp.headersSecret.name` | Existing Secret name for ingest headers (wins over `otlp.headers`) | `""` |
| `otlp.headersSecret.key` | Key inside that Secret | `otlp-headers` |
| `otlp.resource.serviceName` | Resource `service.name` | `preloop` |
| `otlp.resource.serviceNamespace` | Resource `service.namespace` | `""` |
| `otlp.resource.deploymentEnvironment` | Resource `deployment.environment` | `""` |
| `otlp.samplerRatio` | Parent-based TraceIdRatioBased sampler ratio in `[0, 1]` | `1.0` |

### Governance review parameters

Each value renders its environment variable on the API, worker and scheduler
deployments only when set. See `https://docs.preloop.ai/guide/governance-review/`.

| Name | Description | Value |
| ---- | ----------- | ----- |
| `mcpCode.runtime` | `PRELOOP_CODE_RUNTIME` for the API, scheduler and workers. Use `local` for the embedded Linux sandbox, `"off"` to disable, or `docker` with a separately provisioned host. Tool allowlists and policy use `extraEnv` or `extraEnvFrom`. | `local` |
| `governanceReview.enabled` | `GOVERNANCE_REVIEW_ENABLED`: schedule the hourly digest sweep and the Monday review. Unset keeps the application default, `true` | `null` |
| `governanceReview.modelAnalysisEnabled` | `GOVERNANCE_REVIEW_MODEL_ANALYSIS_ENABLED`: global model-analysis default; account overrides take precedence. Unset keeps `false` for 1.0.0, with model analysis planned to return in 1.1.0 | `null` |
| `governanceReview.analysisModel` | `PRELOOP_GOVERNANCE_ANALYSIS_MODEL`: gateway alias of the self-hosted analysis model | `""` |

### Single sign-on parameters

Rendered on the API deployment. `sso.enabled` and `sso.publicUrl` are read
only by the Preloop Cloud and Preloop Enterprise images. Connections, verified domains, enforcement and SAML SP signing keys
are per account (console or API). Setup guides: `https://docs.preloop.ai/guide/sso/`.

| Name | Description | Value |
| ---- | ----------- | ----- |
| `sso.enabled` | `ENTERPRISE_SSO_ENABLED`: mount the SSO sign-in and administration routes. `false` renders the variable as `false` | `false` |
| `sso.publicUrl` | `SSO_PUBLIC_URL`: https origin for the OIDC redirect URI, SAML SP entity id and ACS; empty uses `environment.preloopUrl`. No path or userinfo | `""` |
| `sso.allowPrivateIssuers` | `GATEWAY_IDP_ALLOW_PRIVATE_ISSUERS`: accept private-address issuer and metadata URLs when saving a connection. Core setting shared with gateway identity providers, which it also relaxes. Single-tenant installs only | `false` |
| `trackers.blockPrivateTargets` | `TRACKER_BLOCK_PRIVATE_TARGETS`: refuse tracker URLs in connection tests and registration that are cluster-internal names or resolve to loopback, private, unique-local or reserved addresses. Link-local and metadata addresses are refused either way. Turn on for multi-tenant instances | `false` |

### Outbound address parameters

Rendered on every backend workload. They cover the addresses that account
members choose. Guide: `https://docs.preloop.ai/operations/outbound-addresses/`.

| Name | Description | Value |
| ---- | ----------- | ----- |
| `outbound.blockPrivateTargets` | `OUTBOUND_BLOCK_PRIVATE_TARGETS`: refuse loopback, private, link-local, reserved and cluster-internal addresses when the backend connects. Set `true` on any instance that lets people you do not know sign up | `false` |
| `outbound.allowedCidrs` | `OUTBOUND_ALLOWED_CIDRS`: comma-separated networks that stay reachable. Link-local and metadata addresses are refused even inside them | `""` |

### Resource management parameters

Resources are configured per-component to allow fine-grained control:

| Name                              | Description                        | Default Value |
|-----------------------------------|------------------------------------|---------------|
| `api.resources.requests.cpu`      | API server CPU request             | `200m`        |
| `api.resources.requests.memory`   | API server memory request          | `256Mi`       |
| `api.resources.limits.cpu`        | API server CPU limit               | `1`           |
| `api.resources.limits.memory`     | API server memory limit            | `1Gi`         |
| `console.previousImage` | Image of the console release being replaced; keeps its hashed files available to tabs opened before the upgrade | `""` |
| `console.resources.requests.cpu` | Frontend (nginx) CPU request       | `50m`         |
| `console.resources.requests.memory` | Frontend memory request         | `64Mi`        |
| `console.resources.limits.cpu`   | Frontend CPU limit                 | `200m`        |
| `console.resources.limits.memory` | Frontend memory limit             | `256Mi`       |
| `worker.resources.requests.cpu`   | Worker CPU request                 | `200m`        |
| `worker.resources.requests.memory` | Worker memory request             | `256Mi`       |
| `worker.resources.limits.cpu`     | Worker CPU limit                   | `1`           |
| `worker.resources.limits.memory`  | Worker memory limit                | `1Gi`         |
| `scheduler.resources.requests.cpu` | Scheduler CPU request             | `100m`        |
| `scheduler.resources.requests.memory` | Scheduler memory request       | `128Mi`       |
| `scheduler.resources.limits.cpu`  | Scheduler CPU limit                | `500m`        |
| `scheduler.resources.limits.memory` | Scheduler memory limit           | `512Mi`       |
| `monitor.resources.requests.cpu`  | Monitor CPU request                | `100m`        |
| `monitor.resources.requests.memory` | Monitor memory request           | `128Mi`       |
| `monitor.resources.limits.cpu`    | Monitor CPU limit                  | `500m`        |
| `monitor.resources.limits.memory` | Monitor memory limit               | `512Mi`       |

**Example: Override API resources**

```bash
helm install preloop ./helm/preloop \
  --set api.resources.requests.cpu=500m \
  --set api.resources.limits.memory=2Gi
```

### Other parameters

| Name                           | Description                                           | Value       |
|--------------------------------|-------------------------------------------------------|-------------|
| `serviceAccount.create`        | Create a service account                              | `true`      |
| `serviceAccount.annotations`   | Annotations for the service account                   | `{}`        |
| `serviceAccount.name`          | The name of the service account                       | `""`        |
| `podAnnotations`               | Annotations for pods                                  | `{}`        |
| `podLabels`                    | Extra labels on the api, gateway, frontend, chat-worker, and spacesync-* deployments (not health-monitor or Jobs). For Azure OpenAI with Microsoft Entra ID on AKS workload identity, set `azure.workload.identity/use: "true"` and annotate the service account with `azure.workload.identity/client-id` | `{}`        |
| `podSecurityContext`           | Pod security context                                  | `{}`        |
| `securityContext`              | Container security context                            | `{}`        |
| `nodeSelector`                 | Node selector                                         | `{}`        |
| `tolerations`                  | Tolerations                                           | `[]`        |
| `affinity`                     | Affinity settings                                     | `{}`        |
| `autoscaling.enabled`          | Enable autoscaling                                    | `false`     |
| `autoscaling.minReplicas`      | Minimum number of replicas                            | `1`         |
| `autoscaling.maxReplicas`      | Maximum number of replicas                            | `5`         |
| `autoscaling.targetCPUUtilizationPercentage` | Target CPU utilization percentage      | `80`        |

### Hosted agent images

| Name                | Description                                                                                                      | Value |
|---------------------|------------------------------------------------------------------------------------------------------------------|-------|
| `agents.codexImage` | `CODEX_IMAGE` on the API and worker pods. Empty uses the digest pinned in the application. A tag logs one warning at startup. | `""`  |

### Agent runtime placement parameters

| Name                                                        | Description                                                       | Value           |
|-------------------------------------------------------------|-------------------------------------------------------------------|-----------------|
| `agentExecution.runtimeClassName`                            | RuntimeClass for agent pods (Kata Containers, gVisor, Firecracker); empty uses the node default | `""`            |
| `agentExecution.nodeSelector`                                | Node selector applied to agent pods only                          | `{}`            |
| `agentExecution.tolerations`                                 | Tolerations applied to agent pods only                            | `[]`            |

### Agent isolation parameters

| Name                                                        | Description                                                       | Value           |
|-------------------------------------------------------------|-------------------------------------------------------------------|-----------------|
| `agentExecution.networkPolicy.enabled`                        | Isolate pods labelled `app=agent-execution`                       | `true`          |
| `agentExecution.networkPolicy.dns.namespaceSelectorLabels`    | Namespace holding the DNS pods                                    | `{kubernetes.io/metadata.name: kube-system}` |
| `agentExecution.networkPolicy.dns.podSelectorLabels`          | DNS pods; `{}` allows the whole namespace                         | `{k8s-app: kube-dns}` |
| `agentExecution.networkPolicy.dns.ports`                      | DNS ports (UDP and TCP)                                           | `[53]`          |
| `agentExecution.networkPolicy.allowPreloopAPI`                | Allow egress to the API and gateway (MCP, model calls)            | `true`          |
| `agentExecution.networkPolicy.allowExternalLLMAPIs`           | Allow egress to the internet outside the cluster CIDRs            | `true`          |
| `agentExecution.networkPolicy.clusterCidrs`                   | Pod and service CIDRs carved out of the internet rule. Empty falls back to `excludeCIDRs`, then to RFC1918 plus `169.254.169.254/32` | `[]` |
| `agentExecution.networkPolicy.controlPlanePorts`              | Ports an agent may open towards API and gateway pods              | `[80, 8000]`    |
| `agentExecution.networkPolicy.internetPorts`                  | Restrict internet egress to these ports (empty means all)         | `[]`            |
| `agentExecution.networkPolicy.extraEgress`                    | Extra egress rules, appended verbatim                             | `[]`            |
| `agentExecution.networkPolicy.nodeCidrs`                      | Node CIDRs re-admitted on ingress for kubelet probes; empty denies all ingress | `[]` |
| `agentExecution.networkPolicy.cilium.enabled`                 | Render a CiliumNetworkPolicy instead of the plain NetworkPolicy   | `false`         |
| `agentExecution.networkPolicy.cilium.internetEntities`        | Cilium entities the internet rule allows                          | `[world, host]` |
| `agentExecution.networkPolicy.cilium.allowHostIngress`        | Admit the host entity (kubelet probes) on ingress                 | `true`          |
| `agentExecution.networkPolicy.cilium.egressDenyCidrs`         | Addresses denied on egress although Cilium classes them as world  | `[169.254.169.254/32]` |
| `agentExecution.networkPolicy.cilium.extraEgress`             | Extra CiliumNetworkPolicy egress rules, appended verbatim         | `[]`            |
| `agentExecution.networkPolicy.controlPlaneIngress.enabled`    | Also restrict agent ingress on the API and gateway pods           | `false`         |
| `agentExecution.networkPolicy.controlPlaneIngress.podCidrs`   | Cluster pod CIDRs, required when the policy above is enabled      | `[]`            |

`excludeCIDRs` and `additionalEgressRules` are the previous names of
`clusterCidrs` and `extraEgress`. They are read whenever the new keys are
empty, and the new keys ship empty, so a release that customised
`excludeCIDRs` keeps that list across the upgrade unchanged. `helm install`
and `helm upgrade` print a notice while the deprecated key is the one in
use. Both keys will be removed in a future version.

#### Cilium

Cilium does not match a plain NetworkPolicy `ipBlock` against node
addresses ("By default, ipBlock rules in NetworkPolicy do not match
intra-cluster IPs (such as Pod or Node IPs)", Cilium docs, Kubernetes
NetworkPolicy compatibility). A public address that resolves back into
the cluster, which is what an ingress in front of this chart looks like
from inside it, lands on a node and is dropped by the internet rule. On a
default install that means agent pods cannot reach the deployment's own
public URL. Set:

```yaml
agentExecution:
  networkPolicy:
    cilium:
      enabled: true
```

and the chart renders a `CiliumNetworkPolicy` with the same allow list:
DNS, the API and gateway pods, and `toEntities: [world, host]` in place of
the CIDR carve-out. `world` is everything outside the cluster, so the
database, NATS and other pods are never part of it; the cloud metadata
address, which is `world` to Cilium, is denied by name. Add `remote-node`
to `cilium.internetEntities` when the public address can land on a node
other than the one the pod runs on. `cilium.extraEgress` takes
CiliumNetworkPolicy egress rules; the plain `extraEgress` list is not
translated. Label keys inside `toEndpoints` should carry the `k8s:` source
prefix, as the chart's own selectors do; Cilium reads a bare key there as
`any:`.

Leave `controlPlaneIngress` off on Cilium: it relies on the same `ipBlock`
to re-admit node-sourced traffic to the API and gateway.

See `docs/security/agent-isolation.md` for what an agent pod can reach with
and without these policies.

### Observability

This Helm chart includes several features to enhance the observability of the Preloop application. These features are disabled by default and can be enabled and configured through the `values.yaml` file.

#### Performance Profiling

Performance profiling is provided by `pyinstrument`. When enabled, it profiles all API requests and saves the reports to a persistent volume.

To enable profiling, set the following values in your `values.yaml` file:

```yaml
profiling:
  enabled: true
  storage:
    pvc:
      create: true
      size: 1Gi
```

#### Error Tracking with Sentry

Error tracking is provided by the Sentry SDK. When enabled, it captures and reports all unhandled exceptions to your Sentry project.

To enable Sentry, set the following values in your `values.yaml` file:

```yaml
sentry:
  enabled: true
  dsn: "YOUR_SENTRY_DSN"
```

#### OTLP export

Gateway completions and MCP tool calls can be exported as OpenTelemetry
traces (OTLP). Disabled by default. Copy-paste collector, Langfuse, and
Datadog configs live in `docs/guide/observability-otlp.md`.

```yaml
otlp:
  enabled: true
  endpoint: "http://otel-collector:4318"
  protocol: http/protobuf
  headersSecret:
    name: preloop-otlp-headers
    key: otlp-headers
  resource:
    serviceName: preloop
    deploymentEnvironment: production
```

#### Web Analytics

Privacy-friendly web analytics (Plausible-compatible) can be enabled per
environment without rebuilding the console image: the console nginx injects
the tracking snippet into every HTML page at serve time.

```yaml
analytics:
  enabled: true
  domain: "example.com"                                # site id (data-domain)
  scriptUrl: "https://plausible.example.com/js/script.js"
```

The frontend fires conversion events (`Signup`, `Signup Click`, `Demo Click`,
`Install Copy`) through `window.plausible`; register them as custom-event
goals in your analytics platform to measure conversions. For non-Plausible
platforms, set `analytics.customSnippet` to a raw HTML snippet instead
(injected before `</head>`; must not contain single quotes).

## Configuration

### PostgreSQL with PGVector

This chart deploys PostgreSQL with the PGVector extension by default, which is required for vector search capabilities in Preloop. If you prefer to use an external PostgreSQL instance, ensure that it has the PGVector extension installed.

### Using an external PostgreSQL database

To use an external PostgreSQL database, set `database.external=true` and
prefer `database.urlFromSecret` so the URL (password and sslmode) is not
stored in values committed to git. See [Private cluster](#private-cluster).

```yaml
database:
  enabled: true
  external: true
  urlFromSecret:
    name: preloop-db
    key: database-url
  externalDatabase:
    host: postgres.internal
    port: 5432
    database: preloop
    sslMode: verify-full
```

### JWT Authentication

Preloop uses JWT for authentication. There is no default signing key: the
chart fails closed and refuses to install while `environment.jwtSecret` is
empty or one of the published placeholders (unless `existingSecret` supplies
the key). Generate a real one:

```bash
helm install preloop ./helm/preloop \
  --set environment.jwtSecret="$(openssl rand -hex 32)"
```

Or in a values file:

```yaml
environment:
  jwtSecret: <output of openssl rand -hex 32>
```

### Registration proof of work

To increase the cost of automated public signups, enable the self-hosted
[ALTCHA](https://altcha.org/) widget after updating both API and console images.

```yaml
api:
  registrationAltcha:
    enabled: true
```

For the OSS Docker Compose installer, add `REGISTRATION_ALTCHA_ENABLED=true`
to `~/.preloop-oss/.env` and recreate the API service with
`docker compose up -d api` from that directory. For other installations,
set the same variable on every API replica. Confirm that
`GET /api/v1/features` reports `features.registration_altcha` as true when
public signup is open and first-user setup is complete.
The default is off. Keep the installation's unique `SECRET_KEY` consistent
across replicas. Challenge signatures use separate keys derived from it.
The API rejects known development placeholders. Rotating the secret invalidates
outstanding challenges and affects authentication.

The widget runs on the sign-up page over HTTPS or localhost. Serve the
bundled JavaScript locally and allow workers from `blob:` in your CSP. No
external verification service is involved. The browser does the work, which
can take longer on older phones. Keep rate limits and email verification in
place. The proof raises the cost of automation without establishing identity.

Clients can check `features.registration_altcha` on `GET /api/v1/features`.
When true, request `GET /api/v1/auth/register/challenge`, solve the ALTCHA v2
challenge and include the base64 payload as `altcha` in the JSON body of
`POST /api/v1/auth/register`. Each proof lasts five minutes and is spent
before username and email checks. Request a fresh proof after a failed
submission. Replicas share spent nonces through PostgreSQL. If that check
fails, registration returns 503. Challenge requests use a separate IP budget
of 30 per ten minutes, configurable via `RATE_LIMIT_AUTH_REGISTER_CHALLENGE`.

This setting only covers public password signup. It leaves setup links,
invitations, sign-in and other account provisioning flows unchanged.
Setting it back to false removes the proof requirement.

### Ingress Configuration

To enable ingress, set `ingress.enabled=true` and configure the ingress hosts.
The chart renders two Ingress objects on that host: one sending `/` to the
console Service, and one sending `/openai`, `/anthropic`, and `/gemini` to
the gateway Service so streaming model traffic does not hairpin through
console nginx.

```yaml
ingress:
  enabled: true
  className: nginx
  annotations:
    kubernetes.io/ingress.class: nginx
    cert-manager.io/cluster-issuer: letsencrypt-prod
  hosts:
    - host: preloop.example.com
      paths:
        - path: /
          pathType: Prefix
  tls:
    - secretName: preloop-tls
      hosts:
        - preloop.example.com
```

### Scaling the deployment

For production environments containing concurrent agent executions or human-in-the-loop workflows, you must enable autoscaling:

```yaml
autoscaling:
  enabled: true
  minReplicas: 2
  maxReplicas: 10
  targetCPUUtilizationPercentage: 80
```

**Note:** This dynamically spans a `HorizontalPodAutoscaler` across both the Preloop REST API (`deployment-api.yaml`) and all asynchronous Worker pods (`spacesync-worker-deployment.yaml`).
If you need to statically define individual worker limits, you can adjust `worker.pools[].replicaCount` directly in `values.yaml`.

#### High Availability & Capacity Planning
When utilizing the Model Gateway to stream heavy upstream AI contexts (like giant PR Reviews or complex agent interactions), ensure corresponding capacity:
1. **CPU / Memory**: The default requests are `500m / 512Mi`. Ensure your node has sufficient headroom.
2. **Database Connections**: If `autoscaling.maxReplicas` is extremely high, adjust the `max_connections` parameter in the database template (default is 200). You may need to run `PgBouncer` to pool connections efficiently.

## Health Endpoints

The API server exposes the following health endpoints:

| Endpoint | Description |
|----------|-------------|
| `/api/v1/health` | Full health check including database connectivity |
| `/api/v1/ping` | Lightweight liveness probe (no database check) |

For Kubernetes probes, `/api/v1/ping` is recommended for liveness checks (fast, no dependencies) while `/api/v1/health` is suitable for readiness checks.

### In-cluster health monitor

When `healthMonitor.enabled` is `true` (default), the chart deploys a lightweight pod that polls the internal API health endpoint every 60 seconds. This avoids false negatives from external uptime checks over unreliable network paths. Configure via:

```yaml
healthMonitor:
  enabled: true
  url: ""  # defaults to http://<release>-api:80/api/v1/health
  intervalSeconds: 60
  timeoutSeconds: 10
  failuresBeforeAlert: 3
```

Logs emit `OK`, `UNHEALTHY`, or `ALERT` lines suitable for log-based alerting.

## Database Production Settings

For production deployments, enable resilience, logging, and query analysis:

```yaml
database:
  cnpg:
    instances: 3  # Primary + 2 standbys for HA
    storage:
      size: 20Gi  # Adequate storage for production data
    resilience:
      enabled: true
      statement_timeout: "300000"  # 5 minutes
      idle_in_transaction_session_timeout: "300000"
      lock_timeout: "60000"
    logging:
      enabled: true
      log_min_duration_statement: "1000"  # Log queries > 1 second
    queryAnalysis:
      enabled: true  # Enables pg_stat_statements and auto_explain
      autoExplainMinDuration: "1000"
```

### Query Performance Analysis

When `queryAnalysis.enabled` is true, you can find slow queries with:

```sql
-- Top 10 slowest queries by total time
SELECT query, calls, total_exec_time, mean_exec_time, rows
FROM pg_stat_statements
ORDER BY total_exec_time DESC
LIMIT 10;

-- Reset statistics after optimization
SELECT pg_stat_statements_reset();
```

### Continuous Backups (CNPG WAL archiving + scheduled base backups)

The chart can configure CloudNativePG continuous backups to any S3-compatible
object store. Enabling `database.cnpg.backup.enabled`:

- turns on **continuous WAL archiving** on the Cluster (recovery point is
  typically under 5 minutes — no need for deploy-time `pg_dump` backups), and
- creates a **`ScheduledBackup`** CR for periodic base backups (bounds WAL
  replay time on restore and anchors the retention policy).

**1. Create the credentials secret** (once per namespace):

```bash
kubectl create secret generic preloop-db-backup-s3 -n <namespace> \
  --from-literal=ACCESS_KEY_ID=<access-key> \
  --from-literal=SECRET_ACCESS_KEY=<secret-key>
```

**2. Enable via values** (see `values-backup-prod.yaml` /
`values-backup-staging.yaml` for complete profiles):

```yaml
database:
  cnpg:
    backup:
      enabled: true
      destinationPath: "s3://my-bucket/cnpg/my-cluster"  # required
      endpointURL: ""       # set for MinIO/R2/Ceph; empty for AWS S3
      retentionPolicy: "30d"
      s3Credentials:
        secretName: "preloop-db-backup-s3"
      scheduled:
        enabled: true
        schedule: "0 0 2 * * *"  # CNPG cron: SIX fields, seconds first
        immediate: true          # take a base backup right away
        # none: base backups survive ScheduledBackup deletion (helm
        # upgrade with scheduled.enabled=false, helm uninstall). self
        # would garbage-collect every backup the schedule created.
        backupOwnerReference: none
```

Notes:

- The CNPG cron `schedule` has **six** fields (`seconds minutes hours
  day-of-month month day-of-week`), unlike standard Kubernetes CronJobs.
- Enabling backups on a running cluster is a configuration reload, not a
  restart (CNPG always runs with `archive_mode=on`).
- Each cluster must own a **unique** `destinationPath`+`serverName`
  combination. Never point two live clusters at the same path.
- `backupOwnerReference` defaults to `none` so base backups are not
  garbage-collected when the `ScheduledBackup` is removed (a helm
  upgrade that sets `scheduled.enabled=false`, or `helm uninstall`).
  Set `self` only if you want that cascade.

**Verify** after enabling:

```bash
# WAL archiving healthy? (continuousArchiving condition should be True)
kubectl -n <ns> get cluster <cluster-name> \
  -o jsonpath='{.status.conditions[?(@.type=="ContinuousArchiving")]}'

# First base backup completed?
kubectl -n <ns> get backups
kubectl -n <ns> get scheduledbackup
```

You can also trigger an on-demand base backup at any time (e.g. before a
risky migration) without touching the deploy pipeline:

```bash
kubectl -n <ns> create -f - <<'EOF'
apiVersion: postgresql.cnpg.io/v1
kind: Backup
metadata:
  generateName: preloop-db-ondemand-
spec:
  cluster:
    name: <cluster-name>  # e.g. preloop-db
EOF
```

#### Restore procedure

Restores bootstrap a **new** Cluster from the object store (optionally to a
point in time), they do not restore in place:

1. Create a recovery manifest (adjust names, storage and credentials to match
   the environment; the `externalClusters.serverName` must match the name the
   backups were written under — by default the old cluster's name):

   ```yaml
   apiVersion: postgresql.cnpg.io/v1
   kind: Cluster
   metadata:
     name: preloop-db-restore
   spec:
     instances: 1
     storage:
       size: 10Gi  # >= original
     superuserSecret:
       name: preloop-db-superuser
     enableSuperuserAccess: true
     bootstrap:
       recovery:
         source: origin
         # Optional point-in-time recovery:
         # recoveryTarget:
         #   targetTime: "2026-08-19 10:00:00+00"
     externalClusters:
       - name: origin
         barmanObjectStore:
           destinationPath: "s3://my-bucket/cnpg/my-cluster"
           # endpointURL: "https://..."  # if S3-compatible
           serverName: preloop-db  # folder the backups were written under
           s3Credentials:
             accessKeyId:
               name: preloop-db-backup-s3
               key: ACCESS_KEY_ID
             secretAccessKey:
               name: preloop-db-backup-s3
               key: SECRET_ACCESS_KEY
           wal:
             compression: gzip
   ```

2. `kubectl apply -n <ns> -f restore.yaml` and wait for the cluster to become
   `Cluster in healthy state` (`kubectl -n <ns> get cluster preloop-db-restore -w`).
3. Validate the data (connect via `kubectl -n <ns> exec -it preloop-db-restore-1 -- psql`).
4. Cut over: either repoint the application `database.host` at the restored
   cluster's `-rw` service, or (cleaner) redeploy the chart with
   `database.cnpg.name=preloop-db-restore` **and** a fresh
   `backup.serverName`/`destinationPath` so the restored cluster archives to
   a new location instead of overwriting the archive it recovered from.
5. Decommission the old cluster only after the new one is verified.

## Upgrading the Chart

### Schema migrations run against live pods

`helm upgrade` runs `preloop-migration-job` as a `pre-upgrade` hook, before the
new pods roll out and while the previous API pods, sync workers and connected
private runners keep serving. The migration competes for locks with live
traffic, so the Job runs `python -m preloop.models.migrate` rather than bare
`alembic upgrade head`:

- every revision commits on its own, releasing its locks before the next
  revision starts (a retry resumes from the last revision that committed);
- the migration session uses a short `lock_timeout`
  (`migrationJob.lockTimeout`, default `5s`). This is per-session and does not
  change `database.cnpg.resilience.lock_timeout`. Short on purpose: a pending
  ACCESS EXCLUSIVE request blocks every query queued behind it, so a long wait
  stalls reads of that table for just as long;
- explicit concurrent-index blocks use separate bounded lock/statement budgets
  (60/120 seconds). They can wait for older writers and snapshots while normal
  writes continue; both session settings are restored before ordinary DDL;
- lock contention (deadlock, lock timeout, serialization failure) is retried up
  to `migrationJob.maxAttempts` times with `migrationJob.retryMinSeconds` to
  `migrationJob.retryMaxSeconds` of jittered backoff. Any other error fails on
  the first attempt.

Drain the API first when a revision rewrites a large table, when the release
notes say so, or when a run has exhausted its retry budget. Scale the serving
deployments to zero, upgrade, then scale back: runners reconnect on their own.
Raising `lockTimeout` instead makes the stall longer, not shorter.

Full operator guide, including the queries for finding a session that is idle
in a transaction: [docs/operations/schema-migrations.md](../../docs/operations/schema-migrations.md).

### To 1.0.0

No special actions are required when upgrading from previous versions.

### Native conversation checkpoints

`values-native-checkpoints.yaml` is an optional overlay using the existing shared
`extraEnv` support. Chart defaults remain disabled. Deploy the transaction lock
corrections before enabling uploads, preserve existing signing/encryption keys,
and merge the overlay entries into your full `extraEnv` list. The overlay sets a
64 MiB compressed upload cap and an 80 MiB `gateway.proxy.bodySize` for ingress
and the console proxy. Measure representative archives and adjust both limits
together. The legacy 2 MiB pod-log cap applies only while
`FLOW_ARTIFACT_DIRECT_UPLOAD` is disabled and `FLOW_EVIDENCE_LOG_PLAINTEXT`
stays at its default (`true`). This overlay sets the plaintext switch to
`false` so a job without an upload token does not emit artifact bytes.
See the
[deployment prerequisites](../../docs/guide/flows/durable-implementation-feedback.md#deployment-prerequisites)
for retention, quota, egress, rollback and validation requirements.

### Remote execution cluster

Set `agentExecution.kubeconfigSecret` to an existing Secret with a `kubeconfig`
key. API, gateway and lifecycle workers mount it read-only at
`/var/run/preloop/execution/kubeconfig`; only execution Kubernetes clients use
these credentials. Set `agentExecution.apiUrl` and `gatewayUrl` to endpoints
reachable from that cluster (for example `https://example.com` and
`https://example.com/openai/v1`). Set `agentExecution.priorityClassName` to a PriorityClass
provisioned in the execution cluster.

Provision the execution namespace, quotas, placement, image-pull access and
network policies separately in the remote cluster. Give each environment a
namespace-scoped identity with `jobs` create/get/delete, `jobs/status` get,
`pods` get/list, `pods/log` get, `pods/exec` get, and `networkpolicies`
get/list/create/delete access for verification. `jobs/status` is a separate
subresource: access to `jobs` alone does not allow completion polling.
Also grant `secrets` create: Delivery Report runs mount their repository setup
from a Secret that their Job owns. No read or update access is needed. Without
the permission the setup, including short-lived repository credentials, travels
in the Job's environment entries instead. Do not mount these credentials into
agent Pods. When the execution kubeconfig is configured, `agentExecution.namespace.name`
selects the remote destination even when `namespace.create` is false, and the
chart skips local agent namespace/RBAC/quota/network-policy resources. Provision
those resources separately in the execution cluster. Existing
runtime references do not record their cluster. Pointing `kubeconfig` at another
cluster while runs are active marks them failed. Either drain them first or
move with a second cluster as described below.

#### Move flow execution between clusters

A second cluster lets new runs move account by account while runs already in
flight finish where they started. Prepare it like the first: the same
`agentExecution.namespace.name`, permissions, quotas and network policies, any
configured PriorityClass or RuntimeClass, and access to `apiUrl` and
`gatewayUrl`. These settings are shared by both clusters.

1. Add the second kubeconfig and an empty account list to the Secret, then set
   `agentExecution.next.kubeconfigKey` and deploy:

   | Secret key | Content |
   | --- | --- |
   | `kubeconfig` | current cluster |
   | `next-kubeconfig` | new cluster |
   | `next-accounts` | account ids separated by commas or whitespace, or `*` |

   ```yaml
   agentExecution:
     kubeconfigSecret: example-execution
     next:
       kubeconfigKey: next-kubeconfig
   ```

2. Add account ids to `next-accounts`. The file is read at every launch, so no
   restart is needed once Kubernetes has updated the mounted Secret (usually
   within two minutes). To roll an account back, remove its id. Runs already
   started on either cluster continue there. The worker log says which cluster
   each run was started on: `Execution ... of account ... runs on the next
   execution cluster`.
3. When `next-accounts` is `*` and has settled, swap the clusters in **one**
   Secret update: `kubeconfig` becomes the new cluster, `next-kubeconfig` the old
   one and `next-accounts` empty. The old cluster is now only used to look up its
   remaining runs.
4. When the old cluster has no agent or verifier Jobs left, clear
   `agentExecution.next.kubeconfigKey`, deploy, and then remove the two keys.

A Job is reported missing only when both clusters say so. Keep both reachable
during the move. If one does not answer, a run that is not found on the other
stays in its current state (a stop stays unconfirmed) until the cluster answers,
the run reaches its deadline, or the second kubeconfig is removed. First launches
continue on the cluster selected for the account, after a wait of up to ten
seconds for each lookup; an interrupted launch waits, because it may already be
running there.

Outside Helm, set `PRELOOP_EXECUTION_NEXT_KUBECONFIG` and
`PRELOOP_EXECUTION_NEXT_ACCOUNTS_FILE` to the two file paths on every process
that has `PRELOOP_EXECUTION_KUBECONFIG`.


### Chat worker

Chat connections require a separate durable consumer; `preloop-sync worker`
pools do not process chat ingress/outbox jobs. Set this in the values used by
your normal Helm deployment:

```yaml
chatWorker:
  enabled: true
```

For a centrally installed Slack app, set `slackOAuth.enabled` and name the Secret in
`slackOAuth.existingSecret`. Register the events, interactivity and OAuth callback URLs
under the chart’s public origin. [Slack operator setup](../../docs/guide/approvals/slack.md#operator-configuration)

The optional `-chat-worker` Deployment runs
`python -m preloop.services.chat_worker` using the API image and shared database,
signing/encryption secrets, NATS, service account, and execution configuration.
`chatWorker.replicaCount` and `chatWorker.resources` configure this deployment
independently. It defaults to disabled. Database leases coordinate queue claims
and Mattermost listeners across replicas. Existing accepted jobs survive restarts;
Mattermost messages sent while offline are not replayed.

Global `podLabels`, `podAnnotations`, `nodeSelector`, `affinity`, and `tolerations`
also apply to the chat worker, including workload-identity labels and placement
constraints. Global `extraEnv`, `extraEnvFrom`, `extraVolumes`, and
`extraVolumeMounts` apply as well. Keep encryption settings identical to the API. For a private
Mattermost server, supply the required `MODEL_ENDPOINT_ALLOWED_CIDRS` and CA trust
(for example `SSL_CERT_FILE` with a mounted certificate) to both workloads.
Restart workloads when operator-managed Secrets change; their contents are not
part of the chart-managed credentials checksum.

Run schema migrations before the worker. This process has no HTTP server or
HTTP probes. Kubernetes running status does not prove provider connectivity:
check per-connection worker/provider health in **Settings → Chat connections**,
then link an account and send a fresh message to verify delivery. The optional
Cloud documentation support service does not replace this worker. See
[Chat connections](../../docs/chat-connections.md) for enrollment, authorization,
and delivery limits.


### CI preview profile

`values-ci.yaml` is an explicit overlay for small, ephemeral test/review
installations. The legacy GitLab preview jobs apply it; ordinary chart installs
keep the defaults in `values.yaml`. It bounds API, worker, database and NATS
resources, sizes PostgreSQL working memory to match, and omits the NATS debugging
pod. Check the rendered footprint against namespace quotas, including rollout
and hook headroom, before enabling additional parallel environments.

The GitLab preview jobs also apply `ci-post-renderer.py`: preview Deployments
use Recreate while preserving the chart's drain settings, allowing downtime while avoiding
overlapping rollout pods. Ordinary chart consumers keep their rolling strategy.
The renderer requires Python with PyYAML, installed by the preview jobs.

### Optional browser security extension

Leave `browserCorrelation.existingSecret` empty unless an installed extension
uses the browser observation API. Set it to the name of a separate Secret in
the release namespace with a `PRELOOP_BROWSER_CORRELATION_SECRET` key. Only
the API receives that key. Use at least 32 random bytes, encoded as hex,
shared across API replicas and unique per deployment. Never commit the secret
or pass it via Helm values. Roll the API after changing a Secret. Rotating
this key starts a separate correlation history.
