# Real-Time Communication

Editions: Preloop (open source). Contributor documentation for this repository.

Preloop pushes live updates to the browser over one WebSocket per client. The
client subscribes to named topics, and the server sends each message only to
connections subscribed to its topic. This page covers that topic routing and how
account events reach it.

## How topic routing works

`WebSocketManager` (`backend/preloop/services/websocket_manager.py`) owns the
open connections:

- Each connection belongs to one account. Broadcasts are filtered by account.
- A client subscribes or unsubscribes per topic. Only topics listed in
  `ACCOUNT_REALTIME_TOPICS` (`backend/preloop/services/account_realtime.py`) are
  accepted; unknown topics are refused.
- A connection with no subscriptions receives every topic for its account.
- A socket attached to one session uses a `SessionStreamFilter`, which also
  hides approval messages the viewer may not see.

Topics include `flow_executions`, `approvals`, `activity`, `runtime_sessions`,
`managed_agents`, `agent_control`, `gateway_activity`, `budget_health`, `audit`,
`runners`, `activity_metrics`, `presence`, `code_activity` and
`session_progress`. The constant in `account_realtime.py` is the full list.

One socket per client keeps connection overhead low, and a new message type only
needs a new topic.

> **Preloop Cloud and Preloop Enterprise** add role-based access control (RBAC) and approval routes with quorum, escalations and AI gates. Contact sales@preloop.ai for more information.

## Slow WebSocket clients

After shared visibility checks, the NATS callback queues JSON broadcasts in
order for each matching connection. Each socket has one writer that rechecks
routing and recipient permissions before sending. Disconnecting discards its
queued frames. The limit per socket is 128 frames or 4 MiB of encoded JSON,
including the current frame. Overflow or a delivery taking over 10 seconds
closes that socket with code 1013. Clients should reconnect with backoff and
refresh state from history where available.

Session, run, audit, code activity and agent command events also follow the
account setting "Members can view other people's sessions". Each event names the
session, run or agent it shows, and the writer checks the recipient against it
before every send. A merge that names several flows needs access to each of them.
Approval events and agent status events are exempt. An event
with an id that cannot be read or checked is dropped.

For operations taking at least 100 ms, logs report shared visibility time
separately from queue wait, recipient authorization and socket write time.
Each log is limited to one sample per minute per manager.

### Testing the writer in isolation

`backend/preloop/services/_bounded_writer.py` schedules a single FIFO drain
until the queue is empty. It tracks item counts and encoded bytes, applies
a deadline to each delivery, and releases waiting callers on completion or
cancellation. `WebSocketManager` supplies the encoded size and callbacks. It
keeps the original recipient and stream identities, rechecks routing before
and after authorization, masks restricted fields and closes failed sockets.
Direct broadcasts wait for each recipient in turn. NATS callbacks schedule
all recipients before yielding. Log persistence runs independently.

From the repository root with Python 3.11 or later, run the writer tests
without site packages, application fixtures, PostgreSQL or NATS.

```sh
PRELOOP_DISABLE_TELEMETRY=true PYTHONPATH=backend python -S -m unittest backend/tests/services/test_bounded_writer.py
```

One local run took 0.10 seconds including interpreter startup on Python 3.14.
The same tests run under pytest alongside the manager and authorization tests.

## Execution log persistence

Account events and gateway execution events are encoded before submission to a
process-local realtime publisher. API, scheduler and worker startup attach its
single drain task to the event loop that owns the shared NATS client. Calls from
worker threads or other event loops enqueue bytes without waiting for NATS, so
gateway bookkeeping cannot hold a database connection during a forced flush on
the wrong event loop.

The publisher bounds pending work by both message count and payload bytes,
including in-flight messages and thread hand-offs. Each publish has a timeout;
shutdown drains within a deadline and rejects new work. Rejected messages and
publish failures are counted and logged. This is best-effort live delivery:
overflow, timeout or shutdown can lose a notification, while persisted activity
remains available through history reads. It does not replace durable task
publication or its JetStream acknowledgement.

Each API process receives realtime flow updates through Core NATS. A separate
`log-persisters` queue subscription assigns each log to one process for database
persistence. The `nats_consumer` in `websocket_manager.py` starts the log worker
before subscribing. Its persistence callback skips messages marked
`persisted: true` and accepts logs even when no sockets are connected.

