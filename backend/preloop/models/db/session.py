"""Database session management.

Disable PostgreSQL JIT at connection startup for both drivers. Compiling
recursive visibility checks can take longer than the entire request budget,
even on a single-row lookup. Keep each pool's existing timeouts.
"""

import asyncio
import os
import threading
from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any, AsyncGenerator, Generator, Optional
from urllib.parse import quote, quote_plus

from loguru import logger
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import NullPool

from preloop.models.migration_runtime import sqlstate_of

from .pool_diagnostics import (
    install_pool_hold_diagnostics,
    install_pool_saturation_metric,
)
from .request_pool import RequestQueuePool
from .vector_types import check_pgvector_extension, install_pgvector_extension

# Global engine instance to be reused across the application
_engine = None
_session_factory = None
_async_engine = None
_async_session_factory = None
_health_engine = None
# Health probes can arrive concurrently on different threads (Starlette's
# threadpool), and a plain check-then-create global would let two of them each
# build an engine, leaking a connection pool the code then forgets about.
_health_engine_lock = threading.Lock()
_auth_session_factory = None
_pending_async_closes: set[asyncio.Future[None]] = set()
_auth_engine_lock = threading.Lock()
_permission_pool = ContextVar("permission_pool", default=False)
_permission_sync_factory: sessionmaker | None = None
_permission_async_factory: async_sessionmaker | None = None
_permission_pool_lock = threading.Lock()
_async_pool_lock = threading.RLock()


@dataclass
class _AsyncDBPools:
    """The pools and active lifespan owners of one event loop."""

    users: int = 0
    engine: AsyncEngine | None = None
    session_factory: async_sessionmaker | None = None
    permission_factory: async_sessionmaker | None = None


_async_pools: dict[asyncio.AbstractEventLoop, _AsyncDBPools] = {}


def _running_async_pools() -> _AsyncDBPools | None:
    """Return the pools owned by the caller's running event loop, if any."""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return None
    return _async_pools.get(loop)


@asynccontextmanager
async def async_db_pool_scope() -> AsyncGenerator[None, None]:
    """Keep pooled asyncpg connections on a loop with an explicit lifetime.

    Short-lived loops outside this scope use NullPool and close each connection
    when its session ends. The ASGI lifespan runs in a sibling task of requests,
    so ownership is keyed by loop rather than by a task's context variables.
    """
    loop = asyncio.get_running_loop()
    with _async_pool_lock:
        pools = _async_pools.setdefault(loop, _AsyncDBPools())
        pools.users += 1
    try:
        yield
    finally:
        pending: list[asyncio.Future[None]] = []
        with _async_pool_lock:
            pools.users -= 1
            dispose = pools.users == 0
            if dispose:
                del _async_pools[loop]
                pending = [
                    task for task in _pending_async_closes if task.get_loop() is loop
                ]
        if dispose:
            cleanup = asyncio.create_task(_dispose_async_db_pools(pools, pending))
            cancellation = None
            while not cleanup.done():
                try:
                    await asyncio.shield(cleanup)
                except asyncio.CancelledError as exc:
                    # Keep the owning loop alive until all connections close.
                    cancellation = exc
            cleanup.result()
            if cancellation is not None:
                raise cancellation


async def _dispose_async_db_pools(
    pools: _AsyncDBPools, pending: list[asyncio.Future[None]]
) -> None:
    """Drain detached session closes, then dispose both pools on their loop."""
    try:
        # A cancelled caller can leave rollback/close running behind shield.
        await asyncio.gather(*pending, return_exceptions=True)
    finally:
        try:
            if pools.engine is not None:
                await pools.engine.dispose()
        finally:
            if pools.permission_factory is not None:
                await pools.permission_factory.kw["bind"].dispose()


@contextmanager
def permission_check_db_scope(*, enabled: bool = True) -> Generator[None, None, None]:
    """Route database units in this request (including worker threads) to reserved pools."""
    token = _permission_pool.set(enabled)
    try:
        yield
    finally:
        _permission_pool.reset(token)


def in_permission_check_db_scope() -> bool:
    """Return whether the current unit belongs to a permission decision."""
    return _permission_pool.get()


def _permission_pool_size(kind: str) -> int:
    """Return the number of connections reserved for the given driver."""
    return max(1, _env_int(f"DATABASE_PERMISSION_{kind}_POOL_SIZE", 2))


