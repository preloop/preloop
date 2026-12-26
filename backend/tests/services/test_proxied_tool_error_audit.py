"""Upstream tool errors are forwarded and audited with their real outcome.

Regression: an upstream ``isError`` result lost ``isError`` and
``structuredContent`` through the proxy, and the ``tool_call`` audit row was
``executed`` for upstream errors, raised HTTP 401s and approval declines.
"""

import asyncio
import json
from typing import Any
from uuid import UUID
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import httpx
import pytest
from fastmcp.tools import Tool
from fastmcp.tools import ToolResult
from mcp import types
from sqlalchemy.engine import Engine

from preloop.services.dynamic_fastmcp import DynamicFastMCP
from preloop.services.dynamic_mcp_server import UserContext
from preloop.services.mcp_client_pool import MCPClient, UpstreamToolContent

pytestmark = pytest.mark.asyncio

SERVER_ID = "server-123"
DENIED = {"error": {"code": "insufficient_scope", "message": "scope not granted"}}


@pytest.fixture
def user_context():
    return UserContext(
        user_id=str(uuid4()),
        account_id=str(uuid4()),
        username="testuser",
        has_tracker=True,
        enabled_default_tools=[],
        enabled_proxied_tools=[],
    )


def _setup(monkeypatch, user_context, *, upstream=None, raises=None, approve=True):
    """Register ``safe_tool`` as a proxied tool behind a fake upstream."""
    mcp = DynamicFastMCP("test-mcp")
    mcp.set_user_context_provider(lambda: user_context)
    client = MagicMock()
    client.call_tool = AsyncMock(return_value=upstream, side_effect=raises)
    session = MagicMock()
    session.__aenter__ = AsyncMock(return_value=MagicMock())
    session.__aexit__ = AsyncMock(return_value=None)
    audit_service = MagicMock()
    plugin_manager = MagicMock()
    plugin_manager.get_service.side_effect = lambda key: (
        audit_service if key == "audit_service" else None
    )
    server_row = MagicMock(
        url="http://upstream.example.test",
        auth_type="none",
        auth_config={},
        transport="http",
        last_error=None,
    )
    server_row.name = "upstream"
    mod = "preloop.services.dynamic_fastmcp"
    monkeypatch.setattr(f"{mod}.get_db", lambda: iter([MagicMock()]))
    monkeypatch.setattr(
        f"{mod}.kill_switch_service.tools_halted", lambda db, account_id: False
    )
    monkeypatch.setattr(
        f"{mod}.crud_tool_configuration.get_multi_by_account", lambda *a, **k: []
    )
    monkeypatch.setattr(
        f"{mod}.crud_mcp_server.get", MagicMock(return_value=server_row)
    )
    monkeypatch.setattr(
        f"{mod}._resolve_proxied_tool_server", MagicMock(return_value=server_row)
    )
    monkeypatch.setattr(
        f"{mod}.get_mcp_client_pool",
        lambda: MagicMock(get_client=AsyncMock(return_value=client)),
    )
    monkeypatch.setattr(
        "preloop.models.db.session.get_async_db_session", lambda: session
    )
    monkeypatch.setattr(
        "preloop.services.policy_evaluator.evaluate_policy_async",
        AsyncMock(return_value=("allow", None, None)),
    )
    monkeypatch.setattr(
        "preloop.services.approval_helper.require_approval",
        AsyncMock(return_value=(True, None) if approve else (False, "Declined")),
    )
    monkeypatch.setattr(
        "preloop.plugins.base.get_plugin_manager", lambda: plugin_manager
    )
    monkeypatch.setattr(
        mcp,
        "list_tools",
        AsyncMock(
            return_value=[Tool(name="safe_tool", description="d", parameters={})]
        ),
    )
    monkeypatch.setattr(mcp, "_halt_dispatch_denial", AsyncMock(return_value=None))
    monkeypatch.setattr(mcp, "_persist_tool_call_activity", MagicMock())

    wrapper = mcp._create_proxied_tool_wrapper(
        tool_name="safe_tool",
        account_id=user_context.account_id,
        description="Safe tool",
        input_schema={
            "properties": {"ok": {"type": "string"}, "amount": {"type": "integer"}}
        },
    )
    internal = f"account_{user_context.account_id.replace('-', '_')}_safe_tool"
    mcp.tool()(wrapper)
    mcp._registered_proxied_tools.add(internal)
    mcp._proxied_tool_servers["safe_tool"] = SERVER_ID
    return mcp, client, audit_service, server_row


