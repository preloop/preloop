import asyncio
import json
import logging
import threading
import time
import uuid
from collections import deque
from contextlib import closing
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Dict, List, Optional, Set, Tuple
from collections.abc import Collection

from fastapi import HTTPException, WebSocket, WebSocketDisconnect
from nats.aio.client import Client
from nats.aio.msg import Msg
from sqlalchemy.exc import (
    IntegrityError,
    OperationalError,
    TimeoutError as SQLAlchemyTimeoutError,
)

from preloop.sync.services.event_bus import get_task_publisher
from preloop.sync.services.realtime_publisher import PERSISTED_FLAG
from preloop.models.db.session import get_db_session as get_db
from preloop.services.execution_event_cost import (
    Delivery,
    EventScope,
    ExecutionRecipient,
    delivery_scope,
)
from preloop.services.account_realtime import (
    ACCOUNT_REALTIME_TOPICS,
    ACCOUNT_TOPIC_PRESENCE,
    PRESENCE_PERSON_SUBJECTS,
)
from preloop.services.execution_visibility import without_live_usage
from preloop.services.realtime_visibility import matches_subject

from preloop.sync.tasks import notify_admins

if TYPE_CHECKING:
    from preloop.schemas.auth import TokenData
    from preloop.models.models import User

logger = logging.getLogger(__name__)

# Dictionary to hold loop-specific queues to prevent test runner cross-loop panics
_log_queues: dict[asyncio.AbstractEventLoop, asyncio.Queue] = {}
_log_batches: dict[asyncio.AbstractEventLoop, list[tuple[str, dict]]] = {}

# Limit the connections used by background log persistence.
# Only this many threads may hold a pooled DB connection for log writes at a
# time, so a burst of NATS logs cannot consume the whole QueuePool.
LOG_PERSIST_MAX_CONCURRENCY = 1
_log_persist_semaphore = threading.BoundedSemaphore(LOG_PERSIST_MAX_CONCURRENCY)

# Bound each synchronous retry cycle; the async worker retains failed batches.
LOG_PERSIST_MAX_ATTEMPTS = 3
LOG_PERSIST_BASE_BACKOFF_SECONDS = 0.5
LOG_PERSIST_RETRY_SECONDS = 5.0
LOG_QUEUE_MAX_SIZE = 10_000
LOG_BATCH_MAX_SIZE = 500
LOG_BATCH_WAIT_SECONDS = 0.05
LOG_SHUTDOWN_DRAIN_SECONDS = 10.0

# Transient errors worth retrying: pool checkout timeouts (QueuePool limit
# reached) and dropped/failed connections. Anything else is a real bug and is
# not retried.
_RETRYABLE_DB_ERRORS = (SQLAlchemyTimeoutError, OperationalError)

# PostgreSQL SQLSTATE for foreign_key_violation. Logs can legitimately arrive
# for an execution row that no longer exists (e.g. the flow was deleted while
# an agent was still shutting down); those inserts fail this FK and must not
# be retried or escalated as data-loss alerts.
_FK_VIOLATION_PGCODE = "23503"


def _is_execution_fk_violation(exc: BaseException) -> bool:
    """Return True if ``exc`` is a foreign-key violation on a log insert."""
    if not isinstance(exc, IntegrityError):
        return False
    return getattr(exc.orig, "pgcode", None) == _FK_VIOLATION_PGCODE


def _strip_orphaned_logs(
    batch: List[Tuple[str, dict]],
) -> Tuple[List[Tuple[str, dict]], Dict[str, int]]:
    """Split a batch into entries with a live execution row and orphans.

    Checks execution existence once via the CRUD layer. Returns the surviving
    entries and a ``{execution_id: dropped_count}`` map for the orphans.
    """
    from preloop.models.crud import crud_flow_execution

    ids = {execution_id for execution_id, _ in batch}
    # Keep the generator alive until the operation finishes.
    with closing(get_db()) as sessions:
        db = next(sessions)
        try:
            existing = crud_flow_execution.existing_ids(db, list(ids))
        finally:
            db.close()

    surviving: List[Tuple[str, dict]] = []
    orphaned: Dict[str, int] = {}
    for execution_id, log_data in batch:
        if execution_id in existing:
            surviving.append((execution_id, log_data))
        else:
            orphaned[execution_id] = orphaned.get(execution_id, 0) + 1
    return surviving, orphaned


def get_log_queue() -> asyncio.Queue:
    """Returns the logging queue associated with the current running event loop."""
    loop = asyncio.get_running_loop()
    if loop not in _log_queues:
        _log_queues[loop] = asyncio.Queue(maxsize=LOG_QUEUE_MAX_SIZE)
    return _log_queues[loop]


def _write_log_batch(batch: List[Tuple[str, dict]]) -> None:
    """Write one batch of log records in a single transaction.

    Raises whatever the database layer raises; retry policy lives in the
    caller. DB access stays behind ``preloop.models.crud``.
    """
    from preloop.models.crud import crud_flow_execution_log

    with closing(get_db()) as sessions:
        db = next(sessions)
        try:
            crud_flow_execution_log.append_logs(db, batch)
        except Exception:
            try:
                db.rollback()
            except Exception:  # pragma: no cover - rollback is best-effort
                logger.warning("Rollback failed while aborting log batch")
            raise
        finally:
            db.close()


