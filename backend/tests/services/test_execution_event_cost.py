"""Execution event delivery to inert, independently authorized recipients."""

import asyncio
import json
from copy import deepcopy
from datetime import datetime
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID, uuid4

import pytest
from fastapi import WebSocketDisconnect
from sqlalchemy.orm import Session

from preloop.api.endpoints import websockets as ws
from preloop.models import crud, models
from preloop.models.schemas.flow import FlowCreate
from preloop.models.schemas.flow_execution import FlowExecutionCreate
from preloop.plugins import account_hooks
from preloop.schemas.auth import TokenData
from preloop.services import auth_revocation
from preloop.services.execution_event_cost import (
    ExecutionRecipient,
    without_execution_cost,
)
from preloop.services.websocket_manager import SessionStreamFilter, WebSocketManager
from preloop.utils import permissions


@pytest.fixture
def manager(monkeypatch: pytest.MonkeyPatch, realtime_reads: None) -> WebSocketManager:
    """Use seeded roles and a fresh registry backed by the test transaction."""
    registry = WebSocketManager()
    monkeypatch.setattr(ws, "manager", registry)
    monkeypatch.setattr(permissions, "_plugin_require_permission", object())
    return registry


@pytest.fixture
def event(db_session: Session, test_user: models.User) -> dict[str, Any]:
    """Build an ordinary run and a synthetic priced gateway update."""
    flow = crud.crud_flow.create(
        db_session,
        flow_in=FlowCreate.model_validate(
            {
                "name": "Example",
                "prompt_template": "t",
                "agent_type": "codex",
                "agent_config": {},
            }
        ),
        account_id=test_user.account_id,
        created_by_user_id=test_user.id,
    )
    run = crud.crud_flow_execution.create(
        db_session,
        obj_in=FlowExecutionCreate.model_validate(
            {"flow_id": flow.id, "status": "RUNNING"}
        ),
    )
    return {
        "type": "model_gateway_call",
        "account_id": str(test_user.account_id),
        "flow_id": str(flow.id),
        "execution_id": str(run.id),
        "seq": 7,
        "payload": {
            "status_code": 200,
            "estimated_cost": 2.5,
            "budget": {"flow_current_spend_usd": 3.5, "pricing_available": True},
            "total_tokens": 23,
            "request": {"max_tokens": 80, "tools": [{"cost": "label"}]},
            "response": {
                "stream_events": [
                    {"data": {"usage": {"cost": 2.5, "total_tokens": 23}}}
                ],
                "usage": {"cost_details": {"fee": 1.5}, "input_tokens": 10},
            },
        },
    }


@pytest.fixture
def viewer(db_session: Session, test_user: models.User) -> models.User:
    """Create a second membership on the same account with flow read access."""
    member = crud.crud_user.create(
        db_session,
        obj_in={
            "account_id": test_user.account_id,
            "username": "reader",
            "email": "reader@example.com",
            "is_active": True,
            "email_verified": True,
        },
    )
    role = crud.crud_role.get_by_name(db_session, name="viewer")
    assert role is not None
    crud.crud_user_role.assign_role(db_session, user_id=member.id, role_id=role.id)
    return member


async def _connect(
    manager: WebSocketManager, user: models.User
) -> tuple[str, AsyncMock]:
    """Use the authenticated shared socket registration path."""
    sink = AsyncMock()
    connection = await manager.connect_with_account(sink, str(user.account_id))
    await ws._set_topic_visibility(connection, user)
    return connection, sink


