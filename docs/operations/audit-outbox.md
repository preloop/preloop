# Turn on durable audit delivery and replay failed records

Editions: Preloop (open source), Preloop Cloud, Preloop Enterprise. Unless stated otherwise, everything on this page ships in the open source Preloop.

Audit collection, the audit query API and the audit console ship in every
edition. By default, Preloop writes audit records in the background with a
bounded *best-effort* worker: if the worker is full, a record can be dropped.

The *audit outbox* makes delivery durable. Before Preloop commits a business
change (for example an approval decision), it stores an *audit intent* (a
pending audit record) in the same database transaction. A relay then turns
each intent into an audit row. If the business change commits, its audit
record cannot be lost.

## Turn on the outbox

1. Apply the database migrations: run `alembic upgrade head` from
   `backend/preloop/models`.
2. Set `PRELOOP_AUDIT_OUTBOX_ENABLED=true` on every API and worker process.
3. Restart those processes.

If the flag is false or missing, Preloop keeps the best-effort path.

## What the outbox covers

With the flag on, these writes store their audit intents before they commit:

- approval creation and decisions, including AI, bypass, expiry and
  escalation decisions;
- notification timelines;
- results of tool calls that ran after an approval.

Details by path:

- **Policy evaluators** store intents through the caller's database session
  without committing it. Code that owns a short-lived evaluation session
  commits before it returns. Async sessions use `run_sync` with their async
  driver. Synchronous MCP outcome transactions run on a worker thread.
- **If storing an audit intent fails**, the matching local write rolls back.
  Approval and policy intents take priority over tool call traffic.
- **Dynamic MCP tool outcomes** commit together with the local runtime
  activity row. Calls without a runtime session use a short separate
  transaction for the intent.
- **Remote tool execution** happens outside the database transaction. Rolling
  back the local outcome cannot undo what an upstream tool already did.
- **Legacy MCP calls** keep the tool's result if the separate audit write
  fails, and count that failure for alerting.
- **Notification fan-out** finishes delivery first, then records each
  channel's timeline and intent in a separate transaction. Failed channel
  writes roll back together, are returned in `audit_errors`, and count as
  failures. They do not block other channels or expire the approval request.
- **Model content policy hits** commit the hit and its audit intent together.
  Notification delivery follows that commit. Redaction-only events have no hit
  row and use their own short intent transaction.

Work that has not committed yet (including queued policy hit work) is still in
flight and cannot be replayed.

These paths skip the bounded background worker, so a full worker cannot drop a
committed business event. Other callers of the `*_async` audit functions still
use the bounded worker, and work refused before its intent commits is not
durable. Keep the drop alerts for those callers and for installs with the flag
off. The outbox does not record activity outside Preloop.

## How the relay works

- The relay starts with the API process.
- It polls every second and handles at most 100 intents per pass.
- Delivering an intent creates the audit row and deletes the intent in the
  same transaction.
- A failed delivery is retried with exponential backoff, starting at one second
  and capped at five minutes.
- After 20 failed attempts the intent is *parked* with status `failed`.
  Unsupported operations are parked at once.
