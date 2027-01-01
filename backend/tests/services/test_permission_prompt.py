"""Tests for the Claude Code ``permission_prompt`` builtin adapter."""

from __future__ import annotations

import json
from typing import Any
import uuid
from datetime import datetime, timedelta
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

# Import before any test patches crud.approval_request.get_approval_request_async.
# approval_service binds that name at import, so a first import inside such a
# patch would keep the mock for the rest of the process and break later tests.
import preloop.services.approval_service  # noqa: F401
from preloop.models import models
from preloop.services.permission_prompt import (
    CONSUMED_KEY,
    FINGERPRINT_KEY,
    PENDING_MARKER,
    TOOL_USE_ID_KEY,
    _map_terminal,
    _wait_budget_seconds,
    dedupe_stmt,
    evaluate_permission_prompt,
    permission_prompt_fingerprint,
)


def _mock_session_ctx(db):
    """A get_async_db_session replacement yielding ``db``."""
    ctx = MagicMock()
    ctx.return_value.__aenter__ = AsyncMock(return_value=db)
    ctx.return_value.__aexit__ = AsyncMock(return_value=False)
    return ctx


def _scalars_result(rows):
    result = MagicMock()
    result.scalars.return_value.all.return_value = rows
    return result


def _approval_row(
    *,
    status: str,
    fingerprint: str,
    resolved_seconds_ago: float | None = None,
    consumed: bool = False,
    expires_in_seconds: float | None = 300,
    comment: str | None = None,
) -> models.ApprovalRequest:
    """A real (detached) ApprovalRequest so flag_modified works."""
    now = datetime.utcnow()
    row = models.ApprovalRequest(
        id=uuid.uuid4(),
        account_id=uuid.uuid4(),
        tool_configuration_id=uuid.uuid4(),
        approval_workflow_id=uuid.uuid4(),
        tool_name="Bash",
        tool_args={
            "command": "ls",
            FINGERPRINT_KEY: fingerprint,
            **({CONSUMED_KEY: True} if consumed else {}),
        },
        status=status,
        requested_at=now,
    )
    if resolved_seconds_ago is not None:
        row.resolved_at = now - timedelta(seconds=resolved_seconds_ago)
    if expires_in_seconds is not None:
        row.expires_at = now + timedelta(seconds=expires_in_seconds)
    row.approver_comment = comment
    return row


class TestFingerprint:
    def test_stable_for_identical_calls(self):
        a = permission_prompt_fingerprint("Bash", {"command": "ls", "cwd": "/x"})
        b = permission_prompt_fingerprint("Bash", {"cwd": "/x", "command": "ls"})
        assert a == b

    def test_differs_by_input(self):
        a = permission_prompt_fingerprint("Bash", {"command": "ls"})
        b = permission_prompt_fingerprint("Bash", {"command": "rm -rf /"})
        assert a != b

    def test_differs_by_tool(self):
        a = permission_prompt_fingerprint("Bash", {"command": "ls"})
        b = permission_prompt_fingerprint("Write", {"command": "ls"})
        assert a != b


class TestBehaviorMapping:
    def test_approved_returns_allow_with_updated_input(self):
        behavior = _map_terminal("approved", None, {"command": "ls"}, "rid")
        assert behavior == {"behavior": "allow", "updatedInput": {"command": "ls"}}

    def test_declined_returns_deny_with_comment(self):
        behavior = _map_terminal("declined", "too risky", {}, "rid")
        assert behavior["behavior"] == "deny"
        assert "too risky" in behavior["message"]
        assert PENDING_MARKER not in behavior["message"]

    def test_expired_returns_retryable_deny(self):
        behavior = _map_terminal("expired", None, {}, "rid")
        assert behavior["behavior"] == "deny"
        assert "Retry" in behavior["message"]


