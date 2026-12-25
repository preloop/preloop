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
from preloop.services import auth_revocation, work_selection
from preloop.services.execution_event_cost import (
    Delivery,
    ExecutionRecipient,
)
from preloop.services.execution_visibility import (
    without_event_usage,
    without_live_usage,
    without_result_usage,
)
from preloop.services.websocket_manager import SessionStreamFilter, WebSocketManager
from preloop.utils import permissions


@pytest.fixture
def manager(
    monkeypatch: pytest.MonkeyPatch, realtime_reads: None, test_user: models.User
) -> WebSocketManager:
    """Use seeded roles and a fresh registry backed by the test transaction."""
    monkeypatch.setattr(
        test_user,
        "_auth_token_data",
        TokenData(sub=str(test_user.id), gen=test_user.auth_generation),
        raising=False,
    )
    registry = WebSocketManager()
    monkeypatch.setattr(ws, "manager", registry)
    monkeypatch.setattr(registry, "watch_user_connection", MagicMock(return_value=None))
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
    member._auth_token_data = TokenData(sub=str(member.id), gen=member.auth_generation)  # type: ignore[attr-defined]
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


def _usage(db: Session, account_id: str, **fields: Any) -> models.ApiUsage:
    """Create just the usage links and measurements needed by the notice."""
    return crud.crud_api_usage.create(
        db,
        obj_in={
            "account_id": account_id,
            "endpoint": "/example",
            "method": "POST",
            "status_code": 200,
            "duration": 1,
            **fields,
        },
    )


def _account_notice(user: models.User, **fields: Any) -> dict[str, Any]:
    """Build a budget notice without inventing a flow or execution."""
    return {
        "account_id": str(user.account_id),
        "topic": "budget_health",
        "type": "budget_health_updated",
        "payload": {"status_code": 200, "budget_used": 0, "budget_limit": 8, **fields},
    }


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "topic", ["flow_executions", "gateway_activity", "budget_health"]
)
async def test_shared_copies_keep_content_and_authorized_usage(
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
    expected: dict[str, Any] = {}
    if topic != "budget_health":
        expected = {
            "status_code": 200,
            "request": original["payload"]["request"],
            "response": {"stream_events": [{"data": {}}]},
        }
    assert _last(restricted) == {**original, "payload": expected}
    for sink in (wrong_topic, wrong_session, foreign, anonymous):
        sink.send_text.assert_not_awaited()


@pytest.mark.asyncio
async def test_portfolio_child_charge_alone_selects_each_recipient_copy(
    manager: WebSocketManager,
    test_user: models.User,
    viewer: models.User,
    event: dict[str, Any],
) -> None:
    """A child price alone must trigger the relay's per-reader access check."""
    _, restricted = await _connect(manager, viewer)
    _, allowed = await _connect(manager, test_user)
    lens = {"child": {"state": "SUCCEEDED", "cost_usd": 0.0}}
    result = {
        "schema": "preloop.review.portfolio/v1",
        "projects": [{"lenses": [{"child": None}, lens]}],
    }
    frame = {**event, "type": "status_update", "payload": {"result": result}}
    original = deepcopy(frame)
    expected = deepcopy(frame)
    del expected["payload"]["result"]["projects"][0]["lenses"][1]["child"]["cost_usd"]
    await manager.broadcast_json(frame, event["account_id"])
    assert _last(restricted) == expected
    assert _last(allowed) == frame == original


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
    sink.send_text.assert_awaited_once()
    assert _last(sink) == event
    for shared in (False, True):
        crud.crud_account.update(
            db_session, db_obj=account, obj_in={"members_view_others_work": shared}
        )
        await manager.broadcast_json(event, event["account_id"])
        assert sink.send_text.await_count == (2 if shared else 1)
        assert _last(sink) == event
    assert crud.crud_user_role.remove_role(
        db_session, user_id=viewer.id, role_id=role.id
    )
    await manager.broadcast_json(event, event["account_id"])
    assert "estimated_cost" not in _last(sink)["payload"]
    assert "total_tokens" not in _last(sink)["payload"]
    assert sink.send_text.await_count == 3


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "result",
    [
        {"response": {"usage": {"total_tokens": 23, "cost": "0.42"}}},
        {"invoice_usd": 12, "budget": {"hours": 4}},
    ],
)
async def test_nested_status_requires_current_membership(
    db_session: Session,
    manager: WebSocketManager,
    test_user: models.User,
    event: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    result: dict[str, Any],
) -> None:
    """A result-only update still needs a scoped run and an active reader."""
    monkeypatch.setattr(auth_revocation, "publish_realtime", MagicMock())
    monkeypatch.setattr(permissions, "_plugin_require_permission", None)
    _, sink = await _connect(manager, test_user)
    frame = {
        **event,
        "type": "status_update",
        "payload": {"result": result},
    }
    check = MagicMock(wraps=work_selection.holds_permission)
    monkeypatch.setattr(work_selection, "holds_permission", check)
    account = event["account_id"]
    for fields in ({"execution_id": None}, {"flow_execution_id": str(uuid4())}):
        await manager.broadcast_json({**frame, **fields}, account)
    sink.send_text.assert_not_awaited()
    await manager.broadcast_json(frame, account)
    assert _last(sink) == frame
    assert [call.args[2] for call in check.call_args_list] == [
        "view_flows",
        "view_cost",
    ]
    crud.crud_user.deactivate(db_session, user_id=test_user.id)
    await manager.broadcast_json(frame, account)
    sink.send_text.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["membership", "credential", "recipient"])
