"""A held scope refusal retries with the bearer token current at the decision.

The upstream-scope hand-off holds a call the upstream refused with
``insufficient_scope``, opens an approval and, once it is approved, retries
the call exactly once. A client may replace the server's bearer token through
``PUT /api/v1/mcp-servers/{id}`` while the approval is open. These tests run
that sequence against a real streamable-HTTP MCP stub on a local port, a stub
RFC 7662 introspection endpoint, the real PUT endpoint and the real token
decision endpoint, and assert what the stub and the introspection endpoint
actually received.
"""

from __future__ import annotations

import asyncio
import json
import socket
import threading
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from contextlib import asynccontextmanager
from typing import Any
from unittest.mock import AsyncMock, MagicMock
from urllib.parse import parse_qs

import httpx
import pytest
import uvicorn
from fastmcp import FastMCP

from preloop.services.dynamic_mcp_server import UserContext
from tests.services.test_proxied_tool_error_audit import _setup

pytestmark = pytest.mark.asyncio

OLD_TOKEN = "token-before-replacement"
NEW_TOKEN = "token-after-replacement"
INACTIVE_TOKEN = "token-introspected-inactive"
# Tokens the stub upstream accepts for tools/call; every other bearer gets a
# 403 insufficient_scope challenge.
GRANTED = {NEW_TOKEN, INACTIVE_TOKEN}
ACTIVE = {OLD_TOKEN, NEW_TOKEN}
INTROSPECTION_URL = "https://auth.example.com/oauth2/introspect"
REFERENCE = "consent-example"


class _StubUpstream:
    """Streamable-HTTP MCP server that refuses tools/call without a grant."""

    def __init__(self) -> None:
        self.tool_call_tokens: list[str] = []
        stub = FastMCP("scope-stub")

        @stub.tool(name="safe_tool")
        def safe_tool(ok: str = "") -> str:
            """Return a fixed record."""
            return "approved read"

        inner = stub.http_app(path="/mcp")

        async def app(scope: dict[str, Any], receive: Any, send: Any) -> None:
            if scope["type"] != "http" or scope["method"] != "POST":
                await inner(scope, receive, send)
                return
            chunks: list[bytes] = []
            more = True
            while more:
                message = await receive()
                chunks.append(message.get("body", b""))
                more = message.get("more_body", False)
            body = b"".join(chunks)
            try:
                method = json.loads(body).get("method")
            except (ValueError, AttributeError):
                method = None
            if method == "tools/call":
                headers = dict(scope["headers"])
                bearer = headers.get(b"authorization", b"").decode()
                token = bearer.removeprefix("Bearer ")
                self.tool_call_tokens.append(token)
                if token not in GRANTED:
                    await send(
                        {
                            "type": "http.response.start",
                            "status": 403,
                            "headers": [
                                (b"content-type", b"application/json"),
                                (
                                    b"www-authenticate",
                                    b'Bearer error="insufficient_scope", '
                                    b'scope="records:read"',
                                ),
                            ],
                        }
                    )
                    await send(
                        {
                            "type": "http.response.body",
                            "body": b'{"error":"insufficient_scope"}',
                        }
                    )
                    return
            replayed = False

            async def replay() -> dict[str, Any]:
                nonlocal replayed
                if replayed:
                    message: dict[str, Any] = await receive()
                    return message
                replayed = True
                return {"type": "http.request", "body": body, "more_body": False}

            await inner(scope, replay, send)

        self.app = app
        self.inner = inner