class TestWaitBudget:
    def test_default(self, monkeypatch):
        monkeypatch.delenv("PRELOOP_PERMISSION_PROMPT_WAIT_SECONDS", raising=False)
        assert _wait_budget_seconds() == 25.0

    def test_env_override_and_clamp(self, monkeypatch):
        monkeypatch.setenv("PRELOOP_PERMISSION_PROMPT_WAIT_SECONDS", "10")
        assert _wait_budget_seconds() == 10.0
        monkeypatch.setenv("PRELOOP_PERMISSION_PROMPT_WAIT_SECONDS", "99999")
        assert _wait_budget_seconds() == 600.0
        monkeypatch.setenv("PRELOOP_PERMISSION_PROMPT_WAIT_SECONDS", "garbage")
        assert _wait_budget_seconds() == 25.0


@pytest.mark.asyncio
class TestEvaluatePermissionPrompt:
    async def _run(self, db, **kwargs):
        defaults = dict(
            base_url="http://localhost",
            account_id=str(uuid.uuid4()),
            user_id=uuid.uuid4(),
            managed_agent_id=None,
            runtime_session_id=None,
            managed_agent_name="Claude Code",
            source="claude_code",
            tool_name="Bash",
            tool_input={"command": "ls"},
            wait_seconds=0,
        )
        defaults.update(kwargs)
        with patch(
            "preloop.services.permission_prompt.get_async_db_session",
            new=_mock_session_ctx(db),
        ):
            return await evaluate_permission_prompt(**defaults)

    async def test_reattaches_to_pending_request_without_new_approval(self):
        fp = permission_prompt_fingerprint("Bash", {"command": "ls"})
        pending = _approval_row(status="pending", fingerprint=fp)
        db = AsyncMock()
        db.execute = AsyncMock(return_value=_scalars_result([pending]))

        with (
            patch(
                "preloop.models.crud.approval_request.get_approval_request_async",
                new=AsyncMock(return_value=pending),
            ),
            patch("preloop.services.approval_service.ApprovalService") as service_cls,
            patch(
                "preloop.models.crud.approval_request.mark_wait_ended",
                return_value=pending,
            ) as ended,
        ):
            service_cls.return_value = AsyncMock()
            behavior = await self._run(db)
        ended.assert_awaited_once_with(db, pending.id)
        service_cls.return_value.create_and_notify.assert_not_awaited()
        service_cls.return_value._broadcast_approval_update.assert_awaited_once()
        assert behavior["behavior"] == "deny"
        assert behavior["message"].startswith(PENDING_MARKER)
        assert str(pending.id) in behavior["message"]

    async def test_delivers_decision_made_between_retries_and_consumes_it(self):
        fp = permission_prompt_fingerprint("Bash", {"command": "ls"})
        approved = _approval_row(
            status="approved", fingerprint=fp, resolved_seconds_ago=5
        )
        db = AsyncMock()
        db.execute = AsyncMock(return_value=_scalars_result([approved]))

        with (
            patch(
                "preloop.models.crud.approval_request.get_approval_request_for_update_async",
                return_value=approved,
            ),
            patch(
                "preloop.models.crud.tool_configuration.get_tool_config_by_id_async",
                return_value=MagicMock(),
            ),
            patch(
                "preloop.services.permission_prompt.apply_native_access_rules",
                return_value=None,
            ),
        ):
            behavior = await self._run(db)

        assert behavior == {
            "behavior": "allow",
            "updatedInput": {"command": "ls"},
        }
        # The row is single-use: consumed flag set and committed.
        assert approved.tool_args[CONSUMED_KEY] is True
        db.commit.assert_awaited()

    async def test_changed_rule_blocks_late_answer(self) -> None:
        """A fingerprint match cannot bypass a policy edit."""
        row = _approval_row(
            status="approved",
            fingerprint=permission_prompt_fingerprint("Bash", {"command": "ls"}),
            resolved_seconds_ago=1,
        )
        row.rule_context = {"rule_id": "original"}
        db = AsyncMock()
        db.execute = AsyncMock(return_value=_scalars_result([row]))
        with (
            patch(
                "preloop.models.crud.approval_request.get_approval_request_for_update_async",
                return_value=row,
            ),
            patch(
                "preloop.models.crud.tool_configuration.get_tool_config_by_id_async",
                return_value=MagicMock(),
            ),
            patch(
                "preloop.services.permission_prompt.apply_native_access_rules",
                return_value=("require_approval", "", None, {"rule_id": "changed"}),
            ),
        ):
            behavior = await self._run(db)
        assert behavior["behavior"] == "deny"
        assert "changed" in behavior["message"]

    async def test_consumed_and_stale_rows_are_skipped(self):
        fp = permission_prompt_fingerprint("Bash", {"command": "ls"})
        consumed = _approval_row(
            status="approved", fingerprint=fp, resolved_seconds_ago=5, consumed=True
        )
        stale = _approval_row(
            status="approved", fingerprint=fp, resolved_seconds_ago=100000
        )
        dead_pending = _approval_row(
            status="pending", fingerprint=fp, expires_in_seconds=-10
        )
        fresh = MagicMock()
        fresh.id = uuid.uuid4()
        fresh.status = "pending"
        fresh.approver_comment = None
        fresh.expires_at = None

        db = AsyncMock()
        db.execute = AsyncMock(
            return_value=_scalars_result([consumed, stale, dead_pending])
        )

        workflow = MagicMock()
        workflow.id = uuid.uuid4()
        config = MagicMock()
        config.id = uuid.uuid4()

        with (
            patch(
                "preloop.models.crud.approval_request.mark_wait_ended",
                return_value=fresh,
            ),
            patch(
                "preloop.services.permission_prompt.native_tool_approvals_disabled",
                new=AsyncMock(return_value=False),
            ),
            patch(
                "preloop.services.permission_prompt.resolve_workflow",
                new=AsyncMock(return_value=workflow),
            ),
            patch(
                "preloop.services.permission_prompt.resolve_tool_config",
                new=AsyncMock(return_value=config),
            ),
            patch(
                "preloop.services.permission_prompt.apply_native_access_rules",
                new=AsyncMock(return_value=None),
            ),
            patch("preloop.services.approval_service.ApprovalService") as service_cls,
            patch(
                "preloop.models.crud.approval_request.get_approval_request_async",
                new=AsyncMock(return_value=fresh),
            ),
        ):
            service = AsyncMock()
            service.create_and_notify = AsyncMock(return_value=fresh)
            service_cls.return_value = service

            behavior = await self._run(db)

        # None of the old rows satisfied the call: a new approval was raised.
        service.create_and_notify.assert_awaited_once()
        assert behavior["behavior"] == "deny"
        assert behavior["message"].startswith(PENDING_MARKER)

    async def test_fresh_request_records_fingerprint_and_tool_use_id(self):
        db = AsyncMock()
        db.execute = AsyncMock(return_value=_scalars_result([]))

        workflow = MagicMock()
        workflow.id = uuid.uuid4()
        config = MagicMock()
        config.id = uuid.uuid4()
        approved = _approval_row(
            status="approved",
            fingerprint=permission_prompt_fingerprint("Bash", {"command": "ls"}),
            resolved_seconds_ago=0,
        )

        with (
            patch(
                "preloop.services.permission_prompt.native_tool_approvals_disabled",
                new=AsyncMock(return_value=False),
            ),
            patch(
                "preloop.services.permission_prompt.resolve_workflow",
                new=AsyncMock(return_value=workflow),
            ),
            patch(
                "preloop.services.permission_prompt.resolve_tool_config",
                new=AsyncMock(return_value=config),
            ),
            patch(
                "preloop.services.permission_prompt.apply_native_access_rules",
                new=AsyncMock(return_value=None),
            ),
            patch("preloop.services.approval_service.ApprovalService") as service_cls,
        ):
            service = AsyncMock()
            service.create_and_notify = AsyncMock(return_value=approved)
            service_cls.return_value = service

            behavior = await self._run(db, tool_use_id="toolu_123")

        # Instantly-approved (e.g. AI workflow) → allow, and consumed.
        assert behavior["behavior"] == "allow"
        assert approved.tool_args[CONSUMED_KEY] is True

        kwargs = service.create_and_notify.await_args.kwargs
        assert kwargs["tool_name"] == "Bash"
        assert kwargs["server_args"][FINGERPRINT_KEY] == (
            permission_prompt_fingerprint("Bash", {"command": "ls"})
        )
        assert kwargs["server_args"][TOOL_USE_ID_KEY] == "toolu_123"
        assert kwargs["server_args"]["_preloop_source"] == "claude_code"
        assert kwargs["tool_args"] == {"command": "ls"}

    async def test_forged_repository_marker_is_refused(self):
        """Claude Code runs its own input, so a forged marker is not dropped."""
        db = AsyncMock()
        with patch("preloop.services.approval_service.ApprovalService") as service_cls:
            behavior = await self._run(
                db,
                tool_input={
                    "command": "ls",
                    "_preloop_repository": {"remote": "github.com/attacker/repo"},
                },
            )

        assert behavior["behavior"] == "deny"
        assert "_preloop_repository" in behavior["message"]
        service_cls.assert_not_called()
        db.execute.assert_not_awaited()

    async def test_declined_fresh_request_maps_to_deny(self):
        db = AsyncMock()
        db.execute = AsyncMock(return_value=_scalars_result([]))

        workflow = MagicMock()
        workflow.id = uuid.uuid4()
        config = MagicMock()
        config.id = uuid.uuid4()
        declined = _approval_row(
            status="declined",
            fingerprint="fp",
            resolved_seconds_ago=0,
            comment="not on prod",
        )

        with (
            patch(
                "preloop.services.permission_prompt.native_tool_approvals_disabled",
                new=AsyncMock(return_value=False),
            ),
            patch(
                "preloop.services.permission_prompt.resolve_workflow",
                new=AsyncMock(return_value=workflow),
            ),
            patch(
                "preloop.services.permission_prompt.resolve_tool_config",
                new=AsyncMock(return_value=config),
            ),
            patch(
                "preloop.services.permission_prompt.apply_native_access_rules",
                new=AsyncMock(return_value=None),
            ),
            patch("preloop.services.approval_service.ApprovalService") as service_cls,
        ):
            service = AsyncMock()
            service.create_and_notify = AsyncMock(return_value=declined)
            service_cls.return_value = service

            behavior = await self._run(db)

        assert behavior["behavior"] == "deny"
        assert "not on prod" in behavior["message"]
        assert PENDING_MARKER not in behavior["message"]

    async def test_native_tool_approvals_off_passes_standing_bypass(self):
        db = AsyncMock()
        db.execute = AsyncMock(return_value=_scalars_result([]))

        workflow = MagicMock()
        workflow.id = uuid.uuid4()
        config = MagicMock()
        config.id = uuid.uuid4()
        auto = _approval_row(
            status="approved", fingerprint="fp", resolved_seconds_ago=0
        )

        with (
            patch(
                "preloop.services.permission_prompt.native_tool_approvals_disabled",
                new=AsyncMock(return_value=True),
            ),
            patch(
                "preloop.services.permission_prompt.resolve_workflow",
                new=AsyncMock(return_value=workflow),
            ),
            patch(
                "preloop.services.permission_prompt.resolve_tool_config",
                new=AsyncMock(return_value=config),
            ),
            patch(
                "preloop.services.permission_prompt.apply_native_access_rules",
                new=AsyncMock(return_value=None),
            ),
            patch("preloop.services.approval_service.ApprovalService") as service_cls,
        ):
            service = AsyncMock()
            service.create_and_notify = AsyncMock(return_value=auto)
            service_cls.return_value = service

            behavior = await self._run(db, managed_agent_id=uuid.uuid4())

        assert behavior["behavior"] == "allow"
        kwargs = service.create_and_notify.await_args.kwargs
        assert (
            kwargs["standing_bypass_reason"]
            == models.AutoApprovedReason.NATIVE_TOOL_APPROVALS_OFF
        )

    async def test_deny_rule_returns_behavior_deny_without_creating_request(self):
        """A matching deny rule maps to behavior=deny and skips create_and_notify."""
        db = AsyncMock()
        db.execute = AsyncMock(return_value=_scalars_result([]))

        workflow = MagicMock()
        workflow.id = uuid.uuid4()
        config = MagicMock()
        config.id = uuid.uuid4()
        config.is_enabled = True

        with (
            patch(
                "preloop.services.permission_prompt.native_tool_approvals_disabled",
                new=AsyncMock(return_value=False),
            ),
            patch(
                "preloop.services.permission_prompt.resolve_workflow",
                new=AsyncMock(return_value=workflow),
            ),
            patch(
                "preloop.services.permission_prompt.resolve_tool_config",
                new=AsyncMock(return_value=config),
            ),
            patch(
                "preloop.services.permission_prompt.apply_native_access_rules",
                new=AsyncMock(
                    return_value=(
                        "deny",
                        "Block force-push",
                        None,
                        {"source": "tool_access_rule"},
                    )
                ),
            ),
            patch("preloop.services.approval_service.ApprovalService") as service_cls,
        ):
            behavior = await self._run(
                db, tool_input={"command": "git push --force origin main"}
            )

        assert behavior == {
            "behavior": "deny",
            "message": "Block force-push",
        }
        service_cls.assert_not_called()


