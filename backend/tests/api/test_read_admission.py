"""Dashboard reads are admitted only while they can finish."""

from __future__ import annotations

import asyncio
import sqlite3
import threading
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from typing import Any
from unittest.mock import Mock

import anyio.to_thread
import httpx
import pytest
from fastapi import Depends, FastAPI, HTTPException
from fastapi.responses import JSONResponse, StreamingResponse
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import TimeoutError as PoolTimeoutError
from sqlalchemy.orm import Session
from sqlalchemy.pool import QueuePool

from preloop.api import heavy_routes
from preloop.api.auth.jwt import create_access_token
from preloop.api.middleware import read_admission
from preloop.api.middleware.read_admission import (
    ReadAdmissionMiddleware,
    read_admission_limit,
)

SESSION = {"Authorization": f"Bearer {create_access_token({'sub': 'jane'})}"}
KEY = {"Authorization": "Bearer an-api-key-without-periods"}
DOTTED_KEY = {"Authorization": "Bearer synthetic.dotted.credential"}


def _signed(**claims: Any) -> dict[str, str]:
    """A token this server signed that is not a console session."""
    token = create_access_token({"sub": "jane", **claims})
    return {"Authorization": f"Bearer {token}"}


THREADS = 4
CONNECTIONS = 2


def _client(app: Any) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, raise_app_exceptions=False),
        base_url="http://testserver",
    )


class _Held:
    """An app whose requests stay inside until the test lets them go."""

    def __init__(self) -> None:
        self.inside = 0
        self.entered = asyncio.Condition()
        self.release = asyncio.Event()

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        async with self.entered:
            self.inside += 1
            self.entered.notify_all()
        await self.release.wait()
        await JSONResponse({"ok": True})(scope, receive, send)

    async def wait_for(self, count: int) -> None:
        async with self.entered:
            async with asyncio.timeout(5):
                await self.entered.wait_for(lambda: self.inside >= count)


@pytest.mark.asyncio
async def test_a_read_that_cannot_start_is_refused_and_never_runs() -> None:
    """The refusal is retryable, and it is not an answer from the handler."""
    held = _Held()
    async with _client(ReadAdmissionMiddleware(held, limit=1, wait=0.01)) as client:
        first = asyncio.create_task(client.get("/api/v1/flows", headers=SESSION))
        await held.wait_for(1)
        refused = await client.get("/api/v1/flows", headers=SESSION)
        assert refused.status_code == 503
        assert int(refused.headers["Retry-After"]) > 0
        assert held.inside == 1

        held.release.set()
        assert (await first).status_code == 200
        assert (await client.get("/api/v1/flows", headers=SESSION)).status_code == 200


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("method", "path", "headers"),
    [
        ("GET", "/api/v1/health", SESSION),
        ("GET", "/api/v1/ping", SESSION),
        ("POST", "/api/v1/agents/permission-check", KEY),
        ("GET", "/api/v1/agents/permission-check/1", SESSION),
        ("GET", "/openai/v1/models", KEY),
        ("POST", "/openai/v1/responses", SESSION),
        ("POST", "/mcp/v1", SESSION),
        ("GET", "/api/v1/approval-requests", KEY),
        ("GET", "/api/v1/approval-requests", DOTTED_KEY),
        ("GET", "/api/v1/ai-models", _signed(purpose="channel_action")),
        ("GET", "/api/v1/ai-models", _signed(refresh=True)),
        ("GET", "/api/v1/ai-models", _signed(sid="cli-login")),
        ("POST", "/api/v1/approval-requests/1/approve", SESSION),
        ("GET", "/api/v1/features", {}),
    ],
)
async def test_other_traffic_never_queues_behind_dashboards(
    method: str, path: str, headers: dict[str, str]
) -> None:
    """Probes, decisions, gateway calls, keys and writes ignore a full gate."""
    held = _Held()
    async with _client(ReadAdmissionMiddleware(held, limit=1, wait=0)) as client:
        read = asyncio.create_task(client.get("/api/v1/flows", headers=SESSION))
        await held.wait_for(1)
        other = asyncio.create_task(client.request(method, path, headers=headers))
        await held.wait_for(2)
        held.release.set()
        assert (await other).status_code == 200
        assert (await read).status_code == 200


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["error", "cancelled"])
async def test_a_failed_read_gives_its_place_back(failure: str) -> None:
    """Neither an exception nor a disconnect may shrink the gate."""
    started = asyncio.Event()

    async def app(scope: Any, receive: Any, send: Any) -> None:
        if scope["path"].endswith("ok"):
            await JSONResponse({})(scope, receive, send)
            return
        started.set()
        if failure == "error":
            raise RuntimeError("synthetic")
        await asyncio.Event().wait()

    async with _client(ReadAdmissionMiddleware(app, limit=1, wait=0)) as client:
        task = asyncio.create_task(client.get("/api/v1/bad", headers=SESSION))
        await started.wait()
        if failure == "cancelled":
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        assert (await client.get("/api/v1/ok", headers=SESSION)).status_code == 200


