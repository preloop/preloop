"""Tests for MCP tool discovery service."""

import uuid
from unittest.mock import AsyncMock, MagicMock

import pytest

from preloop.services.mcp_tool_discovery import (
    get_all_enabled_proxied_tools,
    get_cached_tools_for_server,
    scan_mcp_server_tools,
)
from preloop.models.models.mcp_server import MCPServer
from preloop.models.models.mcp_tool import MCPTool
from preloop.models.models.tool_configuration import ToolConfiguration

pytestmark = pytest.mark.asyncio


def _annotation_scan_db(server_id, existing):
    """Mock a DB holding one active server and the given cached tools.

    Args:
        server_id: The server's id.
        existing: Cached MCPTool rows for the server.

    Returns:
        (db, server, added): the mock session, the server, and the list
        that collects rows passed to ``db.add``.
    """
    server = MagicMock(spec=MCPServer)
    server.id = server_id
    server.name = "Upstream"
    server.url = "http://upstream.test"
    server.auth_type = "none"
    server.auth_config = {}
    server.transport = "http"
    added = []
    db = MagicMock()
    db.add.side_effect = added.append

    def query(model, *args):
        q = MagicMock()
        if model == MCPServer:
            q.filter.return_value.first.return_value = server
        else:
            q.filter.return_value.all.return_value = list(existing) + added
        return q

    db.query.side_effect = query
    return db, server, added


class TestScanStoresUpstreamAnnotations:
    """Discovery writes upstream ToolAnnotations into MCPTool.annotations."""

    async def _scan(self, mocker, upstream_tools, existing=()):
        from preloop.services.mcp_tool_discovery import scan_mcp_server_tools

        server_id = uuid.uuid4()
        db, _, added = _annotation_scan_db(server_id, existing)
        client = AsyncMock()
        client.list_tools.return_value = upstream_tools
        pool = MagicMock()
        pool.get_client = AsyncMock(return_value=client)
        mocker.patch(
            "preloop.services.mcp_tool_discovery.get_mcp_client_pool",
            return_value=pool,
        )
        await scan_mcp_server_tools(server_id, db)
        return added

    async def test_insert_path_stores_annotations(self, mocker):
        from mcp.types import Tool, ToolAnnotations

        upstream = [
            Tool(
                name="delete_repo",
                inputSchema={"type": "object"},
                annotations=ToolAnnotations(title="Delete", destructiveHint=True),
            ),
            Tool(name="plain", inputSchema={"type": "object"}),
        ]

        added = await self._scan(mocker, upstream)

        by_name = {t.name: t for t in added}
        assert by_name["delete_repo"].annotations == {
            "title": "Delete",
            "destructiveHint": True,
        }
        assert by_name["plain"].annotations is None

    async def test_update_path_replaces_and_clears_annotations(self, mocker):
        from mcp.types import Tool, ToolAnnotations

        changed = MagicMock(spec=MCPTool)
        changed.name = "changed"
        changed.annotations = {"readOnlyHint": True}
        dropped = MagicMock(spec=MCPTool)
        dropped.name = "dropped"
        dropped.annotations = {"readOnlyHint": True}
        upstream = [
            Tool(
                name="changed",
                inputSchema={"type": "object"},
                annotations=ToolAnnotations(readOnlyHint=False),
            ),
            Tool(name="dropped", inputSchema={"type": "object"}),
        ]

        await self._scan(mocker, upstream, existing=[changed, dropped])

        assert changed.annotations == {"readOnlyHint": False}
        assert dropped.annotations is None


