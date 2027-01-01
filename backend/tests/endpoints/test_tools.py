"""Tests for tools API endpoints."""

import uuid
from unittest.mock import MagicMock, create_autospec

import pytest
from fastapi import HTTPException, Response, status
from pytest_mock import MockerFixture
from sqlalchemy.orm import Session

from preloop.api.endpoints import tools
from preloop.models import crud, models
from preloop.models.models.account import Account
from preloop.models.models.mcp_server import MCPServer
from preloop.models.models.mcp_tool import MCPTool
from preloop.models.models.tool_configuration import ApprovalWorkflow, ToolConfiguration
from preloop.models.models.user import User
from preloop.models.schemas.tool_configuration import (
    ApprovalWorkflowCreate,
    ApprovalWorkflowResponse,
    ApprovalWorkflowUpdate,
    ToolConfigurationCreate,
    ToolConfigurationResponse,
    ToolConfigurationUpdate,
)
from preloop.tools.native_defs import NATIVE_TOOLS

pytestmark = pytest.mark.asyncio


@pytest.fixture
def mock_user():
    """Autospec ``User`` — the type tools endpoints inject via
    ``get_current_active_user`` (not ``AuthUserResponse``, which lacks
    ``id`` / ``account_id``). Unknown attribute access raises AttributeError.
    """
    user = create_autospec(User, instance=True)
    user.id = uuid.uuid4()
    user.username = "testuser"
    user.email = "test@example.com"
    user.account_id = uuid.uuid4()
    user.is_active = True
    return user


@pytest.fixture
def mock_account(mock_user):
    """Create mock account for testing."""
    account = MagicMock(spec=Account)
    account.id = mock_user.account_id
    account.username = "testuser"
    return account


@pytest.fixture
def mock_db():
    """Create mock database session."""
    return MagicMock()


@pytest.fixture
def unassigned_workflow(
    db_session: Session, test_user: User
) -> models.ApprovalWorkflow:
    """Seed an older human workflow with no explicit recipients."""
    return crud.crud_approval_workflow.create(
        db_session,
        account_id=str(test_user.account_id),
        obj_in=ApprovalWorkflowCreate(
            name="Original workflow", approval_type="slack", channel="#approvals"
        ),
    )