async def test_nested_copy_after_wait(
    change: str,
    manager: WebSocketManager,
    test_user: models.User,
    viewer: models.User,
    db_session: Session,
    event: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A later recipient can lose access while another delivery is pending."""
    monkeypatch.setattr(auth_revocation, "publish_realtime", MagicMock())
    _, first = await _connect(manager, test_user)
    connection, later = await _connect(manager, viewer)
    frame = {
        **event,
        "type": "status_update",
        "payload": {"result": {"choices": [{"delta": {"cost_usd": 0.0}}]}},
    }
    original = deepcopy(frame)
    await manager.broadcast_json(frame, event["account_id"])
    assert _last(later)["payload"] == {"result": {"choices": [{"delta": {}}]}}
    waiting, resume = asyncio.Event(), asyncio.Event()

    async def hold(_: str) -> None:
        waiting.set()
        await resume.wait()

    first.send_text.side_effect = hold
    pending = asyncio.create_task(manager.broadcast_json(frame, event["account_id"]))
    await asyncio.wait_for(waiting.wait(), 3)
    try:
        if change == "membership":
            crud.crud_user.deactivate(db_session, user_id=viewer.id)
        elif change == "credential":
            crud.crud_user.bump_auth_generation(db_session, viewer.id)
        else:
            await ws._set_topic_visibility(connection, test_user)
    finally:
        resume.set()
        await pending
    later.send_text.assert_awaited_once()
    assert _last(first) == frame == original


@pytest.fixture(params=["execution", "account"])
def priced_notice(
    request: pytest.FixtureRequest, event: dict[str, Any], test_user: models.User
) -> dict[str, Any]:
    """Exercise the same registration boundary for both types of delivery."""
    if request.param == "account":
        return _account_notice(test_user, estimated_cost=0, total_tokens=23)
    return event


@pytest.mark.asyncio
async def test_delayed_account_denial_and_lookup_failure(
    manager: WebSocketManager,
    priced_notice: dict[str, Any],
    viewer: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Even in OSS an account veto or a failed check must withhold prices."""
    event = priced_notice
    monkeypatch.setattr(permissions, "_plugin_require_permission", None)
    _, first = await _connect(manager, viewer)
    _, second = await _connect(manager, viewer)
    waiting, resume = asyncio.Event(), asyncio.Event()

    async def delay(_: str) -> None:
        """Hold the first delivery while policy changes."""
        waiting.set()
        await resume.wait()

    first.send_text.side_effect = delay
    pending = asyncio.create_task(manager.broadcast_json(event, event["account_id"]))
    await asyncio.wait_for(waiting.wait(), 3)

    def deny_cost(
        ctx: account_hooks.AuthorizationContext, action: str, resource: Any
    ) -> account_hooks.Decision:
        """Deny only the cost read."""
        assert ctx.user.id == viewer.id and ctx.account_id == viewer.account_id
        return account_hooks.Decision("deny" if action == "view_cost" else "allow")

    monkeypatch.setattr(account_hooks, "_authorizer", deny_cost)
    resume.set()
    await pending
    assert _last(first) == event
    masked = _last(second)
    assert "estimated_cost" not in masked["payload"]
    assert "total_tokens" not in masked["payload"]
    if "execution_id" not in event:
        assert masked["payload"] == {}

    def unavailable(
        ctx: account_hooks.AuthorizationContext, action: str, resource: Any
    ) -> account_hooks.Decision:
        """Fail the price lookup after a successful read check."""
        if action == "view_cost":
            raise RuntimeError
        return account_hooks.ALLOW

    monkeypatch.setattr(account_hooks, "_authorizer", unavailable)
    await manager.broadcast_json(event, event["account_id"])
    for sink in (first, second):
        assert sink.send_text.await_count == 2
        assert _last(sink) == masked
    if "execution_id" in event:
        monkeypatch.setattr(
            account_hooks, "_authorizer", MagicMock(side_effect=RuntimeError())
        )
        await manager.broadcast_json(event, event["account_id"])
        for sink in (first, second):
            # A failed flow check cannot authorize even the redacted content.
            assert sink.send_text.await_count == 2


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "topic", ["flow_executions", "gateway_activity", "budget_health"]
)
async def test_disconnect_during_authorization_drops_pending_copy(
    topic: str,
    db_session: Session,
    manager: WebSocketManager,
    event: dict[str, Any],
    test_user: models.User,
    viewer: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A late grant cannot cross an identity change on the same transport."""
    if topic != "flow_executions":
        event = next(
            row
            for row in _account_copies(db_session, test_user, monkeypatch)
            if row["topic"] == topic
        )
    old, sink = await _connect(manager, test_user)

    async def replace(*_: Any, **kwargs: Any) -> Delivery:
        manager.disconnect(old)
        new = await manager.connect_with_account(sink, event["account_id"])
        await ws._set_topic_visibility(new, viewer)
        return Delivery.FULL

    with monkeypatch.context() as change:
        change.setattr(ExecutionRecipient, "delivery", replace)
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
    priced_notice: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An old session never borrows a new login's permission."""
    event = priced_notice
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
    stale.send_text.assert_awaited_once()
    assert _last(fresh) == event


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("payload", "public"),
    [
        (
            {
                "status": "STOPPED",
                "total_tokens": 12,
                "estimated_cost": 1.5,
                "result": {"usage": {"cost": 1.5, "total_tokens": 12}},
            },
            {"status": "STOPPED", "result": {}},
        ),
        (
            {
                "result": {
                    "summary": "park",
                    "choices": [{"delta": {"text": "OK", "usage": {"cost": 0.0}}}],
                }
            },
            {"result": {"summary": "park", "choices": [{"delta": {"text": "OK"}}]}},
        ),
    ],
)
async def test_dedicated_delivery_after_snapshot_and_close(
    payload: dict[str, Any],
    public: dict[str, Any],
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
    blocked = ""
    queued: asyncio.Task[None]
    status = {
        **event,
        "type": "status_update",
        "payload": payload,
    }

    def authorize(
        ctx: account_hooks.AuthorizationContext, action: str, resource: Any
    ) -> account_hooks.Decision:
        """Veto the selected action while leaving the other gate open."""
        if action == blocked:
            return account_hooks.Decision("deny")
        return account_hooks.ALLOW

    monkeypatch.setattr(account_hooks, "_authorizer", authorize)

    async def forward(frame: dict[str, Any]) -> None:
        callback = bus.nc.subscribe.await_args.kwargs["cb"]
        await callback(
            SimpleNamespace(
                subject=f"flow-updates.{event['execution_id']}",
                data=json.dumps(frame).encode(),
            )
        )

    async def flush() -> None:
        nonlocal queued, blocked
        queued = asyncio.create_task(forward(status))
        await asyncio.sleep(0)
        assert not queued.done()
        blocked = "view_cost"

    async def receive() -> None:
        nonlocal blocked
        await queued
        blocked = ""
        callback = bus.nc.subscribe.await_args.kwargs["cb"]
        for subject in ("", f"flow-updates.{uuid4()}"):
            await callback(
                SimpleNamespace(subject=subject, data=json.dumps(status).encode())
            )
        for field in ("account_id", "flow_id", "execution_id"):
            await forward({**event, field: str(uuid4())})
        await forward({**event, "consent_owner_id": str(test_user.id)})
        await forward(
            {
                **event,
                "type": "approval_created",
                "tool_name": "owner_consent",
                "consent_owner_id": str(test_user.id),
            }
        )
        await forward(event)
        blocked = "view_cost"
        await forward(event)
        await forward(
            {**event, "type": "token_usage_update", "payload": {"total_tokens": 2}}
        )
        blocked = "view_flows"
        await forward(status)
        await forward({**status, "payload": {"status": "STOPPED"}})
        await forward(event)
        blocked = ""
        await forward(_account_notice(test_user))
        await forward(status)
        raise WebSocketDisconnect()

    bus.nc.flush.side_effect = flush
    sink.receive_json.side_effect = receive
    await ws.flow_execution_websocket(sink, UUID(event["execution_id"]))
    await forward(event)
    frames = [call.args[0] for call in sink.send_json.await_args_list]
    assert [frame["type"] for frame in frames[:2]] == ["connected", "snapshot"]
    assert frames[2] == {**status, "payload": public}
    assert frames[3] == event
    assert "estimated_cost" not in frames[4]["payload"]
    assert frames[5]["payload"] == {}
    assert frames[6] == status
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
        for denied in ("view_runtime_sessions", "view_flows"):
            monkeypatch.setattr(
                account_hooks,
                "_authorizer",
                lambda ctx, action, resource, denied=denied: account_hooks.Decision(
                    "deny" if action == denied else "allow"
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
            {},
        ),
        ("budget_update", {"budget_used": 2.5, "budget_limit": 9}, {}),
        (
            "status_update",
            {"estimated_cost": None},
            {"status": "STOPPED", "result": {"summary": "label"}},
        ),
        ("execution_completed", {"cost_usd": 4}, {"tool_calls_count": 1}),
    ],
)
def test_projection_preserves_ordinary_fields(
    kind: str, private: dict[str, Any], ordinary: dict[str, Any]
) -> None:
    """Omission preserves non-metered progress and the original frame."""
    frame = {"type": kind, "seq": 4, "payload": {**private, **ordinary}}
    assert without_live_usage(frame) == {**frame, "payload": ordinary}
    assert frame["payload"] == {**private, **ordinary}


