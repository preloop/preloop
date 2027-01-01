# ADR 0002 — Release realtime delivery with the API

Editions: Preloop (open source). Contributor documentation for this repository.

| | |
|---|---|
| Status | Proposed |
| Date | 2026-12-31 |
| Issue | [#3665](https://github.com/preloop/preloop/issues/3665) |

## Recommendation

Keep WebSocket delivery and execution log persistence in the API process.
Test the two writers independently. Keep session summaries behind a
tenant-scoped Python interface that uses the caller's database transaction.

The deployment already separates the API, gateway, sync workers and chat
worker. They use the same backend image. Start with the existing roles when
a workload needs more capacity. Check the database connection budget and
broadcast fan-out first. Each API replica subscribes to `account-updates.*`
when its first account socket connects and withdraws that subscription
after its last account socket disconnects. While active, a replica receives
events for all accounts and filters them locally.

## Ownership and failure behavior

| Component | Responsibility | Failure behavior |
|---|---|---|
| WebSocket manager | Own the Core NATS subscriptions, select local recipients, recheck access and mask costs before sending. | A missed live update can require a state refresh. |
| Socket writer | Order frames and bound pending work for one socket. | An overflow or delivery timeout closes that socket with code 1013. |
| Log writer | Batch accepted log entries and retain unfinished work for a retry on the owning event loop. | A process exit can lose uncommitted entries. The manager owns the persistence callback. |
| Session summary reader | Apply the caller's tenant, access and reporting rules through the shared CRUD layer. | A hidden session and a missing session have the same external response. |

The account update subscription is separate from the flow log subscription.
An idle console can still have execution logs to persist. The
`log-persisters` queue group distributes each message among subscribers.
Starting another group would duplicate delivery. Core NATS cannot replay
dropped messages. Clients should reconnect with backoff and refetch
persisted history where available.

The [realtime guide](../realtime.md) includes isolated writer tests.
Run integration tests for permission changes, cancellation, full queues
and persistence as well. The [session read contract](../data-model.md#reading-one-runtime-session)
keeps the existing joins and gives reporting, optimization and control
actions distinct access rules.

## Alternatives and evidence

Separate image tags would permit independent rollbacks. They also require
mixed-version tests and an owner for schema compatibility. A dedicated
realtime process would add a network contract, subscription handoff,
authorization refresh and a separate on-call responsibility. A language
change would also require reimplementing these behaviors.

A slow consumer alert identifies a subscription under pressure. It cannot
distinguish a blocked event loop from slow visibility checks or an arrival
burst. A smaller test selection says little about production contention.
The [component boundary pilot](https://github.com/preloop/preloop/issues/3659)
has yet to demonstrate that independent releases would prevent a failure
or shorten recovery.

## When to reconsider

Revisit this proposal if contention persists after tuning the existing
role, a coupled release blocks a necessary rollback, or one workload
repeatedly disrupts another. Compare similar traffic windows. Separate
account updates from log persistence, and measure callback duration,
event-loop delay, pending messages and bytes, authorization time,
delivery age, 1013 closes and database batch latency. Include aggregate
memory across sockets and check whether clients successfully refetch.

Before a split, identify the owner of each write and the rollback owner.
Test both adjacent producer versions against both consumer versions.
Cover revoked permissions, tenant isolation, masked costs and missing
events. Apply compatible schema additions first.

Canary a bounded cohort with one delivery path per socket and a single
persistence group. Drain the outgoing owner during handoff. Stop on
any authorization discrepancy, lost or duplicated persisted rows, or a
sustained increase in slow consumers or overload closes. Restore the prior
image and routing, reconnect clients and verify history and live delivery.
Keep the compatible schema during rollback.
