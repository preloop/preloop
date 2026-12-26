"""Tests for approval helper."""

import json
import os
from datetime import datetime

import pytest
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

from preloop.models.models import ApprovalRequest
from preloop.services.approval_helper import require_approval

pytestmark = pytest.mark.asyncio


def create_mock_db_session():
    """Create a mock async database session."""
    mock_db = AsyncMock()
    mock_db.__aenter__ = AsyncMock(return_value=mock_db)
    mock_db.__aexit__ = AsyncMock(return_value=None)
    return mock_db


@pytest.fixture
def mock_context():
    """Create a mock FastMCP Context."""
    ctx = AsyncMock()
    ctx.report_progress = AsyncMock(return_value=None)
    ctx.session = AsyncMock()
    ctx.session.send_progress_notification = AsyncMock()
    ctx.request_id = "test_request_id"
    ctx.request_context = MagicMock()
    ctx.request_context.meta = MagicMock()
    ctx.request_context.meta = {"progressToken": "test_token"}
    return ctx


@pytest.fixture
def tool_config():
    """Create a mock ToolConfiguration."""
    config = MagicMock()
    config.id = str(uuid4())
    config.approval_workflow_id = str(uuid4())  # Tool requires approval if this is set
    return config


@pytest.fixture
def approval_workflow():
    """Create a mock ApprovalWorkflow."""
    policy = MagicMock()
    policy.id = str(uuid4())
    policy.approval_type = "slack"
    policy.channel = "approvals"
    policy.user = None
    policy.timeout_seconds = 300
    policy.notification_channels = ["email"]
    # Escalation fields - default to None (no escalation)
    policy.escalation_user_ids = None
    policy.escalation_team_ids = None
    policy.async_approval_enabled = False
    return policy


@pytest.fixture
def approval_request():
    """Create a mock ApprovalRequest."""
    request = MagicMock()
    request.id = str(uuid4())
    request.approval_token = "test_token"
    request.status = "pending"
    return request


@pytest.fixture
def approval_condition():
    """Create a mock ToolApprovalCondition with no condition enabled."""
    condition = MagicMock()
    condition.is_enabled = False
    condition.condition_expression = None
    condition.condition_type = None
    return condition


class TestRequireApprovalNoConfig:
    """Test cases when no tool configuration exists."""

    async def test_no_tool_configuration_returns_true(self):
        """Test that missing tool configuration allows execution."""
        mock_db = create_mock_db_session()
        # Mock database query to return no config
        mock_result = MagicMock()
        mock_result.scalars = MagicMock(
            return_value=MagicMock(first=MagicMock(return_value=None))
        )
        mock_db.execute = AsyncMock(return_value=mock_result)

        with patch(
            "preloop.models.db.session.get_async_db_session",
            return_value=mock_db,
        ):
            approved, error = await require_approval(
                tool_name="test_tool",
                tool_source="builtin",
                account_id="account_123",
                arguments={"arg": "value"},
                ctx=None,
            )

        assert approved is True
        assert error == ""

    async def test_tool_without_requires_approval_returns_true(self, tool_config):
        """Test that tool without approval_workflow_id allows execution."""
        mock_db = create_mock_db_session()
        # Set approval_workflow_id to None (no approval required)
        tool_config.approval_workflow_id = None

        mock_result = MagicMock()
        mock_result.scalars = MagicMock(
            return_value=MagicMock(first=MagicMock(return_value=tool_config))
        )
        mock_db.execute = AsyncMock(return_value=mock_result)

        with patch(
            "preloop.models.db.session.get_async_db_session",
            return_value=mock_db,
        ):
            approved, error = await require_approval(
                tool_name="test_tool",
                tool_source="builtin",
                account_id="account_123",
                arguments={"arg": "value"},
                ctx=None,
            )

        assert approved is True
        assert error == ""

    async def test_tool_without_approval_workflow_id_returns_true(self, tool_config):
        """Test that tool without approval_workflow_id allows execution."""
        mock_db = create_mock_db_session()
        # Explicitly set approval_workflow_id to None (no approval required)
        tool_config.approval_workflow_id = None

        mock_result = MagicMock()
        mock_result.scalars = MagicMock(
            return_value=MagicMock(first=MagicMock(return_value=tool_config))
        )
        mock_db.execute = AsyncMock(return_value=mock_result)

        with patch(
            "preloop.models.db.session.get_async_db_session",
            return_value=mock_db,
        ):
            approved, error = await require_approval(
                tool_name="test_tool",
                tool_source="builtin",
                account_id="account_123",
                arguments={"arg": "value"},
                ctx=None,
            )

        assert approved is True
        assert error == ""


class TestRequireApprovalWorkflowErrors:
    """Test cases for approval workflow errors."""

    async def test_approval_workflow_not_found_returns_false(
        self, tool_config, approval_condition
    ):
        """Test that missing approval workflow returns error."""
        mock_db = create_mock_db_session()
        # First query returns tool config, second returns condition, third returns no policy
        mock_config_result = AsyncMock()
        mock_config_result.scalars = MagicMock(
            return_value=MagicMock(first=MagicMock(return_value=tool_config))
        )

        mock_rules_result = MagicMock()
        mock_rules_result.scalars = MagicMock(return_value=iter([]))

        mock_workflow_result = AsyncMock()
        mock_workflow_result.scalar_one_or_none = MagicMock(return_value=None)

        mock_db.execute = AsyncMock(
            side_effect=[mock_config_result, mock_rules_result, mock_workflow_result]
        )

        with patch(
            "preloop.models.db.session.get_async_db_session",
            return_value=mock_db,
        ):
            approved, error = await require_approval(
                tool_name="test_tool",
                tool_source="builtin",
                account_id="account_123",
                arguments={"arg": "value"},
                ctx=None,
            )

        assert approved is False
        assert "Approval route not found" in error