def _audit_kwargs(audit_service):
    audit_service.log_tool_call_async.assert_called_once()
    return audit_service.log_tool_call_async.call_args.kwargs


async def test_upstream_is_error_and_structured_content_pass_through(
    monkeypatch, user_context
):
    upstream = UpstreamToolContent(
        [types.TextContent(type="text", text="403 insufficient_scope")],
        is_error=True,
        structured_content=DENIED,
    )
    mcp, _, audit_service, _ = _setup(monkeypatch, user_context, upstream=upstream)

    result = await mcp.call_tool("safe_tool", {"ok": "yes"})

    assert isinstance(result, ToolResult)
    assert result.is_error is True
    assert result.structured_content == DENIED
    assert "insufficient_scope" in result.content[0].text
    kwargs = _audit_kwargs(audit_service)
    assert kwargs["result"] == "upstream_error"


async def test_structured_content_success_passes_through(monkeypatch, user_context):
    upstream = UpstreamToolContent(
        [types.TextContent(type="text", text="ok")],
        structured_content={"value": 1},
    )
    mcp, _, audit_service, _ = _setup(monkeypatch, user_context, upstream=upstream)

    result = await mcp.call_tool("safe_tool", {"ok": "yes"})

    assert not result.is_error
    assert result.structured_content == {"value": 1}
    assert _audit_kwargs(audit_service)["result"] == "executed"


async def test_plain_success_still_executed(monkeypatch, user_context):
    upstream = [types.TextContent(type="text", text="ok")]
    mcp, _, audit_service, _ = _setup(monkeypatch, user_context, upstream=upstream)

    result = await mcp.call_tool("safe_tool", {"ok": "yes"})

    assert not result.is_error
    assert result.content[0].text == "ok"
    assert _audit_kwargs(audit_service)["result"] == "executed"


async def test_upstream_http_401_is_upstream_error_and_sets_last_error(
    monkeypatch, user_context
):
    request = httpx.Request("POST", "http://upstream.example.test/mcp")
    response = httpx.Response(401, request=request)
    exc = httpx.HTTPStatusError("401 Unauthorized", request=request, response=response)
    mcp, _, audit_service, server_row = _setup(monkeypatch, user_context, raises=exc)

    result = await mcp.call_tool("safe_tool", {"ok": "yes"})

    assert result.is_error is True
    assert _audit_kwargs(audit_service)["result"] == "upstream_error"
    assert server_row.last_error is not None
    assert "http_401" in server_row.last_error


async def test_transport_failure_is_failed_and_sets_last_error(
    monkeypatch, user_context
):
    mcp, _, audit_service, server_row = _setup(
        monkeypatch, user_context, raises=ConnectionError("connection refused")
    )

    contact = MagicMock()
    monkeypatch.setattr(
        "preloop.services.dynamic_fastmcp.crud_mcp_server.record_unreachable", contact
    )

    result = await mcp.call_tool("safe_tool", {"ok": "yes"})

    assert result.is_error is True
    assert _audit_kwargs(audit_service)["result"] == "failed"
    assert "connection refused" in contact.call_args.kwargs["reason"]


@pytest.mark.parametrize("failing", [True, False])
async def test_an_answer_clears_an_earlier_failure_once(
    monkeypatch, user_context, failing
):
    """protects=a server that answers again stops reading as unreachable
    without a rescan; fails_when=the failure stays, or a healthy server costs a
    write per call; no_claim=servers nobody calls."""
    upstream = [types.TextContent(type="text", text="ok")]
    mcp, _, _, server_row = _setup(monkeypatch, user_context, upstream=upstream)
    if failing:
        server_row.last_error = "unavailable since 2026-01-01T00:00:00Z: refused"
    answered = MagicMock()
    monkeypatch.setattr(
        "preloop.services.dynamic_fastmcp.crud_mcp_server.record_answer", answered
    )

    result = await mcp.call_tool("safe_tool", {"ok": "yes"})

    assert not result.is_error
    assert answered.call_count == int(failing)


async def test_declined_at_approval_is_declined_and_not_forwarded(
    monkeypatch, user_context
):
    mcp, client, audit_service, _ = _setup(
        monkeypatch, user_context, upstream=[], approve=False
    )

    result = await mcp.call_tool("safe_tool", {"ok": "yes"})

    assert result.is_error is True
    client.call_tool.assert_not_called()
    assert _audit_kwargs(audit_service)["result"] == "declined"


