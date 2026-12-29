"""The account note reaches every client of that account, and nobody else."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Iterator
from typing import Any
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest
import pytest_asyncio
from fastmcp.server.middleware.middleware import (
    CallNext,
    Middleware,
    MiddlewareContext,
)
from fastmcp.tools import Tool
from sqlalchemy import Engine
from sqlalchemy.orm import Session
from starlette.applications import Starlette
from starlette.routing import Mount

from preloop.api.auth.jwt import create_access_token
from preloop.models import models
from preloop.models.crud import crud_account, crud_user
from preloop.services import dynamic_fastmcp, dynamic_fastmcp_http
from preloop.services.mcp_discovery import discovery_tools
from preloop.services.mcp_http import MCPPathRewriteMiddleware
from tests.services.test_mcp_protocol import headers, message, rpc

LEGACY = "2025-11-25"
ENDPOINTS = (
    "/mcp",
    "/mcp/v1",
    "/mcp/v1/discovery",
    "/mcp/v1/sets/support",
    "/mcp/v1/sets/support/discovery",
)
NOTES = {
    "first": "Meeting notes live in Archive and Recorder.",
    "second": "Search Ledger for invoices.",
    "none": None,
}


@pytest.fixture
def tokens(db_engine: Engine) -> Iterator[dict[str, str]]:
    """Commit three accounts, two with their own note, and sign one user in each."""
    accounts = []
    people = []
    result = {}
    with Session(db_engine, expire_on_commit=False) as db, db.begin():
        for label, note in NOTES.items():
            account = crud_account.create(
                db,
                obj_in={"is_active": True, "mcp_connection_note": note},
                commit=False,
            )
            name = uuid4().hex
            user = crud_user.create(
                db,
                obj_in={
                    "account_id": account.id,
                    "email": f"{name}@example.com",
                    "username": name,
                    "full_name": "Jane Doe",
                    "is_active": True,
                    "hashed_password": "synthetic",
                    "user_source": "local",
                },
                commit=False,
            )
            accounts.append(account.id)
            people.append(user.person_id)
            result[label] = create_access_token({"sub": str(user.id)})
    yield result
    with Session(db_engine) as db, db.begin():
        for account_id in accounts:
            db.delete(db.get(models.Account, account_id))
        db.flush()
        for person_id in filter(None, people):
            db.delete(db.get(models.Person, person_id))


@pytest_asyncio.fixture
async def gateway() -> AsyncIterator[
    tuple[dynamic_fastmcp.DynamicFastMCP, httpx.AsyncClient]
]:
    """Serve the real gateway, with its real authentication, over ASGI."""
    server = dynamic_fastmcp.create_dynamic_mcp_server()
    app = dynamic_fastmcp_http.setup_dynamic_mcp_http(server)
    base = app.app.app.app
    outer = MCPPathRewriteMiddleware(Starlette(routes=[Mount("/mcp", app=app)]))
    started, stopped = asyncio.Event(), asyncio.Event()

    async def serve() -> None:
        async with base.lifespan(base):
            started.set()
            await stopped.wait()

    task = asyncio.create_task(serve())
    await asyncio.wait_for(started.wait(), 10)
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=outer), base_url="http://localhost"
        ) as client:
            yield server, client
    finally:
        stopped.set()
        await task


async def _initialize(
    client: httpx.AsyncClient, path: str, token: str | None
) -> httpx.Response:
    """Connect as clients up to protocol version 2025-11-25 do."""
    sent = {"Accept": "application/json, text/event-stream"}
    if token is not None:
        sent["Authorization"] = f"Bearer {token}"
    body = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": LEGACY,
            "capabilities": {},
            "clientInfo": {"name": "test", "version": "1"},
        },
    }
    return await client.post(path, headers=sent, json=body)


async def _discover(client: httpx.AsyncClient, path: str, token: str) -> httpx.Response:
    """Connect as clients of protocol version 2026-07-28 do."""
    return await client.post(
        path,
        headers={**headers("server/discover"), "Authorization": f"Bearer {token}"},
        json=message("server/discover"),
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ENDPOINTS)
async def test_every_endpoint_sends_the_note(
    gateway: Any, tokens: dict[str, str], path: str
) -> None:
    """Both handshakes carry the caller's own note on every endpoint."""
    server, client = gateway
    for connect in (_initialize, _discover):
        for label, note in NOTES.items():
            response = await connect(client, path, tokens[label])
            assert response.status_code == 200, response.text
            result = rpc(response)["result"]
            if note is None:
                # Absent, not null or empty: exactly today's response.
                assert "instructions" not in result
            else:
                assert result["instructions"] == note
    assert server.instructions is None


class _Overlap(Middleware):
    """Hold every handshake until all of them have started."""

    def __init__(self, expected: int) -> None:
        self._barrier = asyncio.Barrier(expected)

    async def on_initialize(
        self, context: MiddlewareContext[Any], call_next: CallNext[Any, Any]
    ) -> Any:
        """Meet the other callers both before and after the result is built."""
        await asyncio.wait_for(self._barrier.wait(), 20)
        result = await call_next(context)
        await asyncio.wait_for(self._barrier.wait(), 20)
        return result


@pytest.mark.asyncio
async def test_concurrent_connections_keep_their_own_note(
    gateway: Any, tokens: dict[str, str]
) -> None:
    """Accounts connecting at the same moment never see each other's note."""
    server, client = gateway
    labels = list(NOTES) * 5
    server.add_middleware(_Overlap(len(labels)))
    responses = await asyncio.gather(
        *(_initialize(client, "/mcp", tokens[label]) for label in labels)
    )
    received = [rpc(response)["result"].get("instructions") for response in responses]
    assert received == [NOTES[label] for label in labels]
    assert server.instructions is None


@pytest.mark.asyncio
@pytest.mark.parametrize("token", [None, "not-a-token"])
async def test_unauthenticated_callers_get_no_note(
    gateway: Any, tokens: dict[str, str], token: str | None
) -> None:
    """A refused caller learns nothing, even right after an accepted one."""
    _, client = gateway
    assert "Archive" in (await _initialize(client, "/mcp", tokens["first"])).text
    response = await _initialize(client, "/mcp", token)
    assert response.status_code == 401
    assert "instructions" not in response.text
    assert not any(note in response.text for note in NOTES.values() if note)


@pytest.mark.asyncio
async def test_discovery_listing_carries_the_note(
    gateway: Any, tokens: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """``search_tools`` repeats the note for clients that ignore instructions."""
    server, client = gateway
    monkeypatch.setattr(
        dynamic_fastmcp.FastMCP,
        "list_tools",
        AsyncMock(return_value=[Tool(name="example", parameters={})]),
    )
    today = {tool.name: tool.description for tool in discovery_tools()}
    for label, note in NOTES.items():
        response = await client.post(
            "/mcp/v1/discovery",
            headers={
                **headers("tools/list"),
                "Authorization": f"Bearer {tokens[label]}",
            },
            json=message("tools/list"),
        )
        found = {t["name"]: t["description"] for t in rpc(response)["result"]["tools"]}
        assert found["call_tool"] == today["call_tool"]
        if note is None:
            assert found == today
        else:
            assert found["search_tools"].startswith(
                (today["search_tools"] or "").rstrip()
            )
            assert found["search_tools"].endswith(note)
    assert {tool.name: tool.description for tool in discovery_tools()} == today