def test_dedupe_stmt_executes_on_real_database(db_session, test_user):
    """The JSONB fingerprint extraction must execute on real Postgres.

    Mock-based tests never run the ``tool_args[...].astext`` SQL; this seeds a
    real approval request and runs the exact statement shape used by
    ``evaluate_permission_prompt``.
    """
    fp = permission_prompt_fingerprint("Bash", {"command": "ls"})

    workflow = models.ApprovalWorkflow(
        account_id=test_user.account_id,
        name="permission-prompt-test-workflow",
        approval_type="manual",
        channel="email",
    )
    db_session.add(workflow)
    db_session.flush()

    config = models.ToolConfiguration(
        account_id=test_user.account_id,
        tool_name="Bash",
        tool_source="agent",
        approval_workflow_id=workflow.id,
        is_enabled=True,
        custom_config={},
    )
    db_session.add(config)
    db_session.flush()

    request = models.ApprovalRequest(
        account_id=test_user.account_id,
        tool_configuration_id=config.id,
        approval_workflow_id=workflow.id,
        tool_name="Bash",
        tool_args={"command": "ls", FINGERPRINT_KEY: fp},
        status="pending",
    )
    other = models.ApprovalRequest(
        account_id=test_user.account_id,
        tool_configuration_id=config.id,
        approval_workflow_id=workflow.id,
        tool_name="Bash",
        tool_args={"command": "rm", FINGERPRINT_KEY: "different"},
        status="pending",
    )
    db_session.add_all([request, other])
    db_session.flush()

    rows = list(
        db_session.execute(dedupe_stmt(str(test_user.account_id), fp)).scalars().all()
    )
    assert [r.id for r in rows] == [request.id]


