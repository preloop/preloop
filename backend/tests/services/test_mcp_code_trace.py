"""Execution storage and controls with isolated short-lived sessions."""

import asyncio
import json
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta, tzinfo
from tempfile import TemporaryDirectory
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
from preloop.services.mcp_code_changes import FrozenCall
from preloop.services.mcp_code_policy import CodePolicy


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


def _write() -> FrozenCall:
    return FrozenCall(
        id="stable",
        name="close",
        server="Issues",
        server_id=str(uuid4()),
        upstream="close_issue",
        arguments={"id": "private-target", "version": 1},
        version_field="version",
        schema_digest="schema",
    )


@pytest.mark.asyncio
async def test_bound_plan_and_uncertain_receipt(owner: UserContext) -> None:
    human = UserContext(owner.user_id, owner.account_id, "console")
    request = uuid4()
    trace = await traces.begin(owner, "source", {}, str(request), mode="plan")
    calls = [_write() for _ in range(13)]
    digest = await trace.propose(calls)
    assert await trace.decision() == "pending"
    status = await traces.status(owner, request)
    assert status and status.approval is None
    assert "private-target" not in status.model_dump_json()
    assert await traces.decide(owner, request, digest, True) is None
    with pytest.raises(traces.TraceConflictError):
        await traces.decide(human, request, "forged", True)
    with pytest.raises(traces.TraceConflictError):
        await trace.claim_write(calls[0], index=0, digest=digest)
    approved = await traces.decide(human, request, digest, True)
    assert (
        approved
        and approved.approval
        and approved.approval.calls == [c.preview() for c in calls]
    )
    assert await trace.decision() == "approved"
    with pytest.raises(traces.TraceConflictError):
        await traces.decide(human, request, digest, True)
    with pytest.raises(traces.TraceConflictError):
        await trace.claim_write(calls[1], index=1, digest=digest)
    for change in (
        {"schema_digest": "new"},
        {"arguments": {"id": "private-target", "version": True}},
    ):
        with pytest.raises(traces.TraceConflictError):
            await trace.claim_write(
                calls[0].model_copy(update=change), index=0, digest=digest
            )
    for i, call in enumerate(calls):
        child = await trace.claim_write(call, index=i, digest=digest)
        if i < 12:
            await trace.record(child, audit_id=child)
        else:
            await trace.record(child, "tool_failed", uncertain=True)
    assert await trace.finish("tool_failed", {}) == "unknown"
    replay = await traces.begin(owner, "source", {}, str(request), mode="plan")
    assert replay.duplicate and replay.duplicate.state == "unknown"
    assert [c.state for c in replay.duplicate.children] == ["completed"] * 12 + [
        "unknown"
    ]
    result = await traces.status(human, request)
    assert result and [c.preview for c in result.children] == [
        c.preview() for c in calls
    ]
    with pytest.raises(traces.TraceConflictError):
        await traces.begin(owner, "changed", {}, str(request), mode="plan")
    owner.runtime_session_id = str(uuid4())
    with pytest.raises(traces.TraceConflictError):
        await traces.begin(owner, "source", {}, str(request), mode="plan")


@pytest.mark.asyncio
@pytest.mark.parametrize("stage", ["pending", "claimed", "recorded"])
async def test_lost_worker_and_retired_request(owner: UserContext, stage: str) -> None:
    human = UserContext(owner.user_id, owner.account_id, "console")
    request = uuid4()
    trace = await traces.begin(owner, "source", {}, str(request), mode="interactive")
    call = _write()
    digest = await trace.propose([call])
    if stage != "pending":
        await traces.decide(human, request, digest, True)
        child = await trace.claim_write(call, index=0, digest=digest)
        if stage == "recorded":
            await trace.record(child)

    def age(db: Session) -> None:
        row = storage.get(
            db, account_id=trace.account_id, execution_id=request, lock=True
        )
        assert row
        row.started_at = datetime.now(UTC) - timedelta(
            days=31 if row.finished_at else 1
        )
        storage.save(db)

    await db_executor.run_db_async(age)
    stale = await traces.status(human, request)
    assert stale and stale.state == ("unknown" if stage == "claimed" else "expired")
    assert (
        stale.children[0].state
        == {"pending": "skipped", "claimed": "unknown", "recorded": "completed"}[stage]
    )
    with pytest.raises(traces.TraceConflictError):
        await traces.decide(human, request, digest, True)
    await db_executor.run_db_async(age)
    await traces.begin(owner, "prune", {})
    assert await traces.status(human, request) is None
    with pytest.raises(traces.TraceConflictError):
        await traces.begin(owner, "source", {}, str(request), mode="interactive")


