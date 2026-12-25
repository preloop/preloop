"""Tests for MCP Client Pool."""

import pytest
from unittest.mock import AsyncMock, MagicMock, patch

from mcp import types

from preloop.services.mcp_client_pool import (
    MCPClient,
    MCPClientPool,
    get_mcp_client_pool,
    mcp_client_config_fingerprint,
)

pytestmark = pytest.mark.asyncio


def mock_mcp_session():
    """Create mocks for a short-lived streamable HTTP MCP session."""
    mock_read_stream = MagicMock()
    mock_write_stream = MagicMock()
    mock_streams = AsyncMock()
    mock_streams.__aenter__ = AsyncMock(
        return_value=(mock_read_stream, mock_write_stream)
    )
    mock_streams.__aexit__ = AsyncMock(return_value=None)

    mock_session = AsyncMock()
    mock_session.__aenter__ = AsyncMock(return_value=mock_session)
    mock_session.__aexit__ = AsyncMock(return_value=None)
    mock_init_result = MagicMock()
    mock_init_result.protocol_version = "2024-11-05"
    mock_init_result.server_info = MagicMock()
    mock_init_result.server_info.name = "test-server"
    mock_session.initialize = AsyncMock(return_value=mock_init_result)
    mock_session.protocol_version = "2025-11-25"

    return mock_streams, mock_session


class TestMCPClientInit:
    """Test MCPClient initialization."""

    def test_init_with_defaults(self):
        """Test initialization with default values."""
        client = MCPClient(url="http://localhost:8001/mcp")

        assert client.url == "http://localhost:8001/mcp"
        assert client.auth_type == "none"
        assert client.auth_config == {}
        assert client.transport == "http-streaming"
        assert client._session is None
        assert client._connected is False

    def test_init_strips_trailing_slash(self):
        """Test that trailing slash is stripped from URL."""
        client = MCPClient(url="http://localhost:8001/mcp/")

        assert client.url == "http://localhost:8001/mcp"

    def test_init_with_bearer_auth(self):
        """Test initialization with bearer authentication."""
        client = MCPClient(
            url="http://localhost:8001/mcp",
            auth_type="bearer",
            auth_config={"token": "test-token"},
        )

        assert client.auth_type == "bearer"
        assert client.auth_config["token"] == "test-token"

    def test_init_with_api_key_auth(self):
        """Test initialization with API key authentication."""
        client = MCPClient(
            url="http://localhost:8001/mcp",
            auth_type="api_key",
            auth_config={"api_key": "test-key", "key_name": "X-Custom-Key"},
        )

        assert client.auth_type == "api_key"
        assert client.auth_config["api_key"] == "test-key"
        assert client.auth_config["key_name"] == "X-Custom-Key"


class TestMCPClientConnect:
    """Test MCPClient connection."""

    async def test_connect_success_no_auth(self):
        """Test successful connection without authentication."""
        client = MCPClient(url="http://localhost:8001/mcp")
        mock_streams, mock_session = mock_mcp_session()

        with (
            patch(
                "preloop.services.mcp_client_pool.streamable_http_client",
                return_value=mock_streams,
            ),
            patch(
                "preloop.services.mcp_client_pool.ClientSession",
                return_value=mock_session,
            ),
        ):
            await client.connect()

        assert client.is_connected()
        assert client._session is None

    async def test_connect_with_bearer_auth(self):
        """Test connection with bearer authentication."""
        client = MCPClient(
            url="http://localhost:8001/mcp",
            auth_type="bearer",
            auth_config={"token": "test-token"},
        )

        mock_streams, mock_session = mock_mcp_session()

        with (
            patch(
                "preloop.services.mcp_client_pool.streamable_http_client",
                return_value=mock_streams,
            ),
            patch(
                "preloop.services.mcp_client_pool.ClientSession",
                return_value=mock_session,
            ),
        ):
            await client.connect()

        assert client.is_connected()

    async def test_connect_with_api_key_auth(self):
        """Test connection with API key authentication."""
        client = MCPClient(
            url="http://localhost:8001/mcp",
            auth_type="api_key",
            auth_config={"api_key": "test-key"},
        )

        mock_streams, mock_session = mock_mcp_session()

        with (
            patch(
                "preloop.services.mcp_client_pool.streamable_http_client",
                return_value=mock_streams,
            ),
            patch(
                "preloop.services.mcp_client_pool.ClientSession",
                return_value=mock_session,
            ),
        ):
            await client.connect()

        assert client.is_connected()

    async def test_connect_failure_cleans_up(self):
        """Test that failed connection cleans up resources."""
        client = MCPClient(url="http://localhost:8001/mcp")

        mock_streams = AsyncMock()
        mock_streams.__aenter__ = AsyncMock(side_effect=Exception("Connection failed"))
        mock_streams.__aexit__ = AsyncMock(return_value=None)

        with patch(
            "preloop.services.mcp_client_pool.streamable_http_client",
            return_value=mock_streams,
        ):
            with pytest.raises(Exception, match="Connection failed"):
                await client.connect()

        assert not client.is_connected()

    async def test_connect_failure_does_not_leave_persistent_context(self):
        """Failed probes do not leave a cross-task context to close later."""
        client = MCPClient(url="http://localhost:8001/mcp")

        mock_streams = AsyncMock()
        mock_streams.__aenter__ = AsyncMock(side_effect=Exception("Connection failed"))
        mock_streams.__aexit__ = AsyncMock(return_value=None)

        with patch(
            "preloop.services.mcp_client_pool.streamable_http_client",
            return_value=mock_streams,
        ):
            with pytest.raises(Exception, match="Connection failed"):
                await client.connect()

        assert client._exit_stack is None
        assert client._session is None