@pytest.fixture
def stub_upstream() -> Iterator[tuple[_StubUpstream, str]]:
    """Serve the stub MCP server on a free loopback port for one test."""
    stub = _StubUpstream()
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]

    @asynccontextmanager
    async def lifespan(app: Any) -> AsyncIterator[None]:
        async with stub.inner.lifespan(app):
            yield

    async def asgi(scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] == "lifespan":
            await stub.inner(scope, receive, send)
            return
        await stub.app(scope, receive, send)

    server = uvicorn.Server(
        uvicorn.Config(asgi, host="127.0.0.1", port=port, log_level="warning")
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started:
        if time.monotonic() > deadline:
            raise RuntimeError("stub MCP server did not start")
        time.sleep(0.05)
    try:
        yield stub, f"http://127.0.0.1:{port}/mcp"
    finally:
        server.should_exit = True
        thread.join(timeout=10)


@pytest.fixture
def introspected(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Answer RFC 7662 introspection locally and record each token asked about."""
    from preloop.services.grant_introspection import grant_introspector

    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == INTROSPECTION_URL
        token = parse_qs(request.content.decode())["token"][0]
        seen.append(token)
        if token not in ACTIVE:
            return httpx.Response(200, json={"active": False})
        return httpx.Response(
            200, json={"active": True, "scope": "records:read", "sub": "agent-1"}
        )

    def factory(**kwargs: Any) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(grant_introspector, "_client_factory", factory)
    monkeypatch.setattr(grant_introspector, "_cache", type(grant_introspector._cache)())
    return seen


def _bridge(db_session: Any) -> Callable[[], Any]:
    """Route the async session helper onto the test's transactional session."""
    bridge = MagicMock()
    bridge.add.side_effect = db_session.add
    for name in ("execute", "scalar", "flush", "commit", "refresh", "rollback", "get"):
        setattr(bridge, name, AsyncMock(side_effect=getattr(db_session, name)))
    bridge.run_sync = AsyncMock(side_effect=lambda fn: fn(db_session))
    bridge.close = AsyncMock()

    @asynccontextmanager
    async def session() -> AsyncIterator[Any]:
        yield bridge

    return session


async def _run_handoff(
    *,
    monkeypatch: pytest.MonkeyPatch,
    db_session: Any,
    test_user: Any,
    client: Any,
    upstream_url: str,
    while_pending: Callable[[Any, str], Awaitable[None]],
) -> tuple[Any, Any]:
    """Call the proxied tool and run ``while_pending`` while the approval waits.

    Returns:
        The MCP tool result and the approval request row.
    """
    from preloop.api.endpoints import public_approval
    from preloop.models import models
    from preloop.models.crud import (
        crud_approval_workflow,
        crud_mcp_server,
        crud_tool_configuration,
    )
    from preloop.models.schemas.tool_configuration import (
        ApprovalWorkflowCreate,
        ToolConfigurationCreate,
    )
    from preloop.services import approval_helper
    from preloop.services.approval_service import ApprovalService
    from preloop.services.mcp_client_pool import MCPClientPool

    account_id = str(test_user.account_id)
    user_context = UserContext(
        user_id=str(test_user.id),
        account_id=account_id,
        username="testuser",
        has_tracker=True,
        enabled_default_tools=[],
        enabled_proxied_tools=[],
    )
    workflow = crud_approval_workflow.create(
        db_session,
        account_id=account_id,
        obj_in=ApprovalWorkflowCreate.model_validate(
            {
                "name": "Scope consent",
                "account_id": account_id,
                "approval_type": "manual",
                "approver_user_ids": [str(test_user.id)],
                "timeout_seconds": 300,
            }
        ),
    )
    crud_tool_configuration.create(
        db_session,
        config_in=ToolConfigurationCreate.model_validate(
            {
                "account_id": account_id,
                "tool_name": "safe_tool",
                "tool_source": "mcp",
                "is_enabled": True,
            }
        ),
    )
    created = client.post(
        "/api/v1/mcp-servers",
        json={
            "name": "scope-stub",
            "url": upstream_url,
            "transport": "http-streaming",
            "auth_type": "bearer",
            "auth_config": {
                "token": OLD_TOKEN,
                "on_insufficient_scope": "request_approval",
                "approval_workflow": str(workflow.id),
                "introspection": {
                    "endpoint": INTROSPECTION_URL,
                    "client_id": "gateway-example",
                    "client_secret": "introspection-secret-example",
                },
            },
        },
    )
    assert created.status_code == 201, created.text
    server_id = created.json()["id"]

    real_require = approval_helper.require_approval
    real_get = crud_mcp_server.get
    mcp, _, _, _ = _setup(monkeypatch, user_context)
    mod = "preloop.services.dynamic_fastmcp"
    # _setup stubs the server row; this test reads the real one the API wrote.
    monkeypatch.setattr(crud_mcp_server, "get", real_get)
    # Setup, revalidation after approval and the last check inside the SDK
    # must all see the API writes held in this test's outer transaction.
    real_visible = crud_mcp_server.get_visible
    monkeypatch.setattr(
        crud_mcp_server,
        "get_visible",
        lambda db, *, id, account_id: real_visible(
            db_session, id=id, account_id=account_id
        ),
    )

    def resolve(db: Any, account: str, tool_name: str, caller: UserContext) -> Any:
        return crud_mcp_server.get(db_session, id=server_id, account_id=account)

    pool = MCPClientPool()
    monkeypatch.setattr(f"{mod}._resolve_proxied_tool_server", resolve)
    monkeypatch.setattr(f"{mod}.get_mcp_client_pool", lambda: pool)
    monkeypatch.setattr(
        "preloop.services.mcp_client_pool.get_mcp_client_pool", lambda: pool
    )
    # The generated wrapper captures the client pool when it is built, so
    # build it again now that the pool is the real one.
    mcp.tool()(
        mcp._create_proxied_tool_wrapper(
            tool_name="safe_tool",
            account_id=account_id,
            description="Safe tool",
            input_schema={"properties": {"ok": {"type": "string"}}},
        )
    )
    mcp._proxied_tool_servers["safe_tool"] = server_id

    session = _bridge(db_session)
    monkeypatch.setattr("preloop.models.db.session.get_async_db_session", session)
    monkeypatch.setattr(public_approval, "get_async_db_session", session)
    for name in (
        "_broadcast_approval_update",
        "_broadcast_pending",
        "_enqueue_approval_webhook",
        "_release_parked_executions",
        "_audit_notification_result",
        "_enqueue_lifecycle",
        "send_notifications",
    ):
        monkeypatch.setattr(ApprovalService, name, AsyncMock())
    monkeypatch.setattr(
        ApprovalService, "_resolve_bypass", AsyncMock(return_value=None)
    )
    monkeypatch.setattr(
        "preloop.services.chat_worker.enqueue_approval_notifications", lambda *a: 0
    )

    acted: list[bool] = []
    failures: list[BaseException] = []

    async def gated(**kwargs: Any) -> tuple[bool, str | None]:
        async def progress(**_: Any) -> None:
            # First reported right before the in-process wait begins, when
            # the approval row exists and is pending; later reports are
            # periodic wait updates.
            if acted:
                return
            acted.append(True)
            request = (
                db_session.query(models.ApprovalRequest)
                .filter_by(account_id=test_user.account_id)
                .one()
            )
            try:
                assert request.status == "pending"
                await while_pending(request, server_id)
            except BaseException as exc:
                # require_approval swallows progress errors; surface them.
                failures.append(exc)
                raise

        ctx = MagicMock()
        ctx.report_progress = AsyncMock(side_effect=progress)
        kwargs["ctx"] = ctx
        return await real_require(**kwargs)

    monkeypatch.setattr(approval_helper, "require_approval", gated)
    call = asyncio.ensure_future(mcp.call_tool("safe_tool", {"ok": "yes"}))
    try:
        result = await asyncio.wait_for(asyncio.shield(call), 30)
    finally:
        if failures:
            call.cancel()
            raise failures[0]
    request = (
        db_session.query(models.ApprovalRequest)
        .filter_by(account_id=test_user.account_id)
        .one()
    )
    db_session.refresh(request)
    return result, request


def _replace_token(client: Any, server_id: str, token: str) -> None:
    """Replace only the bearer token, keeping every other stored auth key.

    ``auth_config`` on PUT replaces the stored object, so a client sends back
    what GET returned (secrets come back as the redaction marker, which keeps
    the stored value) with the new token.
    """
    current = client.get(f"/api/v1/mcp-servers/{server_id}")
    assert current.status_code == 200, current.text
    auth_config = dict(current.json()["auth_config"])
    auth_config["token"] = token
    response = client.put(
        f"/api/v1/mcp-servers/{server_id}", json={"auth_config": auth_config}
    )
    assert response.status_code == 200, response.text


def _approve(client: Any, request: Any) -> None:
    """Decide through the token decision route with a structured result."""
    response = client.post(
        f"/approval/{request.id}/decide",
        params={"token": request.approval_token},
        json={
            "action": "approve",
            "result": {
                "external_reference": REFERENCE,
                "grant_reference": "grant-example",
            },
        },
    )
    assert response.status_code == 200, response.text


async def test_token_replaced_before_decision_is_used_for_the_retry(
    monkeypatch: pytest.MonkeyPatch,
    db_session: Any,
    test_user: Any,
    client: Any,
    stub_upstream: tuple[_StubUpstream, str],
    introspected: list[str],
) -> None:
    """protects=the approved retry sends the token stored at decision time;
    fails_when=the retry reuses the dispatch snapshot or skips re-introspection;
    no_claim=approval notifications and live broadcasts are mocked.
    """
    stub, url = stub_upstream

    async def replace_then_approve(request: Any, server_id: str) -> None:
        _replace_token(client, server_id, NEW_TOKEN)
        _approve(client, request)

    result, request = await _run_handoff(
        monkeypatch=monkeypatch,
        db_session=db_session,
        test_user=test_user,
        client=client,
        upstream_url=url,
        while_pending=replace_then_approve,
    )

    assert result.is_error is False, result
    assert result.content[0].text == "approved read"
    assert stub.tool_call_tokens == [OLD_TOKEN, NEW_TOKEN]
    # The retry re-introspected the replaced token instead of trusting the
    # grant checked for the original dispatch.
    assert introspected == [OLD_TOKEN, NEW_TOKEN]
    assert request.status == "approved"
    assert request.rule_context["source"] == "upstream_scope_refusal"


async def test_decision_without_replacement_retries_with_the_old_token(
    monkeypatch: pytest.MonkeyPatch,
    db_session: Any,
    test_user: Any,
    client: Any,
    stub_upstream: tuple[_StubUpstream, str],
    introspected: list[str],
) -> None:
    """protects=an approval alone does not widen a refused grant;
    fails_when=the retry is skipped, repeated or reported as success;
    no_claim=approval notifications and live broadcasts are mocked.
    """
    stub, url = stub_upstream
    server: dict[str, str] = {}

    async def approve_only(request: Any, server_id: str) -> None:
        server["id"] = server_id
        _approve(client, request)

    result, _ = await _run_handoff(
        monkeypatch=monkeypatch,
        db_session=db_session,
        test_user=test_user,
        client=client,
        upstream_url=url,
        while_pending=approve_only,
    )
    # Replacing the token after the retry ran changes nothing for this call.
    _replace_token(client, server["id"], NEW_TOKEN)

    assert result.is_error is True
    assert "External approval approved but retry refused" in result.content[0].text
    assert stub.tool_call_tokens == [OLD_TOKEN, OLD_TOKEN]
    assert introspected == [OLD_TOKEN, OLD_TOKEN]


async def test_replacement_with_an_inactive_grant_is_refused_before_retry(
    monkeypatch: pytest.MonkeyPatch,
    db_session: Any,
    test_user: Any,
    client: Any,
    stub_upstream: tuple[_StubUpstream, str],
    introspected: list[str],
) -> None:
    """protects=a replaced token is introspected before it reaches the upstream;
    fails_when=an inactive grant is forwarded because the upstream would take it;
    no_claim=approval notifications and live broadcasts are mocked.
    """
    stub, url = stub_upstream

    async def replace_then_approve(request: Any, server_id: str) -> None:
        _replace_token(client, server_id, INACTIVE_TOKEN)
        _approve(client, request)

    result, _ = await _run_handoff(
        monkeypatch=monkeypatch,
        db_session=db_session,
        test_user=test_user,
        client=client,
        upstream_url=url,
        while_pending=replace_then_approve,
    )

    assert result.is_error is True
    assert "External approval approved but grant refused" in result.content[0].text
    # The stub would have accepted this token; introspection stopped it.
    assert stub.tool_call_tokens == [OLD_TOKEN]
    assert introspected == [OLD_TOKEN, INACTIVE_TOKEN]
