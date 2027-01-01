"""Tests for MCP server initialization and tool registration."""

import logging
import gc
import weakref
import json
from contextlib import asynccontextmanager
from collections.abc import AsyncIterator
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest

from preloop.services.dynamic_fastmcp import DynamicFastMCP
from preloop.models import models
from preloop.services.initialize_mcp import (
    CancelScopeErrorFilter,
    initialize_mcp_with_tools,
)


def make_record(levelname="ERROR", msg="session crashed", exc_info=None):
    record = logging.LogRecord(
        name="mcp.server.streamable_http_manager",
        level=getattr(logging, levelname),
        pathname=__file__,
        lineno=1,
        msg=msg,
        args=(),
        exc_info=exc_info,
    )
    return record


class FakeExceptionGroupError(Exception):
    """Version-independent stand-in for an ExceptionGroup."""

    def __init__(self, message, exceptions):
        super().__init__(message)
        self.exceptions = exceptions


class TestCancelScopeErrorFilter:
    def setup_method(self):
        self.filter = CancelScopeErrorFilter()

    def test_keeps_non_error_record(self):
        record = make_record(levelname="INFO", msg="something crashed")
        assert self.filter.filter(record) is True

    def test_keeps_error_without_crashed(self):
        record = make_record(msg="some other error")
        assert self.filter.filter(record) is True

    def test_keeps_crashed_error_without_exc_info(self):
        record = make_record(msg="session crashed")
        assert self.filter.filter(record) is True

    def test_suppresses_direct_cancel_scope_error(self):
        exc = RuntimeError(
            "Attempted to exit a cancel scope that isn't the current one"
        )
        record = make_record(exc_info=(RuntimeError, exc, None))
        assert self.filter.filter(record) is False

    def test_keeps_unrelated_exception(self):
        exc = ValueError("totally unrelated failure")
        record = make_record(exc_info=(ValueError, exc, None))
        assert self.filter.filter(record) is True

    def test_detects_within_exception_group(self):
        inner = RuntimeError("Attempted to exit a cancel scope foo")
        group = FakeExceptionGroupError("group", [ValueError("x"), inner])
        assert self.filter._contains_cancel_scope_error(group) is True

    def test_detects_via_cause(self):
        inner = RuntimeError("Attempted to exit a cancel scope")
        outer = RuntimeError("wrapper")
        outer.__cause__ = inner
        assert self.filter._contains_cancel_scope_error(outer) is True

    def test_detects_via_context(self):
        inner = RuntimeError("Attempted to exit a cancel scope")
        outer = RuntimeError("wrapper")
        outer.__context__ = inner
        assert self.filter._contains_cancel_scope_error(outer) is True

    def test_no_false_positive(self):
        assert self.filter._contains_cancel_scope_error(ValueError("normal")) is False


EXPECTED_TOOLS = {
    "get_issue",
    "create_issue",
    "update_issue",
    "search",
    "estimate_compliance",
    "improve_compliance",
    "request_approval",
    "permission_prompt",
    "add_comment",
    "update_comment",
    "get_pull_request",
    "update_pull_request",
    "create_pull_request",
    "get_approval_status",
    "resolve_sbom_upstreams",
    "send_note",
    "run_flow",
    "get_execution",
}


@pytest.fixture
def mcp_server():
    return initialize_mcp_with_tools()


class TestInitializeMcpWithTools:
    def test_unused_servers_can_be_collected(self) -> None:
        """Framework callable caches must not own a previous MCP server."""
        references = [weakref.ref(initialize_mcp_with_tools()) for _ in range(3)]

        gc.collect()

        assert all(reference() is None for reference in references)

    def test_returns_dynamic_fastmcp(self, mcp_server):
        assert isinstance(mcp_server, DynamicFastMCP)

    def test_installs_cancel_scope_filter(self):
        logger = logging.getLogger("mcp.server.streamable_http_manager")
        before = [f for f in logger.filters if isinstance(f, CancelScopeErrorFilter)]
        initialize_mcp_with_tools()
        after = [f for f in logger.filters if isinstance(f, CancelScopeErrorFilter)]
        assert len(after) > len(before)

    @pytest.mark.asyncio
    async def test_all_expected_tools_registered(self, mcp_server):
        for name in EXPECTED_TOOLS:
            tool = await mcp_server.get_tool(name)
            assert tool is not None
            assert tool.name == name

    @pytest.mark.asyncio
    async def test_status_description_names_the_approval_route(
        self, mcp_server: DynamicFastMCP
    ) -> None:
        """Expose current terminology to clients discovering the polling tool."""
        tool = await mcp_server.get_tool("get_approval_status")
        assert "approval route" in tool.description.lower()

    @pytest.mark.asyncio
    async def test_unknown_tool_not_registered(self, mcp_server):
        assert await mcp_server.get_tool("definitely_not_a_tool") is None


