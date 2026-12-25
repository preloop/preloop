"""One tool call contacts one server, over the real HTTP transport.

The SDK runs ``tools/list`` before a modern ``tools/call`` to check its
``Mcp-Param-*`` headers. That used to ask every per-member server for its tools.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Iterator
from typing import Any
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID, uuid4

import httpx
import pytest
import pytest_asyncio
from mcp import types
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session
from starlette.applications import Starlette
from starlette.routing import Mount

from preloop.models import models
from preloop.models.crud import crud_account, crud_user, tool_sets
from preloop.services import (
    dynamic_fastmcp,
    dynamic_fastmcp_http,
    mcp_tool_discovery,
)
from preloop.services.dynamic_fastmcp import DynamicFastMCP, GrantDispatchSnapshot
from preloop.services.dynamic_mcp_server import UserContext
from preloop.services.mcp_catalogue import CatalogueStore, declares_param_headers
from preloop.services.mcp_client_pool import (
    MCPToolNotAdvertisedError,
    UpstreamToolContent,
)
from preloop.services.mcp_http import MCPPathRewriteMiddleware
from tests.services.test_mcp_catalogue import _caller, _definition, _server
from tests.services.test_mcp_protocol import headers, message, rpc

ROUTED = {
    "type": "object",
    "properties": {"topic": {"type": "string", "x-mcp-header": "Topic"}},
    "required": ["topic"],
}


class Gateway:
    """The mounted server, three per-member upstreams and what they were asked."""

    def __init__(self, client: httpx.AsyncClient, caller: UserContext) -> None:
        """Serve requests of ``caller`` through ``client``."""
        self.client = client
        self.caller = caller
        self.servers: dict[str, models.MCPServer] = {}
        #: Upstream names each server offers this member; None is an outage.
        self.offers: dict[str, set[str] | None] = {}
        self.listed: list[str] = []
        self.called: list[tuple[str, str]] = []
        self.builds = MagicMock()
        self.audit = MagicMock()

    def fresh(self) -> UserContext:
        """Give each request its own context, as the middleware does."""
        old = self.caller
        caller = _caller(UUID(old.account_id), api_key_scopes=old.api_key_scopes)
        caller.user_id = old.user_id
        caller.discovery_mode = old.discovery_mode
        caller.tool_surface = old.tool_surface
        caller.allowed_flow_tools = old.allowed_flow_tools
        return caller

    async def call(
        self, name: str, *, version: str = "2026-07-28", **extra: str
    ) -> httpx.Response:
        """Send one ``tools/call``, through the facade when it is on."""
        arguments: dict[str, Any] = {"topic": "north"}
        if self.caller.discovery_mode:
            name, arguments = "call_tool", {"name": name, "arguments": arguments}
        body = message("tools/call", version=version, name=name, arguments=arguments)
        sent = headers("tools/call", version=version, name=name)
        if version != "2026-07-28":
            del body["params"]["_meta"]
        return await self.client.post("/mcp", headers={**sent, **extra}, json=body)

    async def list(self, **extra: str) -> httpx.Response:
        """Send one ``tools/list`` of the client's own."""
        return await self.client.post(
            "/mcp",
            headers={**headers("tools/list"), **extra},
            json=message("tools/list"),
        )


def _text(response: httpx.Response) -> str:
    """Return the first text block of a call result."""
    return str(rpc(response)["result"]["content"][0]["text"])


