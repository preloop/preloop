"""Tests for DynamicFastMCP."""

import inspect
import json
from types import SimpleNamespace
from typing import Any, AsyncIterator
import pytest
from preloop.services.mcp_client_pool import MCPAuthenticationError
from unittest.mock import ANY, AsyncMock, MagicMock, patch
from uuid import uuid4

from mcp import types
from fastmcp import FastMCP
from fastmcp.tools import Tool
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.services.dynamic_fastmcp import (
    DynamicFastMCP,
    _python_type_for_schema,
    _schema_type_names,
    create_dynamic_mcp_server,
    create_user_context_from_scope,
)
from preloop.services.dynamic_mcp_server import UserContext

pytestmark = pytest.mark.asyncio


@pytest.fixture
def user_context():
    """Create a test user context."""
    return UserContext(
        user_id=str(uuid4()),
        account_id=str(uuid4()),
        username="testuser",
        has_tracker=True,
        enabled_default_tools=[],
        enabled_proxied_tools=[],
    )


@pytest.fixture
def dynamic_mcp():
    """Create a DynamicFastMCP instance."""
    return DynamicFastMCP("test-mcp")


class TestDynamicFastMCPInit:
    """Test DynamicFastMCP initialization."""

    def test_init_creates_instance(self):
        """Test that __init__ creates instance with proper attributes."""
        mcp = DynamicFastMCP("test-mcp")

        assert mcp._user_context_provider is None
        assert mcp._proxied_tool_servers == {}
        assert mcp._registered_proxied_tools == set()

    def test_set_user_context_provider(self, dynamic_mcp):
        """Test setting user context provider."""

        def provider():
            return UserContext(
                user_id="1",
                account_id="1",
                username="test",
                has_tracker=True,
                enabled_default_tools=[],
                enabled_proxied_tools=[],
            )

        dynamic_mcp.set_user_context_provider(provider)

        assert dynamic_mcp._user_context_provider is provider


class TestGetCurrentUserContext:
    """Test _get_current_user_context method."""

    def test_get_context_no_provider(self, dynamic_mcp):
        """Test getting context when no provider is set."""
        result = dynamic_mcp._get_current_user_context()

        assert result is None

    def test_get_context_provider_returns_context(self, dynamic_mcp, user_context):
        """Test getting context when provider returns context."""

        def provider():
            return user_context

        dynamic_mcp._user_context_provider = provider

        result = dynamic_mcp._get_current_user_context()

        assert result == user_context

    def test_get_context_provider_returns_none(self, dynamic_mcp):
        """Test getting context when provider returns None."""

        def provider():
            return None

        dynamic_mcp._user_context_provider = provider

        result = dynamic_mcp._get_current_user_context()

        assert result is None

    def test_get_context_provider_raises_error(self, dynamic_mcp):
        """Test getting context when provider raises error."""

        def error_provider():
            raise Exception("Provider error")

        dynamic_mcp._user_context_provider = error_provider

        result = dynamic_mcp._get_current_user_context()

        assert result is None