@pytest.mark.asyncio
class TestRegisteredToolBehaviour:
    async def test_decline_comment_reaches_the_waiting_agent(
        self, mcp_server: DynamicFastMCP
    ) -> None:
        """A terminal denial reports the approver's reason in the tool result."""
        tool = await mcp_server.get_tool("get_approval_status")
        row = models.ApprovalRequest(
            id=uuid4(),
            account_id=uuid4(),
            status="declined",
            tool_name="send_reply",
            tool_args={},
            approver_comment="Check the delivery date first.",
            responses=[],
        )
        result = MagicMock()
        result.scalar_one_or_none.return_value = row
        events = MagicMock()
        events.scalars.return_value = []
        db = AsyncMock()
        db.execute.side_effect = [result, events]

        @asynccontextmanager
        async def session() -> AsyncIterator[AsyncMock]:
            yield db

        with (
            patch(
                "preloop.services.dynamic_fastmcp_http.get_current_user_context",
                return_value=SimpleNamespace(account_id=str(row.account_id)),
            ),
            patch("preloop.models.db.session.get_async_db_session", new=session),
        ):
            payload = json.loads(await tool.fn(request_id=str(row.id)))
        assert payload["status"] == "declined"
        assert payload["reason"] == row.approver_comment

    @pytest.mark.parametrize("source", ["builtin", "mcp"])
    async def test_approval_replay_uses_the_owning_live_server(
        self, mcp_server: DynamicFastMCP, source: str
    ) -> None:
        """Creating another server must not redirect an earlier callback."""
        other_server = initialize_mcp_with_tools()
        tool = await mcp_server.get_tool("get_approval_status")
        request_id = uuid4()
        account_id = uuid4()
        proxy_name = f"account_{str(account_id).replace('-', '_')}_get_issue"
        mcp_server._registered_proxied_tools.add(proxy_name)
        config = models.ToolConfiguration(id=uuid4(), tool_source=source)
        approval = models.ApprovalRequest(
            tool_configuration_id=config.id,
            tool_configuration=config,
            id=request_id,
            account_id=account_id,
            status="approved",
            tool_name="get_issue",
            tool_args={"issue": "ABC-1"},
            responses=[],
        )
        approval_result = MagicMock()
        approval_result.scalar_one_or_none.return_value = approval
        events_result = MagicMock()
        events_result.scalars.return_value = []
        db = AsyncMock()
        db.execute.side_effect = [approval_result, events_result, approval_result]
        db.run_sync.side_effect = lambda operation: operation(MagicMock())

        @asynccontextmanager
        async def session() -> AsyncIterator[AsyncMock]:
            yield db

        with (
            patch(
                "preloop.services.dynamic_fastmcp_http.get_current_user_context",
                return_value=SimpleNamespace(account_id=str(account_id)),
            ),
            patch("preloop.models.db.session.get_async_db_session", new=session),
            patch.object(
                mcp_server,
                "call_registered_tool_without_policy",
                new=AsyncMock(return_value="Replay completed"),
            ) as replay,
            patch.object(
                other_server,
                "call_registered_tool_without_policy",
                new=AsyncMock(),
            ) as other_replay,
            patch(
                "preloop.services.approval_service._log_approval_tool_executed_async"
            ) as audit,
            patch(
                "preloop.services.initialize_mcp._announce_replay", new=AsyncMock()
            ) as announced,
        ):
            result = json.loads(await tool.fn(request_id=str(request_id)))

        assert audit.call_args.kwargs["extra_details"]["tool_source"] == source
        assert audit.call_args.kwargs["tool_name"] == "get_issue"
        assert [call.args for call in announced.await_args_list] == [
            (request_id, "running"),
            (request_id, "executed"),
        ]
        assert result["tool_result"] == {"text": "Replay completed"}
        assert result["approval_outcome"]["required"] is True
        assert result["approval_outcome"]["status"] == "approved"
        # A registered proxy can share the built-in's name. Replay the recorded source.
        replay.assert_awaited_once_with(
            proxy_name if source == "mcp" else "get_issue",
            {"issue": "ABC-1"},
            account_id=str(account_id),
        )
        other_replay.assert_not_awaited()

    @pytest.mark.parametrize(
        ("source", "legacy_hook", "question"),
        [
            ("agent", False, False),
            ("mcp", False, False),
            ("builtin", False, True),
            (None, True, False),
            (None, False, True),
        ],
    )
    async def test_pending_poll_counts_private_declines(
        self,
        mcp_server: DynamicFastMCP,
        source: str | None,
        legacy_hook: bool,
        question: bool,
    ) -> None:
        """Only built-in questions can deliver an answer on a later turn."""
        tool = await mcp_server.get_tool("get_approval_status")
        row = models.ApprovalRequest(
            id=uuid4(),
            account_id=uuid4(),
            status="pending",
            tool_name="ask_user",
            rule_context={"tool_source": source} if source else {},
            tool_args={"_preloop_source": "native"} if legacy_hook else {},
            responses=[{"decision": "declined", "comment": "private example"}],
        )
        result = MagicMock()
        result.scalar_one_or_none.return_value = row
        events = MagicMock()
        events.scalars.return_value = []
        db = AsyncMock()
        db.execute.side_effect = [result, events]

        @asynccontextmanager
        async def session() -> AsyncIterator[AsyncMock]:
            yield db

        with (
            patch(
                "preloop.services.dynamic_fastmcp_http.get_current_user_context",
                return_value=SimpleNamespace(account_id=str(row.account_id)),
            ),
            patch("preloop.models.db.session.get_async_db_session", new=session),
            patch(
                "preloop.services.approval_service.ApprovalService.expire_if_overdue",
                new=AsyncMock(return_value=None),
            ),
        ):
            payload = await tool.fn(request_id=str(row.id))
        assert json.loads(payload)["status"] == "pending"
        assert json.loads(payload)["decline_count"] == 1
        assert "private example" not in payload
        assert json.loads(payload)["poll_interval_seconds"] == 15
        message = json.loads(payload)["message"]
        assert "every 15 seconds" in message
        assert "while the request is open" in message
        assert ("Do not finish your turn" in message) is not question
        assert ("Nothing will wake you up" in message) is not question
        assert "100 seconds" not in message

    async def test_approval_replay_honours_flow_tool_aliases(
        self, mcp_server: DynamicFastMCP
    ) -> None:
        """A flow allowing the deprecated ``search`` may call ``search_issues``
        (#1044 alias); its approved call must replay, not be refused."""
        tool = await mcp_server.get_tool("get_approval_status")
        request_id = uuid4()
        account_id = uuid4()
        approval = models.ApprovalRequest(
            tool_configuration_id=uuid4(),
            id=request_id,
            account_id=account_id,
            execution_id=uuid4(),
            status="approved",
            tool_name="search_issues",
            tool_args={"query": "x"},
            responses=[],
        )
        approval_result = MagicMock()
        approval_result.scalar_one_or_none.return_value = approval
        events_result = MagicMock()
        events_result.scalars.return_value = []
        db = AsyncMock()
        db.execute.side_effect = [approval_result, events_result, approval_result]
        db.run_sync.side_effect = lambda operation: operation(MagicMock())

        @asynccontextmanager
        async def session() -> AsyncIterator[AsyncMock]:
            yield db

        with (
            patch(
                "preloop.services.dynamic_fastmcp_http.get_current_user_context",
                return_value=SimpleNamespace(
                    account_id=str(account_id),
                    allowed_flow_tools=["search"],
                    flow_execution_id=approval.execution_id,
                ),
            ),
            patch("preloop.models.db.session.get_async_db_session", new=session),
            patch.object(
                mcp_server,
                "call_registered_tool_without_policy",
                new=AsyncMock(return_value="found"),
            ) as replay,
            patch(
                "preloop.services.approval_service._log_approval_tool_executed_async"
            ),
        ):
            result = json.loads(await tool.fn(request_id=str(request_id)))

        replay.assert_awaited_once()
        assert "tool_execution_error" not in result

    @pytest.mark.parametrize("tool_name", ["deploy", "release.deploy-prod"])
    async def test_approval_replay_uses_namespaced_name_for_proxied_tool(
        self, mcp_server: DynamicFastMCP, tool_name: str
    ) -> None:
        """An external MCP tool is registered under the account namespace."""
        tool = await mcp_server.get_tool("get_approval_status")
        request_id = uuid4()
        account_id = uuid4()
        internal = f"account_{str(account_id).replace('-', '_')}_{tool_name}"
        config = models.ToolConfiguration(id=uuid4(), tool_source="mcp")
        approval = models.ApprovalRequest(
            tool_configuration_id=config.id,
            tool_configuration=config,
            id=request_id,
            account_id=account_id,
            status="approved",
            tool_name=tool_name,
            tool_args={"env": "dev"},
            responses=[],
        )
        approval_result = MagicMock()
        approval_result.scalar_one_or_none.return_value = approval
        events_result = MagicMock()
        events_result.scalars.return_value = []
        db = AsyncMock()
        db.execute.side_effect = [approval_result, events_result, approval_result]
        db.run_sync.side_effect = lambda operation: operation(MagicMock())

        @asynccontextmanager
        async def session() -> AsyncIterator[AsyncMock]:
            yield db

        mcp_server._registered_proxied_tools.add(internal)
        try:
            with (
                patch(
                    "preloop.services.dynamic_fastmcp_http.get_current_user_context",
                    return_value=SimpleNamespace(account_id=str(account_id)),
                ),
                patch("preloop.models.db.session.get_async_db_session", new=session),
                patch.object(
                    mcp_server,
                    "call_registered_tool_without_policy",
                    new=AsyncMock(return_value="Deployed"),
                ) as replay,
                patch(
                    "preloop.services.approval_service._log_approval_tool_executed_async"
                ),
            ):
                json.loads(await tool.fn(request_id=str(request_id)))
        finally:
            mcp_server._registered_proxied_tools.discard(internal)

        replay.assert_awaited_once_with(
            internal, {"env": "dev"}, account_id=str(account_id)
        )

    @pytest.mark.parametrize(
        "channel,match",
        [
            ("api_key_id", True),
            ("api_key_id", False),
            ("oauth_client_id", False),
            ("managed_agent_id", True),
            ("managed_agent_id", False),
        ],
    )
    async def test_tool_set_approval_replay_requires_original_caller(
        self, mcp_server: DynamicFastMCP, channel: str, match: bool
    ) -> None:
        """The tool set endpoint preserves the original caller's replay authority."""
        from preloop.services.dynamic_mcp_server import UserContext
        from preloop.services.mcp_http import MCPPathRewriteMiddleware

        account_id = str(uuid4())
        caller = UserContext(str(uuid4()), account_id, "Member")
        setattr(caller, channel, str(uuid4()))
        if channel == "managed_agent_id":
            caller.api_key_id = str(uuid4())
        transport = AsyncMock()
        middleware = MCPPathRewriteMiddleware(transport)
        await middleware(
            {"type": "http", "path": "/mcp/v1/sets/support"}, AsyncMock(), AsyncMock()
        )
        caller.tool_set_slug = transport.await_args.args[0]["preloop.tool_set_slug"]
        original = caller.set_approval_caller()
        if not match:
            setattr(caller, channel, "other")
        approval = models.ApprovalRequest(
            tool_configuration_id=uuid4(),
            id=uuid4(),
            account_id=account_id,
            status="approved",
            tool_name="desk_read",
            tool_args={},
            responses=[],
            managed_agent_id=original["agent_id"],
            api_key_id=original["api_key_id"],
            rule_context={"tool_set_caller": original, "mcp_execution": "poll"},
        )
        result = MagicMock()
        result.scalar_one_or_none.return_value = approval
        events = MagicMock()
        events.scalars.return_value = []
        db = AsyncMock()
        db.execute.side_effect = [result, events, result]
        db.run_sync.side_effect = lambda operation: operation(MagicMock())

        @asynccontextmanager
        async def session() -> AsyncIterator[AsyncMock]:
            yield db

        tool = await mcp_server.get_tool("get_approval_status")
        with (
            patch(
                "preloop.services.dynamic_fastmcp_http.get_current_user_context",
                return_value=caller,
            ),
            patch("preloop.models.db.session.get_async_db_session", new=session),
            patch.object(
                mcp_server,
                "call_registered_tool_without_policy",
                new=AsyncMock(return_value="Read"),
            ) as replay,
            patch(
                "preloop.services.approval_service._log_approval_tool_executed_async"
            ),
        ):
            response = json.loads(await tool.fn(request_id=str(approval.id)))
        if match:
            replay.assert_awaited_once()
        else:
            replay.assert_not_awaited()
            assert response == {
                "error": f"Approval request '{approval.id}' not found or access denied"
            }
            assert db.execute.await_count == 1

    async def test_approval_replay_refuses_tool_outside_flow_allow_list(
        self, mcp_server: DynamicFastMCP
    ) -> None:
        """get_approval_status is exposed to every allow-listed flow so a
        parked run can finish an approved call; it must not become a way to
        run a tool the flow was never allowed to call."""
        tool = await mcp_server.get_tool("get_approval_status")
        request_id = uuid4()
        account_id = uuid4()
        approval = models.ApprovalRequest(
            tool_configuration_id=uuid4(),
            id=request_id,
            account_id=account_id,
            execution_id=uuid4(),
            status="approved",
            tool_name="create_issue",
            tool_args={"title": "x"},
            responses=[],
        )
        approval_result = MagicMock()
        approval_result.scalar_one_or_none.return_value = approval
        events_result = MagicMock()
        events_result.scalars.return_value = []
        db = AsyncMock()
        db.execute.side_effect = [approval_result, events_result, approval_result]
        db.run_sync.side_effect = lambda operation: operation(MagicMock())

        @asynccontextmanager
        async def session() -> AsyncIterator[AsyncMock]:
            yield db

        with (
            patch(
                "preloop.services.dynamic_fastmcp_http.get_current_user_context",
                return_value=SimpleNamespace(
                    account_id=str(account_id),
                    flow_execution_id=approval.execution_id,
                    allowed_flow_tools=["get_pull_request", "update_pull_request"],
                ),
            ),
            patch("preloop.models.db.session.get_async_db_session", new=session),
            patch.object(
                mcp_server,
                "call_registered_tool_without_policy",
                new=AsyncMock(return_value="should not run"),
            ) as replay,
        ):
            result = json.loads(await tool.fn(request_id=str(request_id)))

        replay.assert_not_awaited()
        assert result == {
            "error": f"Approval request '{request_id}' not found or access denied"
        }
        assert approval.tool_result is None

    @pytest.mark.parametrize(
        "markers",
        [
            {
                "_preloop_tool_origin": "native",
                "_preloop_source": "claude_code",
                "_preloop_origin": {"session_id": "native-session", "model": None},
            },
            {"_preloop_tool_origin": "native"},
            # Recorded before the marker existed: hook stamps only.
            {
                "_preloop_source": "claude_code",
                "_preloop_origin": {"session_id": "native-session", "model": None},
            },
        ],
    )
    async def test_approved_native_tool_is_not_replayed(
        self, mcp_server: DynamicFastMCP, markers: dict
    ) -> None:
        """A native harness approval keeps its decision apart from execution.

        The permission hook records native calls such as Claude Code's
        ``ToolSearch`` in the same table. Preloop cannot run a native tool and
        the harness does not resume the call once its hook has returned, so
        the poll reports the decision and how to proceed instead of failing
        with an unknown-tool error (#2595).
        """
        tool = await mcp_server.get_tool("get_approval_status")
        request_id = uuid4()
        account_id = uuid4()
        approval = models.ApprovalRequest(
            tool_configuration_id=uuid4(),
            id=request_id,
            account_id=account_id,
            status="approved",
            tool_name="ToolSearch",
            tool_args={"query": "select:mcp__example__status", **markers},
            responses=[],
        )
        approval_result = MagicMock()
        approval_result.scalar_one_or_none.return_value = approval
        events_result = MagicMock()
        events_result.scalars.return_value = []
        db = AsyncMock()
        db.execute.side_effect = [approval_result, events_result, approval_result]
        db.run_sync.side_effect = lambda operation: operation(MagicMock())

        @asynccontextmanager
        async def session() -> AsyncIterator[AsyncMock]:
            yield db

        with (
            patch(
                "preloop.services.dynamic_fastmcp_http.get_current_user_context",
                return_value=SimpleNamespace(account_id=str(account_id)),
            ),
            patch("preloop.models.db.session.get_async_db_session", new=session),
            patch.object(
                mcp_server,
                "call_registered_tool_without_policy",
                new=AsyncMock(side_effect=AssertionError("must not replay")),
            ) as replay,
        ):
            result = json.loads(await tool.fn(request_id=str(request_id)))

        replay.assert_not_awaited()
        assert result["status"] == "approved"
        assert "tool_execution_error" not in result
        assert "tool_result" not in result
        assert result["execution"] == "not_run_hook_recorded"
        assert result["tool_origin"] == "native"
        assert "ToolSearch" in result["hook_call_note"]
        assert "native tool" in result["hook_call_note"]
        assert "again" in result["hook_call_note"]
        # A native grant is claimed later through ``tool_result IS NULL``.
        assert approval.tool_result is None

    def _approved(self, tool_name: str, tool_args: dict) -> tuple:
        request_id = uuid4()
        account_id = uuid4()
        approval = models.ApprovalRequest(
            tool_configuration_id=uuid4(),
            id=request_id,
            account_id=account_id,
            status="approved",
            tool_name=tool_name,
            tool_args=tool_args,
            responses=[],
        )
        approval_result = MagicMock()
        approval_result.scalar_one_or_none.return_value = approval
        events_result = MagicMock()
        events_result.scalars.return_value = []
        db = AsyncMock()
        db.execute.side_effect = [approval_result, events_result, approval_result]
        db.run_sync.side_effect = lambda operation: operation(MagicMock())

        @asynccontextmanager
        async def session() -> AsyncIterator[AsyncMock]:
            yield db

        return approval, request_id, account_id, session

    async def test_hook_recorded_mcp_approval_reports_decision_only(
        self, mcp_server: DynamicFastMCP
    ) -> None:
        """An MCP call the hook recorded is the harness's call to re-issue.

        Its stored arguments carry hook bookkeeping and the harness's own
        ``mcp__server__tool`` name, so a server-side replay would fail; the
        poll reports the decision with the MCP origin instead (#2595).
        """
        tool = await mcp_server.get_tool("get_approval_status")
        approval, request_id, account_id, session = self._approved(
            "mcp__preloop__get_issue",
            {
                "issue": "ABC-1",
                "_preloop_tool_origin": "mcp",
                "_preloop_source": "claude_code",
                "cwd": "/work",
            },
        )
        with (
            patch(
                "preloop.services.dynamic_fastmcp_http.get_current_user_context",
                return_value=SimpleNamespace(account_id=str(account_id)),
            ),
            patch("preloop.models.db.session.get_async_db_session", new=session),
            patch.object(
                mcp_server,
                "call_registered_tool_without_policy",
                new=AsyncMock(side_effect=AssertionError("must not replay")),
            ) as replay,
        ):
            result = json.loads(await tool.fn(request_id=str(request_id)))

        replay.assert_not_awaited()
        assert result["execution"] == "not_run_hook_recorded"
        assert result["tool_origin"] == "mcp"
        assert "MCP tool call" in result["hook_call_note"]
        assert "tool_execution_error" not in result
        assert approval.tool_result is None

    async def test_mcp_dispatcher_approval_still_replays_exact_arguments(
        self, mcp_server: DynamicFastMCP
    ) -> None:
        """An approval from the MCP dispatcher carries no hook markers."""
        tool = await mcp_server.get_tool("get_approval_status")
        _approval, request_id, account_id, session = self._approved(
            "get_issue", {"issue": "ABC-1"}
        )
        with (
            patch(
                "preloop.services.dynamic_fastmcp_http.get_current_user_context",
                return_value=SimpleNamespace(account_id=str(account_id)),
            ),
            patch("preloop.models.db.session.get_async_db_session", new=session),
            patch.object(
                mcp_server,
                "call_registered_tool_without_policy",
                new=AsyncMock(return_value="Replay completed"),
            ) as replay,
            patch(
                "preloop.services.approval_service._log_approval_tool_executed_async"
            ),
        ):
            result = json.loads(await tool.fn(request_id=str(request_id)))

        replay.assert_awaited_once_with(
            "get_issue", {"issue": "ABC-1"}, account_id=str(account_id)
        )
        assert "hook_call_note" not in result

    async def _fn(self, mcp_server, name):
        tool = await mcp_server.get_tool(name)
        return tool.fn

    async def test_no_user_context_returns_error(self, mcp_server):
        fn = await self._fn(mcp_server, "get_issue")
        with patch(
            "preloop.services.dynamic_fastmcp_http.get_current_user_context",
            return_value=None,
        ):
            result = await fn(issue="ABC-1")
        assert result == "Error: No user context available"

    async def test_approval_denied_returns_error(self, mcp_server):
        fn = await self._fn(mcp_server, "get_issue")
        user_ctx = SimpleNamespace(account_id=str(uuid4()), username="u")
        with (
            patch(
                "preloop.services.dynamic_fastmcp_http.get_current_user_context",
                return_value=user_ctx,
            ),
            patch(
                "preloop.services.initialize_mcp.require_approval",
                new=AsyncMock(return_value=(False, "Approval denied by policy")),
            ),
        ):
            result = await fn(issue="ABC-1")
        assert result == "Approval denied by policy"

    @pytest.mark.parametrize("approved", [True, False])
    async def test_comment_approval_preserves_target(
        self, mcp_server: DynamicFastMCP, approved: bool
    ) -> None:
        """Only dispatch the exact issue URL submitted for approval."""
        fn = await self._fn(mcp_server, "add_comment")
        target = "https://gitlab.example.com/group/project/-/issues/1"
        with (
            patch(
                "preloop.services.dynamic_fastmcp_http.get_current_user_context",
                return_value=SimpleNamespace(account_id=str(uuid4())),
            ),
            patch(
                "preloop.services.initialize_mcp.require_approval",
                new=AsyncMock(return_value=(approved, None if approved else "denied")),
            ) as approval,
            patch(
                "preloop.api.endpoints.mcp.add_comment",
                new=AsyncMock(return_value=MagicMock()),
            ) as dispatch,
        ):
            await fn(target=target, comment="Example")
        approval.assert_awaited_once()
        arguments = approval.await_args.kwargs["arguments"]
        assert arguments["target"] == target
        if approved:
            dispatch.assert_awaited_once_with(**arguments)
        else:
            dispatch.assert_not_awaited()

    async def test_approval_granted_calls_router(self, mcp_server):
        fn = await self._fn(mcp_server, "get_issue")
        user_ctx = SimpleNamespace(account_id=str(uuid4()), username="u")
        router_result = MagicMock()
        router_result.model_dump_json.return_value = '{"issue": "ok"}'
        with (
            patch(
                "preloop.services.dynamic_fastmcp_http.get_current_user_context",
                return_value=user_ctx,
            ),
            patch(
                "preloop.services.initialize_mcp.require_approval",
                new=AsyncMock(return_value=(True, None)),
            ),
            patch(
                "preloop.api.endpoints.mcp.get_issue",
                new=AsyncMock(return_value=router_result),
            ) as mock_router,
        ):
            result = await fn(issue="ABC-1")
        assert result == '{"issue": "ok"}'
        mock_router.assert_awaited_once_with("ABC-1", include=None)

    async def test_resolve_sbom_upstreams_no_user_context(self, mcp_server):
        fn = await self._fn(mcp_server, "resolve_sbom_upstreams")
        with patch(
            "preloop.services.dynamic_fastmcp_http.get_current_user_context",
            return_value=None,
        ):
            result = await fn(components=[{"name": "JPEGDEC", "version": "1.2.8"}])
        assert result == "Error: No user context available"

    async def test_resolve_sbom_upstreams_calls_service(self, mcp_server):
        fn = await self._fn(mcp_server, "resolve_sbom_upstreams")
        user_ctx = SimpleNamespace(account_id=str(uuid4()), username="u")
        report = {
            "resolved": [],
            "unresolved": [],
            "stats": {
                "requested": 0,
                "resolved": 0,
                "unresolved": 0,
                "by_source": {},
            },
            "registry_status": {
                "arduino_index": "not queried",
                "platformio": "not queried",
            },
        }
        with (
            patch(
                "preloop.services.dynamic_fastmcp_http.get_current_user_context",
                return_value=user_ctx,
            ),
            patch(
                "preloop.services.initialize_mcp.require_approval",
                new=AsyncMock(return_value=(True, None)),
            ),
            patch(
                "preloop.services.sbom_upstream_resolver.resolve_components",
                new=AsyncMock(return_value=report),
            ) as mock_resolve,
        ):
            result = await fn(components=[{"name": "JPEGDEC", "version": "1.2.8"}])
        import json

        assert json.loads(result) == report
        mock_resolve.assert_awaited_once_with([{"name": "JPEGDEC", "version": "1.2.8"}])

    async def test_resolve_sbom_upstreams_invalid_input_returns_error(self, mcp_server):
        """Malformed component entries surface as an error string, never
        an exception (the tool is called from unattended flow runs)."""
        fn = await self._fn(mcp_server, "resolve_sbom_upstreams")
        user_ctx = SimpleNamespace(account_id=str(uuid4()), username="u")
        with (
            patch(
                "preloop.services.dynamic_fastmcp_http.get_current_user_context",
                return_value=user_ctx,
            ),
            patch(
                "preloop.services.initialize_mcp.require_approval",
                new=AsyncMock(return_value=(True, None)),
            ),
        ):
            result = await fn(components=[{"name": "JPEGDEC"}])
        assert result.startswith("Error:")
        assert "version" in result

    async def test_send_note_no_user_context(self, mcp_server):
        """No identity, no note: the tool cannot guess who is writing."""
        fn = await self._fn(mcp_server, "send_note")
        with patch(
            "preloop.services.dynamic_fastmcp_http.get_current_user_context",
            return_value=None,
        ):
            result = await fn(text="hi", agent_id=str(uuid4()))
        assert result == "Error: No user context available"

    async def test_send_note_signs_with_the_calling_identity(self, mcp_server):
        """The author is read off the call's own context, never an argument."""
        import json

        fn = await self._fn(mcp_server, "send_note")
        caller_agent_id = uuid4()
        target_agent_id = uuid4()
        user_ctx = SimpleNamespace(
            account_id=str(uuid4()),
            username="u",
            managed_agent_id=str(caller_agent_id),
            runtime_session_id=None,
            api_key_id=None,
            flow_execution_id=None,
            runtime_principal_name="Reviewer",
        )
        service_result = {"ok": True, "note": {"note_id": "abc123"}}
        with (
            patch(
                "preloop.services.dynamic_fastmcp_http.get_current_user_context",
                return_value=user_ctx,
            ),
            patch(
                "preloop.services.initialize_mcp.require_approval",
                new=AsyncMock(return_value=(True, None)),
            ),
            patch(
                "preloop.models.db.session.get_db_session",
                return_value=iter([MagicMock()]),
            ),
            patch(
                "preloop.services.agent_send_note.send_note_from_agent",
                return_value=service_result,
            ) as mock_send,
        ):
            result = await fn(text="Rebase first.", agent_id=str(target_agent_id))

        assert json.loads(result) == service_result
        kwargs = mock_send.call_args.kwargs
        assert kwargs["account_id"] == user_ctx.account_id
        assert kwargs["author_agent_id"] == caller_agent_id
        assert kwargs["agent_id"] == str(target_agent_id)
        assert kwargs["text"] == "Rebase first."

    async def test_send_note_takes_its_lineage_from_the_context(self, mcp_server):
        """The run the note is scoped to is the one the platform recorded.

        An agent that could name its own execution could name any execution,
        and the note scope (#637) is keyed on exactly that id, so it comes
        off the authenticated context and never off an argument.
        """
        fn = await self._fn(mcp_server, "send_note")
        calling_execution = str(uuid4())
        user_ctx = SimpleNamespace(
            account_id=str(uuid4()),
            username="u",
            managed_agent_id=str(uuid4()),
            runtime_session_id=str(uuid4()),
            api_key_id=str(uuid4()),
            flow_execution_id=calling_execution,
            runtime_principal_type="managed_agent",
            runtime_principal_id=str(uuid4()),
            runtime_principal_name="Reviewer",
        )
        target_execution_id = str(uuid4())
        with (
            patch(
                "preloop.services.dynamic_fastmcp_http.get_current_user_context",
                return_value=user_ctx,
            ),
            patch(
                "preloop.services.initialize_mcp.require_approval",
                new=AsyncMock(return_value=(True, None)),
            ),
            patch(
                "preloop.models.db.session.get_db_session",
                return_value=iter([MagicMock()]),
            ),
            patch(
                "preloop.services.agent_send_note.send_note_from_agent",
                return_value={"ok": True, "note": {"note_id": "abc123"}},
            ) as mock_send,
        ):
            await fn(text="Rebase first.", execution_id=target_execution_id)

        kwargs = mock_send.call_args.kwargs
        assert kwargs["author_execution_id"] == calling_execution
        # The execution the agent named is the target, not the author.
        assert kwargs["execution_id"] == target_execution_id
        assert kwargs["subject_context"]["api_key_id"] == user_ctx.api_key_id
        assert kwargs["subject_context"]["runtime_session_id"] == (
            user_ctx.runtime_session_id
        )
        assert kwargs["subject_context"]["managed_agent_id"] == (
            user_ctx.managed_agent_id
        )

    async def test_send_note_returns_a_refusal_as_json(self, mcp_server):
        """A refusal reaches the model as data it can act on, not a stack."""
        import json

        fn = await self._fn(mcp_server, "send_note")
        user_ctx = SimpleNamespace(
            account_id=str(uuid4()),
            username="u",
            managed_agent_id=str(uuid4()),
            runtime_session_id=None,
            api_key_id=None,
            flow_execution_id=None,
            runtime_principal_name="Reviewer",
        )
        refusal = {
            "ok": False,
            "error": {"code": "invalid_target", "message": "Name exactly one target"},
        }
        with (
            patch(
                "preloop.services.dynamic_fastmcp_http.get_current_user_context",
                return_value=user_ctx,
            ),
            patch(
                "preloop.services.initialize_mcp.require_approval",
                new=AsyncMock(return_value=(True, None)),
            ),
            patch(
                "preloop.models.db.session.get_db_session",
                return_value=iter([MagicMock()]),
            ),
            patch(
                "preloop.services.agent_send_note.send_note_from_agent",
                return_value=refusal,
            ),
        ):
            result = await fn(text="hi")

        assert json.loads(result) == refusal

    async def test_send_note_schema_matches_the_shared_definition(self, mcp_server):
        """One schema for the REST catalogue and the MCP registration."""
        from preloop.tools.builtin_defs import SEND_NOTE_TOOL

        tool = await mcp_server.get_tool("send_note")
        assert tool.parameters == SEND_NOTE_TOOL["schema"]
        assert tool.description == SEND_NOTE_TOOL["description"]

    async def test_removed_test_progress_tool_not_registered(self, mcp_server):
        """The old test_progress debug tool must no longer ship to users."""
        assert await mcp_server.get_tool("test_progress") is None

    async def test_report_progress_through_dynamic_fastmcp(self):
        """ctx.report_progress works for tools registered on DynamicFastMCP.

        Replaces the coverage previously provided by the user-visible
        test_progress tool with a throwaway tool registered only here.
        """
        from typing import Optional

        from fastmcp import Context

        mcp = DynamicFastMCP("test-progress-coverage")

        @mcp.tool()
        async def _progress_probe(count: int = 2, ctx: Optional[Context] = None) -> str:
            if not ctx:
                return "no context"
            for i in range(count):
                await ctx.report_progress(
                    progress=i + 1, total=count, message=f"step {i + 1}"
                )
            return f"done {count}"

        tool = await mcp.get_tool("_progress_probe")
        assert tool is not None

        ctx = MagicMock()
        ctx.report_progress = AsyncMock()
        result = await tool.fn(count=3, ctx=ctx)

        assert result == "done 3"
        assert ctx.report_progress.await_count == 3

    async def test_request_approval_no_user_context(self, mcp_server):
        fn = await self._fn(mcp_server, "request_approval")
        with patch(
            "preloop.services.dynamic_fastmcp_http.get_current_user_context",
            return_value=None,
        ):
            result = await fn(operation="deploy", context="prod", reasoning="needed")
        assert result == "Error: No user context available"

    async def test_request_approval_schema_matches_catalog(self, mcp_server):
        import inspect

        from preloop.tools.builtin_defs import REQUEST_APPROVAL_TOOL

        tool = await mcp_server.get_tool("request_approval")
        catalog = REQUEST_APPROVAL_TOOL["schema"]
        runtime = {
            name for name in inspect.signature(tool.fn).parameters if name != "ctx"
        }
        assert runtime == set(catalog["properties"])
        assert catalog["required"] == ["operation", "context", "reasoning"]
        assert "publication_candidates" not in catalog["required"]
        items = catalog["properties"]["publication_candidates"]["items"]
        assert items["required"] == ["repository_url", "branch", "base", "head_sha"]
        assert tool.description == REQUEST_APPROVAL_TOOL["description"]

    async def test_invalid_publication_candidates_do_not_call_require_approval(
        self, mcp_server
    ):
        fn = await self._fn(mcp_server, "request_approval")
        user_context = MagicMock()
        user_context.account_id = str(uuid4())
        user_context.username = "tester"
        with (
            patch(
                "preloop.services.dynamic_fastmcp_http.get_current_user_context",
                return_value=user_context,
            ),
            patch(
                "preloop.services.initialize_mcp.require_approval",
                new=AsyncMock(side_effect=AssertionError("must not create a row")),
            ),
        ):
            result = await fn(
                operation="publish",
                context="prod",
                reasoning="needed",
                publication_candidates=[
                    {
                        "repository_url": "https://github.com/example/firmware.git",
                        "branch": "preloop/change",
                        "base": "main",
                        "head_sha": "not-a-sha",
                    }
                ],
            )
        assert result.startswith("Error: publication_candidates")

    async def test_async_pending_payload_keeps_links_and_route(
        self, mcp_server: DynamicFastMCP
    ) -> None:
        """Both MCP outputs retain polling details alongside the route."""
        fn = await self._fn(mcp_server, "request_approval")
        workflow = MagicMock()
        workflow.id = uuid4()
        workflow.name = "Review"
        pending = (
            '{"status": "pending_approval", "request_id": "abc", '
            '"approval_console_url": "https://p.example/console/approval/abc"}'
        )
        user_context = MagicMock()
        user_context.account_id = str(uuid4())
        user_context.username = "tester"
        with (
            patch(
                "preloop.services.dynamic_fastmcp_http.get_current_user_context",
                return_value=user_context,
            ),
            patch(
                "preloop.models.db.session.get_db_session",
                return_value=iter([MagicMock()]),
            ),
            patch(
                "preloop.models.crud.crud_approval_workflow.get_default",
                return_value=workflow,
            ),
            patch(
                "preloop.services.initialize_mcp.require_approval",
                new=AsyncMock(return_value=(False, pending)),
            ),
        ):
            result = await fn(operation="deploy", context="prod", reasoning="needed")
        expected = {**json.loads(pending), "route": workflow.name}
        assert result.structured_content == expected
        assert json.loads(result.content[0].text) == expected


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "outcome", ["approved", "pending_approval", "declined", "expired"]
)
async def test_note_approval_precedes_delivery_and_keeps_target(mcp_server, outcome):
    tool = await mcp_server.get_tool("send_note")
    target = str(uuid4())
    workflow_id = str(uuid4())
    caller = SimpleNamespace(
        account_id=str(uuid4()),
        managed_agent_id=str(uuid4()),
        runtime_session_id=None,
        api_key_id=None,
        username="jane",
        runtime_principal_type="claude_code",
        runtime_principal_id="example-machine",
    )
    prepared = {
        "ok": False,
        "status": "requires_approval",
        "approval": {
            "workflow_id": workflow_id,
            "rule_context": {"rule_name": "Ask before contacting another run"},
            "facts": {
                "note_target_relation": "same_tree",
                "same_owner": True,
                "caller_user_can_steer_target": True,
            },
            "arguments": {"text": "Report progress.", "runtime_session_id": target},
        },
    }
    delivered = {"ok": True, "note": {"note_id": "example-note"}}
    service = MagicMock(side_effect=[prepared, delivered])
    response = json.dumps({"status": outcome, "request_id": "example-request"})

    async def approve(**kwargs):
        assert service.call_count == 1  # Nothing has been delivered while pending.
        assert kwargs["arguments"]["runtime_session_id"] == target
        assert "alias" not in kwargs["arguments"]
        assert kwargs["arguments"]["preloop_caller_session_id"] == "actual-session"
        assert kwargs["rule_context"]["note_facts"] == prepared["approval"]["facts"]
        return outcome == "approved", response

    with (
        patch(
            "preloop.services.dynamic_fastmcp_http.get_current_user_context",
            return_value=caller,
        ),
        patch(
            "preloop.models.db.session.get_db_session",
            side_effect=lambda: iter([MagicMock()]),
        ),
        patch(
            "preloop.services.initialize_mcp._mcp_caller_session_ids", return_value=[]
        ),
        patch("preloop.services.agent_send_note.send_note_from_agent", service),
        patch("preloop.services.initialize_mcp.require_approval", side_effect=approve),
    ):
        result = await tool.fn(
            text="Report progress.",
            alias="worker",
            preloop_caller_session_id="actual-session",
        )
    if outcome == "approved":
        assert json.loads(result) == delivered
        assert service.call_count == 2
        assert service.call_args.kwargs["approval_granted"] is True
        assert service.call_args.kwargs["runtime_session_id"] == target
    else:
        assert result == response
        assert service.call_count == 1


