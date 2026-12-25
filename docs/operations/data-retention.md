# Configure data retention

Editions: Preloop (open source), Preloop Enterprise. Deployment settings apply to self-hosted installs.

Data retention decides how long Preloop keeps its records. A record is a
database row such as an audit log entry or an approval request. This page
covers the retention settings, legal holds, the purge job and the period
export.

## Know the record classes

A record class is a group of records that share one retention period. There
are five:

| Class | What it covers |
| --- | --- |
| `audit` | Audit log rows |
| `approvals` | Approval requests and their events |
| `evidence` | Evidence pack records (manifest and digest) |
| `runtime_sessions` | Runtime sessions and session activity |
| `usage` | API and gateway usage rows |

## Set the deployment defaults

Two environment variables set the defaults for the whole deployment:

| Variable | Default | Meaning |
| --- | --- | --- |
| `RETENTION_DEFAULT_DAYS` | `365` | Retention for every class when an account sets nothing. |
| `RETENTION_FLOOR_DAYS` | `183` | The shortest retention anyone can set. |

The floor can never go below 183 days (six months). That limit is built
into the code. `RETENTION_FLOOR_DAYS` can only raise it. If a default or an
account value is shorter than the floor, Preloop uses the floor instead.
The longest allowed value is 7300 days (20 years).

## Set retention for one account

Account admins can override the default per class through the API. All
routes are under `/api/v1/retention`.

| Route | Purpose | Permission |
| --- | --- | --- |
| `GET /api/v1/retention/settings` | Show the resolved value per class, the floor, the default and the purge status. | `view_policies` |
| `PUT /api/v1/retention/settings` | Replace the account's values. | `manage_policies` |
| `GET /api/v1/retention/purge-preview` | Count the rows the next purge would delete. | `view_policies` |

The `PUT` body is the full desired state. A class you leave out, or set to
`null`, falls back to the deployment default:

```bash
curl -X PUT https://preloop.example.com/api/v1/retention/settings \
  -H "Authorization: Bearer $PRELOOP_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"classes": {"audit": 730, "usage": 200}}'
```

An unknown class name is rejected with an error.

## Place a legal hold

A legal hold freezes one record so the purge never deletes it, even after
its retention period ends. You can hold one of these resource types:
`execution`, `approval`, `evidence_pack` or `runtime_session`. A hold on a
runtime session also protects that session's activity rows.

| Route | Purpose | Permission |
| --- | --- | --- |
| `GET /api/v1/retention/holds` | List holds. Shows active holds only unless you pass `active_only=false`. | `view_policies` |
| `POST /api/v1/retention/holds` | Place a hold. | `manage_policies` |
| `POST /api/v1/retention/holds/{hold_id}/release` | Release a hold. | `manage_policies` |

Placing and releasing a hold both need a `reason` of 8 to 2000 characters.
The reason is written to the audit log.

```bash
curl -X POST https://preloop.example.com/api/v1/retention/holds \
  -H "Authorization: Bearer $PRELOOP_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"resource_type": "approval", "resource_id": "00000000-0000-0000-0000-000000000001", "reason": "Open review requested by Jane Doe"}'
```

## Turn on the purge job

The purge job deletes records that are older than their retention period.
It is **off by default**, so an upgrade never starts deleting audit history
on its own. It runs inside the API process.

| Variable | Default | Meaning |
| --- | --- | --- |
| `RETENTION_PURGE_ENABLED` | `false` | Run the scheduled purge. |
| `RETENTION_PURGE_DRY_RUN` | `false` | Count and audit what would be deleted, but delete nothing. Audit rows use the action `retention_purge_preview`. |
| `RETENTION_PURGE_HIGH_VOLUME_ENABLED` | `false` | Also purge flow execution log lines and account events. Needs `RETENTION_PURGE_ENABLED` too. The execution summary row is kept. |
| `RETENTION_PURGE_WINDOW_UTC` | `1-5` | UTC hours the purge may run in, as `start-end`. The end hour is excluded, so `1-5` means 01:00 to 04:59. An empty value means any hour. |
| `RETENTION_PURGE_INTERVAL_SECONDS` | `3600` | Time between passes. |
| `RETENTION_PURGE_BATCH_SIZE` | `1000` | Rows deleted per statement. Each batch is its own transaction. |
| `RETENTION_PURGE_MAX_BATCHES` | `50` | Batches per class, per account, per pass. |
| `RETENTION_PURGE_MAX_SECONDS` | `300` | Time budget for one pass. The next pass picks up the rest. |

A safe rollout:

1. Call `GET /api/v1/retention/purge-preview` to see what would go.
2. Set `RETENTION_PURGE_ENABLED=true` and `RETENTION_PURGE_DRY_RUN=true`.
   Check the `retention_purge_preview` audit rows.
3. Set `RETENTION_PURGE_DRY_RUN=false`.

Real deletions are audited with the action `retention_purge`.

## Export a period before it is purged

`POST /api/v1/retention/exports?start=YYYY-MM-DD&end=YYYY-MM-DD` returns a
`tar.gz` archive of one period. It holds audit rows, approvals, receipts,
holds and the session artifacts created in that period. The start day is
included and the end day is not. You can pass `runtime_session_id` to limit
the artifacts to one session. This route needs `view_audit_logs`.

The archive has a `manifest.json` with a SHA-256 hash per file and a
`signature.json` with an Ed25519 signature over the manifest.

Exports have limits. Preloop refuses an export that is too large with HTTP
413 rather than cutting it short. Narrow the period if that happens.

| Variable | Default | Meaning |
| --- | --- | --- |
| `RETENTION_EXPORT_MAX_ROWS` | `100000` | Rows per class in one export. |
| `RETENTION_EXPORT_MAX_ARTIFACT_BYTES` | `2147483648` (2 GiB) | Total artifact bytes in one export. |

## Know the difference from evidence payload retention

`FLOW_EVIDENCE_RETENTION_HOURS` (default `720`, which is 30 days) is a
separate setting. It controls how long the encrypted evidence **payload**
(the stored artifact bytes) is kept. The settings on this page control how
long the **records** about it are kept. The two run on different clocks.
For the payload side, see [Evidence storage](../guide/flows/evidence-storage.md).

## Set these values with Helm

The chart has no dedicated retention values. Pass the variables through
`extraEnv`, which the chart applies to the API, workers and jobs:

```yaml
extraEnv:
  - name: RETENTION_PURGE_ENABLED
    value: "true"
  - name: RETENTION_PURGE_DRY_RUN
    value: "true"
  - name: RETENTION_DEFAULT_DAYS
    value: "365"
```

The chart's `cleanup.enabled` value is not related to retention. It runs a
`pre-delete` hook that unregisters tracker webhooks when you uninstall the
release. `agentExecution.jobCleanup` is about agent Jobs in Kubernetes,
not about records.

## Related pages

- [Deploy on Kubernetes with Helm](kubernetes-helm.md)
- [Gateway activity storage](gateway-activity-storage.md)
- [API traffic and account health](api-traffic-and-account-health.md)
- [Audit outbox](audit-outbox.md)

## Remove content from one finished flow execution

Sign in as the primary account owner. API keys, machine credentials and
administrator roles alone cannot authorize this operation. Use a flow
execution ID from the execution page. Preview first.

```sh
preloop flow executions cleanup "$EXECUTION_ID"
```

Check the execution ID, publication state, affected row counts and retained
categories. Stored column bytes measure the selected rows before cleanup,
including retained fields. They do not predict reclaimed disk space.
To remove the content irreversibly, pass the returned confirmation within
ten minutes. Save the JSON receipt with its audit ID.

```sh
preloop flow executions cleanup "$EXECUTION_ID" --confirm "$CONFIRMATION"
```

Both commands use `POST /api/v1/flows/executions/{execution_id}/cleanup`.
Send `{}` to preview and `{"confirmation":"<value from preview>"}` to apply.
A changed or expired preview returns 412. A hold, active recovery lease,
shared session, unfinished execution or prior cleanup returns 409.
An execution with a review binding also requires a final publication
record. Pending or retryable publication blocks cleanup. Each execution requires a separate confirmation.

The operation clears the saved result, prompt, summaries, tool logs,
execution log rows, workspace and CLI snapshots, evidence payloads and
artifact ciphertext. It removes linked gateway content (`gateway_call_body`) and search documents
and clears activity details, summaries, search documents and digests for
the execution's dedicated runtime session. It also clears the copied
summary on linked outcome events. Recovery and re-finalization
from those records will no longer work, including for a failed execution.

External effects, including posted reviews and statuses, remain untouched. Preloop keeps the
publication record, execution and trigger metadata, artifact manifests,
billing and audit records. Separate approvals, governance findings, other
executions, exports and external systems are outside this operation.
Outcome subjects and deduplication keys, append-only supervisor session
outcomes (summaries and questions), Agent Control command bodies and
envelopes, replay and optimization payloads also remain.
Those records can contain content. Backups expire on the operator's own
schedule. Cleanup covers the selected records at confirmation time and
does not prevent later writes. It is independent of scheduled retention.
