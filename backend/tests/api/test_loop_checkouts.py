"""Nothing on the request path may take a pooled connection on the event loop.

A checkout on the loop stops the whole process while it waits. The guard here
watches real pools, so it also catches a query hidden behind helpers, which
the source-level ratchet in ``test_event_loop_pool_wait`` cannot see.
"""

from __future__ import annotations

import asyncio
import sqlite3
import threading
import time
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import AsyncExitStack, contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID, uuid4

import httpx
import pytest
import pytest_asyncio
from anyio import to_thread
from fastapi import HTTPException
from sqlalchemy import Engine, create_engine, event, text
from sqlalchemy.exc import TimeoutError as PoolTimeoutError
from sqlalchemy.orm import Session
from sqlalchemy.pool import AsyncAdaptedQueuePool, QueuePool
from starlette.requests import HTTPConnection
from starlette.websockets import WebSocketDisconnect

from preloop.api.app import create_app
from preloop.api.auth.jwt import create_access_token, get_user_from_token_if_valid
from preloop.api.endpoints import mcp, runners
from preloop.api.loop_safety import run_db_off_loop
from preloop.models import models
from preloop.models.crud import crud_account, crud_api_key, crud_user
from preloop.models.crud.access_rule import CRUDAccessRule
from preloop.models.crud.oauth_mcp_token import crud_oauth_mcp_access_token
from preloop.models.db import request_pool
from preloop.models.db import session as sessions
from preloop.models.db.request_pool import (
    RequestQueuePool,
    refuse_checkout_waits_on_this_loop,
)
from preloop.plugins import account_hooks
from preloop.services import policy_evaluator
from preloop.services.execution_event_cost import ExecutionRecipient
from preloop.services.mcp_http import PreloopBearerAuthBackend
from preloop.services.oauth_provider import PreloopOAuthProvider
from preloop.services.websocket_manager import WebSocketManager

PERMISSION_CHECK = "/api/v1/agents/permission-check"


@contextmanager
def recorded_loop_checkouts(
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[list[str]]:
    """Collect every synchronous checkout made while a loop runs this thread."""
    found: list[str] = []
    original = QueuePool._do_get

    def watched(self: QueuePool) -> Any:
        if not isinstance(self, AsyncAdaptedQueuePool):
            try:
                asyncio.get_running_loop()
            except RuntimeError:
                pass
            else:
                found.append(" < ".join(request_pool._capture_callsite(4)) or "test")
        return original(self)

    with monkeypatch.context() as patch:
        patch.setattr(QueuePool, "_do_get", watched)
        yield found


@dataclass(frozen=True)
class Identity:
    """A committed account with one user and one onboarded agent."""

    account_id: UUID
    user_id: UUID
    session_token: str
    agent_token: str


@pytest.fixture
def identity(db_engine: Engine) -> Iterator[Identity]:
    """Commit an account that connections outside the test can see."""
    suffix = uuid4().hex
    with Session(db_engine, expire_on_commit=False) as db, db.begin():
        account = crud_account.create(db, obj_in={"is_active": True}, commit=False)
        user = crud_user.create(
            db,
            obj_in={
                "account_id": account.id,
                "email": f"{suffix}@example.com",
                "username": suffix,
                "full_name": "Jane Doe",
                "is_active": True,
                "hashed_password": "synthetic",
                "user_source": "local",
            },
            commit=False,
        )
        now = datetime.now(UTC)
        agent = models.ManagedAgent(
            account_id=account.id,
            agent_kind="codex",
            session_source_type="codex",
            session_source_id=suffix,
            display_name="Test agent",
            lifecycle_updated_at=now,
            last_seen_at=now,
        )
        db.add(agent)
        db.flush()
        _, agent_token = crud_api_key.create_runtime_key(
            db,
            name="test permission hook",
            account_id=account.id,
            user_id=user.id,
            context_data={"managed_agent_id": str(agent.id)},
            commit=False,
        )
    yield Identity(
        account.id, user.id, create_access_token({"sub": str(user.id)}), agent_token
    )
    with Session(db_engine) as db, db.begin():
        db.delete(db.get(models.Account, account.id))
        db.flush()
        person = db.get(models.Person, user.person_id) if user.person_id else None
        if person is not None:
            db.delete(person)


@pytest_asyncio.fixture
async def pools(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Engine]:
    """Give the process a two-connection request pool of its own."""
    monkeypatch.setenv("PRELOOP_SERVICE_ROLE", "api")
    monkeypatch.setenv("DATABASE_POOL_SIZE", "4")
    monkeypatch.setenv("DATABASE_MAX_OVERFLOW", "0")
    monkeypatch.setenv("DATABASE_PERMISSION_SYNC_POOL_SIZE", "2")
    monkeypatch.setenv("DATABASE_PERMISSION_ASYNC_POOL_SIZE", "2")
    for name in ("_engine", "_session_factory", "_permission_sync_factory"):
        monkeypatch.setattr(sessions, name, None)
    async with sessions.async_db_pool_scope():
        engine = await asyncio.to_thread(sessions.get_engine)
        try:
            yield engine
        finally:
            engine.dispose()
            if sessions._permission_sync_factory is not None:
                sessions._permission_sync_factory.kw["bind"].dispose()


@pytest.fixture
def authorizer() -> Iterator[Callable[[Callable[..., Any]], None]]:
    """Register an account authorizer for one test."""
    previous = account_hooks.get_authorizer()
    yield account_hooks.register_authorizer
    account_hooks.register_authorizer(previous)


def _client() -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=create_app(), raise_app_exceptions=False),
        base_url="http://testserver",
    )