def _permission_pool_kwargs(kind: str) -> dict[str, Any]:
    """Use a fixed ceiling so hook concurrency cannot consume spare DB slots."""
    return {
        **_database_pool_kwargs(),
        "pool_size": _permission_pool_size(kind),
        "max_overflow": 0,
        "pool_timeout": _env_int("DATABASE_PERMISSION_POOL_TIMEOUT", 3),
    }


def _request_pool_kwargs(kind: str) -> dict[str, Any]:
    """Partition API capacity between general requests and hook decisions."""
    pool = _database_pool_kwargs()
    if permission_pool_is_reserved():
        # Keep at least one steady general slot. Very small configurations
        # must account for both minima in their connection budget.
        if pool["pool_size"] > 0:
            pool["pool_size"] = max(1, pool["pool_size"] - _permission_pool_size(kind))
    return pool


def request_pool_ceiling() -> int | None:
    """Return how many connections general requests may hold, None if unbounded."""
    pool = _request_pool_kwargs("SYNC")
    if pool["pool_size"] <= 0 or pool["max_overflow"] < 0:
        return None
    return int(pool["pool_size"] + pool["max_overflow"])


def permission_pool_is_reserved() -> bool:
    """Whether this process set request capacity aside for permission checks.

    Other roles would have to open extra connections to get such a pool.
    """
    return os.getenv("PRELOOP_SERVICE_ROLE", "all").lower() in {"api", "all"}


def _get_permission_sync_factory() -> sessionmaker:
    """Build the reserved synchronous engine lazily, once per process."""
    global _permission_sync_factory
    with _permission_pool_lock:
        if _permission_sync_factory is None:
            url = os.environ["DATABASE_URL"]
            engine = create_engine(
                url,
                **_permission_pool_kwargs("SYNC"),
                connect_args={
                    "connect_timeout": 3,
                    "options": "-c statement_timeout=5000 -c jit=off",
                },
            )
            install_pool_hold_diagnostics(engine)
            install_pool_saturation_metric(engine, "permission_sync")
            _permission_sync_factory = sessionmaker(bind=engine, autoflush=False)
        return _permission_sync_factory


def _get_permission_async_factory() -> async_sessionmaker:
    """Build the reserved async engine lazily for this loop's lifetime."""
    global _permission_async_factory
    with _async_pool_lock:
        pools = _running_async_pools()
        factory = pools.permission_factory if pools else _permission_async_factory
        if factory is not None:
            return factory
        pool_kwargs = (
            _permission_pool_kwargs("ASYNC") if pools else {"poolclass": NullPool}
        )
        engine = create_async_engine(
            _async_postgres_url(os.environ["DATABASE_URL"]),
            **pool_kwargs,
            connect_args={
                "timeout": 3,
                "command_timeout": 5,
                "server_settings": {"jit": "off"},
            },
        )
        install_pool_hold_diagnostics(engine.sync_engine)
        factory = async_sessionmaker(engine, expire_on_commit=False)
        if pools:
            install_pool_saturation_metric(engine.sync_engine, "permission_async")
            pools.permission_factory = factory
        else:
            _permission_async_factory = factory
        return factory


def get_permission_engines_if_initialized() -> dict[str, Engine]:
    """Return only reserved pools already initialized in this process."""
    engines = {}
    if _permission_sync_factory is not None:
        engines["permission_sync"] = _permission_sync_factory.kw["bind"]
    with _async_pool_lock:
        pools = _running_async_pools()
        active = (pools,) if pools else tuple(_async_pools.values())
        for owner in active:
            if owner.permission_factory is not None:
                engines["permission_async"] = owner.permission_factory.kw[
                    "bind"
                ].sync_engine
                break
    return engines


def redact_url(value: Any) -> str:
    """Render a database URL with its password masked.

    Accepts a URL string or a SQLAlchemy ``URL``. Anything that cannot be
    parsed as a URL is not echoed back, because the raw string may still
    carry a secret.

    Args:
        value: A database URL as ``str`` or ``sqlalchemy.engine.URL``.

    Returns:
        The URL with the password replaced by ``***``, or a placeholder.
    """
    if value is None:
        return "<no url>"
    try:
        return make_url(value).render_as_string(hide_password=True)
    except Exception:
        return "<unparseable database url>"


