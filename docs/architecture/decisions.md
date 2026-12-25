# Technical Decisions

Editions: Preloop (open source). Contributor documentation for this repository.

This chapter records technical choices: FastAPI for the REST API, Python, PostgreSQL, and how the stack is deployed (Compose, Helm, service roles).

Decisions that need a recorded status (Proposed, Accepted, Superseded) live as numbered records under `decisions/`:

- [ADR 0001: API versioning before 1.0](decisions/0001-api-versioning.md) (Accepted)

## Why FastAPI for the REST API
Preloop implements a RESTful HTTP API using FastAPI, which provides:
- High performance with Starlette and Pydantic
- Automatic OpenAPI documentation generation
- Type annotation-based parameter validation
- Native async/await support
- Dependency injection system
- Middleware for authentication, logging, etc.

## Why Python
Python is chosen as the primary language due to its strong ecosystem for machine learning and data processing, which is essential for similarity search and embedding generation. FastAPI is used for the REST API due to its performance, type safety, and automatic OpenAPI documentation generation.

## Why PostgreSQL
PostgreSQL with the PGVector extension is used. The `preloop.models` module encapsulates all database interaction logic, providing a clean separation from the API and synchronization services. This allows for centralized data management and schema evolution.

## How Preloop is deployed
The system is designed to be containerized using Docker, enabling easy deployment in various environments including Kubernetes clusters. Stateless components enable horizontal scaling under load.

*   **Service roles:** `PRELOOP_SERVICE_ROLE` (`all` | `api` | `gateway`, default `all`) gates which subsystems boot in a given container: API-only deployments skip gateway-only surfaces and gateway-only deployments skip the MCP server, NATS WS consumer, execution monitor, plugins' API workers, and approval-repair passes. `create_app` lazy-imports API-only routers and MCP/auth so a dedicated gateway does not load the control-plane import graph. Compose already splits `api` and `gateway`. The Helm chart sets `PRELOOP_SERVICE_ROLE=api` and `PRELOOP_SERVICE_ROLE=gateway` on those Deployments so Kubernetes pods do not fall back to `all` and import the control plane into every gateway replica.
*   **Migrations:** `docker-compose.yml` and `docker-compose.release.yaml` run schema initialization in a dedicated one-shot `migrate` service that app services wait on (`service_completed_successfully`); Helm deployments run Alembic via their own lifecycle. `start.sh` still waits for `DATABASE_URL` to accept TCP before `init_db.py` for non-compose local runs.
*   **Dev compose:** `docker-compose.yml` healthchecks postgres and NATS and starts api/gateway/scheduler/worker only after both are healthy and `migrate` has completed. The Vite dev server honors `VITE_ALLOWED_HOSTS` when the console is reached by a public hostname.
*   **Health monitoring:** The Helm chart ships an optional in-cluster health-monitor deployment (`healthMonitor.*`, enabled by default) that polls `/api/v1/health` and logs alert lines after consecutive failures.
*   **Release verification:** `scripts/release_smoke_test.sh` boots the release compose file with tagged images and verifies HTTP health, first-user sign-up/login, and restart-loop-free stability; the release workflow runs it as the `verify-oss-install` gate before publishing a GitHub release.
*   **OSS installer `.env`:** `scripts/install-oss.sh` writes Compose `.env` values with `$` escaped as `$$` so secrets are not interpolated (and partial secrets are not leaked via compose WARNs). Hand-edits of `~/.preloop-oss/.env` need the same escaping.

## Public routes and versioning

Public route and versioning boundaries are defined in
[ADR 0001](decisions/0001-api-versioning.md) and the
[compatibility policy](../compatibility.md#api-versioning): REST uses
`/api/v1`, while OAuth discovery/operations, MCP, and provider gateway
prefixes follow their respective protocol contracts. REST responses, including
errors, carry the diagnostics-only `Preloop-Server-Version` software release
header. The header wraps the complete FastAPI middleware stack so early
rejections and unhandled errors retain it. CLI and console REST URL builders
share a prefix within each client; they do not negotiate versions by header.


### Reserve database connections for permission checks

API processes reserve two synchronous and two asynchronous connections for native
permission checks, including credential classification, policy evaluation and
short approval polls. The reserve comes out of each general pool's configured
base size and has zero overflow. General request capacity remains available
to API listings, reporting and background work through the usual pools.

`DATABASE_PERMISSION_SYNC_POOL_SIZE` and `DATABASE_PERMISSION_ASYNC_POOL_SIZE`
configure the respective reserves (default 2 each). Keep the configured `DATABASE_POOL_SIZE`
larger than each reserve to preserve the existing connection budget and at
least one general connection per driver. `DATABASE_PERMISSION_POOL_TIMEOUT`
defaults to three seconds for a reserved checkout.

The access rules behind a decision are read through the same reserve, from a
worker thread. An authorizer that fails or times out makes the check
unavailable; it never allows the call.

### Refuse dashboard reads before they deadlock the request pool

A signed-in read holds a pooled connection from authentication until its
response is built, and needs a worker thread for each step in between. A burst
can therefore leave every thread waiting for a connection and every connection
waiting for a thread. `ReadAdmissionMiddleware` admits fewer signed-in `GET`
requests than the pool has connections, so an admitted read can always finish.
Others wait up to `DASHBOARD_READ_WAIT_SECONDS`, then receive `503` with
`Retry-After` without having used a thread or a connection. A
`Preloop-Refusal: dashboard-read` header marks this refusal, and the console
[asks again](frontend.md#reads-refused-by-a-busy-server). Only a console login
token this server signed counts as a session. Requests made with API keys, CLI
logins, writes, health probes, permission checks, MCP and gateway traffic are not
gated.

Releasing the connection after authentication was measured as an alternative.
Alone it did not end the deadlock, and with admission it added nothing, so
authentication keeps its session and its freshness rules unchanged.

The pool-full event increments `preloop.db.pool.saturation` by engine and logs
`DB pool reached capacity`. The API separately increments
`preloop.permission_check.errors` by HTTP status and logs
`Permission check server error` for HTTP 5xx responses.