class TestMCPClientClose:
    """Test MCPClient close."""

    async def test_close_connected_client(self):
        """Test closing a connected client."""
        client = MCPClient(url="http://localhost:8001/mcp")
        client._connected = True
        client._session = MagicMock()
        mock_exit_stack = AsyncMock()
        mock_exit_stack.aclose = AsyncMock()
        client._exit_stack = mock_exit_stack

        await client.close()

        assert not client.is_connected()
        assert client._session is None
        assert client._exit_stack is None

    async def test_close_when_not_connected(self):
        """Test closing when not connected."""
        client = MCPClient(url="http://localhost:8001/mcp")

        # Should not raise
        await client.close()

    async def test_close_clears_legacy_exit_stack_without_closing_cross_task_context(
        self,
    ):
        """Close only clears legacy pooled contexts to avoid cross-task aclose."""
        client = MCPClient(url="http://localhost:8001/mcp")
        client._connected = True
        old_exit_stack = AsyncMock()
        old_exit_stack.aclose = AsyncMock(
            side_effect=RuntimeError("cancel scope error")
        )
        client._exit_stack = old_exit_stack

        # Should not raise
        await client.close()

        assert not client.is_connected()
        old_exit_stack.aclose.assert_not_called()

    async def test_close_ignores_legacy_exit_stack_errors(self):
        """Legacy pooled contexts are abandoned instead of closed from this task."""
        client = MCPClient(url="http://localhost:8001/mcp")
        client._connected = True
        old_exit_stack = AsyncMock()
        old_exit_stack.aclose = AsyncMock(side_effect=RuntimeError("Different error"))
        client._exit_stack = old_exit_stack

        await client.close()

        assert not client.is_connected()
        old_exit_stack.aclose.assert_not_called()


class TestMCPClientListTools:
    """Test MCPClient list_tools."""

    async def test_list_tools_success(self):
        """Test successful tool listing."""
        client = MCPClient(url="http://localhost:8001/mcp")
        client._connected = True

        mock_tool1 = types.Tool(name="tool1", description="Tool 1", inputSchema={})
        mock_tool2 = types.Tool(name="tool2", description="Tool 2", inputSchema={})

        first = types.ListToolsResult(tools=[mock_tool1], nextCursor="next")
        last = types.ListToolsResult(tools=[mock_tool2])

        mock_streams, mock_session = mock_mcp_session()
        mock_session.list_tools = AsyncMock(side_effect=[first, last])

        with (
            patch(
                "preloop.services.mcp_client_pool.streamable_http_client",
                return_value=mock_streams,
            ),
            patch(
                "preloop.services.mcp_client_pool.ClientSession",
                return_value=mock_session,
            ),
        ):
            tools = await client.list_tools()

        assert len(tools) == 2
        assert tools[0].name == "tool1"
        assert tools[1].name == "tool2"

    async def test_list_tools_not_connected(self):
        """Test that list_tools raises error when not connected."""
        client = MCPClient(url="http://localhost:8001/mcp")

        with pytest.raises(RuntimeError, match="not connected"):
            await client.list_tools()

    async def test_list_tools_unwraps_exception_group_to_leaf(self):
        """list_tools must surface the meaningful leaf cause of a TaskGroup
        ExceptionGroup, not the opaque "unhandled errors in a TaskGroup"
        wrapper (regression: prod admin alerts for unreachable servers)."""
        client = MCPClient(url="http://localhost:8001/mcp")
        client._connected = True

        leaf = ConnectionRefusedError("All connection attempts failed")
        nested = ExceptionGroup(
            "unhandled errors in a TaskGroup",
            [ExceptionGroup("inner", [leaf])],
        )

        mock_streams, mock_session = mock_mcp_session()
        mock_session.list_tools = AsyncMock(side_effect=nested)

        with (
            patch(
                "preloop.services.mcp_client_pool.streamable_http_client",
                return_value=mock_streams,
            ),
            patch(
                "preloop.services.mcp_client_pool.ClientSession",
                return_value=mock_session,
            ),
        ):
            with pytest.raises(
                ConnectionRefusedError, match="All connection attempts failed"
            ):
                await client.list_tools()

    async def test_list_tools_error(self):
        """Test error handling in list_tools."""
        client = MCPClient(url="http://localhost:8001/mcp")
        client._connected = True

        mock_streams, mock_session = mock_mcp_session()
        mock_session.list_tools = AsyncMock(side_effect=Exception("List error"))

        with (
            patch(
                "preloop.services.mcp_client_pool.streamable_http_client",
                return_value=mock_streams,
            ),
            patch(
                "preloop.services.mcp_client_pool.ClientSession",
                return_value=mock_session,
            ),
        ):
            with pytest.raises(Exception, match="List error"):
                await client.list_tools()