def redact_secrets_in_text(text_value: Any, url: Any) -> str:
    """Strip a database URL and its password from free text.

    Driver and SQLAlchemy errors may quote the URL they were given, so error
    messages are passed through this before being logged or re-raised.

    Args:
        text_value: The message (or exception) to sanitise.
        url: The URL whose secrets must not appear in the output.

    Returns:
        The message with the raw URL and password replaced.
    """
    message = str(text_value)
    if not url:
        return message
    try:
        parsed = make_url(url)
    except Exception:
        parsed = None
    raw_forms = {str(url)}
    if parsed is not None:
        raw_forms.add(parsed.render_as_string(hide_password=False))
    for raw in raw_forms:
        if raw and raw in message:
            message = message.replace(raw, redact_url(url))
    password = parsed.password if parsed is not None else None
    if password:
        password = str(password)
        # URLs carry the percent-encoded form; errors may quote either one.
        for form in sorted(
            {password, quote(password, safe=""), quote_plus(password)},
            key=len,
            reverse=True,
        ):
            message = message.replace(form, "***")
    return message


def _env_int(name: str, default: int) -> int:
    """Read an integer environment variable with a safe fallback."""
    value = os.getenv(name)
    if value is None:
        return default
    try:
        return int(value)
    except ValueError:
        logger.warning(f"Invalid {name}={value!r}; using default {default}")
        return default


def _database_pool_kwargs() -> dict:
    """Return shared SQLAlchemy pool settings for sync and async engines."""
    return {
        # Defaults sized for one process against a stock Postgres
        # (max_connections=100): each process builds a sync engine, an async
        # engine, a one-connection health engine, and up to two dedicated
        # triage lock connections, plus the auth pool (2 + 3), so the ceiling is
        # (pool_size + max_overflow) * 2 + 1 + 2 + 5 = 68. API processes
        # reserve part of their existing base capacity for permission checks. The previous 20 + 40
        # defaults asked for 121 from a database that allows 100, and did not
        # match the deployed helm values either (see helm/preloop/values.yaml
        # database.pool).
        "pool_size": _env_int("DATABASE_POOL_SIZE", 10),
        "max_overflow": _env_int("DATABASE_MAX_OVERFLOW", 20),
        "pool_pre_ping": True,
        # Keep pooled connections younger than typical proxy/LB idle timeouts.
        "pool_recycle": _env_int("DATABASE_POOL_RECYCLE", 1800),
        # Fail fast. A request that cannot get a connection in a few seconds
        # is not going to produce a useful response anyway, and the old 30s
        # wait meant a saturated pool held requests (and, before the
        # loop-safety work, the event loop) far longer than any client was
        # still waiting. Callers see a 503 with Retry-After instead.
        "pool_timeout": _env_int("DATABASE_POOL_TIMEOUT", 5),
        # Prefer recently used connections so older idle connections are recycled
        # instead of being kept alive indefinitely in FIFO order.
        "pool_use_lifo": True,
    }


def release_transaction(db: Session) -> None:
    """End the session's transaction before a long wait, keeping its work.

    A session that is "idle in transaction" still holds an AccessShareLock on
    every table it read. That is what turns a routine `ALTER TABLE` into a
    stalled deployment: the migration queues for ACCESS EXCLUSIVE behind a
    socket handler that will not touch the database again until its peer sends
    the next heartbeat, and every query arriving after the migration queues
    behind it in turn.

    Call this immediately before any wait that is not bounded by the database:
    reading from a websocket, or calling a third-party API. Pending changes are
    committed (the caller has already decided they are good, or it would not be
    idling); a session that cannot commit is rolled back so the connection is
    returned in a usable state rather than left holding locks.
    """
    try:
        if db.in_transaction():
            db.commit()
    except SQLAlchemyError as exc:
        logger.warning(
            f"Releasing database transaction failed, rolling back: {type(exc).__name__}"
        )
        try:
            db.rollback()
        except SQLAlchemyError as rollback_exc:
            logger.warning(
                f"Rollback after failed release failed: {type(rollback_exc).__name__}"
            )
            # Last resort, and it must stay quiet: the caller is about to wait
            # on a socket, and raising from the cleanup path would take down
            # the handler this function exists to protect.
            try:
                db.invalidate()
            except SQLAlchemyError as invalidate_exc:
                logger.warning(
                    f"Invalidating the session failed: {type(invalidate_exc).__name__}"
                )


def end_read_transaction(db: Session) -> None:
    """Return a read-only checkout while keeping already loaded attributes.

    Call after completing writes, before handing loaded data to external I/O.
    The next query on the session starts a new transaction.
    """
    if db.in_transaction():
        expire_on_commit = db.expire_on_commit
        db.expire_on_commit = False
        try:
            db.commit()
        finally:
            db.expire_on_commit = expire_on_commit


