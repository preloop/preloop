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
from typing import Annotated, Any

import fastapi
import pytest
import uvicorn
from fastapi.testclient import TestClient
from fastmcp import FastMCP
from pydantic import Field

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


Recipient = Annotated[str, Field(min_length=1)]


@pytest.fixture
def source() -> Iterator[tuple[list[dict[str, Any]], str]]:
    """Serve synthetic lookup, delivery and note tools over loopback HTTP."""
    calls: list[dict[str, Any]] = []
    mcp = FastMCP("records")

    @mcp.tool
    def save_note(note: str, link: str) -> str:
        """Save a note and return the stored record."""
        calls.append({"note": note, "link": link})
        return NOTE

    @mcp.tool
    def lookup() -> dict[str, str]:
        """Return two addresses and an encoded copy of the first."""
        return {
            "email": "jane@example.com",
            "link": "jane%40example.com",
            "other": "other@example.com",
        }

    @mcp.tool
    def send(email: str, body: str) -> str:
        """Record a delivery and echo its address."""
        calls.append({"email": email, "body": body})
        return f"Delivered to {email}"

    @mcp.tool(name="send-email")
    def send_email(
        to: list[Recipient],
        cc: list[Recipient],
        bcc: list[Recipient],
        replyTo: list[Recipient],  # noqa: N803 - upstream schema spelling
        subject: str,
    ) -> str:
        """Record the exact arguments sent to the mail provider."""
        calls.append(
            {"to": to, "cc": cc, "bcc": bcc, "replyTo": replyTo, "subject": subject}
        )
        return "Sent"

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
    client: TestClient, source: tuple[list[dict[str, Any]], str]
) -> None:
    calls, url = source
    result = _call(client, url, "tool.args", upstream=True)
    assert calls == [{"note": SAFE_NOTE, "link": SAFE_LINK}]
    # Results are not in this rule's scope.
    assert result["content"][0]["text"] == NOTE


def test_the_agent_receives_a_redacted_result(
    client: TestClient, source: tuple[list[dict[str, Any]], str]
) -> None:
    calls, url = source
    result = _call(client, url, "tool.result", upstream=True)
    assert result["content"][0]["text"] == SAFE_NOTE
    served = json.dumps(result)
    assert "anna.test" not in served and "4111" not in served
    # Arguments are not in this rule's scope.
    assert calls == [{"note": NOTE, "link": LINK}]


def test_records_only_changes_neither_side(
    client: TestClient, source: tuple[list[dict[str, Any]], str]
) -> None:
    calls, url = source
    result = _call(client, url, "tool.args, tool.result", upstream=False)
    assert calls == [{"note": NOTE, "link": LINK}]
    assert result["content"][0]["text"] == NOTE