class TestRequireApprovalSuccess:
    """Test cases for successful approval flow."""

    @pytest.mark.parametrize(
        "hold",
        [
            "none",
            "sensitive",
            "gateway",
            "read_only",
            "disabled_poll",
            "async",
            "builtin_async",
            "builtin_filed",
            "builtin_inline",
            "hidden",
            "registry",
        ],
    )
    async def test_approval_granted_returns_true(
        self,
        tool_config,
        approval_workflow,
        approval_request,
        approval_condition,
        mock_context,
        hold: str,
    ) -> None:
        """Test that granted approval allows execution."""
        from preloop.models.crud.tool_sets import ToolSurface
        from preloop.services.dynamic_mcp_server import UserContext

        from preloop.services.dynamic_fastmcp import GrantDispatchSnapshot
        from types import SimpleNamespace
        import json

        inline = hold in {"disabled_poll", "sensitive", "hidden", "registry"}
        tool_source = "builtin" if hold.startswith("builtin") else "mcp"
        caller = UserContext("member", "account_123", "Member")
        if hold in {"gateway", "read_only", "disabled_poll"}:
            caller.tool_surface = ToolSurface(
                True,
                hold == "read_only",
                frozenset(),
                "Investigate",
                read_only_tools=frozenset() if hold == "read_only" else None,
            )
        approval_request.account_id = "account_123"
        approval_workflow.approver_user_ids = [str(uuid4())]
        if hold in {"async", "hidden", "registry"}:
            caller.credential_type = "restricted_runtime"
            caller.mcp_tools_cache = (
                [SimpleNamespace(name="get_approval_status")]
                if hold != "hidden"
                else []
            )
        approval_workflow.async_approval_enabled = hold not in {
            "none",
            "builtin_inline",
        }
        snapshot = GrantDispatchSnapshot(
            "account_123", "test_tool", "fixture", "read", {"server_id": "server"}
        )
        mock_db = create_mock_db_session()
        mock_db.run_sync.side_effect = lambda operation: operation(MagicMock())
        # Set up mock responses
        mock_config_result = AsyncMock()
        mock_config_result.scalars = MagicMock(
            return_value=MagicMock(first=MagicMock(return_value=tool_config))
        )

        mock_rules_result = MagicMock()
        mock_rules_result.scalars = MagicMock(return_value=iter([]))

        mock_workflow_result = AsyncMock()
        mock_workflow_result.scalar_one_or_none = MagicMock(
            return_value=approval_workflow
        )

        approval_request.status = (
            "pending"
            if hold in {"async", "builtin_async", "gateway", "read_only"}
            else "approved"
        )
        approval_request.approver_comment = "Looks good"

        mock_approval_result = AsyncMock()
        mock_approval_result.scalar_one_or_none = MagicMock(
            return_value=approval_request
        )

        # Set up execute to return different results
        execute_calls = [
            mock_config_result,  # First: get tool config
            mock_rules_result,  # Second: get approval condition
            mock_workflow_result,  # Third: get approval workflow
            mock_approval_result,  # Fourth: check approval status
        ]
        if hold == "registry":
            execute_calls.append(mock_approval_result)
        mock_db.execute = AsyncMock(side_effect=execute_calls)

        # Mock approval service
        mock_approval_service = AsyncMock()
        mock_approval_service.create_and_notify = AsyncMock(
            return_value=approval_request
        )

        with (
            patch(
                "preloop.services.tool_set_access.builtin_enabled_for_replay",
                return_value=hold != "disabled_poll",
            ) as poll_enabled,
            patch(
                "preloop.models.crud.crud_account_halt.active_scopes",
                return_value=set(),
            ),
            patch(
                "preloop.services.dynamic_fastmcp._grant_dispatch_var",
                return_value=None,
            ) as dispatch,
            patch(
                "preloop.services.dynamic_fastmcp_http.get_current_user_context",
                return_value=caller,
            ),
            patch(
                "preloop.models.db.session.get_async_db_session",
                return_value=mock_db,
            ),
            patch(
                "preloop.services.approval_service.ApprovalService",
                return_value=mock_approval_service,
            ),
            patch(
                "preloop.services.approval_window.should_park",
                return_value=inline,
            ),
            patch("preloop.services.approval_helper._park_and_build_payload") as park,
            patch(
                "preloop.services.approval_helper.os.getenv",
                return_value="http://test",
            ),
        ):
            dispatch.get.return_value = snapshot
            approved, error = await require_approval(
                tool_name="test_tool",
                tool_source=tool_source,
                account_id="account_123",
                arguments={"arg": "value"},
                ctx=mock_context,
                file_only=hold == "builtin_filed",
                rule_context=(
                    {"source": "sensitive_data_rule", "target": "tool.args"}
                    if hold == "sensitive"
                    else {"registry_approval_request_id": approval_request.id}
                    if hold == "registry"
                    else None
                ),
            )

        if hold == "disabled_poll":
            poll_enabled.assert_called_once()
            assert poll_enabled.call_args.args[1:] == (
                "account_123",
                "get_approval_status",
                caller,
            )
        park.assert_not_awaited()
        if hold == "registry":
            mock_approval_service.create_and_notify.assert_not_awaited()
            assert approved and not error
            return
        context = mock_approval_service.create_and_notify.call_args.kwargs[
            "rule_context"
        ]
        assert context["tool_source"] == tool_source
        assert context.get("original_call_only", False) is inline
        if tool_source == "builtin":
            # The marker names a call that its agent has to ask for again. A
            # filed item is no such call, and a waiting caller needs no poll.
            asks_again = hold == "builtin_async"
            assert context.get("mcp_execution") == ("poll" if asks_again else None)
            for status in ("pending", "approved"):
                held = ApprovalRequest(
                    status=status, tool_name="test_tool", rule_context=context
                )
                assert held.awaiting_poll is asks_again
            assert approved is (hold == "builtin_inline")
            if hold != "builtin_inline":
                filed = json.loads(error)["status"]
                assert filed == ("pending_approval" if asks_again else "filed")
            return
        if hold in {"gateway", "read_only"}:
            assert not approved
            assert context["tool_set_caller"] == caller.set_approval_caller()
            assert context["mcp_execution"] == "poll"
            assert "get_approval_status" in json.loads(error)["message"]
            return
        if hold == "async":
            assert not approved
            payload = json.loads(error)
            assert payload["status"] == "pending_approval"
            assert payload["request_id"] == str(approval_request.id)
            assert "get_approval_status" in payload["message"]
            assert "approvers" not in payload
            assert "configured approvers" in payload["message"]
            assert approval_workflow.approver_user_ids[0] not in error
            assert payload["poll_interval_seconds"] > 0
            assert context["mcp_execution"] == "poll"
            assert context["poll_resource"] == {"server_id": "server", "tool": "read"}
            return
        assert context["mcp_execution"] == "inline"
        assert approved is True
        assert error == ""
        # Verify progress was reported
        assert mock_context.report_progress.called

    async def test_approval_with_webhook_policy(
        self, tool_config, approval_workflow, approval_request, approval_condition
    ):
        """Test approval with webhook policy (no channel or user)."""
        mock_db = create_mock_db_session()
        approval_workflow.channel = None
        approval_workflow.user = None
        approval_request.status = "approved"

        mock_config_result = AsyncMock()
        mock_config_result.scalars = MagicMock(
            return_value=MagicMock(first=MagicMock(return_value=tool_config))
        )

        mock_rules_result = MagicMock()
        mock_rules_result.scalars = MagicMock(return_value=iter([]))

        mock_workflow_result = AsyncMock()
        mock_workflow_result.scalar_one_or_none = MagicMock(
            return_value=approval_workflow
        )

        mock_approval_result = AsyncMock()
        mock_approval_result.scalar_one_or_none = MagicMock(
            return_value=approval_request
        )

        execute_calls = [
            mock_config_result,
            mock_rules_result,
            mock_workflow_result,
            mock_approval_result,
        ]
        mock_db.execute = AsyncMock(side_effect=execute_calls)

        mock_approval_service = AsyncMock()
        mock_approval_service.create_and_notify = AsyncMock(
            return_value=approval_request
        )

        with (
            patch(
                "preloop.models.db.session.get_async_db_session",
                return_value=mock_db,
            ),
            patch(
                "preloop.services.approval_service.ApprovalService",
                return_value=mock_approval_service,
            ),
            patch(
                "preloop.services.approval_helper.os.getenv",
                return_value="http://test",
            ),
        ):
            approved, error = await require_approval(
                tool_name="test_tool",
                tool_source="builtin",
                account_id="account_123",
                arguments={},
                ctx=None,
            )

        assert approved is True
        assert error == ""

    async def test_approval_with_user_policy(
        self, tool_config, approval_workflow, approval_request, approval_condition
    ):
        """Test approval with user policy (no channel)."""
        mock_db = create_mock_db_session()
        approval_workflow.channel = None
        approval_workflow.user = "john.doe"
        approval_request.status = "approved"

        mock_config_result = AsyncMock()
        mock_config_result.scalars = MagicMock(
            return_value=MagicMock(first=MagicMock(return_value=tool_config))
        )

        mock_rules_result = MagicMock()
        mock_rules_result.scalars = MagicMock(return_value=iter([]))

        mock_workflow_result = AsyncMock()
        mock_workflow_result.scalar_one_or_none = MagicMock(
            return_value=approval_workflow
        )

        mock_approval_result = AsyncMock()
        mock_approval_result.scalar_one_or_none = MagicMock(
            return_value=approval_request
        )

        execute_calls = [
            mock_config_result,
            mock_rules_result,
            mock_workflow_result,
            mock_approval_result,
        ]
        mock_db.execute = AsyncMock(side_effect=execute_calls)

        mock_approval_service = AsyncMock()
        mock_approval_service.create_and_notify = AsyncMock(
            return_value=approval_request
        )

        with (
            patch(
                "preloop.models.db.session.get_async_db_session",
                return_value=mock_db,
            ),
            patch(
                "preloop.services.approval_service.ApprovalService",
                return_value=mock_approval_service,
            ),
            patch(
                "preloop.services.approval_helper.os.getenv",
                return_value="http://test",
            ),
        ):
            approved, error = await require_approval(
                tool_name="test_tool",
                tool_source="mcp",
                account_id="account_123",
                arguments={},
                ctx=None,
            )

        assert approved is True
        assert error == ""