@pytest.mark.asyncio
async def test_concurrent_admission_and_claim(
    owner: UserContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Separate connections are required to exercise real transactional locking.
    with TemporaryDirectory(dir=".") as directory:
        engine = create_engine(f"sqlite:///{directory}/db")
        models.MCPCodeExecution.__table__.create(engine)

        def sessions() -> Iterator[Session]:
            yield Session(engine)

        monkeypatch.setattr(db_executor, "get_db_session", sessions)
        request = uuid4()
        human = UserContext(owner.user_id, owner.account_id, "console")
        results = await asyncio.gather(
            *(
                traces.begin(owner, "source", {}, str(request), mode="interactive")
                for _ in range(2)
            )
        )
        (trace,) = [result for result in results if result.duplicate is None]
        call = _write()
        digest = await trace.propose([call])
        await traces.decide(human, request, digest, True)
        claims = await asyncio.gather(
            *(trace.claim_write(call, index=0, digest=digest) for _ in range(2)),
            return_exceptions=True,
        )
        assert sum(isinstance(c, traces.TraceConflictError) for c in claims) == 1
        (child,) = [c for c in claims if isinstance(c, str)]
        await traces.status(human, request, cancel=True)
        await trace.record(child)
        with pytest.raises(traces.TraceCancelledError):
            await trace.propose([call])
        assert await trace.finish(None, {}) == "cancelled"
        engine.dispose()


@pytest.mark.asyncio
async def test_timely_decision_survives_late_poll_and_preflight(
    owner: UserContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    human = UserContext(owner.user_id, owner.account_id, "console")
    request = uuid4()
    trace = await traces.begin(owner, "source", {}, str(request), mode="plan")
    calls = [_write(), _write()]
    digest = await trace.propose(calls)
    monkeypatch.setattr(traces, "datetime", _ReviewClock)
    monkeypatch.setattr(_ReviewClock, "seconds", 59)
    approved = await traces.decide(human, request, digest, True)
    assert approved and approved.approval
    monkeypatch.setattr(_ReviewClock, "seconds", 65)
    assert await trace.decision() == "approved"
    status = await traces.status(human, request)
    assert status and status.state == "running" and status.approval == approved.approval
    child = await trace.claim_write(calls[0], index=0, digest=digest)
    await trace.record(child)
    monkeypatch.setattr(_ReviewClock, "seconds", 101)
    assert await trace.decision() == "expired"
    with pytest.raises(traces.TraceExpiredError):
        await trace.claim_write(calls[1], index=1, digest=digest)
    assert await trace.finish("expired", {}) == "expired"
    status = await traces.status(human, request)
    assert status and [c.state for c in status.children] == ["completed", "skipped"]


@pytest.mark.asyncio
async def test_late_decision_rejected_before_workflow_deadline(
    owner: UserContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    human = UserContext(owner.user_id, owner.account_id, "console")
    request = uuid4()
    trace = await traces.begin(owner, "source", {}, str(request), mode="interactive")
    digest = await trace.propose([_write()])
    monkeypatch.setattr(traces, "datetime", _ReviewClock)
    monkeypatch.setattr(_ReviewClock, "seconds", 61)
    assert await trace.decision() == "expired"
    with pytest.raises(traces.TraceConflictError):
        await traces.decide(human, request, digest, True)
    result = await traces.status(human, request)
    assert result and result.state == "expired"


class _ReviewClock(datetime):
    seconds = 0

    @classmethod
    def now(cls, tz: tzinfo | None = None) -> "_ReviewClock":
        return super().now(tz) + timedelta(seconds=cls.seconds)


@pytest.mark.asyncio
@pytest.mark.parametrize("cancel", [True, False])
async def test_hold_closed_before_claim(owner: UserContext, cancel: bool) -> None:
    human = UserContext(owner.user_id, owner.account_id, "console")
    request = uuid4()
    trace = await traces.begin(owner, "source", {}, str(request), mode="interactive")
    call = _write()
    digest = await trace.propose([call])
    if cancel:
        result = await traces.status(human, request, cancel=True)
    else:
        result = await traces.decide(human, request, digest, False)
    assert result and result.state == ("cancelled" if cancel else "failed")
    assert await trace.decision() == ("cancelled" if cancel else "denied")
    with pytest.raises(traces.TraceConflictError):
        await traces.decide(human, request, digest, True)
    assert await trace.finish("denied", {}) == result.state


def _strict(owner: UserContext, monkeypatch: pytest.MonkeyPatch) -> str:
    monkeypatch.setenv(
        "PRELOOP_CODE_POLICY",
        json.dumps(
            {owner.account_id: {"routes": {}, "rules": {"input": {"model": "allow"}}}}
        ),
    )
    policy = CodePolicy(owner.account_id)
    assert policy.strict
    return policy.policy_id


def _withheld(status: traces.ExecutionStatus | None) -> None:
    assert status and status.state == "withheld"
    assert not status.children and not status.usage and not status.limits
    assert status.approval is None and not status.source_digest
    assert status.error is None and status.policy_reason is None
    assert not status.cancel_requested and status.finished_at is None
    assert status.started_at.timestamp() == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("allowed", [True, False])
async def test_machine_disclosure(
    owner: UserContext, monkeypatch: pytest.MonkeyPatch, allowed: bool
) -> None:
    policy_id = _strict(owner, monkeypatch)
    request = uuid4()
    trace = await traces.begin(
        owner, "source", {"calls": 3}, str(request), policy_id=policy_id, withhold=True
    )
    child = await trace.claim(None)
    await trace.record(child)
    _withheld(await traces.status(owner, request))
    await trace.finish(
        None if allowed else "denied",
        {"policy_bytes": 25},
        policy_reason=None if allowed else "transfer_denied",
        model_allowed=allowed,
    )
    human = UserContext(owner.user_id, owner.account_id, "console")
    full = await traces.status(human, request)
    assert full and full.usage["policy_bytes"] == 25 and full.children[0].id == child
    machine = await traces.status(owner, request)
    if allowed:
        assert machine == full
    else:
        _withheld(machine)
        duplicate = await traces.begin(
            owner,
            "source",
            {"calls": 3},
            str(request),
            policy_id=policy_id,
            withhold=True,
        )
        _withheld(duplicate.duplicate)
    monkeypatch.delenv("PRELOOP_CODE_POLICY")
    _withheld(await traces.status(owner, request))
    duplicate = await traces.begin(
        owner,
        "source",
        {"calls": 3},
        str(request),
        policy_id=CodePolicy(owner.account_id).policy_id,
    )
    _withheld(duplicate.duplicate)


@pytest.mark.asyncio
@pytest.mark.parametrize("first", ["status", "decide", "poll", "approved"])
async def test_review_policy_changed(
    owner: UserContext, monkeypatch: pytest.MonkeyPatch, first: str
) -> None:
    human = UserContext(owner.user_id, owner.account_id, "console")
    policy_id = _strict(owner, monkeypatch)
    request = uuid4()
    trace = await traces.begin(
        owner,
        "source",
        {},
        str(request),
        mode="interactive",
        policy_id=policy_id,
        withhold=True,
    )
    call = _write()
    digest = await trace.propose([call])
    preview = await traces.status(human, request)
    assert preview and preview.approval and preview.approval.calls == [call.preview()]
    if first == "approved":
        await traces.decide(human, request, digest, True)
    monkeypatch.delenv("PRELOOP_CODE_POLICY")
    if first == "status":
        status = await traces.status(human, request)
        assert status and "private-target" not in status.model_dump_json()
    elif first == "poll":
        assert await trace.decision() == "denied"
    elif first == "approved":
        with pytest.raises(traces.TraceConflictError):
            await trace.claim_write(call, index=0, digest=digest)
    with pytest.raises(traces.TraceConflictError):
        await traces.decide(human, request, digest, True)
    _withheld(await traces.status(owner, request))
    # A configuration rollback cannot revive a hold sealed under drift.
    _strict(owner, monkeypatch)
    assert await trace.decision() == "denied"
    assert await trace.finish("denied", {}) == "failed"
    status = await traces.status(human, request)
    assert (
        status and status.approval is None and status.policy_reason == "policy_changed"
    )
    assert status.children[0].state == "skipped" and status.children[0].preview is None
    _withheld(await traces.status(owner, request))


@pytest.mark.asyncio
async def test_policy_change_during_dispatch(
    owner: UserContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    human = UserContext(owner.user_id, owner.account_id, "console")
    request = uuid4()
    trace = await traces.begin(
        owner,
        "source",
        {},
        str(request),
        mode="plan",
        policy_id=_strict(owner, monkeypatch),
        withhold=True,
    )
    calls = [_write(), _write()]
    digest = await trace.propose(calls)
    await traces.decide(human, request, digest, True)
    child = await trace.claim_write(calls[0], index=0, digest=digest)
    monkeypatch.delenv("PRELOOP_CODE_POLICY")
    interim = await traces.status(human, request)
    assert (
        interim
        and interim.approval is None
        and interim.children[0].state == "dispatched"
    )
    await trace.record(child)
    with pytest.raises(traces.TraceConflictError):
        await trace.claim_write(calls[1], index=1, digest=digest)
    result = await traces.status(human, request)
    assert result and result.state == "partial"
    assert [c.state for c in result.children] == ["completed", "skipped"]
    _withheld(await traces.status(owner, request))


@pytest.mark.asyncio
async def test_oauth_rotation_for_receipts_only(owner: UserContext) -> None:
    caller = UserContext(
        owner.user_id, owner.account_id, "test", oauth_client_id="application"
    )
    caller.oauth_token_id = uuid4()
    caller.requester_session_digest = "first"
    key = uuid4()
    await traces.begin(caller, "script", {}, str(key), mode="plan")
    caller.oauth_token_id = uuid4()
    caller.requester_session_digest = "second"
    assert await traces.status(caller, key)
    assert (await traces.begin(caller, "script", {}, str(key), mode="plan")).duplicate
    caller.oauth_client_id = "other"
    assert await traces.status(caller, key, cancel=True) is None
    with pytest.raises(traces.TraceConflictError):
        await traces.begin(caller, "script", {}, str(key), mode="plan")
    caller.oauth_client_id = "application"
    cancelled = await traces.status(caller, key, cancel=True)
    assert cancelled and cancelled.cancel_requested


@pytest.mark.asyncio
async def test_read_window_and_receipt_order(owner: UserContext) -> None:
    """Reserve in order, finish out of order and refuse excess claims."""
    trace = await traces.begin(owner, "source", {"calls": 3, "parallel": 2})
    entry = CodeEntry(
        "id",
        "list",
        "list",
        "demo",
        "server",
        Tool(name="list", parameters={}),
        "read",
        "list",
    )
    first = await trace.claim(entry)
    second = await trace.claim(entry)
    with pytest.raises(traces.TraceConflictError):
        await trace.claim(entry)
    await trace.record(second, audit_id=second)
    await trace.record(first, audit_id=first)
    await trace.record(await trace.claim(entry))
    with pytest.raises(traces.TraceConflictError):
        await trace.claim(entry)
    assert await trace.finish(None, {"calls": 3}) == "completed"
    status = await traces.status(owner, UUID(trace.execution_id))
    assert status and [c.audit_id for c in status.children[:2]] == [first, second]
