"""Runner log storage and account delivery with in-memory transports."""

import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest

from preloop.api.endpoints import runners
from preloop.services import websocket_manager as sockets
from preloop.utils.execution_credentials import CredentialMasker


@pytest.mark.asyncio
async def test_runner_batch_reaches_only_its_account() -> None:
    """Bind the whole batch before dispatch and preserve masking and replay ids."""
    account, flow, execution = uuid4(), uuid4(), uuid4()
    db = MagicMock()
    db.execute.return_value.one_or_none.return_value = (account, flow)
    bus = SimpleNamespace(publish=AsyncMock())
    manager = sockets.WebSocketManager()
    local, other, anonymous = AsyncMock(), AsyncMock(), AsyncMock()
    key = await manager.connect_with_account(local, str(account))
    manager.execution_recipients[key] = MagicMock(
        account_id=account, delivery=AsyncMock(return_value=sockets.Delivery.FULL)
    )
    await manager.connect_with_account(other, str(uuid4()))
    await manager.connect(anonymous)
    with (
        patch("preloop.services.db_executor.get_db_session", lambda: iter([db])),
        patch("preloop.sync.services.event_bus.get_nats_client", return_value=bus),
        patch(
            "preloop.models.crud.execution_credentials.for_execution",
            return_value=CredentialMasker.from_values(["synthetic-value"]),
        ),
        patch(
            "preloop.services.execution_realtime.crud_realtime.allocate_sequence",
            return_value=(1, 0),
        ),
        patch.object(runners.crud_flow_execution_log, "append_logs") as append,
    ):
        await runners.persist_runner_logs(
            db, execution, ["synthetic-value", "second"], str(uuid4())
        )
        stored = append.call_args.args[1]
        assert len(stored) == bus.publish.await_count == 2
        for (_, entry), call in zip(stored, bus.publish.await_args_list, strict=True):
            subject, encoded = call.args
            event = json.loads(encoded)
            assert subject == f"flow-updates.{execution}"
            assert event["account_id"] == str(account)
            assert event["flow_id"] == str(flow)
            assert event["execution_id"] == str(execution)
            assert event["log_id"] == entry["_persistence_id"]
            assert event["payload"] == entry["payload"]
            assert "synthetic-value" not in repr(entry)
            assert not await sockets.persist_flow_update(event)
            await manager.broadcast_json(event, account_id=str(account))
    assert local.send_text.await_count == 2
    other.send_text.assert_not_awaited()
    anonymous.send_text.assert_not_awaited()


@pytest.mark.asyncio
async def test_runner_scope_failure_preserves_storage() -> None:
    """A missing or private execution has no live account audience."""
    db = MagicMock()
    db.execute.return_value.one_or_none.return_value = None
    with (
        patch("preloop.services.db_executor.get_db_session", lambda: iter([db])),
        patch.object(runners.crud_flow_execution_log, "append_logs") as append,
        patch.object(runners, "_publish_flow_update") as publish,
    ):
        await runners.persist_runner_logs(db, uuid4(), ["example"], None)
    append.assert_called_once()
    publish.assert_not_awaited()


@pytest.mark.asyncio
async def test_runner_relay_denies_missing_or_conflicting_scope() -> None:
    """Neither an unscoped legacy frame nor a forged account may fan out."""
    account, flow, execution, other = (uuid4() for _ in range(4))
    db = MagicMock()
    db.execute.return_value.one_or_none.return_value = (account, flow)
    manager = sockets.WebSocketManager()
    local, peer = AsyncMock(), AsyncMock()
    key = await manager.connect_with_account(local, str(account))
    manager.execution_recipients[key] = MagicMock(
        account_id=account, delivery=AsyncMock(return_value=sockets.Delivery.FULL)
    )
    await manager.connect_with_account(peer, str(other))
    frame = {
        "type": "agent_log_line",
        "execution_id": str(execution),
        "flow_id": str(flow),
        "account_id": str(account),
        "payload": {"line": "example"},
    }
    with patch("preloop.services.db_executor.get_db_session", lambda: iter([db])):
        for changes in (
            {"account_id": None},
            {"account_id": str(other)},
            {"execution_id": None},
            {"flow_id": str(uuid4())},
            {"flow_id": None},
        ):
            event: dict[str, Any] = {**frame, **changes}
            await manager.broadcast_json(event, account_id=event["account_id"])
        await manager.broadcast_json(frame, account_id=str(other))
        db.execute.side_effect = RuntimeError("unavailable")
        await manager.broadcast_json(frame, account_id=str(account))
    local.send_text.assert_not_awaited()
    peer.send_text.assert_not_awaited()


@pytest.mark.asyncio
async def test_bound_socket_checks_the_authorized_snapshot() -> None:
    """A subject match alone cannot authorize an unscoped or misrouted log."""
    from fastapi import WebSocketDisconnect

    from preloop.api.endpoints import websockets
    from tests.endpoints.test_execution_lifecycle import bus, socket

    client, transport = socket(), bus()
    account = client.scope["state"]["user"].account_id
    execution, flow = uuid4(), uuid4()
    snapshot = {"type": "snapshot", "seq": 0, "flow_id": str(flow)}
    event = {
        "type": "agent_log_line",
        "account_id": str(account),
        "flow_id": str(flow),
        "execution_id": str(execution),
        "payload": {"line": "example"},
    }

    async def deliver() -> None:
        """Exercise the subscribed callback after the snapshot."""
        send = transport.nc.subscribe.await_args.kwargs["cb"]
        for changes in (
            {"account_id": None},
            {"account_id": str(uuid4())},
            {"flow_id": str(uuid4())},
            {"execution_id": str(uuid4())},
            {},
        ):
            await send(
                SimpleNamespace(
                    subject=f"flow-updates.{execution}",
                    data=json.dumps({**event, **changes}).encode(),
                )
            )
        raise WebSocketDisconnect()

    client.receive_json = deliver
    with (
        patch.object(websockets, "EventBus", return_value=transport),
        patch.object(websockets, "run_db_async", side_effect=[account, snapshot]),
        patch.object(
            websockets.ExecutionRecipient,
            "delivery",
            return_value=sockets.Delivery.FULL,
        ),
        patch.object(
            websockets,
            "delivery_scope",
            return_value=websockets.EventScope(execution, flow),
        ),
    ):
        await websockets.flow_execution_websocket(client, execution)
    sent = [call.args[0] for call in client.send_json.await_args_list]
    assert sent[1:] == [snapshot, event]
