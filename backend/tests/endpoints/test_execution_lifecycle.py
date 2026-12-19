"""Bounded lifecycle stream and snapshot ordering, without external services."""

import asyncio
import json
from collections.abc import Callable, Coroutine
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import UUID, uuid4

import pytest
from fastapi import WebSocketDisconnect

from preloop.api.endpoints import websockets as ws
from preloop.services.execution_realtime import MAX_LIFECYCLE_BYTES, lifecycle_event

Callback = Callable[[SimpleNamespace], Coroutine[Any, Any, None]]


def socket() -> MagicMock:
    """Create an authenticated socket without live credentials or traffic."""
    user = SimpleNamespace(account_id=uuid4(), id=uuid4(), username="owner")
    result = MagicMock()
    result.scope = {"state": {"user": user}}
    result.accept = AsyncMock()
    result.close = AsyncMock()
    result.send_json = AsyncMock()
    result.send_text = AsyncMock()
    result.query_params = {}
    return result


def bus() -> MagicMock:
    """Mock NATS with a real async subscription boundary."""
    result = MagicMock()
    result.connect = AsyncMock()
    result.close = AsyncMock()
    result.nc.flush = AsyncMock()
    result.nc.subscribe = AsyncMock(return_value=MagicMock(unsubscribe=AsyncMock()))
    return result


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "event_type,seq",
    [("status_update", 5), ("model_gateway_call", 3), ("agent_log_line", 6)],
)
async def test_execution_socket_sends_snapshot_after_subscribe(
    event_type: str, seq: int
) -> None:
    client, event_bus = socket(), bus()
    execution_id = uuid4()
    order = []
    callback_task = None
    snapshot = {
        "type": "snapshot",
        "execution_id": str(execution_id),
        "flow_id": str(uuid4()),
        "seq": 4,
        "status": "STOPPED",
        "agent_session_reference": "run-1",
        "start_time": "2026-10-28T10:00:00+00:00",
        "end_time": "2026-10-28T10:01:00+00:00",
        "stop_requested_at": "2026-10-28T10:00:59+00:00",
        "stop_confirmed_at": "2026-10-28T10:01:00+00:00",
    }

    async def subscribe(subject: str, cb: Callback) -> MagicMock:
        nonlocal callback_task
        order.append("subscribed")
        callback_task = asyncio.create_task(
            cb(
                SimpleNamespace(
                    subject=subject,
                    data=json.dumps(
                        {
                            "type": event_type,
                            "account_id": str(client.scope["state"]["user"].account_id),
                            "flow_id": snapshot["flow_id"],
                            "execution_id": str(execution_id),
                            "seq": seq,
                            "payload": {"status": "STOPPED"},
                        }
                    ).encode(),
                )
            )
        )
        await asyncio.sleep(0)
        return MagicMock(unsubscribe=AsyncMock())

    async def load(operation: object) -> object:
        if not order:
            return client.scope["state"]["user"].account_id
        order.append("snapshot_read")
        assert callback_task is not None and not callback_task.done()
        return snapshot

    async def receive() -> None:
        assert callback_task is not None
        await callback_task
        if event_type == "agent_log_line":
            relay = event_bus.nc.subscribe.await_args.kwargs["cb"]
            event = client.send_json.await_args.args[0]
            for field in ("execution_id", "flow_id", "account_id"):
                frame = {**event, field: str(uuid4())}
                await relay(
                    SimpleNamespace(
                        subject=f"flow-updates.{execution_id}",
                        data=json.dumps(frame).encode(),
                    )
                )
        raise WebSocketDisconnect()

    event_bus.nc.subscribe.side_effect = subscribe
    client.receive_json = receive
    with (
        patch.object(ws, "EventBus", return_value=event_bus),
        patch.object(ws, "run_db_async", load),
        patch.object(ws.ExecutionRecipient, "delivery", return_value=ws.Delivery.FULL),
        patch.object(
            ws,
            "delivery_scope",
            return_value=ws.EventScope(execution_id, UUID(str(snapshot["flow_id"]))),
        ),
    ):
        await ws.flow_execution_websocket(client, execution_id)
    assert order == ["subscribed", "snapshot_read"]
    assert [call.args[0]["type"] for call in client.send_json.call_args_list] == [
        "connected",
        "snapshot",
        event_type,
    ]
    assert client.send_json.call_args_list[1].args[0] == snapshot
    event_bus.nc.flush.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("revoked", [False, True])