def _last(sink: AsyncMock) -> dict[str, Any]:
    """Decode the actual delivery, independently of the projection helper."""
    assert sink.send_text.await_args is not None
    decoded = json.loads(sink.send_text.await_args.args[0])
    assert isinstance(decoded, dict)
    return decoded


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "topic", ["flow_executions", "gateway_activity", "budget_health"]
)
async def test_shared_copies_keep_counts_and_authorized_amounts(
    manager: WebSocketManager,
    test_user: models.User,
    viewer: models.User,
    event: dict[str, Any],
    topic: str,
) -> None:
    """The account and execution copies respect the same per-member boundary."""
    event["topic"] = topic
    if topic == "budget_health":
        event["type"] = "budget_health_updated"
        event["payload"] = {
            "status_code": 200,
            "estimated_cost": 0.0,
            "budget": {"account_limit_usd": 10},
        }
    original = deepcopy(event)
    _, restricted = await _connect(manager, viewer)
    _, allowed = await _connect(manager, test_user)
    account = event["account_id"]
    wrong_topic, wrong_session, foreign, anonymous = (AsyncMock() for _ in range(4))
    manager.subscribe(
        await manager.connect_with_account(wrong_topic, account), "activity"
    )
    attached = await manager.connect_with_account(wrong_session, account)
    manager.session_streams[attached] = SessionStreamFilter(str(uuid4()))
    await manager.connect_with_account(foreign, str(uuid4()))
    await manager.connect(anonymous)
    await manager.broadcast_json(event, account)
    await manager.broadcast(json.dumps(event), account)
    assert event == original
    assert _last(allowed) == original
    assert restricted.send_text.await_count == allowed.send_text.await_count == 2
    expected: dict[str, Any] = {"status_code": 200}
    if topic != "budget_health":
        expected.update(
            {
                "total_tokens": 23,
                "request": original["payload"]["request"],
                "response": {
                    "stream_events": [{"data": {"usage": {"total_tokens": 23}}}],
                    "usage": {"input_tokens": 10},
                },
            }
        )
    assert _last(restricted) == {**original, "payload": expected}
    for sink in (wrong_topic, wrong_session, foreign, anonymous):
        sink.send_text.assert_not_awaited()


@pytest.mark.asyncio
async def test_current_role_and_own_work_scope(
    db_session: Session,
    manager: WebSocketManager,
    event: dict[str, Any],
    viewer: models.User,
) -> None:
    """A grant, own-work restriction and revocation all affect the next frame."""
    _, sink = await _connect(manager, viewer)
    account = crud.crud_account.get(db_session, id=viewer.account_id)
    role = crud.crud_role.get_by_name(db_session, name="executor")
    assert account is not None and role is not None
    crud.crud_user_role.assign_role(db_session, user_id=viewer.id, role_id=role.id)
    await manager.broadcast_json(event, event["account_id"])
    assert _last(sink) == event
    for shared in (False, True):
        crud.crud_account.update(
            db_session, db_obj=account, obj_in={"members_view_others_work": shared}
        )
        await manager.broadcast_json(event, event["account_id"])
        assert ("estimated_cost" in _last(sink)["payload"]) is shared
    assert crud.crud_user_role.remove_role(
        db_session, user_id=viewer.id, role_id=role.id
    )
    await manager.broadcast_json(event, event["account_id"])
    assert "estimated_cost" not in _last(sink)["payload"]
    assert sink.send_text.await_count == 4


