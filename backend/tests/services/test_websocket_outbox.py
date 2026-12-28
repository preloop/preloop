"""Realtime fanout must isolate slow sockets without bypassing visibility."""

import asyncio
import json
from unittest.mock import AsyncMock

import pytest

from preloop.services import websocket_manager as ws

pytestmark = pytest.mark.asyncio


async def test_slow_peer_does_not_block_ordered_delivery(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = ws.WebSocketManager()
    slow, fast = AsyncMock(), AsyncMock()
    slow_id = await manager.connect_with_account(slow, "a")
    await manager.connect_with_account(fast, "a")
    blocked = asyncio.Event()
    entered = asyncio.Event()
    delivered: asyncio.Queue[int] = asyncio.Queue()

    async def stall(message: str) -> None:
        entered.set()
        await blocked.wait()

    async def record(message: str) -> None:
        delivered.put_nowait(json.loads(message)["index"])

    slow.send_text.side_effect = stall
    fast.send_text.side_effect = record
    monkeypatch.setattr(ws, "OUTBOX_MAX_MESSAGES", 2)
    async with asyncio.timeout(2):
        for index in range(3):
            await manager.broadcast_json({"index": index}, "a", wait_for_delivery=False)
            assert await delivered.get() == index
            await entered.wait()
        assert slow_id not in manager.active_connections
        await asyncio.gather(*manager._closing_tasks)
    slow.close.assert_awaited_once_with(code=1013)
    fast.close.assert_not_awaited()
    assert slow.send_text.await_count == 1


@pytest.mark.parametrize("reason", ["timeout", "overflow"])
async def test_delivery_limits_release_waiters(
    reason: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    manager = ws.WebSocketManager()
    socket = AsyncMock()
    key = await manager.connect_with_account(socket, "a")

    async def hang(message: str) -> None:
        await asyncio.Event().wait()

    socket.send_text.side_effect = hang
    if reason == "overflow":
        monkeypatch.setattr(ws, "OUTBOX_MAX_BYTES", 10)
    else:
        monkeypatch.setattr(ws, "DELIVERY_TIMEOUT_SECONDS", 0.01)
    async with asyncio.timeout(2):
        await manager.broadcast_json({"value": "large"}, "a")
        await asyncio.gather(*manager._closing_tasks)
    assert socket.send_text.await_count == int(reason == "timeout")
    socket.close.assert_awaited_once_with(code=1013)
    assert key not in manager._outboxes
    assert key not in manager.active_connections


async def test_queued_delivery_rechecks_account_and_preserves_order() -> None:
    manager = ws.WebSocketManager()
    socket = AsyncMock()
    key = await manager.connect_with_account(socket, "a")
    release = asyncio.Event()
    entered = asyncio.Event()

    async def stall(message: str) -> None:
        entered.set()
        await release.wait()

    socket.send_text.side_effect = stall
    async with asyncio.timeout(2):
        await manager.broadcast_json({"index": 1}, "a", wait_for_delivery=False)
        await entered.wait()
        await manager.broadcast_json({"index": 2}, "a", wait_for_delivery=False)
        manager.connection_accounts[key] = "b"
        release.set()
        await manager.broadcast_json({"index": 3}, "b")
    assert [
        json.loads(call.args[0])["index"] for call in socket.send_text.await_args_list
    ] == [1, 3]
    assert not manager._outboxes


async def test_disconnect_cancels_writer_and_discards_backlog() -> None:
    manager = ws.WebSocketManager()
    socket = AsyncMock()
    key = await manager.connect_with_account(socket, "a")
    entered = asyncio.Event()
    cancelled = asyncio.Event()

    async def hang(message: str) -> None:
        entered.set()
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()

    socket.send_text.side_effect = hang
    async with asyncio.timeout(2):
        await manager.broadcast_json({"index": 1}, "a", wait_for_delivery=False)
        await entered.wait()
        await manager.broadcast_json({"index": 2}, "a", wait_for_delivery=False)
        manager.disconnect(key)
        await cancelled.wait()
    socket.send_text.assert_awaited_once()
    assert not manager._outboxes


@pytest.mark.parametrize("limit", ["frames", "bytes"])
async def test_exact_capacity_includes_active_frame(limit: str) -> None:
    manager = ws.WebSocketManager()
    socket = AsyncMock()
    key = await manager.connect_with_account(socket, "a")
    started = asyncio.Event()

    async def hold(message: str) -> None:
        started.set()
        await asyncio.Event().wait()

    socket.send_text.side_effect = hold
    first = {"value": ""}
    count = 128
    if limit == "bytes":
        # Leave exactly enough room for one more encoded {}.
        first["value"] = "x" * (4 * 1024 * 1024 - len(json.dumps(first)) - 2)
        count = 2
    async with asyncio.timeout(2):
        await manager.broadcast_json(first, "a", wait_for_delivery=False)
        # Even with buffered input, the callback yields to the writer.
        assert started.is_set()
        for _ in range(count - 1):
            await manager.broadcast_json({}, "a", wait_for_delivery=False)
        assert key in manager.active_connections
        socket.send_text.assert_awaited_once()
        await manager.broadcast_json({}, "a", wait_for_delivery=False)
        assert key not in manager.active_connections
        await asyncio.gather(*manager._closing_tasks)
    socket.close.assert_awaited_once_with(code=1013)


async def test_direct_delivery_waits_for_each_recipient() -> None:
    manager = ws.WebSocketManager()
    first, second = AsyncMock(), AsyncMock()
    await manager.connect_with_account(first, "a")
    await manager.connect_with_account(second, "a")
    entered, release = asyncio.Event(), asyncio.Event()

    async def hold(message: str) -> None:
        entered.set()
        await release.wait()

    first.send_text.side_effect = hold
    async with asyncio.timeout(2):
        broadcast = asyncio.create_task(manager.broadcast_json({}, "a"))
        await entered.wait()
        second.send_text.assert_not_awaited()
        assert not broadcast.done()
        release.set()
        await broadcast
    second.send_text.assert_awaited_once_with("{}")


async def test_disconnect_before_writer_starts_releases_direct_caller(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = ws.WebSocketManager()
    socket = AsyncMock()
    key = await manager.connect_with_account(socket, "a")

    async def scope(data: dict, account_id: str) -> ws.EventScope:
        # Run after admission but ahead of the first scheduled delivery.
        asyncio.get_running_loop().call_soon(manager.disconnect, key)
        return ws.EventScope()

    monkeypatch.setattr(ws, "delivery_scope", scope)
    async with asyncio.timeout(2):
        await manager.broadcast_json({}, "a")
    socket.send_text.assert_not_awaited()
    socket.close.assert_not_awaited()
    assert key not in manager.active_connections


@pytest.mark.parametrize("changed", ["account", "topic", "stream", "recipient"])
async def test_delivery_rechecks_routing_after_authorization(
    changed: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    manager = ws.WebSocketManager()
    socket = AsyncMock()
    key = await manager.connect_with_account(socket, "a")
    manager.session_streams[key] = ws.SessionStreamFilter("session")
    reader = AsyncMock(account_id="a")
    manager.execution_recipients[key] = reader
    entered, release = asyncio.Event(), asyncio.Event()

    async def authorize(*args: object, **kwargs: object) -> ws.Delivery:
        entered.set()
        await release.wait()
        return ws.Delivery.FULL

    reader.delivery.side_effect = authorize
    monkeypatch.setattr(ws, "delivery_scope", AsyncMock(return_value=ws.EventScope()))
    data = {"topic": "activity", "runtime_session_id": "session"}
    async with asyncio.timeout(2):
        broadcast = asyncio.create_task(manager.broadcast_json(data, "a"))
        await entered.wait()
        if changed == "account":
            manager.connection_accounts[key] = "b"
        elif changed == "topic":
            manager.subscribe(key, "approvals")
        elif changed == "stream":
            manager.session_streams[key] = ws.SessionStreamFilter("session")
        else:
            manager.execution_recipients[key] = AsyncMock(account_id="a")
        release.set()
        await broadcast
    socket.send_text.assert_not_awaited()


async def test_retiring_writer_cannot_remove_replacement_during_reauthentication(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = ws.WebSocketManager()
    socket = AsyncMock()
    key = await manager.connect_with_account(socket, "a")
    reader = AsyncMock(account_id="a")
    manager.execution_recipients[key] = reader
    started, cancelled, registered = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def hold(message: str) -> None:
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()

    async def replace(*args: object, **kwargs: object) -> ws.Delivery:
        manager.disconnect(key)
        # Reuse the key to expose stale cleanup that acts on a replacement.
        manager.active_connections[key] = socket
        manager.connection_accounts[key] = "b"
        await manager.broadcast_json({}, "b", wait_for_delivery=False)
        await registered.wait()
        return ws.Delivery.FULL

    socket.send_text.side_effect = hold
    reader.delivery.side_effect = replace
    monkeypatch.setattr(
        ws,
        "delivery_scope",
        AsyncMock(side_effect=[ws.EventScope(account_notice=True), ws.EventScope()]),
    )
    async with asyncio.timeout(2):
        broadcast = asyncio.create_task(manager.broadcast_json({}, "a"))
        await started.wait()
        assert not broadcast.done()
        registered.set()
        await broadcast
        assert not cancelled.is_set()
        manager.disconnect(key)
        await cancelled.wait()
    socket.send_text.assert_awaited_once_with("{}")
    socket.close.assert_not_awaited()


async def test_delivery_deadline_includes_authorization(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = ws.WebSocketManager()
    socket = AsyncMock()
    key = await manager.connect_with_account(socket, "a")
    reader = AsyncMock(account_id="a")
    manager.execution_recipients[key] = reader

    async def stalled_check(*args: object, **kwargs: object) -> ws.Delivery:
        await asyncio.Event().wait()
        return ws.Delivery.FULL

    reader.delivery.side_effect = stalled_check
    monkeypatch.setattr(
        ws, "delivery_scope", AsyncMock(return_value=ws.EventScope(account_notice=True))
    )
    assert ws.DELIVERY_TIMEOUT_SECONDS == 10
    monkeypatch.setattr(ws, "DELIVERY_TIMEOUT_SECONDS", 0)
    async with asyncio.timeout(2):
        await manager.broadcast_json({}, "a")
        await asyncio.gather(*manager._closing_tasks)
    reader.delivery.assert_awaited_once()
    socket.send_text.assert_not_awaited()
    socket.close.assert_awaited_once_with(code=1013)