def _safe_close_db_session(db: Session) -> None:
    """Rollback and close a sync session, invalidating dead connections quietly."""
    try:
        if db.in_transaction():
            db.rollback()
    except SQLAlchemyError as exc:
        logger.warning(
            f"Database session rollback failed during close: {type(exc).__name__}"
        )
        db.invalidate()
        return
    finally:
        try:
            db.close()
        except SQLAlchemyError as exc:
            logger.warning(f"Database session close failed: {type(exc).__name__}")
            db.invalidate()


async def _safe_close_async_db_session(session: AsyncSession) -> None:
    """Rollback and close an async session, even when the caller is cancelled.

    Cleanup runs in its own task behind ``asyncio.shield``. Without that, a
    cancelled request (client disconnect, task-group cancel) cancelled the
    rollback and then the ``close`` in ``finally`` as well, so the connection
    was never checked back in. The pool kept counting it as checked out until
    the process restarted, which is how a single pod ends up with an
    exhausted pool while Postgres sees only idle backends from it.
    """
    cleanup = asyncio.ensure_future(_close_async_db_session(session))
    # Hold a reference until it finishes: the loop keeps only weak ones.
    with _async_pool_lock:
        _pending_async_closes.add(cleanup)
    cleanup.add_done_callback(_async_close_done)
    # On cancellation the shielded task keeps running and returns the
    # connection; the caller still observes its own cancellation.
    await asyncio.shield(cleanup)


def _async_close_done(cleanup: asyncio.Future[None]) -> None:
    """Release the strong reference and retrieve detached cleanup failures."""
    with _async_pool_lock:
        _pending_async_closes.discard(cleanup)
    if not cleanup.cancelled():
        error = cleanup.exception()
        if error is not None:
            logger.error(
                "Async database session cleanup failed: error_type={}",
                type(error).__name__,
            )


async def _close_async_db_session(session: AsyncSession) -> None:
    """Rollback and close an async session, invalidating dead connections quietly."""
    try:
        if session.in_transaction():
            await session.rollback()
    except SQLAlchemyError as exc:
        logger.warning(
            f"Async database session rollback failed during close: {type(exc).__name__}"
        )
        await session.invalidate()
        return
    finally:
        try:
            await session.close()
        except SQLAlchemyError as exc:
            logger.warning(f"Async database session close failed: {type(exc).__name__}")
            await session.invalidate()


def get_engine(database_url: Optional[str] = None):
    """Create or retrieve SQLAlchemy engine for PostgreSQL with pgvector."""
    global _engine

    # Return cached engine if it exists
    if _engine is not None:
        return _engine

    url = database_url or os.getenv("DATABASE_URL")

    if not url:
        raise Exception("DATABASE_URL not in env")

    try:
        # Configure connection pool with proper limits, recycling, and timeouts
        engine = create_engine(
            url,
            poolclass=RequestQueuePool,
            **_request_pool_kwargs("SYNC"),
            connect_args={
                "connect_timeout": 10,  # Timeout for establishing new connections
                "options": "-c statement_timeout=30000 -c jit=off",  # 30s query timeout (prevents stuck queries)
            },
            echo=False,  # Set to True for SQL query debugging
        )

        install_pool_hold_diagnostics(engine)
        install_pool_saturation_metric(engine, "sync")
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))

        if not check_pgvector_extension(engine):
            install_pgvector_extension(engine)

        logger.debug(f"Connected to database using {redact_url(url)}")
        _engine = engine
        return _engine
    except (ImportError, SQLAlchemyError) as e:
        safe_error = redact_secrets_in_text(e, url)
        logger.error(
            "Database connection failed: error_type={} sqlstate={}",
            type(e).__name__,
            sqlstate_of(e) or "unknown",
        )
    # Raised outside the except block so the original error, whose message
    # may quote the URL, is neither the cause nor the context of this one.
    raise Exception(f"Database connection failed: {safe_error}")


def get_engine_if_initialized() -> Optional[Engine]:
    """Return the sync engine if one exists, without creating it.

    Used by pool observability, which must never trigger engine creation
    (a worker role may legitimately never build one of the engines).
    """
    return _engine


def get_async_engine_if_initialized() -> Optional[AsyncEngine]:
    """Return a managed async engine without creating a pool for observability."""
    with _async_pool_lock:
        pools = _running_async_pools()
        if pools is not None:
            return pools.engine
        return next(
            (p.engine for p in _async_pools.values() if p.engine is not None), None
        )


