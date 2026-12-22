"""Real SDK sessions against deterministic modern and legacy HTTP peers."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

import httpx2 as httpx
import pytest
from mcp import MCPError, types

from preloop.services import mcp_client_pool
from preloop.services.mcp_client_pool import (
    MCPClient,
    MCPToolOutcomeUnknownError,
    MCPAuthenticationError,
)

MODERN = "2026-07-28"
LEGACY = ("2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25")


@dataclass
class Peer:
    version: str = MODERN
    probe_status: int | None = None
    probe_error: int | None = None
    supported: list[str] = field(default_factory=lambda: [MODERN])
    call_status: int = 200
    call_error: int | None = None
    calls: list[tuple[str, dict, dict]] = field(default_factory=list)

    def respond(self, request: httpx.Request) -> httpx.Response:
        if request.method != "POST":
            self.calls.append((request.method, {}, dict(request.headers)))
            return httpx.Response(405 if request.method == "GET" else 200)
        body = json.loads(request.content)
        method = body["method"]
        self.calls.append((method, body, dict(request.headers)))
        if method == "server/discover":
            status = self.probe_status or (200 if self.version == MODERN else 400)
            if status != 200 or self.probe_error is not None:
                if self.probe_error is None:
                    return httpx.Response(status, text="Initialization required")
                return httpx.Response(
                    status,
                    json={
                        "jsonrpc": "2.0",
                        "id": body["id"],
                        "error": {
                            "code": self.probe_error,
                            "message": "Probe rejected",
                            "data": {"requested": MODERN, "supported": self.supported},
                        },
                    },
                )
            result = types.DiscoverResult(
                supported_versions=[MODERN],
                capabilities=types.ServerCapabilities(tools=types.ToolsCapability()),
            ).model_dump(by_alias=True, exclude_none=True)
        elif method == "initialize":
            result = {
                "protocolVersion": self.version,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "legacy-peer", "version": "1"},
            }
            return httpx.Response(
                200,
                headers={"Mcp-Session-Id": "synthetic-session"},
                json={"jsonrpc": "2.0", "id": body["id"], "result": result},
            )
        elif method == "notifications/initialized":
            return httpx.Response(202)
        elif method == "tools/list":
            result = types.ListToolsResult(
                tools=[
                    types.Tool(
                        name="echo",
                        input_schema={
                            "type": "object",
                            "properties": {
                                "region": {"type": "string", "x-mcp-header": "Region"}
                            },
                        },
                    )
                ]
            ).model_dump(by_alias=True, exclude_none=True)
        elif method == "tools/call":
            if self.call_status != 200:
                return httpx.Response(
                    self.call_status,
                    headers={"Location": "http://example.com/redirect"},
                )
            if self.call_error is not None:
                return httpx.Response(
                    400,
                    json={
                        "jsonrpc": "2.0",
                        "id": body["id"],
                        "error": {
                            "code": self.call_error,
                            "message": "Header mismatch",
                        },
                    },
                )
            result = types.CallToolResult(
                content=[types.TextContent(type="text", text="done")],
                structured_content={"done": True},
            ).model_dump(by_alias=True, exclude_none=True)
        else:
            raise AssertionError(method)
        return httpx.Response(
            200, json={"jsonrpc": "2.0", "id": body["id"], "result": result}
        )

    @property
    def methods(self) -> list[str]:
        return [method for method, _, _ in self.calls]


def install_peer(monkeypatch: pytest.MonkeyPatch, peer: Peer) -> MCPClient:
    def create_client(
        *,
        headers: dict,
        timeout: httpx.Timeout,
        auth: httpx.Auth | None,
        response_policy: Any,
    ) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            transport=httpx.MockTransport(peer.respond),
            headers=headers,
            timeout=timeout,
            auth=auth,
            event_hooks={"response": [response_policy.on_response]},
        )

    monkeypatch.setattr(
        mcp_client_pool, "create_streamable_mcp_http_client", create_client
    )
    return MCPClient(
        "http://example.com/mcp",
        auth_type="bearer",
        auth_config={"token": "synthetic-token"},
    )


@pytest.mark.asyncio
async def test_list_tools_on_query_selected_transport(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The provider selects the tool list using the query on every MCP request."""

    class SplitPeer(Peer):
        def respond(self, request: httpx.Request) -> httpx.Response:
            if request.url.params.get("split_writes") != "true":
                return httpx.Response(404)
            return super().respond(request)

    peer = SplitPeer()
    default = install_peer(monkeypatch, peer)
    split = MCPClient(default.url + "?split_writes=true")
    assert split.config_fingerprint != default.config_fingerprint
    await split.connect()
    assert [tool.name for tool in await split.list_tools()] == ["echo"]
    assert "tools/list" in peer.methods