def _sync_batch_insert_logs(batch: list) -> bool:
    """Insert a batch of log records, retrying transient database failures.

    Pool exhaustion (``QueuePool limit ... reached``) and dropped connections
    are transient: the previous implementation dropped the whole batch on the
    first error, silently losing execution logs during load spikes. We now
    retry with exponential backoff, then return control to the async worker
    without discarding the batch.

    A semaphore bounds how many threads may hold a pooled connection for log
    persistence, so background writes cannot exhaust the pool that serves user
    requests and health checks.

    Args:
        batch: Sequence of ``(execution_id, log_data)`` pairs.

    Returns:
        True if the batch was persisted (entries for since-deleted executions
        are dropped by design and still count as handled), False if data was
        dropped due to an unexpected error.

    Raises:
        SQLAlchemyTimeoutError: Pool exhaustion persists after this retry cycle.
        OperationalError: The database remains unavailable after this retry cycle.
    """
    if not batch:
        return True

    # Stable IDs make a retry safe even if COMMIT succeeded before the
    # connection failed. Keep them in the retained batch across retry cycles.
    for _, log_data in batch:
        log_data.setdefault("_persistence_id", str(uuid.uuid4()))

    last_error: Optional[BaseException] = None
    attempts_made = 0
    fk_checked = False

    with _log_persist_semaphore:
        for attempt in range(1, LOG_PERSIST_MAX_ATTEMPTS + 1):
            attempts_made = attempt
            try:
                _write_log_batch(batch)
                if attempt > 1:
                    logger.info(
                        "Persisted batch of %d logs on attempt %d/%d",
                        len(batch),
                        attempt,
                        LOG_PERSIST_MAX_ATTEMPTS,
                    )
                return True
            except _RETRYABLE_DB_ERRORS as exc:
                last_error = exc
                if attempt == LOG_PERSIST_MAX_ATTEMPTS:
                    break
                backoff = LOG_PERSIST_BASE_BACKOFF_SECONDS * (2 ** (attempt - 1))
                logger.warning(
                    "Transient DB error persisting %d logs (attempt %d/%d), retrying in %.1fs: %s",
                    len(batch),
                    attempt,
                    LOG_PERSIST_MAX_ATTEMPTS,
                    backoff,
                    type(exc).__name__,
                )
                time.sleep(backoff)
            except IntegrityError as exc:
                last_error = exc
                # An FK violation usually means logs arrived for an execution
                # row that no longer exists (e.g. flow deleted while the agent
                # was shutting down). That is a known-orphan situation, not
                # data loss: check existence ONCE, drop the orphans with a
                # single structured warning, and persist whatever remains.
                if not _is_execution_fk_violation(exc) or fk_checked:
                    break
                fk_checked = True
                try:
                    batch, orphaned = _strip_orphaned_logs(batch)
                except Exception as check_error:
                    last_error = check_error
                    break
                if not orphaned:
                    # FK violation but every execution exists: not the orphan
                    # case — fall through to the loud drop path.
                    break
                logger.warning(
                    "Dropping %d log(s) for execution(s) no longer in "
                    "flow_execution (deleted while logs were in flight): %s",
                    sum(orphaned.values()),
                    ", ".join(
                        f"{execution_id} ({count} log(s))"
                        for execution_id, count in sorted(orphaned.items())
                    ),
                )
                if not batch:
                    return True
                # Retry immediately with the surviving entries only.
                continue
            except Exception as exc:  # non-retryable: fail fast
                last_error = exc
                logger.error(
                    "Non-retryable error persisting batch of %d logs: %s",
                    len(batch),
                    type(exc).__name__,
                )
                break

    if isinstance(last_error, _RETRYABLE_DB_ERRORS):
        raise last_error

    # Non-retryable errors are dropped and reported.
    logger.error(
        "Dropping batch of %d logs after %d attempts: error_type=%s",
        len(batch),
        attempts_made,
        type(last_error).__name__,
    )
    try:
        notify_admins(
            subject="[Preloop Alert] NATS Log Persistence Failed",
            message=(
                f"A batch of {len(batch)} logs failed to persist to the database "
                f"after {attempts_made} attempt(s) and were dropped. "
                f"Error: {last_error}"
            ),
        )
    except Exception as alert_err:
        logger.error(
            f"Failed to send admin notification for dropped logs: {type(alert_err).__name__}"
        )
    return False


