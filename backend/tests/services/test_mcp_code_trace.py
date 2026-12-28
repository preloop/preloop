"""Read-only execution storage and controls with isolated short-lived sessions."""

from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from fastmcp.tools import Tool
from httpx import ASGITransport, AsyncClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from preloop.api.endpoints import mcp_code_executions as api
from preloop.models import models
from preloop.models.crud import mcp_code_execution as storage
from preloop.services import db_executor
from preloop.services import mcp_code_trace as traces
from preloop.services.dynamic_mcp_server import UserContext
from preloop.services.mcp_code_catalog import CodeEntry


def _identity_dependency(other: UserContext) -> Callable[[], UserContext]:
    return lambda: other


@pytest.fixture
def owner(monkeypatch: pytest.MonkeyPatch) -> Iterator[UserContext]:
    engine = create_engine(
        "sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False}
    )
    models.MCPCodeExecution.__table__.create(engine)

    def sessions() -> Iterator[Session]:
        yield Session(engine)

    monkeypatch.setattr(db_executor, "get_db_session", sessions)
    yield UserContext(
        str(uuid4()),
        str(uuid4()),
        "test",
        api_key_id=str(uuid4()),
        runtime_session_id=str(uuid4()),
    )
    engine.dispose()


@pytest.mark.asyncio
async def test_partial_receipts_and_redaction(owner: UserContext) -> None:
    trace = await traces.begin(owner, "private source", {"calls": 16})
    entry = CodeEntry(
        "stable",
        "list",
        "list",
        "demo",
        "server",
        Tool(name="list", parameters={}),
        "read",
        "list",
    )
    child = await trace.claim(entry)
    await trace.record(child, audit_id=child, cost=0.1)
    with pytest.raises(traces.TraceUnavailableError):
        await trace.record(child)
    await trace.record(await trace.claim(None), "denied")
    assert await trace.finish("private upstream error", {"calls": 2}) == "partial"
    result = await traces.status(owner, UUID(trace.execution_id), cancel=True)
    assert result and result.usage == {"calls": 2} and result.error == "tool_failed"
    assert result.cancel_requested is False
    first, second = result.children
    assert (first.sequence, first.audit_id, first.server_id, first.tool_id) == (
        1,
        child,
        "server",
        "stable",
    )
    assert first.cost == 0.1 and first.latency_ms is not None
    assert second.sequence == 2 and second.policy == "denied" and second.tool_id is None
    assert "private" not in result.model_dump_json()
    assert owner.api_key_id not in result.model_dump_json()
    assert owner.runtime_session_id not in result.model_dump_json()


@pytest.mark.asyncio
async def test_controls(owner: UserContext) -> None:
    app = FastAPI()
    app.include_router(api.router)
    trace = await traces.begin(owner, "source", {})
    child = await trace.claim(None)
    path = "/mcp/executions/" + trace.execution_id
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://example.com"
    ) as client:
        assert (await client.get(path)).status_code == 401
        for field in (
            "account_id",
            "user_id",
            "api_key_id",
            "managed_agent_id",
            "runtime_session_id",
            "oauth_client_id",
        ):
            other = UserContext(
                owner.user_id,
                owner.account_id,
                "other",
                api_key_id=owner.api_key_id,
                runtime_session_id=owner.runtime_session_id,
            )
            setattr(other, field, str(uuid4()))
            app.dependency_overrides[api._caller] = _identity_dependency(other)
            assert (await client.get(path)).status_code == 404
            assert (await client.post(path + "/cancel")).status_code == 404
        assert not await trace.cancelled()
        app.dependency_overrides[api._caller] = lambda: owner
        response = await client.post(path + "/cancel")
        assert response.status_code == 200 and response.json()["cancel_requested"]
        assert response.json()["children"][0]["state"] == "dispatched"
        assert await trace.cancelled()
        with pytest.raises(traces.TraceCancelledError):
            await trace.claim(None)
        await trace.record(child)
        assert await trace.finish(None, {"calls": 1}) == "cancelled"
        app.dependency_overrides[api._caller] = lambda: UserContext(
            owner.user_id, owner.account_id, "console"
        )
        result = await client.get(path)
        assert result.headers["cache-control"] == "no-store"
        assert result.json()["state"] == "cancelled"
        assert result.json()["children"][0]["state"] == "completed"


@pytest.mark.asyncio
async def test_interruption_and_expiry(owner: UserContext) -> None:
    trace = await traces.begin(owner, "source", {})
    await trace.claim(None)
    execution_id = UUID(trace.execution_id)

    def age(db: Session) -> None:
        row = storage.get(
            db, account_id=trace.account_id, execution_id=execution_id, lock=True
        )
        assert row
        row.started_at = datetime.now(UTC) - timedelta(
            minutes=3 if row.state == "running" else 60 * 24 * 31
        )
        storage.save(db)

    await db_executor.run_db_async(age)
    result = await traces.status(owner, execution_id)
    assert (
        result and result.state == "unknown" and result.children[0].state == "unknown"
    )
    with pytest.raises(traces.TraceUnavailableError):
        await trace.claim(None)
    await db_executor.run_db_async(age)
    assert await traces.status(owner, execution_id) is None
    await traces.begin(owner, "another", {})
    assert not await db_executor.run_db_async(
        lambda db: db.get(models.MCPCodeExecution, execution_id) is not None
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("error", "state"),
    [(None, "completed"), ("timeout", "failed"), ("unavailable", "failed")],
)
async def test_terminal(owner: UserContext, error: str | None, state: str) -> None:
    trace = await traces.begin(owner, "code", {})
    assert await trace.finish(error, {"calls": 0}) == state
    result = await traces.status(owner, UUID(trace.execution_id))
    assert result and result.error == error and result.finished_at
    with pytest.raises(traces.TraceUnavailableError):
        await trace.finish(None, {})


@pytest.mark.asyncio
async def test_machine_and_unavailable_store(
    owner: UserContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    agent = UserContext(
        None,
        owner.account_id,
        "machine",
        api_key_id=owner.api_key_id,
        managed_agent_id=str(uuid4()),
    )
    trace = await traces.begin(agent, "source", {})
    assert await traces.status(agent, UUID(trace.execution_id))
    assert await traces.status(owner, UUID(trace.execution_id), cancel=True) is None

    def fail(db: Session, **kwargs: object) -> None:
        raise OSError("private connection details")

    monkeypatch.setattr(storage, "get", fail)
    with pytest.raises(traces.TraceUnavailableError) as failure:
        await trace.claim(None)
    assert "private" not in str(failure.value)
