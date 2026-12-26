"""Broker protocol and opt-in real Linux container tests."""

import asyncio
import os
from unittest.mock import AsyncMock

import pytest

from preloop.services import mcp_code_worker as worker

docker = pytest.mark.skipif(
    os.environ.get("PRELOOP_TEST_MCP_WORKER") != "1",
    reason="Requires local Docker and the pinned image",
)


@pytest.mark.parametrize(
    "line",
    [
        b"broken",
        b"[]",
        b'{"handle":"h","type":"done","v":true,"value":null}',
        b'{"handle":"old","type":"call","v":1,"id":"a","args":{}}',
        b'{"handle":"h","type":"done","v":1,"value":NaN}',
        b'{"handle":"h","type":"done","v":1,"value":0,"extra":false}',
        b'{"handle":"h","type":"call","v":1,"id":"a","args":[]}',
    ],
)
def test_bad_message(line: bytes) -> None:
    with pytest.raises(worker.CodeWorkerError):
        worker._decode(line, "h")


@pytest.mark.asyncio
async def test_admission(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(worker, "worker_available", lambda: False)
    with pytest.raises(worker.CodeWorkerError, match="invalid_source"):
        await worker.run_code("é" * 8193, AsyncMock(), tenant="a")
    with pytest.raises(worker.CodeWorkerError, match="worker_unavailable"):
        await worker.run_code("async()=>1", AsyncMock(), tenant="a")
    monkeypatch.setitem(worker._ACTIVE, "a", 2)
    with pytest.raises(worker.CodeWorkerError, match="worker_busy"):
        await worker.run_code("async()=>1", AsyncMock(), tenant="a")


@pytest.mark.asyncio
async def test_dead_worker(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(worker, "worker_available", lambda: True)
    process = AsyncMock(returncode=1)
    process.stdin.write = lambda data: None
    process.stdout.readline.return_value = b""
    process.wait.return_value = 1
    monkeypatch.setattr(
        asyncio, "create_subprocess_exec", AsyncMock(return_value=process)
    )
    with pytest.raises(worker.CodeWorkerError, match="worker_failed"):
        await worker.run_code("async()=>1", AsyncMock(), tenant="a")
    assert not worker._ACTIVE["a"]


@docker
@pytest.mark.asyncio
async def test_calls_and_isolation() -> None:
    broker = AsyncMock(side_effect=[{"items": [1, 2]}, {"count": 2}])
    source = """async tools => {
      globalThis.marker = true;
      const data = await tools.call('list', {});
      return (await tools.call('count', data)).count;
    }"""
    assert await worker.run_code(source, broker, tenant="a") == 2
    broker.assert_awaited_with("count", {"items": [1, 2]})
    check = """async () => {
      const names = ['marker','process','require','fetch','WebSocket','Worker','Buffer','WebAssembly'];
      return names.filter(key => typeof globalThis[key] !== 'undefined');
    }"""
    assert await worker.run_code(check, broker, tenant="b") == []


@docker
@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("source", "code"),
    [
        # PID 1 may survive SIGXCPU until the hard CPU limit (SIGKILL).
        ("async()=>{while(true){}}", "worker_timeout|worker_failed"),
        (
            "async()=>{let a=[];while(true)a.push(new Array(100000).fill(1))}",
            "worker_failed",
        ),
        ("async()=> 'x'.repeat(65536)", "result_limit"),
        ("async t=>{for(let i=0;i<17;i++)await t.call('list',{})}", "call_limit"),
        ("async()=>{throw new Error('private')}", "script_error"),
    ],
)
async def test_limits(source: str, code: str) -> None:
    broker = AsyncMock(return_value={})
    with pytest.raises(worker.CodeWorkerError, match=code):
        await worker.run_code(source, broker, tenant="a")
    assert broker.await_count == (16 if code == "call_limit" else 0)


@docker
@pytest.mark.asyncio
async def test_cancel(monkeypatch: pytest.MonkeyPatch) -> None:
    entered = asyncio.Event()

    async def wait(tool: str, args: dict) -> None:
        entered.set()
        await asyncio.Event().wait()

    removed = []
    remove = worker._remove

    def track(name: str) -> None:
        remove(name)
        removed.append(name)

    monkeypatch.setattr(worker, "_remove", track)
    task = asyncio.create_task(
        worker.run_code("async t=>t.call('wait',{})", wait, tenant="a")
    )
    try:
        await asyncio.wait_for(entered.wait(), timeout=10)
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert len(removed) == 1 and not worker._ACTIVE["a"]


@pytest.mark.asyncio
async def test_wall_deadline(monkeypatch: pytest.MonkeyPatch) -> None:
    async def stalled(source: str, call: object) -> None:
        await asyncio.Event().wait()

    monkeypatch.setattr(worker, "worker_available", lambda: True)
    monkeypatch.setattr(worker, "_WALL_SECONDS", 0.01)
    monkeypatch.setattr(worker, "_run", stalled)
    with pytest.raises(worker.CodeWorkerError, match="worker_timeout"):
        await worker.run_code("async()=>1", AsyncMock(), tenant="a")
    assert not worker._ACTIVE["a"]
