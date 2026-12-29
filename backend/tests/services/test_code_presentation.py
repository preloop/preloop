"""Presentation is selected per connection and never broadens access."""

from unittest.mock import AsyncMock

import pytest
from pydantic import ValidationError

from preloop.services.mcp_code_contract import CodeExecute
from preloop.services.mcp_http import MCPPathRewriteMiddleware


@pytest.mark.asyncio
@pytest.mark.parametrize("base", ["/mcp", "/mcp/v1"])
@pytest.mark.parametrize("slug", ["", "/sets/my-set"])
@pytest.mark.parametrize("runtime_available", [True, False])
async def test_presentation_isolation(
    base: str, slug: str, runtime_available: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A reused ASGI app cannot retain another request's mode or set."""
    monkeypatch.setattr(
        "preloop.services.mcp_code_worker.worker_available", lambda: runtime_available
    )
    app = AsyncMock()
    middleware = MCPPathRewriteMiddleware(app)
    for suffix in ("/discovery", "/code", "/discovery/code", "/code/discovery", ""):
        app.reset_mock()
        send = AsyncMock()
        path = base + slug + suffix
        await middleware({"type": "http", "path": path}, AsyncMock(), send)
        if "code" in suffix and (suffix != "/code" or not runtime_available):
            app.assert_not_called()
            assert send.await_args_list[0].args[0]["status"] == 404
        else:
            scope = app.await_args.args[0]
            assert scope["path"] == "/mcp/v1"
            assert scope.get("preloop.tool_set_slug") == ("my-set" if slug else None)
            assert bool(scope.get("preloop.discovery_mode")) == (suffix == "/discovery")
            assert bool(scope.get("preloop.code_mode")) == (suffix == "/code")


def test_read_contract() -> None:
    """Reject unsupported modes, identity injection and oversized source."""
    source = "async (tools) => 1"
    assert CodeExecute(source=source).mode == "read"
    for overrides in (
        {"source": "   "},
        {"source": "😀" * 5000},
        {"source": 1},
        {"mode": "interactive"},
        {"account_id": "another"},
        {"request_id": "unsafe\nvalue"},
    ):
        with pytest.raises(ValidationError):
            CodeExecute.model_validate({"source": source, **overrides})


def test_code_instructions() -> None:
    """Descriptions include the current read budget and concrete wire examples."""
    from preloop.services import mcp_code_gateway as gateway

    search, execute = gateway.wrappers()
    for tool in (search, execute):
        assert "tools.call(" in tool.description
        assert "aggregate" in tool.description.lower()
        assert "80" in tool.description and "45" in tool.description
        assert "Promise.all" in tool.description and "4 parallel" in tool.description
    assert '"query"' in search.description
    assert "async (tools)" in execute.description


@pytest.mark.asyncio
async def test_safe_errors_and_receipt(monkeypatch: pytest.MonkeyPatch) -> None:
    """Audit the worker input and expose only static recovery instructions."""
    from unittest.mock import MagicMock

    from preloop.services import mcp_code_gateway as gateway
    from preloop.services import mcp_code_trace as traces
    from preloop.services.dynamic_mcp_server import UserContext

    caller = UserContext("member", "tenant", "member")
    server = MagicMock(_halt_dispatch_denial=AsyncMock(return_value=None))
    monkeypatch.setenv("PRELOOP_CODE_READS", '{"tenant":{"builtin":["get_issue"]}}')
    monkeypatch.setattr(gateway, "available", lambda: True)
    for name, args, expected in (
        ("search", {"query": 1, "private": "private"}, "query"),
        ("execute", {"source": "private", "mode": "plan"}, "UUIDv4"),
        ("execute", {"source": ["private"]}, "tools.call("),
        ("execute", {"source": "private", "mode": "bad"}, "Unknown mode"),
        ("execute", {"source": "private", "private": "private"}, "Unexpected field"),
    ):
        error = await gateway.handle(server, caller, name, args)
        text = error.content[0].text
        assert error.is_error and expected in text and "private" not in text
        assert error.structured_content["error"] == "invalid_input"
    trace = AsyncMock(duplicate=None, execution_id="example")
    trace.finish.return_value = "failed"
    begin = AsyncMock(return_value=trace)
    monkeypatch.setattr(traces, "begin", begin)
    for code, hint in (("script_error", "JSON"), ("invalid_call", "tools.call(")):
        run = AsyncMock(side_effect=gateway.worker.CodeWorkerError(code))
        monkeypatch.setattr(gateway.worker, "run_code", run)
        source = "throw new Error('private')"
        error = await gateway.handle(server, caller, "execute", {"source": source})
        assert begin.await_args.args[1] == run.await_args.args[0] != source
        assert error.structured_content["error"] == "invalid_input"
        assert hint in error.structured_content["hint"]
        assert "private" not in error.content[0].text


def test_source_boundaries() -> None:
    """Preserve function bytes and enforce limits including generated code."""
    source = "async () => 1 // ;"
    assert CodeExecute(source=source).source == source
    assert (
        CodeExecute(source="async () => 1; // value").source == "async () => 1 // value"
    )
    assert CodeExecute(source="async function() { return 1 }; // ok").source == (
        "async function() { return 1 } // ok"
    )
    with pytest.raises(ValidationError):
        CodeExecute(source="'" + "é" * 8191 + "'")


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("async t => t.call('id', {})", "async t => t.call('id', {})"),
        (
            "t => t.call('id', {})",
            "async (tools, inputs) => {\nreturn (\n(\n"
            "t => t.call('id', {})\n)(tools, inputs)\n)\n}",
        ),
        (
            "(async () => 42)();",
            "async (tools, inputs) => {\nreturn (\n(async () => 42)()\n)\n}",
        ),
        (
            "await tools.call('id', {})",
            "async (tools, inputs) => {\nreturn (\nawait tools.call('id', {})\n)\n}",
        ),
        (
            "const n = 1; return n",
            "async (tools, inputs) => {\nconst n = 1; return n\n}",
        ),
        (
            "const n = 1; n + 2; // value",
            "async (tools, inputs) => {\nconst n = 1; return n + 2; // value\n}",
        ),
    ],
)
def test_normalized_source(source: str, expected: str) -> None:
    """Pin the reviewed worker input even when the sandbox is unavailable."""
    assert CodeExecute(source=source).source == expected
    assert CodeExecute(source=expected).source == expected
