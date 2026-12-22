# Check API traffic and account health

Editions: Preloop (open source), Preloop Cloud, Preloop Enterprise. Unless stated otherwise, everything on this page ships in the open source Preloop.

Preloop records requests to `/api/v1`, whatever credential they carried (login
session, account API key, run-scoped runtime key or CI identity) and whatever
status they returned. Platform operators can use these records to see one
account's failures and anomalies over a time window.

These routes are not recorded:

- health probes (`/api/v1/health*`),
- the public billing routes (`/api/v1/billing/plans*`,
  `/api/v1/billing/create-checkout-session*`, `/api/v1/billing/webhooks*`),
- `/api/v1/ai-models/providers/*`.

This page also covers the hourly maintenance pass that cleans up run-scoped
API keys and unused sign-ups, and the header a refused flow delete returns.

## What is recorded

| Table | Content | Retention |
| --- | --- | --- |
| `api_traffic_rollup` | Request count, and total and maximum duration, per UTC minute, account, principal kind, method, route template and status class (2xx to 5xx). | `API_TRAFFIC_ROLLUP_RETENTION_DAYS`, default 90 |
| `api_traffic_event` | One row per 4xx or 5xx response, and per list response that came back empty right after a create in the same scope. It holds the principal kind and ID, route template, status, duration and, if the handler set one, a short reason code. | `API_TRAFFIC_EVENT_RETENTION_DAYS`, default 30, never less than 7 |

A *principal kind* is the type of caller, such as a user session or an API key.

Only route templates such as `/api/v1/flows/{flow_id}` are stored. Raw paths,
query values, headers and bodies are never stored. Requests that match no
route are stored as `<unmatched>`.

Recording happens outside the restricted CI middleware, so CI requests that the
middleware rejects are counted too. Records are collected in memory on the
request path and written in one batch every `API_TRAFFIC_FLUSH_SECONDS`
(default 10). Replicas write rollups in a consistent key order to avoid
deadlocks on shared minute rows. After a failed flush the recorder restores
the batch within its memory bounds. It drops the batch after three consecutive
failures. The failure log includes the exception type, PostgreSQL SQLSTATE
when available, attempt number, batch sizes and records dropped during that
attempt. A failed request can contribute both a rollup count and an event.
Check for SQLSTATE `40P01` when investigating deadlocks.

`API_USAGE_LOGGING_ENABLED=false` turns this recording off, together with the
older per-request usage rows.

### Expected volume

A client that polls one route 27 times a minute creates at most one rollup row
per minute for that series. That is 1,440 rows a day instead of 38,880 request
rows, or at most 43,200 rows in 30 days instead of about a million. Each other
combination of principal kind, method, route and status class adds at most one
row per minute while it is active. Each error adds one row.

## Check one account's health

Use the API or the CLI:

```bash
curl -H "Authorization: Bearer $PRELOOP_API_KEY" \
  "https://preloop.example.com/api/v1/operator/accounts/<account-id>/health?since=2026-12-01T00:00:00Z"
preloop accounts health <account-id> --since 24h
preloop accounts health <account-id> --json
```

The window is at most 31 days. The default is the last 24 hours. The result
contains:

- failed flow executions per failure category, with the first execution of
  each;
- successful executions with zero tool calls, and with zero model requests (a
  model request is any gateway call linked to the execution, failed or not;
  older runs may undercount native tool activity);
- API routes that answered 4xx or 5xx at least twice, and the individual
  error responses grouped by status, principal kind and reason code;
- list responses that came back empty right after a create in the same scope;
- gateway upstream errors (the `network` and `upstream_*` classes) per
  provider and error class. Client cancels, budget limits and hosted credit
  limits do not count as upstream errors.

Only categories, counts, IDs, route templates and Preloop's own codes are
returned. Prompts, outputs, raw error text and provider error bodies never are.

Only installation superusers can call this route. Keys bound to a flow
execution, runtime session or managed agent are refused even when their owner
is a superuser. Restricted CI keys never reach the route.

## Clean up run-scoped API keys

Flow executions and runtime sessions create their own API keys. The normal
end-of-run steps revoke them. A run that ended another way (a crash or a
recovery sweep, for example) can leave its key active after it expires.

A maintenance pass deactivates active keys that:

- are bound in their `context_data` to a flow execution or runtime session that
  has ended, or
- have expired.

It never touches keys that a person created (they have neither binding) or
long-lived managed agent credentials. Key names are never used as evidence.
To let a run finish flushing its data, the pass skips executions that ended
less than five minutes ago and runtime sessions that ended less than an hour
ago.

The pass runs every hour as the `deactivate_ended_run_keys` task. To run it by
hand:

```bash
python -m preloop.services.run_key_maintenance                 # dry run: counts only
python -m preloop.services.run_key_maintenance --apply         # deactivate
python -m preloop.services.run_key_maintenance --account-id <uuid> --batch-size 500 --max-batches 20
```

Each applied batch writes one `run_keys_deactivated` audit row per account,
with the key IDs and the count per reason (`expired`, `execution_ended`,
`session_ended`). The output shows counts only.

## Clean up unverified sign-ups

Registration creates an account before the email address is verified. The same
hourly `deactivate_ended_run_keys` task looks for self-registered accounts that
were never used and, if enabled, deletes them. An account qualifies only when
all of these are true:

- it was created more than `UNVERIFIED_SIGNUP_MAX_AGE_DAYS` days ago (default
  `7`, minimum `1`);
- its only member never verified their address and never signed in (failed
  sign-ins do not count as use);
- it has no billing customer and no parent or child accounts, and it is not
  listed in `OPERATOR_ACCOUNT_IDS`;
- nothing else in the database points at the account, its member or the
  member's identity. That means no API key, agent, tracker, flow, session,
  passkey, single sign-on link or any other row beyond the defaults that
  registration writes. Foreign keys are read from the live database, so tables
  added by plugins count too.

| Variable | Default | Meaning |
|---|---|---|
| `UNVERIFIED_SIGNUP_CLEANUP` | `dry-run` | `dry-run` logs the counts and changes nothing. `apply` deletes. `off` skips the pass. |
| `UNVERIFIED_SIGNUP_MAX_AGE_DAYS` | `7` | Minimum account age in days |

`apply` needs an account to hold the audit trail. Each batch writes one
`unverified_signups_deleted` audit row, with the deleted account IDs, in the
first account listed in `OPERATOR_ACCOUNT_IDS`. If that variable is empty, the
pass runs as a dry run and logs why.

Before it deletes a batch, the pass locks and checks each account again, so an
account that was verified or signed in since the scan is kept. One pass reads
at most two batches of 100 accounts. To run it by hand:

```bash
python -m preloop.services.unverified_signup_cleanup                 # dry run
python -m preloop.services.unverified_signup_cleanup --apply
python -m preloop.services.unverified_signup_cleanup --max-age-days 14 --batch-size 100 --max-batches 5
```

Self-hosted installs keep the default dry run, which deletes nothing.

## Understand flow delete refusals

When `DELETE /api/v1/flows/{id}` is refused, the response has an
`X-Preloop-Delete-Blocker` header:

- `built_in_preset` on a 403, for a built-in preset;
- `active_executions`, `references` or `reference_race` on a 409.

Preloop also writes a `flow_delete_refused` audit row. Its `details.reason_code`
holds the same code, with IDs and counts but no names. The traffic event for
the 409 holds the code too.

## Related

- [Audit delivery and recovery](audit-outbox.md)
- [Rate limiting](rate-limiting.md)
- [Gateway activity storage](gateway-activity-storage.md)