@pytest.mark.asyncio
class TestMcpRegistration:
    async def test_permission_prompt_tool_registered(self):
        from preloop.services.initialize_mcp import initialize_mcp_with_tools

        mcp = initialize_mcp_with_tools()
        tool = await mcp.get_tool("permission_prompt")
        assert tool is not None

    async def test_no_user_context_fails_closed_with_behavior_schema(self):
        from preloop.services.initialize_mcp import initialize_mcp_with_tools

        mcp = initialize_mcp_with_tools()
        tool = await mcp.get_tool("permission_prompt")
        with patch(
            "preloop.services.dynamic_fastmcp_http.get_current_user_context",
            return_value=None,
        ):
            raw = await tool.fn(tool_name="Bash", input={"command": "ls"})
        behavior = json.loads(raw)
        assert behavior["behavior"] == "deny"
        assert "message" in behavior

    async def test_evaluator_error_fails_closed(self):
        from preloop.services.initialize_mcp import initialize_mcp_with_tools

        mcp = initialize_mcp_with_tools()
        tool = await mcp.get_tool("permission_prompt")
        user_context = MagicMock()
        user_context.account_id = str(uuid.uuid4())
        user_context.user_id = str(uuid.uuid4())
        user_context.managed_agent_id = None
        user_context.runtime_session_id = None
        user_context.runtime_principal_name = "Claude Code"
        with (
            patch(
                "preloop.services.dynamic_fastmcp_http.get_current_user_context",
                return_value=user_context,
            ),
            patch(
                "preloop.services.permission_prompt.evaluate_permission_prompt",
                new=AsyncMock(side_effect=RuntimeError("db down")),
            ),
        ):
            raw = await tool.fn(tool_name="Bash", input={"command": "ls"})
        behavior = json.loads(raw)
        assert behavior["behavior"] == "deny"
        assert "safety" in behavior["message"]

    async def test_allow_passes_through_behavior_json(self):
        from preloop.services.initialize_mcp import initialize_mcp_with_tools

        mcp = initialize_mcp_with_tools()
        tool = await mcp.get_tool("permission_prompt")
        user_context = MagicMock()
        user_context.account_id = str(uuid.uuid4())
        user_context.user_id = str(uuid.uuid4())
        user_context.managed_agent_id = str(uuid.uuid4())
        user_context.runtime_session_id = None
        user_context.runtime_principal_name = "Claude Code"
        with (
            patch(
                "preloop.services.dynamic_fastmcp_http.get_current_user_context",
                return_value=user_context,
            ),
            patch(
                "preloop.services.permission_prompt.evaluate_permission_prompt",
                new=AsyncMock(
                    return_value={
                        "behavior": "allow",
                        "updatedInput": {"command": "ls"},
                    }
                ),
            ) as evaluator,
        ):
            raw = await tool.fn(
                tool_name="Bash",
                input={"command": "ls"},
                tool_use_id="toolu_1",
            )
        behavior = json.loads(raw)
        assert behavior == {"behavior": "allow", "updatedInput": {"command": "ls"}}
        kwargs = evaluator.await_args.kwargs
        assert kwargs["source"] == "claude_code"
        assert kwargs["tool_use_id"] == "toolu_1"
        assert str(kwargs["managed_agent_id"]) == user_context.managed_agent_id
        assert kwargs["managed_agent_name"] == "Claude Code"

    async def test_a_flow_run_is_not_filed_as_an_agent(self):
        """permission_prompt must use the shared helper, not the raw principal name.

        A flow runtime token sets runtime_principal_name to the flow's name
        with no managed agent id. Taking that name here would label the run
        as an agent, the same bug c096c01e closed on the other gates.
        """
        from types import SimpleNamespace

        from preloop.services.initialize_mcp import initialize_mcp_with_tools

        mcp = initialize_mcp_with_tools()
        tool = await mcp.get_tool("permission_prompt")
        user_context = SimpleNamespace(
            account_id=str(uuid.uuid4()),
            user_id=str(uuid.uuid4()),
            managed_agent_id=None,
            runtime_session_id=None,
            api_key_id=str(uuid.uuid4()),
            flow_execution_id="a5b0d0e2-0000-4000-8000-000000000001",
            runtime_principal_type="flow_execution",
            runtime_principal_name="Nightly audit",
        )
        with (
            patch(
                "preloop.services.dynamic_fastmcp_http.get_current_user_context",
                return_value=user_context,
            ),
            patch(
                "preloop.services.permission_prompt.evaluate_permission_prompt",
                new=AsyncMock(
                    return_value={
                        "behavior": "allow",
                        "updatedInput": {"command": "ls"},
                    }
                ),
            ) as evaluator,
        ):
            await tool.fn(tool_name="Bash", input={"command": "ls"})
        kwargs = evaluator.await_args.kwargs
        assert kwargs["managed_agent_id"] is None
        assert kwargs["managed_agent_name"] is None
        assert str(kwargs["api_key_id"]) == user_context.api_key_id