`LogWriter` in `backend/preloop/services/_log_writer.py` owns the event loop's
queue of 10,000 entries and one active batch of at most 500 entries. These
limits leave payload bytes unbounded. Producers await queue capacity.
A 50 ms window gathers entries across event-loop ticks.
The worker runs the manager's synchronous write callback in a thread and
retains a failed batch across asynchronous retry delays.

The pinned nats-py client dispatches messages into each subscription's bounded
pending queue without awaiting that subscription's callback. One worker per
subscription invokes its callbacks serially. Waiting for log queue capacity
therefore pauses the `log-persisters` worker while the separate flow, account,
approval and admin realtime subscriptions continue processing. No per-message
producer tasks are created. If the persister's NATS pending buffer also fills,
the NATS client reports a slow-consumer error and drops that subscription's overflowing
messages; it cannot provide durable backpressure to publishers. This transport
limit is separate from retention of logs already accepted into the writer queue.

Database sessions exist only during a write attempt. The CRUD layer scrubs each
batch and inserts it with stable row IDs, so retrying after an ambiguous commit
response cannot duplicate the same accepted event. Pool checkout timeouts and
connection failures trigger bounded synchronous retry cycles followed by an
asynchronous delay. The writer retains the batch until the database recovers;
exhausting one retry cycle does not drop it. Known logs for deleted executions
are discarded, while non-retryable data errors still produce a loss alert.

On shutdown the consumer unsubscribes, gives accepted logs up to 10 seconds
to drain, then cancels and joins the worker. An active database write can
extend shutdown beyond that deadline. The writer retains unfinished batches
for a restart on the same event loop. A drain timeout reports both queued
and active counts. The queue and retained batch live in process memory.
A process exit, an outage that exceeds Core NATS client buffering or a failed
publish can still lose logs. Core NATS provides no durable acknowledgement or redelivery.
Restart-safe delivery requires a separate durable transport change. Limiting
writer concurrency reduces pool pressure but does not reserve capacity away
from API requests.

### Testing log persistence

Run the batching, retry and cancellation tests from the repository root
with Python 3.11 or later. These tests use no application fixtures or services.

```sh
PRELOOP_DISABLE_TELEMETRY=true PYTHONPATH=backend python -S -m unittest backend/tests/services/test_log_writer.py
```

Pytest also discovers these tests. The integration cases in
`test_log_persistence_lifecycle.py` and `test_log_persistence_backpressure.py`
exercise subscription callbacks, stalled sockets, saturation and shutdown.

## Execution snapshots and sequence domains

`/api/v1/ws/flow-executions/{execution_id}` authenticates the owning account,
subscribes to Core NATS, and flushes the subscription before reading the database.
It sends `connected`, then `snapshot`, then live events. The send gate prevents an
event received during the database read from overtaking the snapshot. Snapshot
fields are `execution_id`, `flow_id`, `status`, `agent_session_reference`,
`start_time`, `end_time`, `stop_requested_at`, `stop_confirmed_at`, `seq`,
`lifecycle_seq`, and `sequence_domain`. Datetimes are ISO strings; absent values
are null. Lifecycle events at or below the snapshot watermark are superseded by
the authoritative state. Activity payloads are not contained in that snapshot:
queued log, gateway and tool events still pass through after the snapshot.

Every orchestrator, runner and model-gateway execution update allocates `seq`
through an atomic PostgreSQL upsert in the CRUD layer. The independent
`execution_realtime_cursor` row avoids contention with business writes on the
execution row. `seq` is an **allocation order**, not database state version,
delivery order, durable acknowledgement or proof of authenticated completion.
Publishers can deliver out of order; failures after allocation leave holes.
Cursors survive worker restarts and are scoped to an execution, never an account.
Deploy migration `20261120_execution_realtime_seq` before the new publishers.
During a rolling deployment, old publishers can still emit unsequenced events.
If allocation is unavailable, publishers preserve best-effort delivery with an
explicit unsequenced `resync_required` marker instead of fabricating a cursor or
dropping a log notification. The console coalesces recovery and admits at most
one recovery request group per two seconds, including ongoing gap bursts.