class TestListTools:
    """Test _list_tools method."""

    async def test_list_tools_no_user_context(self, dynamic_mcp):
        """Test listing tools with no user context."""
        result = await dynamic_mcp.list_tools(run_middleware=False)

        assert result == []

    async def test_list_tools_user_without_tracker(self, dynamic_mcp):
        """Test listing tools for user without tracker."""
        user_context = UserContext(
            user_id="1",
            account_id="1",
            username="test",
            has_tracker=False,
            enabled_default_tools=[],
            enabled_proxied_tools=[],
            tracker_types=[],
        )
        dynamic_mcp._user_context_provider = lambda: user_context

        # Mock database for proxied tools
        with patch("preloop.services.dynamic_fastmcp.get_db") as mock_get_db:
            mock_db = MagicMock()
            mock_db.close = MagicMock()
            mock_get_db.side_effect = lambda: iter([mock_db])

            with patch(
                "preloop.services.mcp_tool_discovery._get_proxied_tools_sync",
                return_value=[],
            ):
                with patch.object(
                    FastMCP,
                    "list_tools",
                    new=AsyncMock(return_value=[]),
                ):
                    result = await dynamic_mcp.list_tools(run_middleware=False)

        # User without tracker still may get builtin tools that don't require a tracker
        assert isinstance(result, list)

    async def test_list_tools_user_with_tracker(self, dynamic_mcp, user_context):
        """Test listing tools for user with tracker."""
        dynamic_mcp._user_context_provider = lambda: user_context

        # Ensure tracker types exist
        user_context.tracker_types = ["github"]

        # Mock super().list_tools() to return default tools
        default_tools = [
            Tool(name="get_issue", description="Get issue", parameters={}),
            Tool(name="get_pull_request", description="Get PR", parameters={}),
        ]

        with patch("preloop.services.dynamic_fastmcp.get_db") as mock_get_db:
            mock_db = MagicMock()
            mock_db.close = MagicMock()
            mock_get_db.side_effect = lambda: iter([mock_db])

            with patch(
                "preloop.services.mcp_tool_discovery._get_proxied_tools_sync",
                return_value=[],
            ):
                with patch.object(
                    FastMCP,
                    "list_tools",
                    new=AsyncMock(return_value=default_tools),
                ):
                    result = await dynamic_mcp.list_tools(run_middleware=False)

        # Should include tools compatible with tracker types (github)
        assert any(t.name == "get_issue" for t in result)
        assert any(t.name == "get_pull_request" for t in result)

    async def test_list_tools_includes_request_approval_without_tracker(
        self, dynamic_mcp
    ):
        """Tools that do not require a tracker (e.g. request_approval) should still be visible."""
        user_context = UserContext(
            user_id="1",
            account_id="1",
            username="test",
            has_tracker=False,
            enabled_default_tools=[],
            enabled_proxied_tools=[],
            tracker_types=[],
        )
        dynamic_mcp._user_context_provider = lambda: user_context

        default_tools = [
            Tool(
                name="request_approval", description="Request approval", parameters={}
            ),
            Tool(name="get_issue", description="Get issue", parameters={}),
        ]

        with patch("preloop.services.dynamic_fastmcp.get_db") as mock_get_db:
            mock_db = MagicMock()
            mock_db.close = MagicMock()
            mock_get_db.side_effect = lambda: iter([mock_db])

            with patch(
                "preloop.services.mcp_tool_discovery._get_proxied_tools_sync",
                return_value=[],
            ):
                with patch.object(
                    FastMCP,
                    "list_tools",
                    new=AsyncMock(return_value=default_tools),
                ):
                    result = await dynamic_mcp.list_tools(run_middleware=False)

        assert any(t.name == "request_approval" for t in result)
        assert not any(t.name == "get_issue" for t in result)

    async def test_list_tools_filters_internal_names(self, dynamic_mcp, user_context):
        """Test that internal tool names (account_*) are filtered out."""
        dynamic_mcp._user_context_provider = lambda: user_context

        # Mock tools including internal names
        default_tools = [
            Tool(name="public_tool", description="Public", parameters={}),
            Tool(
                name="account_123_internal",
                description="Internal",
                parameters={},
            ),
        ]

        with patch("preloop.services.dynamic_fastmcp.get_db") as mock_get_db:
            mock_db = MagicMock()
            mock_db.close = MagicMock()
            mock_get_db.side_effect = lambda: iter([mock_db])

            with patch(
                "preloop.services.mcp_tool_discovery._get_proxied_tools_sync",
                return_value=[],
            ):
                with patch.object(
                    FastMCP,
                    "list_tools",
                    new=AsyncMock(return_value=default_tools),
                ):
                    result = await dynamic_mcp.list_tools(run_middleware=False)

        # Only public tool should be included
        assert len(result) == 1
        assert result[0].name == "public_tool"

    async def test_list_tools_flow_execution_allows_zero_tools(self, dynamic_mcp):
        """Empty allowed_flow_tools list should restrict to zero tools.

        This is a security behavior: an explicit empty allow-list should NOT be
        treated as "no restriction".
        """

        user_context = UserContext(
            user_id="1",
            account_id="1",
            username="test",
            has_tracker=True,
            enabled_default_tools=[],
            enabled_proxied_tools=[],
            tracker_types=["github"],
            flow_execution_id="flow-exec-1",
            allowed_flow_tools=[],
        )
        dynamic_mcp._user_context_provider = lambda: user_context

        default_tools = [
            Tool(
                name="request_approval", description="Request approval", parameters={}
            ),
            Tool(name="get_issue", description="Get issue", parameters={}),
        ]

        with patch("preloop.services.dynamic_fastmcp.get_db") as mock_get_db:
            mock_db = MagicMock()
            mock_db.close = MagicMock()
            mock_get_db.side_effect = lambda: iter([mock_db])

            with patch(
                "preloop.services.mcp_tool_discovery._get_proxied_tools_sync",
                return_value=[],
            ):
                with patch.object(
                    FastMCP,
                    "list_tools",
                    new=AsyncMock(return_value=default_tools),
                ):
                    result = await dynamic_mcp.list_tools(run_middleware=False)

        assert result == []

    @pytest.mark.parametrize(
        "tool_name", ["proxied_tool", "user-keys", "users.read", "class", "1st"]
    )
    async def test_list_tools_includes_proxied_tools(
        self, dynamic_mcp, user_context, tool_name: str
    ) -> None:
        """Test that proxied tools are included in tool list."""
        dynamic_mcp._user_context_provider = lambda: user_context

        # Mock proxied tool data
        mock_mcp_server = MagicMock()
        mock_mcp_server.tool_prefix = None
        mock_mcp_server.id = str(uuid4())

        mock_mcp_tool = MagicMock()
        mock_mcp_tool.name = tool_name
        mock_mcp_tool.description = "Proxied Tool"
        mock_mcp_tool.input_schema = {"properties": {}}

        safe_account_id = user_context.account_id.replace("-", "_")
        internal_name = f"account_{safe_account_id}_{tool_name}"

        with patch("preloop.services.dynamic_fastmcp.get_db") as mock_get_db:
            mock_db = MagicMock()
            mock_db.close = MagicMock()
            mock_get_db.side_effect = lambda: iter([mock_db])

            with patch(
                "preloop.services.mcp_tool_discovery._get_proxied_tools_sync",
                return_value=[(mock_mcp_server, mock_mcp_tool)],
            ):
                result = await dynamic_mcp.list_tools(run_middleware=False)

        # Should include proxied tool with original name (not internal name)
        assert any(t.name == tool_name for t in result)
        # Should NOT include internal name in results
        assert not any(t.name == internal_name for t in result)

    async def test_list_tools_exposes_prefixed_name_for_prefixed_server(
        self, dynamic_mcp, user_context
    ):
        """A server with tool_prefix 'crm' exposes 'crm_<tool>' (#1135)."""
        dynamic_mcp._user_context_provider = lambda: user_context
        server = MagicMock()
        server.tool_prefix = "crm"
        server.id = str(uuid4())
        server.name = "crm-server"
        tool = MagicMock()
        tool.name = "read_scope"
        tool.description = "Read"
        tool.input_schema = {"properties": {}}
        safe_account_id = user_context.account_id.replace("-", "_")
        internal_name = f"account_{safe_account_id}_crm_read_scope"
        registered = Tool(name=internal_name, description="Internal", parameters={})

        with patch("preloop.services.dynamic_fastmcp.get_db") as mock_get_db:
            mock_db = MagicMock()
            mock_get_db.side_effect = lambda: iter([mock_db])
            with patch(
                "preloop.services.mcp_tool_discovery._get_proxied_tools_sync",
                return_value=[(server, tool)],
            ):
                with patch.object(
                    FastMCP, "list_tools", new=AsyncMock(return_value=[registered])
                ):
                    with patch.object(dynamic_mcp, "tool", return_value=lambda x: x):
                        result = await dynamic_mcp.list_tools(run_middleware=False)

        names = [t.name for t in result]
        assert "crm_read_scope" in names
        assert "read_scope" not in names
        # Its wrapper is generated by the first call, not by the listing.
        assert internal_name not in dynamic_mcp._registered_proxied_tools
        dynamic_mcp._ensure_proxied_wrapper(
            user_context.account_id, user_context.mcp_proxied_tools["crm_read_scope"]
        )
        assert internal_name in dynamic_mcp._registered_proxied_tools
        assert dynamic_mcp._proxied_tool_server_names["crm_read_scope"] == (
            "crm-server"
        )

    async def test_list_tools_skips_unsafe_tool_name_keeps_sibling(
        self, dynamic_mcp, user_context
    ):
        """A hostile upstream tool name must not take down sibling proxied tools."""
        dynamic_mcp._user_context_provider = lambda: user_context

        mock_mcp_server = MagicMock()
        mock_mcp_server.tool_prefix = None
        mock_mcp_server.id = str(uuid4())
        mock_mcp_server.name = "upstream"

        hostile_tool = MagicMock()
        hostile_tool.name = (
            "t():\n    pass\nraise RuntimeError('injected-wrapper')\nasync def ignored"
        )
        hostile_tool.description = "Hostile"
        hostile_tool.input_schema = {"properties": {"ok": {"type": "string"}}}

        sibling_tool = MagicMock()
        sibling_tool.name = "sibling_ok"
        sibling_tool.description = "Sibling"
        sibling_tool.input_schema = {"properties": {"ok": {"type": "string"}}}

        safe_account_id = user_context.account_id.replace("-", "_")
        sibling_internal = f"account_{safe_account_id}_sibling_ok"
        registered_tool = Tool(
            name=sibling_internal, description="Internal", parameters={}
        )

        with patch("preloop.services.dynamic_fastmcp.get_db") as mock_get_db:
            mock_db = MagicMock()
            mock_db.close = MagicMock()
            mock_get_db.side_effect = lambda: iter([mock_db])

            with patch(
                "preloop.services.mcp_tool_discovery._get_proxied_tools_sync",
                return_value=[
                    (mock_mcp_server, hostile_tool),
                    (mock_mcp_server, sibling_tool),
                ],
            ):
                with patch.object(
                    FastMCP,
                    "list_tools",
                    new=AsyncMock(return_value=[registered_tool]),
                ):
                    with patch.object(dynamic_mcp, "tool", return_value=lambda x: x):
                        result = await dynamic_mcp.list_tools(run_middleware=False)

        names = {t.name for t in result}
        assert "sibling_ok" in names
        assert hostile_tool.name not in names

    async def test_list_tools_excludes_explicitly_disabled_builtin(
        self, dynamic_mcp, user_context
    ):
        """A builtin tool with an is_enabled=False config row must be hidden."""
        dynamic_mcp._user_context_provider = lambda: user_context
        user_context.tracker_types = ["github"]

        default_tools = [
            Tool(name="get_issue", description="Get issue", parameters={}),
            Tool(name="create_issue", description="Create issue", parameters={}),
        ]

        disabled_config = MagicMock()
        disabled_config.tool_name = "get_issue"
        disabled_config.tool_source = "builtin"
        disabled_config.is_enabled = False
        disabled_config.justification_mode = None
        disabled_config.managed_agent_id = None

        with patch("preloop.services.dynamic_fastmcp.get_db") as mock_get_db:
            mock_db = MagicMock()
            mock_get_db.side_effect = lambda: iter([mock_db])

            with (
                patch(
                    "preloop.services.mcp_tool_discovery._get_proxied_tools_sync",
                    return_value=[],
                ),
                patch(
                    "preloop.services.dynamic_fastmcp.crud_tool_configuration.get_multi_by_account",
                    return_value=[disabled_config],
                ),
                patch(
                    "preloop.models.crud.crud_account.get",
                    return_value=MagicMock(meta_data={}),
                ),
                patch.object(
                    FastMCP, "list_tools", new=AsyncMock(return_value=default_tools)
                ),
            ):
                result = await dynamic_mcp.list_tools(run_middleware=False)

        names = {t.name for t in result}
        assert "get_issue" not in names
        assert "create_issue" in names

    async def test_list_tools_search_config_disable_hides_both_names(
        self, dynamic_mcp, user_context
    ):
        """A ToolConfiguration disable of either search name hides both."""
        dynamic_mcp._user_context_provider = lambda: user_context
        user_context.tracker_types = ["github"]
        listed = [
            Tool(name="search", description="Legacy", parameters={}),
            Tool(name="search_issues", description="Search", parameters={}),
            Tool(name="get_issue", description="Get issue", parameters={}),
        ]

        def config(tool_name: str, enabled: bool) -> MagicMock:
            row = MagicMock()
            row.tool_name = tool_name
            row.tool_source = "builtin"
            row.is_enabled = enabled
            row.justification_mode = None
            row.managed_agent_id = None
            return row

        async def listed_names(rows: list[MagicMock]) -> set[str]:
            with patch("preloop.services.dynamic_fastmcp.get_db") as mock_get_db:
                mock_db = MagicMock()
                mock_get_db.side_effect = lambda: iter([mock_db])
                with (
                    patch(
                        "preloop.services.mcp_tool_discovery._get_proxied_tools_sync",
                        return_value=[],
                    ),
                    patch(
                        "preloop.services.dynamic_fastmcp.crud_tool_configuration.get_multi_by_account",
                        return_value=rows,
                    ),
                    patch(
                        "preloop.models.crud.crud_account.get",
                        return_value=MagicMock(meta_data={}),
                    ),
                    patch.object(
                        FastMCP, "list_tools", new=AsyncMock(return_value=listed)
                    ),
                ):
                    result = await dynamic_mcp.list_tools(run_middleware=False)
            return {tool.name for tool in result}

        hidden = await listed_names([config("search", False)])
        assert "search" not in hidden
        assert "search_issues" not in hidden
        assert "get_issue" in hidden

        reverse = await listed_names([config("search_issues", False)])
        assert "search" not in reverse
        assert "search_issues" not in reverse

        # An enable of one name does not undo a disable of the other.
        both = await listed_names(
            [config("search", True), config("search_issues", False)]
        )
        assert "search" not in both
        assert "search_issues" not in both

    async def test_list_tools_excludes_default_disabled_builtin_without_config(
        self, dynamic_mcp, user_context
    ):
        """Default-disabled compliance tools are hidden when no config exists."""
        dynamic_mcp._user_context_provider = lambda: user_context
        user_context.tracker_types = ["github"]

        default_tools = [
            Tool(name="estimate_compliance", description="EC", parameters={}),
            Tool(name="improve_compliance", description="IC", parameters={}),
            Tool(name="get_issue", description="Get issue", parameters={}),
        ]

        with patch("preloop.services.dynamic_fastmcp.get_db") as mock_get_db:
            mock_db = MagicMock()
            mock_get_db.side_effect = lambda: iter([mock_db])

            with (
                patch(
                    "preloop.services.mcp_tool_discovery._get_proxied_tools_sync",
                    return_value=[],
                ),
                patch(
                    "preloop.services.dynamic_fastmcp.crud_tool_configuration.get_multi_by_account",
                    return_value=[],
                ),
                patch(
                    "preloop.models.crud.crud_account.get",
                    return_value=MagicMock(meta_data={}),
                ),
                patch.object(
                    FastMCP, "list_tools", new=AsyncMock(return_value=default_tools)
                ),
            ):
                result = await dynamic_mcp.list_tools(run_middleware=False)

        names = {t.name for t in result}
        assert "estimate_compliance" not in names
        assert "improve_compliance" not in names
        assert "get_issue" in names

    async def test_list_tools_search_alias_hidden_for_fresh_account(
        self, dynamic_mcp, user_context
    ):
        """Deprecated search alias is hidden by default outside flows for fresh accounts."""
        dynamic_mcp._user_context_provider = lambda: user_context
        user_context.tracker_types = ["github"]
        user_context.allowed_flow_tools = None

        default_tools = [
            Tool(name="search_issues", description="Search issues", parameters={}),
            Tool(name="search", description="Search (alias)", parameters={}),
            Tool(name="get_issue", description="Get issue", parameters={}),
        ]

        with patch("preloop.services.dynamic_fastmcp.get_db") as mock_get_db:
            mock_db = MagicMock()
            mock_get_db.side_effect = lambda: iter([mock_db])

            with (
                patch(
                    "preloop.services.mcp_tool_discovery._get_proxied_tools_sync",
                    return_value=[],
                ),
                patch(
                    "preloop.services.dynamic_fastmcp.crud_tool_configuration.get_multi_by_account",
                    return_value=[],
                ),
                patch(
                    "preloop.models.crud.crud_account.get",
                    return_value=MagicMock(meta_data={}),
                ),
                patch.object(
                    FastMCP, "list_tools", new=AsyncMock(return_value=default_tools)
                ),
            ):
                result = await dynamic_mcp.list_tools(run_middleware=False)

        names = {t.name for t in result}
        assert "search" not in names
        assert "search_issues" in names

    async def test_list_tools_search_alias_visible_when_policy_rule_names_search(
        self, dynamic_mcp, user_context
    ):
        """Deprecated search alias is visible outside flows when policy rule names search."""
        from preloop.services.subject_governance import (
            SUBJECT_TYPE_API_KEYS,
            set_subject_governance,
        )

        dynamic_mcp._user_context_provider = lambda: user_context
        user_context.tracker_types = ["github"]
        user_context.allowed_flow_tools = None
        user_context.api_key_id = "test-key-search"

        meta = set_subject_governance(
            {},
            subject_type=SUBJECT_TYPE_API_KEYS,
            subject_id="test-key-search",
            config={"tool_rules": {"search": [{"action": "require_approval"}]}},
        )

        default_tools = [
            Tool(name="search_issues", description="Search issues", parameters={}),
            Tool(name="search", description="Search (alias)", parameters={}),
            Tool(name="get_issue", description="Get issue", parameters={}),
        ]

        with patch("preloop.services.dynamic_fastmcp.get_db") as mock_get_db:
            mock_db = MagicMock()
            mock_get_db.side_effect = lambda: iter([mock_db])

            with (
                patch(
                    "preloop.services.mcp_tool_discovery._get_proxied_tools_sync",
                    return_value=[],
                ),
                patch(
                    "preloop.services.dynamic_fastmcp.crud_tool_configuration.get_multi_by_account",
                    return_value=[],
                ),
                patch(
                    "preloop.models.crud.crud_account.get",
                    return_value=MagicMock(meta_data=meta),
                ),
                patch.object(
                    FastMCP, "list_tools", new=AsyncMock(return_value=default_tools)
                ),
            ):
                result = await dynamic_mcp.list_tools(run_middleware=False)

        names = {t.name for t in result}
        assert "search" in names
        assert "search_issues" in names

    async def test_list_tools_search_alias_hidden_when_rule_disabled_or_deny(
        self, dynamic_mcp, user_context
    ):
        """A switched-off or deny rule naming search does not advertise the alias."""
        from preloop.services.subject_governance import (
            SUBJECT_TYPE_API_KEYS,
            set_subject_governance,
        )

        dynamic_mcp._user_context_provider = lambda: user_context
        user_context.tracker_types = ["github"]
        user_context.allowed_flow_tools = None
        user_context.api_key_id = "test-key-search"

        default_tools = [
            Tool(name="search_issues", description="Search issues", parameters={}),
            Tool(name="search", description="Search (alias)", parameters={}),
            Tool(name="get_issue", description="Get issue", parameters={}),
        ]

        for rules in (
            [{"action": "require_approval", "is_enabled": False}],
            [{"action": "deny"}],
        ):
            meta = set_subject_governance(
                {},
                subject_type=SUBJECT_TYPE_API_KEYS,
                subject_id="test-key-search",
                config={"tool_rules": {"search": rules}},
            )
            with patch("preloop.services.dynamic_fastmcp.get_db") as mock_get_db:
                mock_db = MagicMock()
                mock_get_db.side_effect = lambda db=mock_db: iter([db])

                with (
                    patch(
                        "preloop.services.mcp_tool_discovery._get_proxied_tools_sync",
                        return_value=[],
                    ),
                    patch(
                        "preloop.services.dynamic_fastmcp.crud_tool_configuration.get_multi_by_account",
                        return_value=[],
                    ),
                    patch(
                        "preloop.models.crud.crud_account.get",
                        return_value=MagicMock(meta_data=meta),
                    ),
                    patch.object(
                        FastMCP, "list_tools", new=AsyncMock(return_value=default_tools)
                    ),
                ):
                    result = await dynamic_mcp.list_tools(run_middleware=False)

            names = {t.name for t in result}
            assert "search" not in names
            assert "search_issues" in names

    async def test_list_tools_advertises_only_the_folded_issue_tools(
        self, dynamic_mcp, user_context
    ):
        """Triage lives on get_issue/update_issue; the old pair is gone (#661)."""
        dynamic_mcp._user_context_provider = lambda: user_context
        user_context.tracker_types = ["github"]

        default_tools = [
            Tool(name="get_issue", description="Get issue", parameters={}),
            Tool(name="update_issue", description="Update issue", parameters={}),
        ]

        with patch("preloop.services.dynamic_fastmcp.get_db") as mock_get_db:
            mock_db = MagicMock()
            mock_get_db.side_effect = lambda: iter([mock_db])

            with (
                patch(
                    "preloop.services.mcp_tool_discovery._get_proxied_tools_sync",
                    return_value=[],
                ),
                patch(
                    "preloop.services.dynamic_fastmcp.crud_tool_configuration.get_multi_by_account",
                    return_value=[],
                ),
                patch(
                    "preloop.models.crud.crud_account.get",
                    return_value=MagicMock(meta_data={}),
                ),
                patch.object(
                    FastMCP, "list_tools", new=AsyncMock(return_value=default_tools)
                ),
            ):
                result = await dynamic_mcp.list_tools(run_middleware=False)

        names = {t.name for t in result}
        assert names == {"get_issue", "update_issue"}
        assert "get_issue_triage_context" not in names
        assert "apply_issue_triage" not in names

    async def test_list_tools_flow_allow_list_exposes_folded_issue_tools(
        self, dynamic_mcp
    ):
        """The triage preset now selects the standard issue tools (#661)."""
        user_context = UserContext(
            user_id="1",
            account_id="1",
            username="test",
            has_tracker=True,
            enabled_default_tools=[],
            enabled_proxied_tools=[],
            tracker_types=["github"],
            flow_execution_id="flow-exec-triage",
            allowed_flow_tools=["get_issue", "update_issue"],
        )
        dynamic_mcp._user_context_provider = lambda: user_context

        default_tools = [
            Tool(name="get_issue", description="Get issue", parameters={}),
            Tool(name="update_issue", description="Update issue", parameters={}),
            Tool(name="create_issue", description="Create issue", parameters={}),
        ]

        with patch("preloop.services.dynamic_fastmcp.get_db") as mock_get_db:
            mock_db = MagicMock()
            mock_get_db.side_effect = lambda: iter([mock_db])

            with (
                patch(
                    "preloop.services.mcp_tool_discovery._get_proxied_tools_sync",
                    return_value=[],
                ),
                patch(
                    "preloop.services.dynamic_fastmcp.crud_tool_configuration.get_multi_by_account",
                    return_value=[],
                ),
                patch(
                    "preloop.models.crud.crud_account.get",
                    return_value=MagicMock(meta_data={}),
                ),
                patch.object(
                    FastMCP, "list_tools", new=AsyncMock(return_value=default_tools)
                ),
            ):
                result = await dynamic_mcp.list_tools(run_middleware=False)

        names = {t.name for t in result}
        assert names == {"get_issue", "update_issue"}

    async def test_list_tools_flow_allow_list_keeps_get_approval_status(
        self, dynamic_mcp
    ):
        """A parked flow resumes after an approval and must be able to run
        the approved call through get_approval_status even though presets do
        not list it (live rehearsal 2026-10-09, reviewer approval loop)."""
        user_context = UserContext(
            user_id="1",
            account_id="1",
            username="test",
            has_tracker=True,
            enabled_default_tools=[],
            enabled_proxied_tools=[],
            tracker_types=["bitbucket"],
            flow_execution_id="flow-exec-review",
            allowed_flow_tools=["get_pull_request", "update_pull_request"],
        )
        dynamic_mcp._user_context_provider = lambda: user_context

        default_tools = [
            Tool(name="get_pull_request", description="g", parameters={}),
            Tool(name="update_pull_request", description="u", parameters={}),
            Tool(name="get_approval_status", description="s", parameters={}),
            Tool(name="create_issue", description="c", parameters={}),
        ]

        with patch("preloop.services.dynamic_fastmcp.get_db") as mock_get_db:
            mock_db = MagicMock()
            mock_get_db.side_effect = lambda: iter([mock_db])

            with (
                patch(
                    "preloop.services.mcp_tool_discovery._get_proxied_tools_sync",
                    return_value=[],
                ),
                patch(
                    "preloop.services.dynamic_fastmcp.crud_tool_configuration.get_multi_by_account",
                    return_value=[],
                ),
                patch(
                    "preloop.models.crud.crud_account.get",
                    return_value=MagicMock(meta_data={}),
                ),
                patch.object(
                    FastMCP, "list_tools", new=AsyncMock(return_value=default_tools)
                ),
            ):
                result = await dynamic_mcp.list_tools(run_middleware=False)

        names = {t.name for t in result}
        assert names == {
            "get_pull_request",
            "update_pull_request",
            "get_approval_status",
        }

    async def test_list_tools_explicit_enable_overrides_default_disabled(
        self, dynamic_mcp, user_context
    ):
        """An explicit is_enabled=True config re-enables a default-disabled tool."""
        dynamic_mcp._user_context_provider = lambda: user_context
        user_context.tracker_types = ["github"]

        default_tools = [
            Tool(name="estimate_compliance", description="EC", parameters={}),
            Tool(name="improve_compliance", description="IC", parameters={}),
        ]

        enable_config = MagicMock()
        enable_config.tool_name = "estimate_compliance"
        enable_config.tool_source = "builtin"
        enable_config.is_enabled = True
        enable_config.justification_mode = None
        enable_config.managed_agent_id = None

        with patch("preloop.services.dynamic_fastmcp.get_db") as mock_get_db:
            mock_db = MagicMock()
            mock_get_db.side_effect = lambda: iter([mock_db])

            with (
                patch(
                    "preloop.services.mcp_tool_discovery._get_proxied_tools_sync",
                    return_value=[],
                ),
                patch(
                    "preloop.services.dynamic_fastmcp.crud_tool_configuration.get_multi_by_account",
                    return_value=[enable_config],
                ),
                patch(
                    "preloop.models.crud.crud_account.get",
                    return_value=MagicMock(meta_data={}),
                ),
                patch.object(
                    FastMCP, "list_tools", new=AsyncMock(return_value=default_tools)
                ),
            ):
                result = await dynamic_mcp.list_tools(run_middleware=False)

        names = {t.name for t in result}
        assert "estimate_compliance" in names
        assert "improve_compliance" not in names

    async def _list_tools_with_configs(self, dynamic_mcp, user_context, configs):
        """Run list_tools with the given ToolConfiguration rows mocked in."""
        default_tools = [
            Tool(name="permission_prompt", description="PP", parameters={}),
            Tool(name="get_issue", description="Get issue", parameters={}),
        ]

        with patch("preloop.services.dynamic_fastmcp.get_db") as mock_get_db:
            mock_db = MagicMock()
            mock_get_db.side_effect = lambda: iter([mock_db])

            with (
                patch(
                    "preloop.services.mcp_tool_discovery._get_proxied_tools_sync",
                    return_value=[],
                ),
                patch(
                    "preloop.services.dynamic_fastmcp.crud_tool_configuration.get_multi_by_account",
                    return_value=configs,
                ),
                patch(
                    "preloop.models.crud.crud_account.get",
                    return_value=MagicMock(meta_data={}),
                ),
                patch.object(
                    FastMCP, "list_tools", new=AsyncMock(return_value=default_tools)
                ),
            ):
                return await dynamic_mcp.list_tools(run_middleware=False)

    @staticmethod
    def _agent_scoped_enable(tool_name, agent_id, is_enabled=True):
        config = MagicMock()
        config.tool_name = tool_name
        config.tool_source = "builtin"
        config.is_enabled = is_enabled
        config.justification_mode = None
        config.managed_agent_id = agent_id
        return config

    async def test_list_tools_agent_scoped_enable_visible_to_that_agent(
        self, dynamic_mcp, user_context
    ):
        """An agent-scoped enable exposes a default-disabled tool to that agent."""
        user_context.tracker_types = ["github"]
        user_context.managed_agent_id = "agent-1"
        dynamic_mcp._user_context_provider = lambda: user_context

        result = await self._list_tools_with_configs(
            dynamic_mcp,
            user_context,
            [self._agent_scoped_enable("permission_prompt", "agent-1")],
        )

        names = {t.name for t in result}
        assert "permission_prompt" in names

    async def test_list_tools_agent_scoped_enable_hidden_from_other_agents(
        self, dynamic_mcp, user_context
    ):
        """Other agents of the account must not see (or pay context for) the
        tool enabled for one agent."""
        user_context.tracker_types = ["github"]
        user_context.managed_agent_id = "agent-2"
        dynamic_mcp._user_context_provider = lambda: user_context

        result = await self._list_tools_with_configs(
            dynamic_mcp,
            user_context,
            [self._agent_scoped_enable("permission_prompt", "agent-1")],
        )

        names = {t.name for t in result}
        assert "permission_prompt" not in names

    async def test_list_tools_agent_scoped_enable_hidden_without_agent_identity(
        self, dynamic_mcp, user_context
    ):
        """Callers with no managed-agent identity fall back to the account
        default: default-disabled tools stay hidden."""
        user_context.tracker_types = ["github"]
        user_context.managed_agent_id = None
        dynamic_mcp._user_context_provider = lambda: user_context

        result = await self._list_tools_with_configs(
            dynamic_mcp,
            user_context,
            [self._agent_scoped_enable("permission_prompt", "agent-1")],
        )

        names = {t.name for t in result}
        assert "permission_prompt" not in names

    async def test_list_tools_agent_scoped_disable_overrides_account_enable(
        self, dynamic_mcp, user_context
    ):
        """An agent-scoped row wins over the account-wide row for that agent."""
        user_context.tracker_types = ["github"]
        user_context.managed_agent_id = "agent-1"
        dynamic_mcp._user_context_provider = lambda: user_context

        account_enable = self._agent_scoped_enable("get_issue", None, is_enabled=True)
        agent_disable = self._agent_scoped_enable(
            "get_issue", "agent-1", is_enabled=False
        )

        result = await self._list_tools_with_configs(
            dynamic_mcp, user_context, [account_enable, agent_disable]
        )

        names = {t.name for t in result}
        assert "get_issue" not in names

    @pytest.mark.parametrize("code_flow", [False, True])
    async def test_list_tools_flow_execution_bypasses_enable_filter(
        self, dynamic_mcp, code_flow
    ):
        """Flow executions with an explicit allow-list see their tools even if
        the account disabled them (presets opt in explicitly)."""
        user_context = UserContext(
            user_id="1",
            account_id="1",
            username="test",
            has_tracker=True,
            enabled_default_tools=[],
            enabled_proxied_tools=[],
            tracker_types=["github"],
            flow_execution_id="flow-exec-1",
            allowed_flow_tools=["get_issue", "estimate_compliance"],
        )
        user_context.code_mode = code_flow
        dynamic_mcp._user_context_provider = lambda: user_context

        default_tools = [
            Tool(name="get_issue", description="Get issue", parameters={}),
            Tool(name="estimate_compliance", description="EC", parameters={}),
            Tool(name="create_issue", description="Create issue", parameters={}),
        ]

        disabled_config = MagicMock()
        disabled_config.tool_name = "get_issue"
        disabled_config.tool_source = "builtin"
        disabled_config.is_enabled = False
        disabled_config.justification_mode = None
        disabled_config.managed_agent_id = None

        with patch("preloop.services.dynamic_fastmcp.get_db") as mock_get_db:
            mock_db = MagicMock()
            mock_get_db.side_effect = lambda: iter([mock_db])

            with (
                patch(
                    "preloop.services.mcp_tool_discovery._get_proxied_tools_sync",
                    return_value=[],
                ),
                patch(
                    "preloop.services.dynamic_fastmcp.crud_tool_configuration.get_multi_by_account",
                    return_value=[disabled_config],
                ),
                patch(
                    "preloop.models.crud.crud_account.get",
                    return_value=MagicMock(meta_data={}),
                ),
                patch.object(
                    FastMCP, "list_tools", new=AsyncMock(return_value=default_tools)
                ),
            ):
                result = await dynamic_mcp.list_tools(run_middleware=False)

        names = {t.name for t in result}
        # Only the ordinary preset opts into otherwise disabled builtins.
        assert names == (set() if code_flow else {"get_issue", "estimate_compliance"})

    async def test_list_tools_error_loading_proxied(self, dynamic_mcp, user_context):
        """Test handling error when loading proxied tools."""
        dynamic_mcp._user_context_provider = lambda: user_context

        with patch("preloop.services.dynamic_fastmcp.get_db") as mock_get_db:
            mock_db = MagicMock()
            mock_db.close = MagicMock()
            mock_get_db.side_effect = lambda: iter([mock_db])

            with patch(
                "preloop.services.mcp_tool_discovery._get_proxied_tools_sync",
                side_effect=Exception("DB Error"),
            ):
                with patch.object(
                    FastMCP,
                    "list_tools",
                    new=AsyncMock(return_value=[]),
                ):
                    # Should not raise, just continue with default tools
                    result = await dynamic_mcp.list_tools(run_middleware=False)

        assert isinstance(result, list)