class TestScanMCPServerTools:
    """Test scan_mcp_server_tools function."""

    async def test_scan_new_tools_success(self, mocker):
        """Test scanning server with new tools."""
        # Setup mock database
        mock_db = MagicMock()
        server_id = uuid.uuid4()

        # Mock MCP server
        mock_server = MagicMock(spec=MCPServer)
        mock_server.id = server_id
        mock_server.name = "Test Server"
        mock_server.url = "http://test.com"
        mock_server.auth_type = "none"
        mock_server.auth_config = {}
        mock_server.transport = "http"

        # Mock database queries
        mock_db.query.return_value.filter.return_value.first.return_value = mock_server
        mock_db.query.return_value.filter.return_value.all.side_effect = [
            [],  # No existing tools
            [],  # Return empty for final query (will be replaced)
        ]

        # Mock MCP client
        mock_tool_obj = MagicMock()
        mock_tool_obj.name = "test_tool"
        mock_tool_obj.description = "Test tool description"
        mock_tool_obj.input_schema = {"type": "object"}

        mock_client = AsyncMock()
        mock_client.list_tools.return_value = [mock_tool_obj]

        mock_client_pool = MagicMock()
        mock_client_pool.get_client = AsyncMock(return_value=mock_client)

        mocker.patch(
            "preloop.services.mcp_tool_discovery.get_mcp_client_pool",
            return_value=mock_client_pool,
        )

        # Track added tools
        added_tools = []

        def mock_add(obj):
            added_tools.append(obj)

        mock_db.add.side_effect = mock_add

        # Mock final query to return added tools
        def mock_query_side_effect(*args):
            mock_query = MagicMock()
            if args[0] == MCPServer:
                mock_query.filter.return_value.first.return_value = mock_server
            elif args[0] == MCPTool:
                # For the first call (checking existing), return empty
                # For the second call (getting all), return added tools
                if len(added_tools) > 0:
                    mock_query.filter.return_value.all.return_value = added_tools
                else:
                    mock_query.filter.return_value.all.return_value = []
            return mock_query

        mock_db.query.side_effect = mock_query_side_effect

        # Execute
        await scan_mcp_server_tools(server_id, mock_db)

        # Verify
        assert len(added_tools) == 1
        assert added_tools[0].name == "test_tool"
        assert added_tools[0].description == "Test tool description"
        assert mock_db.commit.called
        assert mock_server.status == "active"
        assert mock_server.last_error is None

    async def test_scan_update_existing_tools(self, mocker):
        """Test scanning server with existing tools to update."""
        # Setup mock database
        mock_db = MagicMock()
        server_id = uuid.uuid4()

        # Mock MCP server
        mock_server = MagicMock(spec=MCPServer)
        mock_server.id = server_id
        mock_server.name = "Test Server"
        mock_server.url = "http://test.com"
        mock_server.auth_type = "none"
        mock_server.auth_config = {}
        mock_server.transport = "http"

        # Mock existing tool
        existing_tool = MagicMock(spec=MCPTool)
        existing_tool.name = "test_tool"
        existing_tool.description = "Old description"
        existing_tool.input_schema = {"type": "object"}

        # Mock database queries
        def mock_query_side_effect(*args):
            mock_query = MagicMock()
            if args[0] == MCPServer:
                mock_query.filter.return_value.first.return_value = mock_server
            elif args[0] == MCPTool:
                mock_query.filter.return_value.all.return_value = [existing_tool]
            return mock_query

        mock_db.query.side_effect = mock_query_side_effect

        # Mock MCP client with updated tool
        mock_tool_obj = MagicMock()
        mock_tool_obj.name = "test_tool"
        mock_tool_obj.description = "Updated description"
        mock_tool_obj.input_schema = {"type": "object", "properties": {}}

        mock_client = AsyncMock()
        mock_client.list_tools.return_value = [mock_tool_obj]

        mock_client_pool = MagicMock()
        mock_client_pool.get_client = AsyncMock(return_value=mock_client)

        mocker.patch(
            "preloop.services.mcp_tool_discovery.get_mcp_client_pool",
            return_value=mock_client_pool,
        )

        # Execute
        await scan_mcp_server_tools(server_id, mock_db)

        # Verify tool was updated
        assert existing_tool.description == "Updated description"
        assert mock_db.commit.called
        assert mock_server.status == "active"

    async def test_scan_server_not_found(self):
        """Test scanning non-existent server raises ValueError."""
        mock_db = MagicMock()
        server_id = uuid.uuid4()

        mock_db.query.return_value.filter.return_value.first.return_value = None

        with pytest.raises(ValueError) as exc_info:
            await scan_mcp_server_tools(server_id, mock_db)

        assert "MCP server not found" in str(exc_info.value)

    async def test_scan_client_error_returns_cached_tools_and_notifies(self, mocker):
        """Test scanning server when client raises error."""
        # Setup mock database
        mock_db = MagicMock()
        server_id = uuid.uuid4()

        # Mock MCP server
        mock_server = MagicMock(spec=MCPServer)
        mock_server.id = server_id
        mock_server.name = "Test Server"
        mock_server.url = "http://test.com"
        mock_server.auth_type = "none"
        mock_server.auth_config = {}
        mock_server.transport = "http"

        mock_db.query.return_value.filter.return_value.first.return_value = mock_server
        cached_tool = MagicMock(spec=MCPTool)
        cached_tool.name = "cached_tool"

        # Mock MCP client that raises error
        mock_client = AsyncMock()
        mock_client.list_tools.side_effect = Exception("Connection failed")

        mock_client_pool = MagicMock()
        mock_client_pool.get_client = AsyncMock(return_value=mock_client)

        mocker.patch(
            "preloop.services.mcp_tool_discovery.get_mcp_client_pool",
            return_value=mock_client_pool,
        )
        mock_notify = mocker.patch(
            "preloop.sync.tasks.notify_admins",
        )
        mocker.patch(
            "preloop.services.mcp_tool_discovery.crud_mcp_tool.get_by_server",
            return_value=[cached_tool],
        )

        # Execute
        result = await scan_mcp_server_tools(server_id, mock_db)

        assert result == [cached_tool]
        assert mock_server.status == "error"
        assert mock_server.last_error == (
            "MCP connection failed (Exception). "
            "Verify the endpoint, authentication and MCP protocol, then rescan."
        )
        assert mock_db.commit.called
        mock_notify.assert_called_once()

    async def test_scan_already_error_skips_notification(self, mocker):
        """Rescanning an already-unhealthy server must not re-notify admins."""
        mock_db = MagicMock()
        server_id = uuid.uuid4()

        mock_server = MagicMock(spec=MCPServer)
        mock_server.id = server_id
        mock_server.name = "Test Server"
        mock_server.url = "http://test.com"
        mock_server.auth_type = "none"
        mock_server.auth_config = {}
        mock_server.transport = "http"
        mock_server.status = "error"  # already unhealthy

        mock_db.query.return_value.filter.return_value.first.return_value = mock_server
        cached_tool = MagicMock(spec=MCPTool)
        cached_tool.name = "cached_tool"

        mock_client = AsyncMock()
        mock_client.list_tools.side_effect = Exception("Connection failed")
        mock_client_pool = MagicMock()
        mock_client_pool.get_client = AsyncMock(return_value=mock_client)
        mocker.patch(
            "preloop.services.mcp_tool_discovery.get_mcp_client_pool",
            return_value=mock_client_pool,
        )
        mock_notify = mocker.patch("preloop.sync.tasks.notify_admins")
        mocker.patch(
            "preloop.services.mcp_tool_discovery.crud_mcp_tool.get_by_server",
            return_value=[cached_tool],
        )

        result = await scan_mcp_server_tools(server_id, mock_db)

        assert result == [cached_tool]
        assert mock_server.status == "error"
        mock_notify.assert_not_called()