@pytest.mark.asyncio
async def test_approval_replay_carries_the_original_call_correlation_id(
    mcp_server: DynamicFastMCP,
) -> None:
    """The replayed upstream call reuses the paused call's correlation id."""
    from preloop.services.dynamic_fastmcp import _correlation_id_var

    tool = await mcp_server.get_tool("get_approval_status")
    request_id = uuid4()
    account_id = uuid4()
    approval = models.ApprovalRequest(
        tool_configuration_id=uuid4(),
        id=request_id,
        account_id=account_id,
        status="approved",
        tool_name="get_issue",
        tool_args={"issue": "ABC-1"},
        responses=[],
    )
    approval_result = MagicMock()
    approval_result.scalar_one_or_none.return_value = approval
    events_result = MagicMock()
    events_result.scalars.return_value = []
    db = AsyncMock()
    db.execute.side_effect = [approval_result, events_result, approval_result]

    @asynccontextmanager
    async def session() -> AsyncIterator[AsyncMock]:
        yield db

    seen: list = []

    async def replay(*args, **kwargs):
        seen.append(_correlation_id_var.get())
        return "Replay completed"

    lookup = AsyncMock(return_value="original-call")
    token = _correlation_id_var.set("polling-call")
    try:
        with (
            patch(
                "preloop.services.dynamic_fastmcp_http.get_current_user_context",
                return_value=SimpleNamespace(account_id=str(account_id)),
            ),
            patch("preloop.models.db.session.get_async_db_session", new=session),
            patch(
                "preloop.services.initialize_mcp._approval_correlation_id", new=lookup
            ),
            patch.object(mcp_server, "call_registered_tool_without_policy", new=replay),
            patch(
                "preloop.services.approval_service._log_approval_tool_executed_async"
            ),
        ):
            await tool.fn(request_id=str(request_id))
        assert seen == ["original-call"]
        assert _correlation_id_var.get() == "polling-call"
        lookup.assert_awaited_once_with(account_id, request_id)
    finally:
        _correlation_id_var.reset(token)