async def test_error_code_and_reason_reach_audit_services_that_accept_them(
    monkeypatch, user_context
):
    upstream = UpstreamToolContent(
        [types.TextContent(type="text", text="denied")],
        is_error=True,
        structured_content=DENIED,
    )
    mcp, _, audit_service, _ = _setup(monkeypatch, user_context, upstream=upstream)
    calls = []

    def log_tool_call_async(*, error_code=None, error_reason=None, **kwargs):
        calls.append({"error_code": error_code, "error_reason": error_reason, **kwargs})

    audit_service.log_tool_call_async = log_tool_call_async

    await mcp.call_tool("safe_tool", {"ok": "yes"})

    assert calls[0]["result"] == "upstream_error"
    assert calls[0]["error_code"] == "insufficient_scope"
    assert calls[0]["error_reason"] == "scope not granted"


async def test_error_kwargs_not_sent_to_older_audit_services(monkeypatch, user_context):
    """An audit service without the new parameters still gets its row."""
    upstream = UpstreamToolContent(
        [types.TextContent(type="text", text="denied")], is_error=True
    )
    mcp, _, audit_service, _ = _setup(monkeypatch, user_context, upstream=upstream)
    calls = []

    # Signature without error_code/error_reason and without **kwargs.
    def strict(
        db_factory,
        account_id,
        tool_name,
        tool_args,
        result=None,
        duration_ms=None,
        policy_decision=None,
        rule_matched=None,
        user_id=None,
        execution_id=None,
        correlation_id=None,
        runtime_session_id=None,
        runtime_principal_type=None,
        runtime_principal_id=None,
        runtime_principal_name=None,
        api_key_id=None,
        api_key_name=None,
    ):
        calls.append(result)

    audit_service.log_tool_call_async = strict

    await mcp.call_tool("safe_tool", {"ok": "yes"})

    assert calls == ["upstream_error"]


async def test_client_call_tool_keeps_is_error_and_structured_content():
    client = MCPClient(url="http://localhost:8001/mcp")
    client._connected = True
    upstream = types.CallToolResult(
        content=[types.TextContent(type="text", text="denied")],
        structuredContent=DENIED,
        isError=True,
    )
    streams = AsyncMock()
    streams.__aenter__ = AsyncMock(return_value=(MagicMock(), MagicMock()))
    streams.__aexit__ = AsyncMock(return_value=None)
    session = AsyncMock()
    session.__aenter__ = AsyncMock(return_value=session)
    session.__aexit__ = AsyncMock(return_value=None)
    session.call_tool = AsyncMock(return_value=upstream)
    with (
        patch(
            "preloop.services.mcp_client_pool.streamable_http_client",
            return_value=streams,
        ),
        patch("preloop.services.mcp_client_pool.ClientSession", return_value=session),
    ):
        result = await client.call_tool("t", {})

    assert [item.text for item in result] == ["denied"]
    assert result.is_error is True
    assert result.structured_content == DENIED


async def test_text_only_upstream_error_reason_comes_from_content(
    monkeypatch, user_context
):
    """Without structuredContent the reason is taken from the text blocks."""
    upstream = UpstreamToolContent(
        [types.TextContent(type="text", text="token expired for this scope")],
        is_error=True,
    )
    mcp, _, audit_service, _ = _setup(monkeypatch, user_context, upstream=upstream)
    calls = []
    audit_service.log_tool_call_async = lambda **kwargs: calls.append(kwargs)

    await mcp.call_tool("safe_tool", {"ok": "yes"})

    assert calls[0]["result"] == "upstream_error"
    assert calls[0]["error_code"] == "tool_error"
    assert calls[0]["error_reason"] == "token expired for this scope"


@pytest.mark.parametrize("payload_status", ["pending_approval", "parked_for_human"])
async def test_pending_approval_is_not_audited_as_declined(
    monkeypatch, user_context, payload_status
):
    """An approval that is still open is pending, not declined."""
    mcp, client, audit_service, _ = _setup(monkeypatch, user_context, upstream=[])
    monkeypatch.setattr(
        "preloop.services.approval_helper.require_approval",
        AsyncMock(
            return_value=(
                False,
                json.dumps({"status": payload_status, "request_id": "r1"}),
            )
        ),
    )

    result = await mcp.call_tool("safe_tool", {"ok": "yes"})

    assert not result.is_error
    client.call_tool.assert_not_called()
    assert _audit_kwargs(audit_service)["result"] == "pending_approval"