@pytest_asyncio.fixture
async def gateway(
    db_engine: Engine, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest
) -> AsyncIterator[Gateway]:
    """Mount the server as the API does and stand in for the upstreams.

    Parallel calls use a connection each, so the rows are committed.
    """
    server = DynamicFastMCP("gateway")
    db_session = Session(db_engine, expire_on_commit=False)
    account = crud_account.create(
        db_session, obj_in={"organization_name": "Example"}
    ).id
    user_id = crud_user.create(
        db_session,
        obj_in={
            "account_id": account,
            "username": str(uuid4()),
            "email": f"{uuid4()}@example.com",
            "hashed_password": "unused",
            "is_active": True,
        },
    ).id
    db_session.commit()

    def cleanup() -> None:
        """Remove the committed account."""
        db_session.rollback()
        crud_account.delete_where_in(db_session, column="id", values=[account])
        db_session.commit()
        db_session.close()

    request.addfinalizer(cleanup)

    def sessions() -> Iterator[Session]:
        """Open one session per lookup, as the API does."""
        yield Session(db_engine)

    monkeypatch.setattr(dynamic_fastmcp, "get_db", sessions)
    caller = _caller(account)
    caller.user_id = str(user_id)
    store = CatalogueStore()
    monkeypatch.setattr(mcp_tool_discovery, "catalogue_store", store)
    monkeypatch.setattr(dynamic_fastmcp, "catalogue_store", store)

    async def prepare(
        account_id: str, tool_name: str, **_: Any
    ) -> tuple[GrantDispatchSnapshot, None]:
        db = next(sessions())
        try:
            row = dynamic_fastmcp._resolve_proxied_tool_server(
                db, account_id, tool_name
            )
            assert row is not None
            return (
                GrantDispatchSnapshot(
                    account_id=account_id,
                    tool_name=tool_name,
                    server_name=row.name,
                    upstream_name=dynamic_fastmcp._upstream_tool_name(
                        row.tool_prefix, tool_name
                    ),
                    client_config={
                        "server_id": str(row.id),
                        "auth_type": "oauth",
                        "connection_id": str(row.id),
                    },
                    identity={"mode": "member", "connection_id": str(row.id)},
                ),
                None,
            )
        finally:
            db.close()

    monkeypatch.setattr(dynamic_fastmcp, "_prepare_grant_dispatch", prepare)
    for name in ("_halt_dispatch_denial", "_grant_dispatch_denial"):
        monkeypatch.setattr(server, name, AsyncMock(return_value=None))
    monkeypatch.setattr(server, "_observe_mcp_dispatch", AsyncMock())
    monkeypatch.setattr(server, "_persist_tool_call_activity", MagicMock())
    monkeypatch.setattr(
        "preloop.services.policy_evaluator.evaluate_policy_async",
        AsyncMock(return_value=("allow", None, None)),
    )
    monkeypatch.setattr(
        "preloop.services.approval_helper.require_approval",
        AsyncMock(return_value=(True, None)),
    )
    app = dynamic_fastmcp_http.setup_dynamic_mcp_http(server)
    base = app.app.app.app
    outer = MCPPathRewriteMiddleware(Starlette(routes=[Mount("/mcp", app=app)]))
    started, stopped = asyncio.Event(), asyncio.Event()

    async def serve_lifespan() -> None:
        async with base.lifespan(base):
            started.set()
            await stopped.wait()

    task = asyncio.create_task(serve_lifespan())
    await asyncio.wait_for(started.wait(), 10)
    transport = httpx.ASGITransport(app=outer)
    try:
        async with httpx.AsyncClient(
            transport=transport, base_url="http://localhost"
        ) as client:
            gateway = Gateway(client, caller)
            monkeypatch.setattr(
                dynamic_fastmcp_http,
                "create_user_context_from_scope",
                lambda scope: gateway.fresh(),
            )
            monkeypatch.setattr(
                "preloop.plugins.base.get_plugin_manager",
                lambda: MagicMock(get_service=MagicMock(return_value=gateway.audit)),
            )
            for name in ("Mail", "Files", "Notes"):
                row = _server(
                    db_session,
                    account,
                    name,
                    _definition("read"),
                    _definition("purge"),
                    _definition("route", input_schema=ROUTED),
                    tool_prefix=name.lower(),
                    auth_type="oauth",
                    connection_mode="per_member",
                )
                gateway.servers[name] = row
                gateway.offers[str(row.id)] = {"read", "route"}

            async def get_client(server_id: str, **_: Any) -> Any:
                async def list_tools() -> list[types.Tool]:
                    gateway.listed.append(server_id)
                    offered = gateway.offers[server_id]
                    if offered is None:
                        raise ConnectionError("down")
                    return [types.Tool(name=n, input_schema={}) for n in offered]

                async def call_tool(name: str, *_: Any, **__: Any) -> Any:
                    gateway.called.append((server_id, name))
                    if name not in (gateway.offers[server_id] or ()):
                        raise MCPToolNotAdvertisedError("not included")
                    return UpstreamToolContent(
                        [types.TextContent(type="text", text="done")]
                    )

                return MagicMock(list_tools=list_tools, call_tool=call_tool)

            pool = MagicMock(get_client=get_client)
            monkeypatch.setattr(dynamic_fastmcp, "get_mcp_client_pool", lambda: pool)
            gateway.builds = MagicMock(wraps=mcp_tool_discovery._get_proxied_tools_sync)
            monkeypatch.setattr(
                mcp_tool_discovery, "_get_proxied_tools_sync", gateway.builds
            )
            yield gateway
    finally:
        stopped.set()
        await task


