"""Timeout decisions share approval locking, attribution and audit behavior."""

from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
from sqlalchemy.orm import Session

from preloop.config import settings
from preloop.models import models
from preloop.models.crud import (
    crud_approval_request,
    crud_approval_workflow,
    crud_tool_access_rule,
)
from preloop.models.crud.tool_configuration import get_or_create_tool_configuration_sync
from preloop.models.schemas.approval_request import ApprovalRequestResponse
from preloop.services.approval_outcome import read_approval_outcome
from preloop.services.approval_service import ApprovalService
from preloop.services.approval_window import (
    PROTECTED_TIMEOUT_TOOLS,
    can_approve_on_timeout,
    validate_timeout_decision,
)
from preloop.services.event_webhooks.emitters import approval_decided_data
from preloop.services.policy.loader import PolicyApplier
from preloop.services.policy.schema import ApprovalWorkflowDefinition, PolicyDocument


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"approvals_required": 2}, "single-approver"),
        ({"workflow_type": "multi_stage"}, "single-approver"),
        ({"approval_mode": "ai_driven"}, "standard"),
        ({"approval_config": {"external_approval_link": True}}, "standard"),
        ({"approval_config": {"note_caller_user_id": "bound"}}, "standard"),
        ({"timeout_seconds": 119}, "120 seconds"),
    ],
)
def test_partial_workflow_change_revalidates_approval_on_timeout(
    monkeypatch: pytest.MonkeyPatch, changes: dict[str, object], message: str
) -> None:
    monkeypatch.setattr(settings, "approval_timeout_auto_approve_min_seconds", 120)
    workflow = SimpleNamespace(timeout_decision="approve", timeout_seconds=120)
    with pytest.raises(ValueError, match=message):
        validate_timeout_decision(changes, previous=workflow)


@pytest.mark.parametrize(
    "tool_name",
    ["desktop_control", "pay", "mcp__test__pay", "owner_consent", "ask_user"],
)
def test_protected_tool_never_uses_timeout_approval(tool_name: str) -> None:
    workflow = SimpleNamespace(timeout_decision="approve", timeout_seconds=300)
    assert not can_approve_on_timeout(workflow, tool_name, 300)


def test_policy_yaml_retains_opt_in_and_defaults_to_decline() -> None:
    assert ApprovalWorkflowDefinition(name="Review").timeout_decision == "decline"
    opted_in = ApprovalWorkflowDefinition(name="Review", timeout_decision="approve")
    assert opted_in.model_dump(mode="json")["timeout_decision"] == "approve"


def request_at_deadline(
    *, status: str = "pending", timeout_decision: str = "approve"
) -> models.ApprovalRequest:
    """Create a synthetic request at its deadline."""
    end = datetime.utcnow() - timedelta(seconds=1)
    return models.ApprovalRequest(
        id=uuid4(),
        account_id=uuid4(),
        tool_name="Bash",
        tool_args={"command": "git restore example.txt"},
        status=status,
        timeout_decision=timeout_decision,
        requested_at=end - timedelta(seconds=300),
        expires_at=end,
        responses=[],
        approval_workflow=models.ApprovalWorkflow(
            timeout_decision="approve", timeout_seconds=300, approvals_required=1
        ),
    )


def test_stopped_caller_keeps_execution_warning_and_suppresses_timeout_notice() -> None:
    request = request_at_deadline()
    request.rule_context = {"mcp_execution": "poll"}
    assert "runs when the agent asks again" in request.timeout_approval_notice
    request.rule_context["caller_stopped_at"] = "2026-12-02T03:12:00Z"
    assert request.timeout_approval_notice is None
    assert request.execution_notice == (
        "The agent stopped waiting, so this call will not run. Approving or "
        "denying only records your decision; if the agent tries the call "
        "again, it asks for a new approval."
    )


@pytest.mark.parametrize("tool_name", ["create_refund", "ask_user"])
def test_a_polled_call_says_that_it_waits_for_its_agent(tool_name: str) -> None:
    """Its agent already has the answer "pending", so a decision runs nothing yet."""
    request = request_at_deadline()
    request.tool_name = tool_name
    call = tool_name != "ask_user"
    request.rule_context = {"mcp_execution": "inline"}
    assert request.awaiting_poll is False
    assert request.execution_notice is None
    request.rule_context = {"mcp_execution": "poll"}
    assert request.awaiting_poll is call
    assert "when the agent asks again" in request.execution_notice
    request.status = "approved"
    assert request.awaiting_poll is call
    if call:
        assert request.execution_notice == (
            "Approved. The call has not run yet: it runs when the agent asks again."
        )
    else:
        assert "The agent has not collected the answer yet" in request.execution_notice
    for result in ({"_executing": True}, {"text": "done"}, {"_error": "refused"}):
        request.tool_result = result
        assert request.awaiting_poll is False
        assert request.execution_notice is None
    request.tool_result = None
    for status in ("declined", "expired", "cancelled"):
        request.status = status
        assert request.awaiting_poll is False
        assert request.execution_notice is None


