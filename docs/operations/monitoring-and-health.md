# Monitor Preloop health

Editions: Preloop (open source), Preloop Enterprise. Preloop Cloud is monitored for you.

This page lists the signals a self-hosted Preloop exposes: health endpoints,
Kubernetes probes, logs, error reporting, OTLP export, the in-cluster health
monitor and plugin health.

## Check the health endpoints

The API and gateway serve these routes. None of them needs an account login.

| Route | Auth | Use |
|-------|------|-----|
| `GET /api/v1/ping` | None | Liveness. Touches no database and no other service. |
| `GET /api/v1/health` | None | Readiness. Checks the database and reports pool and queue state. |
| `GET /api/v1/health/plugins` | Operator bearer token | Plugin and worker fleet state. |

### Ping

`/api/v1/ping` answers from the event loop, so it still works when the
database is slow. It returns:

```json
{"status": "pong", "timestamp": "2026-12-05T10:00:00+00:00"}
```

### Health

`/api/v1/health` runs `SELECT 1` on a dedicated single-connection engine. It
does not borrow from the request pool, so a full pool does not fail the check.

```bash
curl -s https://preloop.example.com/api/v1/health
```

Response fields:

- `status`: `healthy`, or `unhealthy` when the database check fails.
- `timestamp`: server time (UTC, ISO 8601).
- `database`: `connected`, or `error: <ExceptionType>`.
- `db_pool`: `saturated` (true or false) and one entry per engine with
  `engine`, `checked_out`, `ceiling` and `overflow_in_use`. A saturated pool
  is reported but does not make the check unhealthy.
- `api_usage_queue`: depth and counters of the usage-logging queue.
- `model_price_map`: time, outcome and entry count of the last model price
  map fetch. A failed fetch does not make the check unhealthy.
- `mcp_server`: `available`, `not_initialized`, `error: <ExceptionType>`, or
  `not_applicable` on pods where `PRELOOP_SERVICE_ROLE` is not `all` or `api`
  (for example dedicated gateway pods).
- `upstream_connections`: number of active upstream MCP (Model Context
  Protocol) connections. `upstream_servers` lists them when there are any.

The endpoint returns HTTP 200 even when `status` is `unhealthy`. Alert on the
`status` or `database` field in the body, not only on the status code.

### Database size and growth

Every five minutes the scheduler refreshes its gauges from the latest two
rows and asks a sync worker to check for today's UTC snapshot. If it is
missing, the worker reads physical sizes from the PostgreSQL catalog and
records the actual sample time, even after a restart later in the day.
The worker keeps 400 days of observations in `database_size_sample`. Once per new observation it
logs a `Database size:` line with the total, the growth per day and the five
largest tables. With [OTLP export](../guide/observability-otlp.md) on, it also
exports these gauges for the 30 largest tables:

| Gauge | Attributes | Meaning |
|-------|------------|---------|
| `preloop.database.size` | none | Bytes in the database |
| `preloop.database.table.size` | `table`, `part` (`heap`, `toast`, `index`) | Bytes per table |
| `preloop.database.table.rows` | `table` | Planner row estimate |
| `preloop.database.growth` | none | Bytes per day |
| `preloop.database.table.growth` | `table` | Bytes per day |
| `preloop.database.sample_time` | none | Unix time in seconds of the latest sample |
| `preloop.database.gateway.calls` | none | Gateway usage rows on the preceding UTC day |
| `preloop.database.gateway.bytes_per_call` | none | Net change in allocated bytes per gateway call |

Growth uses the actual time between the two latest observations, even
when a sample was late or an entire day was missed. Table growth
requires the relation in both top 30 lists. The per-call gauge subtracts
yesterday's sum of `pg_total_relation_size` from today's across all
`CALL_TABLES` in the gateway size budget, including partitions and tables
outside the top 30. It divides by the preceding UTC day's count of
`model_gateway` usage records, including failures. A separate indexed
query counts those records after the catalog sample commits. Each tick
retries missing counts for samples dated today or the six preceding UTC
dates, using the day before each sample for its count.

The ratio is published only for adjacent UTC dates with both snapshots
taken within 30 minutes of midnight UTC (00:00 through 00:30 inclusive).
A missing or zero call count also leaves the ratio absent.