class TestRequireApprovalDeclined:
    """Test cases for declined approvals."""

    async def test_approval_declined_returns_false(
        self, tool_config, approval_workflow, approval_request, approval_condition
    ):
        """Test that declined approval denies execution."""
        mock_db = create_mock_db_session()
        approval_request.status = "declined"
        approval_request.approver_comment = "Not safe"

        mock_config_result = AsyncMock()
        mock_config_result.scalars = MagicMock(
            return_value=MagicMock(first=MagicMock(return_value=tool_config))
        )

        mock_rules_result = MagicMock()
        mock_rules_result.scalars = MagicMock(return_value=iter([]))

        mock_workflow_result = AsyncMock()
        mock_workflow_result.scalar_one_or_none = MagicMock(
            return_value=approval_workflow
        )

        mock_approval_result = AsyncMock()
        mock_approval_result.scalar_one_or_none = MagicMock(
            return_value=approval_request
        )

        execute_calls = [
            mock_config_result,
            mock_rules_result,
            mock_workflow_result,
            mock_approval_result,
        ]
        mock_db.execute = AsyncMock(side_effect=execute_calls)

        mock_approval_service = AsyncMock()
        mock_approval_service.create_and_notify = AsyncMock(
            return_value=approval_request
        )

        with (
            patch(
                "preloop.models.db.session.get_async_db_session",
                return_value=mock_db,
            ),
            patch(
                "preloop.services.approval_service.ApprovalService",
                return_value=mock_approval_service,
            ),
            patch(
                "preloop.services.approval_helper.os.getenv",
                return_value="http://test",
            ),
        ):
            approved, error = await require_approval(
                tool_name="test_tool",
                tool_source="builtin",
                account_id="account_123",
                arguments={},
                ctx=None,
            )

        assert approved is False
        assert "declined" in error.lower()
        assert "Not safe" in error

    async def test_approval_declined_without_comment(
        self, tool_config, approval_workflow, approval_request, approval_condition
    ):
        """Test declined approval without comment."""
        mock_db = create_mock_db_session()
        approval_request.status = "declined"
        approval_request.approver_comment = None

        mock_config_result = AsyncMock()
        mock_config_result.scalars = MagicMock(
            return_value=MagicMock(first=MagicMock(return_value=tool_config))
        )

        mock_rules_result = MagicMock()
        mock_rules_result.scalars = MagicMock(return_value=iter([]))

        mock_workflow_result = AsyncMock()
        mock_workflow_result.scalar_one_or_none = MagicMock(
            return_value=approval_workflow
        )

        mock_approval_result = AsyncMock()
        mock_approval_result.scalar_one_or_none = MagicMock(
            return_value=approval_request
        )

        execute_calls = [
            mock_config_result,
            mock_rules_result,
            mock_workflow_result,
            mock_approval_result,
        ]
        mock_db.execute = AsyncMock(side_effect=execute_calls)

        mock_approval_service = AsyncMock()
        mock_approval_service.create_and_notify = AsyncMock(
            return_value=approval_request
        )

        with (
            patch(
                "preloop.models.db.session.get_async_db_session",
                return_value=mock_db,
            ),
            patch(
                "preloop.services.approval_service.ApprovalService",
                return_value=mock_approval_service,
            ),
            patch(
                "preloop.services.approval_helper.os.getenv",
                return_value="http://test",
            ),
        ):
            approved, error = await require_approval(
                tool_name="test_tool",
                tool_source="builtin",
                account_id="account_123",
                arguments={},
                ctx=None,
            )

        assert approved is False
        assert "declined" in error.lower()