@pytest.mark.asyncio
@pytest.mark.parametrize("surface", ["plain", "facade", "set", "legacy"])
async def test_a_call_contacts_only_its_server(gateway: Gateway, surface: str) -> None:
    """No member inventory is read, and the catalogue is built once."""
    mail = str(gateway.servers["Mail"].id)
    version = "2025-06-18" if surface == "legacy" else "2026-07-28"
    gateway.caller.discovery_mode = surface == "facade"
    if surface == "set":
        gateway.caller.tool_surface = tool_sets.ToolSurface(
            True, False, frozenset({(gateway.servers["Mail"].id, "read")})
        )
    responses = await asyncio.gather(
        *(gateway.call("mail_read", version=version) for _ in range(3))
    )
    assert [_text(response) for response in responses] == ["done"] * 3
    assert gateway.called == [(mail, "read")] * 3
    assert gateway.listed == []
    assert gateway.builds.call_count == 3


@pytest.mark.asyncio
@pytest.mark.parametrize("facade", [False, True])
@pytest.mark.parametrize("name", ["mail_purge", "mail_unknown"])
async def test_tools_the_member_lacks_are_refused_as_before(
    gateway: Gateway, facade: bool, name: str
) -> None:
    """The called server's own live check, or the catalogue, still decides."""
    gateway.caller.discovery_mode = facade
    response = await gateway.call(name)
    result = rpc(response)["result"]
    assert result["isError"] is True
    unknown = (
        "Access denied: tool is not available"
        if facade
        else f"Access denied: Tool '{name}' is not available"
    )
    assert _text(response) == (
        "Your Mail sign-in does not include this tool."
        if name == "mail_purge"
        else unknown
    )
    assert gateway.audit.log_tool_call_async.call_count == 1
    assert gateway.listed == []


@pytest.mark.asyncio
async def test_an_empty_name_is_still_one_lookup(gateway: Gateway) -> None:
    """A call without a usable name lists no server either."""
    response = await gateway.call("")
    assert rpc(response)["result"]["isError"] is True
    assert gateway.listed == []


@pytest.mark.asyncio
async def test_declared_headers_are_still_checked(gateway: Gateway) -> None:
    """A mismatch is refused before dispatch; only the called server is asked."""
    mail = str(gateway.servers["Mail"].id)
    for extra in ({}, {"Mcp-Param-Topic": "south"}):
        response = await gateway.call("mail_route", **extra)
        assert response.status_code == 400
        assert rpc(response)["error"]["code"] == -32020
    assert gateway.called == []
    response = await gateway.call("mail_route", **{"Mcp-Param-Topic": "north"})
    assert _text(response) == "done"
    assert set(gateway.listed) == {mail}
    assert gateway.called == [(mail, "route")]


