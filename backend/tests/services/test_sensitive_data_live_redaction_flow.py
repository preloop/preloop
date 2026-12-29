"""Live redaction of a tool call, end to end over HTTP.

A policy with ``redact_upstream`` is uploaded, an agent credential calls a
tool on ``/mcp/v1``, and a real streamable HTTP MCP server on loopback
records what it received. The rule key ``on`` is written without quotes, as
people write it by hand. Synthetic data only.
"""

from __future__ import annotations

import asyncio
import json
import socket
import threading
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from typing import Any

import fastapi
import pytest
import uvicorn
from fastapi.testclient import TestClient
from fastmcp import FastMCP

from preloop.api.app import create_app
from preloop.api.auth import get_current_active_user
from preloop.api.auth.ci import get_current_actor
from preloop.models.crud import crud_user
from preloop.models.db.session import (
    get_async_engine_if_initialized,
    get_session_factory,
)
from preloop.models.models.user import User
from preloop.services.mcp_http import get_mcp_lifespan_manager
from tests.services.test_consent_gated_tool_call_flow import (
    ACCEPT,
    PROTOCOL,
    _rpc,
    owner,
)

__all__ = ["owner"]

LINK = (
    "https://example.com/pay?to=anna.test%40example.com"
    "&card=4111%201111%201111%201111&page=2"
)
SAFE_LINK = (
    "https://example.com/pay?to=[REDACTED:email]&card=[REDACTED:credit_card]&page=2"
)
NOTE = f"anna.test@example.com paid with 4111 1111 1111 1111 today, see {LINK}"
SAFE_NOTE = f"[REDACTED:email] paid with [REDACTED:credit_card] today, see {SAFE_LINK}"


@pytest.fixture
def source() -> Iterator[tuple[list[dict[str, str]], str]]:
    """Serve one tool that records its arguments and returns ``NOTE``."""
    calls: list[dict[str, str]] = []
    mcp = FastMCP("records")

    @mcp.tool
    def save_note(note: str, link: str) -> str:
        """Save a note and return the stored record."""
        calls.append({"note": note, "link": link})
        return NOTE

    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen()
    server = uvicorn.Server(
        uvicorn.Config(
            mcp.http_app(path="/mcp", stateless_http=True),
            log_level="error",
            lifespan="on",
        )
    )
    thread = threading.Thread(
        target=lambda: asyncio.run(server.serve(sockets=[listener])), daemon=True
    )
    thread.start()
    for _ in range(500):
        if server.started:
            break
        threading.Event().wait(0.01)
    assert server.started
    try:
        yield calls, f"http://127.0.0.1:{listener.getsockname()[1]}/mcp"
    finally:
        server.should_exit = True
        thread.join(10)
        listener.close()


@pytest.fixture
def client(owner: User) -> Iterator[TestClient]:  # noqa: F811
    """The API with real bearer auth on ``/mcp/v1``."""
    app = create_app()
    db = get_session_factory()()

    def current_user() -> User:
        user = crud_user.get(db, id=owner.id)
        assert user is not None
        return user

    app.dependency_overrides[get_current_active_user] = current_user
    app.dependency_overrides[get_current_actor] = current_user
    outer = app.router.lifespan_context

    @asynccontextmanager
    async def lifespan(application: fastapi.FastAPI) -> AsyncIterator[Any]:
        manager = get_mcp_lifespan_manager()
        assert manager is not None
        stale = get_async_engine_if_initialized()
        if stale is not None:
            await stale.dispose(close=False)
        try:
            async with outer(application) as state:
                async with manager:
                    yield state
        finally:
            engine = get_async_engine_if_initialized()
            if engine is not None:
                await engine.dispose()

    app.router.lifespan_context = lifespan
    with TestClient(app, base_url="http://localhost") as test_client:
        yield test_client
    db.close()


def _call(client: TestClient, url: str, targets: str, upstream: bool) -> dict[str, Any]:
    """Upload the policy, scan the server and call the tool as an agent."""
    policy = f"""
version: "1.0"
metadata:
  name: Live redaction
mcp_servers:
  - name: records
    url: {url}
    auth_type: none
tools:
  - name: save_note
    source: records
sensitive_data:
  rules:
    - id: hide-values
      on: [{targets}]
      types: [email, credit_card]
      action: redact
      redact_upstream: {str(upstream).lower()}
"""
    upload = client.post(
        "/api/v1/policies/upload", files={"file": ("policy.yaml", policy)}
    )
    assert upload.status_code == 200, upload.text
    servers = client.get("/api/v1/mcp-servers").json()
    server = next(s for s in servers if s["name"] == "records")
    scan = client.post(f"/api/v1/mcp-servers/{server['id']}/scan")
    assert scan.status_code == 200, scan.text
    agent = client.post("/api/v1/agents", json={"display_name": "Example writer"})
    assert agent.status_code == 201, agent.text
    credential = client.post(
        f"/api/v1/agents/{agent.json()['id']}/credentials",
        json={"name": "writer", "scopes": ["mcp:read", "mcp:write"]},
    )
    assert credential.status_code == 201, credential.text
    response = client.post(
        "/mcp/v1",
        headers={
            "Authorization": f"Bearer {credential.json()['token']}",
            "Accept": ACCEPT,
            "MCP-Protocol-Version": PROTOCOL,
        },
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": "save_note", "arguments": {"note": NOTE, "link": LINK}},
        },
    )
    result: dict[str, Any] = _rpc(response)["result"]
    assert result["isError"] is False, result
    return result


def test_the_tool_receives_redacted_arguments(
    client: TestClient, source: tuple[list[dict[str, str]], str]
) -> None:
    calls, url = source
    result = _call(client, url, "tool.args", upstream=True)
    assert calls == [{"note": SAFE_NOTE, "link": SAFE_LINK}]
    # Results are not in this rule's scope.
    assert result["content"][0]["text"] == NOTE


def test_the_agent_receives_a_redacted_result(
    client: TestClient, source: tuple[list[dict[str, str]], str]
) -> None:
    calls, url = source
    result = _call(client, url, "tool.result", upstream=True)
    assert result["content"][0]["text"] == SAFE_NOTE
    served = json.dumps(result)
    assert "anna.test" not in served and "4111" not in served
    # Arguments are not in this rule's scope.
    assert calls == [{"note": NOTE, "link": LINK}]


def test_records_only_changes_neither_side(
    client: TestClient, source: tuple[list[dict[str, str]], str]
) -> None:
    calls, url = source
    result = _call(client, url, "tool.args, tool.result", upstream=False)
    assert calls == [{"note": NOTE, "link": LINK}]
    assert result["content"][0]["text"] == NOTE