class TestMCPClientCallTool:
    """Test MCPClient call_tool."""

    async def test_call_tool_success_text_content(self):
        """Test successful tool call with text content."""
        client = MCPClient(url="http://localhost:8001/mcp")
        client._connected = True
        client._session = MagicMock()

        # Mock the result from session.call_tool
        mock_result = MagicMock()
        mock_text_item = MagicMock()
        mock_text_item.text = "Result text"
        mock_result.content = [mock_text_item]

        # Mock streamable_http_client context manager
        mock_read_stream = MagicMock()
        mock_write_stream = MagicMock()
        mock_streams = AsyncMock()
        mock_streams.__aenter__ = AsyncMock(
            return_value=(mock_read_stream, mock_write_stream)
        )
        mock_streams.__aexit__ = AsyncMock(return_value=None)

        # Mock ClientSession
        mock_session = AsyncMock()
        mock_session.__aenter__ = AsyncMock(return_value=mock_session)
        mock_session.__aexit__ = AsyncMock(return_value=None)
        mock_session.initialize = AsyncMock()
        mock_session.call_tool = AsyncMock(return_value=mock_result)

        with (
            patch(
                "preloop.services.mcp_client_pool.streamable_http_client",
                return_value=mock_streams,
            ),
            patch(
                "preloop.services.mcp_client_pool.ClientSession",
                return_value=mock_session,
            ),
        ):
            result = await client.call_tool("test_tool", {"arg": "value"})

        assert len(result) == 1
        assert isinstance(result[0], types.TextContent)
        assert result[0].text == "Result text"

    async def test_call_tool_unwraps_exception_group_to_leaf(self):
        """A TaskGroup ExceptionGroup must surface its meaningful leaf cause.

        Regression: an upstream outage (e.g. 502 → ``Session terminated``) is
        raised by the MCP SDK wrapped in one/more ``ExceptionGroup`` layers.
        call_tool must raise the leaf (actionable) rather than the opaque
        "unhandled errors in a TaskGroup" wrapper.
        """
        from preloop.services.mcp_client_pool import (
            _unwrap_exception_group,
            MCPToolOutcomeUnknownError,
        )

        leaf = RuntimeError("Session terminated")
        nested = ExceptionGroup(
            "unhandled errors in a TaskGroup",
            [ExceptionGroup("inner", [leaf])],
        )
        assert _unwrap_exception_group(nested) is leaf

        client = MCPClient(url="http://localhost:8001/mcp")
        client._connected = True

        mock_streams = AsyncMock()
        mock_streams.__aenter__ = AsyncMock(return_value=(MagicMock(), MagicMock()))
        mock_streams.__aexit__ = AsyncMock(return_value=None)
        mock_session = AsyncMock()
        mock_session.__aenter__ = AsyncMock(return_value=mock_session)
        mock_session.__aexit__ = AsyncMock(return_value=None)
        mock_session.initialize = AsyncMock()
        mock_session.call_tool = AsyncMock(side_effect=nested)

        with (
            patch(
                "preloop.services.mcp_client_pool.streamable_http_client",
                return_value=mock_streams,
            ),
            patch(
                "preloop.services.mcp_client_pool.ClientSession",
                return_value=mock_session,
            ),
        ):
            with pytest.raises(MCPToolOutcomeUnknownError, match="outcome is unknown"):
                await client.call_tool("pay", {"amount": 500})

    async def test_call_tool_success_image_content(self):
        """Test successful tool call with image content."""
        client = MCPClient(url="http://localhost:8001/mcp")
        client._connected = True
        client._session = MagicMock()

        # Mock the result from session.call_tool
        mock_result = MagicMock()
        # Create mock with spec to control hasattr
        mock_image_item = MagicMock(spec=["data", "mimeType"])
        mock_image_item.data = b"image_data"
        mock_image_item.mime_type = "image/png"
        mock_result.content = [mock_image_item]

        # Mock streamable_http_client context manager
        mock_read_stream = MagicMock()
        mock_write_stream = MagicMock()
        mock_streams = AsyncMock()
        mock_streams.__aenter__ = AsyncMock(
            return_value=(mock_read_stream, mock_write_stream)
        )
        mock_streams.__aexit__ = AsyncMock(return_value=None)

        # Mock ClientSession
        mock_session = AsyncMock()
        mock_session.__aenter__ = AsyncMock(return_value=mock_session)
        mock_session.__aexit__ = AsyncMock(return_value=None)
        mock_session.initialize = AsyncMock()
        mock_session.call_tool = AsyncMock(return_value=mock_result)

        with (
            patch(
                "preloop.services.mcp_client_pool.streamable_http_client",
                return_value=mock_streams,
            ),
            patch(
                "preloop.services.mcp_client_pool.ClientSession",
                return_value=mock_session,
            ),
        ):
            result = await client.call_tool("test_tool", {})

        assert len(result) == 1
        assert isinstance(result[0], types.ImageContent)
        # types.ImageContent converts bytes to string
        assert result[0].data in [b"image_data", "image_data"]

    async def test_call_tool_success_multiple_content_types(self):
        """Test successful tool call with multiple content types."""
        client = MCPClient(url="http://localhost:8001/mcp")
        client._connected = True
        client._session = MagicMock()

        # Mock the result from session.call_tool
        mock_result = MagicMock()
        # Mix of text and image content
        mock_text_item = MagicMock()
        mock_text_item.text = "Text result"
        mock_image_item = MagicMock(spec=["data", "mimeType"])
        mock_image_item.data = b"image_data"
        mock_image_item.mime_type = "image/png"
        mock_result.content = [mock_text_item, mock_image_item]

        # Mock streamable_http_client context manager
        mock_read_stream = MagicMock()
        mock_write_stream = MagicMock()
        mock_streams = AsyncMock()
        mock_streams.__aenter__ = AsyncMock(
            return_value=(mock_read_stream, mock_write_stream)
        )
        mock_streams.__aexit__ = AsyncMock(return_value=None)

        # Mock ClientSession
        mock_session = AsyncMock()
        mock_session.__aenter__ = AsyncMock(return_value=mock_session)
        mock_session.__aexit__ = AsyncMock(return_value=None)
        mock_session.initialize = AsyncMock()
        mock_session.call_tool = AsyncMock(return_value=mock_result)

        with (
            patch(
                "preloop.services.mcp_client_pool.streamable_http_client",
                return_value=mock_streams,
            ),
            patch(
                "preloop.services.mcp_client_pool.ClientSession",
                return_value=mock_session,
            ),
        ):
            result = await client.call_tool("test_tool", {})

        assert len(result) == 2
        assert isinstance(result[0], types.TextContent)
        assert isinstance(result[1], types.ImageContent)

    async def test_call_tool_not_connected(self):
        """Test that call_tool raises error when not connected."""
        client = MCPClient(url="http://localhost:8001/mcp")

        with pytest.raises(RuntimeError, match="not connected"):
            await client.call_tool("test_tool", {})

    async def test_call_tool_cleanup_properly_ordered(self):
        """Test that AsyncExitStack ensures proper cleanup ordering."""
        client = MCPClient(url="http://localhost:8001/mcp")
        client._connected = True
        client._session = MagicMock()

        # Track cleanup order
        cleanup_order = []

        # Mock the result from session.call_tool
        mock_result = MagicMock()
        mock_text_item = MagicMock()
        mock_text_item.text = "Result"
        mock_result.content = [mock_text_item]

        # Mock streamable_http_client context manager
        mock_read_stream = MagicMock()
        mock_write_stream = MagicMock()
        mock_streams = AsyncMock()
        mock_streams.__aenter__ = AsyncMock(
            return_value=(mock_read_stream, mock_write_stream)
        )

        async def streams_cleanup(*args):
            cleanup_order.append("streams")
            return None

        mock_streams.__aexit__ = AsyncMock(side_effect=streams_cleanup)

        # Mock ClientSession
        mock_session = AsyncMock()
        mock_session.__aenter__ = AsyncMock(return_value=mock_session)

        async def session_cleanup(*args):
            cleanup_order.append("session")
            return None

        mock_session.__aexit__ = AsyncMock(side_effect=session_cleanup)
        mock_session.initialize = AsyncMock()
        mock_session.call_tool = AsyncMock(return_value=mock_result)

        with (
            patch(
                "preloop.services.mcp_client_pool.streamable_http_client",
                return_value=mock_streams,
            ),
            patch(
                "preloop.services.mcp_client_pool.ClientSession",
                return_value=mock_session,
            ),
        ):
            result = await client.call_tool("test_tool", {})

        assert len(result) == 1
        # AsyncExitStack ensures LIFO cleanup: session exits before streams
        assert cleanup_order == ["session", "streams"]