def test_status_metering_in_provider_envelopes() -> None:
    """Keep counters and tool input on the stored and live projections."""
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
                "cost": "0.00",
                "choices": [{"message": {"usage": priced, "tool_calls": calls}}],
                "estimated_cost": 0,
            },
        },
    }
    for project in (without_event_usage, without_live_usage):
        assert project(frame) == {
            "type": "status_update",
            "seq": 7,
            "payload": {
                "response": {},
                "result": {"choices": [{"message": {"tool_calls": calls}}]},
            },
        }


def test_result_metering_keeps_application_currency_and_limits() -> None:
    """Scope provider-specific prices to metering, including token breakdowns."""
    data = {"usage": {"hours": 3, "invoice_usd": 4}, "budget": 3}
    counters = {"input_tokens": 10, "input_tokens_details": {"cached_tokens": 2}}
    result = {
        "data": [data, {"usage": [{"cache_write_tokens": 3, "provider_fee_usd": 0}]}],
        "usage": {
            **counters,
            "input_tokens_details": {"cached_tokens": 2, "cost": "0"},
            "provider_fee_usd": 0.1,
        },
        "budget": {"hours": 3, "flow_current_spend_usd": 0, "flow_limit_usd": 1},
        "execution_limits": {"max_usd": 1, "max_turns": 2},
        "cost_usd": None,
        "estimated_cost": 0,
    }
    assert without_result_usage(result) == {
        "data": [data, {}],
        "budget": {"hours": 3},
        "execution_limits": {"max_turns": 2},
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
    public = without_live_usage(frame)
    assert public["payload"] == {
        "milestone": "tree_stopped",
        "message": "1 stopped",
        "_stop_coverage": {"children": [{"status": "STOPPED"}]},
    }
    assert frame == original


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "change",
    [
        "revoked",
        "rotated",
        "ended",
        "stopped",
        "rebound",
        "missing",
        "account",
        "agent",
        "review",
        "membership generation",
        "key only",
    ],
)
async def test_key_binding_rechecked_before_send(
    manager: WebSocketManager,
    event: dict[str, Any],
    priced_notice: dict[str, Any],
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
    change: str,
    db_session: Session,
) -> None:
    """An inert key record cannot outlive revocation, rotation or its runtime."""
    runtime = crud.crud_runtime_session.upsert_by_source(
        db_session,
        account_id=test_user.account_id,
        session_source_type="codex",
        session_source_id="example",
        started_at=datetime(2026, 1, 1),
    )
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
    if change == "key only":
        monkeypatch.setattr(test_user, "_auth_token_data", None)
    monkeypatch.setattr(test_user, "_auth_api_key", key, raising=False)
    monkeypatch.setattr(crud.crud_api_key, "get", MagicMock(return_value=key))
    monkeypatch.setattr(
        crud.crud_runtime_session,
        "get_account_session",
        MagicMock(return_value=runtime),
    )
    _, sink = await _connect(manager, test_user)
    await manager.broadcast_json(priced_notice, priced_notice["account_id"])
    assert _last(sink) == priced_notice
    if change in {"revoked", "key only"}:
        key.is_active = False
    elif change == "rotated":
        key.key_hash = uuid4().hex
    elif change == "rebound":
        key.context_data = {}
    elif change == "missing":
        monkeypatch.setattr(
            crud.crud_flow_execution, "get_status", MagicMock(return_value=None)
        )
    elif change == "membership generation":
        monkeypatch.setattr(auth_revocation, "publish_realtime", MagicMock())
        crud.crud_user.bump_auth_generation(db_session, test_user.id, commit=False)
    elif change == "account":
        key.account_id = uuid4()
    elif change == "agent":
        key.context_data = {"credential_kind": "managed_agent_durable"}
    elif change == "review":
        key.context_data = {"read_only_review": True}
    elif change == "ended":
        runtime.ended_at = datetime(2026, 1, 1)
    else:
        monkeypatch.setattr(
            crud.crud_flow_execution, "get_status", MagicMock(return_value="STOPPED")
        )
    await manager.broadcast_json(priced_notice, priced_notice["account_id"])
    sink.send_text.assert_awaited_once()