def get_session_factory(engine=None):
    """Get or create session factory for database."""
    global _session_factory, _engine

    if engine is None and in_permission_check_db_scope():
        return _get_permission_sync_factory()

    # Return cached session factory if it exists
    if _session_factory is not None and engine is None:
        return _session_factory

    # Use provided engine or get the global engine
    engine = engine or get_engine()

    # Create and cache the session factory
    _session_factory = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    return _session_factory


def get_db_session() -> Generator[Session, None, None]:
    """Get a database session."""
    session_factory = get_session_factory()
    db = session_factory()
    try:
        yield db
    finally:
        _safe_close_db_session(db)


def get_health_engine(database_url: Optional[str] = None) -> Engine:
    """Return a tiny dedicated engine used only by health checks.

    Health probes must report whether Postgres is reachable, not whether the
    request pool happens to be saturated. Sharing the main pool made the
    readiness probe fail exactly when the app was busiest, marking every pod
    NotReady at once and turning a load spike into an outage.

    This engine keeps a single connection, never overflows, and fails fast so
    a probe can never sit for the full 30s request-pool timeout.
    """
    global _health_engine

    # Double-checked locking: the fast path stays lock-free once the engine
    # exists, while concurrent first probes create exactly one engine.
    if _health_engine is not None:
        return _health_engine

    with _health_engine_lock:
        if _health_engine is not None:
            return _health_engine

        url = database_url or os.getenv("DATABASE_URL")
        if not url:
            raise Exception("DATABASE_URL not in env")

        _health_engine = create_engine(
            url,
            pool_size=1,
            max_overflow=0,
            pool_pre_ping=True,
            pool_recycle=_env_int("DATABASE_POOL_RECYCLE", 1800),
            # Fail fast: a probe should time out well inside its own deadline.
            pool_timeout=_env_int("DATABASE_HEALTH_POOL_TIMEOUT", 3),
            connect_args={
                "connect_timeout": 3,
                "options": "-c statement_timeout=3000 -c jit=off",
            },
            echo=False,
        )
        return _health_engine


def get_auth_engine_if_initialized() -> Optional[Engine]:
    """Return the credential engine without creating a pool for monitoring."""
    if _auth_session_factory is None:
        return None
    return _auth_session_factory.kw["bind"]


def get_auth_session_factory(database_url: Optional[str] = None) -> sessionmaker:
    """Return a session factory on a small pool reserved for credential checks.

    Every authenticated request verifies its credential before any handler
    runs. On the shared request pool, a pool exhausted by slow or leaked
    request work turned every credential check into a 503, so the pod stopped
    serving even requests that would have needed one short query. A separate
    pool keeps the check independent of request load.
    """
    global _auth_session_factory

    if _auth_session_factory is not None:
        return _auth_session_factory

    with _auth_engine_lock:
        if _auth_session_factory is not None:
            return _auth_session_factory

        url = database_url or os.getenv("DATABASE_URL")
        if not url:
            raise Exception("DATABASE_URL not in env")

        engine = create_engine(
            url,
            pool_size=_env_int("DATABASE_AUTH_POOL_SIZE", 2),
            max_overflow=_env_int("DATABASE_AUTH_MAX_OVERFLOW", 3),
            pool_pre_ping=True,
            pool_recycle=_env_int("DATABASE_POOL_RECYCLE", 1800),
            pool_timeout=_env_int("DATABASE_AUTH_POOL_TIMEOUT", 3),
            pool_use_lifo=True,
            connect_args={
                "connect_timeout": 3,
                "options": "-c statement_timeout=5000 -c jit=off",
            },
            echo=False,
        )
        install_pool_hold_diagnostics(engine)
        install_pool_saturation_metric(engine, "auth")
        _auth_session_factory = sessionmaker(
            autocommit=False, autoflush=False, bind=engine
        )
        return _auth_session_factory


def get_auth_db_session() -> Generator[Session, None, None]:
    """Yield a session from the credential-check pool and always close it."""
    factory = (
        _get_permission_sync_factory()
        if in_permission_check_db_scope()
        else get_auth_session_factory()
    )
    db = factory()
    try:
        yield db
    finally:
        _safe_close_db_session(db)


def _async_postgres_url(url: str) -> str:
    """Use asyncpg for the asynchronous application engines."""
    for prefix in ("postgresql+psycopg://", "postgresql://"):
        if url.startswith(prefix):
            return url.replace(prefix, "postgresql+asyncpg://", 1)
    return url