This is net physical growth and can be negative. It includes indexes, other
writers and dead tuples. It cannot separate bloat, page reuse, cleanup or
TOAST compression savings from new writes. Sampling delays and late usage
records can skew the ratio. Compare with a physical baseline, separate from
the test's uncompressed text and JSON budget.
`DB_MONITORING_ENABLED=false` turns the sampler off.

### Plugin health

`/api/v1/health/plugins` needs `Authorization: Bearer <token>`, where the
token matches `PLUGIN_STATUS_OPERATOR_TOKEN` on the API. It returns 503 when
the token is not configured or the status store is unreachable, and 401 for a
wrong token. See [Check plugin startup and worker health](../plugin-health.md).

## Kubernetes probes in the Helm chart

The chart in `helm/preloop` sets these probes:

| Pod | Liveness | Readiness |
|-----|----------|-----------|
| API | `/api/v1/ping` on port 8000, every 15 s | `/api/v1/health` on port 8000, every 5 s, timeout 3 s, 2 failures |
| Gateway | `/api/v1/ping` on port 8000, every 15 s, 3 failures | `/api/v1/health` on port 8000, every 10 s, timeout 10 s, 6 failures |
| Console (frontend) | `/` on port 80, every 15 s | `/` on port 80, every 5 s |

On Kubernetes 1.28 and later the API liveness probe uses
`api.livenessTerminationGracePeriodSeconds` (default 60).

## Set the log level and format

Set `LOG_LEVEL` (default `INFO`) on the API, gateway and workers. It applies to
the `preloop`, `preloop-sync` and `uvicorn` loggers. `ROOT_LOG_LEVEL` (default
`WARNING`) sets the level for other libraries. SQLAlchemy logs stay at
`WARNING`.

Logs go to standard output as plain text lines:

```text
2026-12-05 10:00:00,000 - preloop.api - INFO - message
```

Collect them with your container log pipeline (for example
`docker compose logs api` or `kubectl logs`).

## Report errors to Sentry

**Server.** Set `SENTRY_DSN` on the backend services. With Helm, set
`sentry.enabled: true` and `sentry.dsn`. Optional:
`SENTRY_PROFILES_SAMPLE_RATE` (a number from 0 to 1) turns on profiling. The
Sentry environment name is derived from `PRELOOP_URL`.

**Browser.** The console reads `VITE_SENTRY_DSN` at build time. See
[Browser error reporting](browser-error-reporting.md).

## Export traces and metrics over OTLP

Preloop can send gateway and MCP tool call spans and metrics to an
OpenTelemetry (OTLP) collector. Set `OTLP_ENABLED=true` and `OTLP_ENDPOINT`,
or use the Helm `otlp` values. See [OTLP export](../guide/observability-otlp.md).

## Run the in-cluster health monitor

The Helm chart runs a small `health-monitor` pod when
`healthMonitor.enabled` is `true` (the default). It polls the health endpoint
with `curl` and logs one line per check:

- `OK database=connected latency_ms=...` when the database is reachable.
- `UNHEALTHY ...` or `ERROR request_failed ...` on failure.
- `ALERT sustained_health_failure count=N` once failures reach
  `failuresBeforeAlert`.

Point a log-based alert at the `ALERT` line.

| Value | Default | Meaning |
|-------|---------|---------|
| `healthMonitor.url` | `http://<release>-api:80/api/v1/health` | Endpoint to poll |
| `healthMonitor.intervalSeconds` | `60` | Seconds between checks |
| `healthMonitor.timeoutSeconds` | `10` | Request timeout |
| `healthMonitor.failuresBeforeAlert` | `3` | Consecutive failures before `ALERT` |
| `healthMonitor.image` | `curlimages/curl:8.5.0` | Container image |

The separate `monitor` value only sets resources for the `preloop-sync`
monitor deployment. It is not the health monitor.

## Related

- [Harden a production install](production-hardening.md)
- [Check plugin startup and worker health](../plugin-health.md)
- [Browser error reporting](browser-error-reporting.md)
- [OTLP export](../guide/observability-otlp.md)
- [Deploy PgBouncer](pgbouncer.md)
