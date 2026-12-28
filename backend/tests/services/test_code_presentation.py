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