For recovery, GET `/api/v1/flow-executions/{execution_id}/lifecycle` reads state
and allocation watermarks in one authorized database statement. Keep the largest
seen sequence and coalesce a refresh after a jump greater than one. Suppress
older lifecycle state, but do not discard unseen activity solely because its
sequence is below a snapshot watermark. The console tracks the most recent
4,096 activity sequences for duplicate suppression and merges retained logs,
bounded gateway metadata and tool activity during recovery. Overlapping log
pages are deduplicated while their pagination offset advances by stored rows
read. Runner log broadcasts and stored-log responses share `log_id`, the stable
persisted row ID, so deduplication survives the `line`/`message` payload difference
and storage/publish timestamp differences. Distinct row IDs preserve identical
consecutive lines. Legacy sources without a shared ID remain best-effort; the
console does not collapse them by text alone. Discard a late snapshot whose cursor is below the local cursor.
The console refreshes on initial subscription and reconnection as well. Core
NATS provides no durable replay; a missed final event with no later sequence
cannot itself announce a gap. Consumers needing eventual terminal state must
also perform a bounded authoritative status check after their idle deadline.
A socket event does not substitute for the separately authenticated terminal
webhook or validated result read.

Console pages with live data use `onLiveReturn` from
`frontend/src/utils/live-return.ts` to read again after a gap. It calls the page
once after a lost connection is back, and when a tab that was hidden for at least
30 seconds is opened. The call waits a random part of three seconds, because every
open console reconnects at once after a deploy, and comes at most every ten
seconds while a connection keeps dropping. The read must take the path of the
page's live messages, so that scroll, selection and typed text stay. Do not add a
separate `onStateChange` listener for this.

### Bounded flow lifecycle startup

For clients with a small parser limit, use
`/api/v1/ws/flows/{flow_id}/lifecycle`. This endpoint authorizes `view_flows` and
account ownership before subscription, and rechecks permission before sending
lifecycle data. It does not register for unified account broadcasts. It filters
both account and flow before projecting an allowlist of lifecycle scalars. Logs,
results, prompts, tool arguments and fleet context never enter an outgoing
frame. Every outgoing lifecycle frame is at most 8,192 UTF-8 bytes; an unusually
large scalar projection becomes an explicit `resync_required` invalidation.

The broker subject carries every account's updates, logs included. The socket
discards what its flow does not need as it arrives and authorizes and sends the
rest separately, so a slow delivery does not keep unrelated output in memory. If
the broker client still drops a message, or the viewer falls too far behind, the
viewer gets a `status_update` with `resync_required`, the `execution_id` and no
`seq`. A dropped message of another flow is not announced. If the socket cannot
tell whose message was lost, it closes with code 1011; reconnect and refresh.
Such a recovered overflow is logged as a warning (`consumer_family=flow_lifecycle`).
An overflow of any other consumer is logged as an error.

Wait for `connected` with `stream: lifecycle`, then trigger that flow. No trigger
or inference occurs merely by connecting. Send text `ping` at least every 30
seconds to keep the idle connection alive. The startup stream has no historical
execution enumeration; use the execution returned by the trigger for subsequent
snapshot reads. Account/flow IDs missing from a publisher event fail closed.

This filtered stream exposes `lifecycle_seq` as `seq`, with
`sequence_domain: lifecycle`. Only lifecycle event allocation advances that
counter. Intentionally suppressed log/tool/model events therefore create no
false gaps. Recover using the same GET endpoint with
`?sequence_domain=lifecycle`; never compare cursors from different domains.

The general `/ws/unified` remains useful for the console: authenticate, send
`{"type":"subscribe","topic":"flow_executions"}`, wait for its subscription
acknowledgement, then trigger. That stream is account-wide and has no small-frame
guarantee. Client-side filtering cannot prevent an oversized frame from reaching
the parser; bounded automation clients should use the flow lifecycle endpoint.

## Related pages

- [Frontend](frontend.md): how console views consume these topics.
- [Flows](flows.md): the executions behind `flow_executions` events.
- [Tool configuration and approvals](approvals.md): the source of `approvals` events.