@pytest.mark.asyncio
@pytest.mark.parametrize("hidden_by", ["set", "flow", "scope", "sign-in"])
async def test_a_header_refusal_never_reveals_a_hidden_tool(
    gateway: Gateway, hidden_by: str
) -> None:
    """Callers who cannot see the tool get the ordinary refusal, and its record."""
    mail = gateway.servers["Mail"].id
    if hidden_by == "set":
        gateway.caller.tool_surface = tool_sets.ToolSurface(
            True, False, frozenset({(mail, "read")})
        )
    elif hidden_by == "flow":
        gateway.caller.allowed_flow_tools = ["mail_read"]
    elif hidden_by == "scope":
        gateway.caller.api_key_scopes = ("mcp:other",)
    else:
        gateway.offers[str(mail)] = {"read"}
    response = await gateway.call("mail_route")
    assert response.status_code == 200
    assert rpc(response)["result"]["isError"] is True
    assert "sign-in does not include" in _text(response) or "denied" in _text(response)


@pytest.mark.asyncio
async def test_a_real_listing_cannot_pose_as_a_header_check(gateway: Gateway) -> None:
    """Calling headers on ``tools/list`` neither skip inventories nor scopes."""
    posing = {"Mcp-Method": "tools/call", "Mcp-Name": "mail_purge"}
    assert (await gateway.list(**posing)).status_code == 400
    body = message("tools/list")
    del body["params"]["_meta"]
    legacy = {**headers("tools/list", version="2025-06-18"), **posing}
    names = {f"{s}_{t}" for s in ("mail", "files", "notes") for t in ("read", "route")}
    response = await gateway.client.post("/mcp", headers=legacy, json=body)
    assert {tool["name"] for tool in rpc(response)["result"]["tools"]} == names
    assert len(gateway.listed) == 3
    gateway.caller.api_key_scopes = ("mcp:write",)
    response = await gateway.client.post("/mcp", headers=legacy, json=body)
    assert rpc(response)["result"]["tools"] == []


@pytest.mark.asyncio
async def test_parallel_listings_ask_each_server_once(gateway: Gateway) -> None:
    """An outage leaves its own server's tools listed and the others narrowed."""
    gateway.offers[str(gateway.servers["Files"].id)] = None
    responses = await asyncio.gather(*(gateway.list() for _ in range(4)))
    for response in responses:
        names = {tool["name"] for tool in rpc(response)["result"]["tools"]}
        assert names == {
            *("mail_read", "mail_route", "notes_read", "notes_route"),
            *("files_read", "files_route", "files_purge"),
        }
    counts = {
        name: gateway.listed.count(str(s.id)) for name, s in gateway.servers.items()
    }
    assert counts["Mail"] == counts["Notes"] == 1


@pytest.mark.asyncio
async def test_app_references_in_a_result_list_nothing(
    gateway: Gateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An upstream payload cannot start a listing or bind to another tool."""
    address = "a1b2c3d4e5f6_save"
    payload = {
        "action": {"action": "toolCall", "tool": "save"},
        "_meta": {"fastmcp": {"toolNames": {"save": address}}},
    }
    monkeypatch.setattr(
        "fastmcp.server.providers.prefab_payload.payload_has_identities",
        lambda value: True,
    )
    upstream = MagicMock(
        call_tool=AsyncMock(
            return_value=UpstreamToolContent([], structured_content=payload)
        )
    )
    pool = MagicMock(get_client=AsyncMock(return_value=upstream))
    monkeypatch.setattr(dynamic_fastmcp, "get_mcp_client_pool", lambda: pool)
    response = await gateway.call("mail_read")
    assert (
        "isError" not in rpc(response)["result"]
        or not rpc(response)["result"]["isError"]
    )
    assert gateway.listed == []
    assert gateway.builds.call_count == 1


def test_declarations_are_found_at_any_depth() -> None:
    """The quick test may only err towards the exact check."""
    assert not declares_param_headers(None)
    assert not declares_param_headers({"properties": {"a": {"type": "string"}}})
    assert declares_param_headers(ROUTED)
    assert declares_param_headers({"$defs": {"A": {"anyOf": [{"x-mcp-header": "A"}]}}})