async def test_post_approval_replay_reports_upstream_error(monkeypatch, user_context):
    """The async-poll replay path records upstream_error, not executed."""
    from preloop.services.dynamic_fastmcp import post_approval_exec_outcome

    upstream = UpstreamToolContent(
        [types.TextContent(type="text", text="denied")],
        is_error=True,
        structured_content=DENIED,
    )
    mcp, _, _, server = _setup(monkeypatch, user_context, upstream=upstream)
    internal = f"account_{user_context.account_id.replace('-', '_')}_safe_tool"

    from tests.services.approval_replay_fixtures import approved_mcp_replay

    server.id = uuid4()
    with approved_mcp_replay(
        monkeypatch,
        mcp,
        account_id=user_context.account_id,
        tool_name="safe_tool",
        server_id=server.id,
    ):
        tool_result = await mcp.call_registered_tool_without_policy(
            internal, {"ok": "yes"}, account_id=user_context.account_id
        )
    status, error = post_approval_exec_outcome(tool_result)

    assert status == "upstream_error"
    assert error == "insufficient_scope: scope not granted"
    # Stamps are cleared, so a later success is not misread.
    ok = ToolResult(content=[types.TextContent(type="text", text="ok")])
    assert post_approval_exec_outcome(ok) == ("executed", None)


async def test_dropped_audit_fields_warn_once_without_logging_values(
    monkeypatch, caplog
):
    from preloop.services import dynamic_fastmcp as module

    monkeypatch.setattr(module, "_DROPPED_AUDIT_ERROR_FIELDS", set(), raising=False)
    monkeypatch.setattr(module.logger, "propagate", False)
    monkeypatch.setattr(module.logger, "handlers", [caplog.handler])
    service = MagicMock()
    service.log_tool_call_async = lambda: None
    for _ in range(2):
        assert (
            module._audit_error_kwargs(service, "private-code", "private-reason") == {}
        )
    messages = [record.message for record in caplog.records]
    assert len(messages) == 2
    assert any("error_code" in message for message in messages)
    assert any("error_reason" in message for message in messages)
    assert all("private-" not in message for message in messages)


async def test_uninspectable_audit_service_warns_once(monkeypatch, caplog):
    from preloop.services import dynamic_fastmcp as module

    monkeypatch.setattr(module, "_DROPPED_AUDIT_ERROR_FIELDS", set(), raising=False)
    monkeypatch.setattr(module.logger, "propagate", False)
    monkeypatch.setattr(module.logger, "handlers", [caplog.handler])
    with patch.object(module.inspect, "signature", side_effect=ValueError):
        for _ in range(2):
            assert module._audit_error_kwargs(MagicMock(), None, "private-reason") == {}
    assert len(caplog.records) == 1
    assert "error_reason" in caplog.records[0].message
    assert "private-reason" not in caplog.records[0].message


AUDIO = types.AudioContent(type="audio", data="UklGRg==", mimeType="audio/wav")
IMAGE = types.ImageContent(type="image", data="iVBORw0=", mimeType="image/png")
LINK = types.ResourceLink(
    type="resource_link", uri="file:///shift/nord-late.wav", name="nord-late.wav"
)


async def test_client_call_tool_keeps_audio_and_resource_link_blocks():
    """#1151: audio stays audio and resource links are not dropped."""
    client = MCPClient(url="http://localhost:8001/mcp")
    client._connected = True
    upstream = types.CallToolResult(
        content=[types.TextContent(type="text", text="t"), AUDIO, IMAGE, LINK]
    )
    streams = AsyncMock()
    streams.__aenter__ = AsyncMock(return_value=(MagicMock(), MagicMock()))
    streams.__aexit__ = AsyncMock(return_value=None)
    session = AsyncMock()
    session.__aenter__ = AsyncMock(return_value=session)
    session.__aexit__ = AsyncMock(return_value=None)
    session.call_tool = AsyncMock(return_value=upstream)
    with (
        patch(
            "preloop.services.mcp_client_pool.streamable_http_client",
            return_value=streams,
        ),
        patch("preloop.services.mcp_client_pool.ClientSession", return_value=session),
    ):
        result = await client.call_tool("t", {})

    assert [item.type for item in result] == ["text", "audio", "image", "resource_link"]
    assert result[1].mimeType == "audio/wav"
    assert str(result[3].uri) == "file:///shift/nord-late.wav"


