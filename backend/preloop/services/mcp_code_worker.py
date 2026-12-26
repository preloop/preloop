"""One disposable, offline Linux sandbox per MCP Code Mode invocation."""

import asyncio
import json
import os
import sys
import signal
import secrets
import subprocess
import threading
import time
from contextvars import ContextVar
from collections import Counter
from collections.abc import Awaitable, Callable
from pathlib import Path

_IMAGE = "node@sha256:94e2ee3f505eff24c7ce2b866a6df9285f9652c42c9beefd1070ec3effc13e1f"
_ROOT = Path(__file__).resolve().parents[1]
_PROFILE = _ROOT / "catalog/mcp_worker_seccomp.json"
_RUNTIME = _ROOT / "agents/mcp_code_worker.mjs"
_MAX_FRAME = 65536
_MAX_REPLY = 262144
_MAX_CALLS = 16
_WALL_SECONDS = 15
_ACTIVE: Counter[str] = Counter()
_LOCK = threading.Lock()
_PROBE_LOCK = threading.Lock()
_health = ("", 0.0, False)


_worker: ContextVar[asyncio.subprocess.Process | None] = ContextVar(
    "active_code_worker", default=None
)


def continuation_alive() -> bool:
    """Interactive approvals require the original live worker."""
    process = _worker.get()
    return process is not None and process.returncode is None