class TestMCPClientPoolInit:
    """Test MCPClientPool initialization."""

    def test_init_creates_empty_pool(self):
        """Test initialization creates empty pool."""
        pool = MCPClientPool()

        assert pool._clients == {}
        assert pool._locks == {}
        assert pool._global_lock is not None


class TestMCPClientPoolGetLock:
    """Test MCPClientPool _get_lock."""

    def test_get_lock_creates_new_lock(self):
        """Test that _get_lock creates lock for new server."""
        pool = MCPClientPool()

        lock1 = pool._get_lock("server1")

        assert lock1 is not None
        assert "server1" in pool._locks

    def test_get_lock_returns_existing_lock(self):
        """Test that _get_lock returns existing lock."""
        pool = MCPClientPool()

        lock1 = pool._get_lock("server1")
        lock2 = pool._get_lock("server1")

        assert lock1 is lock2


class TestMCPClientPoolGetClient:
    """Test MCPClientPool get_client."""

    async def test_get_client_creates_new_client(self):
        """Test creating new client."""
        pool = MCPClientPool()

        mock_client = AsyncMock()
        mock_client.is_connected = MagicMock(return_value=True)
        mock_client.connect = AsyncMock()

        with patch(
            "preloop.services.mcp_client_pool.MCPClient", return_value=mock_client
        ):
            client = await pool.get_client(
                server_id="server1",
                url="http://localhost:8001/mcp",
            )

        assert client == mock_client
        assert "server1" in pool._clients
        mock_client.connect.assert_called_once()

    async def test_get_client_returns_existing_connected_client(self):
        """Test returning existing connected client."""
        pool = MCPClientPool()

        mock_client = AsyncMock()
        mock_client.is_connected = MagicMock(return_value=True)
        mock_client.config_fingerprint = mcp_client_config_fingerprint(
            "http://localhost:8001/mcp"
        )
        pool._clients["server1"] = mock_client

        client = await pool.get_client(
            server_id="server1",
            url="http://localhost:8001/mcp",
        )

        assert client == mock_client

    async def test_get_client_recreates_disconnected_client(self):
        """Test recreating disconnected client."""
        pool = MCPClientPool()

        old_client = AsyncMock()
        old_client.is_connected = MagicMock(return_value=False)
        old_client.close = AsyncMock()
        pool._clients["server1"] = old_client

        new_client = AsyncMock()
        new_client.is_connected = MagicMock(return_value=True)
        new_client.connect = AsyncMock()

        with patch(
            "preloop.services.mcp_client_pool.MCPClient", return_value=new_client
        ):
            client = await pool.get_client(
                server_id="server1",
                url="http://localhost:8001/mcp",
            )

        assert client == new_client
        old_client.close.assert_called_once()

    async def test_get_client_with_auth_config(self):
        """Test creating client with authentication."""
        pool = MCPClientPool()

        mock_client_instance = AsyncMock()
        mock_client_instance.is_connected = MagicMock(return_value=True)
        mock_client_instance.connect = AsyncMock()

        with patch("preloop.services.mcp_client_pool.MCPClient") as mock_client_class:
            mock_client_class.return_value = mock_client_instance

            await pool.get_client(
                server_id="server1",
                url="http://localhost:8001/mcp",
                auth_type="bearer",
                auth_config={"token": "test-token"},
            )

            mock_client_class.assert_called_once_with(
                url="http://localhost:8001/mcp",
                auth_type="bearer",
                auth_config={"token": "test-token"},
                transport="http-streaming",
            )


