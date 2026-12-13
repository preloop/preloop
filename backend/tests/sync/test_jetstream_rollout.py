"""Run two generations of flow consumers against a disposable JetStream."""

import asyncio
import json
import os
from pathlib import Path
import shutil
from typing import Any

import pytest

from preloop.sync.services import nats_worker


def _broker_binary() -> str:
    binary = os.getenv("NATS_SERVER_BINARY") or shutil.which("nats-server")
    if (
        not binary
        and os.getenv("GITHUB_ACTIONS") == "true"
        and os.getenv("GITHUB_JOB") in {"backend-fast", "test-backend"}
    ):
        pytest.fail("The backend shard must provision nats-server")
    if not binary:
        pytest.skip("local nats-server required")
    return binary


@pytest.mark.parametrize(
    "job", ["backend-fast", "test-backend", "capacity-backend", "backend"]
)
def test_missing_broker_policy(monkeypatch: pytest.MonkeyPatch, job: str) -> None:
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("GITHUB_JOB", job)
    monkeypatch.setenv("PRELOOP_CI_SHARD", "1")
    monkeypatch.delenv("NATS_SERVER_BINARY", raising=False)
    monkeypatch.setattr(shutil, "which", lambda _: None)
    with pytest.raises(
        pytest.fail.Exception
        if job in {"backend-fast", "test-backend"}
        else pytest.skip.Exception
    ):
        _broker_binary()


@pytest.mark.asyncio
async def test_live_pool_rollover(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, unused_tcp_port: int
) -> None:
    """An old worker holds its agent, the new one can claim fresh work."""
    binary = _broker_binary()
    broker = await asyncio.create_subprocess_exec(
        binary,
        "-a",
        "127.0.0.1",
        "-p",
        str(unused_tcp_port),
        "-js",
        "-sd",
        str(tmp_path),
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
    )
    url = f"nats://127.0.0.1:{unused_tcp_port}"
    monkeypatch.setenv("FLOW_EXECUTION_DRAIN_SECONDS", "15")
    monkeypatch.setattr(
        "preloop.services.flow_execution_dispatcher.flow_execution_worker_enabled",
        lambda: False,
    )
    monkeypatch.setattr(
        "preloop.services.reviewed_model_price_refresh.start_reviewed_price_refresh",
        lambda: None,
    )
    monkeypatch.setattr(
        "preloop.services.model_price_catalog.start_price_map_refresh", lambda: None
    )
    entered, finish, fresh = asyncio.Event(), asyncio.Event(), asyncio.Event()
    calls: list[str] = []

    async def execute(name: str, **callbacks: Any) -> None:
        await callbacks["_ack"]()
        calls.append(name)
        if name == "original":
            entered.set()
            await finish.wait()
        else:
            fresh.set()
        calls.append(name + "-posted")

    monkeypatch.setattr(nats_worker.tasks, "execute_flow", execute)
    workers = []
    listeners = []

    async def start(index: int) -> nats_worker.PreloopSyncNatsWorker:
        marker = tmp_path / "markers" / f"ready-{index}"
        monkeypatch.setenv("FLOW_WORKER_READY_FILE", str(marker))
        worker = nats_worker.PreloopSyncNatsWorker(
            url, "fixture", tasks_allowlist=["execute_flow", "resume_flow_execution"]
        )
        workers.append(worker)
        listener = asyncio.create_task(worker.start_listening())
        listeners.append(listener)
        while not marker.exists():
            if listener.done():
                await listener
                pytest.fail("worker finished before becoming ready")
            await asyncio.sleep(0.01)
        return worker

    async def submit(worker: nats_worker.PreloopSyncNatsWorker, name: str) -> None:
        await worker.js.publish(
            "preloop.sync.tasks.execute_flow",
            json.dumps({"function": "execute_flow", "args": [name]}).encode(),
        )

    try:
        async with asyncio.timeout(12):
            old = await start(1)
            await submit(old, "original")
            await entered.wait()
            new = await start(2)
            draining = asyncio.create_task(old.begin_drain())
            while (tmp_path / "markers" / "ready-1").exists():
                await asyncio.sleep(0.01)
            await submit(new, "new")
            await fresh.wait()
            assert old._inflight and not draining.done()
            finish.set()
            await draining
            assert calls == ["original", "new", "new-posted", "original-posted"]
    finally:
        finish.set()
        for worker in workers:
            await worker.stop()
        await asyncio.gather(*listeners, return_exceptions=True)
        if broker.returncode is None:
            broker.terminate()
        await broker.wait()