@pytest.mark.asyncio
async def test_modern_peer_uses_discovery_and_per_request_headers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    peer = Peer()
    client = install_peer(monkeypatch, peer)
    await client.connect()
    tools = await client.list_tools()
    assert tools[0].input_schema["properties"]["region"]["x-mcp-header"] == "Region"
    result = await client.call_tool("echo", {"region": "north"})
    assert result[0].text == "done"
    assert result.structured_content == {"done": True}
    assert peer.methods.count("tools/call") == 1
    assert not {
        "initialize",
        "GET",
        "DELETE",
        "notifications/initialized",
    }.intersection(peer.methods)
    for method, body, request_headers in peer.calls:
        assert request_headers["authorization"] == "Bearer synthetic-token"
        assert request_headers["mcp-protocol-version"] == MODERN
        assert request_headers["mcp-method"] == method
        assert (
            body["params"]["_meta"]["io.modelcontextprotocol/protocolVersion"] == MODERN
        )
        if method == "tools/call":
            assert request_headers["mcp-name"] == "echo"
            assert request_headers["mcp-param-region"] == "north"


@pytest.mark.asyncio
@pytest.mark.parametrize("version", LEGACY)
@pytest.mark.parametrize("probe_status,probe_error", [(400, None), (200, -32601)])
async def test_legacy_fallback_initialization_and_session_cleanup(
    monkeypatch: pytest.MonkeyPatch,
    version: str,
    probe_status: int,
    probe_error: int | None,
) -> None:
    peer = Peer(version=version, probe_status=probe_status, probe_error=probe_error)
    client = install_peer(monkeypatch, peer)
    await client.connect()
    await client.list_tools()
    await client.call_tool("echo", {})
    assert peer.methods.count("server/discover") == 1
    assert peer.methods.count("initialize") == 3
    assert peer.methods.count("DELETE") == 3
    assert peer.methods.count("tools/call") == 1
    for method, _, request_headers in peer.calls:
        if method in {"tools/list", "tools/call"}:
            assert request_headers["mcp-session-id"] == "synthetic-session"
            assert request_headers["mcp-protocol-version"] == version


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "status,code",
    [
        (400, -32020),
        (400, -32021),
        (400, -32022),
        (400, -32601),
        (404, -32601),
        (200, -32020),
        (200, -32021),
        (200, -32022),
    ],
)
async def test_recognized_modern_errors_never_downgrade(
    monkeypatch: pytest.MonkeyPatch, status: int, code: int
) -> None:
    peer = Peer(probe_status=status, probe_error=code, supported=["2099-01-01"])
    client = install_peer(monkeypatch, peer)
    with pytest.raises(MCPError) as raised:
        await client.connect()
    assert raised.value.code == code
    assert peer.methods == ["server/discover"]


@pytest.mark.asyncio
async def test_mutual_modern_version_retry_is_only_a_discovery_probe(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    peer = Peer(probe_status=400, probe_error=-32022)
    client = install_peer(monkeypatch, peer)
    with pytest.raises(MCPError):
        await client.connect()
    assert peer.methods == ["server/discover", "server/discover"]


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [401, 403, 404, 405, 429, 500, 502])
async def test_http_failures_never_become_legacy_fallback(
    monkeypatch: pytest.MonkeyPatch, status: int
) -> None:
    peer = Peer(probe_status=status)
    client = install_peer(monkeypatch, peer)
    with pytest.raises(
        MCPAuthenticationError
        if status in {401, 403}
        else (httpx.HTTPStatusError, MCPError)
    ):
        await client.connect()
    assert peer.methods == ["server/discover"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "status,code", [(307, None), (401, None), (403, None), (500, None), (200, -32020)]
)
async def test_dispatched_tool_is_never_replayed(
    monkeypatch: pytest.MonkeyPatch, status: int, code: int | None
) -> None:
    peer = Peer(call_status=status, call_error=code)
    client = install_peer(monkeypatch, peer)
    await client.connect()
    if status in {401, 403}:
        # An auth rejection is reported as such so the user can reconnect.
        with pytest.raises(PermissionError, match=f"HTTP {status}") as raised:
            await client.call_tool("echo", {})
        assert not isinstance(raised.value, MCPToolOutcomeUnknownError)
        assert raised.value.status_code == status
        assert f"HTTP {status}" in mcp_client_pool.describe_mcp_connection_error(
            raised.value
        )
    else:
        with pytest.raises(MCPToolOutcomeUnknownError, match="may have executed"):
            await client.call_tool("echo", {})
    assert peer.methods.count("tools/call") == 1
    assert "initialize" not in peer.methods