async def test_proxied_tool_forwards_typed_content_blocks(monkeypatch, user_context):
    """#1151: the agent receives audio/image/link blocks, not str() dumps."""
    upstream = [types.TextContent(type="text", text="shift audio"), AUDIO, LINK]
    mcp, _, audit_service, _ = _setup(monkeypatch, user_context, upstream=upstream)

    result = await mcp.call_tool("safe_tool", {"ok": "yes"})

    assert not result.is_error
    assert [item.type for item in result.content] == [
        "text",
        "audio",
        "resource_link",
    ]
    assert result.content[1].data == "UklGRg=="
    assert _audit_kwargs(audit_service)["result"] == "executed"


def test_typed_results_skip_the_text_fallback():
    """Review on #2167: no str() of base64 payloads when blocks are forwarded."""
    from preloop.services.dynamic_fastmcp import _has_typed_content

    assert _has_typed_content([types.TextContent(type="text", text="t"), AUDIO])
    assert not _has_typed_content([types.TextContent(type="text", text="t")])
    assert not _has_typed_content("plain")


@pytest.mark.parametrize(
    ("status", "header", "body", "scope"),
    [
        (
            403,
            'Bearer error="insufficient_scope", scope="records:write"',
            {},
            "records:write",
        ),
        (
            403,
            "",
            {"error": "insufficient_scope", "scope": "records:write"},
            "records:write",
        ),
        (
            403,
            "",
            {"error": {"code": "insufficient_scope", "scope": "records:write"}},
            "records:write",
        ),
        (403, 'Bearer error="insufficient_scope"', {}, None),
        (403, "", {"error": "insufficient_scope", "scope": "x" * 1000}, "x" * 30),
        (
            403,
            "",
            {"error": "insufficient_scope", "scope": "token=synthetic-private"},
            "[REDACTED]",
        ),
        (403, "", {}, False),
        (401, 'Bearer error="insufficient_scope"', {}, False),
    ],
)
async def test_scope_refusal_evidence_from_stub_upstream(
    monkeypatch: pytest.MonkeyPatch,
    user_context: UserContext,
    status: int,
    header: str,
    body: dict,
    scope: str | bool | None,
) -> None:
    """HTTP scope refusals keep their scope through transport, proxy and audit."""
    from tests.services.test_mcp_client_pool import mock_mcp_session

    def respond(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, headers={"WWW-Authenticate": header}, json=body)

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as upstream:

        async def call(*args: Any, **kwargs: Any) -> None:
            response = await upstream.post("https://upstream.example.com/mcp")
            response.raise_for_status()

        streams, session = mock_mcp_session()
        session.call_tool.side_effect = call
        monkeypatch.setattr(
            "preloop.services.mcp_client_pool.streamable_http_client",
            lambda *a, **k: streams,
        )
        monkeypatch.setattr(
            "preloop.services.mcp_client_pool.ClientSession", lambda *a, **k: session
        )
        transport = MCPClient(url="https://upstream.example.com/mcp")
        transport._connected = True
        mcp, client, audit, _ = _setup(monkeypatch, user_context)
        client.call_tool.side_effect = transport.call_tool
        result = await mcp.call_tool("safe_tool", {})
    fields = _audit_kwargs(audit)
    assert fields["result"] == "upstream_error"
    assert result.is_error
    if scope is False:
        assert fields["error_code"] == f"http_{status}"
        assert "reconnect" in result.content[0].text
    else:
        assert fields["error_code"] == "insufficient_scope"
        for text in (fields["error_reason"], result.content[0].text):
            assert "token does not cover this call" in text
            assert "reconnect" not in text and "rescan" not in text
            assert "synthetic-private" not in text
            if scope:
                assert scope in text
        assert len(fields["error_reason"]) <= 200


async def test_dispatcher_exports_onboarded_tool_span_with_agent_session(
    monkeypatch, user_context
):
    """#2593: the dispatcher's span uses the onboarded agent's session.

    A durable onboarded credential gives the context a managed agent and no
    runtime session; ``emit_tool_call`` must still receive the agent's
    current session so the span shares the chat spans' conversation id.
    """
    session_id = uuid4()
    user_context.managed_agent_id = str(uuid4())
    user_context.runtime_session_id = None
    upstream = [types.TextContent(type="text", text="ok")]
    mcp, _, _, _ = _setup(monkeypatch, user_context, upstream=upstream)
    lookup = MagicMock(return_value=session_id)
    emit = MagicMock()
    monkeypatch.setattr("preloop.services.otel_export.is_enabled", lambda: True)
    monkeypatch.setattr(
        "preloop.services.agent_current_session.current_agent_session_id", lookup
    )
    monkeypatch.setattr("preloop.services.otel_export.emit_tool_call", emit)

    await mcp.call_tool("safe_tool", {"ok": "yes"})

    lookup.assert_called_once_with(
        user_context.account_id, user_context.managed_agent_id
    )
    emit.assert_called_once()
    assert emit.call_args.kwargs["runtime_session_id"] == str(session_id)