class TestListAllTools:
    """Test list_all_tools endpoint."""

    async def test_list_tools_with_no_configs(
        self, mock_db, mock_user, mock_account, mocker
    ):
        """Test listing tools when no configurations exist."""
        # Mock CRUD operations
        mocker.patch(
            "preloop.api.endpoints.tools.crud_tool_configuration.get_multi_by_account",
            return_value=[],
        )
        mocker.patch(
            "preloop.api.endpoints.tools.crud_mcp_server.get_active_by_account",
            return_value=[],
        )

        result = tools.list_all_tools(
            account=mock_account, current_user=mock_user, db=mock_db
        )

        builtin = [tool for tool in result if tool["source"] == "builtin"]
        native = [tool for tool in result if tool["source"] == "agent"]
        # Builtin defaults plus the native catalogue (no seen extras).
        assert len(builtin) == len(tools.BUILTIN_TOOLS)
        assert len(native) == len(NATIVE_TOOLS)
        assert all(tool["source"] == "builtin" for tool in builtin)
        # Default-disabled tools report is_enabled=False without a config row
        default_disabled = {
            t["name"] for t in tools.BUILTIN_TOOLS if not t.get("default_enabled", True)
        }
        assert default_disabled == {
            "get_connection_note",
            "update_connection_note",
            "search_audit_log",
            "propose_policy_change",
            "simulate_policy",
            "get_policy_proposal",
            "list_policy_proposals",
            "export_policy",
            "estimate_compliance",
            "improve_compliance",
            "permission_prompt",
            "resolve_sbom_upstreams",
            "send_note",
            "run_flow",
            "get_execution",
            "inspect_flows",
            "propose_flow_change",
            "get_flow_change_proposal",
            "list_flow_executions",
            "get_flow_execution_summary",
            "list_flow_change_decisions",
            "search_sessions",
            "list_sessions",
            "deposit_artifact",
            "search_artifacts",
            "get_artifact",
            # Off until an account defines its first reported outcome.
            "report_outcome",
            "get_flow_state",
            "put_flow_state",
            "ci_health_report",
            "search",
        }
        # Issue triage folded back into get_issue/update_issue (#661): no
        # separate default-disabled triage tools remain in the catalogue.
        names = {tool["name"] for tool in tools.BUILTIN_TOOLS}
        assert not names & {"get_issue_triage_context", "apply_issue_triage"}
        for tool in result:
            expected = tool["name"] not in default_disabled
            assert tool["is_enabled"] is expected
            assert isinstance(tool["schema_tokens_estimate"], int)
            assert tool["schema_tokens_estimate"] > 0

    async def test_request_approval_schema_includes_publication_candidates(
        self, mock_db, mock_user, mock_account, mocker
    ):
        mocker.patch(
            "preloop.api.endpoints.tools.crud_tool_configuration.get_multi_by_account",
            return_value=[],
        )
        mocker.patch(
            "preloop.api.endpoints.tools.crud_mcp_server.get_active_by_account",
            return_value=[],
        )
        mocker.patch(
            "preloop.api.endpoints.tools.crud_tool_access_rule.get_multi_by_account",
            return_value=[],
        )
        mocker.patch(
            "preloop.api.endpoints.tools.crud_tracker.get_for_account",
            return_value=[],
        )
        result = tools.list_all_tools(
            account=mock_account, current_user=mock_user, db=mock_db
        )
        request_approval = next(
            tool for tool in result if tool["name"] == "request_approval"
        )
        schema = request_approval["schema"]
        assert "publication_candidates" in schema["properties"]
        assert "publication_candidates" not in schema["required"]
        items = schema["properties"]["publication_candidates"]["items"]
        assert items["required"] == ["repository_url", "branch", "base", "head_sha"]
        assert schema["required"] == ["operation", "context", "reasoning"]

    async def test_default_disabled_tool_enabled_by_config(
        self, mock_db, mock_user, mock_account, mocker
    ):
        """An explicit enable config row overrides default_enabled=False."""
        config = MagicMock(spec=ToolConfiguration)
        config.id = uuid.uuid4()
        config.tool_name = "estimate_compliance"
        config.tool_source = "builtin"
        config.mcp_server_id = None
        config.managed_agent_id = None
        config.is_enabled = True
        config.approval_workflow_id = None
        config.justification_mode = None

        mocker.patch(
            "preloop.api.endpoints.tools.crud_tool_configuration.get_multi_by_account",
            return_value=[config],
        )
        mocker.patch(
            "preloop.api.endpoints.tools.crud_mcp_server.get_active_by_account",
            return_value=[],
        )

        result = tools.list_all_tools(
            account=mock_account, current_user=mock_user, db=mock_db
        )

        estimate = next(t for t in result if t["name"] == "estimate_compliance")
        improve = next(t for t in result if t["name"] == "improve_compliance")
        assert estimate["is_enabled"] is True
        assert improve["is_enabled"] is False

    async def test_agent_scoped_enable_reported_without_flipping_account_state(
        self, mock_db, mock_user, mock_account, mocker
    ):
        """An agent-scoped enable is surfaced via enabled_for_agents while the
        account-wide is_enabled keeps reporting the default-disabled state."""
        agent_id = uuid.uuid4()
        agent_row = MagicMock(spec=ToolConfiguration)
        agent_row.id = uuid.uuid4()
        agent_row.tool_name = "permission_prompt"
        agent_row.tool_source = "builtin"
        agent_row.mcp_server_id = None
        agent_row.managed_agent_id = agent_id
        agent_row.is_enabled = True
        agent_row.approval_workflow_id = None
        agent_row.justification_mode = None

        mocker.patch(
            "preloop.api.endpoints.tools.crud_tool_configuration.get_multi_by_account",
            return_value=[agent_row],
        )
        mocker.patch(
            "preloop.api.endpoints.tools.crud_mcp_server.get_active_by_account",
            return_value=[],
        )

        result = tools.list_all_tools(
            account=mock_account, current_user=mock_user, db=mock_db
        )

        permission_prompt = next(t for t in result if t["name"] == "permission_prompt")
        # The agent-scoped row must not read as an account-wide enable...
        assert permission_prompt["is_enabled"] is False
        assert permission_prompt["config_id"] is None
        # ...but the UI can see exactly which agents opted in.
        assert permission_prompt["enabled_for_agents"] == [str(agent_id)]

    async def test_list_tools_with_configs(
        self, mock_db, mock_user, mock_account, mocker
    ):
        """Test listing tools with existing configurations."""
        # Create mock tool configuration
        workflow_id = uuid.uuid4()
        config = MagicMock(spec=ToolConfiguration)
        config.id = uuid.uuid4()
        config.tool_name = "get_issue"
        config.tool_source = "builtin"
        config.mcp_server_id = None
        config.managed_agent_id = None
        config.is_enabled = False
        config.approval_workflow_id = workflow_id
        config.justification_mode = None

        # Mock CRUD operations
        mocker.patch(
            "preloop.api.endpoints.tools.crud_tool_configuration.get_multi_by_account",
            return_value=[config],
        )
        mocker.patch(
            "preloop.api.endpoints.tools.crud_mcp_server.get_active_by_account",
            return_value=[],
        )

        result = tools.list_all_tools(
            account=mock_account, current_user=mock_user, db=mock_db
        )

        # Find the configured tool
        get_issue_tool = next(t for t in result if t["name"] == "get_issue")
        assert get_issue_tool["is_enabled"] is False
        assert get_issue_tool["approval_workflow_id"] == str(workflow_id)

    async def test_list_tools_schema_tokens_include_justification(
        self, mock_db, mock_user, mock_account, mocker
    ):
        """Required justification increases the served schema token estimate."""
        config = MagicMock(spec=ToolConfiguration)
        config.id = uuid.uuid4()
        config.tool_name = "get_issue"
        config.tool_source = "builtin"
        config.mcp_server_id = None
        config.managed_agent_id = None
        config.is_enabled = True
        config.approval_workflow_id = None
        config.justification_mode = "required"

        mocker.patch(
            "preloop.api.endpoints.tools.crud_tool_configuration.get_multi_by_account",
            return_value=[config],
        )
        mocker.patch(
            "preloop.api.endpoints.tools.crud_mcp_server.get_active_by_account",
            return_value=[],
        )
        mocker.patch(
            "preloop.api.endpoints.tools.crud_tool_access_rule.get_multi_by_account",
            return_value=[],
        )
        mocker.patch(
            "preloop.api.endpoints.tools.crud_tracker.get_for_account",
            return_value=[],
        )

        with_justification = tools.list_all_tools(
            account=mock_account, current_user=mock_user, db=mock_db
        )
        justified = next(t for t in with_justification if t["name"] == "get_issue")

        config.justification_mode = None
        without = tools.list_all_tools(
            account=mock_account, current_user=mock_user, db=mock_db
        )
        plain = next(t for t in without if t["name"] == "get_issue")

        assert justified["schema_tokens_estimate"] > plain["schema_tokens_estimate"]
        assert justified["justification_mode"] == "required"

    async def test_list_tools_with_mcp_servers(
        self, mock_db, mock_user, mock_account, mocker
    ):
        """Test listing tools including MCP server tools."""
        # Create mock MCP server and tools
        server_id = uuid.uuid4()
        mcp_server = MagicMock(spec=MCPServer)
        mcp_server.id = server_id
        mcp_server.name = "Test MCP Server"
        mcp_server.status = "active"
        mcp_server.tool_prefix = None

        mcp_tool = MagicMock(spec=MCPTool)
        mcp_tool.shadowed = False
        mcp_tool.mcp_server_id = server_id
        mcp_tool.name = "custom_tool"
        mcp_tool.description = "A custom MCP tool"
        mcp_tool.input_schema = {"type": "object", "properties": {}}

        # Mock CRUD operations
        mocker.patch(
            "preloop.api.endpoints.tools.crud_tool_configuration.get_multi_by_account",
            return_value=[],
        )
        mocker.patch(
            "preloop.api.endpoints.tools.crud_mcp_server.get_active_by_account",
            return_value=[mcp_server],
        )
        mocker.patch(
            "preloop.api.endpoints.tools.crud_mcp_tool.get_by_servers_for_account",
            return_value=[mcp_tool],
        )

        result = tools.list_all_tools(
            account=mock_account, current_user=mock_user, db=mock_db
        )

        # Should have builtin tools + MCP tool + native catalogue
        assert len(result) == len(tools.BUILTIN_TOOLS) + 1 + len(NATIVE_TOOLS)

        # Check MCP tool is included
        custom_tool = next(t for t in result if t["name"] == "custom_tool")
        assert custom_tool["source"] == "mcp"
        assert custom_tool["source_id"] == str(server_id)
        assert custom_tool["source_name"] == "Test MCP Server"
        assert custom_tool["description"] == "A custom MCP tool"

    async def test_list_tools_includes_native_catalogue_rows(
        self, mock_db, mock_user, mock_account, mocker
    ):
        """The native catalogue is always listed, even with no configs."""
        mocker.patch(
            "preloop.api.endpoints.tools.crud_tool_configuration.get_multi_by_account",
            return_value=[],
        )
        mocker.patch(
            "preloop.api.endpoints.tools.crud_mcp_server.get_active_by_account",
            return_value=[],
        )
        mocker.patch(
            "preloop.api.endpoints.tools.crud_tool_access_rule.get_multi_by_account",
            return_value=[],
        )
        mocker.patch(
            "preloop.api.endpoints.tools.crud_tracker.get_for_account",
            return_value=[],
        )

        result = tools.list_all_tools(
            account=mock_account, current_user=mock_user, db=mock_db
        )

        native = [tool for tool in result if tool["source"] == "agent"]
        assert {tool["name"] for tool in native} == {t["name"] for t in NATIVE_TOOLS}
        bash = next(tool for tool in native if tool["name"] == "Bash")
        assert bash["source_name"] == "Agent"
        assert bash["source_id"] is None
        assert bash["is_supported"] is True
        assert "command" in bash["parameters"]
        assert "Claude Code" in bash["adapters"]
        assert "OpenCode" in bash["adapters"]

    async def test_native_catalogue_lists_opencode_adapter(
        self, mock_db, mock_user, mock_account, mocker
    ):
        """The OpenCode adapter appears on the shared native tool rows."""
        mocker.patch(
            "preloop.api.endpoints.tools.crud_tool_configuration.get_multi_by_account",
            return_value=[],
        )
        mocker.patch(
            "preloop.api.endpoints.tools.crud_mcp_server.get_active_by_account",
            return_value=[],
        )
        mocker.patch(
            "preloop.api.endpoints.tools.crud_tool_access_rule.get_multi_by_account",
            return_value=[],
        )
        mocker.patch(
            "preloop.api.endpoints.tools.crud_tracker.get_for_account",
            return_value=[],
        )

        result = tools.list_all_tools(
            account=mock_account, current_user=mock_user, db=mock_db
        )

        native = {tool["name"]: tool for tool in result if tool["source"] == "agent"}
        for name in (
            "Bash",
            "Edit",
            "Write",
            "Read",
            "Glob",
            "Grep",
            "WebFetch",
            "MultiEdit",
            "Task",
        ):
            assert "OpenCode" in native[name]["adapters"], name
        # NotebookEdit has no OpenCode counterpart.
        assert "OpenCode" not in native["NotebookEdit"]["adapters"]

    async def test_list_tools_merges_seen_agent_configs_with_rules(
        self, mock_db, mock_user, mock_account, mocker
    ):
        """Seen agent-source configs join the catalogue and carry their rules."""
        catalogue_config = MagicMock(spec=ToolConfiguration)
        catalogue_config.id = uuid.uuid4()
        catalogue_config.tool_name = "Bash"
        catalogue_config.tool_source = "agent"
        catalogue_config.mcp_server_id = None
        catalogue_config.managed_agent_id = None
        catalogue_config.is_enabled = False
        catalogue_config.approval_workflow_id = None
        catalogue_config.justification_mode = None
        catalogue_config.tool_schema = None
        catalogue_config.tool_description = None

        seen_config = MagicMock(spec=ToolConfiguration)
        seen_config.id = uuid.uuid4()
        seen_config.tool_name = "StrReplace"
        seen_config.tool_source = "agent"
        seen_config.mcp_server_id = None
        seen_config.managed_agent_id = None
        seen_config.is_enabled = True
        seen_config.approval_workflow_id = None
        seen_config.justification_mode = None
        seen_config.tool_schema = {
            "type": "object",
            "properties": {"path": {"type": "string"}},
        }
        seen_config.tool_description = "Cursor in-place replace"

        rule = MagicMock()
        rule.id = uuid.uuid4()
        rule.tool_configuration_id = seen_config.id
        rule.action = "deny"
        rule.condition_expression = 'args.path.matches("(^|/)\\.github/")'
        rule.condition_type = "simple"
        rule.priority = 0
        rule.description = "Block .github writes"
        rule.is_enabled = True
        rule.approval_workflow_id = None

        mocker.patch(
            "preloop.api.endpoints.tools.crud_tool_configuration.get_multi_by_account",
            return_value=[catalogue_config, seen_config],
        )
        mocker.patch(
            "preloop.api.endpoints.tools.crud_mcp_server.get_active_by_account",
            return_value=[],
        )
        mocker.patch(
            "preloop.api.endpoints.tools.crud_tool_access_rule.get_multi_by_account",
            return_value=[rule],
        )
        mocker.patch(
            "preloop.api.endpoints.tools.crud_tracker.get_for_account",
            return_value=[],
        )

        result = tools.list_all_tools(
            account=mock_account, current_user=mock_user, db=mock_db
        )

        bash = next(tool for tool in result if tool["name"] == "Bash")
        assert bash["source"] == "agent"
        assert bash["is_enabled"] is False
        assert bash["config_id"] == str(catalogue_config.id)

        seen = next(tool for tool in result if tool["name"] == "StrReplace")
        assert seen["source"] == "agent"
        assert seen["source_id"] is None
        assert seen["config_id"] == str(seen_config.id)
        assert seen["has_condition"] is True
        assert seen["access_rules"][0]["action"] == "deny"
        assert seen["parameters"] == {"path": {"type": "string"}}

    async def test_native_rows_have_no_server_id_and_carry_parameters(
        self, mock_db, mock_user, mock_account, mocker
    ):
        """Native rows never point at an MCP server and expose hook fields."""
        mocker.patch(
            "preloop.api.endpoints.tools.crud_tool_configuration.get_multi_by_account",
            return_value=[],
        )
        mocker.patch(
            "preloop.api.endpoints.tools.crud_mcp_server.get_active_by_account",
            return_value=[],
        )
        mocker.patch(
            "preloop.api.endpoints.tools.crud_tool_access_rule.get_multi_by_account",
            return_value=[],
        )
        mocker.patch(
            "preloop.api.endpoints.tools.crud_tracker.get_for_account",
            return_value=[],
        )

        result = tools.list_all_tools(
            account=mock_account, current_user=mock_user, db=mock_db
        )

        native = [tool for tool in result if tool["source"] == "agent"]
        assert native
        for tool in native:
            assert tool["source_id"] is None
            assert tool["source_name"] == "Agent"
            assert isinstance(tool["parameters"], dict)
            assert tool["is_supported"] is True
        write = next(tool for tool in native if tool["name"] == "Write")
        assert set(write["parameters"]) == {"file_path", "content"}
        shell = next(tool for tool in native if tool["name"] == "Shell")
        assert set(shell["parameters"]) == {"command"}


