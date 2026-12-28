"""Log assignment and shutdown through the manager's NATS callbacks."""

import asyncio
import json
import threading
from collections.abc import Awaitable, Callable
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from nats.aio.msg import Msg
from sqlalchemy.exc import TimeoutError as PoolTimeout

from preloop.services import websocket_manager as logs

pytestmark = pytest.mark.asyncio


class Subscriptions:
    """Capture the real callbacks and observe withdrawal of the queue group."""

    def __init__(self) -> None:
        self.ready = asyncio.Event()
        self.stopped = asyncio.Event()
        self.callbacks: dict[str, Callable[[Msg], Awaitable[None]]] = {}
        self.is_connected = True

    async def subscribe(
        self, subject: str, *, queue: str, cb: Callable[[Msg], Awaitable[None]]
    ) -> AsyncMock:
        subscription = AsyncMock()
        if subject == "flow-updates.*":
            assert queue not in self.callbacks
            self.callbacks[queue] = cb
            if queue == "log-persisters":
                subscription.unsubscribe.side_effect = self.stopped.set
            if self.callbacks.keys() == {"", "log-persisters"}:
                self.ready.set()
        return subscription

    def message(self, **fields: object) -> Msg:
        data = {
            "account_id": "account",
            "execution_id": "execution",
            "type": "agent_log_line",
            **fields,
        }
        return Msg(
            AsyncMock(),
            subject="flow-updates.execution",
            data=json.dumps(data).encode(),
        )


@pytest.fixture
def subscriptions(monkeypatch: pytest.MonkeyPatch) -> Subscriptions:
    # Each test owns its queue, including the case that leaves a pending log.
    monkeypatch.setattr(logs, "_log_queues", {})
    monkeypatch.setattr(logs, "_log_batches", {})
    bus = Subscriptions()
    monkeypatch.setattr(
        logs, "get_task_publisher", AsyncMock(return_value=SimpleNamespace(nc=bus))
    )
    monkeypatch.setattr(logs, "LOG_BATCH_MAX_SIZE", 1)
    return bus


async def test_stalled_socket_allows_one_write_per_assigned_unstored_log(
    subscriptions: Subscriptions, monkeypatch: pytest.MonkeyPatch
) -> None:
    manager = logs.WebSocketManager()
    socket = AsyncMock()
    key = await manager.connect_with_account(socket, "account")
    entered, finished = asyncio.Event(), asyncio.Event()

    async def stall(message: str) -> None:
        entered.set()
        try:
            await asyncio.Event().wait()
        finally:
            finished.set()

    socket.send_text.side_effect = stall
    monkeypatch.setattr(
        logs, "delivery_scope", AsyncMock(return_value=logs.EventScope())
    )
    written: list[tuple[str, dict]] = []
    monkeypatch.setattr(logs, "_sync_batch_insert_logs", written.extend)
    consumer = asyncio.create_task(logs.nats_consumer(manager))
    try:
        async with asyncio.timeout(3):
            await subscriptions.ready.wait()
            log_id = str(uuid4())
            message = subscriptions.message(log_id=log_id)
            await subscriptions.callbacks[""](message)
            await entered.wait()
            await logs.get_log_queue().join()
            assert not written
            persist = subscriptions.callbacks["log-persisters"]
            await persist(message)
            await persist(subscriptions.message(persisted=True))
            await logs.get_log_queue().join()
            assert written == [
                ("execution", {**json.loads(message.data), "_persistence_id": log_id})
            ]
            assert not finished.is_set()
    finally:
        manager.disconnect(key)
        consumer.cancel()
        await asyncio.gather(consumer, return_exceptions=True)


@pytest.mark.parametrize("timeout", [False, True])
async def test_shutdown_with_queued_and_in_flight_logs(
    subscriptions: Subscriptions,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    timeout: bool,
) -> None:
    loop = asyncio.get_running_loop()
    started = asyncio.Event()
    release = threading.Event()
    written: list[str] = []

    def insert(batch: list[tuple[str, dict]]) -> bool:
        loop.call_soon_threadsafe(started.set)
        assert release.wait(5)
        written.extend(data["message"] for _, data in batch)
        return True

    monkeypatch.setattr(logs, "_sync_batch_insert_logs", insert)
    if timeout:
        monkeypatch.setattr(logs, "LOG_SHUTDOWN_DRAIN_SECONDS", 0)
    consumer = asyncio.create_task(logs.nats_consumer(logs.WebSocketManager()))
    try:
        async with asyncio.timeout(3):
            await subscriptions.ready.wait()
            persist = subscriptions.callbacks["log-persisters"]
            await persist(subscriptions.message(message="active"))
            await started.wait()
            await persist(subscriptions.message(message="queued"))
            consumer.cancel()
            await subscriptions.stopped.wait()
            if timeout:
                while "Log shutdown drain timed out" not in caplog.text:
                    await asyncio.sleep(0)
                assert "1 queued and 1 in-flight" in caplog.text
            assert not consumer.done()
            release.set()
            with pytest.raises(asyncio.CancelledError):
                await consumer
            if timeout:
                assert written == ["active"]
                assert logs.get_log_queue().qsize() == 1
            else:
                await logs.get_log_queue().join()
                assert written == ["active", "queued"]
    finally:
        release.set()
        consumer.cancel()
        await asyncio.gather(consumer, return_exceptions=True)


async def test_cancelled_write_reports_timeout_once_and_retains_batch(
    subscriptions: Subscriptions,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A handled DB timeout must not be reported again by the event loop."""
    loop = asyncio.get_running_loop()
    started = asyncio.Event()
    release = threading.Event()
    attempts: list[list[tuple[str, dict]]] = []

    def insert(batch: list[tuple[str, dict]]) -> bool:
        attempts.append(batch)
        if len(attempts) == 1:
            loop.call_soon_threadsafe(started.set)
            assert release.wait(5)
            raise PoolTimeout("controlled checkout failure")
        return True

    monkeypatch.setattr(logs, "_sync_batch_insert_logs", insert)
    queue = logs.get_log_queue()
    await logs.persist_execution_log("execution", {"message": "waiting"})
    worker = asyncio.create_task(logs._log_writer_worker())
    try:
        async with asyncio.timeout(3):
            await started.wait()
            for _ in range(2):
                worker.cancel()
                await asyncio.sleep(0)
                assert not worker.done()
            release.set()
            with pytest.raises(asyncio.CancelledError):
                await worker
            worker = asyncio.create_task(logs._log_writer_worker())
            await queue.join()
        assert len(attempts) == 2
        assert attempts[0] is attempts[1]
        assert caplog.text.count("Shutdown interrupted persistence") == 1
        assert not any(
            r.name == "asyncio" and "shielded future" in r.getMessage()
            for r in caplog.records
        )
    finally:
        release.set()
        worker.cancel()
        await asyncio.gather(worker, return_exceptions=True)