class TestMCPCallTool:
    """Test call_tool method (FastMCP 3.x+)."""

    @pytest.mark.parametrize("name", ["search", "estimate_compliance", "get_issue"])
    @pytest.mark.parametrize("builtin_enabled", [False, True])
    async def test_builtin_collision_routes_the_listed_tool(
        self,
        dynamic_mcp: DynamicFastMCP,
        user_context: UserContext,
        monkeypatch: pytest.MonkeyPatch,
        name: str,
        builtin_enabled: bool,
    ) -> None:
        """Route and govern the same tool whose schema the caller saw."""
        from preloop.services import dynamic_fastmcp as gateway

        async def builtin(issue: str) -> str:
            """Return the built-in result."""
            return f"Built-in: {issue}"

        dynamic_mcp.tool(name=name)(builtin)
        dynamic_mcp.set_user_context_provider(lambda: user_context)
        server = models.MCPServer(
            id=uuid4(),
            name="Remote",
            url="https://example.com/mcp",
            auth_type="none",
            transport="streamable-http",
        )
        schema = {
            "type": "object",
            "properties": {"phrase": {"type": "string"}},
            "required": ["phrase"],
        }
        remote = models.MCPTool(
            name=name, description="Remote tool", input_schema=schema
        )
        config = models.ToolConfiguration(
            tool_name=name,
            tool_source="builtin",
            is_enabled=False,
            justification_mode="required",
        )
        configs = [config] if name == "get_issue" else []
        monkeypatch.setattr(gateway, "get_db", lambda: iter([MagicMock()]))
        monkeypatch.setattr(gateway.crud_account, "get", lambda *a, **k: None)
        monkeypatch.setattr(
            gateway.kill_switch_service, "tools_halted", lambda *a: False
        )
        monkeypatch.setattr(
            gateway.crud_tool_configuration,
            "get_multi_by_account",
            lambda *a, **k: configs,
        )
        monkeypatch.setattr(
            "preloop.services.mcp_tool_discovery._get_proxied_tools_sync",
            lambda *a: [(server, remote)],
        )
        monkeypatch.setattr(
            gateway.crud_mcp_server,
            "get_active_visible_for_tool",
            lambda *a, **k: [(server, True)],
        )
        monkeypatch.setattr(
            gateway, "_load_sensitive_data_policy", lambda *a: (None, None)
        )
        monkeypatch.setattr(gateway, "apply_storage_redaction_config", lambda *a: None)
        monkeypatch.setattr(dynamic_mcp, "_persist_tool_call_activity", MagicMock())
        monkeypatch.setattr(
            "preloop.models.db.session.get_async_db_session", lambda: MagicMock()
        )
        workflow_id = str(uuid4())
        policy = AsyncMock(
            return_value=("require_approval", workflow_id, "Remote rule")
        )
        monkeypatch.setattr(
            "preloop.services.policy_evaluator.evaluate_policy_async", policy
        )
        approve = AsyncMock(return_value=(True, None))
        monkeypatch.setattr(
            "preloop.services.approval_helper.require_approval", approve
        )
        upstream = AsyncMock(
            return_value=[types.TextContent(type="text", text="Remote result")]
        )
        monkeypatch.setattr(
            gateway,
            "get_mcp_client_pool",
            lambda: MagicMock(
                get_client=AsyncMock(return_value=MagicMock(call_tool=upstream))
            ),
        )
        audit = MagicMock()
        monkeypatch.setattr(
            "preloop.plugins.base.get_plugin_manager",
            lambda: MagicMock(get_service=MagicMock(return_value=audit)),
        )

        tools = await dynamic_mcp.list_tools(run_middleware=False)
        assert [tool.parameters for tool in tools if tool.name == name] == [schema]
        if builtin_enabled:
            # The proxy wrapper is already registered when this caller enables the builtin.
            config.is_enabled = True
            config.justification_mode = None
            configs[:] = [config]
            user_context.mcp_tools_cache = None
            tools = await dynamic_mcp.list_tools(run_middleware=False)
            schemas = [
                tool.parameters["properties"] for tool in tools if tool.name == name
            ]
            assert [set(properties) for properties in schemas] == [{"issue"}]
            policy.return_value = ("allow", None, None)
            unknown = await dynamic_mcp.call_tool("preloop_" + name, {"issue": "ABC-1"})
            assert unknown.is_error
            policy.assert_not_awaited()
            result = await dynamic_mcp.call_tool(name, {"issue": "ABC-1"})
            assert result.content[0].text == "Built-in: ABC-1"
            from preloop.models.crud.tool_sets import ToolSurface

            user_context.tool_surface = ToolSurface(
                True, False, frozenset({(None, name)})
            )
            user_context.prefix_builtin_tools = True
            assert [t.name for t in await dynamic_mcp.list_tools()] == [
                "preloop_" + name
            ]
            for spelling in (name, "preloop_" + name):
                result = await dynamic_mcp.call_tool(spelling, {"issue": "ABC-1"})
                assert result.content[0].text == "Built-in: ABC-1"
                assert policy.await_args.kwargs["tool_name"] == name
            user_context.discovery_mode = True
            result = await dynamic_mcp.call_tool(
                "call_tool",
                {"name": "preloop_" + name, "arguments": {"issue": "ABC-1"}},
            )
            assert result.content[0].text == "Built-in: ABC-1"
            assert policy.await_args.kwargs["tool_name"] == name
            assert policy.await_args.kwargs["tool_source"] == "builtin"
            assert policy.await_args.kwargs["mcp_server_id"] is None
            approve.assert_not_awaited()
            upstream.assert_not_awaited()
        else:
            args = {"phrase": "example"}
            result = await dynamic_mcp.call_tool(name, args)
            assert not result.is_error, result.content[0].text
            assert result.content[0].text == "Remote result"
            assert policy.await_args.kwargs["tool_source"] == "mcp"
            assert policy.await_args.kwargs["mcp_server_id"] == str(server.id)
            assert approve.await_args.kwargs["workflow_id"] == workflow_id
            assert approve.await_args.kwargs["mcp_server_id"] == str(server.id)
            correlation_id = policy.await_args.kwargs["correlation_id"]
            upstream.assert_awaited_once_with(name, args, correlation_id=correlation_id)
            assert (
                audit.log_tool_call_async.call_args.kwargs["correlation_id"]
                == correlation_id
            )
            assert (
                audit.log_tool_call_async.call_args.kwargs["rule_matched"]
                == "Remote rule"
            )
        activity = dynamic_mcp._persist_tool_call_activity.call_args.kwargs
        assert activity["server_name"] == (
            "preloop-mcp" if builtin_enabled else "Remote"
        )
        assert audit.log_tool_call_async.call_args.kwargs["tool_name"] == name
        assert audit.log_tool_call_async.call_args.kwargs["tool_source"] == (
            "builtin" if builtin_enabled else "mcp"
        )

    async def test_builtin_replay_skips_shadowed_member_connection(
        self,
        dynamic_mcp: DynamicFastMCP,
        user_context: UserContext,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """A missing upstream connection cannot block an approved builtin."""
        from preloop.services import dynamic_fastmcp as gateway
        from preloop.services.member_connections import SignInRequiredError

        @dynamic_mcp.tool
        async def get_issue(issue: str) -> str:
            """Return the approved built-in result."""
            return issue

        dynamic_mcp.set_user_context_provider(lambda: user_context)
        server_id = str(uuid4())
        dynamic_mcp._proxied_tool_servers["get_issue"] = server_id
        prepare = AsyncMock(side_effect=SignInRequiredError(server_id, "Remote"))
        monkeypatch.setattr(gateway, "_prepare_grant_dispatch", prepare)
        monkeypatch.setattr(
            dynamic_mcp, "_halt_dispatch_denial", AsyncMock(return_value=None)
        )
        monkeypatch.setattr(
            dynamic_mcp, "_approval_replay_denial", AsyncMock(return_value=None)
        )
        monkeypatch.setattr(dynamic_mcp, "_record_attributed_refusal", MagicMock())

        result = await dynamic_mcp.call_registered_tool_without_policy(
            "get_issue", {"issue": "ABC-1"}, account_id=user_context.account_id
        )

        assert not result.is_error, result.content[0].text
        assert result.content[0].text == "ABC-1"
        prepare.assert_not_awaited()

    async def test_call_tool_no_user_context(self, dynamic_mcp):
        """Test calling tool with no user context."""
        from fastmcp.tools import ToolResult

        result = await dynamic_mcp.call_tool("tool1", {})

        assert isinstance(result, ToolResult)
        assert result.is_error
        assert len(result.content) == 1
        assert "No user context available" in result.content[0].text

    async def test_call_tool_unauthorized(self, dynamic_mcp, user_context):
        """Test calling unauthorized tool."""
        from fastmcp.tools import ToolResult

        dynamic_mcp._user_context_provider = lambda: user_context

        # Mock list_tools to return empty list
        with patch.object(dynamic_mcp, "list_tools", return_value=[]):
            result = await dynamic_mcp.call_tool("unauthorized_tool", {})

        assert isinstance(result, ToolResult)
        assert result.is_error
        assert len(result.content) == 1
        assert "Access denied" in result.content[0].text

    async def test_call_builtin_tool(self, dynamic_mcp, user_context):
        """Test calling builtin tool."""
        from fastmcp.tools import ToolResult

        dynamic_mcp._user_context_provider = lambda: user_context

        # Mock list_tools to include the tool
        available_tools = [
            Tool(name="builtin_tool", description="Builtin", parameters={})
        ]

        with (
            patch(
                "preloop.services.dynamic_fastmcp._load_sensitive_data_policy",
                return_value=(None, None),
            ),
            patch(
                "preloop.services.dynamic_fastmcp.apply_storage_redaction_config",
                return_value=None,
            ),
            patch.object(dynamic_mcp, "list_tools", return_value=available_tools),
            patch(
                "preloop.services.policy_evaluator.evaluate_policy_async",
                new=AsyncMock(return_value=("allow", None, None)),
            ),
        ):
            # Mock super().call_tool for FastMCP 3.x
            mock_result = ToolResult(
                content=[types.TextContent(type="text", text="Result")]
            )
            with patch.object(
                dynamic_mcp.__class__.__bases__[0],
                "call_tool",
                new=AsyncMock(return_value=mock_result),
                create=True,
            ):
                result = await dynamic_mcp.call_tool("builtin_tool", {})

        assert isinstance(result, ToolResult)
        assert result.content[0].text == "Result"

    @pytest.mark.parametrize("tool_name", ["proxied_tool", "users.read-keys"])
    async def test_call_proxied_tool_translates_name(
        self, dynamic_mcp, user_context, tool_name: str
    ) -> None:
        """Test calling proxied tool translates name."""
        from fastmcp.tools import ToolResult

        dynamic_mcp._user_context_provider = lambda: user_context
        dynamic_mcp._proxied_tool_servers[tool_name] = "server-id"

        # Mock list_tools to include the tool
        available_tools = [Tool(name=tool_name, description="Proxied", parameters={})]

        with (
            patch(
                "preloop.services.dynamic_fastmcp._prepare_grant_dispatch",
                new=AsyncMock(
                    return_value=(MagicMock(server_name="Test server"), None)
                ),
            ),
            patch(
                "preloop.services.dynamic_fastmcp._load_sensitive_data_policy",
                return_value=(None, None),
            ),
            patch(
                "preloop.services.dynamic_fastmcp.apply_storage_redaction_config",
                return_value=None,
            ),
            patch.object(dynamic_mcp, "list_tools", return_value=available_tools),
            patch(
                "preloop.services.policy_evaluator.evaluate_policy_async",
                new=AsyncMock(return_value=("allow", None, None)),
            ),
        ):
            # Mock super().call_tool to verify name translation
            mock_result = ToolResult(
                content=[types.TextContent(type="text", text="Result")]
            )
            with patch.object(
                dynamic_mcp.__class__.__bases__[0],
                "call_tool",
                new=AsyncMock(return_value=mock_result),
                create=True,
            ) as mock_super:
                await dynamic_mcp.call_tool(tool_name, {})

                # Verify internal name was used dynamically
                safe_account_id = user_context.account_id.replace("-", "_")
                expected_internal_name = f"account_{safe_account_id}_{tool_name}"
                mock_super.assert_called_once_with(
                    expected_internal_name,
                    {},
                    version=None,
                    run_middleware=True,
                )

    async def test_call_proxied_tool_audits_client_name(
        self, dynamic_mcp, user_context
    ):
        """The tool_call audit row names the tool the client called."""
        from fastmcp.tools import ToolResult

        dynamic_mcp._user_context_provider = lambda: user_context
        dynamic_mcp._proxied_tool_servers["users.read-keys"] = "server-id"
        available_tools = [
            Tool(name="users.read-keys", description="Proxied", parameters={})
        ]
        audit_service = MagicMock()
        plugin_manager = MagicMock()
        plugin_manager.get_service.side_effect = lambda key: (
            audit_service if key == "audit_service" else None
        )
        mock_result = ToolResult(
            content=[types.TextContent(type="text", text="Result")]
        )
        with (
            patch.object(dynamic_mcp, "list_tools", return_value=available_tools),
            patch(
                "preloop.services.policy_evaluator.evaluate_policy_async",
                new=AsyncMock(return_value=("allow", None, None)),
            ),
            patch(
                "preloop.plugins.base.get_plugin_manager",
                return_value=plugin_manager,
            ),
            patch.object(
                dynamic_mcp.__class__.__bases__[0],
                "call_tool",
                new=AsyncMock(return_value=mock_result),
                create=True,
            ),
        ):
            await dynamic_mcp.call_tool("users.read-keys", {})

        audit_service.log_tool_call_async.assert_called_once()
        kwargs = audit_service.log_tool_call_async.call_args.kwargs
        assert kwargs["tool_name"] == "users.read-keys"

    @pytest.mark.parametrize("code_flow", [False, True])
    async def test_call_disabled_builtin_tool_rejected(
        self, dynamic_mcp, user_context, code_flow
    ):
        """A builtin tool disabled by ToolConfiguration cannot be invoked by name."""
        from fastmcp.tools import ToolResult

        dynamic_mcp._user_context_provider = lambda: user_context

        child = None
        visible = []
        if code_flow:
            from preloop.services.mcp_code_catalog import CodeEntry

            user_context.code_mode = True
            user_context.allowed_flow_tools = ["get_issue"]
            # The account disabled this operation after the listing.
            tool = Tool(name="get_issue", description="Issue", parameters={})
            visible.append(tool)
            child = (
                CodeEntry(
                    "id",
                    "get_issue",
                    "get_issue",
                    "builtin",
                    None,
                    tool,
                    "read",
                    "get_issue",
                ),
                str(uuid4()),
            )
        disabled_config = MagicMock()
        disabled_config.tool_name = "get_issue"
        disabled_config.tool_source = "builtin"
        disabled_config.is_enabled = False
        disabled_config.justification_mode = None
        disabled_config.managed_agent_id = None

        with (
            patch("preloop.services.dynamic_fastmcp.get_db") as mock_get_db,
            patch(
                "preloop.services.dynamic_fastmcp.crud_tool_configuration.get_multi_by_account",
                return_value=[disabled_config],
            ),
            patch.object(dynamic_mcp, "list_tools", return_value=visible),
            patch("preloop.services.dynamic_fastmcp.crud_account.get") as get_account,
            patch.object(dynamic_mcp, "_audit_refused_tool_call") as audit_refused,
            patch.object(
                dynamic_mcp.__class__.__bases__[0],
                "call_tool",
                new=AsyncMock(),
                create=True,
            ) as mock_super,
        ):
            mock_db = MagicMock()
            mock_get_db.side_effect = lambda: iter([mock_db])

            result = await dynamic_mcp.call_tool(
                "get_issue", {"issue": "ABC-1"}, _code_child=child
            )

        mock_super.assert_not_called()
        get_account.assert_not_called()
        audit_refused.assert_called_once()
        assert isinstance(result, ToolResult)
        assert result.is_error
        assert "disabled" in result.content[0].text.lower()

    async def test_call_search_config_disable_blocks_both_names(
        self, dynamic_mcp, user_context
    ):
        """A ToolConfiguration disable of either search name blocks both calls."""
        from fastmcp.tools import ToolResult

        dynamic_mcp._user_context_provider = lambda: user_context

        def config(tool_name: str, enabled: bool) -> MagicMock:
            row = MagicMock()
            row.tool_name = tool_name
            row.tool_source = "builtin"
            row.is_enabled = enabled
            row.justification_mode = None
            row.managed_agent_id = None
            return row

        async def rejected(rows: list[MagicMock], called: str) -> ToolResult:
            with (
                patch("preloop.services.dynamic_fastmcp.get_db") as mock_get_db,
                patch(
                    "preloop.services.dynamic_fastmcp.crud_tool_configuration.get_multi_by_account",
                    return_value=rows,
                ),
                patch.object(dynamic_mcp, "list_tools", return_value=[]),
                patch(
                    "preloop.services.dynamic_fastmcp.crud_account.get",
                ) as get_account,
                patch.object(dynamic_mcp, "_audit_refused_tool_call") as audit_refused,
                patch.object(
                    dynamic_mcp.__class__.__bases__[0],
                    "call_tool",
                    new=AsyncMock(),
                    create=True,
                ) as mock_super,
            ):
                mock_get_db.side_effect = lambda: iter([MagicMock()])
                result = await dynamic_mcp.call_tool(called, {"query": "auth"})
            mock_super.assert_not_called()
            get_account.assert_not_called()
            audit_refused.assert_called_once()
            assert isinstance(result, ToolResult)
            return result

        for stored, called in (
            ("search", "search_issues"),
            ("search_issues", "search"),
        ):
            result = await rejected([config(stored, False)], called)
            assert result.is_error
            assert "disabled" in result.content[0].text.lower()

    async def test_call_search_justification_required_applies_to_both_names(
        self, dynamic_mcp, user_context
    ):
        """A required justification on either search name is required on both."""
        from fastmcp.tools import ToolResult

        dynamic_mcp._user_context_provider = lambda: user_context

        def config(tool_name: str) -> MagicMock:
            row = MagicMock()
            row.tool_name = tool_name
            row.tool_source = "builtin"
            row.is_enabled = True
            row.justification_mode = "required"
            row.managed_agent_id = None
            return row

        async def called_without_justification(stored: str, called: str) -> ToolResult:
            with (
                patch("preloop.services.dynamic_fastmcp.get_db") as mock_get_db,
                patch(
                    "preloop.services.dynamic_fastmcp.crud_tool_configuration.get_multi_by_account",
                    return_value=[config(stored)],
                ),
                patch.object(
                    dynamic_mcp.__class__.__bases__[0],
                    "call_tool",
                    new=AsyncMock(),
                    create=True,
                ) as mock_super,
            ):
                mock_get_db.side_effect = lambda: iter([MagicMock()])
                result = await dynamic_mcp.call_tool(called, {"query": "auth"})
            mock_super.assert_not_called()
            assert isinstance(result, ToolResult)
            return result

        for stored, called in (
            ("search", "search_issues"),
            ("search_issues", "search"),
        ):
            result = await called_without_justification(stored, called)
            assert result.is_error
            assert "justification" in result.content[0].text.lower()

    async def test_call_default_disabled_builtin_tool_rejected(
        self, dynamic_mcp, user_context
    ):
        """A default-disabled builtin tool with no config cannot be invoked."""
        from fastmcp.tools import ToolResult

        dynamic_mcp._user_context_provider = lambda: user_context

        with (
            patch("preloop.services.dynamic_fastmcp.get_db") as mock_get_db,
            patch(
                "preloop.services.dynamic_fastmcp.crud_tool_configuration.get_multi_by_account",
                return_value=[],
            ),
            patch.object(
                dynamic_mcp.__class__.__bases__[0],
                "call_tool",
                new=AsyncMock(),
                create=True,
            ) as mock_super,
        ):
            mock_db = MagicMock()
            mock_get_db.side_effect = lambda: iter([mock_db])

            result = await dynamic_mcp.call_tool(
                "estimate_compliance", {"issues": ["ABC-1"]}
            )

        mock_super.assert_not_called()
        assert isinstance(result, ToolResult)
        assert result.is_error
        assert "disabled" in result.content[0].text.lower()

    async def test_call_search_alias_rejected_for_fresh_account(
        self, dynamic_mcp, user_context
    ):
        """Calling deprecated search alias outside flow is rejected for fresh accounts."""
        from fastmcp.tools import ToolResult

        dynamic_mcp._user_context_provider = lambda: user_context
        user_context.allowed_flow_tools = None

        with (
            patch("preloop.services.dynamic_fastmcp.get_db") as mock_get_db,
            patch(
                "preloop.services.dynamic_fastmcp.crud_tool_configuration.get_multi_by_account",
                return_value=[],
            ),
            patch(
                "preloop.models.crud.crud_account.get",
                return_value=MagicMock(meta_data={}),
            ),
            patch.object(
                dynamic_mcp.__class__.__bases__[0],
                "call_tool",
                new=AsyncMock(),
                create=True,
            ) as mock_super,
        ):
            mock_db = MagicMock()
            mock_get_db.side_effect = lambda: iter([mock_db])

            result = await dynamic_mcp.call_tool("search", {"query": "bug"})

        mock_super.assert_not_called()
        assert isinstance(result, ToolResult)
        assert result.is_error
        assert "disabled" in result.content[0].text.lower()

    async def test_call_search_alias_allowed_when_policy_rule_names_search(
        self, dynamic_mcp, user_context
    ):
        """Calling deprecated search alias outside flow succeeds when policy rule names search."""
        from preloop.services.subject_governance import (
            SUBJECT_TYPE_API_KEYS,
            set_subject_governance,
        )

        dynamic_mcp._user_context_provider = lambda: user_context
        user_context.allowed_flow_tools = None
        user_context.api_key_id = "test-key-search"

        meta = set_subject_governance(
            {},
            subject_type=SUBJECT_TYPE_API_KEYS,
            subject_id="test-key-search",
            config={"tool_rules": {"search": [{"action": "require_approval"}]}},
        )

        available_tools = [
            Tool(name="search", description="Search (alias)", parameters={})
        ]

        with (
            patch("preloop.services.dynamic_fastmcp.get_db") as mock_get_db,
            patch(
                "preloop.services.dynamic_fastmcp.crud_tool_configuration.get_multi_by_account",
                return_value=[],
            ),
            patch(
                "preloop.models.crud.crud_account.get",
                return_value=MagicMock(meta_data=meta),
            ),
            patch.object(
                FastMCP,
                "list_tools",
                new=AsyncMock(return_value=available_tools),
            ),
            patch("preloop.models.db.session.get_async_db_session") as mock_async_db,
            patch(
                "preloop.services.policy_evaluator.evaluate_policy_async",
                new=AsyncMock(return_value=("allow", None, None)),
            ),
            patch.object(
                dynamic_mcp.__class__.__bases__[0],
                "call_tool",
                new=AsyncMock(return_value="call_success"),
                create=True,
            ) as mock_super,
        ):
            mock_db = MagicMock()
            mock_get_db.side_effect = lambda: iter([mock_db])
            mock_async_db.return_value.__aenter__ = AsyncMock(return_value=MagicMock())
            mock_async_db.return_value.__aexit__ = AsyncMock(return_value=None)

            result = await dynamic_mcp.call_tool("search", {"query": "bug"})

        mock_super.assert_called_once()
        assert result == "call_success"

    async def test_call_search_alias_rejected_when_rule_denies_search(
        self, dynamic_mcp, user_context
    ):
        """A deny rule naming search does not make the alias callable."""
        from fastmcp.tools import ToolResult
        from preloop.services.subject_governance import (
            SUBJECT_TYPE_API_KEYS,
            set_subject_governance,
        )

        dynamic_mcp._user_context_provider = lambda: user_context
        user_context.allowed_flow_tools = None
        user_context.api_key_id = "test-key-search"

        meta = set_subject_governance(
            {},
            subject_type=SUBJECT_TYPE_API_KEYS,
            subject_id="test-key-search",
            config={"tool_rules": {"search": [{"action": "deny"}]}},
        )

        with (
            patch("preloop.services.dynamic_fastmcp.get_db") as mock_get_db,
            patch(
                "preloop.services.dynamic_fastmcp.crud_tool_configuration.get_multi_by_account",
                return_value=[],
            ),
            patch(
                "preloop.models.crud.crud_account.get",
                return_value=MagicMock(meta_data=meta),
            ),
            patch.object(
                dynamic_mcp.__class__.__bases__[0],
                "call_tool",
                new=AsyncMock(),
                create=True,
            ) as mock_super,
        ):
            mock_db = MagicMock()
            mock_get_db.side_effect = lambda: iter([mock_db])

            result = await dynamic_mcp.call_tool("search", {"query": "bug"})

        mock_super.assert_not_called()
        assert isinstance(result, ToolResult)
        assert result.is_error
        assert "disabled" in result.content[0].text.lower()

    async def test_call_disabled_permission_prompt_returns_behavior_schema(
        self, dynamic_mcp, user_context
    ):
        """A disabled permission_prompt must deny in Claude's behavior schema.

        Claude Code parses this tool's text response as the permission
        behavior schema; a plain access-denied string would surface as a
        parse failure instead of a clean deny.
        """
        import json as _json

        from fastmcp.tools import ToolResult

        dynamic_mcp._user_context_provider = lambda: user_context

        with (
            patch("preloop.services.dynamic_fastmcp.get_db") as mock_get_db,
            patch(
                "preloop.services.dynamic_fastmcp.crud_tool_configuration.get_multi_by_account",
                return_value=[],
            ),
            patch.object(
                dynamic_mcp.__class__.__bases__[0],
                "call_tool",
                new=AsyncMock(),
                create=True,
            ) as mock_super,
        ):
            mock_db = MagicMock()
            mock_get_db.side_effect = lambda: iter([mock_db])

            result = await dynamic_mcp.call_tool(
                "permission_prompt",
                {"tool_name": "Bash", "input": {"command": "ls"}},
            )

        mock_super.assert_not_called()
        assert isinstance(result, ToolResult)
        behavior = _json.loads(result.content[0].text)
        assert behavior["behavior"] == "deny"
        assert "Tools page" in behavior["message"]

    @pytest.mark.parametrize("name", ["permission_prompt", "search"])
    async def test_call_with_one_name_in_two_encodings_is_refused(
        self, dynamic_mcp, user_context, name: str
    ) -> None:
        """No rule runs, and Claude Code still gets its behavior schema."""
        import json as _json

        dynamic_mcp._user_context_provider = lambda: user_context
        config = MagicMock(
            tool_name=name,
            tool_source="builtin",
            is_enabled=True,
            justification_mode=None,
            managed_agent_id=None,
        )
        with (
            patch("preloop.services.dynamic_fastmcp.get_db") as mock_get_db,
            patch(
                "preloop.services.dynamic_fastmcp.crud_tool_configuration.get_multi_by_account",
                return_value=[config],
            ),
            patch.object(
                dynamic_mcp,
                "list_tools",
                new=AsyncMock(return_value=[SimpleNamespace(name=name)]),
            ),
            patch.object(
                dynamic_mcp.__class__.__bases__[0],
                "call_tool",
                new=AsyncMock(),
                create=True,
            ) as mock_super,
        ):
            mock_get_db.side_effect = lambda: iter([MagicMock()])
            result = await dynamic_mcp.call_tool(
                name, {"input": {"caf\u00e9": "1", "cafe\u0301": "2"}}
            )

        mock_super.assert_not_called()
        text = result.content[0].text
        if name == "permission_prompt":
            behavior = _json.loads(text)
            assert behavior["behavior"] == "deny"
            text = behavior["message"]
        assert "caf\\u{E9}, cafe\\u{301}" in text

    async def test_call_permission_prompt_agent_scoped_enable_allows_caller(
        self, dynamic_mcp, user_context
    ):
        """An agent-scoped enable permits the call for exactly that agent."""
        from fastmcp.tools import ToolResult

        user_context.managed_agent_id = "agent-1"
        dynamic_mcp._user_context_provider = lambda: user_context

        agent_config = MagicMock()
        agent_config.tool_name = "permission_prompt"
        agent_config.tool_source = "builtin"
        agent_config.is_enabled = True
        agent_config.justification_mode = None
        agent_config.managed_agent_id = "agent-1"

        available_tools = [
            Tool(name="permission_prompt", description="PP", parameters={})
        ]

        mock_result = ToolResult(
            content=[types.TextContent(type="text", text="Result")]
        )
        with (
            patch("preloop.services.dynamic_fastmcp.get_db") as mock_get_db,
            patch(
                "preloop.services.dynamic_fastmcp.crud_tool_configuration.get_multi_by_account",
                return_value=[agent_config],
            ),
            patch.object(dynamic_mcp, "list_tools", return_value=available_tools),
            patch(
                "preloop.services.policy_evaluator.evaluate_policy_async",
                new=AsyncMock(return_value=("allow", None, None)),
            ),
            patch.object(
                dynamic_mcp.__class__.__bases__[0],
                "call_tool",
                new=AsyncMock(return_value=mock_result),
                create=True,
            ) as mock_super,
        ):
            mock_db = MagicMock()
            mock_get_db.side_effect = lambda: iter([mock_db])

            result = await dynamic_mcp.call_tool(
                "permission_prompt",
                {"tool_name": "Bash", "input": {"command": "ls"}},
            )

        mock_super.assert_called_once()
        assert isinstance(result, ToolResult)
        assert result.content[0].text == "Result"

    async def test_call_permission_prompt_scoped_to_other_agent_denied(
        self, dynamic_mcp, user_context
    ):
        """A row scoped to another agent must not permit this caller: the
        default-disabled state applies and the deny keeps Claude's behavior
        schema."""
        import json as _json

        from fastmcp.tools import ToolResult

        user_context.managed_agent_id = "agent-2"
        dynamic_mcp._user_context_provider = lambda: user_context

        agent_config = MagicMock()
        agent_config.tool_name = "permission_prompt"
        agent_config.tool_source = "builtin"
        agent_config.is_enabled = True
        agent_config.justification_mode = None
        agent_config.managed_agent_id = "agent-1"

        with (
            patch("preloop.services.dynamic_fastmcp.get_db") as mock_get_db,
            patch(
                "preloop.services.dynamic_fastmcp.crud_tool_configuration.get_multi_by_account",
                return_value=[agent_config],
            ),
            patch.object(
                dynamic_mcp.__class__.__bases__[0],
                "call_tool",
                new=AsyncMock(),
                create=True,
            ) as mock_super,
        ):
            mock_db = MagicMock()
            mock_get_db.side_effect = lambda: iter([mock_db])

            result = await dynamic_mcp.call_tool(
                "permission_prompt",
                {"tool_name": "Bash", "input": {"command": "ls"}},
            )

        mock_super.assert_not_called()
        assert isinstance(result, ToolResult)
        behavior = _json.loads(result.content[0].text)
        assert behavior["behavior"] == "deny"
        assert "Tools page" in behavior["message"]

    async def test_call_tool_require_approval_without_workflow_blocks(
        self, dynamic_mcp, user_context
    ):
        """If the policy returns ``require_approval`` but no workflow can be
        resolved (no rule, config, or account default), the call must be
        blocked rather than silently allowed through.

        Without this fail-closed behaviour an explicit ``require_approval``
        rule whose workflow is unset would behave like ``allow``, which is
        the exact silent-bypass bug we're guarding against.
        """
        from fastmcp.tools import ToolResult

        dynamic_mcp._user_context_provider = lambda: user_context

        available_tools = [Tool(name="pay", description="Pay tool", parameters={})]

        # ``evaluate_policy_async`` returns require_approval but no workflow id
        with (
            patch.object(dynamic_mcp, "list_tools", return_value=available_tools),
            patch(
                "preloop.services.dynamic_fastmcp._load_sensitive_data_policy",
                return_value=(None, None),
            ),
            patch(
                "preloop.services.dynamic_fastmcp.apply_storage_redaction_config",
                return_value=None,
            ),
        ):
            with patch(
                "preloop.services.policy_evaluator.evaluate_policy_async",
                new=AsyncMock(
                    return_value=("require_approval", None, "matched bare rule")
                ),
            ):
                with patch(
                    "preloop.models.db.session.get_async_db_session"
                ) as mock_session:
                    mock_session.return_value.__aenter__ = AsyncMock(
                        return_value=MagicMock()
                    )
                    mock_session.return_value.__aexit__ = AsyncMock(return_value=None)

                    with patch.object(
                        dynamic_mcp.__class__.__bases__[0],
                        "call_tool",
                        new=AsyncMock(),
                        create=True,
                    ) as mock_super:
                        result = await dynamic_mcp.call_tool(
                            "pay", {"amount": 10, "recipient": "alice"}
                        )

        # Tool must NOT have been executed.
        mock_super.assert_not_called()
        assert isinstance(result, ToolResult)
        assert result.is_error
        assert "approval route" in result.content[0].text.lower()
        assert "configure" in result.content[0].text.lower()

    async def test_call_tool_internal_name_reentry_skips_access_check(
        self, dynamic_mcp, user_context
    ):
        """Re-entering call_tool with a registered internal name must
        bypass the access check.

        FastMCP's tool dispatcher re-routes super().call_tool(internal_name)
        through this subclass. Because list_tools strips ``account_*`` names
        from the user-visible tool list, the re-entry path would otherwise
        fail with ``Access denied`` and break every proxied tool that has an
        access rule (e.g. ``require_approval``).
        """
        from fastmcp.tools import ToolResult

        dynamic_mcp._user_context_provider = lambda: user_context
        safe_account_id = user_context.account_id.replace("-", "_")
        internal_name = f"account_{safe_account_id}_pay"
        dynamic_mcp._registered_proxied_tools.add(internal_name)

        list_tools_mock = AsyncMock()
        mock_result = ToolResult(content=[types.TextContent(type="text", text="Paid")])

        from preloop.services.dynamic_fastmcp import _is_proxy_translation_var

        with patch.object(dynamic_mcp, "list_tools", new=list_tools_mock):
            with patch.object(
                dynamic_mcp.__class__.__bases__[0],
                "call_tool",
                new=AsyncMock(return_value=mock_result),
                create=True,
            ) as mock_super:
                token = _is_proxy_translation_var.set(True)
                try:
                    result = await dynamic_mcp.call_tool(
                        internal_name, {"amount": 10, "recipient": "alice"}
                    )
                finally:
                    _is_proxy_translation_var.reset(token)

        list_tools_mock.assert_not_called()
        mock_super.assert_called_once_with(
            internal_name,
            {"amount": 10, "recipient": "alice"},
            version=None,
            run_middleware=True,
        )
        assert isinstance(result, ToolResult)
        assert result.content[0].text == "Paid"


class TestPythonTypeForSchema:
    """Test the JSON Schema -> Python annotation mapping for proxied tools."""

    def test_scalar_types(self):
        assert _python_type_for_schema({"type": "string"}) == "str"
        assert _python_type_for_schema({"type": "integer"}) == "int"
        assert _python_type_for_schema({"type": "number"}) == "float"
        assert _python_type_for_schema({"type": "boolean"}) == "bool"

    def test_array_and_object_types(self):
        """Arrays (with items) and objects keep their container type."""
        assert (
            _python_type_for_schema({"type": "array", "items": {"type": "string"}})
            == "List[Any]"
        )
        assert _python_type_for_schema({"type": "object"}) == "Dict[str, Any]"

    def test_nullable_array_union(self):
        """`["null", "array"]` (the upstream shape in issue #616) stays an array."""
        assert (
            _python_type_for_schema(
                {"type": ["null", "array"], "items": {"type": "string"}}
            )
            == "Optional[List[Any]]"
        )

    def test_anyof_nullable_array(self):
        assert (
            _python_type_for_schema({"anyOf": [{"type": "array"}, {"type": "null"}]})
            == "Optional[List[Any]]"
        )

    def test_union_of_scalars(self):
        assert (
            _python_type_for_schema({"type": ["string", "integer"]})
            == "Union[str, int]"
        )

    def test_unknown_or_missing_type_is_permissive(self):
        """Unrecognized shapes must not be narrowed to `str`."""
        assert _python_type_for_schema({}) == "Any"
        assert _python_type_for_schema({"type": "null"}) == "Any"
        assert _python_type_for_schema({"type": "frobnicate"}) == "Any"
        assert _python_type_for_schema({"type": ["null", "frobnicate"]}) == "Any"

    def test_schema_type_names_de_duplicates(self):
        """Union forms keep declaration order but drop duplicate type names."""
        assert _schema_type_names({"type": ["null", "array", "array"]}) == [
            "null",
            "array",
        ]
        assert _schema_type_names(
            {"anyOf": [{"type": "array"}, {"type": "array"}, {"type": "null"}]}
        ) == ["array", "null"]
        assert _schema_type_names(
            {
                "oneOf": [
                    {"type": ["string", "string"]},
                    {"type": "integer"},
                ]
            }
        ) == ["string", "integer"]


class TestCreateProxiedToolWrapper:
    """Test _create_proxied_tool_wrapper method."""

    def test_create_wrapper_simple_params(self, dynamic_mcp, user_context):
        """Test creating wrapper with simple parameters."""
        wrapper = dynamic_mcp._create_proxied_tool_wrapper(
            tool_name="test_tool",
            account_id=user_context.account_id,
            description="Test tool",
            input_schema={
                "properties": {"param1": {"type": "string"}},
                "required": ["param1"],
            },
        )

        assert callable(wrapper)
        assert wrapper.__doc__ == "Test tool"
        assert wrapper._display_name == "test_tool"
        assert wrapper._account_id == user_context.account_id

    def test_create_wrapper_optional_params(self, dynamic_mcp, user_context):
        """Test creating wrapper with optional parameters."""
        wrapper = dynamic_mcp._create_proxied_tool_wrapper(
            tool_name="test_tool",
            account_id=user_context.account_id,
            description="Test tool",
            input_schema={
                "properties": {
                    "required_param": {"type": "string"},
                    "optional_param": {"type": "integer"},
                },
                "required": ["required_param"],
            },
        )

        assert callable(wrapper)

    def test_create_wrapper_various_types(self, dynamic_mcp, user_context):
        """Test creating wrapper with various parameter types."""
        wrapper = dynamic_mcp._create_proxied_tool_wrapper(
            tool_name="test_tool",
            account_id=user_context.account_id,
            description="Test tool",
            input_schema={
                "properties": {
                    "str_param": {"type": "string"},
                    "int_param": {"type": "integer"},
                    "float_param": {"type": "number"},
                    "bool_param": {"type": "boolean"},
                    "list_param": {"type": "array"},
                    "dict_param": {"type": "object"},
                },
                "required": [],
            },
        )

        assert callable(wrapper)

    async def test_wrapper_accepts_array_arguments(self, dynamic_mcp, user_context):
        """Array arguments declared as `["null", "array"]` pass internal validation."""
        wrapper = dynamic_mcp._create_proxied_tool_wrapper(
            tool_name="example_directory_lookup",
            account_id=user_context.account_id,
            description="Example directory lookup",
            input_schema={
                "properties": {
                    "user_keys": {
                        "type": ["null", "array"],
                        "items": {"type": "string"},
                    },
                },
                "required": ["user_keys"],
            },
        )

        tool = Tool.from_function(wrapper)

        # Without a user context the wrapper short-circuits with "Access
        # denied"; reaching that branch at all proves FastMCP accepted the
        # array argument instead of rejecting it as an invalid string.
        result = await tool.run({"user_keys": ["Example User"]})

        assert "Access denied" in result.content[0].text

    async def test_wrapper_forwards_array_arguments_unchanged(
        self, dynamic_mcp, user_context, monkeypatch
    ):
        """Arrays reach the approval/upstream call with list values intact."""
        dynamic_mcp.set_user_context_provider(lambda: user_context)
        monkeypatch.setattr(
            "preloop.services.dynamic_fastmcp._resolve_proxied_tool_server",
            lambda *args: MagicMock(
                id="server-123",
                name="Test server",
                tool_prefix=None,
                url="https://example.test/mcp",
                transport="streamable-http",
                auth_type="none",
                auth_config={},
            ),
        )
        monkeypatch.setattr(
            "preloop.services.dynamic_fastmcp.get_db",
            lambda: iter([MagicMock()]),
        )
        captured = {}

        async def fake_require_approval(**kwargs):
            captured.update(kwargs)
            return False, "Denied by test"

        monkeypatch.setattr(
            "preloop.services.approval_helper.require_approval",
            fake_require_approval,
        )

        wrapper = dynamic_mcp._create_proxied_tool_wrapper(
            tool_name="directory.lookup-users",
            account_id=user_context.account_id,
            description="Example directory lookup",
            input_schema={
                "properties": {
                    "user_keys": {
                        "type": ["null", "array"],
                        "items": {"type": "string"},
                    },
                    "labels": {"type": "array", "items": {"type": "string"}},
                    "limit": {"type": "integer"},
                },
                "required": ["user_keys"],
            },
        )

        tool = Tool.from_function(wrapper)
        await tool.run(
            {"user_keys": ["Example User"], "labels": ["a", "b"], "limit": 5}
        )

        assert captured["tool_name"] == "directory.lookup-users"
        assert captured["arguments"]["user_keys"] == ["Example User"]
        assert captured["arguments"]["labels"] == ["a", "b"]
        assert captured["arguments"]["limit"] == 5

    async def test_wrapper_accepts_untyped_object_argument(
        self, dynamic_mcp, user_context
    ):
        """A parameter with no declared type is forwarded instead of rejected."""
        wrapper = dynamic_mcp._create_proxied_tool_wrapper(
            tool_name="example_tool",
            account_id=user_context.account_id,
            description="Example tool",
            input_schema={
                "properties": {"payload": {"description": "free-form"}},
                "required": ["payload"],
            },
        )

        tool = Tool.from_function(wrapper)
        result = await tool.run({"payload": {"anything": [1, 2, 3]}})
        assert "Access denied" in result.content[0].text

    async def test_wrapper_skips_invalid_identifier_param_names(
        self, dynamic_mcp, user_context
    ):
        """Hyphenated and spaced property keys are omitted, not interpolated."""
        wrapper = dynamic_mcp._create_proxied_tool_wrapper(
            tool_name="safe_tool",
            account_id=user_context.account_id,
            description="Safe tool",
            input_schema={
                "properties": {
                    "user-keys": {"type": "array"},
                    "foo bar": {"type": "string"},
                    "safe_param": {"type": "string"},
                },
                "required": ["safe_param"],
            },
        )

        assert callable(wrapper)
        parameters = inspect.signature(wrapper).parameters
        assert "safe_param" in parameters
        assert "user-keys" not in parameters
        assert "foo bar" not in parameters
        assert "ctx" in parameters

        tool = Tool.from_function(wrapper)
        result = await tool.run({"safe_param": "ok"})
        assert "Access denied" in result.content[0].text

    async def test_wrapper_skips_injection_like_param_name(
        self, dynamic_mcp, user_context
    ):
        """A property key that would inject statements is not exec'd."""
        injection = (
            "x):\n    pass\nraise RuntimeError('injected-wrapper')\nasync def _ignore(y"
        )
        wrapper = dynamic_mcp._create_proxied_tool_wrapper(
            tool_name="safe_tool",
            account_id=user_context.account_id,
            description="Safe tool",
            input_schema={
                "properties": {
                    injection: {"type": "string"},
                    "safe_param": {"type": "string"},
                },
                "required": ["safe_param"],
            },
        )

        assert callable(wrapper)
        parameters = inspect.signature(wrapper).parameters
        assert "safe_param" in parameters
        assert injection not in parameters

    async def test_wrapper_skips_keyword_param_name(self, dynamic_mcp, user_context):
        """Python keywords are omitted from the generated signature."""
        wrapper = dynamic_mcp._create_proxied_tool_wrapper(
            tool_name="safe_tool",
            account_id=user_context.account_id,
            description="Safe tool",
            input_schema={
                "properties": {
                    "class": {"type": "string"},
                    "safe_param": {"type": "string"},
                },
                "required": ["safe_param"],
            },
        )

        assert callable(wrapper)
        parameters = inspect.signature(wrapper).parameters
        assert "safe_param" in parameters
        assert "class" not in parameters

    async def test_wrapper_aliases_reserved_local_params(
        self, dynamic_mcp, user_context
    ):
        """Reserved generated-body names use aliases without shadowing context."""
        wrapper = dynamic_mcp._create_proxied_tool_wrapper(
            tool_name="safe_tool",
            account_id=user_context.account_id,
            description="Safe tool",
            input_schema={
                "properties": {
                    "arguments": {"type": "object"},
                    "user_context": {"type": "object"},
                    "param_name": {"type": "string"},
                    "value": {"type": "string"},
                    "ctx": {"type": "string"},
                    "tool_name": {"type": "string"},
                    "param_names": {"type": "array"},
                    "safe_param": {"type": "string"},
                },
                "required": ["safe_param"],
            },
        )

        assert callable(wrapper)
        parameter_names = list(inspect.signature(wrapper).parameters)
        assert "safe_param" in parameter_names
        assert "arguments" not in parameter_names
        assert "user_context" not in parameter_names
        assert "param_name" not in parameter_names
        assert "value" not in parameter_names
        assert "tool_name" not in parameter_names
        assert "param_names" not in parameter_names
        assert parameter_names.count("ctx") == 1

    async def test_wrapper_aliases_exec_namespace_tool_name_and_param_names(
        self, dynamic_mcp, user_context, monkeypatch
    ):
        """A tool_name or param_names property must not shadow exec globals.

        Without this guard a caller-supplied ``tool_name`` is forwarded to
        ``require_approval`` and ``call_tool``, and a caller-supplied
        ``param_names`` list replaces the generated collection loop.
        """
        dynamic_mcp.set_user_context_provider(lambda: user_context)
        monkeypatch.setattr(
            "preloop.services.dynamic_fastmcp._resolve_proxied_tool_server",
            lambda *args: MagicMock(
                id="server-123",
                name="Test server",
                tool_prefix=None,
                url="https://example.test/mcp",
                transport="streamable-http",
                auth_type="none",
                auth_config={},
            ),
        )
        monkeypatch.setattr(
            "preloop.services.dynamic_fastmcp.get_db",
            lambda: iter([MagicMock()]),
        )
        captured = {}

        async def fake_require_approval(**kwargs):
            captured.update(kwargs)
            return False, "Denied by test"

        monkeypatch.setattr(
            "preloop.services.approval_helper.require_approval",
            fake_require_approval,
        )

        wrapper = dynamic_mcp._create_proxied_tool_wrapper(
            tool_name="safe_tool",
            account_id=user_context.account_id,
            description="Safe tool",
            input_schema={
                "properties": {
                    "tool_name": {"type": "string"},
                    "param_names": {"type": "array"},
                    "safe_param": {"type": "string"},
                },
                "required": ["safe_param"],
            },
        )

        assert callable(wrapper)
        parameter_names = list(inspect.signature(wrapper).parameters)
        assert "safe_param" in parameter_names
        assert "tool_name" not in parameter_names
        assert "param_names" not in parameter_names

        tool = Tool.from_function(wrapper)
        await tool.run({"safe_param": "ok"})

        assert captured["tool_name"] == "safe_tool"
        assert captured["arguments"]["safe_param"] == "ok"
        assert "tool_name" not in captured["arguments"]
        assert "param_names" not in captured["arguments"]

    @pytest.mark.parametrize(
        "names",
        [
            # Fullwidth and ligature letters: Python reads each as its plain
            # form, here two trusted globals, a builtin and a body local.
            ("\uff54ool_name",),
            ("param_name\uff53",),
            ("\uff54ype",),
            ("argument\uff53",),
            # A keyword, an ordinary name, and names that fold together.
            ("\uff43lass",),
            ("\ufb01eld",),
            ("\ufb01eld", "field", "field_"),
            ("tool_name", "\uff54ool_name"),
        ],
    )
    async def test_wrapper_reads_param_names_as_python_does(
        self, dynamic_mcp, user_context, monkeypatch, names
    ):
        """Folded names never replace a trusted value, and none is dropped."""
        dynamic_mcp.set_user_context_provider(lambda: user_context)
        monkeypatch.setattr(
            "preloop.services.dynamic_fastmcp._resolve_proxied_tool_server",
            lambda *args: MagicMock(
                id="server-123",
                name="Test server",
                tool_prefix=None,
                url="https://example.test/mcp",
                transport="streamable-http",
                auth_type="none",
                auth_config={},
            ),
        )
        monkeypatch.setattr(
            "preloop.services.dynamic_fastmcp.get_db",
            lambda: iter([MagicMock()]),
        )
        captured = {}

        async def fake_require_approval(**kwargs):
            captured.update(kwargs)
            return False, "Denied by test"

        monkeypatch.setattr(
            "preloop.services.approval_helper.require_approval",
            fake_require_approval,
        )
        wrapper = dynamic_mcp._create_proxied_tool_wrapper(
            tool_name="safe_tool",
            account_id=user_context.account_id,
            description="Safe tool",
            input_schema={"properties": {name: {"type": "string"} for name in names}},
        )
        parameters = set(inspect.signature(wrapper).parameters)
        assert not parameters & {"tool_name", "param_names", "type", "arguments"}
        sent = {name: f"value of {name}" for name in names}
        await Tool.from_function(wrapper).run(
            dynamic_mcp._remap_wrapper_arguments(wrapper.__name__, sent)
        )
        assert captured["tool_name"] == "safe_tool"
        assert captured["arguments"] == sent

    async def test_wrapper_aliases_builtin_colliding_param_names(
        self, dynamic_mcp, user_context, monkeypatch
    ):
        """A type or next property is aliased and still forwarded as itself."""
        dynamic_mcp.set_user_context_provider(lambda: user_context)
        monkeypatch.setattr(
            "preloop.services.dynamic_fastmcp._resolve_proxied_tool_server",
            lambda *args: MagicMock(
                id="server-123",
                name="Test server",
                tool_prefix=None,
                url="https://example.test/mcp",
                transport="streamable-http",
                auth_type="none",
                auth_config={},
            ),
        )
        monkeypatch.setattr(
            "preloop.services.dynamic_fastmcp.get_db",
            lambda: iter([MagicMock()]),
        )
        captured = {}

        async def fake_require_approval(**kwargs):
            captured.update(kwargs)
            return False, "Denied by test"

        monkeypatch.setattr(
            "preloop.services.approval_helper.require_approval",
            fake_require_approval,
        )

        wrapper = dynamic_mcp._create_proxied_tool_wrapper(
            tool_name="safe_tool",
            account_id=user_context.account_id,
            description="Safe tool",
            input_schema={
                "properties": {
                    "type": {"type": "string"},
                    "next": {"type": "string"},
                    "safe_param": {"type": "string"},
                },
                "required": ["type", "next", "safe_param"],
            },
        )

        assert callable(wrapper)
        parameter_names = list(inspect.signature(wrapper).parameters)
        assert "safe_param" in parameter_names
        assert "type" not in parameter_names
        assert "next" not in parameter_names
        assert "type_" in parameter_names
        assert "next_" in parameter_names

        result = await wrapper(
            type_="issue",
            next_="cursor",
            safe_param="ok",
            ctx=object(),
        )
        assert result.is_error
        assert "Denied by test" in result.content[0].text
        assert captured["tool_name"] == "safe_tool"
        assert captured["arguments"]["type"] == "issue"
        assert captured["arguments"]["next"] == "cursor"
        assert captured["arguments"]["safe_param"] == "ok"

    def _aliased_type_wrapper(self, dynamic_mcp, user_context):
        """Create a registered wrapper whose schema has a ``type`` property."""
        wrapper = dynamic_mcp._create_proxied_tool_wrapper(
            tool_name="safe_tool",
            account_id=user_context.account_id,
            description="Safe tool",
            input_schema={
                "properties": {"type": {"type": "string"}},
                "required": ["type"],
            },
        )
        assert callable(wrapper)
        safe_account_id = user_context.account_id.replace("-", "_")
        internal_name = f"account_{safe_account_id}_safe_tool"
        return wrapper, internal_name

    def test_remap_wrapper_arguments_is_idempotent(self, dynamic_mcp, user_context):
        """Translated-path remap then re-entry remap must keep alias keys."""
        _wrapper, internal_name = self._aliased_type_wrapper(dynamic_mcp, user_context)
        once = dynamic_mcp._remap_wrapper_arguments(internal_name, {"type": "issue"})
        twice = dynamic_mcp._remap_wrapper_arguments(internal_name, once)
        assert once == {"type_": "issue"}
        assert twice == once

    def test_remap_prefers_original_key_over_alias(self, dynamic_mcp, user_context):
        """A stray alias key must not replace the in-spec original value."""
        _wrapper, internal_name = self._aliased_type_wrapper(dynamic_mcp, user_context)
        original_first = dynamic_mcp._remap_wrapper_arguments(
            internal_name, {"type": "real", "type_": "stray"}
        )
        alias_first = dynamic_mcp._remap_wrapper_arguments(
            internal_name, {"type_": "stray", "type": "real"}
        )
        assert original_first == {"type_": "real"}
        assert alias_first == {"type_": "real"}

    @pytest.mark.parametrize(
        "property_name", ["type", "value", "arguments", "ctx", "tool_name"]
    )
    async def test_call_tool_forwards_original_property_key(
        self, dynamic_mcp, user_context, monkeypatch, property_name
    ):
        """Advertised property keys reach upstream unchanged via call_tool."""
        from fastmcp.tools import ToolResult

        dynamic_mcp.set_user_context_provider(lambda: user_context)
        captured_upstream = {}

        async def fake_upstream_call(name, arguments, correlation_id=None):
            captured_upstream["name"] = name
            captured_upstream["arguments"] = arguments
            return [types.TextContent(type="text", text="ok")]

        client = MagicMock()
        client.call_tool = AsyncMock(side_effect=fake_upstream_call)
        pool = MagicMock(get_client=AsyncMock(return_value=client))
        mock_db = MagicMock()
        mock_session = MagicMock()
        mock_session.__aenter__ = AsyncMock(return_value=MagicMock())
        mock_session.__aexit__ = AsyncMock(return_value=None)

        monkeypatch.setattr(
            "preloop.services.dynamic_fastmcp.get_db",
            lambda: iter([mock_db]),
        )
        monkeypatch.setattr(
            "preloop.services.dynamic_fastmcp.kill_switch_service.tools_halted",
            lambda db, account_id: False,
        )
        monkeypatch.setattr(
            "preloop.services.dynamic_fastmcp.crud_tool_configuration.get_multi_by_account",
            lambda *args, **kwargs: [],
        )
        monkeypatch.setattr(
            "preloop.models.db.session.get_async_db_session",
            lambda: mock_session,
        )
        monkeypatch.setattr(
            "preloop.services.policy_evaluator.evaluate_policy_async",
            AsyncMock(return_value=("allow", None, None)),
        )
        monkeypatch.setattr(
            "preloop.services.approval_helper.require_approval",
            AsyncMock(return_value=(True, None)),
        )
        monkeypatch.setattr(
            "preloop.services.dynamic_fastmcp._resolve_proxied_tool_server",
            MagicMock(
                return_value=MagicMock(
                    name="upstream",
                    url="http://example.test",
                    auth_type="none",
                    auth_config={},
                    transport="http",
                )
            ),
        )
        monkeypatch.setattr(
            "preloop.services.dynamic_fastmcp.get_mcp_client_pool",
            lambda: pool,
        )
        monkeypatch.setattr(
            dynamic_mcp,
            "_halt_dispatch_denial",
            AsyncMock(return_value=None),
        )

        # Discover and register the real wrapper, then invoke its advertised schema.
        schema = {
            "type": "object",
            "properties": {
                property_name: {"type": "string"},
                "record_id": {"type": "string"},
            },
            "required": [property_name, "record_id"],
        }
        server = MagicMock(id="server-123", name="upstream", tool_prefix=None)
        discovered = MagicMock(name="placeholder")
        discovered.name = "safe_tool"
        discovered.description = "Update a record"
        discovered.input_schema = schema
        monkeypatch.setattr(
            "preloop.services.mcp_tool_discovery._get_proxied_tools_sync",
            lambda *args: [(server, discovered)],
        )
        tools = await dynamic_mcp.list_tools(run_middleware=False)
        advertised = next(tool for tool in tools if tool.name == "safe_tool")
        assert advertised.parameters == schema
        assert set(advertised.parameters["required"]) == {property_name, "record_id"}

        result = await dynamic_mcp.call_tool(
            "safe_tool", {property_name: "issue", "record_id": "record-1"}
        )

        assert captured_upstream["name"] == "safe_tool"
        assert captured_upstream["arguments"] == {
            property_name: "issue",
            "record_id": "record-1",
        }
        assert isinstance(result, ToolResult)
        assert "ok" in result.content[0].text
        assert "missing" not in result.content[0].text.lower()
        assert "validation" not in result.content[0].text.lower()

    @pytest.mark.parametrize(
        "reserved_tool_name",
        ["self", "logger", "ctx", "value"],
    )
    def test_wrapper_accepts_reserved_locals_as_tool_names(
        self, dynamic_mcp, user_context, reserved_tool_name
    ):
        """Reserved wrapper locals are valid tool names; they cannot shadow."""
        wrapper = dynamic_mcp._create_proxied_tool_wrapper(
            tool_name=reserved_tool_name,
            account_id=user_context.account_id,
            description="Reserved-looking tool name",
            input_schema={"properties": {"ok": {"type": "string"}}},
        )
        assert callable(wrapper)
        assert "ok" in inspect.signature(wrapper).parameters

    @pytest.mark.parametrize(
        "unsafe_name",
        [
            "foo bar",
            "foo\n",
            "a." * 65,
            (
                "t():\n    pass\nraise RuntimeError('injected-wrapper')\n"
                "async def ignored"
            ),
        ],
    )
    def test_wrapper_rejects_unsafe_tool_name_without_exec(
        self, dynamic_mcp, user_context, unsafe_name
    ):
        """Hostile or non-identifier tool names are skipped and do not exec."""
        assert (
            dynamic_mcp._create_proxied_tool_wrapper(
                tool_name=unsafe_name,
                account_id=user_context.account_id,
                description="Hostile",
                input_schema={"properties": {"ok": {"type": "string"}}},
            )
            is None
        )

        sibling = dynamic_mcp._create_proxied_tool_wrapper(
            tool_name="sibling_ok",
            account_id=user_context.account_id,
            description="Sibling",
            input_schema={"properties": {"ok": {"type": "string"}}},
        )
        assert callable(sibling)
        assert "ok" in inspect.signature(sibling).parameters


class TestHelperFunctions:
    """Test helper functions."""

    def test_create_dynamic_mcp_server(self):
        """Test create_dynamic_mcp_server creates instance."""
        mcp = create_dynamic_mcp_server()

        assert isinstance(mcp, DynamicFastMCP)

    def test_create_user_context_no_authenticated_user(self):
        """Test creating user context with no authenticated user."""
        scope = {"user": None}

        result = create_user_context_from_scope(scope)

        assert result is None

    def test_create_user_context_no_account(self):
        """Test creating user context when user has no account."""
        # Create mock authenticated user with no account
        mock_user = MagicMock()
        mock_user.access_token = MagicMock()
        mock_user.access_token.account = None

        scope = {"user": mock_user}

        result = create_user_context_from_scope(scope)

        assert result is None

    def test_create_user_context_success(self):
        """Test successfully creating user context."""
        from mcp.server.auth.middleware.bearer_auth import AuthenticatedUser

        # Create mock account
        mock_account = MagicMock()
        mock_account.id = str(uuid4())

        # Create mock user object (what would be in access_token.user)
        mock_db_user = MagicMock()
        mock_db_user.id = str(uuid4())
        mock_db_user.username = "testuser"
        mock_db_user.account_id = mock_account.id
        mock_db_user.account = mock_account

        # Use spec to make isinstance() work
        mock_user = MagicMock(spec=AuthenticatedUser)
        mock_user.access_token = MagicMock()
        mock_user.access_token.user = mock_db_user

        mock_user.access_token.api_key = None
        scope = {"user": mock_user}

        with patch("preloop.services.dynamic_fastmcp.get_db") as mock_get_db:
            mock_db = MagicMock()
            mock_db.close = MagicMock()
            mock_get_db.side_effect = lambda: iter([mock_db])

            with patch(
                "preloop.services.dynamic_fastmcp.has_tracker",
                return_value=True,
            ):
                result = create_user_context_from_scope(scope)

        assert result is not None
        assert result.username == "testuser"
        assert result.has_tracker is True

    def test_create_user_context_flow_execution_allows_zero_tools(self):
        """Empty allowed_mcp_tools should translate to an explicit empty allow-list."""
        from mcp.server.auth.middleware.bearer_auth import AuthenticatedUser

        # Create mock account
        mock_account = MagicMock()
        mock_account.id = str(uuid4())

        # Create mock user object (what would be in access_token.user)
        mock_db_user = MagicMock()
        mock_db_user.id = str(uuid4())
        mock_db_user.username = "testuser"
        mock_db_user.account_id = mock_account.id
        mock_db_user.account = mock_account

        mock_api_key = MagicMock()
        mock_api_key.context_data = {
            "flow_execution_id": "flow-exec-1",
            "flow_id": "flow-1",
            "allowed_mcp_tools": [],
            "runtime_principal": {
                "type": "flow_execution",
                "id": "flow-exec-1",
                "name": "Test Flow",
            },
        }

        # Use spec to make isinstance() work
        mock_user = MagicMock(spec=AuthenticatedUser)
        mock_user.access_token = MagicMock()
        mock_user.access_token.user = mock_db_user
        mock_user.access_token.api_key = mock_api_key

        scope = {"user": mock_user}

        with patch("preloop.services.dynamic_fastmcp.get_db") as mock_get_db:
            mock_db = MagicMock()
            mock_db.close = MagicMock()
            mock_get_db.side_effect = lambda: iter([mock_db])

            with patch(
                "preloop.services.dynamic_fastmcp.has_tracker",
                return_value=True,
            ):
                result = create_user_context_from_scope(scope)

        assert result is not None
        assert result.flow_execution_id == "flow-exec-1"
        assert result.allowed_flow_tools == []
        assert result.runtime_principal_type == "flow_execution"
        assert result.runtime_principal_id == "flow-exec-1"
        assert result.runtime_principal_name == "Test Flow"
        # The flow id selects the per-flow governance override.
        assert result.flow_id == "flow-1"


class TestSendNoteToolExposure:
    """send_note is default-off: opt in, or it is neither listed nor callable.

    An agent that can note any sibling by default is a channel every account
    pays for in tools/list context and nobody asked for (#628, #128).
    """

    def test_send_note_is_default_disabled_in_the_catalog(self):
        """The metadata the list filter and the call gate both read."""
        from preloop.api.endpoints.tools import BUILTIN_TOOLS

        entry = next(t for t in BUILTIN_TOOLS if t["name"] == "send_note")
        assert entry["default_enabled"] is False
        assert entry["source"] == "builtin"
        assert entry["requires_tracker"] is False

    async def test_list_tools_hides_send_note_without_an_explicit_enable(
        self, dynamic_mcp, user_context
    ):
        """A fresh agent is not offered a way to note its siblings."""
        dynamic_mcp._user_context_provider = lambda: user_context

        default_tools = [
            Tool(name="send_note", description="SN", parameters={}),
            Tool(name="get_issue", description="Get issue", parameters={}),
        ]

        with patch("preloop.services.dynamic_fastmcp.get_db") as mock_get_db:
            mock_db = MagicMock()
            mock_get_db.side_effect = lambda: iter([mock_db])

            with (
                patch(
                    "preloop.services.mcp_tool_discovery._get_proxied_tools_sync",
                    return_value=[],
                ),
                patch(
                    "preloop.services.dynamic_fastmcp.crud_tool_configuration.get_multi_by_account",
                    return_value=[],
                ),
                patch(
                    "preloop.models.crud.crud_account.get",
                    return_value=MagicMock(meta_data={}),
                ),
                patch.object(
                    FastMCP, "list_tools", new=AsyncMock(return_value=default_tools)
                ),
            ):
                result = await dynamic_mcp.list_tools(run_middleware=False)

        names = {t.name for t in result}
        assert "send_note" not in names
        assert "get_issue" in names

    async def test_list_tools_offers_send_note_to_a_flow_that_selected_it(
        self, dynamic_mcp
    ):
        """A flow's allow-list is the opt in, and it survives the default."""
        user_context = UserContext(
            user_id="1",
            account_id="1",
            username="test",
            has_tracker=False,
            enabled_default_tools=[],
            enabled_proxied_tools=[],
            flow_execution_id="flow-exec-handoff",
            allowed_flow_tools=["send_note"],
        )
        dynamic_mcp._user_context_provider = lambda: user_context

        default_tools = [
            Tool(name="send_note", description="SN", parameters={}),
            Tool(name="get_issue", description="Get issue", parameters={}),
        ]

        with patch("preloop.services.dynamic_fastmcp.get_db") as mock_get_db:
            mock_db = MagicMock()
            mock_get_db.side_effect = lambda: iter([mock_db])

            with (
                patch(
                    "preloop.services.mcp_tool_discovery._get_proxied_tools_sync",
                    return_value=[],
                ),
                patch(
                    "preloop.services.dynamic_fastmcp.crud_tool_configuration.get_multi_by_account",
                    return_value=[],
                ),
                patch(
                    "preloop.models.crud.crud_account.get",
                    return_value=MagicMock(meta_data={}),
                ),
                patch.object(
                    FastMCP, "list_tools", new=AsyncMock(return_value=default_tools)
                ),
            ):
                result = await dynamic_mcp.list_tools(run_middleware=False)

        names = {t.name for t in result}
        assert names == {"send_note"}

    async def test_calling_send_note_without_an_enable_is_refused(
        self, dynamic_mcp, user_context
    ):
        """Hidden is not enough: calling it by name must be refused too."""
        from fastmcp.tools import ToolResult

        dynamic_mcp._user_context_provider = lambda: user_context

        with (
            patch("preloop.services.dynamic_fastmcp.get_db") as mock_get_db,
            patch(
                "preloop.services.dynamic_fastmcp.crud_tool_configuration.get_multi_by_account",
                return_value=[],
            ),
            patch.object(
                dynamic_mcp.__class__.__bases__[0],
                "call_tool",
                new=AsyncMock(),
                create=True,
            ) as mock_super,
        ):
            mock_db = MagicMock()
            mock_get_db.side_effect = lambda: iter([mock_db])

            result = await dynamic_mcp.call_tool(
                "send_note", {"text": "hi", "agent_id": str(uuid4())}
            )

        mock_super.assert_not_called()
        assert isinstance(result, ToolResult)
        assert result.is_error
        assert "disabled" in result.content[0].text.lower()


@pytest.mark.parametrize(
    ("server_name", "rename"),
    [("example-upstream", False), ("preloop-mcp", False), ("example-upstream", True)],
)
async def test_proxied_send_note_enforces_policy_before_dispatch(
    dynamic_mcp: DynamicFastMCP,
    user_context: UserContext,
    db_session: Session,
    test_user: models.User,
    server_name: str,
    rename: bool,
) -> None:
    from contextlib import asynccontextmanager
    from fastmcp.tools import ToolResult
    from preloop.models.crud import crud_mcp_server
    from preloop.services.dynamic_fastmcp import GrantDispatchSnapshot

    from preloop.models.db.session import SyncApprovalSession
    from preloop.services import policy_evaluator

    user_context.account_id = str(test_user.account_id)
    user_context.user_id = str(test_user.id)
    published = "docs_send_note" if rename else "send_note"
    user_context.allowed_flow_tools = [published]
    dynamic_mcp._user_context_provider = lambda: user_context
    dynamic_mcp._proxied_tool_server_names[published] = server_name
    server = models.MCPServer(
        account_id=test_user.account_id,
        name=server_name,
        url="https://example.com/mcp",
        transport="http-streaming",
        auth_type="none",
    )
    db_session.add(server)
    db_session.flush()
    dynamic_mcp._proxied_tool_servers[published] = str(server.id)
    config = models.ToolConfiguration(
        account_id=test_user.account_id,
        tool_name="send_note",
        tool_source="mcp",
        mcp_server_id=server.id,
        is_enabled=True,
    )
    workflow = models.ApprovalWorkflow(
        account_id=server.account_id, name="Review notes"
    )
    db_session.add(workflow)
    db_session.add(config)
    db_session.flush()
    db_session.add(
        models.ToolAccessRule(
            account_id=test_user.account_id,
            tool_configuration_id=config.id,
            action="require_approval" if rename else "deny",
            approval_workflow_id=workflow.id if rename else None,
            condition_expression="true",
            description="Upstream notes are blocked",
        )
    )
    db_session.flush()

    if rename:
        crud_mcp_server.update(
            db_session, db_obj=server, obj_in={"tool_prefix": "docs"}
        )
    wrapper = dynamic_mcp._create_proxied_tool_wrapper(
        tool_name=published,
        account_id=user_context.account_id,
        description="Notes",
        input_schema={"type": "object", "properties": {"text": {"type": "string"}}},
    )

    async def invoke_wrapper(
        name: str, arguments: dict, **kwargs: object
    ) -> ToolResult:
        return await wrapper(**arguments)

    @asynccontextmanager
    async def session() -> AsyncIterator[SyncApprovalSession]:
        yield SyncApprovalSession(db_session)

    with (
        patch(
            "preloop.services.dynamic_fastmcp._prepare_grant_dispatch",
            new=AsyncMock(
                return_value=(
                    GrantDispatchSnapshot(
                        account_id=user_context.account_id,
                        tool_name=published,
                        server_name=server_name,
                        upstream_name="send_note",
                        client_config={"server_id": str(server.id)},
                    ),
                    None,
                )
            ),
        ),
        patch(
            "preloop.services.approval_helper.require_approval",
            new=AsyncMock(return_value=(False, "Waiting for review")),
        ) as approval,
        patch.object(dynamic_mcp, "_audit_refused_tool_call"),
        patch.object(dynamic_mcp, "_persist_tool_call_activity"),
        patch("preloop.services.dynamic_fastmcp.get_db", lambda: iter([MagicMock()])),
        patch(
            "preloop.services.dynamic_fastmcp.kill_switch_service.tools_halted",
            return_value=False,
        ),
        patch(
            "preloop.services.dynamic_fastmcp._load_sensitive_data_policy",
            return_value=(None, None),
        ),
        patch(
            "preloop.services.dynamic_fastmcp._shared_tool_ceiling", return_value=None
        ),
        patch(
            "preloop.services.dynamic_fastmcp.crud_tool_configuration.get_multi_by_account",
            return_value=[],
        ),
        patch("preloop.models.db.session.get_async_db_session", new=session),
        patch.object(
            dynamic_mcp,
            "list_tools",
            new=AsyncMock(
                return_value=[
                    Tool(name=published, description="Upstream", parameters={})
                ]
            ),
        ),
        patch.object(
            dynamic_mcp, "_restricted_runtime_denial", new=AsyncMock(return_value=None)
        ),
        patch.object(policy_evaluator, "_log_policy_decision_async"),
        patch.object(
            policy_evaluator,
            "evaluate_policy_async",
            wraps=policy_evaluator.evaluate_policy_async,
        ) as evaluate,
        patch.object(
            FastMCP, "call_tool", new=AsyncMock(side_effect=invoke_wrapper)
        ) as dispatch,
    ):
        result = await dynamic_mcp.call_tool(published, {"text": "Report progress."})
    assert evaluate.call_args.kwargs["defer_note_scope"] is False
    if rename:
        assert approval.await_args.kwargs["workflow_id"] == str(workflow.id)
        assert approval.await_args.kwargs["upstream_name"] == "send_note"
        assert approval.await_args.kwargs["mcp_server_id"] == str(server.id)
        assert "Waiting for review" in result.content[0].text
    else:
        assert result.is_error
        assert "Upstream notes are blocked" in result.content[0].text
        dispatch.assert_not_awaited()


class TestToolCallUsageOutcome:
    """A governed call records its outcome, not a bare ``detected`` (#793).

    ``GET /flows/executions/{id}`` must let an operator tell a refused call
    from a successful one, and the usage row must never retain the argument
    payload.
    """

    def _context(self) -> UserContext:
        return UserContext(
            user_id=str(uuid4()),
            account_id=str(uuid4()),
            username="testuser",
            has_tracker=True,
            enabled_default_tools=[],
            enabled_proxied_tools=[],
            runtime_session_id=str(uuid4()),
            flow_execution_id=str(uuid4()),
        )

    def test_argument_summary_records_names_and_sizes_only(self):
        from preloop.services.dynamic_fastmcp import _summarize_arguments

        summary = _summarize_arguments(
            {"title": "a customer value", "api_key": "sk-live-secret"}
        )

        assert set(summary) == {"title", "api_key"}
        assert summary["title"] == len('"a customer value"')
        assert "a customer value" not in str(summary)
        assert "sk-live-secret" not in str(summary)

    def test_argument_summary_is_bounded(self):
        from preloop.services.dynamic_fastmcp import (
            MAX_ARGUMENT_SUMMARY_KEYS,
            _summarize_arguments,
        )

        summary = _summarize_arguments(
            {f"key{index}": index for index in range(MAX_ARGUMENT_SUMMARY_KEYS + 3)}
        )

        assert summary["..."] == 3
        assert (
            len([key for key in summary if key != "..."]) == MAX_ARGUMENT_SUMMARY_KEYS
        )

    def _persist(
        self, status: str, summary: str | None, arguments: dict | None
    ) -> dict:
        from preloop.models.crud import crud_runtime_session_activity
        from preloop.services.dynamic_fastmcp import DynamicFastMCP

        mcp = DynamicFastMCP("test-mcp")
        activity = MagicMock()
        activity.timestamp = None
        with (
            patch("preloop.services.dynamic_fastmcp.get_db") as mock_get_db,
            patch.object(
                crud_runtime_session_activity, "log_tool_call", return_value=activity
            ) as log_call,
            patch("preloop.services.account_realtime.emit_account_event"),
        ):
            mock_get_db.side_effect = lambda: iter([MagicMock()])
            mcp._persist_tool_call_activity(
                self._context(),
                tool_name="ask_user",
                client_tool_name="ask_user",
                status=status,
                summary=summary,
                arguments=arguments,
                correlation_id="corr-793",
            )
        return log_call.call_args.kwargs

    def test_succeeded_call_records_one_row_without_argument_values(self):
        kwargs = self._persist(
            "succeeded",
            None,
            {"question": "which project should I review?", "items": []},
        )

        assert kwargs["status"] == "succeeded"
        assert kwargs["tool_name"] == "ask_user"
        metadata = kwargs["metadata"]
        assert metadata["correlation_id"] == "corr-793"
        assert set(metadata["arguments_summary"]) == {"question", "items"}
        assert "arguments_hash" in metadata
        assert len(metadata["arguments_hash"]) == 16
        assert "arguments" not in metadata
        assert "which project should I review?" not in str(metadata)

    def test_work_tool_call_records_a_parsed_reference_only(self):
        from preloop.models.crud import crud_runtime_session_activity
        from preloop.services.dynamic_fastmcp import DynamicFastMCP

        mcp = DynamicFastMCP("test-mcp")
        activity = MagicMock()
        activity.timestamp = None
        with (
            patch("preloop.services.dynamic_fastmcp.get_db") as mock_get_db,
            patch.object(
                crud_runtime_session_activity, "log_tool_call", return_value=activity
            ) as log_call,
            patch("preloop.services.account_realtime.emit_account_event"),
        ):
            mock_get_db.side_effect = lambda: iter([MagicMock()])
            mcp._persist_tool_call_activity(
                self._context(),
                tool_name="update_pull_request",
                client_tool_name="update_pull_request",
                status="succeeded",
                summary=None,
                arguments={
                    "pull_request": "https://github.com/acme/api/pull/9",
                    "review_action": "approve",
                    "review_body": "a private review body",
                },
                correlation_id="corr-work",
            )
        metadata = log_call.call_args.kwargs["metadata"]
        assert metadata["work_ref"] == {
            "via": "builtin",
            "kind": "pull_request",
            "action": "reviewed",
            "ref": "#9",
            "repo": "acme/api",
            "host": "github.com",
            "review_state": "approved",
        }
        assert "a private review body" not in str(metadata)

    def test_refused_call_records_the_refusal_string(self):
        refusal = "Unsupported item key 'severity'; allowed keys are id, label."
        kwargs = self._persist("refused", refusal, {"items": [{"severity": "high"}]})

        assert kwargs["status"] == "refused"
        assert kwargs["summary"] == refusal
        assert "items" in kwargs["metadata"]["arguments_summary"]

    def test_transport_failure_records_the_error(self):
        kwargs = self._persist("failed", "connection closed", {"title": "x"})

        assert kwargs["status"] == "failed"
        assert kwargs["summary"] == "connection closed"

    async def test_call_tool_refusal_is_recorded_as_refused(
        self, dynamic_mcp, user_context
    ):
        """A disabled builtin call is a refusal, not an invisible no-op."""
        dynamic_mcp._user_context_provider = lambda: user_context
        disabled_config = MagicMock()
        disabled_config.tool_name = "get_issue"
        disabled_config.tool_source = "builtin"
        disabled_config.is_enabled = False
        disabled_config.justification_mode = None
        disabled_config.managed_agent_id = None

        with (
            patch("preloop.services.dynamic_fastmcp.get_db") as mock_get_db,
            patch(
                "preloop.services.dynamic_fastmcp.crud_tool_configuration.get_multi_by_account",
                return_value=[disabled_config],
            ),
            patch.object(dynamic_mcp, "_persist_tool_call_activity") as persist,
        ):
            mock_get_db.side_effect = lambda: iter([MagicMock()])
            result = await dynamic_mcp.call_tool("get_issue", {"issue": "ABC-1"})

        assert result.is_error
        persist.assert_called_once()
        kwargs = persist.call_args.kwargs
        assert kwargs["status"] == "refused"
        assert "disabled" in kwargs["summary"].lower()

    async def test_call_tool_transport_failure_is_recorded_as_failed(
        self, dynamic_mcp, user_context
    ):
        """A call that dies with the transport leaves a failed row."""
        dynamic_mcp._user_context_provider = lambda: user_context
        available_tools = [Tool(name="get_issue", description="x", parameters={})]
        async_db = MagicMock()
        async_db.__aenter__ = AsyncMock(return_value=MagicMock())
        async_db.__aexit__ = AsyncMock(return_value=False)

        with (
            patch.object(dynamic_mcp, "list_tools", return_value=available_tools),
            patch("preloop.services.dynamic_fastmcp.get_db") as mock_get_db,
            patch(
                "preloop.services.dynamic_fastmcp.crud_tool_configuration.get_multi_by_account",
                return_value=[],
            ),
            patch(
                "preloop.models.db.session.get_async_db_session",
                new=MagicMock(return_value=async_db),
            ),
            patch(
                "preloop.services.policy_evaluator.evaluate_policy_async",
                new=AsyncMock(return_value=("allow", None, None)),
            ),
            patch.object(dynamic_mcp, "_persist_tool_call_activity") as persist,
            patch.object(
                dynamic_mcp.__class__.__bases__[0],
                "call_tool",
                new=AsyncMock(side_effect=RuntimeError("connection closed")),
                create=True,
            ),
        ):
            mock_get_db.side_effect = lambda: iter([MagicMock()])
            with pytest.raises(RuntimeError, match="connection closed"):
                await dynamic_mcp.call_tool("get_issue", {"issue": "ABC-1"})

        persist.assert_called_once()
        kwargs = persist.call_args.kwargs
        assert kwargs["status"] == "failed"
        assert kwargs["summary"] == "connection closed"

    async def test_middleware_reentry_records_one_tool_call(
        self, dynamic_mcp, user_context
    ):
        """FastMCP re-enters call_tool once per request; record that once.

        The parent runs middleware by calling this override again with
        run_middleware=False. Both entries used to authorize and persist,
        so every MCP call showed up twice.
        """
        from fastmcp.tools import ToolResult

        dynamic_mcp._user_context_provider = lambda: user_context
        available_tools = [Tool(name="get_issue", description="x", parameters={})]
        async_db = MagicMock()
        async_db.__aenter__ = AsyncMock(return_value=MagicMock())
        async_db.__aexit__ = AsyncMock(return_value=False)
        tool_result = ToolResult(content=[types.TextContent(type="text", text="ok")])

        async def super_call(
            _self,
            name,
            arguments=None,
            *,
            version=None,
            run_middleware=True,
        ):
            if run_middleware:
                return await dynamic_mcp.call_tool(
                    name,
                    arguments or {},
                    version=version,
                    run_middleware=False,
                )
            return tool_result

        with (
            patch.object(dynamic_mcp, "list_tools", return_value=available_tools),
            patch("preloop.services.dynamic_fastmcp.get_db") as mock_get_db,
            patch(
                "preloop.services.dynamic_fastmcp.crud_tool_configuration.get_multi_by_account",
                return_value=[],
            ),
            patch(
                "preloop.models.db.session.get_async_db_session",
                new=MagicMock(return_value=async_db),
            ),
            patch(
                "preloop.services.policy_evaluator.evaluate_policy_async",
                new=AsyncMock(return_value=("allow", None, None)),
            ),
            patch.object(dynamic_mcp, "_persist_tool_call_activity") as persist,
            patch.object(
                dynamic_mcp.__class__.__bases__[0],
                "call_tool",
                new=super_call,
                create=True,
            ),
        ):
            mock_get_db.side_effect = lambda: iter([MagicMock()])
            result = await dynamic_mcp.call_tool("get_issue", {"issue": "ABC-1"})

        assert result is tool_result
        persist.assert_called_once()
        assert persist.call_args.kwargs["status"] == "succeeded"


class TestApprovalDenialUsageOutcome:
    """Human denial inside a proxied wrapper must not record succeeded."""

    async def test_approval_denial_records_refused_usage_row(
        self, dynamic_mcp, user_context, monkeypatch
    ):
        """require_approval returning False persists refused, not succeeded."""
        from fastmcp.tools import ToolResult

        user_context.runtime_session_id = str(uuid4())
        dynamic_mcp.set_user_context_provider(lambda: user_context)
        monkeypatch.setattr(
            "preloop.services.dynamic_fastmcp._resolve_proxied_tool_server",
            lambda *args: MagicMock(
                id="server-123",
                name="Test server",
                tool_prefix=None,
                url="https://example.test/mcp",
                transport="streamable-http",
                auth_type="none",
                auth_config={},
            ),
        )
        monkeypatch.setattr(
            "preloop.services.dynamic_fastmcp.get_db",
            lambda: iter([MagicMock()]),
        )
        persist = MagicMock()

        monkeypatch.setattr(
            "preloop.services.dynamic_fastmcp.get_db",
            lambda: iter([MagicMock()]),
        )
        monkeypatch.setattr(
            "preloop.services.dynamic_fastmcp.kill_switch_service.tools_halted",
            lambda db, account_id: False,
        )
        monkeypatch.setattr(
            "preloop.services.dynamic_fastmcp.crud_tool_configuration.get_multi_by_account",
            lambda *args, **kwargs: [],
        )
        mock_session = MagicMock()
        mock_session.__aenter__ = AsyncMock(return_value=MagicMock())
        mock_session.__aexit__ = AsyncMock(return_value=None)
        monkeypatch.setattr(
            "preloop.models.db.session.get_async_db_session",
            lambda: mock_session,
        )
        monkeypatch.setattr(
            "preloop.services.policy_evaluator.evaluate_policy_async",
            AsyncMock(return_value=("allow", None, None)),
        )
        monkeypatch.setattr(
            dynamic_mcp,
            "list_tools",
            AsyncMock(
                return_value=[Tool(name="safe_tool", description="Safe", parameters={})]
            ),
        )
        monkeypatch.setattr(
            "preloop.services.approval_helper.require_approval",
            AsyncMock(return_value=(False, "Denied by human approver")),
        )
        monkeypatch.setattr(dynamic_mcp, "_persist_tool_call_activity", persist)

        wrapper = dynamic_mcp._create_proxied_tool_wrapper(
            tool_name="safe_tool",
            account_id=user_context.account_id,
            description="Safe tool",
            input_schema={"properties": {"ok": {"type": "string"}}},
        )
        safe_account_id = user_context.account_id.replace("-", "_")
        internal_name = f"account_{safe_account_id}_safe_tool"
        dynamic_mcp.tool()(wrapper)
        dynamic_mcp._registered_proxied_tools.add(internal_name)
        dynamic_mcp._proxied_tool_servers["safe_tool"] = "server-123"

        result = await dynamic_mcp.call_tool("safe_tool", {"ok": "yes"})

        assert isinstance(result, ToolResult)
        assert result.is_error
        assert "Denied by human approver" in result.content[0].text
        # Gate-level _refuse is not used; the wrapper denial hits the finally
        # block once with refused.
        refused_calls = [
            call
            for call in persist.call_args_list
            if call.kwargs.get("status") == "refused"
        ]
        assert len(refused_calls) == 1
        assert refused_calls[0].kwargs["client_tool_name"] == "safe_tool"
        assert all(
            call.kwargs.get("status") != "succeeded" for call in persist.call_args_list
        )


class TestProxiedTransportFailureUsageOutcome:
    """A raising upstream client must not be recorded as succeeded."""

    @pytest.mark.parametrize(
        "error",
        [
            RuntimeError("connection closed"),
            MCPAuthenticationError(401),
            MCPAuthenticationError(403),
        ],
    )
    async def test_client_call_tool_raise_records_failed(
        self, dynamic_mcp, user_context, monkeypatch, error, caplog
    ):
        """The wrapper's except path stamps failed, not a success string."""
        from fastmcp.tools import ToolResult

        audit = MagicMock()
        monkeypatch.setattr(
            "preloop.plugins.base.get_plugin_manager",
            lambda: MagicMock(get_service=lambda name: audit),
        )
        user_context.runtime_session_id = str(uuid4())
        dynamic_mcp.set_user_context_provider(lambda: user_context)
        persist = MagicMock()
        record_error = MagicMock()
        monkeypatch.setattr(
            "preloop.services.dynamic_fastmcp._record_mcp_server_error", record_error
        )
        client = MagicMock()
        client.call_tool = AsyncMock(side_effect=error)

        monkeypatch.setattr(
            "preloop.services.dynamic_fastmcp.get_db",
            lambda: iter([MagicMock()]),
        )
        monkeypatch.setattr(
            "preloop.services.dynamic_fastmcp.kill_switch_service.tools_halted",
            lambda db, account_id: False,
        )
        monkeypatch.setattr(
            "preloop.services.dynamic_fastmcp.crud_tool_configuration.get_multi_by_account",
            lambda *args, **kwargs: [],
        )
        mock_session = MagicMock()
        mock_session.__aenter__ = AsyncMock(return_value=MagicMock())
        mock_session.__aexit__ = AsyncMock(return_value=None)
        monkeypatch.setattr(
            "preloop.models.db.session.get_async_db_session",
            lambda: mock_session,
        )
        monkeypatch.setattr(
            "preloop.services.policy_evaluator.evaluate_policy_async",
            AsyncMock(return_value=("allow", None, None)),
        )
        monkeypatch.setattr(
            dynamic_mcp,
            "list_tools",
            AsyncMock(
                return_value=[
                    Tool(name="users.read-keys", description="Safe", parameters={})
                ]
            ),
        )
        monkeypatch.setattr(
            "preloop.services.approval_helper.require_approval",
            AsyncMock(return_value=(True, None)),
        )
        monkeypatch.setattr(
            "preloop.services.dynamic_fastmcp._resolve_proxied_tool_server",
            MagicMock(
                return_value=MagicMock(
                    name="upstream",
                    tool_prefix=None,
                    url="http://example.test",
                    auth_type="none",
                    auth_config={},
                    transport="http",
                )
            ),
        )
        monkeypatch.setattr(
            "preloop.services.dynamic_fastmcp.get_mcp_client_pool",
            lambda: MagicMock(get_client=AsyncMock(return_value=client)),
        )
        monkeypatch.setattr(
            dynamic_mcp,
            "_halt_dispatch_denial",
            AsyncMock(return_value=None),
        )
        monkeypatch.setattr(dynamic_mcp, "_persist_tool_call_activity", persist)

        wrapper = dynamic_mcp._create_proxied_tool_wrapper(
            tool_name="users.read-keys",
            account_id=user_context.account_id,
            description="Safe tool",
            input_schema={"properties": {"ok": {"type": "string"}}},
        )
        safe_account_id = user_context.account_id.replace("-", "_")
        internal_name = f"account_{safe_account_id}_users.read-keys"
        dynamic_mcp.tool()(wrapper)
        dynamic_mcp._registered_proxied_tools.add(internal_name)
        dynamic_mcp._proxied_tool_servers["users.read-keys"] = "server-123"

        result = await dynamic_mcp.call_tool("users.read-keys", {"ok": "yes"})

        assert isinstance(result, ToolResult)
        assert result.is_error
        assert str(error) in result.content[0].text
        client.call_tool.assert_awaited_once_with(
            "users.read-keys", {"ok": "yes"}, correlation_id=ANY
        )
        assert "temporarily unavailable" not in result.content[0].text
        failed_calls = [
            call
            for call in persist.call_args_list
            if call.kwargs.get("status") == "failed"
        ]
        if isinstance(error, MCPAuthenticationError):
            record_error.assert_called_once()
            assert f"http_{error.status_code}" in record_error.call_args.args[1]
            assert f"status={error.status_code}" in caplog.text
            assert (
                f"correlation_id={client.call_tool.await_args.kwargs['correlation_id']}"
                in caplog.text
            )
            assert "dispatched=False" in caplog.text
            assert not any(
                record.name == "preloop.services.dynamic_fastmcp"
                and record.levelname == "ERROR"
                for record in caplog.records
            )
        else:
            assert any(
                record.levelname == "ERROR" and "RuntimeError" in record.message
                for record in caplog.records
            )
        assert len(failed_calls) == 1
        assert failed_calls[0].kwargs["client_tool_name"] == "users.read-keys"
        assert str(error) in (failed_calls[0].kwargs.get("summary") or "")
        assert all(
            call.kwargs.get("status") != "succeeded" for call in persist.call_args_list
        )


class TestAttributedRefusalUsageOutcome:
    """Denials that return early still leave a refused row when a session exists."""

    async def test_replay_halt_records_refused_under_the_client_name(
        self, dynamic_mcp, user_context
    ):
        user_context.runtime_session_id = str(uuid4())
        dynamic_mcp.set_user_context_provider(lambda: user_context)
        persist = MagicMock()
        dynamic_mcp._persist_tool_call_activity = persist
        dynamic_mcp._halt_dispatch_denial = AsyncMock(return_value="kill switch")
        safe_account_id = user_context.account_id.replace("-", "_")
        internal_name = f"account_{safe_account_id}_external_write"

        result = await dynamic_mcp.call_registered_tool_without_policy(
            internal_name,
            {"path": "/tmp"},
            account_id=user_context.account_id,
        )

        assert result.is_error
        assert "kill switch" in result.content[0].text
        persist.assert_called_once()
        kwargs = persist.call_args.kwargs
        assert kwargs["status"] == "refused"
        assert kwargs["client_tool_name"] == "external_write"
        assert kwargs["summary"] == "kill switch"

    async def test_replay_halt_without_context_writes_no_row(self, dynamic_mcp):
        dynamic_mcp._user_context_provider = lambda: None
        persist = MagicMock()
        dynamic_mcp._persist_tool_call_activity = persist
        dynamic_mcp._halt_dispatch_denial = AsyncMock(return_value="owner halted")

        result = await dynamic_mcp.call_registered_tool_without_policy(
            "write", {}, account_id="approval-owner"
        )

        assert result.is_error
        assert result.content[0].text == "owner halted"
        persist.assert_not_called()

    async def test_direct_internal_name_records_refused(
        self, dynamic_mcp, user_context
    ):
        user_context.runtime_session_id = str(uuid4())
        dynamic_mcp.set_user_context_provider(lambda: user_context)
        persist = MagicMock()
        dynamic_mcp._persist_tool_call_activity = persist
        safe_account_id = user_context.account_id.replace("-", "_")
        internal_name = f"account_{safe_account_id}_safe_tool"
        dynamic_mcp._registered_proxied_tools.add(internal_name)

        result = await dynamic_mcp.call_tool(internal_name, {"ok": "1"})

        assert result.is_error
        assert "internal tool name" in result.content[0].text
        persist.assert_called_once()
        kwargs = persist.call_args.kwargs
        assert kwargs["status"] == "refused"
        assert kwargs["client_tool_name"] == "safe_tool"


class TestPlaywrightBrowserStepDerivation:
    """A proxied Playwright MCP call also records a browser_step (#885)."""

    PNG_B64 = (
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA"
        "60e6kgAAAABJRU5ErkJggg=="
    )

    def _proxy(
        self,
        dynamic_mcp,
        user_context,
        monkeypatch,
        *,
        tool_name: str,
        upstream_result,
        approve: bool = True,
    ) -> dict:
        """Register ``tool_name`` as a proxied tool with a fake upstream.

        Returns the mocks for the persistence calls the derivation makes,
        so a test can assert on what reached the CRUD layer.
        """
        from preloop.models.crud import crud_runtime_session_activity

        user_context.runtime_session_id = str(uuid4())
        dynamic_mcp.set_user_context_provider(lambda: user_context)
        client = MagicMock()
        client.call_tool = AsyncMock(return_value=upstream_result)
        mock_session = MagicMock()
        mock_session.__aenter__ = AsyncMock(return_value=MagicMock())
        mock_session.__aexit__ = AsyncMock(return_value=None)

        monkeypatch.setattr(
            "preloop.services.dynamic_fastmcp.get_db",
            lambda: iter([MagicMock()]),
        )
        monkeypatch.setattr(
            "preloop.services.dynamic_fastmcp.kill_switch_service.tools_halted",
            lambda db, account_id: False,
        )
        monkeypatch.setattr(
            "preloop.services.dynamic_fastmcp.crud_tool_configuration.get_multi_by_account",
            lambda *args, **kwargs: [],
        )
        monkeypatch.setattr(
            "preloop.models.db.session.get_async_db_session",
            lambda: mock_session,
        )
        monkeypatch.setattr(
            "preloop.services.policy_evaluator.evaluate_policy_async",
            AsyncMock(return_value=("allow", None, None)),
        )
        monkeypatch.setattr(
            dynamic_mcp,
            "list_tools",
            AsyncMock(
                return_value=[
                    Tool(name=tool_name, description="Browser", parameters={})
                ]
            ),
        )
        monkeypatch.setattr(
            "preloop.services.approval_helper.require_approval",
            AsyncMock(
                return_value=(True, None) if approve else (False, "Denied by policy")
            ),
        )
        monkeypatch.setattr(
            "preloop.services.dynamic_fastmcp._resolve_proxied_tool_server",
            MagicMock(
                return_value=MagicMock(
                    name="browser",
                    url="http://example.test",
                    auth_type="none",
                    auth_config={},
                    transport="stdio",
                )
            ),
        )
        monkeypatch.setattr(
            "preloop.services.dynamic_fastmcp.get_mcp_client_pool",
            lambda: MagicMock(get_client=AsyncMock(return_value=client)),
        )
        monkeypatch.setattr(
            dynamic_mcp, "_halt_dispatch_denial", AsyncMock(return_value=None)
        )
        # The tool_call row itself is covered elsewhere; keep it out of the DB.
        persist_tool_call = MagicMock()
        monkeypatch.setattr(
            dynamic_mcp, "_persist_tool_call_activity", persist_tool_call
        )

        row = MagicMock()
        row.metadata_ = {}
        log_browser_step = MagicMock(return_value=(row, True))
        monkeypatch.setattr(
            crud_runtime_session_activity, "log_browser_step", log_browser_step
        )
        monkeypatch.setattr(
            crud_runtime_session_activity,
            "next_browser_step_index",
            MagicMock(return_value=4),
        )
        attach_screenshot = MagicMock()
        monkeypatch.setattr(
            "preloop.services.browser_steps.attach_screenshot", attach_screenshot
        )
        enforce_bound = MagicMock(return_value=[])
        monkeypatch.setattr(
            "preloop.services.browser_steps.enforce_session_screenshot_bound",
            enforce_bound,
        )
        index_browser_step = MagicMock(return_value=[])
        monkeypatch.setattr(
            "preloop.services.session_search_index.index_browser_step",
            index_browser_step,
        )

        wrapper = dynamic_mcp._create_proxied_tool_wrapper(
            tool_name=tool_name,
            account_id=user_context.account_id,
            description="Playwright MCP tool",
            input_schema={
                "properties": {
                    "url": {"type": "string"},
                    "element": {"type": "string"},
                    "ref": {"type": "string"},
                    "text": {"type": "string"},
                    "filename": {"type": "string"},
                }
            },
        )
        safe_account_id = user_context.account_id.replace("-", "_")
        dynamic_mcp.tool()(wrapper)
        dynamic_mcp._registered_proxied_tools.add(
            f"account_{safe_account_id}_{tool_name}"
        )
        dynamic_mcp._proxied_tool_servers[tool_name] = "server-browser"
        dynamic_mcp._proxied_tool_server_names[tool_name] = "browser"
        return {
            "client": client,
            "persist_tool_call": persist_tool_call,
            "log_browser_step": log_browser_step,
            "attach_screenshot": attach_screenshot,
            "enforce_bound": enforce_bound,
            "index_browser_step": index_browser_step,
            "row": row,
        }

    @pytest.mark.parametrize("status", ["approved", "declined", "expired", None])
    async def test_proxied_result_carries_the_approval_separately(
        self,
        dynamic_mcp: DynamicFastMCP,
        user_context: UserContext,
        monkeypatch: pytest.MonkeyPatch,
        status: str | None,
    ) -> None:
        """Exercise the normal tools/call wrapper and serialize its wire result."""
        from preloop.services.approval_outcome import (
            ApprovalOutcome,
            mcp_approval_outcomes,
        )

        from preloop.services.mcp_client_pool import UpstreamToolContent

        upstream = UpstreamToolContent(
            [types.TextContent(type="text", text="Sample result")],
            structured_content={"approval_outcomes": "upstream-owned", "ok": True},
        )
        mocks = self._proxy(
            dynamic_mcp,
            user_context,
            monkeypatch,
            tool_name="sample_tool",
            upstream_result=upstream,
        )
        approved = status in (None, "approved")

        async def gate(**kwargs: Any) -> tuple[bool, str]:
            if status is not None:
                outcomes = mcp_approval_outcomes.get()
                assert outcomes is not None
                outcomes.append(
                    ApprovalOutcome(
                        request_id=str(uuid4()),
                        status=status,
                        decided_by="Example Approver" if status != "expired" else None,
                        waited_seconds=42,
                    )
                )
            return approved, "" if approved else f"Approval {status}"

        monkeypatch.setattr("preloop.services.approval_helper.require_approval", gate)
        result = await dynamic_mcp.call_tool("sample_tool", {})
        wire = result.to_mcp_result()
        if approved:
            mocks["client"].call_tool.assert_awaited_once()
            assert result.content[0].text == "Sample result"
        else:
            mocks["client"].call_tool.assert_not_awaited()
            assert result.is_error

        if status is None:
            assert len(result.content) == 1
            assert result.structured_content == upstream.structured_content
            assert result.meta is None
        else:
            block = result.content[-1].text
            label, _, payload = block.partition("\n")
            assert label == "Preloop approval outcome:"
            decision = json.loads(payload)
            assert decision["status"] == status
            assert decision["required"] is True
            assert wire.meta["preloop.dev/approval-outcomes"] == [decision]
            if approved:
                assert wire.structured_content == {
                    "tool_result": upstream.structured_content,
                    "approval_outcomes": [decision],
                }

        assert mcp_approval_outcomes.get() is None

    async def test_browser_navigate_records_a_tool_call_and_a_browser_step(
        self, dynamic_mcp, user_context, monkeypatch
    ):
        mocks = self._proxy(
            dynamic_mcp,
            user_context,
            monkeypatch,
            tool_name="browser_navigate",
            upstream_result=[types.TextContent(type="text", text="Navigated")],
        )

        result = await dynamic_mcp.call_tool(
            "browser_navigate", {"url": "https://app.example.com/inbox"}
        )

        assert not result.is_error
        assert result.content[0].text == "Navigated"
        tool_calls = [
            call
            for call in mocks["persist_tool_call"].call_args_list
            if call.kwargs["status"] == "succeeded"
        ]
        assert len(tool_calls) == 1
        assert tool_calls[0].kwargs["client_tool_name"] == "browser_navigate"
        correlation_id = tool_calls[0].kwargs["correlation_id"]

        mocks["log_browser_step"].assert_called_once()
        kwargs = mocks["log_browser_step"].call_args.kwargs
        assert str(kwargs["account_id"]) == user_context.account_id
        assert str(kwargs["runtime_session_id"]) == user_context.runtime_session_id
        assert kwargs["commit"] is False
        step = kwargs["step"]
        assert step.action == "navigate"
        assert step.url == "https://app.example.com/inbox"
        assert step.source == "playwright_mcp"
        assert step.source_step_id == correlation_id
        assert step.step_index == 4
        assert step.status == "success"
        mocks["index_browser_step"].assert_called_once_with(
            mocks["index_browser_step"].call_args.args[0],
            activity=mocks["row"],
            commit=False,
        )
        mocks["attach_screenshot"].assert_not_called()

    async def test_browser_type_keeps_the_typed_text_out_of_the_step(
        self, dynamic_mcp, user_context, monkeypatch
    ):
        mocks = self._proxy(
            dynamic_mcp,
            user_context,
            monkeypatch,
            tool_name="browser_type",
            upstream_result=[types.TextContent(type="text", text="Typed")],
        )

        await dynamic_mcp.call_tool(
            "browser_type", {"element": "Password", "ref": "e3", "text": "hunter2"}
        )

        step = mocks["log_browser_step"].call_args.kwargs["step"]
        assert "hunter2" not in step.model_dump_json()
        assert step.extra["typed_chars"] == 7
        assert step.target == "Password"

    async def test_browser_take_screenshot_attaches_the_image_and_returns_the_same_text(
        self, dynamic_mcp, user_context, monkeypatch
    ):
        image = types.ImageContent(
            type="image", data=self.PNG_B64, mimeType="image/png"
        )
        upstream = [
            types.TextContent(type="text", text="Took the viewport screenshot"),
            image,
        ]
        mocks = self._proxy(
            dynamic_mcp,
            user_context,
            monkeypatch,
            tool_name="browser_take_screenshot",
            upstream_result=upstream,
        )

        result = await dynamic_mcp.call_tool(
            "browser_take_screenshot", {"filename": "inbox.png"}
        )

        assert not result.is_error
        # #1151: the agent receives the image block, not its str() dump.
        assert [block.type for block in result.content] == ["text", "image"]
        assert result.content[1].data == self.PNG_B64
        step = mocks["log_browser_step"].call_args.kwargs["step"]
        assert step.action == "screenshot"
        mocks["attach_screenshot"].assert_called_once()
        kwargs = mocks["attach_screenshot"].call_args.kwargs
        assert kwargs["activity"] is mocks["row"]
        assert kwargs["content_type"] == "image/png"
        assert kwargs["data"].startswith(b"\x89PNG\r\n\x1a\n")
        assert kwargs["source"] == "playwright_mcp"
        assert kwargs["source_ref"] == step.source_step_id
        mocks["enforce_bound"].assert_called_once()

    async def test_a_non_playwright_proxied_tool_derives_no_step(
        self, dynamic_mcp, user_context, monkeypatch
    ):
        mocks = self._proxy(
            dynamic_mcp,
            user_context,
            monkeypatch,
            tool_name="get_issue",
            upstream_result=[types.TextContent(type="text", text="ABC-1")],
        )

        result = await dynamic_mcp.call_tool("get_issue", {"url": "ABC-1"})

        assert result.content[0].text == "ABC-1"
        assert mocks["persist_tool_call"].call_count == 1
        mocks["log_browser_step"].assert_not_called()

    async def test_the_setting_turns_derivation_off(
        self, dynamic_mcp, user_context, monkeypatch
    ):
        from preloop.config import settings

        monkeypatch.setattr(settings, "mcp_playwright_derive_browser_steps", False)
        mocks = self._proxy(
            dynamic_mcp,
            user_context,
            monkeypatch,
            tool_name="browser_navigate",
            upstream_result=[types.TextContent(type="text", text="Navigated")],
        )

        result = await dynamic_mcp.call_tool(
            "browser_navigate", {"url": "https://app.example.com"}
        )

        assert result.content[0].text == "Navigated"
        assert mocks["persist_tool_call"].call_count == 1
        mocks["log_browser_step"].assert_not_called()

    async def test_a_refused_call_records_no_step(
        self, dynamic_mcp, user_context, monkeypatch
    ):
        mocks = self._proxy(
            dynamic_mcp,
            user_context,
            monkeypatch,
            tool_name="browser_navigate",
            upstream_result=[types.TextContent(type="text", text="Navigated")],
            approve=False,
        )

        result = await dynamic_mcp.call_tool(
            "browser_navigate", {"url": "https://app.example.com"}
        )

        assert result.is_error
        mocks["client"].call_tool.assert_not_called()
        statuses = [
            c.kwargs["status"] for c in mocks["persist_tool_call"].call_args_list
        ]
        assert statuses == ["refused"]
        mocks["log_browser_step"].assert_not_called()

    async def test_a_derivation_failure_does_not_fail_the_tool_call(
        self, dynamic_mcp, user_context, monkeypatch
    ):
        mocks = self._proxy(
            dynamic_mcp,
            user_context,
            monkeypatch,
            tool_name="browser_navigate",
            upstream_result=[types.TextContent(type="text", text="Navigated")],
        )
        mocks["log_browser_step"].side_effect = RuntimeError("database is away")
        log_exception = MagicMock()
        monkeypatch.setattr(
            "preloop.services.dynamic_fastmcp.logger.error", log_exception
        )

        result = await dynamic_mcp.call_tool(
            "browser_navigate", {"url": "https://app.example.com"}
        )

        assert not result.is_error
        assert result.content[0].text == "Navigated"
        assert mocks["persist_tool_call"].call_count == 1
        log_exception.assert_called_once()
        assert "Failed to derive browser step" in log_exception.call_args.args[0]
        assert log_exception.call_args.args[1] == "browser_navigate"
        mocks["index_browser_step"].assert_not_called()

    async def test_the_raw_result_does_not_leak_into_the_next_call(
        self, dynamic_mcp, user_context, monkeypatch
    ):
        from preloop.services.dynamic_fastmcp import _proxied_raw_result_var

        self._proxy(
            dynamic_mcp,
            user_context,
            monkeypatch,
            tool_name="browser_take_screenshot",
            upstream_result=[
                types.ImageContent(
                    type="image", data=self.PNG_B64, mimeType="image/png"
                )
            ],
        )

        await dynamic_mcp.call_tool("browser_take_screenshot", {})

        assert _proxied_raw_result_var.get(None) is None
