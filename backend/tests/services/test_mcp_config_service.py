"""Tests for MCP config service."""

import json
import logging

import pytest
from unittest.mock import patch

from preloop.services.mcp_config_service import MCPConfigService


class TestGenerateMCPConfig:
    """Test generate_mcp_config method."""

    def test_generate_mcp_config_with_preloop_mcp(self):
        """Test generating config with preloop-mcp server."""
        config = MCPConfigService.generate_mcp_config(
            allowed_mcp_servers=["preloop-mcp"],
            allowed_mcp_tools=[
                {"server_name": "preloop-mcp", "tool_name": "get_issue"},
                {"server_name": "preloop-mcp", "tool_name": "search_issues"},
            ],
            preloop_url="https://app.test.com",
            account_api_token="test_token_123",
        )

        assert "mcpServers" in config
        assert "preloop-mcp" in config["mcpServers"]

        server_config = config["mcpServers"]["preloop-mcp"]
        assert server_config["url"] == "https://app.test.com/mcp/v1"
        assert server_config["transport"] == "http-streaming"
        assert "headers" in server_config
        assert "Authorization" in server_config["headers"]
        assert server_config["headers"]["Authorization"] == "Bearer test_token_123"

        # Check allowed tools
        assert "allowed_tools" in config
        assert "preloop-mcp" in config["allowed_tools"]
        assert "get_issue" in config["allowed_tools"]["preloop-mcp"]
        assert "search_issues" in config["allowed_tools"]["preloop-mcp"]

    def test_config_diagnostics_exclude_credentials(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        """Runtime credentials stay in the returned configuration only."""
        marker = "synthetic-config-credential"
        with caplog.at_level(
            logging.DEBUG, logger="preloop.services.mcp_config_service"
        ):
            config = MCPConfigService.generate_mcp_config(
                allowed_mcp_servers=["preloop-mcp"],
                allowed_mcp_tools=[{"name": "get_issue"}],
                preloop_url="https://example.com",
                account_api_token=marker,
            )

        assert (
            config["mcpServers"]["preloop-mcp"]["headers"]["Authorization"]
            == f"Bearer {marker}"
        )
        assert marker not in caplog.text
        assert "Generated MCP config: 1 servers, 1 allowed tools" in caplog.text

    def test_generate_mcp_config_without_token(self):
        """Test generating config without API token."""
        config = MCPConfigService.generate_mcp_config(
            allowed_mcp_servers=["preloop-mcp"],
            allowed_mcp_tools=[],
            preloop_url="https://app.test.com",
        )

        server_config = config["mcpServers"]["preloop-mcp"]
        assert "headers" not in server_config

    @patch("preloop.services.mcp_config_service.os.getenv")
    def test_generate_mcp_config_default_url(self, mock_getenv):
        """Test generating config with default URL from environment."""
        mock_getenv.return_value = "http://localhost:8000"

        MCPConfigService.generate_mcp_config(
            allowed_mcp_servers=["preloop-mcp"],
            allowed_mcp_tools=[],
        )

        mock_getenv.assert_called_with(
            "PRELOOP_URL", "http://host.docker.internal:8000"
        )

    def test_generate_mcp_config_unknown_server_excluded(self):
        """Test that unknown MCP server is excluded from config."""
        config = MCPConfigService.generate_mcp_config(
            allowed_mcp_servers=["unknown-server"],
            allowed_mcp_tools=[],
            preloop_url="https://app.test.com",
        )

        # Unknown server should not be in config
        assert "unknown-server" not in config["mcpServers"]
        # Config should still be valid
        assert "mcpServers" in config
        assert "allowed_tools" in config

    def test_generate_mcp_config_empty_servers(self):
        """Test generating config with no servers."""
        config = MCPConfigService.generate_mcp_config(
            allowed_mcp_servers=[],
            allowed_mcp_tools=[],
            preloop_url="https://app.test.com",
        )

        assert config["mcpServers"] == {}
        assert config["allowed_tools"] == {}

    def test_generate_mcp_config_multiple_tools_same_server(self):
        """Test generating config with multiple tools for same server."""
        config = MCPConfigService.generate_mcp_config(
            allowed_mcp_servers=["preloop-mcp"],
            allowed_mcp_tools=[
                {"server_name": "preloop-mcp", "tool_name": "tool1"},
                {"server_name": "preloop-mcp", "tool_name": "tool2"},
                {"server_name": "preloop-mcp", "tool_name": "tool3"},
            ],
            preloop_url="https://app.test.com",
        )

        tools = config["allowed_tools"]["preloop-mcp"]
        assert len(tools) == 3
        assert "tool1" in tools
        assert "tool2" in tools
        assert "tool3" in tools

    def test_generate_mcp_config_tool_without_server_name(self):
        """Tools without server_name default to the Preloop builtin server."""
        config = MCPConfigService.generate_mcp_config(
            allowed_mcp_servers=["preloop-mcp"],
            allowed_mcp_tools=[
                {"tool_name": "tool1"},  # Missing server_name
                {"server_name": "preloop-mcp", "tool_name": "tool2"},
            ],
            preloop_url="https://app.test.com",
        )

        tools = config["allowed_tools"]["preloop-mcp"]
        assert tools == ["tool1", "tool2"]

    def test_generate_mcp_config_legacy_name_only_shape(self):
        """Presets 001/002/007 use ``- name: tool``; it must keep working."""
        config = MCPConfigService.generate_mcp_config(
            allowed_mcp_servers=["preloop-mcp"],
            allowed_mcp_tools=[
                {"name": "search_issues"},
                {"name": "get_issue"},
                "add_comment",  # bare string is also accepted
            ],
            preloop_url="https://app.test.com",
        )

        tools = config["allowed_tools"]["preloop-mcp"]
        assert tools == ["search_issues", "get_issue", "add_comment"]

    def test_generate_mcp_config_unknown_repo_audit_is_skipped(self):
        """repo-audit is not a second MCP product; unknown servers are skipped."""
        config = MCPConfigService.generate_mcp_config(
            allowed_mcp_servers=["repo-audit"],
            allowed_mcp_tools=[],
            preloop_url="https://app.test.com",
        )
        assert "repo-audit" not in config["mcpServers"]
        assert config["mcpServers"] == {}

    def test_generate_mcp_config_tool_without_tool_name(self):
        """Test that tools without tool_name are skipped."""
        config = MCPConfigService.generate_mcp_config(
            allowed_mcp_servers=["preloop-mcp"],
            allowed_mcp_tools=[
                {"server_name": "preloop-mcp"},  # Missing tool_name
                {"server_name": "preloop-mcp", "tool_name": "tool2"},
            ],
            preloop_url="https://app.test.com",
        )

        # Only tool2 should be included
        tools = config["allowed_tools"]["preloop-mcp"]
        assert len(tools) == 1
        assert "tool2" in tools


class TestGenerateMCPEnvironmentVars:
    """Test generate_mcp_environment_vars method."""

    def test_generate_mcp_environment_vars_with_servers_and_tools(self):
        """Test generating environment variables with servers and tools."""
        env = MCPConfigService.generate_mcp_environment_vars(
            allowed_mcp_servers=["preloop-mcp", "other-server"],
            allowed_mcp_tools=[
                {"server_name": "preloop-mcp", "tool_name": "get_issue"},
                {"server_name": "preloop-mcp", "tool_name": "search_issues"},
                {"server_name": "other-server", "tool_name": "other_tool"},
            ],
        )

        # Check MCP_ALLOWED_SERVERS
        assert "MCP_ALLOWED_SERVERS" in env
        assert "preloop-mcp" in env["MCP_ALLOWED_SERVERS"]
        assert "other-server" in env["MCP_ALLOWED_SERVERS"]

        # Check MCP_ALLOWED_TOOLS
        assert "MCP_ALLOWED_TOOLS" in env
        tools_map = json.loads(env["MCP_ALLOWED_TOOLS"])
        assert "preloop-mcp" in tools_map
        assert "get_issue" in tools_map["preloop-mcp"]
        assert "search_issues" in tools_map["preloop-mcp"]
        assert "other-server" in tools_map
        assert "other_tool" in tools_map["other-server"]

        # Check PRELOOP_MCP_URL
        assert "PRELOOP_MCP_URL" in env
        assert "/mcp/v1" in env["PRELOOP_MCP_URL"]

    def test_generate_mcp_environment_vars_empty_servers(self):
        """Test generating environment variables with no servers."""
        env = MCPConfigService.generate_mcp_environment_vars(
            allowed_mcp_servers=[],
            allowed_mcp_tools=[],
        )

        assert "MCP_ALLOWED_SERVERS" not in env
        assert "MCP_ALLOWED_TOOLS" not in env
        assert "PRELOOP_MCP_URL" in env  # Always included

    def test_generate_mcp_environment_vars_tool_without_server(self):
        """Tools without server_name default to the Preloop builtin server."""
        env = MCPConfigService.generate_mcp_environment_vars(
            allowed_mcp_servers=["preloop-mcp"],
            allowed_mcp_tools=[
                {"tool_name": "tool1"},  # Missing server_name
                {"server_name": "preloop-mcp", "tool_name": "tool2"},
            ],
        )

        tools_map = json.loads(env["MCP_ALLOWED_TOOLS"])
        assert tools_map["preloop-mcp"] == ["tool1", "tool2"]

    def test_generate_mcp_environment_vars_legacy_name_only_shape(self):
        """Name-only entries land on preloop-mcp in MCP_ALLOWED_TOOLS."""
        env = MCPConfigService.generate_mcp_environment_vars(
            allowed_mcp_servers=["preloop-mcp"],
            allowed_mcp_tools=[{"name": "request_approval"}],
        )

        tools_map = json.loads(env["MCP_ALLOWED_TOOLS"])
        assert tools_map["preloop-mcp"] == ["request_approval"]

    @patch("preloop.services.mcp_config_service.os.getenv")
    def test_generate_mcp_environment_vars_custom_url(self, mock_getenv):
        """Test generating environment variables with custom URL."""
        mock_getenv.return_value = "https://custom.com"

        env = MCPConfigService.generate_mcp_environment_vars(
            allowed_mcp_servers=["preloop-mcp"],
            allowed_mcp_tools=[],
        )

        assert env["PRELOOP_MCP_URL"] == "https://custom.com/mcp/v1"


class TestValidateToolAccess:
    """Test validate_tool_access method."""

    def test_validate_tool_access_allowed(self):
        """Test validating access to an allowed tool."""
        allowed_tools = [
            {"server_name": "preloop-mcp", "tool_name": "get_issue"},
            {"server_name": "preloop-mcp", "tool_name": "search_issues"},
        ]

        result = MCPConfigService.validate_tool_access(
            server_name="preloop-mcp",
            tool_name="get_issue",
            allowed_mcp_tools=allowed_tools,
        )

        assert result is True

    def test_validate_tool_access_denied(self):
        """Test validating access to a non-allowed tool."""
        allowed_tools = [
            {"server_name": "preloop-mcp", "tool_name": "get_issue"},
        ]

        result = MCPConfigService.validate_tool_access(
            server_name="preloop-mcp",
            tool_name="create_issue",
            allowed_mcp_tools=allowed_tools,
        )

        assert result is False

    def test_validate_tool_access_wrong_server(self):
        """Test validating access with wrong server name."""
        allowed_tools = [
            {"server_name": "preloop-mcp", "tool_name": "get_issue"},
        ]

        result = MCPConfigService.validate_tool_access(
            server_name="other-server",
            tool_name="get_issue",
            allowed_mcp_tools=allowed_tools,
        )

        assert result is False

    def test_validate_tool_access_legacy_name_only_shape(self):
        """Name-only entries validate as preloop-mcp builtins."""
        allowed_tools = [{"name": "get_issue"}, "search_issues"]

        assert (
            MCPConfigService.validate_tool_access(
                "preloop-mcp", "get_issue", allowed_tools
            )
            is True
        )
        assert (
            MCPConfigService.validate_tool_access(
                "preloop-mcp", "search_issues", allowed_tools
            )
            is True
        )
        assert (
            MCPConfigService.validate_tool_access(
                "other-server", "get_issue", allowed_tools
            )
            is False
        )

    def test_validate_tool_access_empty_list(self):
        """Test validating access with empty allowed tools list."""
        result = MCPConfigService.validate_tool_access(
            server_name="preloop-mcp",
            tool_name="get_issue",
            allowed_mcp_tools=[],
        )

        assert result is False

    def test_validate_tool_access_multiple_servers(self):
        """Test validating access with multiple servers configured."""
        allowed_tools = [
            {"server_name": "server1", "tool_name": "tool1"},
            {"server_name": "server2", "tool_name": "tool2"},
            {"server_name": "server1", "tool_name": "tool3"},
        ]

        # Should find tool1 on server1
        assert (
            MCPConfigService.validate_tool_access("server1", "tool1", allowed_tools)
            is True
        )

        # Should find tool2 on server2
        assert (
            MCPConfigService.validate_tool_access("server2", "tool2", allowed_tools)
            is True
        )

        # Should not find tool2 on server1
        assert (
            MCPConfigService.validate_tool_access("server1", "tool2", allowed_tools)
            is False
        )


def test_hosted_self_history_keeps_authority_on_the_server() -> None:
    """Attach the builtins to ordinary clients, preserving restricted isolation."""
    from preloop.services.mcp_config_service import (
        SELF_HISTORY_TOOLS,
        attach_self_history,
    )

    original = [{"name": "get_flow_state"}]
    context = {"allowed_mcp_tools": original, "account_api_token": "example-token"}
    attach_self_history(context)
    attach_self_history(context)
    assert original == [{"name": "get_flow_state"}]
    assert context["allowed_mcp_servers"] == ["preloop-mcp"]
    assert [t["name"] for t in context["allowed_mcp_tools"]] == [
        "get_flow_state",
        *SELF_HISTORY_TOOLS,
    ]
    for isolated in (
        {},
        {
            "account_api_token": "example-token",
            "git_clone_config": {"publication_mode": "read_only"},
        },
    ):
        attach_self_history(isolated)
        assert "allowed_mcp_servers" not in isolated