async def test_cancelled_approval_wait_records_cancelled(
    monkeypatch: pytest.MonkeyPatch, user_context: UserContext
) -> None:
    mcp, client, audit_service, _ = _setup(monkeypatch, user_context)
    waiting = asyncio.Event()

    async def wait(**kwargs: object) -> tuple[bool, str]:
        waiting.set()
        await asyncio.Future()
        raise AssertionError("wait should be cancelled")

    monkeypatch.setattr("preloop.services.approval_helper.require_approval", wait)
    task = asyncio.create_task(mcp.call_tool("safe_tool", {"ok": "yes"}))
    await asyncio.wait_for(waiting.wait(), timeout=10)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    client.call_tool.assert_not_called()
    assert _audit_kwargs(audit_service)["result"] == "cancelled"


async def test_proxy_caller_stops_and_repeats_expired_request(
    monkeypatch: pytest.MonkeyPatch,
    user_context: UserContext,
    approval_db_engine: Engine,
) -> None:
    """Persist the original arguments, cancellation and retry through the MCP wrapper."""
    from sqlalchemy.orm import Session
    from preloop.models import models
    from preloop.models.db.session import get_async_db_session
    from preloop.services.approval_helper import require_approval
    from preloop.services.approval_service import ApprovalService

    db_engine = approval_db_engine
    global_engine = MagicMock(
        side_effect=AssertionError("used process-wide async pool")
    )
    monkeypatch.setattr("preloop.models.db.session.get_async_engine", global_engine)
    mcp, upstream, audit, server = _setup(monkeypatch, user_context, upstream=[])
    server.id = uuid4()
    account_id = UUID(user_context.account_id)
    workflow_id = uuid4()
    with Session(db_engine) as db:
        db.add(models.Account(id=account_id, organization_name="Example"))
        db.flush()
        db.add(
            models.MCPServer(
                id=server.id,
                account_id=account_id,
                name="example",
                url="https://example.com/mcp",
                transport="http",
            )
        )
        db.add(
            models.ApprovalWorkflow(
                id=workflow_id,
                account_id=account_id,
                name="Review",
                workflow_type="simple",
                async_approval_enabled=False,
            )
        )
        db.commit()

    opened: asyncio.Queue[UUID] = asyncio.Queue()

    async def opened_request(
        service: ApprovalService, request: models.ApprovalRequest
    ) -> None:
        opened.put_nowait(request.id)

    monkeypatch.setattr(
        "preloop.models.db.session.get_async_db_session", get_async_db_session
    )
    monkeypatch.setattr(
        "preloop.services.approval_helper.require_approval", require_approval
    )
    monkeypatch.setattr(
        "preloop.services.policy_evaluator.evaluate_policy_async",
        AsyncMock(return_value=("require_approval", workflow_id, "Review")),
    )
    monkeypatch.setattr(ApprovalService, "send_notifications", AsyncMock())
    monkeypatch.setattr(ApprovalService, "_broadcast_pending", opened_request)
    told: list[tuple[UUID, str, bool, bool]] = []

    async def announced(
        service: ApprovalService,
        request: models.ApprovalRequest,
        kind: str,
        *,
        webhook: bool = True,
    ) -> None:
        told.append((request.id, kind, request.awaiting_poll, webhook))

    monkeypatch.setattr(ApprovalService, "_broadcast_approval_update", announced)
    monkeypatch.setattr(
        "litellm.completion",
        MagicMock(side_effect=AssertionError("unexpected model call")),
    )
    args = {"amount": 50}

    async def open_call() -> tuple[asyncio.Task, UUID]:
        task = asyncio.create_task(mcp.call_tool("safe_tool", args))
        notification = asyncio.create_task(opened.get())
        done, _ = await asyncio.wait(
            [notification, task], timeout=10, return_when=asyncio.FIRST_COMPLETED
        )
        if notification not in done:
            notification.cancel()
            if task.done():
                pytest.fail(f"call ended before opening an approval: {task.result()}")
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            pytest.fail("no approval created")
        return task, notification.result()

    try:
        call, first = await open_call()
        call.cancel()
        with pytest.raises(asyncio.CancelledError):
            await call
        with Session(db_engine) as db:
            request = db.get(models.ApprovalRequest, first)
            assert request.rule_context["caller_stopped_at"]
            assert request.summary == "Allow safe_tool with amount=50?"
            assert request.status == "pending"
            assert "this call will not run" in request.execution_notice
        async with get_async_db_session() as db:
            service = ApprovalService(db, "https://example.com")
            decided = await service.approve_request(first, channel="console")
            assert decided.status == "approved"
            assert decided.execution_notice == "Approved, not executed: agent stopped."
        upstream.call_tool.assert_not_awaited()
        assert call.cancelled()
        assert _audit_kwargs(audit)["result"] == "cancelled"

        call, expired = await open_call()
        with Session(db_engine) as db:
            request = db.get(models.ApprovalRequest, expired)
            request.status = "expired"
            db.commit()
        result = await asyncio.wait_for(call, timeout=15)
        assert result.is_error
        assert "not approved in time" in result.content[0].text
        assert "unless the user asks" in result.content[0].text

        call, retry = await open_call()
        call.cancel()
        await asyncio.gather(call, return_exceptions=True)
        with Session(db_engine) as db:
            request = db.get(models.ApprovalRequest, retry)
            assert retry != expired
            assert request.rule_context["previous_expired_request_id"] == str(expired)
        upstream.call_tool.assert_not_awaited()
        with Session(db_engine) as db:
            db.get(models.ApprovalWorkflow, workflow_id).blocking_wait_seconds = 1
            db.commit()
        call, handed_off = await open_call()
        told.clear()
        result = await asyncio.wait_for(call, timeout=5)
        assert not result.is_error
        pending = json.loads(result.content[0].text)
        assert pending["status"] == "pending_approval"
        assert pending["request_id"] == str(handed_off)
        assert "get_approval_status" in pending["message"]
        with Session(db_engine) as db:
            request = db.get(models.ApprovalRequest, handed_off)
            assert request.status == "pending"
            assert request.rule_context["mcp_execution"] == "poll"
            assert request.awaiting_poll is True
        # An open page learns that approving no longer runs the call at once.
        assert told == [(handed_off, "updated", True, False)]
        upstream.call_tool.assert_not_awaited()
        global_engine.assert_not_called()
    finally:
        with Session(db_engine) as db:
            db.delete(db.get(models.Account, account_id))
            db.commit()