class TestRequireApprovalCancelled:
    """Test cases for cancelled approvals."""

    async def test_approval_cancelled_returns_false(
        self, tool_config, approval_workflow, approval_request, approval_condition
    ):
        """Test that cancelled approval denies execution."""
        mock_db = create_mock_db_session()
        approval_request.status = "cancelled"

        mock_config_result = AsyncMock()
        mock_config_result.scalars = MagicMock(
            return_value=MagicMock(first=MagicMock(return_value=tool_config))
        )

        mock_rules_result = MagicMock()
        mock_rules_result.scalars = MagicMock(return_value=iter([]))

        mock_workflow_result = AsyncMock()
        mock_workflow_result.scalar_one_or_none = MagicMock(
            return_value=approval_workflow
        )

        mock_approval_result = AsyncMock()
        mock_approval_result.scalar_one_or_none = MagicMock(
            return_value=approval_request
        )

        execute_calls = [
            mock_config_result,
            mock_rules_result,
            mock_workflow_result,
            mock_approval_result,
        ]
        mock_db.execute = AsyncMock(side_effect=execute_calls)

        mock_approval_service = AsyncMock()
        mock_approval_service.create_and_notify = AsyncMock(
            return_value=approval_request
        )

        with (
            patch(
                "preloop.models.db.session.get_async_db_session",
                return_value=mock_db,
            ),
            patch(
                "preloop.services.approval_service.ApprovalService",
                return_value=mock_approval_service,
            ),
            patch(
                "preloop.services.approval_helper.os.getenv",
                return_value="http://test",
            ),
        ):
            approved, error = await require_approval(
                tool_name="test_tool",
                tool_source="builtin",
                account_id="account_123",
                arguments={},
                ctx=None,
            )

        assert approved is False
        assert "cancelled" in error.lower()


