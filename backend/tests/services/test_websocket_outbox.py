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