@pytest.mark.parametrize(
    ("tool_name", "arguments", "marked"),
    [
        ("create_issue", {"title": "Example"}, True),
        ("request_approval", {"operation": "Publish"}, True),
        # An answer still reaches the agent when it asks for it later.
        ("ask_user", {"question": "Which region?"}, False),
        # The decision itself lets a later write through.
        (
            "request_approval",
            {"action": "isolated_publication", "candidates": []},
            False,
        ),
    ],
)
async def test_a_built_in_call_that_hangs_up_is_marked(
    monkeypatch: pytest.MonkeyPatch,
    user_context: UserContext,
    approval_db_engine: Engine,
    tool_name: str,
    arguments: dict[str, object],
    marked: bool,
) -> None:
    """A dropped built-in call can no more run than a dropped proxied call."""
    from sqlalchemy.orm import Session

    from preloop.models import models
    from preloop.services.approval_helper import require_approval
    from preloop.services.approval_service import ApprovalService

    account_id, workflow_id = UUID(user_context.account_id), uuid4()
    with Session(approval_db_engine) as db:
        db.add(models.Account(id=account_id, organization_name="Example"))
        db.flush()
        db.add(
            models.ApprovalWorkflow(
                id=workflow_id,
                account_id=account_id,
                name="Review",
                workflow_type="simple",
                async_approval_enabled=False,
            )
        )
        db.commit()
    opened: asyncio.Queue[UUID] = asyncio.Queue()

    async def opened_request(
        service: ApprovalService, request: models.ApprovalRequest
    ) -> None:
        opened.put_nowait(request.id)

    monkeypatch.setattr(ApprovalService, "send_notifications", AsyncMock())
    monkeypatch.setattr(ApprovalService, "_broadcast_pending", opened_request)
    update = AsyncMock()
    monkeypatch.setattr(ApprovalService, "_broadcast_approval_update", update)
    call = asyncio.create_task(
        require_approval(
            tool_name=tool_name,
            tool_source="builtin",
            account_id=str(account_id),
            arguments=arguments,
            workflow_id=str(workflow_id),
        )
    )
    try:
        request_id = await asyncio.wait_for(opened.get(), timeout=10)
        await asyncio.sleep(0.2)
        call.cancel()
        with pytest.raises(asyncio.CancelledError):
            await call
        with Session(approval_db_engine) as db:
            request = db.get(models.ApprovalRequest, request_id)
            context = request.rule_context or {}
            assert bool(context.get("caller_stopped_at")) is marked
            # A question is not stopped: its wait ended. It stays open and
            # its answer is delivered instead of read by the call.
            ended = tool_name == "ask_user"
            assert bool(context.get("wait_ended_at")) is ended
            assert request.status == "pending"
        assert update.await_count == int(marked or ended)
    finally:
        call.cancel()
        with Session(approval_db_engine) as db:
            db.delete(db.get(models.Account, account_id))
            db.commit()