@pytest.mark.asyncio
async def test_timeout_uses_system_actor_and_releases_normal_decision_path(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service = ApprovalService(AsyncMock(), "https://example.com")
    request = request_at_deadline()
    update = AsyncMock(return_value=request)
    monkeypatch.setattr(service, "update_approval_request", update)
    monkeypatch.setattr(service, "_record_event", AsyncMock())
    monkeypatch.setattr(service, "_broadcast_approval_update", AsyncMock())
    monkeypatch.setattr(service, "_approvals_frozen", AsyncMock(return_value=False))
    monkeypatch.setattr(service, "_require_consent_owner", AsyncMock())
    monkeypatch.setattr(service, "_require_desktop_control_approver", AsyncMock())

    await service.expire_if_overdue(request)
    change = update.await_args.args[1]
    assert change.status == "approved"
    assert change.auto_approved_reason == "timeout"
    assert change.auto_approval_bypass_id is None
    assert update.await_args.kwargs == {
        "audit_reason": "Automatically approved at timeout because nobody responded",
        "audit_details": {"auto_approved_reason": "timeout"},
    }
    service._broadcast_approval_update.assert_awaited_once_with(request, "approved")

    for field, value in change.model_dump(exclude_unset=True).items():
        setattr(request, field, value)
    outcome = read_approval_outcome(MagicMock(), request)
    assert outcome is not None
    assert outcome.decided_by == "Preloop (approval timeout)"
    assert outcome.auto_approved_reason == "timeout"
    request.approval_workflow_id = uuid4()
    response = ApprovalRequestResponse.model_validate(request)
    assert response.auto_approved_reason == "timeout"
    assert response.was_bypassed is False
    assert response.decided_by_human is False
    assert approval_decided_data(request)["actor"] == {
        "kind": "system",
        "id": None,
        "reason": "timeout",
    }


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "reason", ["snapshot_decline", "workflow_disabled", "declined_vote"]
)
async def test_timeout_never_upgrades_a_non_opted_in_or_answered_request(
    monkeypatch: pytest.MonkeyPatch, reason: str
) -> None:
    service = ApprovalService(AsyncMock(), "https://example.com")
    request = request_at_deadline()
    if reason == "snapshot_decline":
        request.timeout_decision = "decline"
    elif reason == "workflow_disabled":
        request.approval_workflow.timeout_decision = "decline"
    else:
        request.responses = [{"decision": "declined"}]
    update = AsyncMock(return_value=request)
    monkeypatch.setattr(service, "update_approval_request", update)
    monkeypatch.setattr(service, "_record_event", AsyncMock())
    monkeypatch.setattr(service, "_broadcast_approval_update", AsyncMock())
    monkeypatch.setattr(service, "_approvals_frozen", AsyncMock(return_value=False))
    await service.expire_if_overdue(request)
    assert update.await_args.args[1].status == "expired"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("context", "expected"),
    [(None, "approve"), ({"asked_locally_on_expiry": True}, "decline")],
)
async def test_route_cannot_approve_a_locally_asked_question_at_timeout(
    context: dict[str, object] | None, expected: str
) -> None:
    db = MagicMock(
        commit=AsyncMock(), refresh=AsyncMock(), run_sync=AsyncMock(return_value=None)
    )
    service = ApprovalService(db, "https://example.com")
    service._broadcast_approval_update = AsyncMock()
    request = await service.create_approval_request(
        account_id=str(uuid4()),
        tool_configuration_id=uuid4(),
        approval_workflow_id=uuid4(),
        tool_name="Bash",
        tool_args={"command": "git restore example.txt"},
        rule_context=context,
        timeout_seconds=300,
        timeout_workflow=models.ApprovalWorkflow(
            timeout_decision="approve", timeout_seconds=300, approvals_required=1
        ),
    )
    assert request.timeout_decision == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("by_hook", [False, True])
@pytest.mark.parametrize("asked_locally", [False, True])
async def test_expired_question_reads_as_handed_back_when_asked_locally(
    monkeypatch: pytest.MonkeyPatch, by_hook: bool, asked_locally: bool
) -> None:
    """Claude Code asks an unanswered question itself, so it was not refused."""
    service = ApprovalService(AsyncMock(), "https://example.com")
    request = request_at_deadline(timeout_decision="decline")
    if asked_locally:
        request.rule_context = {"asked_locally_on_expiry": True}
    update = AsyncMock(return_value=request)
    record = AsyncMock()
    monkeypatch.setattr(service, "update_approval_request", update)
    monkeypatch.setattr(service, "_record_event", record)
    monkeypatch.setattr(service, "_broadcast_approval_update", AsyncMock())
    monkeypatch.setattr(service, "_approvals_frozen", AsyncMock(return_value=False))
    monkeypatch.setattr(
        service, "get_approval_request_for_update", AsyncMock(return_value=request)
    )
    if by_hook:
        await service.expire_request(
            request.id, reason="hook_deadline", detail="The hook stopped waiting"
        )
    else:
        await service.expire_if_overdue(request)
    change = update.await_args.args[1]
    detail = record.await_args.kwargs["detail"]
    assert change.status == "expired"
    assert ("Nobody answered in Preloop" in detail) is asked_locally
    if asked_locally:
        assert change.approver_comment == detail
        assert "may have asked in its terminal" in detail