- Parked intents stay stored and are not retried automatically. See
  [Replay a bounded batch](#replay-a-bounded-batch).

Intent payloads are redacted before they are stored, but they still contain
audit metadata. Give the outbox table the same database access controls and
backup policy as audit records.

## Monitor the outbox

Preloop exports these OpenTelemetry instruments:

| Instrument | Type | Meaning |
| --- | --- | --- |
| `preloop.audit.outbox.oldest_pending_age` | Gauge, seconds | Age of the oldest intent that is due now. Zero once the due backlog drains. Parked intents and intents waiting out a backoff are not counted. |
| `preloop.audit.outbox.lag_seconds` | Histogram | Delivery lag, for trends |
| `preloop.audit.outbox.attempts_failed` | Counter | Failed deliveries, relay database or health query failures, and separate audit writes that failed after an external tool or notification ran. Has a bounded `reason` attribute. Failed writes have no stored intent and cannot be replayed. |
| `preloop.audit.outbox.parked` | Gauge | Parked intents waiting for replay. Read from the database on each relay pass, so it survives restarts. |
| `preloop.audit.writes.dropped` | Counter | Records still lost on the best-effort path |

### Alert with Prometheus Operator

The Helm chart can render `PrometheusRule` resources when you set
`auditAlerts.enabled=true`. Use this only if you run Prometheus Operator and
already export OpenTelemetry metrics to Prometheus. This setting does not turn
on the outbox and does not install a metrics pipeline.

| Value | Default | Purpose |
| --- | --- | --- |
| `auditAlerts.metricSelector` | `job="preloop"` | Match only this installation's metrics |
| `auditAlerts.labels` | `{}` | Labels your rule selector needs |
| `auditAlerts.metrics.*` | `preloop_audit_outbox_oldest_pending_age_seconds` and similar | Metric names your exporter produces; unit suffixes can vary |
| `auditAlerts.lagSeconds` | `60` | Due lag threshold |
| `auditAlerts.lagFor` | `5m` | How long the lag must last |

The default rules alert on:

- due lag above 60 seconds for five minutes,
- any failed attempt or dropped write in five minutes,
- parked intents for one minute.

All replicas read the same database, so the rules use `max`, not `sum`.
Confirm that telemetry is being exported before you rely on these alerts.

## Replay a bounded batch

Replay is an operator command, not a tenant-facing API. Run it in the backend
environment or the API container, with that deployment's `DATABASE_URL`. It
needs direct deployment and database access.

1. Fix the cause of the failures first (for example a schema mismatch or a
   database outage). Keep the outbox flag on so the relay can pick up the
   requeued work.
2. Preview one account's oldest 100 parked intents. Nothing changes:

    ```bash
    python -m preloop.services.audit.replay \
      --account-id 11111111-1111-4111-8111-111111111111 --limit 100
    ```

    Dry run is the default. You can also pass `--dry-run`. The output is a
    count only and never shows stored payloads. `--account-id` is required.
    `--limit` must be 1 to 1000 (default 100).

3. After you review the count, apply one batch:

    ```bash
    python -m preloop.services.audit.replay \
      --account-id 11111111-1111-4111-8111-111111111111 --limit 100 --apply
    ```

`--apply` resets only the selected account's oldest failed intents to
`pending`, clears their last failure and resets their attempt count. Pending
and delivered work is not touched. Operators running at the same time skip each
other's locked rows, so the applied count can differ from the preview.

The command does not wait for delivery and does not loop over more batches.
Check the delivery and failure metrics before you replay another batch. If the
cause is not fixed, the intents park again after their retry budget. Do not
schedule an automatic replay loop.

## Turn the outbox off

Turning the flag off stops the relay and sends later background writes back to
the best-effort path. Stored intents are kept. Turn the flag on again to resume
delivery. Delivered intents are deleted, and replay never changes existing
audit rows.

## Audit records for model configuration and credentials

Model create, update and delete endpoints record `configuration_change` entries
with `config_type: ai_model`:

- **Updates** list the changed fields, with old and new values for named
  non-secret fields. Free-form metadata and model parameter changes record the
  field names only, because their values may be sensitive.
- **Deletes** keep the model ID, name, provider, model identifier and
  credential reference ID.

Setting, replacing, rotating or removing a credential records
`config_type: secret_reference` with only the reference ID, backend type,
version and the number of models that share the secret.

- `DELETE /api/v1/ai-models/{id}/credentials` detaches a credential.
- A null reference in `PUT` keeps its existing behavior.
- Provider catalog sync records each model it adds, with its shared credential
  reference.
- Credential exports are audited. An export may refresh an expiring OAuth
  bundle, which also records a `refreshed` entry.
- Reading the credential marker does not change stored material.

The first upstream authentication or billing rejection in an *episode* records
`ai_model.credential_rejected` in the audit log, under the secret row lock,
next to the stored verdict. It also queues the account webhook event of the
same name and schedules an email to the owner. Repeats send no more notices.
A successful call or a key replacement starts a new episode. These records hold
the cleaned-up provider message and the secret's identity, never key material.

## Related

- [Check API traffic and account health](api-traffic-and-account-health.md)
- [Upgrade Preloop](upgrade.md)
- [Schema migrations](schema-migrations.md)