async def _log_writer_worker() -> None:
    """Persist coalesced batches, retaining them throughout transient outages."""
    queue = get_log_queue()
    try:
        while True:
            loop = asyncio.get_running_loop()
            batch = _log_batches.get(loop)
            if batch is None:
                batch = [await queue.get()]
                _log_batches[loop] = batch
            # Coalesce logs arriving on separate loop ticks without checking out a
            # connection. Busy streams fill the batch immediately.
            deadline = asyncio.get_running_loop().time() + LOG_BATCH_WAIT_SECONDS
            while len(batch) < LOG_BATCH_MAX_SIZE:
                try:
                    batch.append(queue.get_nowait())
                except asyncio.QueueEmpty:
                    remaining = deadline - asyncio.get_running_loop().time()
                    if remaining <= 0:
                        break
                    try:
                        batch.append(await asyncio.wait_for(queue.get(), remaining))
                    except asyncio.TimeoutError:
                        break

            while True:
                try:
                    write_task = asyncio.create_task(
                        asyncio.to_thread(_sync_batch_insert_logs, batch)
                    )
                    try:
                        await asyncio.shield(write_task)
                    except asyncio.CancelledError:
                        # Cancelling to_thread does not stop its transaction. Join
                        # it before letting shutdown finish or another writer start.
                        try:
                            while not write_task.done():
                                try:
                                    await asyncio.shield(write_task)
                                except asyncio.CancelledError:
                                    # A second shutdown cancellation still must
                                    # not abandon the database worker thread.
                                    continue
                            write_task.result()
                        except _RETRYABLE_DB_ERRORS:
                            logger.error(
                                "Shutdown interrupted persistence; %d logs remain unpersisted",
                                len(batch),
                            )
                        else:
                            for _ in batch:
                                queue.task_done()
                            _log_batches.pop(loop, None)
                        raise
                    break
                except _RETRYABLE_DB_ERRORS as exc:
                    logger.warning(
                        "Log persistence delayed; retaining %d logs (%d queued), retrying in %.1fs: %s",
                        len(batch),
                        queue.qsize(),
                        LOG_PERSIST_RETRY_SECONDS,
                        type(exc).__name__,
                    )
                    # No worker thread or database connection is held while waiting.
                    await asyncio.sleep(LOG_PERSIST_RETRY_SECONDS)
            for _ in batch:
                queue.task_done()
            _log_batches.pop(loop, None)
    except asyncio.CancelledError:
        pending = _log_batches.get(asyncio.get_running_loop(), [])
        if pending:
            logger.warning(
                "Log writer stopped with %d in-flight and %d queued logs; "
                "retained for restart on this event loop, lost if the process exits",
                len(pending),
                queue.qsize(),
            )
        raise


async def persist_flow_update(data: dict) -> bool:
    """Queue one flow-updates message for storage unless it is already stored.

    Args:
        data: Decoded flow-updates message.

    Returns:
        True when the message was queued for persistence.
    """
    execution_id = data.get("execution_id")
    if not execution_id or data.get(PERSISTED_FLAG) is True:
        return False
    await persist_execution_log(execution_id, data)
    return True


async def persist_execution_log(execution_id: str, log_data: dict) -> None:
    """Queue a log, applying backpressure when the in-memory backlog is full.

    NATS runs each subscription's callbacks in its own worker. Waiting here
    pauses only the persister, not the client reader or realtime subscriptions.
    """
    from preloop.services.execution_realtime import persistence_entry

    await get_log_queue().put(persistence_entry(execution_id, log_data))


@dataclass(frozen=True)
class SessionStreamFilter:
    """What one session-attached socket may receive (#1149).

    The account filter in :meth:`WebSocketManager.broadcast_json` still runs
    first; this narrows an account's events to one session, or to one flow
    execution, and withholds approval payloads from a viewer who cannot read
    approvals.
    """

    runtime_session_id: str
    execution_id: Optional[str] = None
    approvals_visible: bool = False

    def accepts(self, data: dict, topic: Optional[str]) -> bool:
        """Return whether ``data`` belongs to the attached session."""
        if topic == "approvals" and not self.approvals_visible:
            return False
        payload = data.get("payload")
        payload = payload if isinstance(payload, dict) else {}
        for value in (
            data.get("runtime_session_id"),
            payload.get("runtime_session_id"),
        ):
            if value is not None and str(value) == self.runtime_session_id:
                return True
        if self.execution_id is None:
            return False
        for value in (
            data.get("execution_id"),
            payload.get("execution_id"),
            payload.get("flow_execution_id"),
        ):
            if value is not None and str(value) == self.execution_id:
                return True
        return False


@dataclass
class RevocableConnection:
    """A JWT socket, kept separately from the account broadcast registry."""

    websocket: WebSocket
    token_data: "TokenData"
    task: asyncio.Task[None] | None = None


# Include the frame in flight. One slow connection must not retain an
# unbounded number of small notifications or large gateway snapshots.
OUTBOX_MAX_MESSAGES = 128
OUTBOX_MAX_BYTES = 4 * 1024 * 1024
DELIVERY_TIMEOUT_SECONDS = 10.0


@dataclass
class _Frame:
    data: dict
    account: str | None
    topic: str | None
    scope: EventScope
    encoded: str
    public: dict
    queued_at: float
    masked: str | None = None


@dataclass
class _Pending:
    frame: _Frame
    recipient: ExecutionRecipient | None
    stream: SessionStreamFilter | None
    done: asyncio.Event | None


@dataclass
class _Outbox:
    pending: deque[_Pending] = field(default_factory=deque)
    size: int = 0
    worker: asyncio.Task[None] | None = None

    def discard(self) -> None:
        """Release direct callers whose frames were withdrawn."""
        for item in self.pending:
            if item.done is not None:
                item.done.set()
        self.pending.clear()