@pytest.mark.asyncio
async def test_expiring_hook_does_not_override_settled_decline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service = ApprovalService(AsyncMock(), "https://example.com")
    request = request_at_deadline(status="declined")
    monkeypatch.setattr(
        service, "get_approval_request_for_update", AsyncMock(return_value=request)
    )
    resolve = AsyncMock()
    monkeypatch.setattr(service, "expire_if_overdue", resolve)
    assert (
        await service.expire_request(
            request.id, reason="hook_deadline", detail="The hook stopped waiting"
        )
        is request
    )
    resolve.assert_not_awaited()


@pytest.mark.asyncio
async def test_timeout_approval_preserves_emergency_freeze(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service = ApprovalService(AsyncMock(), "https://example.com")
    request = request_at_deadline()
    monkeypatch.setattr(service, "_approvals_frozen", AsyncMock(return_value=True))
    approve = AsyncMock()
    monkeypatch.setattr(service, "_auto_approve_without_review", approve)
    assert await service.expire_if_overdue(request) is None
    approve.assert_not_awaited()


@pytest.mark.asyncio
async def test_hook_deadline_during_halt_keeps_approval_pending(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service = ApprovalService(AsyncMock(), "https://example.com")
    request = request_at_deadline()
    monkeypatch.setattr(
        service, "get_approval_request_for_update", AsyncMock(return_value=request)
    )
    monkeypatch.setattr(service, "_approvals_frozen", AsyncMock(return_value=True))
    update = AsyncMock()
    monkeypatch.setattr(service, "update_approval_request", update)
    assert (
        await service.expire_request(
            request.id, reason="hook_deadline", detail="The hook stopped waiting"
        )
        is request
    )
    assert request.status == "pending"
    update.assert_not_awaited()


def test_sweep_keeps_opted_in_requests_for_the_decision_service(
    db_session: Session, test_user: models.User
) -> None:
    account_id = str(test_user.account_id)
    workflow = crud_approval_workflow.create(
        db_session, account_id=account_id, obj_in={"name": "Shell review"}
    )
    ordinary = request_at_deadline(timeout_decision="decline")
    opted_in = request_at_deadline()
    for request in (ordinary, opted_in):
        request.account_id = test_user.account_id
        request.approval_workflow = workflow
        db_session.add(request)
    db_session.flush()
    assert (
        crud_approval_request.expire_stale_pending(db_session, account_id=account_id)
        == 1
    )
    assert ordinary.status == "expired"
    assert opted_in.status == "pending"
    assert opted_in.id in crud_approval_request.due_timeout_approvals(
        db_session, now=datetime.utcnow()
    )


def test_policy_import_rejects_timeout_approval_for_payment_tool(
    db_session: Session, test_user: models.User
) -> None:
    policy = PolicyDocument.model_validate(
        {
            "version": "1.0",
            "metadata": {"name": "Tool review"},
            "approval_workflows": [{"name": "Review", "timeout_decision": "approve"}],
            "tools": [
                {"name": "pay", "source": "builtin", "approval_workflow": "Review"}
            ],
        }
    )
    result = PolicyApplier(
        db_session, account_id=test_user.account_id, actor_id=test_user.id
    ).apply(policy, dry_run=True)
    assert not result.success
    assert any("sensitive tool" in issue for issue in result.errors)


def test_protected_workflow_binding_checks_access_rules(
    db_session: Session, test_user: models.User
) -> None:
    account_id = str(test_user.account_id)
    workflow = crud_approval_workflow.create(
        db_session, account_id=account_id, obj_in={"name": "Review"}
    )
    config, _ = get_or_create_tool_configuration_sync(
        db_session,
        values={
            "account_id": account_id,
            "tool_name": "mcp__example__pay",
            "tool_source": "mcp",
            "is_enabled": True,
        },
    )
    crud_tool_access_rule.create(
        db_session,
        obj_in={
            "account_id": account_id,
            "tool_configuration_id": config.id,
            "approval_workflow_id": workflow.id,
            "action": "require_approval",
            "priority": 0,
            "is_enabled": True,
        },
    )
    assert crud_approval_workflow.has_protected_tool_binding(
        db_session,
        workflow_id=workflow.id,
        account_id=account_id,
        protected_tools=PROTECTED_TIMEOUT_TOOLS,
    )


def test_page_explains_what_runs_after_the_hook_returns() -> None:
    """An ended hook can neither run on a vote nor promise a wakeup."""
    request = request_at_deadline()
    request.tool_args = {"_preloop_tool_origin": "native"}
    request.rule_context = {"wait_ended_at": "2026-01-01T10:00:00Z"}
    assert "stopped waiting" in request.execution_notice
    assert "ask again" in request.execution_notice
    assert "run automatically" not in request.timeout_approval_notice
    request.status = "approved"
    assert "ask again" in request.execution_notice
    request.tool_result = {"consumed": True}
    assert request.execution_notice is None
