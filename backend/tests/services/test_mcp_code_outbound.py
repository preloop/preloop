"""Reviewed writes stay bound to the reviewed inputs through the SDK boundary."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import replace
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import httpx
import pytest
from fastmcp.tools import Tool
from mcp.types import ToolAnnotations

from preloop.services.dynamic_fastmcp import DynamicFastMCP, GrantDispatchSnapshot
from preloop.services.dynamic_mcp_server import UserContext
from preloop.services.mcp_client_pool import MCPClient, MCPToolOutcomeUnknownError
from preloop.services.mcp_code_catalog import CodeEntry
from preloop.services.mcp_code_outbound import bind_write, current_write
from preloop.services.mcp_code_preflight import identity_revision


def snapshot() -> GrantDispatchSnapshot:
    return GrantDispatchSnapshot(
        account_id="account",
        tool_name="tracker_close",
        server_name="tracker",
        upstream_name="close",
        client_config={"server_id": "tracker", "url": "https://example.com/mcp"},
        identity={"mode": "member", "connection_id": "member"},
        connection_version=1,
        read_only_arguments={"version": 1},
    )


def entry(route: GrantDispatchSnapshot) -> CodeEntry:
    return CodeEntry(
        "id",
        route.tool_name,
        route.tool_name,
        route.server_name,
        route.client_config["server_id"],
        Tool(name=route.tool_name, parameters={}),
        "write",
        route.upstream_name,
        version_field="version",
        identity_revision=identity_revision(route),
    )


async def invoke(
    client: Any, route: GrantDispatchSnapshot, args: dict[str, Any]
) -> Any:
    return await DynamicFastMCP._call_upstream_with_approval(
        Mock(),
        client,
        route,
        UserContext("member", "account", "member"),
        args,
        ctx=None,
        correlation_id="receipt",
    )


@pytest.mark.asyncio
async def test_binding_drift() -> None:
    route = snapshot()
    client = AsyncMock()
    args = {"version": 1, "target": None}
    with bind_write(entry(route), args) as guard:
        for changed in (
            replace(route, connection_version=2),
            replace(route, upstream_name="comment"),
            replace(route, identity={"mode": "member", "connection_id": "other"}),
        ):
            assert (await invoke(client, changed, args)).is_error
        assert (await invoke(client, route, {"version": 1})).is_error
        args["version"] = True
        assert (await invoke(client, route, args)).is_error
        assert not guard.dispatched
    assert current_write.get() is None
    client.call_tool.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("drift", [None, "arguments", "credentials"])
async def test_reviewed_write_at_sdk_boundary(
    monkeypatch: pytest.MonkeyPatch, drift: str | None
) -> None:
    """Never replay on a lost response, even with both kinds of read signal."""
    route = snapshot()
    args = {"version": 1}
    session = AsyncMock()
    session.call_tool.side_effect = httpx.ReadTimeout("response lost")
    session.list_tools.return_value.tools = [
        SimpleNamespace(name="close", annotations=ToolAnnotations(readOnlyHint=True))
    ]
    client = MCPClient("https://example.com/mcp")
    client._connected = True
    client.connection_id = uuid4()
    client.oauth_server_id = uuid4()
    client.connection_version = client.oauth_version = 1

    @asynccontextmanager
    async def context(**kwargs: Any) -> AsyncIterator[tuple[Any, Any]]:
        if drift == "arguments":
            args["version"] = 2
        if drift == "credentials":
            client.oauth_version = 2
        yield session, None

    monkeypatch.setattr(client, "_session_context", context)
    with bind_write(entry(route), {"justification": "cleanup", **args}) as guard:
        if drift:
            assert (await invoke(client, route, args)).is_error
            assert not guard.dispatched
            session.call_tool.assert_not_awaited()
        else:
            with pytest.raises(MCPToolOutcomeUnknownError):
                await invoke(client, route, args)
            assert guard.dispatched
            assert (await invoke(client, route, args)).is_error
            session.call_tool.assert_awaited_once_with(name="close", arguments=args)
    session.list_tools.assert_awaited_once()