class TestRequireApprovalTimeout:
    """Test cases for approval timeout."""

    async def test_approval_timeout_returns_false(
        self, tool_config, approval_workflow, approval_request, approval_condition
    ):
        """Test that approval timeout denies execution."""
        mock_db = create_mock_db_session()
        # Set short timeout
        approval_workflow.timeout_seconds = 1

        # Approval stays pending
        approval_request.status = "pending"

        mock_config_result = AsyncMock()
        mock_config_result.scalars = MagicMock(
            return_value=MagicMock(first=MagicMock(return_value=tool_config))
        )

        mock_rules_result = MagicMock()
        mock_rules_result.scalars = MagicMock(return_value=iter([]))

        mock_workflow_result = AsyncMock()
        mock_workflow_result.scalar_one_or_none = MagicMock(
            return_value=approval_workflow
        )

        # Each poll returns pending status
        mock_approval_result = AsyncMock()
        mock_approval_result.scalar_one_or_none = MagicMock(
            return_value=approval_request
        )

        # Need multiple approval results for polling loop
        execute_calls = [
            mock_config_result,  # First: get tool config
            mock_rules_result,  # Second: get approval condition
            mock_workflow_result,  # Third: get approval workflow
            mock_approval_result,  # Fourth: first poll
            mock_approval_result,  # Fifth: second poll
            mock_approval_result,  # Sixth: third poll
        ]
        mock_db.execute = AsyncMock(side_effect=execute_calls)

        mock_approval_service = AsyncMock()
        mock_approval_service.create_and_notify = AsyncMock(
            return_value=approval_request
        )
        from copy import copy

        expired = copy(approval_request)
        expired.status = "expired"
        mock_approval_service.expire_request = AsyncMock(return_value=expired)

        with (
            patch(
                "preloop.models.db.session.get_async_db_session",
                return_value=mock_db,
            ),
            patch(
                "preloop.services.approval_service.ApprovalService",
                return_value=mock_approval_service,
            ),
            patch(
                "preloop.services.approval_helper.os.getenv",
                return_value="http://test",
            ),
            patch(
                "preloop.services.approval_helper.asyncio.sleep",
                new_callable=AsyncMock,
            ),
        ):
            approved, error = await require_approval(
                tool_name="test_tool",
                tool_source="builtin",
                account_id="account_123",
                arguments={},
                ctx=None,
            )

        assert approved is False
        assert "timeout" in error.lower() or "expired" in error.lower()
        # Verify approval was marked as expired
        mock_approval_service.expire_request.assert_awaited_once()