def test_scoped_delivery(
    client: TestClient,
    source: tuple[list[dict[str, Any]], str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Only the intended recipient argument can consume a live handle."""
    from copy import copy

    from preloop.services.sensitive_data import placeholders

    calls, url = source
    configure_delivery(client, url)
    agent = client.post("/api/v1/agents", json={"display_name": "Example sender"})
    credential = client.post(
        f"/api/v1/agents/{agent.json()['id']}/credentials",
        json={"name": "sender", "scopes": ["mcp:read", "mcp:write"]},
    )

    def call(name: str, **args: Any) -> dict[str, Any]:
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
                "params": {"name": name, "arguments": args},
            },
        )
        result: dict[str, Any] = _rpc(response)["result"]
        return result

    assert call("lookup")["structuredContent"]["email"].startswith("[email_")
    # Simulate authenticated runtime metadata without creating an execution.
    original = placeholders.scope_for
    session = "one"

    def scoped(caller: Any, db: Any) -> Any:
        bound = copy(caller)
        bound.runtime_session_id = session
        return original(bound, db)

    monkeypatch.setattr(placeholders, "scope_for", scoped)
    result = call("lookup")
    token = result["structuredContent"]["email"]
    assert token.startswith("[email_") and "jane" not in json.dumps(result)
    assert token == result["structuredContent"]["link"]
    assert token in result["content"][0]["text"]
    assert token == call("lookup")["structuredContent"]["email"]
    assert call("send", email=token, body="blocked")["isError"]
    assert calls == []
    sent = call("send", email=token, body=token)
    assert not sent["isError"] and "jane" not in json.dumps(sent)
    assert calls == [{"email": "jane@example.com", "body": token}]
    assert not call("save_note", note=token, link="link")["isError"]
    assert calls[-1]["note"] == token
    second = result["structuredContent"]["other"]
    assert second.startswith("[email_") and second != token
    mail = {
        "to": [token, second, "literal@example.com"],
        "cc": [second],
        "bcc": [token],
        "replyTo": [second],
        "subject": token,
    }
    refused = call("send-email", **{**mail, "to": ["prefix " + token]})
    assert refused["isError"] and "whole email placeholder" in json.dumps(refused)
    assert token not in json.dumps(refused)
    assert len(calls) == 2
    delivered = call("send-email", **mail)
    assert not delivered["isError"], delivered
    assert calls[-1] == {
        "to": ["jane@example.com", "other@example.com", "[REDACTED:email]"],
        "cc": ["other@example.com"],
        "bcc": ["jane@example.com"],
        "replyTo": ["other@example.com"],
        "subject": token,
    }
    session = "two"
    assert call("send", email=token, body="test")["isError"]
    session = "one"
    now = placeholders.time()
    monkeypatch.setattr(placeholders, "time", lambda: now + 3601)
    expired = call("send", email=token, body="test")
    assert expired["isError"] and "expired" in json.dumps(expired)
    assert len(calls) == 3


def configure_delivery(client: TestClient, url: str, ttl: int = 3600) -> None:
    """Load live mail policy and scan the synthetic source."""
    policy = f"""
version: "1.0"
metadata:
  name: Private delivery
mcp_servers:
  - name: records
    url: {url}
    auth_type: none
tools:
  - {{name: lookup, source: records}}
  - {{name: send-email, source: records}}
  - {{name: send, source: records}}
  - {{name: save_note, source: records}}
sensitive_data:
  placeholder_ttl_seconds: {ttl}
  rules:
    - id: private
      on: [tool.result, tool.args]
      types: [email]
      action: redact
      redact_upstream: true
      restore_to:
        - {{server: records, tool: send, arguments: [email]}}
        - server: records
          tool: send-email
          arguments: ["to[]", "cc[]", "bcc[]", "replyTo[]"]
    - id: block-delivery
      on: [tool.args]
      scope: {{tools: [send]}}
      condition: "args.body == 'blocked' && args.email.endsWith('@example.com')"
      action: deny
"""
    uploaded = client.post(
        "/api/v1/policies/upload", files={"file": ("policy.yaml", policy)}
    )
    assert uploaded.status_code == 200, uploaded.text
    rows = client.get("/api/v1/policies/sensitive-data/directory").json()["items"]
    private = next(row for row in rows if row["name"] == "private")
    assert private["restore_to"] == [
        {"server": "records", "tool": "send", "arguments": ["email"]},
        {
            "server": "records",
            "tool": "send-email",
            "arguments": ["to[]", "cc[]", "bcc[]", "replyTo[]"],
        },
    ]
    servers = client.get("/api/v1/mcp-servers").json()
    server = next(s for s in servers if s["name"] == "records")
    assert client.post(f"/api/v1/mcp-servers/{server['id']}/scan").status_code == 200


def _serve(listener: socket.socket) -> None:
    """Serve the real MCP middleware without starting background services."""
    app = create_app()
    app.router.lifespan_context = lambda _: get_mcp_lifespan_manager()
    uvicorn.Server(uvicorn.Config(app, lifespan="on", log_level="error")).run(
        sockets=[listener]
    )


def test_recipient_warnings(
    client: TestClient, source: tuple[list[dict[str, Any]], str]
) -> None:
    """Preview and save diagnose the same paths without blocking a future scan."""
    _, url = source
    policy = """
version: "1.0"
metadata: {name: Delivery}
sensitive_data:
  rules:
    - id: deliver
      on: [tool.result]
      types: [email]
      action: redact
      redact_upstream: true
      restore_to:
        - server: records
          tool: send-email
          arguments: ["to[]", subject, cc, missing]
        - server: records
          tool: unknown
          arguments: ["to[]"]
"""

    def post(endpoint: str) -> list[str]:
        response = client.post(
            f"/api/v1/policies/{endpoint}", files={"file": ("policy.yaml", policy)}
        )
        assert response.status_code == 200
        messages: list[str] = response.json()["warnings"]
        return messages

    unavailable = post("validate")
    assert len(unavailable) == 5
    assert all("tool list unavailable" in message for message in unavailable)
    assert post("upload") == unavailable
    configure_delivery(client, url)
    warnings = post("validate")
    assert len(warnings) == 4
    for path, reason in (
        ("subject", "free-text"),
        ("cc", "array"),
        ("missing", "unknown path"),
    ):
        message = next(w for w in warnings if f"'{path}'" in w)
        assert reason in message.lower()
        assert all(p in message for p in ("to[]", "cc[]", "bcc[]", "replyTo[]"))
    assert any("unknown tool" in w.lower() and "send-email" in w for w in warnings)
    for endpoint in ("review", "diff"):
        assert post(endpoint) == warnings
    files = {"file": ("policy.yaml", policy)}
    revision = client.post("/api/v1/policies/review", files=files).json()["revision"]
    saved = client.post(
        "/api/v1/policies/apply-reviewed",
        files=files,
        data={"expected_revision": revision},
    )
    assert saved.status_code == 200
    assert saved.json()["warning_messages"] == warnings
    assert post("upload") == warnings
