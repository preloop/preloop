# preloop.models

Editions: Preloop (open source). Contributor documentation for this repository.

`preloop.models` is the data layer: SQLAlchemy, Pydantic, CRUD, and Alembic. This chapter covers models, PostgreSQL + PGVector, the schema, and backend project layout.

## preloop.models (`./backend/preloop/models`)
*   **Purpose:** Data modeling and database interaction layer.
*   **Current Agent/Model Shape:** `AIModel` remains the durable flat row for provider, model identifier, endpoint, and credential reference, while `ManagedAgentAIModelBinding` carries explicit per-agent config slots and primary/default selection.
*   **Deferred Normalization:** Full provider-profile normalization is intentionally deferred until agent UX and policy semantics for many-model agents stabilize; the current migration keeps compatibility fields and avoids a broader schema split.
*   **Cost Analytics Shape:** `ApiUsage` records the measured usage event. Account-scoped pricing metadata should be stored separately from `AIModel` so the same provider/model can have different cost estimates per account, contract, currency, effective date, or self-hosted deployment. Credits, promotions, invoice-grade adjustments, and chargeback rules belong in Enterprise plugin models.
*   **Technology:** SQLAlchemy for ORM, Pydantic for data validation/schemas.
*   **Database:** Defines schema for PostgreSQL, including tables for organizations, projects, issues, embeddings, etc.
*   **Vector Store:** Integrates with PGVector for storing and querying issue embeddings.
*   **Operations:** Provides CRUD (Create, Read, Update, Delete) functions for all database entities.
*   **Migrations:** Uses Alembic for database schema evolution.

## Backend Project Structure

The backend codebase is organized to separate concerns between the data models, synchronization logic, and the API server.

*   **`backend/preloop/models/`**:
    *   **`models/`**: SQLAlchemy models defining the database schema (e.g., `issues.py`, `projects.py`).
    *   **`schemas/`**: Pydantic models for data validation and API I/O.
    *   **`crud/`**: Database access operations (Create, Read, Update, Delete).
    *   **`db/`**: Database connection and session management.
    *   **`alembic/`**: Database migration scripts.

*   **`backend/preloop/sync/`**:
    *   **`scanner/`**: Core logic for polling trackers and processing data.
    *   **`trackers/`**: Client implementations for issue trackers (Jira, GitHub, GitLab, Azure DevOps, Bitbucket Cloud, Bitbucket Data Center).
    *   **`services/`**: Long-running services, including the NATS worker (`nats_worker.py`), flow schedules and the event bus.
    *   **`tasks.py`**: Task definitions consumed by the worker.

*   **`backend/preloop/api/`**:
    *   **`endpoints/`**: API route definitions grouped by resource.
    *   **`auth/`**: Authentication logic and router.
    *   **`app.py`**: FastAPI application entry point.

## Database (PostgreSQL + PGVector)
*   **Role:** Central data store for metadata and vector embeddings.
*   **Managed by:** `preloop.models` module.
*   **Key Features:** Relational data storage, efficient vector similarity search via PGVector.

## Database Schema (Managed by preloop.models)

The detailed schema is defined using SQLAlchemy models within the `preloop.models` directory. Key tables include:

*   **Organizations:** Stores organization metadata, settings, and potentially user associations.
*   **Projects:** Contains project details, tracker configurations (type, API URL, credentials), and links to organizations.
*   **Trackers:** Holds specific tracker instance details and encrypted credentials.
*   **Issues:** Stores core issue data (ID, title, description, status, labels, etc.) synchronized from trackers.
*   **Issue Embeddings:** Contains vector embeddings (using PGVector `vector` type) linked to issues, used for similarity search.
*   **Session search corpus:** `session_search_document`, `session_embedding_setting` and `session_saved_search`. See [Session search corpus](#session-search-corpus) below.
*   **Session summaries:** `session_summary_setting`, one optional row per account: the switch, the chosen model, and the count and reason of failures in a row. See [Automatic session summaries](gateway.md#automatic-session-summaries).
*   **Extension risk checks:** `extension_risk_check`, one row per account, extension kind, content hash, approved hash and check version. Encrypted findings, and the queue of open checks. See [Risk check of extension text](discovery.md#risk-check-of-extension-text).
*   **Users:** Account-scoped identity. `user.auth_generation` (integer, default 0) is stamped on JWTs as `gen` and incremented by `POST /auth/sessions/revoke-all` so every outstanding access and refresh token is rejected.
*   **CLI sessions (`cli_session`):** One row per CLI login (user, created, `last_seen_at`, user agent, host name, `revoked_at`). CLI JWTs carry the row id as `sid`; the refresh token's `jti` must match `refresh_jti`. Revoking the row rejects that login's tokens only.
*   **Review publication receipts (`review_publication_receipt`):** One row per pull request review the code host accepted during a flow run, written by the MCP `update_pull_request` tool (account, execution, provider, repository, PR, head SHA when reported, action, provider review id). The review publication gate reads it; see [flows](flows.md#review-publication-receipts).
*   **Other Metadata:** Tables for comments, API keys, etc., as needed.

Schema migrations are managed using Alembic within `preloop.models`.


## Reading one runtime session

`preloop.services.session_summary_read` reads the session and its usage in
the caller's transaction. The session CRUD layer checks the account and
private session ancestry before joining usage and flow metadata. A missing
or hidden session returns the same 404. The read neither commits nor starts
a separate database session.

- Explorer routes authorize the reader and pass the cost decision to
  `read_session_report`. The report carries the projected summary and the
  history bounds for related reads. Interactions and timeline entries retain
  their own ordering and pagination.
- Optimization checks the reporting window again after reading its internal
  usage inputs. A change in the plan can deny analysis.
- Session controls check the action permission first. They can still operate
  on sessions outside the reporting window. The session end response uses
  the operator's cost permission. Broadcasts always withhold spend.

Session CRUD owns lifecycle writes, gateway accounting records usage, and
flow CRUD owns flow definitions. Account deletion cascades to sessions and
flows. Usage rows can survive with null account, session, flow or execution
references. An empty usage history does not establish a known price.

## Keep database work off the event loop

Keep synchronous CRUD and password/credential work off the API event loop.
Synchronous FastAPI handlers and dependencies already execute in workers. Async
callers can use `preloop.api.loop_safety.run_db_off_loop` for a complete, sequential
unit of database work. Do not let cancellation close a session while that worker
still uses it: the helper drains the worker before propagating cancellation,
including repeated asyncio cancellation and AnyIO cancellation scopes. Provider
calls must have their own I/O timeout because draining can exceed a coroutine
deadline.

When one session is used in several steps, pass `session=` to every step after
the first. The session then holds a connection, and the shared workers may all be
waiting for one: such a step gets its own permit, so it can finish and give the
connection back. Never move a follow-up query to a worker without it.

Code that still queries on the loop cannot freeze it: when the general
synchronous pool is full, `RequestQueuePool` fails such a checkout at once with
the usual pool timeout error (a retryable `503`) and logs the caller as
`Database checkout refused on the event loop`. Worker threads wait as before.
`backend/tests/api/test_loop_checkouts.py` fails when a covered path checks out
a connection on the loop thread; extend it when moving another path.

Avoid keeping database connections while waiting for a human. Native permission
checks resolve authentication into immutable scalar fields in a worker-owned
session, close that session, then await the approval. Read response DTOs while
their session is open; an ORM object that survives rollback can have expired
attributes even when `expire_on_commit=False`.

Account halt/admission and artifact quota transactions use PostgreSQL
`FOR NO KEY UPDATE`. This still excludes competing owners while allowing the
`KEY SHARE` foreign-key checks performed by independent child audit and usage
inserts. This choice assumes the transaction does not change the referenced
account identity. Other row locks protect distinct invariants and must not be
weakened mechanically. Heartbeats and operator lifecycle transactions both
update the managed-agent row before the runtime-session row.

OAuth credential refresh must serialize single-use refresh tokens. Its CRUD
helper reloads the locked row with `populate_existing` so an earlier identity-map
read cannot win over a peer's committed rotation. If rotation is no longer needed,
only the helper's savepoint is rolled back to release its new lock, leaving
caller work uncommitted and intact. A necessary refresh retains exclusion through
the existing rotation transaction; its provider request has a bounded timeout.

Use independent PostgreSQL sessions and bounded lock timeouts to test lock
compatibility and ordering. Include a live event-loop task in blocking-I/O and
cancellation tests; mock-only session tests do not exercise these failure modes.
Monitor lock waiters, transaction age, pool checkout pressure, and event-loop
latency separately from CPU and memory. Increasing a pool cannot resolve a lock
cycle.

HTTP model gateway generation routes explicitly own their database session.
OpenAI Chat/Responses, Anthropic Messages and Gemini generation release each
preparation transaction before ordinary provider calls, stream reads, retry
backoffs, policy detector work and approval waits. Model/auth scalar values and
credential relationships are materialized before detachment. Preparation writes
are committed rather than silently discarded. Later policy and usage work opens
fresh transactions; accounting always closes its transaction in cleanup. Internal
replay/optimization callers default to caller-owned sessions and retain their
existing transaction contract; they must manage their own external-I/O boundary.

OAuth refresh remains an intentional exception: single-use token rotation holds
its secret-row lock across the existing bounded 30-second refresh HTTP call and
commits the rotated grant before releasing. It runs in the gateway worker using
the same session, so this does not reserve an additional request connection.
Removing the lock would allow concurrent refreshes to invalidate the grant.

A nested runtime summary preserves its caller's usage/session scalar values
across its own provider wait. Summary schema introspection reuses the session's
current checkout instead of attempting to reserve a second pool connection.
Stream teardown closes the source iterator and flushes deferred bookkeeping in
a cancellation-protected worker, including ASGI 2.3 immediate disconnect after
the final body. It drains any active synchronous stream pull before closing the
iterator; cancellation can therefore wait for the existing upstream read timeout.
The terminal body is still sent before deferred success accounting. Gemini closes
its nested stream explicitly so partial usage is recorded before request cleanup.


## Diagnose held database connections

Request sync and async engines enable `DB_POOL_HOLD_DIAGNOSTICS=true` by default.
Each API and dedicated gateway process observes its own engines; the separate
health engine is excluded. Set the flag to `false` and restart to disable listener
installation and callsite capture. `DB_POOL_HOLD_STACKS=true` increases acquisition
signatures from three to eight application frames; the walk stops after 64 frames,
including SQLAlchemy greenlet parents for async callers.

The existing pool monitor warning includes the five oldest active holds with
monotonic durations and sanitized package-relative file/function/line identities.
Callsites are sampled only from half capacity onward. The separate
`oldest_attributed` list includes up to five sampled active holds, so early
unsampled acquisitions cannot hide the available callsite evidence.
At most 128 active holds are retained per engine. No SQL, parameters, source lines,
locals, credentials, account identifiers, frame objects or DBAPI connections are
captured. Metadata is removed on checkin, invalidation, close and detach; engine
disposal clears it and rebinds tracking to the replacement pool.

A saturated pool also retains at most five completed holds that lasted at least
five seconds and spanned saturation, for at most five minutes. This lets the next
monitor tick report acquisition evidence when an event-loop stall hid the active
incident. Warnings retain the existing monitor interval (30 seconds by default);
there is no extra watchdog or per-checkout log. `DB_MONITORING_ENABLED=false` stops
periodic monitoring; disable the diagnostics flag separately to stop collection.

These signatures identify where a connection was acquired, not its current wait
stack or a proven incident cause. Collection is bounded and best effort. Missing
frames or untracked checkouts do not establish that a path released its connection.

## Session search corpus

`session_search_document` stores one chunk of one already-persisted source row,
account-scoped, with a stored tsvector. Keyword writes ride the source
transaction. Vectors live on the same row (`embedding`, `embedding_model`,
`embedded_at`) and are filled later by a capped worker. `session_embedding_setting`
is one row per account, off by default; enabling names the provider, model and
https endpoint, and `scope` says how much of a session is embedded
(`summaries_only`, the default, or `full`). The shared `SESSION_EMBEDDING_API_KEY` is sent only to URLs on
`SESSION_EMBEDDING_API_KEY_BASE_URLS`.

Reads go through `POST /api/v1/runtime-sessions/search`. `keyword` ranks on the
tsvector alone and touches no provider. `semantic` and `hybrid` embed the query
under the same opt-in, kill switch and daily cap as the worker, and fuse the two
candidate lists with reciprocal rank fusion (`RRF_K = 60`, both weights `1.0`,
ties broken on session id). A query is only ever compared with vectors carrying
its own `embedding_model`, so a model change degrades to keyword rather than
scoring across two spaces. Query vectors are cached per process for a short
window, keyed by a digest of account, model identity and query, so paging a
result set does not re-embed it.

`GET /api/v1/runtime-sessions/{id}/similar` reads the same rows with no query
text. A session is compared by a stride sample of its own `clear` chunks
against the corpus in its own model's space, with no provider call and no
spend, so an account at its daily cap still gets an answer. Sessions are
ranked on their best matching passage with a small credit for matching in more
than one place, and every limit that applied (nothing embedded, no comparable
session, sampling, a time window) is named in the degraded block. The
decisions behind it are in [Similar sessions](similar-sessions.md).
