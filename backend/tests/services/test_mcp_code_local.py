"""Contract checks against the isolated Linux subprocess with real libseccomp."""

import json
import signal
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

_CHILD = Path(__file__).resolve().parents[2] / "preloop/agents/mcp_code_local.py"
pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="Linux worker")


def _run(*requests: dict[str, Any]) -> list[dict[str, Any]]:
    wire = "".join(json.dumps({"v": 1, **request}) + "\n" for request in requests)
    result = subprocess.run(
        [sys.executable, "-I", str(_CHILD)],
        input=wire,
        text=True,
        capture_output=True,
        check=True,
        env={},
        cwd="/",
        timeout=10,
    )
    assert result.stderr == ""
    return [json.loads(line) for line in result.stdout.splitlines()]


def test_broker_conversation() -> None:
    source = """async (tools, inputs) => {
        const [a, b] = await Promise.all([
          tools.call("get", inputs), tools.call("other", {})
        ]);
        await tools.propose("update", {old: a, new: b});
        return Object.hasOwn(a, "__proto__");
    }"""
    inputs = {"title": 'a"\n雪', "__proto__": {"marked": True}}
    assert _run(
        {"source": source, "inputs": inputs, "handle": "a"},
        {"value": inputs, "handle": "b"},
        {"value": 2, "handle": "c"},
        {"value": None, "handle": "d"},
    ) == [
        {"v": 1, "type": "call", "handle": "a", "id": "get", "args": inputs},
        {"v": 1, "type": "call", "handle": "b", "id": "other", "args": {}},
        {
            "v": 1,
            "type": "call",
            "handle": "c",
            "id": "propose:update",
            "args": {"old": inputs, "new": 2},
        },
        {"v": 1, "handle": "d", "type": "done", "value": True},
    ]


def test_restricted_guest_and_opaque_errors() -> None:
    source = """async () => [
      typeof process, typeof require, typeof fetch, typeof Worker, typeof WebAssembly,
      typeof eval, typeof Function, typeof (async () => {}).constructor
    ]"""
    assert _run({"source": source, "handle": "a"}) == [
        {"v": 1, "handle": "a", "type": "done", "value": ["undefined"] * 8}
    ]
    assert _run(
        {"source": "async () => { throw Error('private') }", "handle": "b"}
    ) == [{"v": 1, "handle": "b", "type": "error"}]


@pytest.mark.parametrize(
    "operation",
    [
        "open('/dev/null')",
        "socket.socket()",
        "mmap.mmap(-1, 4096, prot=mmap.PROT_EXEC | mmap.PROT_READ)",
    ],
)
def test_kernel_enforces_restrictions(operation: str) -> None:
    # Validate the kernel boundary independently of QuickJS's global object.
    source = f"""
import mmap, runpy, socket
runpy.run_path({str(_CHILD)!r})["_confine"]()
{operation}
"""
    result = subprocess.run(
        [sys.executable, "-I", "-c", source],
        input=b"",
        capture_output=True,
        env={},
        cwd="/",
        timeout=10,
    )
    assert result.returncode == -signal.SIGSYS


def test_promise_batches() -> None:
    """A four-wide window returns ordered values and drains the tail."""
    source = "async t => Promise.all([1,2,3,4,5].map(i=>t.call('get', {i})))"
    assert _run(
        {"source": source, "width": 4, "handle": "a"},
        {"value": [10, 20, 30, 40], "batch": True, "width": 4, "handle": "b"},
        {"value": 50, "handle": "c"},
    ) == [
        {
            "v": 1,
            "type": "batch",
            "handle": "a",
            "calls": [{"id": "get", "args": {"i": i}} for i in range(1, 5)],
        },
        {"v": 1, "type": "call", "id": "get", "args": {"i": 5}, "handle": "b"},
        {"v": 1, "type": "done", "value": [10, 20, 30, 40, 50], "handle": "c"},
    ]