def get_async_engine(database_url: Optional[str] = None) -> AsyncEngine:
    """Return this loop's async engine, or the shared engine without pooling."""
    global _async_engine
    with _async_pool_lock:
        pools = _running_async_pools()
        if pools is not None:
            if pools.engine is None:
                pools.engine = _create_async_engine(database_url, pooled=True)
            return pools.engine
        if _async_engine is None:
            _async_engine = _create_async_engine(database_url, pooled=False)
        return _async_engine


def _create_async_engine(database_url: Optional[str], *, pooled: bool) -> AsyncEngine:
    """Build the general asyncpg engine with the configured connection limits."""
    url = database_url or os.getenv("DATABASE_URL")

    if not url:
        raise Exception("DATABASE_URL not in env")

    url = _async_postgres_url(url)
    pool_kwargs = _request_pool_kwargs("ASYNC") if pooled else {"poolclass": NullPool}

    try:
        # Configure connection pool with proper limits, recycling, and timeouts
        engine = create_async_engine(
            url,
            **pool_kwargs,
            connect_args={
                "timeout": 10,  # Connection timeout for asyncpg
                "command_timeout": 30,  # Query timeout for asyncpg
                "server_settings": {"jit": "off"},
            },
            echo=False,  # Set to True for SQL query debugging
        )

        install_pool_hold_diagnostics(engine.sync_engine)
        if pooled:
            install_pool_saturation_metric(engine.sync_engine, "async")
        logger.debug(f"Connected to async database using {redact_url(url)}")
        return engine
    except (ImportError, SQLAlchemyError) as e:
        safe_error = redact_secrets_in_text(e, url)
        logger.error(
            "Async database connection failed: error_type={} sqlstate={}",
            type(e).__name__,
            sqlstate_of(e) or "unknown",
        )
    # Raised outside the except block so the original error, whose message
    # may quote the URL, is neither the cause nor the context of this one.
    raise Exception(f"Async database connection failed: {safe_error}")


def get_async_session_factory(
    engine: Optional[AsyncEngine] = None,
) -> async_sessionmaker:
    """Route new sessions to the engine for this loop and request class."""
    global _async_session_factory
    if engine is not None:
        return async_sessionmaker(engine, expire_on_commit=False)
    if in_permission_check_db_scope():
        return _get_permission_async_factory()
    with _async_pool_lock:
        pools = _running_async_pools()
        factory = pools.session_factory if pools else _async_session_factory
        if factory is None:
            factory = async_sessionmaker(get_async_engine(), expire_on_commit=False)
            if pools:
                pools.session_factory = factory
            else:
                _async_session_factory = factory
        return factory


@asynccontextmanager
async def get_async_db_session() -> AsyncGenerator[AsyncSession, None]:
    """Get an async database session context manager.

    Usage:
        async with get_async_db_session() as db:
            result = await db.execute(query)

    Note: Always rollback any uncommitted transaction before closing to prevent
    "idle in transaction" connections that can exhaust the connection pool.
    """
    session_factory = get_async_session_factory()
    session = session_factory()
    try:
        yield session
    finally:
        # This task is the sole owner of rollback/close, even after cancellation.
        await _safe_close_async_db_session(session)


class SyncApprovalSession:
    """Adapt a sync Session to ApprovalService with honest commit/rollback.

    ApprovalService must not run while this session holds a
    ``pg_advisory_xact_lock``; ``commit`` ends that lock. Persistence helpers
    stay in this module so services do not invent their own session wrappers.
    """

    def __init__(self, session: Session) -> None:
        self._session = session

    def add(self, obj: Any) -> None:
        self._session.add(obj)

    def delete(self, obj: Any) -> None:
        self._session.delete(obj)

    async def commit(self) -> None:
        self._session.commit()

    async def flush(self) -> None:
        self._session.flush()

    async def rollback(self) -> None:
        self._session.rollback()

    async def refresh(self, instance: Any, attribute_names: Any = None) -> None:
        self._session.refresh(instance, attribute_names)

    async def execute(self, statement: Any, *args: Any, **kwargs: Any) -> Any:
        return self._session.execute(statement, *args, **kwargs)

    async def scalar(self, statement: Any, *args: Any, **kwargs: Any) -> Any:
        return self._session.scalar(statement, *args, **kwargs)

    async def get(self, entity: Any, ident: Any, **kwargs: Any) -> Any:
        return self._session.get(entity, ident, **kwargs)

    async def run_sync(self, fn: Any, *args: Any, **kwargs: Any) -> Any:
        return fn(self._session, *args, **kwargs)

    def expire_all(self) -> None:
        self._session.expire_all()