class CodeWorkerError(Exception):
    """Public worker error with no source, IPC data or runtime diagnostics."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def runtime() -> str:
    """An unknown setting disables execution. Never fall back to another engine."""
    return os.environ.get("PRELOOP_CODE_RUNTIME", "local")


def _local_command() -> list[str]:
    return [sys.executable, "-I", str(_ROOT / "agents/mcp_code_local.py")]


def _docker_command(name: str) -> list[str]:
    return [
        "docker",
        "run",
        "--rm",
        "-i",
        "--pull=never",
        "--name",
        name,
        "--network=none",
        # Override proxy credentials Docker CLI may inject from config.json.
        *(
            f"--env={key}="
            for proxy in (
                "http_proxy",
                "https_proxy",
                "all_proxy",
                "ftp_proxy",
                "no_proxy",
            )
            for key in (proxy, proxy.upper())
        ),
        "--read-only",
        "--ipc=none",
        "--log-driver=none",
        "--user=65534:65534",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        f"--security-opt=seccomp={_PROFILE}",
        "--pids-limit=20",
        "--cpus=1",
        "--memory=128m",
        "--memory-swap=128m",
        "--ulimit=cpu=3:4",
        "--ulimit=core=0",
        "--ulimit=nofile=64:64",
        "--entrypoint=node",
        _IMAGE,
        "--permission",
        "--jitless",
        "--max-old-space-size=32",
        "--input-type=module",
        "-e",
        _RUNTIME.read_text(),
    ]


def _remove(name: str) -> None:
    try:
        subprocess.run(
            ["docker", "rm", "-f", name],
            timeout=5,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        pass


def _probe(engine: str) -> bool:
    """Check daemon controls and exercise the exact sandbox with synthetic data."""
    name = "preloop-probe-" + secrets.token_hex(16)
    try:
        if engine == "local":
            command = _local_command()
        elif engine == "docker":
            info = subprocess.check_output(
                [
                    "docker",
                    "info",
                    "--format",
                    "{{.OSType}} {{.Architecture}} {{.MemoryLimit}} {{.PidsLimit}} {{.CPUCfsQuota}} {{.SwapLimit}}",
                ],
                timeout=5,
                stderr=subprocess.DEVNULL,
            ).split()
            if (
                info[:2] not in ([b"linux", b"aarch64"], [b"linux", b"x86_64"])
                or info[2:] != [b"true"] * 4
            ):
                return False
            command = _docker_command(name)
        else:
            return False
        output = subprocess.check_output(
            command,
            env={} if engine == "local" else None,
            cwd="/" if engine == "local" else None,
            input=b'{"v":1,"handle":"probe","source":"async () => true"}\n',
            timeout=5,
            stderr=subprocess.DEVNULL,
        )
        response: object = json.loads(output)
        return response == {
            "v": 1,
            "handle": "probe",
            "type": "done",
            "value": True,
        }
    except subprocess.TimeoutExpired:
        if engine == "docker":
            _remove(name)
        return False
    except (OSError, subprocess.CalledProcessError, ValueError):
        return False


def worker_available() -> bool:
    """Return cached health. Async callers should use asyncio.to_thread."""
    global _health
    with _PROBE_LOCK:
        engine = runtime()
        if engine != _health[0] or time.monotonic() >= _health[1]:
            _health = (engine, time.monotonic() + 30, _probe(engine))
        return _health[2]


def _encode(data: object, limit: int) -> bytes:
    try:
        value = json.dumps(
            data, ensure_ascii=False, allow_nan=False, separators=(",", ":")
        ).encode()
    except (TypeError, ValueError, RecursionError):
        raise CodeWorkerError("protocol_error") from None
    if len(value) > limit:
        raise CodeWorkerError("result_limit")
    return value + b"\n"


def _decode(line: bytes, handle: str) -> dict:
    try:
        frame = json.loads(line.decode())
    except (ValueError, RecursionError):
        raise CodeWorkerError("protocol_error") from None
    if (
        not isinstance(frame, dict)
        or type(frame.get("v")) is not int
        or frame["v"] != 1
        or frame.get("handle") != handle
    ):
        raise CodeWorkerError("protocol_error")
    _encode(frame, _MAX_FRAME)
    fields = frame.keys() - {"v", "handle", "type"}
    if frame.get("type") == "error" and not fields:
        raise CodeWorkerError("script_error")
    if frame.get("type") == "done" and fields == {"value"}:
        return frame
    if frame.get("type") == "call":
        if (
            fields != {"id", "args"}
            or not isinstance(frame["id"], str)
            or not frame["id"]
            or not isinstance(frame["args"], dict)
        ):
            raise CodeWorkerError("invalid_call")
        return frame
    raise CodeWorkerError("protocol_error")


async def _exchange(
    process: asyncio.subprocess.Process,
    source: str,
    call: Callable[[str, dict], Awaitable[object]],
    budget: int = _MAX_CALLS,
) -> object:
    assert process.stdin and process.stdout
    from preloop.services.mcp_code_pins import inputs

    payload: dict[str, object] = {"source": source, "inputs": inputs()}
    for index in range(budget + 1):
        handle = secrets.token_hex(16)
        packet = _encode({"v": 1, "handle": handle, **payload}, _MAX_REPLY)
        try:
            process.stdin.write(packet)
            await process.stdin.drain()
            line = await process.stdout.readline()
        except ValueError:
            raise CodeWorkerError("result_limit") from None
        except OSError:
            raise CodeWorkerError("worker_failed") from None
        if not line:
            status = await process.wait()
            raise CodeWorkerError(
                "worker_timeout"
                if status in (152, -signal.SIGXCPU)
                else "worker_failed"
            )
        if not line.endswith(b"\n"):
            raise CodeWorkerError("protocol_error")
        frame = _decode(line, handle)
        if frame["type"] == "done":
            process.stdin.close()
            if await process.wait() != 0:
                raise CodeWorkerError("worker_failed")
            return frame["value"]
        if index == budget:
            break
        payload = {"value": await call(frame["id"], frame["args"])}
    raise CodeWorkerError("call_limit")


async def _run(
    source: str,
    call: Callable[[str, dict], Awaitable[object]],
    budget: int = _MAX_CALLS,
) -> object:
    engine = runtime()
    if engine not in {"local", "docker"}:
        raise CodeWorkerError("worker_unavailable")
    local = engine == "local"
    name = "preloop-code-" + secrets.token_hex(16)
    try:
        process = await asyncio.create_subprocess_exec(
            *(_local_command() if local else _docker_command(name)),
            env={} if local else None,
            cwd="/" if local else None,
            close_fds=True,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            limit=_MAX_FRAME,
        )
    except OSError:
        raise CodeWorkerError("worker_unavailable") from None
    token = _worker.set(process)
    try:
        return await _exchange(process, source, call, budget)
    finally:
        _worker.reset(token)
        if process.returncode is None:
            if not local:
                await asyncio.to_thread(_remove, name)
            if process.returncode is None:
                try:
                    process.kill()
                except ProcessLookupError:
                    pass
            await process.communicate()


async def run_code(
    source: str,
    call: Callable[[str, dict], Awaitable[object]],
    *,
    tenant: str,
    apply: Callable[[], Awaitable[None]] | None = None,
) -> object:
    """Run one bounded script. Broker errors and caller cancellation propagate."""
    try:
        if not source.strip() or len(source.encode()) > 16384:
            raise CodeWorkerError("invalid_source")
    except UnicodeError:
        raise CodeWorkerError("invalid_source") from None
    with _LOCK:
        if _ACTIVE[tenant] >= 2 or _ACTIVE.total() >= 8:
            raise CodeWorkerError("worker_busy")
        _ACTIVE[tenant] += 1
    try:
        if not await asyncio.to_thread(worker_available):
            raise CodeWorkerError("worker_unavailable")
        deadline = asyncio.timeout(100 if apply else _WALL_SECONDS)
        try:
            async with deadline:
                if apply:
                    output = await _run(source, call, 32)
                    await apply()
                    return output
                return await _run(source, call)
        except TimeoutError:
            if deadline.expired():
                raise CodeWorkerError("worker_timeout") from None
            raise
    finally:
        with _LOCK:
            _ACTIVE[tenant] -= 1
            if not _ACTIVE[tenant]:
                del _ACTIVE[tenant]