@pytest.mark.asyncio
async def test_ordinary_content_skips_cost_lookup(
    manager: WebSocketManager,
    event: dict[str, Any],
    viewer: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Skip cost checks for logs and all permission reads for unrelated notices."""
    _, sink = await _connect(manager, viewer)
    check = MagicMock(wraps=work_selection.holds_permission)
    monkeypatch.setattr(work_selection, "holds_permission", check)
    for frame in (
        {**event, "type": "agent_log_line", "payload": {"line": "sample"}},
        {**event, "type": "status_update", "payload": {"status": "STOPPED"}},
        {"type": "activity_update", "payload": {"count": 5}},
        {"topic": "gateway_activity", "type": "mcp_call", "payload": {"status": "ok"}},
    ):
        await manager.broadcast_json(frame, event["account_id"])
        assert _last(sink) == frame
    assert [call.args[2] for call in check.call_args_list] == ["view_flows"] * 2
    for topic, kind, payload in (
        ("gateway_activity", "model_gateway_call", {"total_tokens": 7}),
        ("budget_health", "budget_health_updated", {"status_code": 200}),
    ):
        frame = {"topic": topic, "type": kind, "payload": payload}
        await manager.broadcast_json(frame, event["account_id"])
        assert _last(sink) == {**frame, "payload": {}}
    assert [call.args[2] for call in check.call_args_list[2:]] == ["view_cost"] * 2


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
        for nested in (
            {"execution_id": str(other.id)},
            {"execution_id": None},
            {"current_execution_id": None},
            {"flow_execution_id": None},
            {"account_id": str(uuid4())},
        ):
            await manager.broadcast_json(
                {**status, "payload": {"estimated_cost": 2, key: nested}}, account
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
    test_user: models.User,
    kind: str,
    topic: str,
) -> None:
    """Do not treat a compact run reference like an unrelated account notice."""
    account = event["account_id"]
    _, sink = await _connect(manager, viewer)
    _, granted = await _connect(manager, test_user)
    base = {"account_id": account, "type": kind, "topic": topic}
    bound = crud.crud_runtime_session.upsert_by_source(
        db_session,
        account_id=test_user.account_id,
        session_source_type="flow_execution",
        session_source_id=event["execution_id"],
        started_at=datetime(2026, 1, 1),
    )
    indirect = _usage(db_session, account, runtime_session_id=bound.id)
    for link in (
        {"runtime_session_id": str(bound.id)},
        {"api_usage_id": str(indirect.id)},
        {"retry_of_api_usage_id": str(indirect.id)},
    ):
        await manager.broadcast_json(
            {**base, "payload": {**link, "estimated_cost": 2.5}}, account
        )
    for recipient in (sink, granted):
        recipient.send_text.assert_not_awaited()
    for run in (event["execution_id"], None):
        usage = _usage(db_session, account, flow_execution_id=run)
        frame = {
            **base,
            "payload": {"api_usage_id": str(usage.id), "estimated_cost": 2.5},
        }
        await manager.broadcast_json(frame, account)
        if run:
            await manager.broadcast_json(
                {
                    **base,
                    "payload": {
                        "retry_of_api_usage_id": str(usage.id),
                        "estimated_cost": 2.5,
                    },
                },
                account,
            )
            sink.send_text.assert_not_awaited()
            await manager.broadcast_json({**frame, "execution_id": run}, account)
            assert "estimated_cost" not in _last(sink)["payload"]
        else:
            assert _last(granted) == frame
            assert _last(sink)["payload"] == (
                {} if topic == "budget_health" else {"api_usage_id": str(usage.id)}
            )
    assert sink.send_text.await_count == granted.send_text.await_count == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("linked", [True, False])
async def test_nested_only_account_copies(
    manager: WebSocketManager,
    test_user: models.User,
    viewer: models.User,
    db_session: Session,
    event: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    linked: bool,
) -> None:
    """Check compact gateway and budget copies even without a top-level amount."""
    _, denied = await _connect(manager, viewer)
    _, allowed = await _connect(manager, test_user)
    run = event["execution_id"] if linked else None
    for copy in _account_copies(db_session, test_user, monkeypatch, run=run):
        message = {"text": "OK", "usage": {"cost": "0", "output_tokens": 1}}
        frame = {
            **copy,
            "payload": {"response": {"choices": [{"message": message}]}},
        }
        original = deepcopy(frame)
        await manager.broadcast_json(frame, event["account_id"])
        assert _last(allowed) == original == frame
        expected = {"response": {"choices": [{"message": {"text": "OK"}}]}}
        if frame["topic"] == "budget_health":
            expected = {}
        assert _last(denied) == {**frame, "payload": expected}


def _account_copies(
    db: Session,
    user: models.User,
    monkeypatch: pytest.MonkeyPatch,
    *,
    run: str | None = None,
) -> list[dict[str, Any]]:
    """Capture actual wire envelopes without publishing or queuing."""
    from preloop.services import model_gateway_events as gateway

    usage = crud.crud_api_usage.create(
        db,
        obj_in={
            "account_id": user.account_id,
            "flow_execution_id": run,
            "endpoint": "/example",
            "method": "POST",
            "status_code": 200,
            "duration": 1,
            "estimated_cost": 0.25,
            "total_tokens": 15,
            "meta_data": {"budget": {"budget_used": 0.25, "budget_limit": 5}},
        },
    )
    copies: list[dict[str, Any]] = []
    emitter = gateway.ModelGatewayEventEmitter(db)
    monkeypatch.setattr(gateway, "emit_account_event", copies.append)
    monkeypatch.setattr(
        gateway, "publish_realtime", lambda _, raw: copies.append(json.loads(raw))
    )
    monkeypatch.setattr(emitter, "_emit_budget_webhooks", MagicMock())
    emitter.emit_for_usage(
        usage=usage, request_payload=None, response_payload={"text": "OK"}
    )
    topics = ["gateway_activity", "budget_health"]
    if run:
        topics.insert(0, "flow_executions")
    assert [row["topic"] for row in copies] == topics
    assert all(row.get("execution_id") == run for row in copies)
    assert all(row["payload"]["estimated_cost"] == 0.25 for row in copies)
    return copies


@pytest.mark.asyncio
@pytest.mark.parametrize("subscribed", [True, False])
async def test_account_only_copies_recheck_cost_without_flow_access(
    manager: WebSocketManager,
    test_user: models.User,
    viewer: models.User,
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
    subscribed: bool,
) -> None:
    """An account subscription never grants usage or requires a synthetic run."""
    frames = _account_copies(db_session, test_user, monkeypatch)
    original = deepcopy(frames)
    limited, reader = await _connect(manager, viewer)
    full, owner = await _connect(manager, test_user)
    if subscribed:
        for connection in (full, limited):
            for frame in frames:
                assert manager.subscribe(connection, frame["topic"])

    def authorize(
        ctx: account_hooks.AuthorizationContext, action: str, resource: Any
    ) -> account_hooks.Decision:
        assert action == "view_cost"
        if mode == "error":
            raise RuntimeError("unavailable")
        return account_hooks.Decision("allow" if mode == "allow" else "deny")

    check = MagicMock(side_effect=authorize)
    monkeypatch.setattr(account_hooks, "_authorizer", check)
    for mode in ("allow", "deny", "error", "allow"):
        for frame in frames:
            await manager.broadcast_json(frame, frame["account_id"])
            hidden = _last(reader)
            assert hidden["topic"] == frame["topic"]
            assert "estimated_cost" not in hidden["payload"]
            assert "total_tokens" not in hidden["payload"]
            assert "budget" not in hidden["payload"]
            if frame["topic"] == "gateway_activity":
                assert hidden["payload"]["status_code"] == 200
            assert _last(owner) == (frame if mode == "allow" else hidden)
    assert reader.send_text.await_count == owner.send_text.await_count == 8
    assert check.call_count == 8
    assert frames == original
    crud.crud_user.update(db_session, db_obj=test_user, obj_in={"is_active": False})
    for frame in frames:
        await manager.broadcast_json(frame, frame["account_id"])
    assert owner.send_text.await_count == 8
    assert reader.send_text.await_count == 10


@pytest.mark.asyncio
@pytest.mark.parametrize("amount", [0.0, 0.25])
async def test_orchestrator_park_result_across_recipients(
    manager: WebSocketManager,
    event: dict[str, Any],
    test_user: models.User,
    viewer: models.User,
    db_session: Session,
    amount: float,
) -> None:
    """Project a status-less result only for the reader currently denied usage."""
    from preloop.services.flow_orchestrator import FlowExecutionOrchestrator

    sink = MagicMock(is_connected=True, publish=AsyncMock())
    run: Any = FlowExecutionOrchestrator(
        db=db_session,
        flow_id=UUID(event["flow_id"]),
        trigger_event_data={},
        nats_client=sink,
    )
    run.flow = crud.crud_flow.get(db_session, id=run.flow_id)
    run.execution_log = crud.crud_flow_execution.get(
        db_session, id=event["execution_id"]
    )
    content = {
        "summary": "Paused",
        "artifacts": [{"cost": "label", "name": "output"}],
        "tool_calls": [{"arguments": {"cost": "low", "max_tokens": 40}}],
    }
    result = {
        **content,
        "usage": {"cost": amount, "input_tokens": 10},
        "response": {
            "text": "OK",
            "choices": [
                {
                    "message": {
                        "text": "reply",
                        "cost_usd": amount,
                        "usage": {"output_tokens": 1},
                    }
                }
            ],
        },
        "stream_events": [
            {"data": {"delta": {"text": "part", "estimated_cost": amount}}}
        ],
    }
    await run._publish_update(
        "status_update", {"result": result, "tool_calls_count": 2}
    )
    frame = json.loads(sink.publish.await_args.args[1])
    assert frame["seq"] > 0 and frame["lifecycle_seq"] > 0
    assert "status" not in frame["payload"] and "estimated_cost" not in frame["payload"]
    original = deepcopy(frame)
    _, reader = await _connect(manager, viewer)
    _, owner = await _connect(manager, test_user)
    await manager.broadcast_json(frame, frame["account_id"])
    expected = {
        **content,
        "response": {"text": "OK", "choices": [{"message": {"text": "reply"}}]},
        "stream_events": [{"data": {"delta": {"text": "part"}}}],
    }
    assert _last(reader) == {
        **original,
        "payload": {**original["payload"], "result": expected},
    }
    assert _last(owner) == original == frame
    assert _last(owner)["payload"]["result"] == result


@pytest.mark.asyncio
@pytest.mark.parametrize("endpoint", ["legacy", "unified", "message"])
async def test_socket_registration_follows_current_identity(
    manager: WebSocketManager,
    test_user: models.User,
    viewer: models.User,
    event: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    endpoint: str,
) -> None:
    """The real handlers bind each registration and retire it before cleanup."""
    sink = AsyncMock()
    sink.headers = sink.query_params = {}
    sink.scope = {"state": {"user": test_user}}
    sessions = MagicMock(sessions={})
    sessions.create_session = AsyncMock(
        return_value=SimpleNamespace(
            id="sample", metadata={}, is_authenticated=True, display_name="member"
        )
    )
    sessions.end_session = AsyncMock()
    monkeypatch.setattr(ws, "session_manager", sessions)
    monkeypatch.setattr(ws, "get_client_ip", lambda _: None)
    monkeypatch.setattr(ws, "_resolve_token_user", AsyncMock(return_value=viewer))
    calls = 0

    async def during_upgrade(*args: Any) -> None:
        await manager.broadcast_json(event, event["account_id"])

    sessions.upgrade_session = AsyncMock(side_effect=during_upgrade)

    async def receive() -> str:
        nonlocal calls
        calls += 1
        await manager.broadcast_json(event, event["account_id"])
        if calls == 1 and endpoint == "message":
            return json.dumps({"type": "authenticate", "token": "synthetic"})
        if endpoint != "message":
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
    handler = ws.websocket_endpoint if endpoint == "legacy" else ws.unified_websocket
    await handler(sink)
    assert sink.send_text.await_count == 2
    assert json.loads(sink.send_text.await_args_list[0].args[0]) == event
    assert "estimated_cost" not in _last(sink)["payload"]
    assert not manager.execution_recipients and not manager.active_connections


@pytest.mark.asyncio
@pytest.mark.parametrize("direct", [True, False])
async def test_managed_session_and_flow_veto_withhold_entire_copy(
    direct: bool,
    manager: WebSocketManager,
    db_session: Session,
    test_user: models.User,
    event: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A stored usage can link a session absent from the outer routing fields."""
    runtime = crud.crud_runtime_session.upsert_by_source(
        db_session,
        account_id=test_user.account_id,
        started_at=datetime(2026, 1, 1),
        session_source_type="codex",
        session_source_id="example",
    )
    agent = crud.crud_managed_agent.upsert_from_runtime_session(
        db_session,
        account_id=test_user.account_id,
        runtime_session_id=runtime.id,
        display_name="Example",
        owner_user_id=test_user.id,
        session_source_type="codex",
        session_source_id="example",
    )
    if direct:
        runtime = crud.crud_runtime_session.upsert_by_source(
            db_session,
            account_id=test_user.account_id,
            started_at=datetime(2026, 1, 1),
            session_source_type="managed_agent",
            session_source_id=str(agent.id),
        )
    usage = crud.crud_api_usage.create(
        db_session,
        obj_in={
            "account_id": test_user.account_id,
            "flow_execution_id": event["execution_id"],
            "runtime_session_id": runtime.id,
            "endpoint": "/example",
            "method": "POST",
            "status_code": 200,
            "duration": 1,
        },
    )
    event["payload"]["api_usage_id"] = str(usage.id)
    _, sink = await _connect(manager, test_user)

    def authorize(
        ctx: account_hooks.AuthorizationContext, action: str, resource: Any
    ) -> account_hooks.Decision:
        subject = ctx.attributes.get("resource_type", action)
        return account_hooks.Decision("deny" if subject == blocked else "allow")

    monkeypatch.setattr(account_hooks, "_authorizer", authorize)
    for denied in ("view_runtime_sessions", "flow", "managed_agent"):
        blocked = denied
        await manager.broadcast_json(event, event["account_id"])
    sink.send_text.assert_not_awaited()
    blocked = "view_cost"
    await manager.broadcast_json(event, event["account_id"])
    assert "estimated_cost" not in _last(sink)["payload"]
    blocked = ""
    await manager.broadcast_json(event, event["account_id"])
    assert _last(sink) == event


@pytest.mark.asyncio
async def test_gateway_emitter_rechecks_role_after_wait(
    manager: WebSocketManager,
    test_user: models.User,
    viewer: models.User,
    event: dict[str, Any],
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The first sink can delay a later reader on either kind of gateway copy."""
    role = crud.crud_role.get_by_name(db_session, name="executor")
    assert role is not None
    _, first = await _connect(manager, test_user)
    _, second = await _connect(manager, viewer)

    async def revoke(_: str) -> None:
        assert crud.crud_user_role.remove_role(
            db_session, user_id=viewer.id, role_id=role.id
        )

    for run in (None, event["execution_id"]):
        frames = _account_copies(db_session, test_user, monkeypatch, run=run)
        for frame in frames:
            crud.crud_user_role.assign_role(
                db_session, user_id=viewer.id, role_id=role.id
            )
            first.send_text.side_effect = None
            await manager.broadcast_json(frame, frame["account_id"])
            assert _last(second) == frame
            first.send_text.side_effect = revoke
            await manager.broadcast_json(frame, frame["account_id"])
            assert _last(first) == frame
            assert "estimated_cost" not in _last(second)["payload"]
            assert "total_tokens" not in _last(second)["payload"]
    assert first.send_text.await_count == second.send_text.await_count == 10


@pytest.mark.asyncio
async def test_unproven_credential_gets_no_execution_or_account_copy(
    manager: WebSocketManager,
    test_user: models.User,
    event: dict[str, Any],
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Missing, mismatched and expired credentials provide no audience."""
    frames = [event, *_account_copies(db_session, test_user, monkeypatch)]
    for claims in (
        None,
        TokenData(sub=str(uuid4())),
        TokenData(sub=str(test_user.id), exp=datetime(2000, 1, 1)),
        TokenData(sub=str(test_user.id), refresh=True),
    ):
        monkeypatch.setattr(test_user, "_auth_token_data", claims)
        key, sink = await _connect(manager, test_user)
        for frame in frames:
            await manager.broadcast_json(frame, frame["account_id"])
        sink.send_text.assert_not_awaited()
        manager.disconnect(key)


@pytest.mark.asyncio
@pytest.mark.parametrize("amount", [0.0, None])
async def test_account_publisher_copies(
    manager: WebSocketManager,
    db_session: Session,
    test_user: models.User,
    viewer: models.User,
    monkeypatch: pytest.MonkeyPatch,
    amount: float | None,
) -> None:
    """Compare actual publisher bytes with each recipient's serialized copy."""
    from preloop.services import account_realtime, openai_gateway
    from preloop.services.model_gateway_events import ModelGatewayEventEmitter

    account = str(test_user.account_id)
    published = MagicMock()
    monkeypatch.setattr(account_realtime, "publish_realtime", published)
    monkeypatch.setattr(
        openai_gateway,
        "_emit_account_event_nonblocking",
        account_realtime.emit_account_event,
    )
    gateway = MagicMock()
    gateway.auth_context = SimpleNamespace(account_id=account, api_key=None)
    gateway._resolve_runtime_session.return_value = None
    gateway._resolve_managed_agent_id.return_value = None
    gateway._gateway_request_id = str(uuid4())
    openai_gateway.OpenAIGatewayService._emit_gateway_request_started(
        gateway, MagicMock(), "example", {}, "responses"
    )
    usage = _usage(
        db_session,
        account,
        estimated_cost=amount,
        total_tokens=9,
        meta_data={
            "gateway_request_id": gateway._gateway_request_id,
            "budget": {"account_limit_usd": 7, "account_current_spend_usd": 3},
            "usage_details": {"prompt_tokens_details": {"cached_tokens": 4, "cost": 1}},
        },
    )
    emitter = ModelGatewayEventEmitter(db_session)
    monkeypatch.setattr(emitter, "_emit_budget_webhooks", MagicMock())
    emitter.emit_for_usage(
        usage=usage,
        request_payload={"max_tokens": 12},
        response_payload={
            "usage": {"total_tokens": 9, "cost_details": {"fee": 3}},
            "stream_events": [{"data": {"usage": {"cost": "1", "tokens": 5}}}],
        },
    )
    frames = [json.loads(call.args[1]) for call in published.call_args_list]
    assert [frame["type"] for frame in frames] == [
        "model_gateway_request_started",
        "model_gateway_call",
        "budget_health_updated",
    ]
    assert [frame["payload"]["estimated_cost"] for frame in frames] == [
        0,
        amount,
        amount,
    ]
    assert all("execution_id" not in frame for frame in frames)
    subscribed, restricted = await _connect(manager, viewer)
    for topic in ("gateway_activity", "budget_health"):
        assert manager.subscribe(subscribed, topic)
    _, authorized = await _connect(manager, test_user)
    _, legacy = await _connect(manager, viewer)
    _, later = await _connect(manager, test_user)
    for frame in frames:
        original = deepcopy(frame)
        expected = deepcopy(frame)
        body = expected["payload"]
        del body["estimated_cost"]
        body.pop("budget", None)
        if frame["type"] == "model_gateway_call":
            body.pop("prompt_tokens_details")
            body["response"] = {"stream_events": [{"data": {}}]}
        for key in (
            "total_tokens",
            "input_tokens",
            "output_tokens",
            "prompt_tokens",
            "completion_tokens",
            "cache_read_input_tokens",
            "cache_creation_input_tokens",
            "cache_miss_input_tokens_reported",
            "usage_warnings",
        ):
            body.pop(key, None)
        if frame["type"] == "budget_health_updated":
            expected["payload"] = {}
        await manager.broadcast_json(frame, account)
        await manager.broadcast(json.dumps(frame), account)
        assert frame == original
        for sink, wanted in (
            (restricted, expected),
            (authorized, original),
            (legacy, expected),
            (later, original),
        ):
            assert [json.loads(c.args[0]) for c in sink.send_text.await_args_list] == [
                wanted,
                wanted,
            ]
            sink.send_text.reset_mock()


@pytest.mark.asyncio
async def test_account_only_role_changes_without_flow_lookup(
    manager: WebSocketManager,
    db_session: Session,
    viewer: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A topic never grants a price, and an account read needs no fake run."""
    connection, sink = await _connect(manager, viewer)
    assert manager.subscribe(connection, "budget_health")
    frame = _account_notice(viewer)
    account = crud.crud_account.get(db_session, id=viewer.account_id)
    role = crud.crud_role.get_by_name(db_session, name="executor")
    assert account and role
    crud.crud_account.update(
        db_session, db_obj=account, obj_in={"members_view_others_work": False}
    )
    calls: list[tuple[UUID, UUID, str, Any]] = []

    def check(
        ctx: account_hooks.AuthorizationContext, action: str, resource: Any
    ) -> account_hooks.Decision:
        """Record scalar inputs while the fresh session is open."""
        calls.append((ctx.account_id, ctx.user.id, action, resource))
        return account_hooks.ALLOW

    monkeypatch.setattr(account_hooks, "_authorizer", check)
    run_lookup = MagicMock(side_effect=AssertionError)
    monkeypatch.setattr(crud.crud_flow_execution, "owner_user_id_for", run_lookup)
    await manager.broadcast_json(frame, frame["account_id"])
    assert _last(sink)["payload"] == {}
    crud.crud_user_role.assign_role(db_session, user_id=viewer.id, role_id=role.id)
    await manager.broadcast_json(frame, frame["account_id"])
    assert _last(sink) == frame
    assert calls == [(viewer.account_id, viewer.id, "view_cost", None)]
    assert crud.crud_user_role.remove_role(
        db_session, user_id=viewer.id, role_id=role.id
    )
    await manager.broadcast_json(frame, frame["account_id"])
    assert sink.send_text.await_count == 3
    assert _last(sink)["payload"] == {}
    run_lookup.assert_not_called()


@pytest.mark.asyncio
async def test_nested_only_gateway_charge(
    manager: WebSocketManager, viewer: models.User, test_user: models.User
) -> None:
    """Metering alone triggers a check, leaving ordinary tool inputs intact."""
    _, reader = await _connect(manager, viewer)
    _, owner = await _connect(manager, test_user)
    request = {"tools": [{"cost": "label"}]}
    frame: dict[str, Any] = {
        "account_id": str(viewer.account_id),
        "topic": "gateway_activity",
        "type": "model_gateway_call",
        "payload": {
            "request": request,
            "meta_data": {"usage_details": {"cost_usd": 0.0, "tokens": 7}},
            "response": {
                "usage": {"input_tokens_details": {"cost": 2, "cached_tokens": 1}},
                "choices": [
                    {
                        "delta": {
                            "meta_data": {
                                "estimated_cost": 2,
                                "total_tokens": 3,
                                "id": "part",
                            }
                        }
                    }
                ],
            },
        },
    }
    original = deepcopy(frame)
    await manager.broadcast_json(frame, frame["account_id"])
    assert _last(reader)["payload"] == {
        "request": request,
        "meta_data": {},
        "response": {"choices": [{"delta": {"meta_data": {"id": "part"}}}]},
    }
    assert _last(owner) == frame == original


@pytest.mark.asyncio
async def test_account_notice_requires_current_session_read(
    manager: WebSocketManager,
    db_session: Session,
    test_user: models.User,
    viewer: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A session resolved from usage carries the same read gate as an attachment."""
    session = crud.crud_runtime_session.upsert_by_source(
        db_session,
        account_id=test_user.account_id,
        session_source_type="codex",
        session_source_id="example",
        started_at=datetime(2026, 1, 1),
    )
    usage = _usage(db_session, str(test_user.account_id), runtime_session_id=session.id)
    frame = _account_notice(test_user, api_usage_id=str(usage.id))
    explicit = {**frame, "runtime_session_id": str(session.id)}
    related = _account_notice(test_user, parent_session_id=str(session.id))
    account = crud.crud_account.get(db_session, id=viewer.account_id)
    role = crud.crud_role.get_by_name(db_session, name="executor")
    assert account and role
    _, shared = await _connect(manager, viewer)
    attached, stream = await _connect(manager, viewer)
    manager.session_streams[attached] = SessionStreamFilter(str(session.id))
    _, owner = await _connect(manager, test_user)

    async def deliver() -> None:
        """Only explicit session links should reach an attached socket."""
        for data in (related, frame, explicit):
            await manager.broadcast_json(data, frame["account_id"])
            assert _last(owner) == data

    await deliver()
    for sink in (shared, stream):
        assert _last(sink)["payload"] == {}
    crud.crud_user_role.assign_role(db_session, user_id=viewer.id, role_id=role.id)
    await deliver()
    assert _last(shared) == _last(stream) == explicit
    assert (shared.send_text.await_count, stream.send_text.await_count) == (6, 2)
    shared.send_text.reset_mock()
    stream.send_text.reset_mock()
    with monkeypatch.context() as veto:
        veto.setattr(
            account_hooks,
            "_authorizer",
            lambda ctx, action, resource: account_hooks.Decision(
                "deny"
                if ctx.user.id == viewer.id and action == "view_runtime_sessions"
                else "allow"
            ),
        )
        await deliver()
    crud.crud_account.update(
        db_session, db_obj=account, obj_in={"members_view_others_work": False}
    )
    await deliver()
    shared.send_text.assert_not_awaited()
    stream.send_text.assert_not_awaited()


@pytest.mark.asyncio
async def test_account_notice_rejects_unproven_routes(
    manager: WebSocketManager,
    db_session: Session,
    event: dict[str, Any],
    test_user: models.User,
    test_viewer_user: models.User,
) -> None:
    """An account price grant cannot rescue an inconsistent or missing link."""
    account = event["account_id"]
    other = str(test_viewer_user.account_id)
    foreign = _usage(db_session, other)
    _, sink = await _connect(manager, test_user)
    _, outsider = await _connect(manager, test_viewer_user)
    unbound = AsyncMock()
    await manager.connect_with_account(unbound, account)
    wrong, mismatch = await _connect(manager, test_viewer_user)
    manager.connection_accounts[wrong] = account
    frame = _account_notice(test_user)
    await manager.broadcast_json(frame, None)
    await manager.broadcast_json(frame, other)
    for extra in (
        {"account_id": other},
        {"topic": "gateway_activity"},
        {"execution_id": None},
        {"seq": 0},
        {"sequence_domain": "execution"},
        {"sequence_domain": "lifecycle"},
        {"flow_id": event["flow_id"]},
        {"flow_execution_id": "invalid"},
        {"execution_id": str(uuid4())},
    ):
        await manager.broadcast_json({**frame, **extra}, account)
    for fields in (
        {"account_id": other},
        {"metadata": {"execution_id": event["execution_id"]}},
        {"lifecycle_seq": 1},
        {"runtime_principal": {"type": "flow_execution", "id": event["execution_id"]}},
        {"api_usage_id": str(foreign.id)},
        {"api_usage_id": None},
        {"retry_of_api_usage_id": str(uuid4())},
        {"api_usage_id": "invalid"},
        {"consent_owner_id": str(test_user.id)},
    ):
        await manager.broadcast_json(
            {**frame, "payload": {**frame["payload"], **fields}}, account
        )
    sink.send_text.assert_not_awaited()
    await manager.broadcast_json(frame, account)
    assert _last(sink) == frame
    for target in (outsider, unbound, mismatch):
        target.send_text.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "change",
    ["inactive", "account", "missing", "lookup", "person", "subject", "expired"],
)
async def test_invalid_identity_gets_no_account_copy(
    manager: WebSocketManager,
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
    change: str,
) -> None:
    """Invalid or unverifiable membership cannot receive even a masked frame."""
    monkeypatch.setattr(auth_revocation, "publish_realtime", MagicMock())
    frame = _account_notice(test_user)
    if change in {"subject", "expired"}:
        claims = TokenData(
            sub=str(uuid4()) if change == "subject" else str(test_user.id),
            gen=test_user.auth_generation,
            exp=datetime(2000, 1, 1) if change == "expired" else None,
        )
        monkeypatch.setattr(test_user, "_auth_token_data", claims, raising=False)
    _, sink = await _connect(manager, test_user)
    if change == "inactive":
        crud.crud_user.deactivate(db_session, user_id=test_user.id)
    elif change == "account":
        account = crud.crud_account.get(db_session, id=test_user.account_id)
        assert account is not None
        crud.crud_account.update(
            db_session, db_obj=account, obj_in={"is_active": False}
        )
    elif change == "missing":
        monkeypatch.setattr(crud.crud_user, "get", MagicMock(return_value=None))
    elif change == "lookup":
        monkeypatch.setattr(crud.crud_user, "get", MagicMock(side_effect=RuntimeError))
    elif change == "person":
        moved = models.User(
            id=test_user.id,
            account_id=test_user.account_id,
            person_id=uuid4(),
            is_active=True,
        )
        monkeypatch.setattr(crud.crud_user, "get", MagicMock(return_value=moved))
    await manager.broadcast_json(frame, frame["account_id"])
    sink.send_text.assert_not_awaited()