class TestGetCachedToolsForServer:
    """Test get_cached_tools_for_server function."""

    async def test_get_cached_tools_success(self):
        """Test getting cached tools for a server."""
        mock_db = MagicMock()
        server_id = uuid.uuid4()

        # Mock tools
        tool1 = MagicMock(spec=MCPTool)
        tool1.name = "tool1"
        tool2 = MagicMock(spec=MCPTool)
        tool2.name = "tool2"

        mock_db.query.return_value.filter.return_value.all.return_value = [tool1, tool2]

        # Execute
        result = await get_cached_tools_for_server(server_id, mock_db)

        # Verify
        assert len(result) == 2
        assert result[0].name == "tool1"
        assert result[1].name == "tool2"

    async def test_get_cached_tools_empty(self):
        """Test getting cached tools when none exist."""
        mock_db = MagicMock()
        server_id = uuid.uuid4()

        mock_db.query.return_value.filter.return_value.all.return_value = []

        # Execute
        result = await get_cached_tools_for_server(server_id, mock_db)

        # Verify
        assert len(result) == 0
        assert result == []


class TestGetAllEnabledProxiedTools:
    """Test get_all_enabled_proxied_tools function."""

    async def test_get_enabled_proxied_tools_default_enabled(self):
        """Test getting proxied tools with default enabled state."""
        mock_db = MagicMock()
        account_id = str(uuid.uuid4())

        # Mock MCP server
        server = MagicMock(spec=MCPServer)
        server.id = uuid.uuid4()
        server.name = "Test Server"
        server.status = "active"
        server.tool_prefix = None

        # Mock tools
        tool1 = MagicMock(spec=MCPTool)
        tool1.name = "tool1"
        tool1.mcp_server_id = server.id

        tool2 = MagicMock(spec=MCPTool)
        tool2.name = "tool2"
        tool2.mcp_server_id = server.id

        # Mock database queries
        def mock_query_side_effect(*args):
            mock_query = MagicMock()
            if args[0] == MCPServer:
                mock_query.filter.return_value.order_by.return_value.all.return_value = [
                    server
                ]
            elif args[0] == ToolConfiguration:
                mock_query.filter.return_value.all.return_value = []  # No configs
            elif args[0] == MCPTool:
                mock_query.filter.return_value.all.return_value = [tool1, tool2]
            return mock_query

        mock_db.query.side_effect = mock_query_side_effect

        # Execute
        result = await get_all_enabled_proxied_tools(account_id, mock_db)

        # Verify - should include both tools as default is enabled
        assert len(result) == 2
        assert result[0] == (server, tool1)
        assert result[1] == (server, tool2)

    async def test_get_enabled_proxied_tools_with_disabled_tool(self):
        """Test getting proxied tools with one explicitly disabled."""
        mock_db = MagicMock()
        account_id = str(uuid.uuid4())

        # Mock MCP server
        server = MagicMock(spec=MCPServer)
        server.id = uuid.uuid4()
        server.name = "Test Server"
        server.status = "active"
        server.tool_prefix = None

        # Mock tools
        tool1 = MagicMock(spec=MCPTool)
        tool1.name = "tool1"
        tool1.mcp_server_id = server.id

        tool2 = MagicMock(spec=MCPTool)
        tool2.name = "tool2"
        tool2.mcp_server_id = server.id

        # Mock tool configuration (tool2 is disabled)
        config = MagicMock(spec=ToolConfiguration)
        config.tool_name = "tool2"
        config.upstream_name = "tool2"
        config.mcp_server_id = server.id
        config.is_enabled = False

        # Mock database queries
        def mock_query_side_effect(*args):
            mock_query = MagicMock()
            if args[0] == MCPServer:
                mock_query.filter.return_value.order_by.return_value.all.return_value = [
                    server
                ]
            elif args[0] == ToolConfiguration:
                mock_query.filter.return_value.all.return_value = [config]
            elif args[0] == MCPTool:
                mock_query.filter.return_value.all.return_value = [tool1, tool2]
            return mock_query

        mock_db.query.side_effect = mock_query_side_effect

        # Execute
        result = await get_all_enabled_proxied_tools(account_id, mock_db)

        # Verify - should only include tool1
        assert len(result) == 1
        assert result[0] == (server, tool1)

    async def test_get_enabled_proxied_tools_no_servers(self):
        """Test getting proxied tools when no servers exist."""
        mock_db = MagicMock()
        account_id = str(uuid.uuid4())

        # Mock database queries
        def mock_query_side_effect(*args):
            mock_query = MagicMock()
            if args[0] == MCPServer:
                mock_query.filter.return_value.all.return_value = []
            elif args[0] == ToolConfiguration:
                mock_query.filter.return_value.all.return_value = []
            return mock_query

        mock_db.query.side_effect = mock_query_side_effect

        # Execute
        result = await get_all_enabled_proxied_tools(account_id, mock_db)

        # Verify
        assert len(result) == 0