class TestRequireApprovalEdgeCases:
    """Test edge cases and error handling."""

    async def test_approval_request_not_found_during_poll(
        self, tool_config, approval_workflow, approval_request, approval_condition
    ):
        """Test when approval request disappears during polling."""
        mock_db = create_mock_db_session()
        mock_config_result = AsyncMock()
        mock_config_result.scalars = MagicMock(
            return_value=MagicMock(first=MagicMock(return_value=tool_config))
        )

        mock_rules_result = MagicMock()
        mock_rules_result.scalars = MagicMock(return_value=iter([]))

        mock_workflow_result = AsyncMock()
        mock_workflow_result.scalar_one_or_none = MagicMock(
            return_value=approval_workflow
        )

        # First poll returns None (request not found)
        mock_approval_result = AsyncMock()
        mock_approval_result.scalar_one_or_none = MagicMock(return_value=None)

        execute_calls = [
            mock_config_result,
            mock_rules_result,
            mock_workflow_result,
            mock_approval_result,
        ]
        mock_db.execute = AsyncMock(side_effect=execute_calls)

        mock_approval_service = AsyncMock()
        mock_approval_service.create_and_notify = AsyncMock(
            return_value=approval_request
        )

        with (
            patch(
                "preloop.models.db.session.get_async_db_session",
                return_value=mock_db,
            ),
            patch(
                "preloop.services.approval_service.ApprovalService",
                return_value=mock_approval_service,
            ),
            patch(
                "preloop.services.approval_helper.os.getenv",
                return_value="http://test",
            ),
        ):
            approved, error = await require_approval(
                tool_name="test_tool",
                tool_source="builtin",
                account_id="account_123",
                arguments={},
                ctx=None,
            )

        assert approved is False
        assert "not found" in error.lower()

    async def test_unexpected_approval_status(
        self, tool_config, approval_workflow, approval_request, approval_condition
    ):
        """Test handling unexpected approval status."""
        mock_db = create_mock_db_session()
        # Change status to "approved" on second poll to exit the loop
        # This simulates what happens when status eventually resolves
        approval_request_pending = MagicMock()
        approval_request_pending.id = approval_request.id
        approval_request_pending.status = "unknown_status"

        approval_request_resolved = MagicMock()
        approval_request_resolved.id = approval_request.id
        approval_request_resolved.status = "weird_status"  # Still not a valid status
        approval_request_resolved.approver_comment = None

        mock_config_result = MagicMock()
        mock_config_result.scalars = MagicMock(
            return_value=MagicMock(first=MagicMock(return_value=tool_config))
        )

        mock_rules_result = MagicMock()
        mock_rules_result.scalars = MagicMock(return_value=iter([]))

        mock_workflow_result = MagicMock()
        mock_workflow_result.scalar_one_or_none = MagicMock(
            return_value=approval_workflow
        )

        # First poll returns unknown_status (loop continues)
        mock_approval_result1 = MagicMock()
        mock_approval_result1.scalar_one_or_none = MagicMock(
            return_value=approval_request_pending
        )

        # Second poll returns weird_status (still not approved/declined/cancelled)
        # To make the loop exit, let's have it return "approved" but then check fails
        mock_approval_result2 = MagicMock()
        mock_approval_result2.scalar_one_or_none = MagicMock(
            return_value=approval_request_resolved
        )

        # Provide enough execute calls for config, condition, policy, and multiple polls
        execute_calls = [
            mock_config_result,  # get tool config
            mock_rules_result,  # get approval condition
            mock_workflow_result,  # get approval workflow
            mock_approval_result1,  # first poll - unknown_status
        ]
        mock_db.execute = AsyncMock(side_effect=execute_calls)

        mock_approval_service = AsyncMock()
        mock_approval_service.create_and_notify = AsyncMock(
            return_value=approval_request_pending
        )

        with (
            patch(
                "preloop.models.db.session.get_async_db_session",
                return_value=mock_db,
            ),
            patch(
                "preloop.services.approval_service.ApprovalService",
                return_value=mock_approval_service,
            ),
            patch(
                "preloop.services.approval_helper.os.getenv",
                return_value="http://test",
            ),
        ):
            # The mock will run out of side effects, causing an exception
            # This triggers the fail-open error handler
            approved, error = await require_approval(
                tool_name="test_tool",
                tool_source="builtin",
                account_id="account_123",
                arguments={},
                ctx=None,
            )

        # When polling encounters an error (mock runs out), it returns error
        assert approved is False
        assert "error" in error.lower() or "stopasynciteration" in error.lower()

    async def test_approval_service_creation_error(
        self, tool_config, approval_workflow, approval_condition
    ):
        """Test error during approval request creation."""
        mock_db = create_mock_db_session()
        mock_config_result = AsyncMock()
        mock_config_result.scalars = MagicMock(
            return_value=MagicMock(first=MagicMock(return_value=tool_config))
        )

        mock_rules_result = MagicMock()
        mock_rules_result.scalars = MagicMock(return_value=iter([]))

        mock_workflow_result = AsyncMock()
        mock_workflow_result.scalar_one_or_none = MagicMock(
            return_value=approval_workflow
        )

        mock_db.execute = AsyncMock(
            side_effect=[mock_config_result, mock_rules_result, mock_workflow_result]
        )

        # Approval service raises error
        mock_approval_service = AsyncMock()
        mock_approval_service.create_and_notify = AsyncMock(
            side_effect=Exception("Service error")
        )

        with (
            patch(
                "preloop.models.db.session.get_async_db_session",
                return_value=mock_db,
            ),
            patch(
                "preloop.services.approval_service.ApprovalService",
                return_value=mock_approval_service,
            ),
            patch(
                "preloop.services.approval_helper.os.getenv",
                return_value="http://test",
            ),
        ):
            approved, error = await require_approval(
                tool_name="test_tool",
                tool_source="builtin",
                account_id="account_123",
                arguments={},
                ctx=None,
            )

        assert approved is False
        assert "error" in error.lower()

    async def test_database_error_fails_closed(self):
        """Database errors must fail CLOSED (block execution).

        A tool gated behind require_approval must never run un-approved just
        because the approval check hit an infrastructure error.
        """
        mock_db = create_mock_db_session()
        # Simulate database error
        mock_db.execute = AsyncMock(side_effect=Exception("Database error"))

        with patch(
            "preloop.models.db.session.get_async_db_session",
            return_value=mock_db,
        ):
            approved, error = await require_approval(
                tool_name="test_tool",
                tool_source="builtin",
                account_id="account_123",
                arguments={},
                ctx=None,
            )

        # Should fail closed
        assert approved is False
        assert error != ""