async def _ask(client: httpx.AsyncClient, identity: Identity) -> httpx.Response:
    return await client.post(
        PERMISSION_CHECK,
        json={
            "source": "codex_cli",
            "tool_name": "exec_command",
            "tool_input": {"cmd": "pwd"},
            "evaluation_phase": "pre_tool_use",
        },
        headers={"Authorization": f"Bearer {identity.agent_token}"},
    )


@pytest.mark.asyncio
async def test_the_guard_sees_a_checkout_on_the_loop(
    pools: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The guard has to be able to fail, on the loop only."""
    with recorded_loop_checkouts(monkeypatch) as found:
        await asyncio.to_thread(lambda: pools.connect().close())
        assert found == []
        pools.connect().close()
        assert len(found) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("rule", ["allow", "deny", "unavailable"])
async def test_permission_checks_read_access_rules_on_reserved_connections(
    rule: str,
    pools: Engine,
    identity: Identity,
    authorizer: Callable[[Callable[..., Any]], None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Dashboards hold every request connection; the decision stays the same."""
    threads: list[int] = []

    def decide(
        ctx: account_hooks.AuthorizationContext, action: str, resource: Any = None
    ) -> account_hooks.Decision:
        if action != account_hooks.ACTION_TOOL_CALL:
            return account_hooks.ALLOW
        threads.append(threading.get_ident())
        bundle = CRUDAccessRule().bundle(account_id=UUID(str(ctx.account_id)))
        assert bundle["modes"] is not None
        if rule == "unavailable":
            raise PoolTimeoutError("synthetic")
        return account_hooks.Decision(rule, reason="Synthetic rule")  # type: ignore[arg-type]

    authorizer(decide)
    async with _client() as client, AsyncExitStack() as held:
        with recorded_loop_checkouts(monkeypatch) as found:
            for _ in range(2):
                held.enter_context(await asyncio.to_thread(pools.connect))
            assert pools.pool.checkedout() == 2
            response = await _ask(client, identity)
    assert found == []
    assert threads and threading.get_ident() not in threads
    if rule == "unavailable":
        # The hook denies on any server error, so this must never be a 200 allow.
        assert response.status_code == 503, response.text
    else:
        assert response.status_code == 200, response.text
        assert response.json()["decision"] == rule


@pytest.mark.asyncio
@pytest.mark.parametrize(("role", "reserved"), [("api", True), ("gateway", False)])
async def test_only_the_api_process_uses_a_reserved_pool(
    role: str,
    reserved: bool,
    authorizer: Callable[[Callable[..., Any]], None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Other roles have no reserve in their budget and must not open one."""
    monkeypatch.setenv("PRELOOP_SERVICE_ROLE", role)
    scopes: list[bool] = []

    def decide(*_args: Any) -> account_hooks.Decision:
        scopes.append(sessions.in_permission_check_db_scope())
        return account_hooks.Decision("deny", reason="Synthetic rule")

    authorizer(decide)
    decision = await policy_evaluator.evaluate_policy_async(
        AsyncMock(), "example", {}, uuid4(), record=False
    )
    assert decision.action == "deny"
    assert scopes == [reserved]
    assert not sessions.in_permission_check_db_scope()


@pytest.mark.asyncio
async def test_an_authorizer_failure_is_never_an_allow(
    authorizer: Callable[[Callable[..., Any]], None],
) -> None:
    """Moving the check to a worker must not swallow its error."""

    def decide(*_args: Any) -> account_hooks.Decision:
        raise PoolTimeoutError("synthetic")

    authorizer(decide)
    with pytest.raises(PoolTimeoutError):
        await policy_evaluator.evaluate_policy_async(
            AsyncMock(), "example", {}, uuid4(), record=False
        )


@pytest.mark.asyncio
async def test_console_reads_never_check_out_on_the_loop(
    pools: Engine, identity: Identity, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every console read that used to query on the loop."""
    missing = uuid4()
    paths = (
        "account/governance-defaults",
        f"agents/{missing}/governance",
        f"agents/{missing}/credentials",
        f"agents/{missing}/enrollments",
        f"mcp-servers/{missing}",
        "notification-preferences/me",
        "notification-preferences/me/qr-code",
        "policies/export",
        "approval-workflows",
        f"approval-workflows/{missing}",
        f"tool-configurations/{missing}",
        f"tool-configurations/{missing}/approval-condition",
        f"tool-configurations/{missing}/access-rules",
        f"flows/executions/{missing}/logs",
    )
    headers = {"Authorization": f"Bearer {identity.session_token}"}
    async with _client() as client:
        with recorded_loop_checkouts(monkeypatch) as found:
            for path in paths:
                response = await client.get(f"/api/v1/{path}", headers=headers)
                assert response.status_code in {200, 404}, (path, response.text)
                assert found == [], path


@pytest.mark.asyncio
async def test_token_checks_never_check_out_on_the_loop(
    pools: Engine, identity: Identity, monkeypatch: pytest.MonkeyPatch
) -> None:
    """MCP bearer checks and token refreshes happen on every agent's path."""
    provider = PreloopOAuthProvider(base_url="https://example.com")
    async with _client() as client:
        with recorded_loop_checkouts(monkeypatch) as found:
            accepted = await provider.load_access_token(identity.session_token)
            assert accepted is not None
            user = accepted.user
            assert user.id == identity.user_id
            assert user.account_id == identity.account_id
            assert await provider.load_access_token("unknown-token") is None
            assert await provider.load_access_token("a.b.c") is None
            for form in (
                {"grant_type": "refresh_token", "refresh_token": "unknown"},
                {"grant_type": "authorization_code", "code": "unknown"},
            ):
                refused = await client.post("/oauth/token", data=form)
                assert refused.status_code == 400
                assert "access_token" not in refused.json()
    assert found == []


@pytest.mark.asyncio
async def test_a_deactivated_user_loses_mcp_access_at_once(
    pools: Engine, identity: Identity, db_engine: Engine
) -> None:
    """The bearer check still reads current state on every call."""
    provider = PreloopOAuthProvider(base_url="https://example.com")
    assert await provider.load_access_token(identity.session_token) is not None
    with Session(db_engine) as db, db.begin():
        user = db.get(models.User, identity.user_id)
        assert user is not None
        user.is_active = False
    assert await provider.load_access_token(identity.session_token) is None


@pytest.mark.asyncio
async def test_websocket_broadcasts_never_check_out_on_the_loop(
    pools: Engine, identity: Identity, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Delivery rechecks its recipient in the database, off the loop."""
    with Session(pools) as db:
        user = await get_user_from_token_if_valid(identity.session_token, db)
        assert isinstance(user, models.User)
        recipient = ExecutionRecipient.from_user(user)
    manager = WebSocketManager()
    socket = AsyncMock()
    connection = await manager.connect_with_account(socket, str(identity.account_id))
    manager.execution_recipients[connection] = recipient
    with recorded_loop_checkouts(monkeypatch) as found:
        await manager.broadcast_json(
            {
                "type": "status_update",
                "execution_id": str(uuid4()),
                "account_id": str(identity.account_id),
            },
            account_id=str(identity.account_id),
        )
    assert found == []
    # An execution nobody can read is delivered to nobody.
    socket.send_text.assert_not_awaited()


@pytest.fixture
def full_pool() -> Iterator[Engine]:
    """A request pool whose only connection is taken."""
    engine = create_engine(
        "sqlite://",
        creator=lambda: sqlite3.connect(":memory:", check_same_thread=False),
        poolclass=RequestQueuePool,
        pool_size=1,
        max_overflow=0,
        pool_timeout=30,
    )
    yield engine
    engine.dispose()


@pytest.mark.asyncio
async def test_a_full_pool_fails_at_once_on_the_serving_loop(
    full_pool: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """What still queries on the loop gets the error without the freeze."""

    def would_wait(_pool: QueuePool) -> Any:
        raise AssertionError("the event loop waited for a connection")

    with full_pool.connect(), refuse_checkout_waits_on_this_loop():
        with monkeypatch.context() as patch:
            patch.setattr(QueuePool, "_do_get", would_wait)
            with pytest.raises(PoolTimeoutError):
                full_pool.connect()
    with refuse_checkout_waits_on_this_loop():
        full_pool.connect().close()


@pytest.mark.asyncio
async def test_a_worker_thread_still_waits_its_turn(full_pool: Engine) -> None:
    """Only the loop is refused; a worker gets the next free connection."""
    with refuse_checkout_waits_on_this_loop():
        held = full_pool.connect()
        waiter = asyncio.create_task(
            asyncio.to_thread(lambda: full_pool.connect().close())
        )
        pool = full_pool.pool
        assert isinstance(pool, QueuePool)
        while not pool._pool.not_empty._waiters:  # type: ignore[attr-defined]
            await asyncio.sleep(0)
        held.close()
        await asyncio.wait_for(waiter, 5)


@pytest.mark.asyncio
async def test_other_loops_keep_their_wait(
    full_pool: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Workers and scripts are not serving requests; nothing changes there."""
    waited: list[bool] = []

    def wait(_pool: QueuePool) -> Any:
        waited.append(True)
        raise PoolTimeoutError("synthetic")

    with full_pool.connect():
        monkeypatch.setattr(QueuePool, "_do_get", wait)
        with pytest.raises(PoolTimeoutError):
            full_pool.connect()
    assert waited == [True]


@pytest.mark.asyncio
async def test_losing_the_last_connection_to_a_worker_does_not_wait(
    full_pool: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A worker may take the last connection while the loop is asking for it."""
    pool = full_pool.pool
    assert isinstance(pool, RequestQueuePool)
    full_pool.connect().close()
    taken: list[Any] = []
    get = pool._pool.get

    def raced(block: bool = True, timeout: float | None = None) -> Any:
        assert not block, "the event loop would wait here"
        if not taken:
            worker = threading.Thread(target=lambda: taken.append(get(False)))
            worker.start()
            worker.join(5)
        return get(False)

    monkeypatch.setattr(pool._pool, "get", raced)
    with refuse_checkout_waits_on_this_loop():
        with pytest.raises(PoolTimeoutError):
            full_pool.connect()
    assert len(taken) == 1


@pytest.mark.asyncio
async def test_a_failed_connect_on_the_loop_gives_its_slot_back() -> None:
    """A database that is briefly down must not shrink the pool."""
    attempts: list[bool] = []

    def connect() -> Any:
        attempts.append(True)
        if len(attempts) == 1:
            raise sqlite3.OperationalError("synthetic")
        return sqlite3.connect(":memory:", check_same_thread=False)

    pool = RequestQueuePool(connect, pool_size=1, max_overflow=0)
    with refuse_checkout_waits_on_this_loop():
        with pytest.raises(sqlite3.OperationalError):
            pool.connect()
        pool.connect().close()
    pool.dispose()


@contextmanager
def recorded_loop_statements(engine: Engine) -> Iterator[list[str]]:
    """Collect statements sent from this thread, also on a held connection."""
    found: list[str] = []
    thread = threading.get_ident()

    def watch(_conn: Any, _cursor: Any, statement: str, *_: Any) -> None:
        if threading.get_ident() == thread:
            found.append(statement[:120])

    event.listen(engine, "before_cursor_execute", watch)
    try:
        yield found
    finally:
        event.remove(engine, "before_cursor_execute", watch)


@pytest.mark.asyncio
async def test_a_runner_socket_never_queries_on_the_loop(
    pools: Engine,
    identity: Identity,
    db_engine: Engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Connected runners send these frames all day, several times a minute."""
    with Session(db_engine) as db, db.begin():
        runner = models.FlowRunner(
            account_id=identity.account_id,
            name="Test runner",
            token_hash=runners.hash_runner_token("runner-secret"),
            status="offline",
            concurrency=1,
        )
        db.add(runner)
        db.flush()
        runner_id = runner.id
    unknown = str(uuid4())
    frames: list[dict[str, Any]] = [
        {
            "type": "heartbeat",
            "concurrency": 2,
            "docker_available": True,
            "harness_inventory_hash": "synthetic",
            "os_idle_seconds": 5,
        },
        {"type": "heartbeat", "concurrency": 2},
        {"type": "status", "execution_id": unknown, "status": "RUNNING"},
        {"type": "logs", "execution_id": unknown, "lines": ["hello"]},
        {"type": "session_state", "remote_session_id": unknown, "state": "running"},
        {"type": "going_to_sleep"},
    ]
    count = len(frames)
    socket = MagicMock(query_params={"token": "runner-secret"}, headers={})
    socket.accept = AsyncMock()
    socket.close = AsyncMock()
    socket.send_json = AsyncMock()

    async def receive() -> dict[str, Any]:
        if not frames:
            raise WebSocketDisconnect()
        return frames.pop(0)

    socket.receive_json = receive
    with Session(pools) as db, recorded_loop_statements(pools) as statements:
        with recorded_loop_checkouts(monkeypatch) as checkouts:
            await runners.runner_ws(socket, runner_id, db)
    assert not frames
    assert checkouts == []
    assert statements == []
    sent = [call.args[0] for call in socket.send_json.await_args_list]
    assert sent[0]["type"] == "hello"
    assert not [frame for frame in sent if frame["type"] == "error"], sent
    assert len([frame for frame in sent if frame["type"] == "ack"]) >= count - 1
    with Session(db_engine) as db:
        saved = db.get(models.FlowRunner, runner_id)
        assert saved is not None
        assert saved.reported_concurrency == 2
        assert saved.status == "offline"


@pytest.mark.asyncio
async def test_a_runner_with_a_wrong_token_is_still_refused(
    pools: Engine, identity: Identity, db_engine: Engine
) -> None:
    """Moving the check to a worker must not admit anybody."""
    with Session(db_engine) as db, db.begin():
        runner = models.FlowRunner(
            account_id=identity.account_id,
            name="Test runner",
            token_hash=runners.hash_runner_token("runner-secret"),
            status="offline",
            concurrency=1,
        )
        db.add(runner)
        db.flush()
        runner_id = runner.id
    socket = MagicMock(query_params={"token": "wrong"}, headers={})
    for name in ("accept", "close", "send_json", "receive_json"):
        setattr(socket, name, AsyncMock())
    with Session(pools) as db:
        await runners.runner_ws(socket, runner_id, db)
    socket.send_json.assert_awaited_once_with(
        {"type": "error", "error": "unauthorized"}
    )
    socket.close.assert_awaited_once_with(code=1008)
    socket.receive_json.assert_not_awaited()


@pytest.mark.asyncio
async def test_mcp_requests_never_query_on_the_loop(
    pools: Engine, identity: Identity, db_engine: Engine
) -> None:
    """Every MCP request resolves its credential, OAuth clients twice over."""
    with Session(db_engine) as db:
        user = db.get(models.User, identity.user_id)
        assert user is not None
        crud_oauth_mcp_access_token.create(
            db,
            token="synthetic-oauth-token",
            client_id="synthetic-client",
            user_id=identity.user_id,
            account_id=identity.account_id,
            scopes=[],
            auth_generation=user.auth_generation,
            expires_at=int(time.time()) + 600,
        )
    backend = PreloopBearerAuthBackend()

    async def authenticate(token: str) -> Any:
        header = (b"authorization", f"Bearer {token}".encode())
        return await backend.authenticate(
            HTTPConnection({"type": "http", "path": "/mcp/v1", "headers": [header]})
        )

    with recorded_loop_statements(pools) as statements:
        for token in (
            identity.session_token,
            identity.agent_token,
            "synthetic-oauth-token",
        ):
            result = await authenticate(token)
            assert result is not None, token
            account = result[1].access_token.user.account_id
            assert str(account) == str(identity.account_id)
        assert await authenticate("unknown-token") is None
        with Session(db_engine) as db:
            stored = crud_oauth_mcp_access_token.get_by_token(
                db, token="synthetic-oauth-token"
            )
            assert stored is not None
            crud_oauth_mcp_access_token.revoke(db, obj=stored)
        assert await authenticate("synthetic-oauth-token") is None
    assert statements == []


@pytest.mark.asyncio
async def test_issue_tools_never_query_on_the_loop(
    pools: Engine,
    identity: Identity,
    db_engine: Engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Agents look issues up all day; another account's issue stays hidden."""
    keys = {}
    with Session(db_engine) as db, db.begin():
        other = crud_account.create(
            db, obj_in={"organization_name": "Other Org"}, commit=False
        )
        db.flush()
        other_id = other.id
        for account_id in (identity.account_id, other_id):
            mark = uuid4().hex[:8]
            tracker = models.Tracker(
                account_id=account_id,
                name=f"Tracker {mark}",
                tracker_type="github",
                api_key="synthetic",
                is_active=True,
            )
            organization = models.Organization(
                name="example", identifier=f"example-{mark}", tracker=tracker
            )
            project = models.Project(
                name="demo",
                identifier=f"demo-{mark}",
                slug=f"example-{mark}/demo",
                organization=organization,
            )
            issue = models.Issue(
                title="Example issue",
                key=f"example-{mark}/demo#1",
                external_id=mark,
                status="opened",
                project=project,
                tracker=tracker,
            )
            rule = models.TrackerScopeRule(
                tracker=tracker,
                scope_type="ORGANIZATION",
                rule_type="INCLUDE",
                identifier=organization.identifier,
            )
            db.add_all([issue, rule])
            keys[account_id] = issue.key
    request = HTTPConnection(
        {
            "type": "http",
            "headers": [
                (b"authorization", f"Bearer {identity.session_token}".encode())
            ],
        }
    )
    monkeypatch.setattr(mcp, "get_http_request", lambda: request)

    with recorded_loop_statements(pools) as statements:
        found = await mcp.get_issue(keys[identity.account_id])
        assert found.key == keys[identity.account_id]
        assert found.project == "demo"
        listed = await mcp.search_issues("")
        assert [row.item.key for row in listed.results] == [keys[identity.account_id]]
    assert statements == []

    with pytest.raises(HTTPException) as refused:
        await mcp.get_issue(keys[other_id])
    assert refused.value.status_code == 404


@pytest_asyncio.fixture
async def two_workers() -> AsyncIterator[None]:
    """Leave the process fewer shared worker threads than callers."""
    limiter = to_thread.current_default_thread_limiter()
    before = limiter.total_tokens
    limiter.total_tokens = 2
    yield
    limiter.total_tokens = before


@pytest.mark.asyncio
async def test_a_step_that_holds_a_connection_needs_no_shared_worker(
    full_pool: Engine,
) -> None:
    """Otherwise the workers wait for the connection and it waits for them."""
    limiter = to_thread.current_default_thread_limiter()
    before, limiter.total_tokens = limiter.total_tokens, 1
    try:
        with Session(full_pool) as holder:
            await run_db_off_loop(lambda: holder.execute(text("SELECT 1")))
            waiter = asyncio.create_task(
                run_db_off_loop(lambda: full_pool.connect().close())
            )
            while not limiter.borrowed_tokens:
                await asyncio.sleep(0)
            await asyncio.wait_for(
                run_db_off_loop(
                    lambda: holder.execute(text("SELECT 1")), session=holder
                ),
                5,
            )
            await run_db_off_loop(holder.close, releasing_connection=True)
            await asyncio.wait_for(waiter, 5)
    finally:
        limiter.total_tokens = before


@pytest.mark.asyncio
async def test_a_burst_of_runners_and_mcp_requests_cannot_wedge_the_pool(
    pools: Engine, identity: Identity, db_engine: Engine, two_workers: None
) -> None:
    """Neither is admitted like a dashboard read, so each must finish alone."""
    count = 12
    with Session(db_engine) as db, db.begin():
        rows = [
            models.FlowRunner(
                account_id=identity.account_id,
                name=f"Test runner {number}",
                token_hash=runners.hash_runner_token(f"runner-secret-{number}"),
                status="offline",
                concurrency=1,
            )
            for number in range(count)
        ]
        db.add_all(rows)
        db.flush()
        runner_ids = [row.id for row in rows]
    backend = PreloopBearerAuthBackend()

    async def connect(number: int) -> None:
        socket = MagicMock(
            query_params={"token": f"runner-secret-{number}"}, headers={}
        )
        for name in ("accept", "close", "send_json"):
            setattr(socket, name, AsyncMock())
        socket.receive_json = AsyncMock(
            side_effect=[{"type": "heartbeat"}] * 3 + [WebSocketDisconnect()]
        )
        with Session(pools) as db:
            await runners.runner_ws(socket, runner_ids[number], db)
        sent = [call.args[0]["type"] for call in socket.send_json.await_args_list]
        assert sent == ["hello", "ack", "ack", "ack"]

    async def sign_in() -> None:
        header = (b"authorization", f"Bearer {identity.agent_token}".encode())
        connection = HTTPConnection(
            {"type": "http", "path": "/mcp/v1", "headers": [header]}
        )
        assert await backend.authenticate(connection) is not None

    await asyncio.wait_for(
        asyncio.gather(
            *(connect(number) for number in range(count)),
            *(sign_in() for _ in range(count)),
        ),
        30,
    )
    assert pools.pool.checkedout() == 0  # type: ignore[attr-defined]
