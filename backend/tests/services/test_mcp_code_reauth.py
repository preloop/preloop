"""Code Mode reauthenticates with the current request before each child."""

from copy import copy
from unittest.mock import AsyncMock, MagicMock

import pytest
from starlette.types import Receive, Scope, Send

from preloop.models.crud.tool_sets import ToolSurface
from preloop.services import dynamic_fastmcp_http as transport
from preloop.services.dynamic_mcp_server import UserContext


def _caller() -> UserContext:
    caller = UserContext(
        "member",
        "account",
        "test",
        api_key_id="key",
        managed_agent_id="agent",
        runtime_session_id="session",
        api_key_scopes=("mcp:read", "mcp:write"),
    )
    caller.code_mode = True
    caller.tool_set_slug = "selected"
    caller.tool_surface = ToolSurface(True, True, frozenset())
    return caller


@pytest.mark.asyncio
async def test_reauthenticate_each_child(monkeypatch: pytest.MonkeyPatch) -> None:
    original = _caller()
    fresh = _caller()
    original.mcp_tools_cache = ["stale"]
    authentication = AsyncMock(
        side_effect=[("auth", "fresh-user"), None, OSError("private")]
    )
    monkeypatch.setattr(
        transport.PreloopBearerAuthBackend, "authenticate", authentication
    )
    build = MagicMock(side_effect=[original, fresh])
    monkeypatch.setattr(transport, "create_user_context_from_scope", build)

    async def app(scope: Scope, receive: Receive, send: Send) -> None:
        with pytest.raises(RuntimeError, match="dispatch"):
            async with transport.fresh_code_caller(original) as current:
                assert current is fresh and current.mcp_tools_cache is None
                assert transport.get_current_user_context() is fresh
                raise RuntimeError("dispatch")
        assert transport.get_current_user_context() is original
        for _ in range(2):
            with pytest.raises(PermissionError) as denied:
                async with transport.fresh_code_caller(original):
                    pytest.fail("dispatch with a revoked credential")
            assert not str(denied.value)

    scope = {
        "type": "http",
        "headers": [(b"authorization", b"Bearer test")],
        "preloop.code_mode": True,
        "preloop.tool_set_slug": "selected",
        "user": "original-user",
    }
    await transport.UserContextMiddleware(app)(scope, AsyncMock(), AsyncMock())
    assert authentication.await_count == 3
    assert authentication.await_args.args[0].headers["authorization"] == "Bearer test"
    assert build.call_args.args[0]["user"] == "fresh-user"
    assert build.call_args.args[0]["preloop.tool_set_slug"] == "selected"
    assert scope["user"] == "original-user"
    assert transport.get_current_user_context() is None
    assert transport._code_scope.get() is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("account_id", "other"),
        ("user_id", "other"),
        ("runtime_session_id", "other"),
        ("runtime_principal_id", "other"),
        ("managed_agent_id", "other"),
        ("api_key_id", "other"),
        ("api_key_scopes", ("mcp:read",)),
        ("api_key_scopes", ("mcp:write",)),
        ("tool_set_slug", "other"),
        ("tool_surface", ToolSurface(True, False, frozenset())),
        ("tool_set_unavailable", True),
        ("code_mode", False),
    ],
)
async def test_changed_authority(
    monkeypatch: pytest.MonkeyPatch, field: str, value: object
) -> None:
    original = _caller()
    changed = copy(original)
    setattr(changed, field, value)
    monkeypatch.setattr(
        transport.PreloopBearerAuthBackend,
        "authenticate",
        AsyncMock(return_value=("auth", "user")),
    )
    monkeypatch.setattr(
        transport,
        "create_user_context_from_scope",
        MagicMock(side_effect=[original, changed]),
    )

    async def app(scope: Scope, receive: Receive, send: Send) -> None:
        with pytest.raises(PermissionError):
            async with transport.fresh_code_caller(original):
                pytest.fail("dispatch after authority changed")
        assert transport.get_current_user_context() is original

    await transport.UserContextMiddleware(app)(
        {"type": "http", "preloop.code_mode": True}, AsyncMock(), AsyncMock()
    )


@pytest.mark.asyncio
async def test_no_scope_only_for_direct_callers() -> None:
    original = _caller()
    async with transport.fresh_code_caller(original) as current:
        assert current is original
    token = transport._current_user_context.set(original)
    try:
        with pytest.raises(PermissionError):
            async with transport.fresh_code_caller(original):
                pytest.fail("HTTP caller without a request scope")
    finally:
        transport._current_user_context.reset(token)