class TestToolConfigurationEndpoints:
    """Test tool configuration CRUD endpoints."""

    async def test_create_tool_configuration_success(
        self, mock_db, mock_user, mock_account, mocker
    ):
        """Test creating a new tool configuration."""
        config_data = ToolConfigurationCreate(
            tool_name="get_issue",
            tool_source="builtin",
            account_id=str(mock_account.id),
            is_enabled=False,
        )

        # Mock no existing config
        mocker.patch(
            "preloop.api.endpoints.tools.crud_tool_configuration.get_for_scope",
            return_value=None,
        )

        # Mock db.refresh to set database-generated fields
        def mock_refresh(obj):
            obj.id = uuid.uuid4()
            from datetime import datetime, UTC

            obj.created_at = datetime.now(UTC)
            obj.updated_at = datetime.now(UTC)

        mock_db.refresh.side_effect = mock_refresh

        result = await tools.create_tool_configuration(
            config_data=config_data,
            account=mock_account,
            current_user=mock_user,
            db=mock_db,
        )

        assert isinstance(result, ToolConfigurationResponse)
        mock_db.add.assert_called_once()
        mock_db.commit.assert_called_once()

    async def test_create_agent_scoped_tool_configuration(
        self, mock_db, mock_user, mock_account, mocker
    ):
        """An agent-scoped create validates the agent and persists the scope."""
        agent_id = uuid.uuid4()
        config_data = ToolConfigurationCreate(
            tool_name="permission_prompt",
            tool_source="builtin",
            account_id=str(mock_account.id),
            is_enabled=True,
            managed_agent_id=str(agent_id),
        )

        mock_get_agent = mocker.patch(
            "preloop.api.endpoints.tools.crud_managed_agent.get_for_account",
            return_value=MagicMock(id=agent_id),
        )
        lookup = mocker.patch.object(
            tools.crud_tool_configuration, "get_for_scope", return_value=None
        )

        def mock_refresh(obj):
            obj.id = uuid.uuid4()
            from datetime import datetime, UTC

            obj.created_at = datetime.now(UTC)
            obj.updated_at = datetime.now(UTC)

        mock_db.refresh.side_effect = mock_refresh

        result = await tools.create_tool_configuration(
            config_data=config_data,
            account=mock_account,
            current_user=mock_user,
            db=mock_db,
        )

        assert isinstance(result, ToolConfigurationResponse)
        assert str(result.managed_agent_id) == str(agent_id)
        assert lookup.call_args.kwargs["managed_agent_id"] == str(agent_id)
        mock_get_agent.assert_called_once_with(
            mock_db, account_id=str(mock_account.id), agent_id=str(agent_id)
        )
        mock_db.add.assert_called_once()

    async def test_create_agent_scoped_configuration_unknown_agent_rejected(
        self, mock_db, mock_user, mock_account, mocker
    ):
        """An agent id outside the account is rejected with 404."""
        config_data = ToolConfigurationCreate(
            tool_name="permission_prompt",
            tool_source="builtin",
            account_id=str(mock_account.id),
            is_enabled=True,
            managed_agent_id=str(uuid.uuid4()),
        )

        mocker.patch(
            "preloop.api.endpoints.tools.crud_managed_agent.get_for_account",
            return_value=None,
        )

        with pytest.raises(HTTPException) as exc_info:
            await tools.create_tool_configuration(
                config_data=config_data,
                account=mock_account,
                current_user=mock_user,
                db=mock_db,
            )

        assert exc_info.value.status_code == status.HTTP_404_NOT_FOUND
        mock_db.add.assert_not_called()

    async def test_create_tool_configuration_race_condition(
        self, mock_db, mock_user, mock_account, mocker
    ):
        """Test creating tool configuration with race condition (IntegrityError).

        The endpoint should be idempotent - if a race condition causes IntegrityError,
        it should fetch and return the existing config instead of failing.
        """
        from sqlalchemy.exc import IntegrityError

        config_data = ToolConfigurationCreate(
            tool_name="get_issue",
            tool_source="builtin",
            account_id=str(mock_account.id),
        )

        # Create mock existing config that will be returned after IntegrityError
        mock_existing_config = MagicMock()
        mock_existing_config.id = uuid.uuid4()
        mock_existing_config.account_id = mock_account.id
        mock_existing_config.tool_name = "get_issue"
        mock_existing_config.tool_source = "builtin"
        mock_existing_config.is_enabled = True
        mock_existing_config.mcp_server_id = None
        mock_existing_config.http_endpoint_id = None
        mock_existing_config.managed_agent_id = None
        mock_existing_config.approval_workflow_id = None
        mock_existing_config.tool_description = None
        mock_existing_config.tool_schema = None
        mock_existing_config.custom_config = None
        mock_existing_config.justification_mode = None

        # No existing config in the pre-check; the same lookup runs again
        # after the IntegrityError and must find the racing row.
        mocker.patch(
            "preloop.api.endpoints.tools.crud_tool_configuration.get_for_scope",
            side_effect=[None, mock_existing_config],
        )

        # Mock IntegrityError on commit (race condition)
        mock_db.commit.side_effect = IntegrityError(
            "statement", "params", "orig", connection_invalidated=False
        )

        # Should succeed and return existing config (idempotent)
        result = await tools.create_tool_configuration(
            config_data=config_data,
            account=mock_account,
            current_user=mock_user,
            db=mock_db,
        )

        # Verify idempotent behavior - should return existing config
        assert result.tool_name == "get_issue"
        mock_db.rollback.assert_called_once()

    async def test_get_tool_configuration_success(
        self, mock_db, mock_user, mock_account, mocker
    ):
        """Test getting a tool configuration."""
        config_id = uuid.uuid4()
        config = MagicMock(spec=ToolConfiguration)
        config.id = config_id
        config.account_id = str(mock_account.id)
        config.tool_name = "get_issue"
        config.tool_source = "builtin"
        config.mcp_server_id = None
        config.http_endpoint_id = None
        config.managed_agent_id = None
        config.approval_workflow_id = None
        config.is_enabled = True
        config.tool_description = None
        config.tool_schema = None
        config.custom_config = None
        config.justification_mode = None
        from datetime import datetime, UTC

        config.created_at = datetime.now(UTC)
        config.updated_at = datetime.now(UTC)

        mocker.patch(
            "preloop.api.endpoints.tools.crud_tool_configuration.get",
            return_value=config,
        )

        result = tools.get_tool_configuration(
            config_id=config_id,
            account=mock_account,
            current_user=mock_user,
            db=mock_db,
        )

        assert isinstance(result, ToolConfigurationResponse)

    async def test_get_tool_configuration_not_found(
        self, mock_db, mock_user, mock_account, mocker
    ):
        """Test getting non-existent tool configuration."""
        config_id = uuid.uuid4()

        mocker.patch(
            "preloop.api.endpoints.tools.crud_tool_configuration.get",
            return_value=None,
        )

        with pytest.raises(HTTPException) as exc_info:
            tools.get_tool_configuration(
                config_id=config_id,
                account=mock_account,
                current_user=mock_user,
                db=mock_db,
            )

        assert exc_info.value.status_code == status.HTTP_404_NOT_FOUND

    async def test_update_tool_configuration_success(
        self, mock_db, mock_user, mock_account, mocker
    ):
        """Test updating a tool configuration."""
        config_id = uuid.uuid4()
        config = MagicMock(spec=ToolConfiguration)
        config.id = config_id
        config.account_id = str(mock_account.id)
        config.tool_name = "get_issue"
        config.tool_source = "builtin"
        config.mcp_server_id = None
        config.http_endpoint_id = None
        config.managed_agent_id = None
        config.approval_workflow_id = None
        config.is_enabled = True
        config.tool_description = None
        config.tool_schema = None
        config.custom_config = None
        config.justification_mode = None
        from datetime import datetime, UTC

        config.created_at = datetime.now(UTC)
        config.updated_at = datetime.now(UTC)

        mocker.patch(
            "preloop.api.endpoints.tools.crud_tool_configuration.get",
            return_value=config,
        )
        mocker.patch("preloop.api.endpoints.tools.log_config_change")

        update_data = ToolConfigurationUpdate(is_enabled=False)

        result = await tools.update_tool_configuration(
            config_id=config_id,
            config_update=update_data,
            account=mock_account,
            current_user=mock_user,
            db=mock_db,
        )

        assert isinstance(result, ToolConfigurationResponse)
        mock_db.commit.assert_called_once()

    async def test_delete_tool_configuration_success(
        self, mock_db, mock_user, mock_account, mocker
    ):
        """Test deleting a tool configuration."""
        config_id = uuid.uuid4()
        config = MagicMock(spec=ToolConfiguration)

        mocker.patch(
            "preloop.api.endpoints.tools.crud_tool_configuration.get",
            return_value=config,
        )
        mock_remove = mocker.patch(
            "preloop.api.endpoints.tools.crud_tool_configuration.remove",
        )

        result = await tools.delete_tool_configuration(
            config_id=config_id,
            account=mock_account,
            current_user=mock_user,
            db=mock_db,
        )

        assert "message" in result
        mock_remove.assert_called_once_with(
            mock_db, id=str(config_id), account_id=str(mock_account.id)
        )