@pytest.mark.asyncio
async def test_nested_status_requires_current_membership(
    db_session: Session,
    manager: WebSocketManager,
    test_user: models.User,
    event: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A result-only update still needs a scoped run and an active reader."""
    monkeypatch.setattr(auth_revocation, "publish_realtime", MagicMock())
    monkeypatch.setattr(permissions, "_plugin_require_permission", None)
    _, sink = await _connect(manager, test_user)
    usage = {"total_tokens": 23, "cost": "0.42"}
    frame = {
        **event,
        "type": "status_update",
        "payload": {"result": {"response": {"usage": usage}}},
    }
    account = event["account_id"]
    for fields in ({"execution_id": None}, {"flow_execution_id": str(uuid4())}):
        await manager.broadcast_json({**frame, **fields}, account)
    sink.send_text.assert_not_awaited()
    await manager.broadcast_json(frame, account)
    assert _last(sink) == frame
    crud.crud_user.deactivate(db_session, user_id=test_user.id)
    await manager.broadcast_json(frame, account)
    assert sink.send_text.await_count == 2
    assert _last(sink)["payload"]["result"]["response"]["usage"] == {"total_tokens": 23}


@pytest.mark.asyncio
async def test_delayed_account_denial_and_lookup_failure(
    manager: WebSocketManager,
    event: dict[str, Any],
    viewer: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Even in OSS an account veto or a failed check must withhold prices."""
    monkeypatch.setattr(permissions, "_plugin_require_permission", None)
    _, first = await _connect(manager, viewer)
    _, second = await _connect(manager, viewer)
    waiting, resume = asyncio.Event(), asyncio.Event()

    async def delay(_: str) -> None:
        waiting.set()
        await resume.wait()

    first.send_text.side_effect = delay
    pending = asyncio.create_task(manager.broadcast_json(event, event["account_id"]))
    await asyncio.wait_for(waiting.wait(), 3)

    def deny_cost(
        ctx: account_hooks.AuthorizationContext, action: str, resource: Any
    ) -> account_hooks.Decision:
        assert ctx.user.id == viewer.id and ctx.account_id == viewer.account_id
        return account_hooks.Decision("deny" if action == "view_cost" else "allow")

    monkeypatch.setattr(account_hooks, "_authorizer", deny_cost)
    resume.set()
    await pending
    assert _last(first) == event
    assert "estimated_cost" not in _last(second)["payload"]
    monkeypatch.setattr(
        account_hooks, "_authorizer", MagicMock(side_effect=RuntimeError())
    )
    await manager.broadcast_json(event, event["account_id"])
    for sink in (first, second):
        assert sink.send_text.await_count == 2
        body = _last(sink)["payload"]
        assert body["total_tokens"] == 23 and "estimated_cost" not in body


@pytest.mark.asyncio
async def test_disconnect_during_authorization_drops_pending_copy(
    manager: WebSocketManager,
    event: dict[str, Any],
    test_user: models.User,
    viewer: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A late grant cannot cross an identity change on the same transport."""
    old, sink = await _connect(manager, test_user)

    async def replace(*_: Any) -> bool:
        manager.disconnect(old)
        new = await manager.connect_with_account(sink, event["account_id"])
        await ws._set_topic_visibility(new, viewer)
        return True

    with monkeypatch.context() as change:
        change.setattr(ExecutionRecipient, "can_view_cost", replace)
        await manager.broadcast_json(event, event["account_id"])
    sink.send_text.assert_not_awaited()
    assert old not in manager.execution_recipients
    await manager.broadcast_json(event, event["account_id"])
    assert "estimated_cost" not in _last(sink)["payload"]


@pytest.mark.asyncio
async def test_revoked_claims_before_watcher_notification(
    manager: WebSocketManager,
    db_session: Session,
    test_user: models.User,
    event: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An old session never borrows a new login's permission."""
    monkeypatch.setattr(auth_revocation, "publish_realtime", MagicMock())
    claims = TokenData(sub=str(test_user.id), gen=test_user.auth_generation)
    monkeypatch.setattr(test_user, "_auth_token_data", claims, raising=False)
    _, stale = await _connect(manager, test_user)
    await manager.broadcast_json(event, event["account_id"])
    assert _last(stale) == event
    generation = crud.crud_user.bump_auth_generation(db_session, test_user.id)
    monkeypatch.setattr(
        test_user, "_auth_token_data", claims.model_copy(update={"gen": generation})
    )
    _, fresh = await _connect(manager, test_user)
    await manager.broadcast_json(event, event["account_id"])
    assert "estimated_cost" not in _last(stale)["payload"]
    assert _last(fresh) == event


@pytest.mark.asyncio
async def test_dedicated_delivery_after_snapshot_and_close(
    manager: WebSocketManager,
    test_user: models.User,
    event: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Check current permission after waiting for the snapshot and before sending."""
    sink = AsyncMock()
    sink.scope = {"state": {"user": test_user}}
    sink.headers = sink.query_params = {}
    bus = AsyncMock()
    monkeypatch.setattr(ws, "EventBus", lambda: bus)
    blocked = False
    queued: asyncio.Task[None]
    status = {
        **event,
        "type": "status_update",
        "payload": {
            "status": "STOPPED",
            "total_tokens": 12,
            "estimated_cost": 1.5,
            "result": {"usage": {"cost": 1.5, "total_tokens": 12}},
        },
    }
    # A later result-only update has no root amount to trigger a cost check.
    result_only = {
        **status,
        "seq": 8,
        "payload": {"result": status["payload"]["result"]},
    }

    def authorize(
        ctx: account_hooks.AuthorizationContext, action: str, resource: Any
    ) -> account_hooks.Decision:
        if action == "view_cost" and blocked:
            return account_hooks.Decision("deny")
        return account_hooks.ALLOW

    monkeypatch.setattr(account_hooks, "_authorizer", authorize)

    async def forward(frame: dict[str, Any]) -> None:
        callback = bus.nc.subscribe.await_args.kwargs["cb"]
        await callback(SimpleNamespace(data=json.dumps(frame).encode()))

    async def flush() -> None:
        nonlocal queued, blocked
        queued = asyncio.create_task(forward(status))
        await asyncio.sleep(0)
        assert not queued.done()
        blocked = True

    async def receive() -> None:
        nonlocal blocked
        await queued
        await forward(result_only)
        blocked = False
        await forward({**result_only, "seq": 9})
        for field in ("account_id", "flow_id", "execution_id"):
            await forward({**event, field: str(uuid4())})
        await forward({**event, "consent_owner_id": str(test_user.id)})
        await forward(event)
        blocked = True
        await forward(event)
        raise WebSocketDisconnect()

    bus.nc.flush.side_effect = flush
    sink.receive_json.side_effect = receive
    await ws.flow_execution_websocket(sink, UUID(event["execution_id"]))
    await forward(event)
    frames = [call.args[0] for call in sink.send_json.await_args_list]
    assert [frame["type"] for frame in frames[:2]] == ["connected", "snapshot"]
    result = {"usage": {"total_tokens": 12}}
    assert frames[2]["payload"] == {
        "status": "STOPPED",
        "total_tokens": 12,
        "result": result,
    }
    assert frames[3] == {**result_only, "payload": {"result": result}}
    assert frames[4] == {**result_only, "seq": 9}
    assert frames[5] == event
    assert "estimated_cost" not in frames[6]["payload"]
    assert len(frames) == 7


@pytest.mark.asyncio
async def test_attached_execution_honors_cost_and_session_gates(
    manager: WebSocketManager,
    event: dict[str, Any],
    test_user: models.User,
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Only matching execution events pass, with a fresh check for every copy."""
    session = crud.crud_runtime_session.upsert_by_source(
        db_session,
        account_id=test_user.account_id,
        session_source_type="codex",
        session_source_id="example",
        started_at=datetime(2026, 1, 1),
    )
    sink = AsyncMock()
    sink.headers = {}
    sink.query_params = {"execution_id": event["execution_id"]}
    monkeypatch.setattr(ws, "_bearer_token", lambda _: "synthetic")
    monkeypatch.setattr(ws, "_resolve_token_user", AsyncMock(return_value=test_user))
    monkeypatch.setattr(ws, "get_client_ip", lambda _: None)
    monkeypatch.setattr(ws, "_audit_session_attach", MagicMock())
    monkeypatch.setattr(manager, "watch_user_connection", MagicMock(return_value=None))

    async def receive() -> None:
        await manager.broadcast_json(event, event["account_id"])
        monkeypatch.setattr(
            account_hooks,
            "_authorizer",
            lambda ctx, action, resource: account_hooks.Decision(
                "deny" if action == "view_cost" else "allow"
            ),
        )
        await manager.broadcast_json(event, event["account_id"])
        raise WebSocketDisconnect()

    sink.receive_text.side_effect = receive
    await ws.runtime_session_websocket(sink, str(session.id))
    assert sink.send_text.await_count == 2
    assert json.loads(sink.send_text.await_args_list[0].args[0]) == event
    assert "estimated_cost" not in _last(sink)["payload"]
    assert not manager.execution_recipients and not manager.active_connections


@pytest.mark.parametrize(
    ("kind", "private", "ordinary"),
    [
        (
            "token_usage_update",
            {"pricing_available": True, "estimated_cost": 0.0},
            {"total_tokens": 42},
        ),
        ("budget_update", {"budget_used": 2.5, "budget_limit": 9}, {"turns": 3}),
        (
            "status_update",
            {"estimated_cost": None},
            {"status": "STOPPED", "result": {"cost": "label"}},
        ),
        ("execution_completed", {"cost_usd": 4}, {"tool_calls_count": 1}),
    ],
)
def test_projection_preserves_ordinary_fields(
    kind: str, private: dict[str, Any], ordinary: dict[str, Any]
) -> None:
    """Omission preserves counters, status and user-defined results."""
    frame = {"type": kind, "seq": 4, "payload": {**private, **ordinary}}
    assert without_execution_cost(frame) == {**frame, "payload": ordinary}
    assert frame["payload"] == {**private, **ordinary}


def test_status_metering_in_provider_envelopes() -> None:
    """Keep counters and tool input on the stored and live projections."""
    from preloop.services.execution_visibility import without_event_cost

    calls = [{"function": {"arguments": {"cost": 3}}}]
    usage = {"total_tokens": 23}
    priced = {**usage, "cost_usd": 0.0, "has_pricing": True}
    frame = {
        "type": "status_update",
        "seq": 7,
        "payload": {
            "token_usage": priced,
            "cost_priced_at": "2026-01-01T12:00:00Z",
            "response": {"usageMetadata": priced},
            "result": {
                "choices": [{"message": {"usage": priced, "tool_calls": calls}}],
                "estimated_cost": 0,
            },
        },
    }
    for project in (without_event_cost, without_execution_cost):
        assert project(frame) == {
            "type": "status_update",
            "seq": 7,
            "payload": {
                "token_usage": usage,
                "response": {"usageMetadata": usage},
                "result": {
                    "choices": [{"message": {"usage": usage, "tool_calls": calls}}]
                },
            },
        }


def test_tree_stop_keeps_outcomes() -> None:
    """Preserve the stop decision and each child outcome without inventing zero."""
    frame = {
        "type": "milestone",
        "payload": {
            "milestone": "tree_stopped",
            "message": "1 stopped; tree cost $2.0000",
            "_stop_coverage": {
                "tree_cost_usd": 2,
                "own_cost_usd": 1,
                "children": [{"cost_usd": 1, "status": "STOPPED"}],
            },
        },
    }
    original = deepcopy(frame)
    public = without_execution_cost(frame)
    assert public["payload"] == {
        "milestone": "tree_stopped",
        "message": "1 stopped",
        "_stop_coverage": {"children": [{"status": "STOPPED"}]},
    }
    assert frame == original


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["revoked", "rotated", "ended", "stopped"])
async def test_key_binding_rechecked_before_send(
    manager: WebSocketManager,
    event: dict[str, Any],
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
    change: str,
) -> None:
    """An inert key record cannot outlive revocation, rotation or its runtime."""
    runtime = models.RuntimeSession(id=uuid4(), account_id=test_user.account_id)
    key = models.ApiKey(
        id=uuid4(),
        user_id=test_user.id,
        account_id=test_user.account_id,
        key_hash=uuid4().hex,
        is_active=True,
        context_data={
            "flow_execution_id": event["execution_id"],
            "runtime_session_id": str(runtime.id),
        },
    )
    monkeypatch.setattr(test_user, "_auth_api_key", key, raising=False)
    monkeypatch.setattr(crud.crud_api_key, "get", MagicMock(return_value=key))
    monkeypatch.setattr(
        crud.crud_runtime_session,
        "get_account_session",
        MagicMock(return_value=runtime),
    )
    _, sink = await _connect(manager, test_user)
    await manager.broadcast_json(event, event["account_id"])
    assert _last(sink) == event
    if change == "revoked":
        key.is_active = False
    elif change == "rotated":
        key.key_hash = uuid4().hex
    elif change == "ended":
        runtime.ended_at = datetime(2026, 1, 1)
    else:
        monkeypatch.setattr(
            crud.crud_flow_execution, "get_status", MagicMock(return_value="STOPPED")
        )
    await manager.broadcast_json(event, event["account_id"])
    assert "estimated_cost" not in _last(sink)["payload"]


@pytest.mark.asyncio
async def test_ordinary_content_skips_cost_lookup(
    manager: WebSocketManager,
    event: dict[str, Any],
    viewer: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Avoid permission reads for ordinary content and unrelated account notices."""
    _, sink = await _connect(manager, viewer)
    check = AsyncMock(return_value=False)
    monkeypatch.setattr(ExecutionRecipient, "can_view_cost", check)
    for frame in (
        {**event, "type": "agent_log_line", "payload": {"line": "sample"}},
        {**event, "type": "status_update", "payload": {"status": "STOPPED"}},
        {"type": "activity_update", "payload": {"count": 5}},
    ):
        await manager.broadcast_json(frame, event["account_id"])
        assert _last(sink) == frame
    check.assert_not_awaited()


@pytest.mark.asyncio
async def test_cost_needs_one_verified_execution(
    manager: WebSocketManager,
    db_session: Session,
    event: dict[str, Any],
    test_user: models.User,
) -> None:
    """Absent, malformed and conflicting run references cannot select the full copy."""
    account = event["account_id"]
    _, sink = await _connect(manager, test_user)
    other = crud.crud_flow_execution.create(
        db_session,
        obj_in=FlowExecutionCreate.model_validate(
            {"flow_id": event["flow_id"], "status": "RUNNING"}
        ),
    )
    for kind in (
        "token_usage_update",
        "budget_update",
        "status_update",
        "model_gateway_call",
        "budget_health_updated",
    ):
        for fields in (
            {},
            {"execution_id": None},
            {"execution_id": "invalid"},
            {"execution_id": str(uuid4())},
            {"execution_id": str(other.id), "flow_execution_id": event["execution_id"]},
        ):
            await manager.broadcast_json(
                {
                    "account_id": account,
                    "type": kind,
                    "payload": {"estimated_cost": 1},
                    **fields,
                },
                account,
            )
    await manager.broadcast_json(
        {**event, "payload": {**event["payload"], "flow_execution_id": str(other.id)}},
        account,
    )
    status = {**event, "type": "status_update"}
    for key in ("metadata", "fleet_context"):
        await manager.broadcast_json(
            {
                **status,
                "payload": {"estimated_cost": 2, key: {"execution_id": str(other.id)}},
            },
            account,
        )
    sink.send_text.assert_not_awaited()
    status["payload"] = {
        "estimated_cost": 2,
        "fleet_context": {"parent_execution_id": str(other.id)},
    }
    await manager.broadcast_json(status, account)
    assert _last(sink) == status
    alias = {
        **event,
        "payload": {**event["payload"], "flow_execution_id": event["execution_id"]},
    }
    del alias["execution_id"]
    await manager.broadcast_json(alias, account)
    assert _last(sink) == alias


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("kind", "topic"),
    [
        ("model_gateway_call", "gateway_activity"),
        ("budget_health_updated", "budget_health"),
    ],
)
async def test_account_notice_distinguished_by_resolved_links(
    manager: WebSocketManager,
    db_session: Session,
    event: dict[str, Any],
    viewer: models.User,
    kind: str,
    topic: str,
) -> None:
    """Do not treat a compact run reference like an unrelated account notice."""
    account = event["account_id"]
    _, sink = await _connect(manager, viewer)
    base = {"account_id": account, "type": kind, "topic": topic}
    for run in (event["execution_id"], None):
        usage = crud.crud_api_usage.create(
            db_session,
            obj_in={
                "account_id": account,
                "flow_execution_id": run,
                "endpoint": "/example",
                "method": "POST",
                "status_code": 200,
                "duration": 1,
            },
        )
        frame = {
            **base,
            "payload": {"api_usage_id": str(usage.id), "estimated_cost": 2.5},
        }
        await manager.broadcast_json(frame, account)
        if run:
            sink.send_text.assert_not_awaited()
            await manager.broadcast_json({**frame, "execution_id": run}, account)
            assert "estimated_cost" not in _last(sink)["payload"]
        else:
            assert _last(sink) == frame
    assert sink.send_text.await_count == 2