class WebSocketManager:
    """
    Manages WebSocket connections for real-time updates with account-based filtering.
    """

    def __init__(self) -> None:
        self.active_connections: Dict[str, WebSocket] = {}
        self.connection_accounts: Dict[str, str] = {}  # connection_id -> account_id
        self.approval_visibility: Dict[str, bool] = {}
        self.approval_recipients: Dict[str, str] = {}
        # connection_id -> may see other people's presence (view_users)
        self.presence_visibility: Dict[str, bool] = {}
        # connection_id -> authenticated user id, for the own-row exception
        self.connection_users: Dict[str, str] = {}
        self.execution_recipients: dict[str, ExecutionRecipient] = {}
        self.connection_topics: Dict[str, Set[str]] = {}  # connection_id -> topics
        # connection_id -> filter, for sockets attached to one session
        self.session_streams: Dict[str, "SessionStreamFilter"] = {}
        self._next_scope_log = 0.0
        self._next_delivery_log = 0.0
        self._outboxes: dict[str, _Outbox] = {}
        self._closing_tasks: set[asyncio.Task[None]] = set()
        self.revocable_connections: dict[str, RevocableConnection] = {}

    def watch_user_connection(
        self, websocket: WebSocket, user: "User", token: str | None
    ) -> str | None:
        """Watch an authenticated JWT without admitting it to any broadcast.

        API keys and machine credentials are deliberately never registered.
        An immediate recheck also closes the authentication/registration race.
        """
        from preloop.api.auth.jwt import decode_token
        from preloop.schemas.auth import TokenData

        if getattr(user, "_auth_api_key", None) is not None:
            return None
        claims = getattr(user, "_auth_token_data", None)
        if not isinstance(claims, TokenData):
            if not token:
                return None
            try:
                claims = decode_token(token)
            except HTTPException:
                return None
        # Track every JWT admitted by the endpoint, including legacy token
        # classes. Admission policy must never become a revocation exclusion.
        if claims.sub != str(user.id):
            return None
        connection_id = str(uuid.uuid4())
        connection = RevocableConnection(websocket, claims)
        self.revocable_connections[connection_id] = connection
        connection.task = asyncio.create_task(self._watch_revocation(connection_id))
        return connection_id

    async def unwatch_user_connection(self, connection_id: str | None) -> None:
        """Forget a socket and join its recheck task on every handler exit."""
        if connection_id is None:
            return
        connection = self.revocable_connections.pop(connection_id, None)
        if connection is not None and connection.task is not None:
            if connection.task is not asyncio.current_task():
                connection.task.cancel()
                # Preserve the caller's cancellation if disconnect interrupts the join.
                await asyncio.shield(
                    asyncio.gather(connection.task, return_exceptions=True)
                )

    async def _watch_revocation(self, connection_id: str) -> None:
        """Recheck on a clock independent of incoming WebSocket traffic."""
        from preloop.services import auth_revocation

        while connection_id in self.revocable_connections:
            await self._recheck_connection(connection_id)
            if connection_id not in self.revocable_connections:
                return
            await asyncio.sleep(auth_revocation.REVOCATION_RECHECK_SECONDS)

    async def _recheck_connection(self, connection_id: str) -> None:
        """Close one connection only after its current revocation check fails."""
        from preloop.services.auth_revocation import session_is_revoked

        connection = self.revocable_connections.get(connection_id)
        if connection is None:
            return
        try:
            revoked = await session_is_revoked(connection.token_data)
        except Exception:
            logger.warning("Live session revocation recheck unavailable")
            return
        if revoked and self.revocable_connections.get(connection_id) is connection:
            await self._close_revoked_connection(connection_id, code=4401)

    async def _close_revoked_connection(self, connection_id: str, *, code: int) -> None:
        """Withdraw broadcasts and the watcher before sending a bounded close."""
        connection = self.revocable_connections.pop(connection_id, None)
        if connection is None:
            return
        task = connection.task
        if task is not None and task is not asyncio.current_task():
            task.cancel()
        # Remove broadcast access before awaiting the peer's close frame.
        for broadcast_id, websocket in list(self.active_connections.items()):
            if websocket is connection.websocket:
                self.disconnect(broadcast_id)
        try:
            await asyncio.wait_for(
                connection.websocket.close(code=code, reason="Session revoked"),
                timeout=5.0,
            )
        except (RuntimeError, WebSocketDisconnect, OSError, asyncio.TimeoutError):
            logger.debug("Revoked WebSocket was already closed or unresponsive")
        finally:
            if task is not None and task is not asyncio.current_task():
                await asyncio.gather(task, return_exceptions=True)

    async def close_user_connections(
        self, user_ids: Collection[str], code: int = 4401
    ) -> None:
        """Close only the named users' registered JWT connections."""
        targets = set(user_ids)
        for connection_id, connection in list(self.revocable_connections.items()):
            if connection.token_data.sub in targets:
                await self._close_revoked_connection(connection_id, code=code)

    async def recheck_user_connections(self, user_ids: Collection[str]) -> None:
        """Handle a revoke hint without closing newer or SSO-exempt sessions."""
        targets = set(user_ids)
        for connection_id, connection in list(self.revocable_connections.items()):
            if connection.token_data.sub in targets:
                await self._recheck_connection(connection_id)

    async def connect(self, websocket: WebSocket) -> str:
        """
        Accepts a new WebSocket connection and returns a unique ID for it.
        For backward compatibility - no account filtering.
        """
        await websocket.accept()
        connection_id = str(uuid.uuid4())
        self.active_connections[connection_id] = websocket
        logger.info(f"New WebSocket connection {connection_id} established.")
        logger.info(f"Total active connections: {len(self.active_connections)}")
        return connection_id

    async def connect_with_account(self, websocket: WebSocket, account_id: str) -> str:
        """
        Accepts a new WebSocket connection with account ID for filtering.

        Args:
            websocket: WebSocket connection
            account_id: Account ID for filtering broadcasts

        Returns:
            connection_id: Unique identifier for this connection
        """
        connection_id = str(uuid.uuid4())
        self.active_connections[connection_id] = websocket
        self.connection_accounts[connection_id] = account_id
        logger.info(
            f"New WebSocket connection {connection_id} established for account {account_id}."
        )
        logger.info(f"Total active connections: {len(self.active_connections)}")
        return connection_id

    def subscribe(self, connection_id: str, topic: str) -> bool:
        """Subscribe one connection to a supported topic."""
        normalized_topic = self.normalize_topic(topic)
        if connection_id not in self.active_connections or normalized_topic is None:
            return False
        self.connection_topics.setdefault(connection_id, set()).add(normalized_topic)
        return True

    def unsubscribe(self, connection_id: str, topic: str) -> bool:
        """Unsubscribe one connection from a topic."""
        normalized_topic = self.normalize_topic(topic)
        if connection_id not in self.active_connections or normalized_topic is None:
            return False
        topics = self.connection_topics.get(connection_id)
        if not topics or normalized_topic not in topics:
            return False
        topics.remove(normalized_topic)
        if not topics:
            self.connection_topics.pop(connection_id, None)
        return True

    def get_subscriptions(self, connection_id: str) -> Set[str]:
        """Return the active subscriptions for one connection."""
        return set(self.connection_topics.get(connection_id, set()))

    @staticmethod
    def normalize_topic(topic: Optional[str]) -> Optional[str]:
        """Normalize and validate one subscription topic."""
        if not topic:
            return None
        normalized_topic = topic.strip()
        if normalized_topic in ACCOUNT_REALTIME_TOPICS:
            return normalized_topic
        return None

    @classmethod
    def resolve_topic(cls, data: dict) -> Optional[str]:
        """Resolve a routing topic from one outgoing message."""
        message_type = data.get("type")
        if isinstance(message_type, str) and message_type.startswith("approval_"):
            return "approvals"
        explicit_topic = cls.normalize_topic(data.get("topic"))
        if explicit_topic:
            return explicit_topic
        if not message_type:
            return None
        if message_type.startswith("runner_"):
            return "runners"
        if message_type == "activity_update":
            return "activity"
        if message_type in {
            "execution_started",
            "status_update",
            "agent_log_line",
            "execution_completed",
            "execution_failed",
            "model_gateway_call",
            "tool_call",
            "mcp_call",
            "tool_calls_update",
            "token_usage_update",
            "budget_update",
            "model_output",
            "agent_started",
            "agent_stopped",
            "connected",
        }:
            return "flow_executions"
        return None

    def _accepts_presence(self, connection_id: str, data: dict) -> bool:
        """Gate person and device presence like approvals (#1889).

        Agent subjects reach every connection on the account. A person or
        device subject reaches a connection that holds ``view_users``, or
        the connection of the person the event is about.
        """
        payload = data.get("payload")
        payload = payload if isinstance(payload, dict) else {}
        if payload.get("subject_type") not in PRESENCE_PERSON_SUBJECTS:
            return True
        if self.presence_visibility.get(connection_id, False):
            return True
        own = self.connection_users.get(connection_id)
        subject = str(payload.get("subject_id") or "")
        person = subject.split(":", 1)[0]
        return own is not None and own in {subject, person}

    def _accepts_topic(self, connection_id: str, topic: Optional[str]) -> bool:
        topics = self.connection_topics.get(connection_id)
        if not topics or topic is None:
            return True
        return topic in topics

    def disconnect(self, connection_id: str) -> None:
        """
        Disconnects a WebSocket and removes account association.
        """
        box = self._outboxes.pop(connection_id, None)
        if box is not None:
            # A reauthentication inside delivery can still be registering the
            # replacement socket. Release direct callers only after it returns.
            if box.worker is not None and box.worker is not asyncio.current_task():
                box.worker.cancel()
                # A task cancelled before its first step never runs its finally.
                box.worker.add_done_callback(lambda _: box.discard())
        if connection_id in self.active_connections:
            del self.active_connections[connection_id]
            logger.info(f"WebSocket connection {connection_id} closed.")

        if connection_id in self.connection_accounts:
            del self.connection_accounts[connection_id]
        self.approval_visibility.pop(connection_id, None)
        self.approval_recipients.pop(connection_id, None)
        self.presence_visibility.pop(connection_id, None)
        self.connection_users.pop(connection_id, None)
        self.execution_recipients.pop(connection_id, None)
        self.connection_topics.pop(connection_id, None)
        self.session_streams.pop(connection_id, None)

        logger.info(f"Total active connections: {len(self.active_connections)}")

    async def broadcast(self, message: str, account_id: str = None):
        """
        Broadcasts a message to connected clients, optionally filtered by account_id.

        Args:
            message: Message to broadcast
            account_id: If provided, only send to connections with matching account_id
        """
        if message.lstrip().startswith(("{", "[")):
            try:
                data = json.loads(message)
            except ValueError:
                return
            if isinstance(data, dict):
                await self.broadcast_json(data, account_id=account_id)
            return
        sent_count = 0
        for connection_id, connection in list(self.active_connections.items()):
            # If account_id is specified, only send to connections with matching account
            if account_id is not None:
                conn_account = self.connection_accounts.get(connection_id)
                if conn_account != account_id:
                    continue

            try:
                await connection.send_text(message)
                sent_count += 1
                logger.debug(f"Sent message to connection {connection_id}")
            except Exception as e:
                logger.warning(
                    f"Failed to send message to connection {connection_id}: {type(e).__name__}"
                )

        # Only log broadcast completion at debug level to avoid log spam
        if account_id and sent_count > 0:
            logger.debug(
                f"Broadcast complete: sent to {sent_count} connection(s) for account {account_id}"
            )

    def _count_account_connections(self, account_id: str) -> int:
        """Count connections currently bound to one account.

        Args:
            account_id: Account whose listeners should be counted.

        Returns:
            Number of active connections registered to ``account_id``.
        """
        return sum(1 for acc in self.connection_accounts.values() if acc == account_id)

    def _accepts_event(
        self,
        key: str,
        data: dict,
        account_id: str | None,
        topic: str | None,
    ) -> bool:
        """Check local routing only. A match never replaces authorization."""
        if account_id is not None and self.connection_accounts.get(key) != account_id:
            return False
        if not self._accepts_topic(key, topic):
            return False
        if topic == "approvals":
            if not self.approval_visibility.get(key, False):
                return False
            owner = data.get("consent_owner_id")
            if owner is not None or data.get("tool_name") == "owner_consent":
                if not owner or self.approval_recipients.get(key) != owner:
                    return False
        if topic == ACCOUNT_TOPIC_PRESENCE and not self._accepts_presence(key, data):
            return False
        stream = self.session_streams.get(key)
        return stream is None or stream.accepts(data, topic)

    async def broadcast_json(
        self,
        data: dict,
        account_id: str | None = None,
        *,
        wait_for_delivery: bool = True,
    ) -> None:
        """
        Broadcasts a JSON message to connected clients, optionally filtered by account_id.

        Args:
            data: Data to broadcast as JSON
            account_id: If provided, only send to connections with matching account_id
            wait_for_delivery: False for NATS callbacks to return after enqueue.
        """
        # Skip logging for high-frequency message types when no one is listening
        # to avoid log spam that can crash the pod
        if not self.active_connections:
            if logger.isEnabledFor(logging.DEBUG):
                logger.debug("No active realtime connections")
            return
        msg_type = data.get("type", "unknown")
        # Every replica hears every account. Freeze only local listeners
        # before the first await so an unrelated connection cannot trigger
        # event-history queries, or a late subscription join this broadcast.
        if any(
            data.get(k) is not None and not isinstance(data[k], str)
            for k in ("topic", "type")
        ):
            return
        topic = self.resolve_topic(data)
        connections = [
            (
                key,
                socket,
                self.execution_recipients.get(key),
                self.session_streams.get(key),
            )
            for key, socket in self.active_connections.items()
            if self._accepts_event(key, data, account_id, topic)
        ]
        if not connections:
            return
        started = time.monotonic()
        scope = await delivery_scope(data, account_id)
        scope_ms = (time.monotonic() - started) * 1000
        if scope_ms >= 100 and started >= self._next_scope_log:
            self._next_scope_log = started + 60
            logger.warning("Slow WebSocket visibility check scope_ms=%.1f", scope_ms)
        if scope is None:
            return
        high_freq_types = {
            "agent_log_line",
            "token_usage_update",
            "tool_calls_update",
            # Live reply deltas: several a second while an agent answers.
            "managed_agent_session_progress",
        }

        if account_id:
            # The matching count only ever feeds a log line, so it is computed
            # lazily. Counting every connection on each broadcast was pure
            # overhead on the hottest path (agent_log_line), where the result is
            # discarded whenever DEBUG is off.
            if msg_type in high_freq_types:
                # High-frequency messages only ever log at DEBUG, so skip the
                # scan entirely when that line would be discarded anyway.
                if logger.isEnabledFor(logging.DEBUG):
                    matching_count = self._count_account_connections(account_id)
                    if matching_count > 0:
                        logger.debug(
                            f"Broadcasting {msg_type} to {matching_count} "
                            f"connection(s) for account {account_id}"
                        )
            else:
                # Low-volume messages: one scan feeds either the INFO line (when
                # someone is listening) or the DEBUG "no listeners" line, which
                # was ~69% of all gateway log volume in production.
                matching_count = self._count_account_connections(account_id)
                if matching_count > 0:
                    logger.info(
                        f"Broadcasting {msg_type} to account_id={account_id}, "
                        f"matching_connections={matching_count}"
                    )
                else:
                    logger.debug(
                        f"Broadcasting {msg_type} to account_id={account_id}, "
                        f"matching_connections=0"
                    )
        else:
            logger.info(
                f"Broadcasting {msg_type} to all {len(self.active_connections)} connections"
            )

        frame = _Frame(
            data,
            account_id,
            topic,
            scope,
            json.dumps(data),
            without_live_usage(data),
            time.monotonic(),
        )
        for key, socket, recipient, stream in connections:
            if self.active_connections.get(key) is not socket:
                continue
            box = self._outboxes.setdefault(key, _Outbox())
            # json.dumps defaults to ASCII, so length is also the wire byte count.
            if (
                len(box.pending) >= OUTBOX_MAX_MESSAGES
                or box.size + len(frame.encoded) > OUTBOX_MAX_BYTES
            ):
                self._evict(key, socket, "overflow")
                continue
            done = asyncio.Event() if wait_for_delivery else None
            box.pending.append(_Pending(frame, recipient, stream, done))
            box.size += len(frame.encoded)
            if box.worker is None:
                box.worker = asyncio.create_task(self._drain(key, socket, box))
            # Direct broadcasts retain their sequential completion contract.
            # NATS schedules every recipient before yielding to the writers.
            if done is not None:
                await done.wait()
        if not wait_for_delivery:
            # A buffered NATS subscription can run callbacks without yielding.
            await asyncio.sleep(0)

    def _evict(self, key: str, socket: WebSocket, reason: str) -> None:
        """Withdraw access immediately and close outside the subscriber callback."""
        if self.active_connections.get(key) is not socket:
            return
        box = self._outboxes[key]
        logger.warning(
            "WebSocket delivery stopped reason=%s pending=%d bytes=%d",
            reason,
            len(box.pending),
            box.size,
        )
        self.disconnect(key)
        task = asyncio.create_task(self._close_slow_socket(socket))
        self._closing_tasks.add(task)
        task.add_done_callback(self._closing_tasks.discard)

    @staticmethod
    async def _close_slow_socket(socket: WebSocket) -> None:
        try:
            async with asyncio.timeout(5):
                await socket.close(code=1013)
        except (RuntimeError, WebSocketDisconnect, OSError, TimeoutError):
            logger.debug("Slow WebSocket already closed or unresponsive")

    async def _drain(self, key: str, socket: WebSocket, box: _Outbox) -> None:
        """Serialize checks and writes for one socket, retiring when idle."""
        try:
            while box.pending:
                item = box.pending[0]
                try:
                    async with asyncio.timeout(DELIVERY_TIMEOUT_SECONDS):
                        await self._deliver(key, socket, item)
                except TimeoutError:
                    self._evict(key, socket, "timeout")
                    return
                except Exception as exc:
                    self._evict(key, socket, type(exc).__name__)
                    return
                if self._outboxes.get(key) is not box:
                    return
                box.pending.popleft()
                box.size -= len(item.frame.encoded)
                if item.done is not None:
                    item.done.set()
        finally:
            if self._outboxes.get(key) is box:
                self._outboxes.pop(key)
            box.discard()

    async def _deliver(self, key: str, socket: WebSocket, item: _Pending) -> None:
        """Recheck frozen recipients at dequeue and after asynchronous authorization."""
        frame, recipient, stream = item.frame, item.recipient, item.stream

        def current() -> bool:
            return (
                self.active_connections.get(key) is socket
                and self.execution_recipients.get(key) is recipient
                and self.session_streams.get(key) is stream
                and self._accepts_event(key, frame.data, frame.account, frame.topic)
            )

        if not current():
            return
        started = time.monotonic()
        message = frame.encoded
        scope = frame.scope
        if scope.execution_id or scope.account_notice or stream is not None:
            if recipient is None or str(recipient.account_id) != frame.account:
                return
            decision = await recipient.delivery(
                scope,
                attached=stream.runtime_session_id if stream else None,
                metered=frame.public is not frame.data,
            )
            if decision not in (Delivery.FULL, Delivery.PROJECT) or not current():
                return
            if decision is Delivery.PROJECT:
                if frame.masked is None:
                    frame.masked = json.dumps(frame.public)
                message = frame.masked
        sending = time.monotonic()
        await socket.send_text(message)
        finished = time.monotonic()
        if finished - frame.queued_at >= 0.1 and finished >= self._next_delivery_log:
            self._next_delivery_log = finished + 60
            logger.info(
                "WebSocket delivery queue_ms=%.1f authorization_ms=%.1f send_ms=%.1f",
                (started - frame.queued_at) * 1000,
                (sending - started) * 1000,
                (finished - sending) * 1000,
            )


