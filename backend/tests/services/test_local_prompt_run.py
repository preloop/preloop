"""Prompts Claude Code also asks itself: what an unanswered approval may say."""

import uuid
from datetime import UTC, datetime
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from preloop.api.endpoints import work_cases
from preloop.models import models
from preloop.services import session_hook_events
from preloop.services.audit import get_audit_service
from preloop.services.local_prompt_run import link_local_call, local_run


@pytest.fixture
def audit(db_session: Session, monkeypatch: pytest.MonkeyPatch) -> Any:
    """Read the stored execution records of one approval."""
    monkeypatch.setattr(session_hook_events, "emit_account_event", lambda event: None)
    # A test app that shut down earlier in this process has switched it off.
    monkeypatch.setattr(get_audit_service(), "enabled", True)
    return lambda approval_id: list(
        db_session.scalars(
            select(models.AuditLog).where(
                models.AuditLog.action == "approval_tool_executed",
                models.AuditLog.resource_id == str(approval_id),
            )
        )
    )


@pytest.fixture
def prompt(db_session: Session, test_user: models.User) -> models.ApprovalRequest:
    """An expired approval for a prompt that Claude Code asked as well."""
    session = models.RuntimeSession(
        account_id=test_user.account_id,
        session_source_type="claude_code",
        session_source_id=f"laptop:{uuid.uuid4()}",
        started_at=datetime.now(UTC),
    )
    workflow = models.ApprovalWorkflow(
        account_id=test_user.account_id,
        name=f"Synthetic {uuid.uuid4()}",
        approval_type="manual",
        approver_user_ids=[],
        approvals_required=1,
    )
    db_session.add_all([session, workflow])
    db_session.flush()
    request = models.ApprovalRequest(
        account_id=test_user.account_id,
        approval_workflow_id=workflow.id,
        tool_name="Bash",
        tool_args={"command": "cd logs; rm old/*"},
        status="expired",
        runtime_session_id=session.id,
        rule_context={"asked_locally_on_expiry": True},
    )
    db_session.add(request)
    db_session.flush()
    return request


def _ended(
    db: Session, prompt: models.ApprovalRequest, name: str = "PostToolUse", **more: Any
) -> None:
    session = db.get(
        models.RuntimeSession, more.pop("session", prompt.runtime_session_id)
    )
    session_hook_events.record_session_event(
        db,
        session=session,
        api_key_id=None,
        actor_user_id=None,
        source="claude_code",
        hook_event_name=name,
        details={"tool_name": "Bash", "tool_use_id": "toolu_1", **more},
    )


@pytest.mark.parametrize("ended_first", [True, False])
@pytest.mark.parametrize(
    ("event", "status"),
    [("PostToolUse", "executed"), ("PostToolUseFailure", "failed")],
)
def test_a_reported_end_of_the_call_shows_that_it_ran(
    db_session: Session,
    prompt: models.ApprovalRequest,
    test_user: models.User,
    audit: Any,
    ended_first: bool,
    event: str,
    status: str,
) -> None:
    """The two reports of the harness arrive in either order."""
    if ended_first:
        _ended(db_session, prompt, event)
        assert local_run(prompt.rule_context) is None
    link_local_call(db_session, approval_id=prompt.id, tool_use_id="toolu_1")
    if not ended_first:
        _ended(db_session, prompt, event)
    # A repeated report changes nothing.
    link_local_call(db_session, approval_id=prompt.id, tool_use_id="toolu_2")
    _ended(db_session, prompt, "PostToolUse")

    run = local_run(prompt.rule_context)
    assert run is not None and run["status"] == status
    assert prompt.rule_context["local_tool_use_id"] == "toolu_1"
    assert prompt.status == "expired"
    (record,) = audit(prompt.id)
    assert record.status == status
    assert record.details["answered_in"] == "terminal"
    receipt = work_cases._receipt(db_session, test_user, prompt)
    assert (receipt.state, receipt.status) == ("received", status)
    assert receipt.ran_at == run["at"]


def test_without_a_report_nobody_can_tell(
    db_session: Session,
    prompt: models.ApprovalRequest,
    test_user: models.User,
    audit: Any,
) -> None:
    link_local_call(db_session, approval_id=prompt.id, tool_use_id="toolu_1")
    _ended(db_session, prompt, tool_use_id="toolu_other")
    other = models.RuntimeSession(
        account_id=prompt.account_id,
        session_source_type="claude_code",
        session_source_id=f"laptop:{uuid.uuid4()}",
        started_at=datetime.now(UTC),
    )
    db_session.add(other)
    db_session.flush()
    _ended(db_session, prompt, session=other.id)
    assert local_run(prompt.rule_context) is None
    assert audit(prompt.id) == []
    assert work_cases._receipt(db_session, test_user, prompt).state == "missing"


@pytest.mark.parametrize(
    ("status", "context"),
    [
        ("expired", {}),
        ("approved", {"asked_locally_on_expiry": True}),
        ("declined", {"asked_locally_on_expiry": True}),
        ("pending", {"asked_locally_on_expiry": True}),
    ],
)
def test_other_requests_are_left_alone(
    db_session: Session,
    prompt: models.ApprovalRequest,
    test_user: models.User,
    audit: Any,
    status: str,
    context: dict[str, Any],
) -> None:
    prompt.status, prompt.rule_context = status, context
    db_session.flush()
    _ended(db_session, prompt)
    link_local_call(db_session, approval_id=prompt.id, tool_use_id="toolu_1")
    assert prompt.rule_context == context
    if status in ("expired", "declined"):
        receipt = work_cases._receipt(db_session, test_user, prompt)
        assert receipt.state == "not_run"


@pytest.mark.parametrize("run", [None, "x", {}, {"at": "x", "status": "executed"}])
def test_an_unreadable_run_is_no_proof(run: Any) -> None:
    assert local_run({"local_run": run}) is None