@pytest.mark.asyncio
async def test_a_slow_download_does_not_keep_a_place() -> None:
    """A stream lasts as long as its client reads."""
    streaming = asyncio.Event()
    finish = asyncio.Event()

    async def rows() -> AsyncIterator[bytes]:
        yield b"first"
        streaming.set()
        await finish.wait()
        yield b"last"

    async def app(scope: Any, receive: Any, send: Any) -> None:
        response = (
            StreamingResponse(rows())
            if scope["path"].endswith("export")
            else JSONResponse({})
        )
        await response(scope, receive, send)

    async with _client(ReadAdmissionMiddleware(app, limit=1, wait=0)) as client:
        export = asyncio.create_task(client.get("/api/v1/export", headers=SESSION))
        await streaming.wait()
        assert (await client.get("/api/v1/flows", headers=SESSION)).status_code == 200
        finish.set()
        assert (await export).content == b"firstlast"


@pytest.mark.asyncio
async def test_queued_heavy_reads_leave_room_for_light_ones(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A heavy read waiting for its own limiter lends its place to others."""
    monkeypatch.setenv("HEAVY_ROUTE_CONCURRENCY", "1")
    heavy_routes._limiters.clear()
    running = threading.Event()
    release = threading.Event()
    app = FastAPI()

    @app.get("/api/v1/heavy")
    @heavy_routes.heavy_route
    def heavy() -> dict[str, bool]:
        running.set()
        assert release.wait(10)
        return {"ok": True}

    @app.get("/api/v1/light")
    async def light() -> dict[str, bool]:
        return {"ok": True}

    app.add_middleware(ReadAdmissionMiddleware, limit=2, wait=5)
    try:
        async with _client(app) as client:
            reads = [
                asyncio.create_task(client.get("/api/v1/heavy", headers=SESSION))
                for _ in range(4)
            ]
            assert await asyncio.to_thread(running.wait, 5)
            light_read = await client.get("/api/v1/light", headers=SESSION)
            assert light_read.status_code == 200
            assert not any(read.done() for read in reads)
            release.set()
            assert [(await read).status_code for read in reads] == [200] * 4
    finally:
        release.set()
        heavy_routes._limiters.clear()


@pytest.mark.asyncio
async def test_a_heavy_read_is_refused_when_its_queue_does_not_move(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The heavy queue is bounded too, and a refusal leaks no heavy slot."""
    monkeypatch.setenv("HEAVY_ROUTE_CONCURRENCY", "1")
    monkeypatch.setattr(heavy_routes, "HEAVY_QUEUE_SECONDS", 0.01)
    heavy_routes._limiters.clear()
    app = FastAPI()

    @app.get("/api/v1/heavy")
    @heavy_routes.heavy_route
    def heavy() -> dict[str, bool]:
        return {"ok": True}

    app.add_middleware(ReadAdmissionMiddleware, limit=2, wait=5)
    try:
        async with _client(app) as client:
            limiter = heavy_routes.heavy_route_limiter()
            async with limiter:
                refused = await client.get("/api/v1/heavy", headers=SESSION)
            assert refused.status_code == 503
            assert refused.headers["Retry-After"]
            assert limiter.borrowed_tokens == 0
            served = await client.get("/api/v1/heavy", headers=SESSION)
            assert served.status_code == 200
    finally:
        heavy_routes._limiters.clear()


class _Checkouts:
    """Count threads waiting for a connection in a small pool."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.waiting = 0
        self.most_waiting = 0
        self.all_threads_waiting = threading.Event()


@pytest.fixture
def small_pool(
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[tuple[Engine, _Checkouts]]:
    """A pool smaller than the worker pool, with its waits observed."""
    checkouts = _Checkouts()
    original = QueuePool._do_get

    def observed(self: QueuePool) -> Any:
        full = self.checkedout() >= CONNECTIONS
        with checkouts.lock:
            checkouts.waiting += full
            checkouts.most_waiting = max(checkouts.most_waiting, checkouts.waiting)
            if checkouts.waiting == THREADS:
                checkouts.all_threads_waiting.set()
        try:
            return original(self)
        finally:
            with checkouts.lock:
                checkouts.waiting -= full

    monkeypatch.setattr(QueuePool, "_do_get", observed)
    engine = create_engine(
        "sqlite://",
        creator=lambda: sqlite3.connect(":memory:", check_same_thread=False),
        poolclass=QueuePool,
        pool_size=CONNECTIONS,
        max_overflow=0,
        pool_timeout=1,
    )
    yield engine, checkouts
    engine.dispose()


def _two_step_app(engine: Engine, before_handler: Callable[[], Awaitable[None]]) -> Any:
    """Authenticate in one worker thread and answer in another, as reads do."""
    app = FastAPI()

    @app.exception_handler(PoolTimeoutError)
    async def full(_request: Any, _error: PoolTimeoutError) -> JSONResponse:
        return JSONResponse({}, status_code=503)

    def session() -> Iterator[Session]:
        with Session(engine) as db:
            yield db

    def authenticate(db: Session = Depends(session)) -> None:
        db.execute(text("SELECT 1"))

    async def pause(_auth: None = Depends(authenticate)) -> None:
        await before_handler()

    @app.get("/api/v1/read")
    def read(
        _auth: None = Depends(pause), db: Session = Depends(session)
    ) -> dict[str, bool]:
        db.execute(text("SELECT 1"))
        return {"ok": True}

    @app.get("/api/v1/health")
    def health() -> dict[str, bool]:
        return {"ok": True}

    return app


@pytest.mark.asyncio
async def test_without_admission_threads_and_connections_block_each_other(
    small_pool: tuple[Engine, _Checkouts],
) -> None:
    """Pin the failure: holders need a thread, and every thread needs a holder."""
    engine, checkouts = small_pool

    async def until_threads_are_gone() -> None:
        while not checkouts.all_threads_waiting.is_set():
            await asyncio.sleep(0)

    limiter = anyio.to_thread.current_default_thread_limiter()
    before, limiter.total_tokens = limiter.total_tokens, THREADS
    try:
        async with _client(_two_step_app(engine, until_threads_are_gone)) as client:
            burst = [
                asyncio.create_task(client.get("/api/v1/read", headers=SESSION))
                for _ in range(CONNECTIONS + THREADS)
            ]
            async with asyncio.timeout(10):
                results = await asyncio.gather(*burst)
        assert checkouts.most_waiting == THREADS
        assert 503 in {result.status_code for result in results}
    finally:
        limiter.total_tokens = before


@pytest.mark.asyncio
async def test_with_admission_every_read_finishes_and_no_thread_waits(
    small_pool: tuple[Engine, _Checkouts],
) -> None:
    """The same burst completes, and a probe gets a thread throughout."""
    engine, checkouts = small_pool

    async def yield_to_the_burst() -> None:
        await asyncio.sleep(0)

    app = _two_step_app(engine, yield_to_the_burst)
    app.add_middleware(ReadAdmissionMiddleware, limit=CONNECTIONS, wait=10)
    limiter = anyio.to_thread.current_default_thread_limiter()
    before, limiter.total_tokens = limiter.total_tokens, THREADS
    try:
        async with _client(app) as client:
            burst = [
                asyncio.create_task(client.get("/api/v1/read", headers=SESSION))
                for _ in range(10 * THREADS)
            ]
            probe = await client.get("/api/v1/health")
            results = await asyncio.gather(*burst)
        assert probe.status_code == 200
        assert {result.status_code for result in results} == {200}
        assert checkouts.most_waiting == 0
    finally:
        limiter.total_tokens = before


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [401, 403, 404])
async def test_an_admitted_read_keeps_its_own_refusal(status: int) -> None:
    """Admission decides when a request runs, never what it may see."""
    app = FastAPI()

    @app.get("/api/v1/read")
    async def read() -> None:
        raise HTTPException(status)

    app.add_middleware(ReadAdmissionMiddleware, limit=1, wait=0)
    async with _client(app) as client:
        response = await client.get("/api/v1/read", headers=SESSION)
    assert response.status_code == status


def test_the_limit_leaves_connections_for_everything_else(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Derived from the pool, overridable, and never larger by accident."""
    monkeypatch.setenv("PRELOOP_SERVICE_ROLE", "api")
    monkeypatch.setenv("DATABASE_PERMISSION_SYNC_POOL_SIZE", "2")
    monkeypatch.delenv("DASHBOARD_READ_CONCURRENCY", raising=False)
    monkeypatch.setenv("DATABASE_POOL_SIZE", "8")
    monkeypatch.setenv("DATABASE_MAX_OVERFLOW", "12")
    assert read_admission_limit() == 14
    monkeypatch.setenv("DASHBOARD_READ_CONCURRENCY", "nonsense")
    assert read_admission_limit() == 14
    monkeypatch.setenv("DASHBOARD_READ_CONCURRENCY", "5")
    assert read_admission_limit() == 5
    monkeypatch.setenv("DASHBOARD_READ_CONCURRENCY", "0")
    assert read_admission_limit() is None
    monkeypatch.delenv("DASHBOARD_READ_CONCURRENCY")
    monkeypatch.setenv("DATABASE_POOL_SIZE", "1")
    monkeypatch.setenv("DATABASE_MAX_OVERFLOW", "0")
    assert read_admission_limit() == 1
    monkeypatch.setenv("DATABASE_MAX_OVERFLOW", "-1")
    assert read_admission_limit() is None
    monkeypatch.setenv("DASHBOARD_READ_WAIT_SECONDS", "nonsense")
    assert read_admission._wait_seconds() == read_admission.DEFAULT_WAIT_SECONDS


@pytest.mark.asyncio
async def test_refusals_are_marked_and_logged_as_a_count(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The console knows what to retry, and a burst does not flood the log."""
    warn = Mock()
    now = [100.0]
    monkeypatch.setattr(read_admission.logger, "warning", warn)
    monkeypatch.setattr(read_admission, "monotonic", lambda: now[0])
    held = _Held()
    async with _client(ReadAdmissionMiddleware(held, limit=1, wait=0)) as client:
        first = asyncio.create_task(client.get("/api/v1/flows", headers=SESSION))
        await held.wait_for(1)
        for _ in range(5):
            refused = await client.get("/api/v1/flows", headers=SESSION)
            assert refused.status_code == 503
            assert refused.headers["Preloop-Refusal"] == "dashboard-read"
        assert [call.args[1:] for call in warn.call_args_list] == [(1, 1)]
        now[0] += read_admission.WARNING_INTERVAL_SECONDS
        await client.get("/api/v1/flows", headers=SESSION)
        assert [call.args[1:] for call in warn.call_args_list] == [(1, 1), (5, 1)]
        held.release.set()
        assert "Preloop-Refusal" not in (await first).headers