class TestRequireApprovalProgressReporting:
    """Test progress reporting via Context."""

    @pytest.mark.parametrize("explicit_context", [True, False])
    async def test_progress_report_on_initial_notification(
        self,
        tool_config,
        approval_workflow,
        approval_request,
        approval_condition,
        mock_context,
        explicit_context: bool,
    ) -> None:
        """Send increasing progress while waiting, including for long windows."""
        mock_db = create_mock_db_session()
        approval_request.status = "approved"
        approval_workflow.timeout_seconds = 3600

        mock_config_result = AsyncMock()
        mock_config_result.scalars = MagicMock(
            return_value=MagicMock(first=MagicMock(return_value=tool_config))
        )

        mock_rules_result = MagicMock()
        mock_rules_result.scalars = MagicMock(return_value=iter([]))

        mock_workflow_result = AsyncMock()
        mock_workflow_result.scalar_one_or_none = MagicMock(
            return_value=approval_workflow
        )

        mock_approval_result = AsyncMock()
        mock_approval_result.scalar_one_or_none = MagicMock(
            return_value=approval_request
        )

        pending_result = MagicMock()
        pending_result.scalar_one_or_none.return_value = MagicMock(status="pending")
        execute_calls = [
            mock_config_result,
            mock_rules_result,
            mock_workflow_result,
            *[pending_result] * 6,
            mock_approval_result,
        ]
        mock_db.execute = AsyncMock(side_effect=execute_calls)

        mock_approval_service = AsyncMock()
        mock_approval_service.create_and_notify = AsyncMock(
            return_value=approval_request
        )

        with (
            patch(
                "preloop.services.approval_helper.asyncio.sleep", new_callable=AsyncMock
            ),
            patch("fastmcp.server.dependencies.get_context", return_value=mock_context),
            patch(
                "preloop.models.db.session.get_async_db_session",
                return_value=mock_db,
            ),
            patch(
                "preloop.services.approval_service.ApprovalService",
                return_value=mock_approval_service,
            ),
            patch(
                "preloop.services.approval_helper.os.getenv",
                return_value="http://test",
            ),
        ):
            approved, error = await require_approval(
                tool_name="test_tool",
                tool_source="mcp",
                account_id="account_123",
                arguments={},
                ctx=mock_context if explicit_context else None,
            )

        assert approved is True
        reports = mock_context.report_progress.await_args_list
        assert len(reports) == 3
        assert 0 < reports[1].kwargs["progress"] < reports[2].kwargs["progress"]
        message = mock_context.report_progress.await_args_list[0].kwargs["message"]
        assert (
            message
            == f"Waiting for approval in Preloop: http://test/console/approval/{approval_request.id}"
        )
        mock_context.session.send_progress_notification.assert_not_awaited()

    async def test_progress_report_error_handling(
        self,
        tool_config,
        approval_workflow,
        approval_request,
        approval_condition,
        mock_context,
    ):
        """Test that progress reporting errors don't break approval flow."""
        mock_db = create_mock_db_session()
        # Make progress reporting fail
        mock_context.report_progress = AsyncMock(
            side_effect=Exception("Progress error")
        )

        approval_request.status = "approved"

        mock_config_result = AsyncMock()
        mock_config_result.scalars = MagicMock(
            return_value=MagicMock(first=MagicMock(return_value=tool_config))
        )

        mock_rules_result = MagicMock()
        mock_rules_result.scalars = MagicMock(return_value=iter([]))

        mock_workflow_result = AsyncMock()
        mock_workflow_result.scalar_one_or_none = MagicMock(
            return_value=approval_workflow
        )

        mock_approval_result = AsyncMock()
        mock_approval_result.scalar_one_or_none = MagicMock(
            return_value=approval_request
        )

        execute_calls = [
            mock_config_result,
            mock_rules_result,
            mock_workflow_result,
            mock_approval_result,
        ]
        mock_db.execute = AsyncMock(side_effect=execute_calls)

        mock_approval_service = AsyncMock()
        mock_approval_service.create_and_notify = AsyncMock(
            return_value=approval_request
        )

        with (
            patch(
                "preloop.models.db.session.get_async_db_session",
                return_value=mock_db,
            ),
            patch(
                "preloop.services.approval_service.ApprovalService",
                return_value=mock_approval_service,
            ),
            patch(
                "preloop.services.approval_helper.os.getenv",
                return_value="http://test",
            ),
        ):
            # Should not raise exception despite progress errors
            approved, error = await require_approval(
                tool_name="test_tool",
                tool_source="mcp",
                account_id="account_123",
                arguments={},
                ctx=mock_context,
            )

        # Approval should still succeed
        assert approved is True
        assert error == ""

    async def test_progress_report_without_context(
        self, tool_config, approval_workflow, approval_request, approval_condition
    ):
        """Test approval flow works without Context (no progress reporting)."""
        mock_db = create_mock_db_session()
        approval_request.status = "approved"

        mock_config_result = AsyncMock()
        mock_config_result.scalars = MagicMock(
            return_value=MagicMock(first=MagicMock(return_value=tool_config))
        )

        mock_rules_result = MagicMock()
        mock_rules_result.scalars = MagicMock(return_value=iter([]))

        mock_workflow_result = AsyncMock()
        mock_workflow_result.scalar_one_or_none = MagicMock(
            return_value=approval_workflow
        )

        mock_approval_result = AsyncMock()
        mock_approval_result.scalar_one_or_none = MagicMock(
            return_value=approval_request
        )

        execute_calls = [
            mock_config_result,
            mock_rules_result,
            mock_workflow_result,
            mock_approval_result,
        ]
        mock_db.execute = AsyncMock(side_effect=execute_calls)

        mock_approval_service = AsyncMock()
        mock_approval_service.create_and_notify = AsyncMock(
            return_value=approval_request
        )

        with (
            patch(
                "preloop.models.db.session.get_async_db_session",
                return_value=mock_db,
            ),
            patch(
                "preloop.services.approval_service.ApprovalService",
                return_value=mock_approval_service,
            ),
            patch(
                "preloop.services.approval_helper.os.getenv",
                return_value="http://test",
            ),
        ):
            # Call without context
            approved, error = await require_approval(
                tool_name="test_tool",
                tool_source="mcp",
                account_id="account_123",
                arguments={},
                ctx=None,
            )

        assert approved is True
        assert error == ""

    async def test_progress_token_error_handling(
        self,
        tool_config,
        approval_workflow,
        approval_request,
        approval_condition,
        mock_context,
    ):
        """Test handling error when getting progressToken."""
        mock_db = create_mock_db_session()
        # Make progressToken access raise error
        mock_context.request_context.meta = MagicMock()
        mock_context.request_context.meta.get.side_effect = RuntimeError("Token error")

        approval_request.status = "approved"

        mock_config_result = AsyncMock()
        mock_config_result.scalars = MagicMock(
            return_value=MagicMock(first=MagicMock(return_value=tool_config))
        )

        mock_rules_result = MagicMock()
        mock_rules_result.scalars = MagicMock(return_value=iter([]))

        mock_workflow_result = AsyncMock()
        mock_workflow_result.scalar_one_or_none = MagicMock(
            return_value=approval_workflow
        )

        mock_approval_result = AsyncMock()
        mock_approval_result.scalar_one_or_none = MagicMock(
            return_value=approval_request
        )

        execute_calls = [
            mock_config_result,
            mock_rules_result,
            mock_workflow_result,
            mock_approval_result,
        ]
        mock_db.execute = AsyncMock(side_effect=execute_calls)

        mock_approval_service = AsyncMock()
        mock_approval_service.create_and_notify = AsyncMock(
            return_value=approval_request
        )

        with (
            patch(
                "preloop.models.db.session.get_async_db_session",
                return_value=mock_db,
            ),
            patch(
                "preloop.services.approval_service.ApprovalService",
                return_value=mock_approval_service,
            ),
            patch(
                "preloop.services.approval_helper.os.getenv",
                return_value="http://test",
            ),
        ):
            # Should not raise exception despite token error
            approved, error = await require_approval(
                tool_name="test_tool",
                tool_source="mcp",
                account_id="account_123",
                arguments={},
                ctx=mock_context,
            )

        # Approval should still succeed
        assert approved is True
        assert error == ""