class TestMCPClientPoolCloseClient:
    """Test MCPClientPool close_client."""

    async def test_close_client_removes_client(self):
        """Test closing and removing client."""
        pool = MCPClientPool()

        mock_client = AsyncMock()
        mock_client.close = AsyncMock()
        pool._clients["server1"] = mock_client

        await pool.close_client("server1")

        assert "server1" not in pool._clients
        mock_client.close.assert_called_once()

    async def test_close_client_nonexistent_server(self):
        """Test closing nonexistent client."""
        pool = MCPClientPool()

        # Should not raise
        await pool.close_client("nonexistent")


class TestMCPClientPoolCloseAll:
    """Test MCPClientPool close_all."""

    async def test_close_all_closes_all_clients(self):
        """Test closing all clients."""
        pool = MCPClientPool()

        mock_client1 = AsyncMock()
        mock_client1.close = AsyncMock()
        mock_client2 = AsyncMock()
        mock_client2.close = AsyncMock()

        pool._clients["server1"] = mock_client1
        pool._clients["server2"] = mock_client2

        await pool.close_all()

        assert len(pool._clients) == 0
        mock_client1.close.assert_called_once()
        mock_client2.close.assert_called_once()


class TestMCPClientPoolGetActiveServers:
    """Test MCPClientPool get_active_servers."""

    def test_get_active_servers_returns_connected(self):
        """Test returning only connected servers."""
        pool = MCPClientPool()

        mock_client1 = MagicMock()
        mock_client1.is_connected = MagicMock(return_value=True)
        mock_client2 = MagicMock()
        mock_client2.is_connected = MagicMock(return_value=False)
        mock_client3 = MagicMock()
        mock_client3.is_connected = MagicMock(return_value=True)

        pool._clients["server1"] = mock_client1
        pool._clients["server2"] = mock_client2
        pool._clients["server3"] = mock_client3

        active = pool.get_active_servers()

        assert "server1" in active
        assert "server2" not in active
        assert "server3" in active

    def test_get_active_servers_empty_pool(self):
        """Test with empty pool."""
        pool = MCPClientPool()

        active = pool.get_active_servers()

        assert active == []