@pytest.mark.asyncio
async def test_restricted_poll_lifecycle(mcp_server: DynamicFastMCP) -> None:
    """Only the live originating session can claim or retrieve the operation."""
    import asyncio

    from preloop.models.crud import crud_restricted_runtime
    from preloop.services.dynamic_mcp_server import UserContext

    caller = UserContext(
        str(uuid4()),
        str(uuid4()),
        "Member",
        api_key_id=str(uuid4()),
        managed_agent_id=str(uuid4()),
        runtime_session_id=str(uuid4()),
        credential_type="restricted_runtime",
        api_key_scopes=("mcp:read", "mcp:write"),
    )
    caller.mcp_proxy_server_names = {"desk_read": "desk"}
    config = models.ToolConfiguration(
        id=uuid4(), tool_source="mcp", mcp_server_id=uuid4()
    )
    request = models.ApprovalRequest(
        id=uuid4(),
        account_id=caller.account_id,
        managed_agent_id=caller.managed_agent_id,
        api_key_id=caller.api_key_id,
        runtime_session_id=caller.runtime_session_id,
        tool_configuration=config,
        tool_configuration_id=config.id,
        status="pending",
        tool_name="desk_read",
        tool_args={"item": 1},
        responses=[],
        rule_context={
            "mcp_execution": "poll",
            "poll_resource": {"server_id": str(config.mcp_server_id), "tool": "read"},
        },
    )
    tool = await mcp_server.get_tool("get_approval_status")
    db = AsyncMock()
    db.run_sync.side_effect = lambda operation: operation(MagicMock())
    started, release = asyncio.Event(), asyncio.Event()

    async def execute(name: str, arguments: dict, *, account_id: str) -> str:
        assert name == f"account_{caller.account_id.replace('-', '_')}_desk_read"
        assert arguments == {"item": 1} and account_id == caller.account_id
        started.set()
        await release.wait()
        return "fixture"

    async def poll() -> dict:
        return json.loads(await tool.fn(request_id=str(request.id)))

    @asynccontextmanager
    async def session() -> AsyncIterator[AsyncMock]:
        yield db

    crud = "preloop.models.crud.approval_request."
    with (
        patch(
            "preloop.services.dynamic_fastmcp_http.get_current_user_context",
            return_value=caller,
        ),
        patch("preloop.models.db.session.get_async_db_session", new=session),
        patch(crud + "get_replay_request_async", return_value=request),
        patch(crud + "get_approval_request_async", return_value=request),
        patch.object(crud_restricted_runtime, "authorize") as authorize,
        patch(
            "preloop.services.approval_service.ApprovalService.expire_if_overdue",
            return_value=None,
        ) as expire,
        patch("preloop.services.approval_service.enqueue_approval_audit"),
        patch(
            "preloop.services.initialize_mcp._approval_correlation_id",
            return_value=None,
        ),
        patch.object(
            mcp_server, "call_registered_tool_without_policy", side_effect=execute
        ) as replay,
    ):
        denied = {
            "error": f"Approval request '{request.id}' not found or access denied"
        }
        for field in (
            "account_id",
            "api_key_id",
            "managed_agent_id",
            "runtime_session_id",
        ):
            with patch.object(caller, field, str(uuid4())):
                assert await poll() == denied
        with patch.object(caller, "api_key_scopes", ("mcp:read",)):
            assert await poll() == denied
        expire.assert_not_awaited()
        assert (await poll())["status"] == "pending"
        expire.assert_awaited_once()
        assert authorize.call_args.kwargs["server_id"] == config.mcp_server_id
        assert authorize.call_args.kwargs["upstream_tool"] == "read"
        for status in ("expired", "declined", "cancelled"):
            request.status = status
            assert (await poll())["status"] == status
        replay.assert_not_awaited()
        request.status = "approved"
        first = asyncio.create_task(poll())
        await asyncio.wait_for(started.wait(), timeout=2)
        assert (await poll())["status"] == "executing"
        release.set()
        assert (await first)["tool_result"] == {"text": "fixture"}
        assert (await poll())["tool_result"] == {"text": "fixture"}
        authorize.side_effect = crud_restricted_runtime.RestrictedRuntimeDeniedError(
            "revoked"
        )
        assert await poll() == denied
        replay.assert_awaited_once()