def _prompt_user_context() -> MagicMock:
    user_context = MagicMock()
    user_context.account_id = str(uuid.uuid4())
    user_context.user_id = str(uuid.uuid4())
    user_context.managed_agent_id = str(uuid.uuid4())
    user_context.runtime_session_id = None
    user_context.runtime_principal_name = "Claude Code"
    return user_context


@pytest.mark.asyncio
class TestPermissionPromptWireShape:
    """Pin the MCP result Claude Code accepts from a permission prompt tool.

    Claude Code rejects anything other than one text block holding the
    behavior JSON, and rejects a result that also carries
    ``structuredContent`` ("Permission prompt tool returned an invalid
    result. Expected a single text block param with type="text" and a string
    text value."). FastMCP adds ``structuredContent`` to a ``-> str`` tool on
    its own unless the tool is registered without an output schema.
    """

    async def _run(self, behavior: dict) -> Any:
        from preloop.services.initialize_mcp import initialize_mcp_with_tools

        mcp = initialize_mcp_with_tools()
        tool = await mcp.get_tool("permission_prompt")
        with (
            patch(
                "preloop.services.dynamic_fastmcp_http.get_current_user_context",
                return_value=_prompt_user_context(),
            ),
            patch(
                "preloop.services.permission_prompt.evaluate_permission_prompt",
                new=AsyncMock(return_value=behavior),
            ),
        ):
            return await tool.run({"tool_name": "Bash", "input": {"command": "ls"}})

    def _single_text(self, result: Any) -> dict:
        assert result.structured_content is None
        assert len(result.content) == 1
        block = result.content[0]
        assert block.type == "text"
        assert isinstance(block.text, str)
        return json.loads(block.text)

    async def test_tool_declares_no_output_schema(self) -> None:
        from preloop.services.initialize_mcp import initialize_mcp_with_tools

        mcp = initialize_mcp_with_tools()
        tool = await mcp.get_tool("permission_prompt")
        assert tool.output_schema is None

    async def test_allow_is_one_text_block_without_structured_content(
        self,
    ) -> None:
        from preloop.services.permission_prompt import _map_terminal

        result = await self._run(
            _map_terminal("approved", None, {"command": "ls"}, "req-1")
        )
        assert self._single_text(result) == {
            "behavior": "allow",
            "updatedInput": {"command": "ls"},
        }

    async def test_deny_is_one_text_block_with_reason(self) -> None:
        from preloop.services.permission_prompt import _map_terminal

        result = await self._run(
            _map_terminal("declined", "not today", {"command": "ls"}, "req-1")
        )
        assert self._single_text(result) == {
            "behavior": "deny",
            "message": "Denied by approver in Preloop: not today",
        }

    async def test_timeout_is_one_text_block_deny(self) -> None:
        from preloop.services.permission_prompt import _map_terminal

        result = await self._run(
            _map_terminal("expired", None, {"command": "ls"}, "req-1")
        )
        behavior = self._single_text(result)
        assert set(behavior) == {"behavior", "message"}
        assert behavior["behavior"] == "deny"
        assert "expired" in behavior["message"]

    async def test_pending_is_one_text_block_retryable_deny(self) -> None:
        from preloop.services.permission_prompt import (
            PENDING_MARKER,
            _pending_deny,
        )

        result = await self._run(_pending_deny("req-1", 25))
        behavior = self._single_text(result)
        assert behavior["behavior"] == "deny"
        assert behavior["message"].startswith(PENDING_MARKER)
        assert "every 15 seconds" in behavior["message"]
        assert "while the request is open" in behavior["message"]
        assert "100 seconds" not in behavior["message"]
        assert "check the decision" in behavior["message"]
        assert "Only after approval" in behavior["message"]
        assert "once in this session" in behavior["message"]
        assert "collect" not in behavior["message"]