class TestApprovalWorkflowEndpoints:
    """Test approval workflow CRUD endpoints."""

    async def test_list_approval_workflows(
        self, mock_db, mock_user, mock_account, mocker
    ):
        """Test listing approval workflows."""
        policy = MagicMock(spec=ApprovalWorkflow)
        policy.id = uuid.uuid4()
        policy.account_id = str(mock_account.id)
        policy.name = "Test Workflow"
        policy.description = "Test description"
        policy.approval_type = "slack"
        policy.channel = "#approvals"
        policy.user = None
        policy.approval_config = {}
        policy.timeout_seconds = 300
        policy.timeout_decision = "decline"
        policy.require_reason = False
        policy.is_default = False
        policy.workflow_type = "simple"
        policy.workflow_config = None
        policy.notification_policy = None
        policy.wake_after_approval = False
        policy.approver_user_ids = None
        policy.approver_team_ids = None
        policy.approvals_required = 1
        policy.escalation_user_ids = None
        policy.escalation_team_ids = None
        policy.notification_channels = ["email"]
        policy.channel_configs = None
        # AI approval fields
        policy.approval_mode = "standard"
        policy.ai_model = None
        policy.ai_guidelines = None
        policy.ai_context = None
        policy.ai_confidence_threshold = 0.8
        policy.ai_fallback_behavior = "escalate"
        policy.escalation_workflow_id = None
        from datetime import datetime, UTC

        policy.created_at = datetime.now(UTC)
        policy.updated_at = datetime.now(UTC)

        mocker.patch(
            "preloop.api.endpoints.tools.crud_approval_workflow.get_multi_by_account",
            return_value=[policy],
        )

        result = tools.list_approval_workflows(
            response=Response(),
            account=mock_account,
            current_user=mock_user,
            db=mock_db,
        )

        assert isinstance(result, list)
        assert len(result) == 1
        assert result[0].wake_after_approval is False

    async def test_create_approval_workflow_success(
        self, db_session: Session, test_user: User, mocker: MockerFixture
    ) -> None:
        """The first workflow defaults to the active member who created it."""
        workflow_data = ApprovalWorkflowCreate(
            name="Test Workflow", approval_type="slack", channel="#approvals"
        )
        create = mocker.spy(crud.crud_approval_workflow, "create")

        result = await tools.create_approval_workflow(
            workflow_data=workflow_data,
            account=test_user.account,
            current_user=test_user,
            db=db_session,
        )

        assert isinstance(result, ApprovalWorkflowResponse)
        assert result.name == workflow_data.name
        assert result.is_default
        assert create.call_args.kwargs["obj_in"].approver_user_ids == [test_user.id]
        assert result.approver_user_ids == [test_user.id]

    async def test_create_approval_workflow_duplicate_name(
        self,
        db_session: Session,
        test_user: User,
        unassigned_workflow: models.ApprovalWorkflow,
    ) -> None:
        """A valid default recipient lets the duplicate-name check run."""
        with pytest.raises(HTTPException) as exc_info:
            await tools.create_approval_workflow(
                workflow_data=ApprovalWorkflowCreate(
                    name=unassigned_workflow.name,
                    approval_type="slack",
                    channel="#approvals",
                ),
                account=test_user.account,
                current_user=test_user,
                db=db_session,
            )

        assert exc_info.value.status_code == status.HTTP_400_BAD_REQUEST
        assert "already exists" in exc_info.value.detail

    async def test_get_approval_workflow_success(
        self, mock_db, mock_user, mock_account, mocker
    ):
        """Test getting an approval workflow."""
        workflow_id = uuid.uuid4()
        policy = MagicMock(spec=ApprovalWorkflow)
        policy.id = workflow_id
        policy.account_id = str(mock_account.id)
        policy.name = "Test Workflow"
        policy.description = "Test description"
        policy.approval_type = "slack"
        policy.channel = "#approvals"
        policy.user = None
        policy.approval_config = {}
        policy.timeout_seconds = 300
        policy.timeout_decision = "decline"
        policy.require_reason = False
        policy.is_default = False
        policy.workflow_type = "simple"
        policy.workflow_config = None
        policy.notification_policy = None
        policy.wake_after_approval = False
        policy.approver_user_ids = None
        policy.approver_team_ids = None
        policy.approvals_required = 1
        policy.escalation_user_ids = None
        policy.escalation_team_ids = None
        policy.notification_channels = ["email"]
        policy.channel_configs = None
        # AI approval fields
        policy.approval_mode = "standard"
        policy.ai_model = None
        policy.ai_guidelines = None
        policy.ai_context = None
        policy.ai_confidence_threshold = 0.8
        policy.ai_fallback_behavior = "escalate"
        policy.escalation_workflow_id = None
        from datetime import datetime, UTC

        policy.created_at = datetime.now(UTC)
        policy.updated_at = datetime.now(UTC)

        mocker.patch(
            "preloop.api.endpoints.tools.crud_approval_workflow.get",
            return_value=policy,
        )

        result = tools.get_approval_workflow(
            workflow_id=workflow_id,
            account=mock_account,
            current_user=mock_user,
            db=mock_db,
        )

        assert isinstance(result, ApprovalWorkflowResponse)
        assert result.wake_after_approval is False

    async def test_update_approval_workflow_success(
        self,
        db_session: Session,
        test_user: User,
        unassigned_workflow: models.ApprovalWorkflow,
    ) -> None:
        """Editing an unassigned workflow makes the active editor its approver."""
        result = await tools.update_approval_workflow(
            workflow_id=unassigned_workflow.id,
            workflow_update=ApprovalWorkflowUpdate(name="New Name"),
            account=test_user.account,
            current_user=test_user,
            db=db_session,
        )

        assert isinstance(result, ApprovalWorkflowResponse)
        assert result.name == "New Name"
        assert result.approver_user_ids == [test_user.id]

    async def test_delete_approval_workflow_success(
        self, mock_db, mock_user, mock_account, mocker
    ):
        """Test deleting an approval workflow."""
        workflow_id = uuid.uuid4()
        policy = MagicMock(spec=ApprovalWorkflow)
        policy.id = workflow_id

        # Mock policy lookup
        mocker.patch(
            "preloop.api.endpoints.tools.crud_approval_workflow.get",
            return_value=policy,
        )

        # Mock tool count query
        mocker.patch(
            "preloop.api.endpoints.tools.crud_tool_configuration.count_by_workflow",
            return_value=2,
        )

        # Mock crud_approval_workflow.remove (which handles the actual deletion)
        mocker.patch(
            "preloop.api.endpoints.tools.crud_approval_workflow.remove",
            return_value=policy,
        )

        result = await tools.delete_approval_workflow(
            workflow_id=workflow_id,
            account=mock_account,
            current_user=mock_user,
            db=mock_db,
        )

        assert "message" in result
        assert "2 tool(s)" in result["message"]