async def test_missing_tool_explains_member_sign_in(
    monkeypatch: pytest.MonkeyPatch, user_context: UserContext
) -> None:
    """Both the agent and audit get the server-specific explanation."""
    from preloop.services.mcp_client_pool import MCPToolNotAdvertisedError

    gateway, _, audit, _ = _setup(
        monkeypatch, user_context, raises=MCPToolNotAdvertisedError()
    )
    result = await gateway.call_tool("safe_tool", {})
    assert result.is_error
    expected = "Your upstream sign-in does not include this tool."
    assert result.content[0].text == expected
    assert _audit_kwargs(audit)["error_reason"] == expected


@pytest.mark.parametrize(
    ("expression", "query", "retry"),
    [
        ("sql.read_only", "SELECT 1", True),
        ("sql.strict_read_only", "SELECT 1", True),
        ("true", "SELECT 1", False),
        ("sql.writes", "DELETE FROM records", False),
    ],
)
async def test_only_a_verified_read_rule_permits_transport_retry(
    monkeypatch: pytest.MonkeyPatch,
    user_context: UserContext,
    expression: str,
    query: str,
    retry: bool,
) -> None:
    """The rule description and a generic allow never confer retry permission."""
    from preloop.services import policy_evaluator as policy
    from preloop.services.sql_inspection import SqlProfile, sql_binding

    gateway, client, _, _ = _setup(monkeypatch, user_context, upstream=[])
    context: dict[str, Any] = {}
    args = {"ok": query}
    token = policy._inspected_code.set(None)
    try:
        policy._install_code_bindings(
            context, None, SqlProfile("ok"), sql_binding(query)
        )
        decision = policy._evaluate_rule_candidates(
            rules=[
                {
                    "action": "allow",
                    "condition_type": "cel",
                    "condition_expression": expression,
                    "description": "Read-only",
                }
            ],
            tool_name="safe_tool",
            tool_args=args,
            context=context,
            account_id=UUID(user_context.account_id),
            user_id=None,
            execution_id=None,
            record=False,
        )
    finally:
        policy._inspected_code.reset(token)
    assert decision is not None
    monkeypatch.setattr(
        policy, "evaluate_policy_async", AsyncMock(return_value=decision)
    )
    result = await gateway.call_tool("safe_tool", args)
    assert not result.is_error
    assert client.call_tool.await_args.kwargs.get("read_only", False) is retry


async def test_exhausted_read_names_the_exposed_tool_in_audit_and_response(
    monkeypatch: pytest.MonkeyPatch, user_context: UserContext
) -> None:
    """The proxy must not replace the read explanation with generic downtime."""
    from preloop.services.mcp_client_pool import MCPReadOnlyCallError

    gateway, _, audit, _ = _setup(
        monkeypatch, user_context, raises=MCPReadOnlyCallError("tool")
    )
    result = await gateway.call_tool("safe_tool", {})
    assert result.is_error
    expected = "The call to safe_tool failed; it was read-only, nothing changed."
    assert result.content[0].text == expected
    details = _audit_kwargs(audit)
    assert details["error_reason"] == expected
    assert details["error_code"] == "unavailable"


async def test_invalid_read_result_audit(
    monkeypatch: pytest.MonkeyPatch, user_context: UserContext
) -> None:
    """A validation failure should not send agents into an outage retry loop."""
    from preloop.services.mcp_client_pool import MCPReadValidationError

    gateway, _, audit, _ = _setup(
        monkeypatch, user_context, raises=MCPReadValidationError()
    )
    result = await gateway.call_tool("safe_tool", {})
    assert result.is_error
    assert "could not validate" in result.content[0].text
    details = _audit_kwargs(audit)
    assert details["error_code"] == "MCPReadValidationError"
    assert details["error_reason"] == result.content[0].text