async def test_flow_stream_filters_before_send_and_rechecks_permission(
    revoked: bool,
) -> None:
    client, event_bus = socket(), bus()
    flow_id = uuid4()
    account_id = client.scope["state"]["user"].account_id
    handler: Callback | None = None
    execution = uuid4()
    reads = AsyncMock(return_value=True)
    decision = AsyncMock(return_value=ws.Delivery.DROP if revoked else ws.Delivery.FULL)

    async def subscribe(subject: str, cb: Callback, **kwargs: object) -> MagicMock:
        nonlocal handler
        handler = cb
        assert subject == "flow-updates.*"
        return MagicMock(unsubscribe=AsyncMock())

    async def receive() -> None:
        assert handler is not None
        base = {
            "flow_id": str(flow_id),
            "account_id": str(account_id),
            "execution_id": str(execution),
            "type": "status_update",
            "seq": 200,
            "lifecycle_seq": 2,
            "payload": {
                "status": "RUNNING",
                "line": "private" * 100000,
                "agent_session_reference": "😀" * 300000,
            },
        }
        for changes in (
            {"account_id": str(uuid4())},
            {"flow_id": str(uuid4())},
            {"account_id": None},
            {"type": "agent_log_line"},
            {},
        ):
            await handler(
                SimpleNamespace(
                    subject=f"flow-updates.{execution}",
                    data=json.dumps({**base, **changes}).encode(),
                )
            )
        if revoked:
            # A queued event must not authorize again after revocation, and
            # an idle receive must be cancelled without waiting sixty seconds.
            await handler(
                SimpleNamespace(
                    subject=f"flow-updates.{execution}", data=json.dumps(base).encode()
                )
            )
            await asyncio.Event().wait()
        raise WebSocketDisconnect()

    event_bus.nc.subscribe.side_effect = subscribe
    client.receive_text = receive
    with (
        patch.object(ws, "EventBus", return_value=event_bus),
        patch.object(ws, "run_db_async", reads),
        patch.object(
            ws, "delivery_scope", return_value=ws.EventScope(execution, flow_id)
        ),
        patch.object(ws.ExecutionRecipient, "delivery", decision),
    ):
        await ws.flow_lifecycle_websocket(client, flow_id)
        # A queued callback cannot outlive an ordinary client disconnect.
        assert handler is not None
        await handler(
            SimpleNamespace(
                subject=f"flow-updates.{execution}",
                data=json.dumps(
                    {
                        "execution_id": str(execution),
                        "flow_id": str(flow_id),
                        "account_id": str(account_id),
                        "type": "status_update",
                    }
                ).encode(),
            )
        )
    # Wrong scope and log frames never reauthorize or send.
    reads.assert_awaited_once()
    decision.assert_awaited_once()
    if revoked:
        client.send_text.assert_not_called()
        client.close.assert_awaited_once_with(code=1008)
    else:
        client.send_text.assert_awaited_once()
        encoded = client.send_text.call_args.args[0]
        assert len(encoded.encode()) <= MAX_LIFECYCLE_BYTES
        event = json.loads(encoded)
        assert event["seq"] == 2
        assert event["sequence_domain"] == "lifecycle"
        assert "private" not in encoded
        assert "line" not in event["payload"]


@pytest.mark.asyncio
async def test_flow_stream_unauthorized_never_subscribes() -> None:
    client, event_bus = socket(), bus()
    with (
        patch.object(ws, "EventBus", return_value=event_bus),
        patch.object(ws, "run_db_async", AsyncMock(return_value=False)),
    ):
        await ws.flow_lifecycle_websocket(client, uuid4())
    event_bus.connect.assert_not_called()
    client.close.assert_awaited_once_with(code=1008)


def test_lifecycle_projection_uses_filtered_domain_and_withholds_unknown_fields() -> (
    None
):
    assert lifecycle_event({"type": "tool_call", "lifecycle_seq": 1}) is None
    event = lifecycle_event(
        {
            "type": "status_update",
            "seq": 700,
            "lifecycle_seq": 2,
            "payload": {"status": "RUNNING", "result": "secret"},
        }
    )
    assert event == {
        "type": "status_update",
        "seq": 2,
        "sequence_domain": "lifecycle",
        "payload": {"status": "RUNNING"},
    }