class TestApprovalWorkflowEndpointsErrorHandling:
    """Test approval workflow endpoints error handling."""

    async def test_get_approval_workflow_not_found(
        self, mock_db, mock_user, mock_account, mocker
    ):
        """Test getting non-existent approval workflow returns 404."""
        workflow_id = uuid.uuid4()

        mocker.patch(
            "preloop.api.endpoints.tools.crud_approval_workflow.get",
            return_value=None,
        )

        with pytest.raises(HTTPException) as exc_info:
            tools.get_approval_workflow(
                workflow_id=workflow_id,
                account=mock_account,
                current_user=mock_user,
                db=mock_db,
            )

        assert exc_info.value.status_code == status.HTTP_404_NOT_FOUND
        assert "not found" in exc_info.value.detail.lower()

    async def test_update_approval_workflow_not_found(
        self, mock_db, mock_user, mock_account, mocker
    ):
        """Test updating non-existent approval workflow returns 404."""
        workflow_id = uuid.uuid4()
        update_data = ApprovalWorkflowUpdate(name="New Name")

        mocker.patch(
            "preloop.api.endpoints.tools.crud_approval_workflow.get",
            return_value=None,
        )

        with pytest.raises(HTTPException) as exc_info:
            await tools.update_approval_workflow(
                workflow_id=workflow_id,
                workflow_update=update_data,
                account=mock_account,
                current_user=mock_user,
                db=mock_db,
            )

        assert exc_info.value.status_code == status.HTTP_404_NOT_FOUND

    async def test_update_approval_workflow_duplicate_name(
        self,
        db_session: Session,
        test_user: User,
        unassigned_workflow: models.ApprovalWorkflow,
    ) -> None:
        """An edit cannot reuse another workflow's name in the same account."""
        conflict = crud.crud_approval_workflow.create(
            db_session,
            account_id=str(test_user.account_id),
            obj_in=ApprovalWorkflowCreate(name="Conflicting Name"),
        )
        with pytest.raises(HTTPException) as exc_info:
            await tools.update_approval_workflow(
                workflow_id=unassigned_workflow.id,
                workflow_update=ApprovalWorkflowUpdate(name=conflict.name),
                account=test_user.account,
                current_user=test_user,
                db=db_session,
            )

        assert exc_info.value.status_code == status.HTTP_400_BAD_REQUEST
        assert "already exists" in exc_info.value.detail

    @pytest.mark.parametrize("operation", ["create", "update"])
    async def test_workflow_rejects_cross_account_recipient(
        self,
        db_session: Session,
        test_user: User,
        unassigned_workflow: models.ApprovalWorkflow,
        operation: str,
        mocker: MockerFixture,
    ) -> None:
        """An active member of another account cannot receive approvals."""
        other = crud.crud_account.create(
            db_session, obj_in={"organization_name": "Other account", "is_active": True}
        )
        recipient = crud.crud_user.create(
            db_session,
            obj_in={
                "account_id": other.id,
                "email": "recipient@example.com",
                "username": "recipient",
                "is_active": True,
                "user_source": "local",
            },
        )
        write = mocker.spy(crud.crud_approval_workflow, operation)

        with pytest.raises(HTTPException) as exc_info:
            if operation == "create":
                await tools.create_approval_workflow(
                    workflow_data=ApprovalWorkflowCreate(
                        name="New workflow", approver_user_ids=[recipient.id]
                    ),
                    account=test_user.account,
                    current_user=test_user,
                    db=db_session,
                )
            else:
                await tools.update_approval_workflow(
                    workflow_id=unassigned_workflow.id,
                    workflow_update=ApprovalWorkflowUpdate(
                        approver_user_ids=[recipient.id]
                    ),
                    account=test_user.account,
                    current_user=test_user,
                    db=db_session,
                )

        assert exc_info.value.status_code == status.HTTP_400_BAD_REQUEST
        assert (
            exc_info.value.detail == "Approval recipients must belong to this account"
        )
        write.assert_not_called()

    async def test_delete_approval_workflow_not_found(
        self, mock_db, mock_user, mock_account, mocker
    ):
        """Test deleting non-existent approval workflow returns 404."""
        workflow_id = uuid.uuid4()

        mocker.patch(
            "preloop.api.endpoints.tools.crud_approval_workflow.get",
            return_value=None,
        )

        with pytest.raises(HTTPException) as exc_info:
            await tools.delete_approval_workflow(
                workflow_id=workflow_id,
                account=mock_account,
                current_user=mock_user,
                db=mock_db,
            )

        assert exc_info.value.status_code == status.HTTP_404_NOT_FOUND

    async def test_delete_approval_workflow_remove_fails(
        self, mock_db, mock_user, mock_account, mocker
    ):
        """Test deleting approval workflow when remove returns None."""
        workflow_id = uuid.uuid4()
        policy = MagicMock(spec=ApprovalWorkflow)
        policy.id = workflow_id

        mocker.patch(
            "preloop.api.endpoints.tools.crud_approval_workflow.get",
            return_value=policy,
        )
        mocker.patch(
            "preloop.api.endpoints.tools.crud_tool_configuration.count_by_workflow",
            return_value=0,
        )
        mocker.patch(
            "preloop.api.endpoints.tools.crud_approval_workflow.remove",
            return_value=None,
        )

        with pytest.raises(HTTPException) as exc_info:
            await tools.delete_approval_workflow(
                workflow_id=workflow_id,
                account=mock_account,
                current_user=mock_user,
                db=mock_db,
            )

        assert exc_info.value.status_code == status.HTTP_404_NOT_FOUND

    async def test_create_approval_workflow_error(
        self, db_session: Session, test_user: User, mocker: MockerFixture
    ) -> None:
        """Failure after successful membership validation rolls the write back."""
        create = mocker.patch.object(
            crud.crud_approval_workflow,
            "create",
            side_effect=RuntimeError("Database error"),
        )
        rollback = mocker.spy(db_session, "rollback")

        with pytest.raises(HTTPException) as exc_info:
            await tools.create_approval_workflow(
                workflow_data=ApprovalWorkflowCreate(
                    name="Test Workflow", approval_type="slack", channel="#approvals"
                ),
                account=test_user.account,
                current_user=test_user,
                db=db_session,
            )

        assert exc_info.value.status_code == status.HTTP_500_INTERNAL_SERVER_ERROR
        create.assert_called_once()
        rollback.assert_called_once()