class TestGetMCPClientPool:
    """Test get_mcp_client_pool function."""

    def test_get_mcp_client_pool_creates_singleton(self, monkeypatch):
        """Test that get_mcp_client_pool creates singleton."""
        # Reset global
        monkeypatch.setattr("preloop.services.mcp_client_pool._client_pool", None)

        pool1 = get_mcp_client_pool()
        pool2 = get_mcp_client_pool()

        assert pool1 is pool2
        assert isinstance(pool1, MCPClientPool)


class TestIsMcpUnavailableError:
    """Transport-failure classification for friendly agent retries."""

    def test_typed_connection_and_timeout_errors(self):
        from preloop.services.mcp_client_pool import is_mcp_unavailable_error

        assert is_mcp_unavailable_error(ConnectionError("boom"))
        assert is_mcp_unavailable_error(TimeoutError("boom"))

    def test_transport_message_markers(self):
        from preloop.services.mcp_client_pool import is_mcp_unavailable_error

        assert is_mcp_unavailable_error(RuntimeError("Session terminated"))
        assert is_mcp_unavailable_error(RuntimeError("Connection refused"))
        assert is_mcp_unavailable_error(RuntimeError("All connection attempts failed"))

    def test_tool_level_messages_are_not_false_positives(self):
        from preloop.services.mcp_client_pool import is_mcp_unavailable_error

        # Bare "connection" / "unavailable" used to match; tool errors that
        # merely mention those words must stay classified as tool failures.
        assert not is_mcp_unavailable_error(
            RuntimeError("Database connection pool exhausted for query")
        )
        assert not is_mcp_unavailable_error(
            RuntimeError("Feature unavailable for this plan")
        )
        assert not is_mcp_unavailable_error(RuntimeError("invalid amount: 502"))


class TestPoolRebuildsOnConfigChange:
    """A changed server row must reach the upstream on the next call (#1365)."""

    @pytest.fixture(autouse=True)
    def offline_connect(self):
        async def connect(self):
            self._connected = True

        async def close(self):
            self._connected = False

        with (
            patch.object(MCPClient, "connect", connect),
            patch.object(MCPClient, "close", close),
        ):
            yield

    async def test_same_config_reuses_client(self):
        pool = MCPClientPool()
        first = await pool.get_client(
            "s1", "http://up/mcp", "bearer", {"token": "TOKEN-A"}
        )
        again = await pool.get_client(
            "s1", "http://up/mcp", "bearer", {"token": "TOKEN-A"}
        )
        assert again is first

    async def test_token_change_rebuilds_client(self):
        pool = MCPClientPool()
        first = await pool.get_client(
            "s1", "http://up/mcp", "bearer", {"token": "TOKEN-A"}
        )
        second = await pool.get_client(
            "s1", "http://up/mcp", "bearer", {"token": "TOKEN-B"}
        )
        assert second is not first
        assert first.is_connected() is False
        headers, auth = second._build_auth()
        assert headers["Authorization"] == "Bearer TOKEN-B"
        assert auth.token == "TOKEN-B"
        assert pool._clients["s1"] is second

    async def test_url_change_rebuilds_client(self):
        pool = MCPClientPool()
        first = await pool.get_client("s1", "http://old/mcp")
        second = await pool.get_client("s1", "http://new/mcp")
        assert second is not first
        assert second.url == "http://new/mcp"

    async def test_auth_type_and_transport_changes_rebuild(self):
        pool = MCPClientPool()
        first = await pool.get_client("s1", "http://up/mcp", "none", {})
        second = await pool.get_client(
            "s1", "http://up/mcp", "api_key", {"api_key": "k"}
        )
        third = await pool.get_client(
            "s1", "http://up/mcp", "api_key", {"api_key": "k"}, transport="sse"
        )
        assert len({id(first), id(second), id(third)}) == 3

    async def test_close_client_evicts(self):
        pool = MCPClientPool()
        await pool.get_client("s1", "http://up/mcp")
        await pool.close_client("s1")
        assert "s1" not in pool._clients


@pytest.mark.asyncio
async def test_mutating_dispatch_timeout_has_unknown_outcome_and_no_replay(caplog):
    from contextlib import asynccontextmanager
    from preloop.services.mcp_client_pool import MCPToolOutcomeUnknownError
    import httpx

    session = AsyncMock()
    session.call_tool.side_effect = httpx.ReadTimeout("synthetic-secret-provider-error")

    @asynccontextmanager
    async def context(**kwargs):
        yield session, MagicMock()

    client = MCPClient("https://resource.example.com/mcp")
    client._connected = True
    with patch.object(client, "_raw_session_context", context):
        with pytest.raises(
            MCPToolOutcomeUnknownError, match="may have executed"
        ) as error:
            await client.call_tool("mutate", {"value": "synthetic"})
    session.call_tool.assert_awaited_once()
    assert "synthetic-secret-provider-error" not in str(error.value) + caplog.text