@pytest.mark.asyncio
async def test_malformed_error_body_is_not_modern_evidence(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    peer = Peer(version="2025-11-25", probe_status=400)
    respond = peer.respond

    def malformed(request: httpx.Request) -> httpx.Response:
        response = respond(request)
        if request.headers.get("mcp-method") == "server/discover":
            return httpx.Response(400, json={"error": {"code": {"invalid": True}}})
        return response

    monkeypatch.setattr(peer, "respond", malformed)
    client = install_peer(monkeypatch, peer)
    await client.connect()
    assert peer.methods[:2] == ["server/discover", "initialize"]


@pytest.mark.asyncio
async def test_endpoint_change_reprobes_cached_legacy_era(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    peer = Peer(version="2025-11-25")
    client = install_peer(monkeypatch, peer)
    await client.connect()
    client.url = "http://example.com/modern-mcp"
    peer.version = MODERN
    await client.connect()
    assert client._protocol_version == MODERN
    assert peer.methods.count("server/discover") == 2


@pytest.mark.asyncio
async def test_modern_response_header_prevents_method_not_found_downgrade(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    peer = Peer(probe_status=200, probe_error=-32601)
    respond = peer.respond

    def modern_error(request: httpx.Request) -> httpx.Response:
        response = respond(request)
        response.headers["Mcp-Protocol-Version"] = MODERN
        return response

    monkeypatch.setattr(peer, "respond", modern_error)
    client = install_peer(monkeypatch, peer)
    with pytest.raises(MCPError):
        await client.connect()
    assert peer.methods == ["server/discover"]


@pytest.mark.asyncio
async def test_completed_legacy_call_does_not_depend_on_another_listing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A provider can close the session as soon as the result is delivered."""

    class ClosingPeer(Peer):
        def respond(self, request: httpx.Request) -> httpx.Response:
            if "tools/call" in self.methods and request.method == "POST":
                return httpx.Response(503)
            return super().respond(request)

    peer = ClosingPeer(version=LEGACY[-1])
    client = install_peer(monkeypatch, peer)
    await client.connect()
    result = await client.call_tool("echo", {})
    assert result[0].text == "done"
    assert result.structured_content == {"done": True}
    assert peer.methods.count("tools/call") == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("version", [MODERN, LEGACY[-1]])
async def test_member_read_reopens_session_after_rotation_and_lost_response(
    monkeypatch: pytest.MonkeyPatch, version: str
) -> None:
    """Each attempt uses a new session and revalidates the member grant."""
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from uuid import uuid4

    from preloop.services.upstream_mcp_oauth import UpstreamMCPOAuthService

    class RotatingPeer(Peer):
        def respond(self, request: httpx.Request) -> httpx.Response:
            response = super().respond(request)
            if request.method == "POST":
                method = json.loads(request.content)["method"]
                if method == "initialize":
                    response.headers["mcp-session-id"] = str(self.methods.count(method))
                if method == "tools/list":
                    body = response.json()
                    body["result"]["tools"][0]["annotations"] = {"readOnlyHint": True}
                    return httpx.Response(200, json=body)
                if method == "tools/call" and self.methods.count(method) == 1:
                    raise httpx.ReadError("lost response", request=request)
            return response

    peer = RotatingPeer(version=version)
    client = install_peer(monkeypatch, peer)
    client.auth_type = "oauth"
    client.oauth_server_id = uuid4()
    client.connection_id = uuid4()
    credentials = AsyncMock(
        side_effect=[
            SimpleNamespace(
                url=client.url,
                transport=client.transport,
                config={"access_token": f"example-{i}"},
                version=i,
            )
            for i in range(3)
        ]
    )
    monkeypatch.setattr(UpstreamMCPOAuthService, "credentials", credentials)
    verify = AsyncMock(return_value=True)
    await client.connect()
    result = await client.call_tool(
        "echo", {}, before_dispatch=verify, correlation_id="example"
    )
    assert result[0].text == "done"
    assert verify.await_count == 2
    calls = [headers for method, _, headers in peer.calls if method == "tools/call"]
    assert [headers["authorization"] for headers in calls] == [
        "Bearer example-1",
        "Bearer example-2",
    ]
    assert [headers["x-preloop-correlation-id"] for headers in calls] == ["example"] * 2
    if version != MODERN:
        assert [headers["mcp-session-id"] for headers in calls] == ["2", "3"]


@pytest.mark.asyncio
async def test_read_only_rule_exhausts_one_retry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An inspected read can retry without a tool-wide read hint."""
    peer = Peer(call_status=502)
    client = install_peer(monkeypatch, peer)
    await client.connect()
    with pytest.raises(ConnectionError) as error:
        await client.call_tool("echo", {}, read_only=True)
    assert (
        str(error.value)
        == "The call to echo failed; it was read-only, nothing changed."
    )
    assert peer.methods.count("tools/call") == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [401, 403])
async def test_read_rejection_is_not_replayed(
    monkeypatch: pytest.MonkeyPatch, status: int
) -> None:
    """An explicit authorization refusal is final."""
    peer = Peer(call_status=status)
    client = install_peer(monkeypatch, peer)
    await client.connect()
    with pytest.raises(MCPAuthenticationError) as rejected:
        await client.call_tool("echo", {}, read_only=True)
    assert rejected.value.dispatched is True
    assert peer.methods.count("tools/call") == 1


@pytest.mark.asyncio
async def test_member_session_expiry_rechecks_access_before_retry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A member who lost access after a stale session cannot retry."""
    from unittest.mock import AsyncMock

    peer = Peer(version=LEGACY[-1], call_status=404)
    client = install_peer(monkeypatch, peer)
    await client.connect()
    verify = AsyncMock(side_effect=[True, False])
    with pytest.raises(mcp_client_pool.MCPConnectionChangedError):
        await client.call_tool("echo", {}, read_only=True, before_dispatch=verify)
    assert verify.await_count == 2
    assert peer.methods.count("tools/call") == 1


@pytest.mark.asyncio
async def test_member_tool_missing_at_dispatch(monkeypatch: pytest.MonkeyPatch) -> None:
    """A stale catalogue cannot dispatch a tool the member no longer has."""
    peer = Peer()
    client = install_peer(monkeypatch, peer)
    await client.connect()
    with pytest.raises(mcp_client_pool.MCPToolNotAdvertisedError):
        await client.call_tool("removed", {})
    assert "tools/call" not in peer.methods


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [401, 429, None])
async def test_cleanup_cannot_replace_a_completed_write(
    monkeypatch: pytest.MonkeyPatch, status: int | None
) -> None:
    """Surface cancellation but never lose a result to failed session cleanup."""
    import asyncio
    from collections.abc import AsyncIterator
    from contextlib import asynccontextmanager
    from unittest.mock import AsyncMock

    peer = Peer(version=LEGACY[-1])
    client = install_peer(monkeypatch, peer)
    await client.connect()
    original = client._raw_session_context
    rejected = AsyncMock()
    monkeypatch.setattr(client, "_mark_rejected", rejected)

    @asynccontextmanager
    async def failing_close(**kwargs: Any) -> AsyncIterator[tuple[Any, Any]]:
        """Simulate a transport that propagates the final DELETE failure."""
        async with original(**kwargs) as session:
            yield session
        if status is None:
            raise asyncio.CancelledError
        request = httpx.Request("DELETE", client.url)
        httpx.Response(status, request=request).raise_for_status()

    monkeypatch.setattr(client, "_raw_session_context", failing_close)
    if status is None:
        with pytest.raises(asyncio.CancelledError):
            await client.call_tool("echo", {})
    else:
        result = await client.call_tool("echo", {})
        assert result[0].text == "done"
        assert result.structured_content == {"done": True}
    assert peer.methods.count("tools/call") == 1
    rejected.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("read_only", [True, False])
async def test_invalid_read_result_is_not_an_outage(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, read_only: bool
) -> None:
    """Invalid content must stay private and cannot justify replaying a write."""

    class InvalidPeer(Peer):
        def respond(self, request: httpx.Request) -> httpx.Response:
            response = super().respond(request)
            if self.methods[-1] == "tools/call":
                body = response.json()
                body["result"]["content"][0]["text"] = {"private-field": "private-data"}
                return httpx.Response(200, json=body)
            return response

    peer = InvalidPeer()
    client = install_peer(monkeypatch, peer)
    await client.connect()
    expected = (
        mcp_client_pool.MCPReadValidationError
        if read_only
        else MCPToolOutcomeUnknownError
    )
    with pytest.raises(expected) as caught:
        await client.call_tool("echo", {}, read_only=read_only)
    assert peer.methods.count("tools/call") == 1
    for secret in ("private-field", "private-data"):
        assert secret not in caplog.text + str(caught.value)
    if read_only:
        assert not mcp_client_pool.is_mcp_unavailable_error(caught.value)
        assert "field=content.text kind=string_type" in caplog.text
        assert "could not validate" in str(caught.value)
    else:
        assert isinstance(caught.value, MCPToolOutcomeUnknownError)


@dataclass
class UntaggedPeer(Peer):
    """Advertise modern MCP but return a legacy-shaped tool result."""

    extra: dict[str, Any] = field(default_factory=dict)
    require_number: bool = False

    def respond(self, request: httpx.Request) -> httpx.Response:
        response = super().respond(request)
        if self.methods[-1] == "tools/list" and self.require_number:
            body = response.json()
            body["result"]["tools"][0]["outputSchema"] = {
                "type": "object",
                "properties": {"done": {"type": "number"}},
            }
            return httpx.Response(200, json=body)
        if self.methods[-1] == "tools/call":
            body = response.json()
            body["result"].pop("resultType")
            body["result"].update(self.extra)
            return httpx.Response(200, json=body)
        return response


@pytest.mark.asyncio
@pytest.mark.parametrize("is_error", [False, True])
async def test_untagged_modern_read_preserves_result(
    monkeypatch: pytest.MonkeyPatch, is_error: bool
) -> None:
    """A missing discriminator alone should not erase a finished read."""
    peer = UntaggedPeer(extra={"isError": is_error})
    client = install_peer(monkeypatch, peer)
    await client.connect()
    result = await client.call_tool("echo", {}, read_only=True)
    assert result[0].text == "done"
    assert result.is_error is is_error
    assert result.structured_content == {"done": True}
    assert peer.methods.count("tools/call") == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "extra",
    [
        {"requestState": "pending"},
        {"inputRequests": {}},
        {"resultType": None},
        {"content": [{"type": "text", "text": {}}]},
    ],
)
async def test_untagged_read_rejects_ambiguous_or_malformed_results(
    monkeypatch: pytest.MonkeyPatch,
    extra: dict[str, Any],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """An incomplete input request or invalid response cannot become a success."""
    peer = UntaggedPeer(extra=extra)
    client = install_peer(monkeypatch, peer)
    await client.connect()
    with pytest.raises(mcp_client_pool.MCPReadValidationError):
        await client.call_tool("echo", {}, read_only=True)
    assert peer.methods.count("tools/call") == 1
    if "resultType" in extra:
        assert "field=resultType" in caplog.text


@pytest.mark.asyncio
async def test_untagged_read_checks_output_schema(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The normal output schema still applies after restoring the discriminator."""
    peer = UntaggedPeer(require_number=True)
    client = install_peer(monkeypatch, peer)
    await client.connect()
    with pytest.raises(mcp_client_pool.MCPReadOnlyCallError):
        await client.call_tool("echo", {}, read_only=True)
    assert peer.methods.count("tools/call") == 1


@pytest.mark.asyncio
async def test_untagged_write_keeps_unknown_outcome(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A write never enters the read compatibility path."""
    peer = UntaggedPeer()
    client = install_peer(monkeypatch, peer)
    await client.connect()
    with pytest.raises(MCPToolOutcomeUnknownError):
        await client.call_tool("echo", {})
    assert peer.methods.count("tools/call") == 1