@pytest.mark.asyncio
async def test_poll_waits_for_wake_claim(mcp_server: DynamicFastMCP) -> None:
    """A poll racing a prompt sees no terminal result until delivery finishes."""
    from datetime import UTC, datetime

    from fastmcp.tools import FunctionTool

    from preloop.services import continuation
    from preloop.services.dynamic_mcp_server import UserContext

    request = models.ApprovalRequest(
        id=uuid4(),
        account_id=uuid4(),
        managed_agent_id=uuid4(),
        runtime_session_id=uuid4(),
        api_key_id=uuid4(),
        status="declined",
        tool_name="example",
        tool_args={},
        rule_context={
            "mcp_execution": "poll",
            continuation.RECEIPT_KEY: {
                "state": "sending",
                "at": datetime.now(UTC).isoformat(),
            },
        },
    )
    caller = UserContext(
        user_id=None,
        account_id=str(request.account_id),
        username="member",
        managed_agent_id=str(request.managed_agent_id),
        runtime_session_id=str(request.runtime_session_id),
        api_key_id=str(request.api_key_id),
    )
    db = AsyncMock()

    @asynccontextmanager
    async def session() -> AsyncIterator[AsyncMock]:
        yield db

    tool = await mcp_server.get_tool("get_approval_status")
    assert isinstance(tool, FunctionTool)
    crud = "preloop.models.crud.approval_request."
    with (
        patch(
            "preloop.services.dynamic_fastmcp_http.get_current_user_context",
            return_value=caller,
        ),
        patch("preloop.models.db.session.get_async_db_session", new=session),
        patch(crud + "get_replay_request_async", return_value=request),
        patch(crud + "get_replay_events_async", return_value=[]),
    ):
        result = json.loads(await tool.fn(request_id=str(request.id)))
        assert result["status"] == "pending"
        db.commit.assert_not_awaited()
        receipt = {"action": "prompt", "state": "sent"}
        request.rule_context = {
            "mcp_execution": "poll",
            continuation.RECEIPT_KEY: receipt,
        }
        result = json.loads(await tool.fn(request_id=str(request.id)))
        assert result["status"] == "declined"
        assert continuation.stored_receipt(request) == receipt