@pytest.mark.asyncio
async def test_pooled_handle_reads_current_credentials_before_every_session():
    from contextlib import asynccontextmanager
    from types import SimpleNamespace
    from uuid import uuid4
    from preloop.models.crud.upstream_mcp_oauth import OAuthContextError

    seen = []
    session = AsyncMock()
    session.list_tools.return_value.tools = []
    session.list_tools.return_value.next_cursor = None
    client = MCPClient("https://resource.example.com/mcp", auth_type="oauth")
    client.oauth_server_id = uuid4()

    @asynccontextmanager
    async def context(**kwargs):
        seen.append(client._build_auth()[0]["Authorization"])
        yield session, MagicMock()

    def snapshot(version):
        return SimpleNamespace(
            url=client.url,
            transport="http-streaming",
            version=version,
            config={"access_token": f"synthetic-{version}"},
        )

    with (
        patch("preloop.services.upstream_mcp_oauth.UpstreamMCPOAuthService") as service,
        patch.object(client, "_raw_session_context", context),
    ):
        service.return_value.credentials = AsyncMock(
            side_effect=[snapshot(1), snapshot(2), OAuthContextError("Reconnect")]
        )
        await client.connect()
        await client.list_tools()
        with pytest.raises(PermissionError, match="Reconnect"):
            await client.list_tools()
    assert seen == ["Bearer synthetic-1", "Bearer synthetic-2"]


@pytest.mark.asyncio
async def test_explicit_setup_auth_rejection_recovers_once_before_dispatch():
    from contextlib import asynccontextmanager
    from types import SimpleNamespace
    from uuid import uuid4
    import httpx

    client = MCPClient("https://resource.example.com/mcp", auth_type="oauth")
    client.oauth_server_id = uuid4()
    client._connected = True
    session = AsyncMock()
    session.call_tool.return_value.content = []
    attempts = []

    @asynccontextmanager
    async def context(**kwargs):
        attempts.append(1)
        if len(attempts) == 1:
            response = httpx.Response(401, request=httpx.Request("POST", client.url))
            raise httpx.HTTPStatusError(
                "synthetic", request=response.request, response=response
            )
        yield session, MagicMock()

    snapshot = SimpleNamespace(
        url=client.url,
        transport="http-streaming",
        version=1,
        config={"access_token": "synthetic"},
    )
    with (
        patch("preloop.services.upstream_mcp_oauth.UpstreamMCPOAuthService") as service,
        patch.object(client, "_raw_session_context", context),
    ):
        service.return_value.credentials = AsyncMock(return_value=snapshot)
        await client.call_tool("mutate", {})
        assert service.return_value.credentials.await_count == 2
        assert service.return_value.credentials.await_args.kwargs["force_version"] == 1
    assert len(attempts) == 2
    session.call_tool.assert_awaited_once()


@pytest.mark.asyncio
async def test_real_sdk_transport_never_replays_a_mutation_after_lost_response():
    """Exercise the MCP SDK itself against a synthetic HTTP provider, not a session mock."""
    import json
    import httpx2 as httpx
    from preloop.services.mcp_client_pool import MCPToolOutcomeUnknownError

    mutations = []

    def provider(request: httpx.Request) -> httpx.Response:
        if request.method != "POST":
            return httpx.Response(405)
        message = json.loads(request.content)
        if message["method"] == "server/discover":
            # A legacy provider rejects the modern probe with a plain HTTP 400.
            return httpx.Response(400, text="unsupported")
        if message["method"] == "initialize":
            return httpx.Response(
                200,
                json={
                    "jsonrpc": "2.0",
                    "id": message["id"],
                    "result": {
                        "protocolVersion": "2025-03-26",
                        "capabilities": {"tools": {}},
                        "serverInfo": {"name": "Synthetic provider", "version": "1"},
                    },
                },
            )
        if message["method"].startswith("notifications/"):
            return httpx.Response(202)
        if message["method"] == "tools/list":
            return httpx.Response(
                200,
                json={
                    "jsonrpc": "2.0",
                    "id": message["id"],
                    "result": {
                        "tools": [{"name": "mutate", "inputSchema": {"type": "object"}}]
                    },
                },
            )
        if message["method"] == "tools/call":
            mutations.append(message["params"])
            # The mutation happened; only its response was lost.
            raise httpx.ReadTimeout("Synthetic lost response", request=request)
        return httpx.Response(400)

    def factory(*, response_policy, **kwargs):
        return httpx.AsyncClient(
            transport=httpx.MockTransport(provider),
            event_hooks={"response": [response_policy.on_response]},
            **kwargs,
        )

    client = MCPClient(
        "https://resource.example.com/mcp",
        auth_type="bearer",
        auth_config={"token": "synthetic-token"},
    )
    with patch(
        "preloop.services.mcp_client_pool.create_streamable_mcp_http_client", factory
    ):
        await client.connect()
        with pytest.raises(MCPToolOutcomeUnknownError, match="may have executed"):
            await client.call_tool("mutate", {"value": "synthetic"})
    assert mutations == [{"name": "mutate", "arguments": {"value": "synthetic"}}]