@pytest.mark.asyncio
async def test_runner_and_gateway_publishers_preserve_shared_cursor() -> None:
    """Both API-side publishers stamp exactly once before encoding."""
    from preloop.api.endpoints.runners import _publish_flow_update
    from preloop.services.model_gateway_events import ModelGatewayEventEmitter

    nc = MagicMock(publish=AsyncMock())
    execution_id = str(uuid4())
    runner = {"type": "agent_log_line", "payload": {"line": "synthetic"}}
    gateway = {
        "execution_id": execution_id,
        "type": "model_gateway_call",
        "payload": {},
    }
    with (
        patch(
            "preloop.services.realtime_visibility.execution_scope",
            AsyncMock(return_value=(str(uuid4()), str(uuid4()))),
        ),
        patch(
            "preloop.sync.services.event_bus.get_nats_client",
            AsyncMock(return_value=nc),
        ),
        patch(
            "preloop.services.execution_realtime.stamp_execution_event_async",
            AsyncMock(side_effect=lambda e: {**e, "seq": 41}),
        ) as async_stamp,
        patch(
            "preloop.services.execution_realtime.stamp_execution_event",
            side_effect=lambda e: {**e, "seq": 42},
        ) as sync_stamp,
        patch("preloop.services.model_gateway_events.publish_realtime") as publish,
    ):
        await _publish_flow_update(execution_id, runner)
        ModelGatewayEventEmitter(MagicMock())._publish_to_nats(gateway)
    async_stamp.assert_awaited_once()
    sync_stamp.assert_called_once()
    assert json.loads(nc.publish.call_args.args[1])["seq"] == 41
    assert json.loads(publish.call_args.args[1])["seq"] == 42


def test_lifecycle_recovery_checks_permission_before_read() -> None:
    from fastapi import HTTPException

    with (
        patch.object(ws, "ensure_permission_in_oss", side_effect=HTTPException(403)),
        patch.object(ws.crud_realtime, "lifecycle_snapshot") as read,
    ):
        with pytest.raises(HTTPException) as error:
            ws.get_execution_lifecycle(
                uuid4(), socket().scope["state"]["user"], MagicMock()
            )
    assert error.value.status_code == 403
    read.assert_not_called()


@pytest.mark.asyncio
async def test_inventory_failure_withholds_output_and_requests_recovery() -> None:
    from preloop.services import execution_realtime

    event = {
        "type": "status_update",
        "execution_id": str(uuid4()),
        "seq": 999,
        "lifecycle_seq": 999,
        "payload": {"status": "STOPPED"},
    }
    with (
        patch.object(
            execution_realtime,
            "run_db_sync",
            side_effect=RuntimeError("db unavailable"),
        ),
        patch.object(
            execution_realtime,
            "run_db_async",
            AsyncMock(side_effect=RuntimeError("db unavailable")),
        ),
    ):
        for result in [
            execution_realtime.stamp_execution_event(event),
            await execution_realtime.stamp_execution_event_async(event),
        ]:
            assert "payload" not in result
            assert result["resync_required"] is True
            assert "seq" not in result and "lifecycle_seq" not in result
            projected = execution_realtime.lifecycle_event(result)
            assert projected["resync_required"] is True
            assert "seq" not in projected


@pytest.mark.asyncio
async def test_cursor_failure_preserves_already_masked_output() -> None:
    """Sequence storage failure does not discard safely normalized output."""
    from preloop.services import execution_realtime
    from preloop.utils.execution_credentials import CredentialMasker

    token = "synthetic-output-credential-123456789"
    event = {
        "type": "agent_log_line",
        "execution_id": str(uuid4()),
        "seq": 999,
        "payload": {"line": token},
    }
    db = MagicMock()
    with (
        patch.object(execution_realtime, "run_db_sync", side_effect=lambda fn: fn(db)),
        patch.object(
            execution_realtime, "run_db_async", AsyncMock(side_effect=lambda fn: fn(db))
        ),
        patch(
            "preloop.models.crud.execution_credentials.for_execution",
            return_value=CredentialMasker.from_values([token]),
        ),
        patch.object(
            execution_realtime.crud_realtime,
            "allocate_sequence",
            side_effect=RuntimeError("cursor unavailable"),
        ),
    ):
        for result in [
            execution_realtime.stamp_execution_event(event),
            await execution_realtime.stamp_execution_event_async(event),
        ]:
            assert result["payload"] == {"line": "[REDACTED]"}
            assert result["resync_required"] is True
            assert "seq" not in result


def test_lifecycle_recovery_runs_synchronously_and_preserves_domain() -> None:
    """FastAPI dispatches this session-owning handler on its worker threadpool."""
    import inspect

    assert not inspect.iscoroutinefunction(ws.get_execution_lifecycle)
    snapshot = {"seq": 19, "lifecycle_seq": 4, "sequence_domain": "execution"}
    with (
        patch.object(ws, "ensure_permission_in_oss"),
        patch.object(ws.crud_realtime, "lifecycle_snapshot", return_value=snapshot),
    ):
        result = ws.get_execution_lifecycle(
            uuid4(), socket().scope["state"]["user"], MagicMock(), "lifecycle"
        )
    assert result["seq"] == 4
    assert result["sequence_domain"] == "lifecycle"
