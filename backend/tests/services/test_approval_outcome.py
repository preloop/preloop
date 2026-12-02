"""Approval data presented to agents and its comment boundary."""

from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock
from uuid import uuid4

import pytest

from preloop.models import models
from preloop.services.approval_outcome import read_approval_outcome


@pytest.mark.parametrize("status", ["approved", "declined", "expired", "pending"])
def test_terminal_decision_fields(status: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """Return a terminal decision beside the upstream tool response."""
    account_id, decided_by = uuid4(), uuid4()
    started = datetime(2026, 12, 2, 10)
    ended = started + timedelta(seconds=42)
    row = models.ApprovalRequest(
        id=uuid4(),
        account_id=account_id,
        status=status,
        requested_at=started,
        resolved_at=None if status == "expired" else ended,
        expires_at=ended,
        approver_comment="Reviewed the request." if status != "expired" else None,
        responses=[
            {"user_id": str(decided_by), "decision": status},
            # A different vote cannot become the final decision's actor.
            {"user_id": str(uuid4()), "decision": "cancelled"},
        ],
    )
    actor = models.User(full_name="Example Approver", username="approver")
    lookup = MagicMock(return_value=actor)
    monkeypatch.setattr("preloop.models.crud.crud_user.get", lookup)

    db = MagicMock()
    outcome = read_approval_outcome(db, row)
    if status == "pending":
        assert outcome is None
        return
    assert outcome is not None
    assert outcome.required
    assert outcome.status == status
    assert outcome.request_id == str(row.id)
    assert outcome.waited_seconds == 42
    assert outcome.resolved_at == ended.replace(tzinfo=timezone.utc).isoformat()
    if status == "expired":
        assert outcome.decided_by is None
        assert outcome.comment is None
        lookup.assert_not_called()
    else:
        lookup.assert_called_once_with(db, id=decided_by, account_id=str(account_id))
        assert outcome.decided_by == "Example Approver"
        assert outcome.comment == "Reviewed the request."
    assert outcome.reason == ("Reviewed the request." if status == "declined" else None)


def test_decline_hides_private_comment_and_missing_voter_id(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A missing actor or private comment cannot leak through the result."""
    actor = uuid4()
    row = models.ApprovalRequest(
        id=uuid4(),
        account_id=uuid4(),
        status="declined",
        responses=[{"user_id": str(actor), "decision": "declined"}],
        approver_comment="Private comment.",
        approval_workflow=models.ApprovalWorkflow(
            approval_config={"expose_comment_to_agent": False}
        ),
    )
    monkeypatch.setattr("preloop.models.crud.crud_user.get", lambda *a, **k: None)

    outcome = read_approval_outcome(MagicMock(), row)

    assert outcome is not None
    assert outcome.decided_by == "Unknown approver"
    assert outcome.comment is None
    assert outcome.reason == "Approval declined"
    assert str(actor) not in outcome.model_dump_json()


def test_policy_bypass_has_no_approval_outcome() -> None:
    """A policy bypass may be audited as approved without involving a hold."""
    row = models.ApprovalRequest(
        status="approved", auto_approved_reason="Approvals disabled for agent"
    )
    assert read_approval_outcome(MagicMock(), row) is None