class TestToolConfigurationEndpointsErrorHandling:
    """Test tool configuration endpoints error handling."""

    async def test_update_tool_configuration_not_found(
        self, mock_db, mock_user, mock_account, mocker
    ):
        """Test updating non-existent tool configuration returns 404."""
        config_id = uuid.uuid4()
        update_data = ToolConfigurationUpdate(is_enabled=False)

        mocker.patch(
            "preloop.api.endpoints.tools.crud_tool_configuration.get",
            return_value=None,
        )

        with pytest.raises(HTTPException) as exc_info:
            await tools.update_tool_configuration(
                config_id=config_id,
                config_update=update_data,
                account=mock_account,
                current_user=mock_user,
                db=mock_db,
            )

        assert exc_info.value.status_code == status.HTTP_404_NOT_FOUND

    async def test_delete_tool_configuration_not_found(
        self, mock_db, mock_user, mock_account, mocker
    ):
        """Test deleting non-existent tool configuration returns 404."""
        config_id = uuid.uuid4()

        mocker.patch(
            "preloop.api.endpoints.tools.crud_tool_configuration.get",
            return_value=None,
        )

        with pytest.raises(HTTPException) as exc_info:
            await tools.delete_tool_configuration(
                config_id=config_id,
                account=mock_account,
                current_user=mock_user,
                db=mock_db,
            )

        assert exc_info.value.status_code == status.HTTP_404_NOT_FOUND

    async def test_update_tool_configuration_error(
        self, mock_db, mock_user, mock_account, mocker
    ):
        """Test updating tool configuration with database error."""
        config_id = uuid.uuid4()
        config = MagicMock(spec=ToolConfiguration)
        config.id = config_id

        mocker.patch(
            "preloop.api.endpoints.tools.crud_tool_configuration.get",
            return_value=config,
        )

        # Simulate error during commit
        mock_db.commit.side_effect = Exception("Database error")

        update_data = ToolConfigurationUpdate(is_enabled=False)

        with pytest.raises(HTTPException) as exc_info:
            await tools.update_tool_configuration(
                config_id=config_id,
                config_update=update_data,
                account=mock_account,
                current_user=mock_user,
                db=mock_db,
            )

        assert exc_info.value.status_code == status.HTTP_500_INTERNAL_SERVER_ERROR
        mock_db.rollback.assert_called()

    async def test_delete_tool_configuration_error(
        self, mock_db, mock_user, mock_account, mocker
    ):
        """Test deleting tool configuration with database error."""
        config_id = uuid.uuid4()
        config = MagicMock(spec=ToolConfiguration)

        mocker.patch(
            "preloop.api.endpoints.tools.crud_tool_configuration.get",
            return_value=config,
        )

        mocker.patch(
            "preloop.api.endpoints.tools.crud_tool_configuration.remove",
            side_effect=Exception("Database error"),
        )

        with pytest.raises(HTTPException) as exc_info:
            await tools.delete_tool_configuration(
                config_id=config_id,
                account=mock_account,
                current_user=mock_user,
                db=mock_db,
            )

        assert exc_info.value.status_code == status.HTTP_500_INTERNAL_SERVER_ERROR
        mock_db.rollback.assert_called()