async def test_in_band_context_lookup_failure_logs_exception_class(caplog):
    """Context lookup is best-effort; log the exception class."""
    from preloop.services.approval_helper import _session_context_for_in_band

    with patch(
        "preloop.services.dynamic_fastmcp_http.get_current_user_context",
        side_effect=RuntimeError("no request context"),
    ):
        ctx = _session_context_for_in_band()
    assert ctx.runtime_session_id is None
    assert ctx.managed_agent_id is None
    assert ctx.user_id is None
    assert "Error getting current user context" in caplog.text
    assert "RuntimeError" in caplog.text
    assert "no request context" not in caplog.text


class TestHumanItemWaitLoopStamp:
    """The server-side wait loop stamps a human item's poll time."""

    async def test_loop_stamps_every_15_seconds_of_its_clock(
        self, tool_config, approval_workflow, approval_request
    ) -> None:
        """Drive the real loop with a fake clock; stamps land at 0, 16 and 32 s.

        The loop's clock is its ``elapsed`` counter, advanced by 2 s per
        patched ``asyncio.sleep``. Each stamp goes through
        ``_stamp_item_poll`` to ``crud.human_items.stamp_polled``.
        """
        mock_db = create_mock_db_session()
        approval_workflow.timeout_seconds = 40
        approval_request.status = "pending"

        config_result = AsyncMock()
        config_result.scalars = MagicMock(
            return_value=MagicMock(first=MagicMock(return_value=tool_config))
        )
        rules_result = MagicMock()
        rules_result.scalars = MagicMock(return_value=iter([]))
        workflow_result = AsyncMock()
        workflow_result.scalar_one_or_none = MagicMock(return_value=approval_workflow)
        poll_result = AsyncMock()
        poll_result.scalar_one_or_none = MagicMock(return_value=approval_request)
        setup = [config_result, rules_result, workflow_result]
        mock_db.execute = AsyncMock(
            side_effect=lambda *a, **k: setup.pop(0) if setup else poll_result
        )
        mock_db.run_sync = AsyncMock(side_effect=lambda fn: fn(MagicMock()))

        service = AsyncMock()
        service.create_and_notify = AsyncMock(return_value=approval_request)
        expired = MagicMock(status="expired", id=approval_request.id)
        service.expire_request = AsyncMock(return_value=expired)

        clock = {"now": 0.0}
        stamped_at: list[float] = []

        async def fake_sleep(seconds: float) -> None:
            clock["now"] += seconds

        def stamp_polled(_db: object, *, request_id: object, now: object) -> None:
            assert request_id == approval_request.id
            stamped_at.append(clock["now"])

        with (
            patch(
                "preloop.models.db.session.get_async_db_session",
                return_value=mock_db,
            ),
            patch(
                "preloop.services.approval_service.ApprovalService",
                return_value=service,
            ),
            patch(
                "preloop.services.approval_helper.os.getenv",
                side_effect=lambda key, default=None: (
                    "http://test" if "URL" in key else os.environ.get(key, default)
                ),
            ),
            patch("preloop.services.approval_helper.asyncio.sleep", fake_sleep),
            patch(
                "preloop.models.crud.human_items.set_item_fields",
                return_value=None,
            ),
            patch(
                "preloop.models.crud.human_items.stamp_polled",
                side_effect=stamp_polled,
            ),
            # The question outlives the wait: it is kept open, and at the
            # end of the window only the wait is marked as over.
            patch(
                "preloop.models.crud.approval_request.keep_question_open",
                AsyncMock(return_value=datetime(2027, 1, 2)),
            ),
            patch(
                "preloop.models.crud.approval_request.mark_wait_ended",
                AsyncMock(return_value=approval_request),
            ) as wait_ended,
        ):
            approved, _error = await require_approval(
                tool_name="ask_user",
                tool_source="builtin",
                account_id="account_123",
                arguments={},
                ctx=None,
                item_columns={"item_kind": "answer"},
            )

        assert approved is False, _error
        # The wait is over at 40 s; the question is not, so nothing expires.
        service.expire_request.assert_not_awaited()
        assert json.loads(_error)["status"] == "question_open"
        wait_ended.assert_awaited_once()
        assert stamped_at == [0.0, 16.0, 32.0]
