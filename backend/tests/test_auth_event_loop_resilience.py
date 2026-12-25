"""Authentication must let the API loop progress during real database contention."""

import asyncio
from collections.abc import Iterator
import threading
from uuid import UUID, uuid4
from typing import Any

import pytest
from sqlalchemy import Engine, event, select, text
from sqlalchemy.orm import Session

from preloop.api.auth.jwt import get_password_hash, get_user_from_token_if_valid
from preloop.api.auth.router import authenticate_user
from preloop.api.loop_safety import run_db_off_loop
from preloop.models import models
from preloop.services.model_gateway_auth import authenticate_bearer_token


@pytest.fixture
def committed_auth_identity(db_engine: Engine) -> Iterator[tuple[UUID, UUID, str, str]]:
    """Create an isolated identity visible to independent lock owners."""
    account_id, user_id, key_id = uuid4(), uuid4(), uuid4()
    username = f"loop-audit-{user_id}"
    token = f"local-test-{key_id}"
    with Session(db_engine) as db:
        db.add(models.Account(id=account_id, organization_name="Loop regression"))
        db.flush()
        db.add(
            models.User(
                id=user_id,
                account_id=account_id,
                username=username,
                email="loop-test@example.com",
                is_active=True,
                hashed_password=get_password_hash("local-test-password"),
            )
        )
        db.flush()
        db.add(
            models.ApiKey(
                id=key_id,
                account_id=account_id,
                user_id=user_id,
                name="Local regression",
                key=token,
                is_active=True,
            )
        )
        db.commit()
    try:
        yield user_id, key_id, username, token
    finally:
        with Session(db_engine) as db:
            db.query(models.Account).filter(models.Account.id == account_id).delete()
            db.commit()


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["login", "gateway", "manual_token"])
async def test_auth_lock_does_not_block_loop(
    db_engine: Engine, committed_auth_identity: tuple[UUID, UUID, str, str], kind: str
) -> None:
    """A timer on the request loop can release a blocked login write or key read."""
    user_id, _, username, token = committed_auth_identity
    locked = threading.Event()
    release = threading.Event()
    errors: list[Exception] = []

    def hold_lock() -> None:
        try:
            with Session(db_engine) as db:
                if kind == "login":
                    db.execute(
                        select(models.User)
                        .where(models.User.id == user_id)
                        .with_for_update()
                    )
                else:
                    # Token authentication reads the key without taking row
                    # locks. Its later best-effort UPDATE skips busy rows.
                    # Block the required read in this isolated test database.
                    db.execute(
                        text("LOCK TABLE api_key IN ACCESS EXCLUSIVE MODE NOWAIT")
                    )
                locked.set()
                if not release.wait(3):
                    raise AssertionError("Lock owner did not receive release")
                db.rollback()
        except Exception as exc:
            errors.append(exc)
            locked.set()

    holder = threading.Thread(target=hold_lock)
    holder.start()
    assert await asyncio.to_thread(locked.wait, 3)
    assert not errors
    loop_released = False
    query_started = threading.Event()
    loop_thread = threading.get_ident()
    loop_statements: list[str] = []

    def observe_query(
        conn: Any,
        cursor: Any,
        statement: str,
        parameters: Any,
        context: Any,
        executemany: bool,
    ) -> None:
        if threading.get_ident() == loop_thread:
            loop_statements.append(statement.split()[0])
        if (
            statement.startswith('UPDATE "user"')
            if kind == "login"
            else statement.startswith("SELECT") and "FROM api_key" in statement
        ):
            query_started.set()

    event.listen(db_engine, "before_cursor_execute", observe_query)

    def release_from_loop() -> None:
        nonlocal loop_released
        loop_released = True
        release.set()

    async def release_when_query_waits() -> None:
        assert await asyncio.to_thread(query_started.wait, 3)
        await asyncio.sleep(0.05)
        release_from_loop()

    timer = asyncio.create_task(release_when_query_waits())
    # A blocked loop never sets loop_released, so the assertion still fails.
    # Keep the watchdog below the lock holder's timeout.
    watchdog = threading.Timer(2.5, release.set)
    watchdog.start()
    try:
        db = Session(db_engine)
        try:
            if kind == "login":
                result = await authenticate_user(
                    username, "local-test-password", db, source_ip="testclient"
                )
            elif kind == "gateway":
                result = await authenticate_bearer_token(token, db)
            else:
                result = await get_user_from_token_if_valid(token, db)
            assert result is not None
            resolved_user = result.user if kind == "gateway" else result
            assert resolved_user.id == user_id
            assert loop_released, (
                "Authentication blocked the loop until watchdog release"
            )
        finally:
            # Caller-owned session cleanup may flush deferred key usage.
            await run_db_off_loop(db.close, releasing_connection=True)
        assert not loop_statements, (
            f"Auth or returned user loaded on loop: {loop_statements}"
        )
    finally:
        release.set()
        timer.cancel()
        await asyncio.gather(timer, return_exceptions=True)
        event.remove(db_engine, "before_cursor_execute", observe_query)
        watchdog.cancel()
        await asyncio.to_thread(holder.join, 3)
    assert not errors