#: Admin alert tasks started from the NATS message handler. The event loop
#: keeps only weak references to tasks, so an unreferenced alert could be
#: garbage-collected before it is sent; each task stays here until it ends.
_admin_alert_tasks: Set["asyncio.Task[None]"] = set()


def _log_admin_alert_outcome(task: "asyncio.Task[None]") -> None:
    """Release a finished admin alert task and log why it failed, if it did.

    Args:
        task: The finished alert task.
    """
    _admin_alert_tasks.discard(task)
    if task.cancelled():
        return
    exc = task.exception()
    if exc is not None:
        logger.warning(
            "Admin alert could not be sent: error_type=%s", type(exc).__name__
        )


def _spawn_admin_alert(*, subject: str, message: str) -> Optional["asyncio.Task[None]"]:
    """Send an admin alert in the background without blocking the handler.

    The alert is best effort: failing to schedule or send it is logged and
    never interrupts NATS message handling.

    Args:
        subject: Alert subject line.
        message: Alert body.

    Returns:
        The scheduled task, or None when it could not be scheduled.
    """
    try:
        task = asyncio.create_task(
            asyncio.to_thread(notify_admins, subject=subject, message=message)
        )
    except Exception:
        logger.warning("Admin alert could not be scheduled")
        return None
    _admin_alert_tasks.add(task)
    task.add_done_callback(_log_admin_alert_outcome)
    return task