@pytest.mark.parametrize("operation", ["connect", "list_tools", "call_tool"])
@pytest.mark.parametrize(
    "failure",
    ["stream", "protocol", "denied", "rpc_closed", "unavailable", "connect_error"],
)
async def test_oauth_inventory_classification(
    operation: str, failure: str, caplog: pytest.LogCaptureFixture
) -> None:
    """A broken listing must never authorize a call or expose upstream details."""
    import anyio
    import httpx2 as httpx
    from mcp import MCPError
    from preloop.services.mcp_client_pool import (
        MCPAuthenticationError,
        describe_mcp_connection_error,
        is_mcp_unavailable_error,
    )

    private = "private-provider-detail"
    request = httpx.Request("POST", f"https://example.com/{private}")
    errors = {
        "connect_error": httpx.ConnectError(private, request=request),
        "stream": anyio.BrokenResourceError(private),
        "rpc_closed": MCPError(types.CONNECTION_CLOSED, private),
        "unavailable": httpx.HTTPStatusError(
            private, request=request, response=httpx.Response(503, request=request)
        ),
        "protocol": MCPError(types.INVALID_PARAMS, private),
        "denied": httpx.HTTPStatusError(
            private, request=request, response=httpx.Response(403, request=request)
        ),
    }
    client = MCPClient("https://example.com/mcp", auth_type="oauth")
    client._connected = operation != "connect"
    streams, session = mock_mcp_session()
    session.protocol_version = "2026-07-28"
    session.server_capabilities.tools = types.ToolsCapability()
    failing = session.discover if operation == "connect" else session.list_tools
    failing.side_effect = ExceptionGroup("failed operation", [errors[failure]])
    expected = {
        "connect_error": ConnectionError,
        "stream": ConnectionError,
        "rpc_closed": ConnectionError,
        "unavailable": ConnectionError,
        "protocol": RuntimeError,
        "denied": MCPAuthenticationError,
    }
    with (
        patch(
            "preloop.services.mcp_client_pool.streamable_http_client",
            return_value=streams,
        ),
        patch("preloop.services.mcp_client_pool.ClientSession", return_value=session),
        pytest.raises(expected[failure]) as caught,
    ):
        if operation == "call_tool":
            await client.call_tool("echo", {}, read_only=True)
        elif operation == "list_tools":
            await client.list_tools()
        else:
            await client.connect()
    failing.assert_awaited_once()
    session.call_tool.assert_not_awaited()
    diagnostic = describe_mcp_connection_error(caught.value)
    assert private not in diagnostic + str(caught.value) + caplog.text
    assert is_mcp_unavailable_error(caught.value) is (
        expected[failure] is ConnectionError
    )
    if failure == "connect_error" and operation == "list_tools":
        assert "Could not connect" in diagnostic
        assert any(
            record.levelname == "WARNING" and "ConnectError" in record.message
            for record in caplog.records
        )
        assert not any(record.levelname == "ERROR" for record in caplog.records)
    if failure == "protocol":
        assert f"JSON-RPC {types.INVALID_PARAMS}" in diagnostic
        if operation == "list_tools":
            assert f"rpc_code={types.INVALID_PARAMS}" in caplog.text
    elif failure == "rpc_closed":
        assert "connection interrupted" in diagnostic
    elif failure == "unavailable":
        assert "HTTP 503" in diagnostic
    elif failure == "denied":
        assert "HTTP 403" in diagnostic


async def test_oauth_grant_denial_preserves_only_fixed_guidance() -> None:
    """Introspection may return sensitive details. Only show our own guidance."""
    from types import SimpleNamespace
    from uuid import uuid4

    from preloop.services.mcp_client_pool import describe_mcp_connection_error

    client = MCPClient("https://example.com/mcp", auth_type="oauth")
    client.oauth_server_id = uuid4()
    client._connected = True
    snapshot = SimpleNamespace(
        url=client.url,
        transport=client.transport,
        version=1,
        config={
            "access_token": "private-token",
            "introspection": {
                "endpoint": "https://example.com/introspect",
                "client_id": "test-client",
                "client_secret": "private-secret",
            },
        },
    )
    with (
        patch("preloop.services.upstream_mcp_oauth.UpstreamMCPOAuthService") as service,
        patch(
            "preloop.services.grant_introspection.grant_introspector.evaluate",
            new_callable=AsyncMock,
        ) as evaluate,
        patch.object(client, "_raw_session_context") as session,
    ):
        service.return_value.credentials = AsyncMock(
            side_effect=[snapshot, PermissionError("private-path")]
        )
        evaluate.return_value = SimpleNamespace(deny_reason="private-reason")
        with pytest.raises(PermissionError) as denied:
            await client.list_tools()
        message = describe_mcp_connection_error(denied.value)
        assert "Reconnect the account" in message
        assert "private" not in message + str(denied.value)
        with pytest.raises(PermissionError) as other:
            await client.list_tools()
        assert "private" not in str(other.value) + describe_mcp_connection_error(
            other.value
        )
        session.assert_not_called()
