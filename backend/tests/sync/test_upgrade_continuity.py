"""Exercise the pull loop and shutdown with consecutive worker generations."""

import asyncio
from unittest.mock import AsyncMock

import pytest

from preloop.sync.services.nats_worker import PreloopSyncNatsWorker


def pool(limit: int) -> PreloopSyncNatsWorker:
    return PreloopSyncNatsWorker(
        "nats://example.invalid:4222",
        "flow",
        tasks_allowlist=["execute_flow", "resume_flow_execution"],
        max_inflight=limit,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("limit", [1, 3])
async def test_two_upgrades_preserve_active_handlers(
    monkeypatch: pytest.MonkeyPatch, limit: int
) -> None:
    monkeypatch.setenv("FLOW_EXECUTION_DRAIN_SECONDS", "30")
    monkeypatch.setattr(
        "preloop.services.flow_execution_dispatcher.flow_execution_worker_enabled",
        lambda: False,
    )
    gates = [asyncio.Event() for _ in range(3)]
    started = [asyncio.Event() for _ in gates]
    completed: list[int] = []

    async def monitor(index: int) -> None:
        started[index].set()
        await gates[index].wait()
        completed.append(index)

    drains = []
    for index in range(3):
        worker = pool(limit)
        queue: asyncio.Queue[int] = asyncio.Queue()
        queue.put_nowait(index)

        async def fetch(
            *, batch: int, timeout: int, items: asyncio.Queue[int] = queue
        ) -> list[int]:
            return [await items.get()]

        sub = AsyncMock()
        sub.fetch = fetch
        worker._pull_tasks.append(
            asyncio.create_task(worker._process_pull_messages(sub, monitor))
        )
        await asyncio.wait_for(started[index].wait(), 1)
        drains.append(asyncio.create_task(worker.begin_drain()))
        await asyncio.sleep(0)
        assert not worker._accepting
    for gate in reversed(gates):
        gate.set()
    await asyncio.wait_for(asyncio.gather(*drains), 2)
    assert sorted(completed) == [0, 1, 2]


@pytest.mark.asyncio
async def test_expired_drain_hands_off(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FLOW_EXECUTION_DRAIN_SECONDS", "0")
    monkeypatch.setattr(
        "preloop.services.flow_execution_dispatcher.flow_execution_worker_enabled",
        lambda: True,
    )
    evacuate = AsyncMock(return_value=1)
    monkeypatch.setattr(
        "preloop.services.flow_execution_runner.evacuate_owned_claims", evacuate
    )
    worker = pool(1)
    handler = asyncio.create_task(asyncio.sleep(60))
    worker._inflight.add(handler)
    await worker.begin_drain()
    await worker.begin_drain()
    assert handler.cancelled()
    evacuate.assert_awaited_once()


@pytest.mark.asyncio
async def test_prefetch_returned_while_active_flow_drains(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("FLOW_EXECUTION_DRAIN_SECONDS", "30")
    monkeypatch.setattr(
        "preloop.services.flow_execution_dispatcher.flow_execution_worker_enabled",
        lambda: False,
    )
    worker = pool(2)
    worker._run_slots = asyncio.Semaphore(0)
    active = asyncio.Event()
    monitor = asyncio.create_task(active.wait())
    worker._inflight.add(monitor)
    sub = AsyncMock()
    msg = AsyncMock()
    sub.fetch.return_value = [msg]
    handler = AsyncMock()
    task = asyncio.create_task(worker._process_pull_messages(sub, handler))
    worker._pull_tasks.append(task)
    await asyncio.sleep(0)
    drain = asyncio.create_task(worker.begin_drain())
    await asyncio.wait_for(task, 1)
    msg.nak.assert_awaited_once()
    handler.assert_not_called()
    assert not monitor.done()
    active.set()
    await asyncio.wait_for(drain, 1)


def test_drain_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FLOW_EXECUTION_DRAIN_SECONDS", "")
    assert pool(1)._drain_seconds == 0
    for value in ("invalid", "-1"):
        monkeypatch.setenv("FLOW_EXECUTION_DRAIN_SECONDS", value)
        with pytest.raises(ValueError, match="FLOW_EXECUTION_DRAIN_SECONDS"):
            pool(1)


@pytest.mark.asyncio
@pytest.mark.parametrize("limit", [1, 3])
async def test_polling_handler_hands_off_without_waiting_for_deadline(
    monkeypatch: pytest.MonkeyPatch, limit: int
) -> None:
    from preloop.services.flow_handoff import (
        MonitorHandoff,
        wait_for_poll,
        worker_retiring,
    )

    monkeypatch.setenv("FLOW_EXECUTION_DRAIN_SECONDS", "180")
    monkeypatch.setattr(
        "preloop.services.flow_execution_dispatcher.flow_execution_worker_enabled",
        lambda: False,
    )
    worker = pool(limit)
    entered = asyncio.Event()
    transferred = []
    queue: asyncio.Queue[str] = asyncio.Queue()
    queue.put_nowait("job")

    async def fetch(*, batch: int, timeout: int) -> list[str]:
        return [await queue.get()]

    async def handler(ref: str) -> None:
        entered.set()
        try:
            await wait_for_poll(600, ref)
        except MonitorHandoff as handoff:
            transferred.append(handoff.reference)
            raise

    sub = AsyncMock()
    sub.fetch = fetch
    worker._pull_tasks.append(
        asyncio.create_task(worker._process_pull_messages(sub, handler))
    )
    await asyncio.wait_for(entered.wait(), 1)
    await asyncio.wait_for(worker.begin_drain(), 2)
    assert transferred == ["job"]
    assert worker_retiring.get() is None