async def nats_consumer(manager: "WebSocketManager"):
    """
    Consumes messages from NATS and broadcasts them to WebSocket clients.
    Includes account-based filtering for security - only broadcasts to clients
    with matching account_id.
    Also persists execution logs to the database.
    """
    task_publisher = await get_task_publisher()
    nats_client: Client = task_publisher.nc
    if not nats_client or not nats_client.is_connected:
        logger.error("NATS client not available or not connected.")
        return

    async def message_handler(msg: Msg):
        try:
            data = json.loads(msg.data.decode())

            account_id = data.get("account_id")
            if not matches_subject(msg.subject, data):
                return
            if account_id:
                await manager.broadcast_json(
                    data, account_id=str(account_id), wait_for_delivery=False
                )
            elif msg.subject == "admin.activity":
                await manager.broadcast_json(data, wait_for_delivery=False)

        except json.JSONDecodeError:
            error_msg = "Received a malformed realtime message."
            logger.warning("Received non-JSON NATS message: bytes=%s", len(msg.data))
            _spawn_admin_alert(
                subject="[Preloop Alert] Malformed NATS Message Dropped",
                message=error_msg,
            )
        except Exception as e:
            logger.error(f"Error processing NATS message: {type(e).__name__}")
            _spawn_admin_alert(
                subject="[Preloop Alert] NATS Message Processing Failed",
                message=f"Realtime message processing failed: {type(e).__name__}",
            )

    async def persistence_handler(msg: Msg):
        try:
            await persist_flow_update(json.loads(msg.data.decode()))
        except Exception as e:
            logger.error(f"Error persisting log: {type(e).__name__}")

    async def revocation_handler(msg: Msg) -> None:
        """Recheck a bounded, explicitly targeted notification on every replica."""
        try:
            data = json.loads(msg.data)
            user_ids = data["user_ids"]
            if not isinstance(user_ids, list) or not 0 < len(user_ids) <= 1000:
                return
            targets = [str(uuid.UUID(value)) for value in user_ids]
        except (ValueError, TypeError, KeyError, AttributeError):
            logger.warning("Invalid session revocation notification dropped")
            return
        await manager.recheck_user_connections(targets)

    subscriptions = []
    log_worker_task = asyncio.create_task(_log_writer_worker())
    try:
        # Every process broadcasts locally. A queue group assigns each log to
        # one persister; this is Core NATS and has no durable acknowledgement.
        for subject, queue_group, handler in (
            ("flow-updates.*", "", message_handler),
            ("flow-updates.*", "log-persisters", persistence_handler),
            ("account-updates.*", "", message_handler),
            ("approval-updates", "", message_handler),
            ("admin.activity", "", message_handler),
            ("auth.revoked", "", revocation_handler),
        ):
            subscriptions.append(
                await nats_client.subscribe(subject, queue=queue_group, cb=handler)
            )
            logger.info("Subscribed to NATS subject %s queue=%s", subject, queue_group)
        while True:
            await asyncio.sleep(1)
    except Exception as exc:
        logger.error("NATS consumer failed: %s", type(exc).__name__)
    finally:
        # Stop accepting messages before draining already accepted logs.
        for subscription in subscriptions:
            if subscription is not None:
                try:
                    await subscription.unsubscribe()
                except Exception:
                    logger.warning("Failed to unsubscribe NATS consumer")
        queue = get_log_queue()
        try:
            await asyncio.wait_for(queue.join(), LOG_SHUTDOWN_DRAIN_SECONDS)
        except asyncio.TimeoutError:
            logger.error(
                "Log shutdown drain timed out; %d queued and %d in-flight logs "
                "may be lost on process exit because Core NATS cannot redeliver them",
                queue.qsize(),
                len(_log_batches.get(asyncio.get_running_loop(), [])),
            )
        finally:
            log_worker_task.cancel()
            try:
                await log_worker_task
            except asyncio.CancelledError:
                # Expected after log_worker_task.cancel() during shutdown.
                pass


# Create a single instance of the manager to be used across the application
manager = WebSocketManager()