@pytest.mark.asyncio
async def test_off_loop_cancellation_waits_for_session_owner() -> None:
    """Request cleanup must not race a canceled auth operation still using DB."""

    started = threading.Event()
    release = threading.Event()
    finished = threading.Event()

    def operation() -> None:
        started.set()
        try:
            assert release.wait(3)
        finally:
            finished.set()

    task = asyncio.create_task(run_db_off_loop(operation))
    assert await asyncio.to_thread(started.wait, 3)
    try:
        task.cancel()
        await asyncio.sleep(0.02)
        assert not task.done(), "Canceled request can clean up an active worker session"
        task.cancel()  # Repeated cancellation must not break session ownership.
        await asyncio.sleep(0.02)
        assert not task.done()
    finally:
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, timeout=3)
        assert await asyncio.to_thread(finished.wait, 3)


@pytest.mark.asyncio
async def test_manual_auth_does_not_disguise_pool_exhaustion(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Capacity errors must reach the shared overload handler, not become 401."""
    from sqlalchemy.exc import TimeoutError as PoolTimeout
    from preloop.api.auth import jwt

    def exhausted(*args: Any, **kwargs: Any) -> None:
        raise PoolTimeout("local pool exhausted")

    monkeypatch.setattr(jwt.crud_api_key, "get_by_key", exhausted)
    with pytest.raises(PoolTimeout, match="local pool exhausted"):
        await get_user_from_token_if_valid("local-test-key", object())


@pytest.mark.asyncio
async def test_manual_auth_reports_a_database_fault_as_overload(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A database that does not answer is retryable, not an unknown token."""
    from sqlalchemy.exc import OperationalError, TimeoutError as PoolTimeout
    from preloop.api.auth import jwt

    def gone(*args: Any, **kwargs: Any) -> None:
        raise OperationalError("select 1", {}, Exception("gone"))

    monkeypatch.setattr(jwt.crud_api_key, "get_by_key", gone)
    with pytest.raises(PoolTimeout):
        await get_user_from_token_if_valid("local-test-key", object())


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", ["initial", "fallback"])
async def test_summary_model_queries_run_off_loop(
    monkeypatch: pytest.MonkeyPatch, phase: str
) -> None:
    """Both optional-summary lookup paths must avoid blocking the API loop."""
    from types import SimpleNamespace
    from preloop.services import approval_summary, model_credentials

    loop_thread = threading.get_ident()
    query_threads: list[int] = []

    def lookup(*args: Any, **kwargs: Any) -> None:
        query_threads.append(threading.get_ident())

    monkeypatch.setattr(
        approval_summary.crud_ai_model, "get_default_active_model", lookup
    )
    if phase == "initial":
        await approval_summary.generate_approval_summary(
            object(), account_id="local-test", tool_name="Read"
        )
    else:
        monkeypatch.setattr(
            model_credentials, "resolve_model_call_credentials", lambda *a, **k: {}
        )

        def fail(*args: Any, **kwargs: Any) -> None:
            raise RuntimeError("local primary unavailable")

        await model_credentials.call_with_default_model_fallback(
            db=object(),
            account_id="local-test-fallback",
            primary_model=SimpleNamespace(
                id="primary", model_identifier="local", provider_name="local"
            ),
            caller=fail,
            operation_name="local-test",
        )
    assert query_threads and all(thread != loop_thread for thread in query_threads)


@pytest.mark.asyncio
async def test_summary_timeout_does_not_reuse_active_worker_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Fallback cannot use the same Session before a timed-out worker finishes."""
    from types import SimpleNamespace

    from sqlalchemy.orm import Session
    from preloop.services import model_credentials

    started = threading.Event()
    release = threading.Event()
    fallback_started = threading.Event()
    db = Session()
    db.begin()

    def credentials(*args: Any, **kwargs: Any) -> dict[str, Any]:
        started.set()
        assert not db.in_transaction()
        assert release.wait(3)
        return {}

    def fallback(*args: Any, **kwargs: Any) -> None:
        fallback_started.set()

    monkeypatch.setattr(
        model_credentials, "resolve_model_call_credentials", credentials
    )
    monkeypatch.setattr(
        model_credentials.crud_ai_model, "get_default_active_model", fallback
    )
    task = asyncio.create_task(
        model_credentials.call_with_default_model_fallback(
            db=db,
            account_id="local-worker-timeout",
            primary_model=SimpleNamespace(
                id="primary", model_identifier="local", provider_name="local"
            ),
            caller=lambda *a: "done",
            operation_name="local-timeout",
            attempt_timeout=0.02,
        )
    )
    assert await asyncio.to_thread(started.wait, 3)
    try:
        await asyncio.sleep(0.06)
        assert not fallback_started.is_set(), (
            "Fallback raced the original session owner"
        )
        assert not task.done()
    finally:
        release.set()
        try:
            timeout_result = await asyncio.wait_for(task, timeout=3)
        finally:
            db.close()
        assert timeout_result is None
        assert fallback_started.is_set()


@pytest.mark.asyncio
async def test_anyio_cancellation_drains_worker_without_blocking_loop() -> None:
    """ASGI-style cancellation must wait for the worker while timers still run."""
    import anyio

    started = threading.Event()
    release = threading.Event()
    finished = threading.Event()
    scope_ready = asyncio.Event()
    scopes: list[anyio.CancelScope] = []
    returned = False

    def operation() -> None:
        started.set()
        try:
            assert release.wait(3)
        finally:
            finished.set()

    async def request() -> None:
        nonlocal returned
        with anyio.CancelScope() as scope:
            scopes.append(scope)
            scope_ready.set()
            try:
                await run_db_off_loop(operation)
            finally:
                returned = True
                assert finished.is_set(), "Dependency cleanup raced worker"

    task = asyncio.create_task(request())
    await scope_ready.wait()
    assert await asyncio.to_thread(started.wait, 3)
    watchdog = threading.Timer(1, release.set)
    watchdog.start()
    try:
        scopes[0].cancel()
        await asyncio.sleep(0.03)
        assert not release.is_set(), "Loop failed to progress before watchdog"
        assert not returned
    finally:
        release.set()
        drained = await task
        watchdog.cancel()
    assert drained is None
    assert returned and finished.is_set()


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["mcp_http", "oauth"])
async def test_mcp_deferred_usage_runs_off_loop(
    db_engine: Engine,
    committed_auth_identity: tuple[UUID, UUID, str, str],
    monkeypatch: pytest.MonkeyPatch,
    kind: str,
) -> None:
    """Closing the MCP auth session can issue a deferred credential update."""
    from starlette.requests import HTTPConnection
    from preloop.services import mcp_http, oauth_provider

    _, _, _, token = committed_auth_identity
    loop_thread = threading.get_ident()
    updates: list[int] = []

    def observe_update(
        conn: Any,
        cursor: Any,
        statement: str,
        parameters: Any,
        context: Any,
        executemany: bool,
    ) -> None:
        if statement.startswith("UPDATE api_key"):
            updates.append(threading.get_ident())

    event.listen(db_engine, "before_cursor_execute", observe_update)
    try:
        if kind == "mcp_http":
            monkeypatch.setattr(mcp_http, "get_db", lambda: iter([Session(db_engine)]))
            conn = HTTPConnection(
                {
                    "type": "http",
                    "headers": [(b"authorization", f"Bearer {token}".encode())],
                }
            )
            result = await mcp_http.PreloopBearerAuthBackend().authenticate(conn)
        else:
            monkeypatch.setattr(oauth_provider, "_get_db", lambda: Session(db_engine))
            provider = oauth_provider.PreloopOAuthProvider("https://example.invalid")
            result = await provider.load_access_token(token)
        assert result is not None
        assert updates and loop_thread not in updates
    finally:
        event.remove(db_engine, "before_cursor_execute", observe_update)


@pytest.mark.asyncio
async def test_auth_cleanup_can_release_connection_when_workers_are_busy() -> None:
    """A worker waiting for a checkout must not prevent session cleanup."""
    import anyio

    limiter = anyio.to_thread.current_default_thread_limiter()
    original = limiter.total_tokens
    limiter.total_tokens = 1
    try:
        async with limiter:
            closed = threading.Event()
            cleanup = asyncio.create_task(
                run_db_off_loop(closed.set, releasing_connection=True)
            )
            done, _ = await asyncio.wait({cleanup}, timeout=1)
        await cleanup
        assert done and closed.is_set()
    finally:
        limiter.total_tokens = original
