"""Broker protocol and real Linux sandbox tests."""

import asyncio
import os
from unittest.mock import AsyncMock

import pytest

from preloop.services import mcp_code_worker as worker

integration = pytest.mark.skipif(
    os.environ.get("PRELOOP_TEST_MCP_WORKER") != "1",
    reason="Requires a working Code Mode runtime",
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


@integration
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


@integration
@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("source", "code"),
    [
        # PID 1 may survive SIGXCPU until the hard CPU limit (SIGKILL).
        ("async()=>{while(true){}}", "worker_timeout|worker_failed"),
        (
            "async()=>{let a=[];while(true)a.push(new Array(100000).fill(1))}",
            "worker_failed|script_error",
        ),
        ("async()=> 'x'.repeat(65536)", "result_limit"),
        ("async t=>{for(let i=0;i<81;i++)await t.call('list',{})}", "call_limit"),
        ("async()=>{throw new Error('private')}", "script_error"),
    ],
)
async def test_limits(source: str, code: str) -> None:
    broker = AsyncMock(return_value={})
    with pytest.raises(worker.CodeWorkerError, match=code):
        await worker.run_code(source, broker, tenant="a")
    assert broker.await_count == (80 if code == "call_limit" else 0)


@integration
@pytest.mark.asyncio
async def test_cancel(monkeypatch: pytest.MonkeyPatch) -> None:
    entered = asyncio.Event()

    async def wait(tool: str, args: dict) -> None:
        entered.set()
        await asyncio.Event().wait()

    processes = []
    launch = asyncio.create_subprocess_exec

    async def record(*args: str, **kwargs: object) -> asyncio.subprocess.Process:
        process = await launch(*args, **kwargs)
        processes.append(process)
        return process

    monkeypatch.setattr(asyncio, "create_subprocess_exec", record)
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
    assert len(processes) == 1 and processes[0].returncode is not None
    assert len(removed) == int(worker.runtime() == "docker")
    assert not worker._ACTIVE["a"]


@pytest.mark.asyncio
async def test_wall_deadline(monkeypatch: pytest.MonkeyPatch) -> None:
    async def stalled(source: str, call: object) -> None:
        await asyncio.Event().wait()

    monkeypatch.setattr(worker, "worker_available", lambda: True)
    monkeypatch.setattr(worker, "READ_SECONDS", 0.01)
    monkeypatch.setattr(worker, "_run", stalled)
    with pytest.raises(worker.CodeWorkerError, match="worker_timeout"):
        await worker.run_code("async()=>1", AsyncMock(), tenant="a")
    assert not worker._ACTIVE["a"]


def test_runtime_defaults_and_disable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("PRELOOP_CODE_RUNTIME", raising=False)
    monkeypatch.setattr(worker, "_health", ("", 0.0, False))
    calls = []

    def probe(command: list[str], **kwargs: object) -> bytes:
        calls.append(command)
        assert kwargs["env"] == {} and kwargs["cwd"] == "/"
        return b'{"v":1,"handle":"probe","type":"done","value":true}'

    monkeypatch.setattr(worker.subprocess, "check_output", probe)
    assert worker.worker_available()
    assert calls == [worker._local_command()]
    for config in ("off", "typo", ""):
        monkeypatch.setenv("PRELOOP_CODE_RUNTIME", config)
        assert not worker.worker_available()
    assert len(calls) == 1


def test_local_probe_failure_has_no_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    def unavailable(command: list[str], **kwargs: object) -> bytes:
        assert command == worker._local_command()
        raise OSError

    monkeypatch.setattr(worker.subprocess, "check_output", unavailable)
    assert not worker._probe("local")


@integration
@pytest.mark.asyncio
@pytest.mark.parametrize(
    "source",
    [
        "async (t) => (await t.call('list', {})).count",
        "async function(t) { return (await t.call('list', {})).count };",
        "t => t.call('list', {}).then(x => x.count)",
        "(async () => (await tools.call('list', {})).count)();",
        "(async t => (await t.call('list', {})).count)(tools)",
        "const x = await tools.call('list', {}); return x.count",
        "const x = await tools.call('list', {}); x.count; // final value",
        "// read once\n(await tools.call('list', {})).count;",
    ],
)
async def test_accepted_sources(source: str) -> None:
    """Run each submitted form exactly once in the existing worker."""
    from preloop.services.mcp_code_contract import CodeExecute

    broker = AsyncMock(return_value={"count": 2})
    normalized = CodeExecute(source=source).source
    assert CodeExecute(source=normalized).source == normalized
    assert await worker.run_code(normalized, broker, tenant="a") == 2
    broker.assert_awaited_once_with("list", {})


@integration
@pytest.mark.asyncio
async def test_bounded_reads_and_serial_reviews() -> None:
    """Measure live broker overlap and verify results retain request order."""
    active = peak = 0

    async def read(tool: str, args: dict[str, int]) -> int:
        nonlocal active, peak
        active += 1
        peak = max(active, peak)
        await asyncio.sleep(0.02 if args["i"] % 2 else 0.01)
        active -= 1
        return args["i"]

    source = (
        """async t => Promise.all(Array.from({length:9}, (_,i)=>t.call('read',{i})))"""
    )
    assert await worker.run_code(source, read, tenant="a") == list(range(9))
    assert peak == 4
    peak = 0
    assert await worker.run_code(source, read, tenant="a", apply=AsyncMock()) == list(
        range(9)
    )
    assert peak == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("count", "remaining", "width", "error"),
    [
        (5, 80, 4, "invalid_call"),
        (2, 1, 4, "call_limit"),
        (2, 32, 1, "call_limit"),
        (2, 80, 4, "invalid_call"),
    ],
)
async def test_guest_batch_limits(
    monkeypatch: pytest.MonkeyPatch,
    count: int,
    remaining: int,
    width: int,
    error: str,
) -> None:
    """Reject malformed or over-budget batches before the first child runs."""
    from unittest.mock import Mock

    monkeypatch.setattr(worker.secrets, "token_hex", lambda size: "frame")
    process = AsyncMock()
    process.stdin.write = Mock()
    calls = [{"id": "read", "args": {}} for _ in range(count)]
    if count == 2 and error == "invalid_call":
        calls[-1]["args"] = []
    process.stdout.readline.return_value = worker._encode(
        {"v": 1, "handle": "frame", "type": "batch", "calls": calls}, 65536
    )
    dispatch = AsyncMock()
    with pytest.raises(worker.CodeWorkerError, match=error):
        await worker._exchange(process, "async t=>1", dispatch, remaining, width)
    dispatch.assert_not_awaited()


@pytest.mark.asyncio
async def test_batch_joins_siblings_on_denial(monkeypatch: pytest.MonkeyPatch) -> None:
    """Do not close the execution or release results while a sibling is running."""
    from unittest.mock import Mock

    monkeypatch.setattr(worker.secrets, "token_hex", lambda size: "frame")
    process = AsyncMock()
    process.stdin.write = Mock()
    process.stdout.readline.return_value = worker._encode(
        {
            "v": 1,
            "handle": "frame",
            "type": "batch",
            "calls": [{"id": "blocked", "args": {}}, {"id": "ok", "args": {}}],
        },
        65536,
    )
    completed = asyncio.Event()

    async def dispatch(tool: str, args: dict[str, object]) -> str:
        if tool == "blocked":
            raise PermissionError
        await asyncio.sleep(0)
        completed.set()
        return "value"

    with pytest.raises(PermissionError):
        await worker._exchange(process, "async t=>1", dispatch)
    assert completed.is_set()
    process.stdin.write.assert_called_once()