class TestApprovalConditionEndpoints:
    """Test tool approval condition endpoints."""

    async def test_get_approval_condition_tool_not_found(
        self, mock_db, mock_user, mock_account, mocker
    ):
        """Test getting approval condition when tool config not found."""
        config_id = uuid.uuid4()

        mocker.patch(
            "preloop.api.endpoints.tools.crud_tool_configuration.get",
            return_value=None,
        )

        with pytest.raises(HTTPException) as exc_info:
            tools.get_tool_approval_condition(
                config_id=config_id,
                account=mock_account,
                current_user=mock_user,
                db=mock_db,
            )

        assert exc_info.value.status_code == status.HTTP_404_NOT_FOUND
        assert "Tool configuration not found" in exc_info.value.detail

    async def test_get_approval_condition_not_found(
        self, mock_db, mock_user, mock_account, mocker
    ):
        """Test getting approval condition when no access rules exist."""
        config_id = uuid.uuid4()
        config = MagicMock(spec=ToolConfiguration)
        config.id = config_id

        mocker.patch(
            "preloop.api.endpoints.tools.crud_tool_configuration.get",
            return_value=config,
        )

        # Mock crud_tool_access_rule.get_first_by_config to return None
        mocker.patch(
            "preloop.api.endpoints.tools.crud_tool_access_rule.get_first_by_config",
            return_value=None,
        )

        with pytest.raises(HTTPException) as exc_info:
            tools.get_tool_approval_condition(
                config_id=config_id,
                account=mock_account,
                current_user=mock_user,
                db=mock_db,
            )

        assert exc_info.value.status_code == status.HTTP_404_NOT_FOUND
        assert "No access rule found" in exc_info.value.detail

    async def test_delete_approval_condition_tool_not_found(
        self, mock_db, mock_user, mock_account, mocker
    ):
        """Test deleting approval condition when tool config not found."""
        config_id = uuid.uuid4()

        mocker.patch(
            "preloop.api.endpoints.tools.crud_tool_configuration.get",
            return_value=None,
        )

        with pytest.raises(HTTPException) as exc_info:
            await tools.delete_tool_approval_condition(
                config_id=config_id,
                account=mock_account,
                current_user=mock_user,
                db=mock_db,
            )

        assert exc_info.value.status_code == status.HTTP_404_NOT_FOUND

    async def test_delete_approval_condition_not_found(
        self, mock_db, mock_user, mock_account, mocker
    ):
        """Test deleting approval condition when no access rules exist."""
        config_id = uuid.uuid4()
        config = MagicMock(spec=ToolConfiguration)
        config.id = config_id

        mocker.patch(
            "preloop.api.endpoints.tools.crud_tool_configuration.get",
            return_value=config,
        )

        # Mock crud_tool_access_rule.get_multi_by_config to return empty list
        mocker.patch(
            "preloop.api.endpoints.tools.crud_tool_access_rule.get_multi_by_config",
            return_value=[],
        )

        with pytest.raises(HTTPException) as exc_info:
            await tools.delete_tool_approval_condition(
                config_id=config_id,
                account=mock_account,
                current_user=mock_user,
                db=mock_db,
            )

        assert exc_info.value.status_code == status.HTTP_404_NOT_FOUND


class TestUpdateToolApprovalCondition:
    """Test update_tool_approval_condition endpoint."""

    async def test_update_approval_condition_tool_not_found(
        self, mock_db, mock_user, mock_account, mocker
    ):
        """Test updating approval condition when tool config not found."""
        config_id = uuid.uuid4()
        condition_data = {"approval_condition": "args.severity == 'high'"}

        mocker.patch(
            "preloop.api.endpoints.tools.crud_tool_configuration.get",
            return_value=None,
        )

        with pytest.raises(HTTPException) as exc_info:
            await tools.update_tool_approval_condition(
                config_id=config_id,
                condition_data=condition_data,
                account=mock_account,
                current_user=mock_user,
                db=mock_db,
            )

        assert exc_info.value.status_code == status.HTTP_404_NOT_FOUND
