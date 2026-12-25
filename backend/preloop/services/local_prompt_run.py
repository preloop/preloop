"""Whether a call ran whose Claude Code prompt nobody answered in Preloop.

Claude Code asks the same question in its terminal. Preloop does not see that
answer, but Claude Code's PostToolUse hook reports every call that ran. The
hook that forwarded the prompt names the call by its tool use id when it closes
the approval. The two reports arrive in either order: each side commits its own
record first and then looks for the other one, so neither order loses the match.
"""

from datetime import datetime
from typing import Any, Optional, TypedDict
from uuid import UUID

from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import crud_approval_request, crud_runtime_session_activity
from preloop.services.approval_window import asked_locally_on_expiry

LOCAL_TOOL_USE_ID = "local_tool_use_id"
LOCAL_RUN = "local_run"


class LocalRun(TypedDict):
    """When a call ended that was allowed in the terminal, and how."""

    at: datetime
    status: str


def local_run(rule_context: Any) -> Optional[LocalRun]:
    """Read the recorded run of a call that was allowed in the terminal.

    Args:
        rule_context: The approval's rule context, if any.

    Returns:
        The time and ``executed`` or ``failed``, or None when nothing proves
        that the call ran.
    """
    run = rule_context.get(LOCAL_RUN) if isinstance(rule_context, dict) else None
    if not isinstance(run, dict) or run.get("status") not in ("executed", "failed"):
        return None
    try:
        return {"at": datetime.fromisoformat(str(run["at"])), "status": run["status"]}
    except (KeyError, ValueError):
        return None


def link_local_call(db: Session, *, approval_id: UUID, tool_use_id: str) -> None:
    """Store which call an unanswered prompt was about, and look for its end.

    Only a request that expired and that its program also asks is changed, and
    only once.

    Args:
        db: Database session.
        approval_id: The request, already checked to belong to the caller.
        tool_use_id: Claude Code's id of the call.
    """
    row = crud_approval_request.get_for_update(db, approval_id)
    if (
        row is None
        or row.status != "expired"
        or not asked_locally_on_expiry(row.rule_context)
        or row.rule_context.get(LOCAL_TOOL_USE_ID)
    ):
        db.rollback()
        return
    row.rule_context = {**row.rule_context, LOCAL_TOOL_USE_ID: tool_use_id}
    db.commit()
    if row.runtime_session_id is None:
        return
    activity = crud_runtime_session_activity.tool_end(
        db,
        account_id=row.account_id,
        runtime_session_id=row.runtime_session_id,
        tool_use_id=tool_use_id,
        since=row.requested_at,
    )
    if activity is not None:
        _store(db, row.id, activity)


def record_local_run(db: Session, activity: models.RuntimeSessionActivity) -> None:
    """Match a finished Claude Code call to a prompt nobody answered here.

    Args:
        db: Database session, with ``activity`` committed.
        activity: The ``tool_end`` row.
    """
    approval_id = crud_approval_request.unanswered_local_prompt(
        db,
        account_id=activity.account_id,
        runtime_session_id=activity.runtime_session_id,
        tool_use_id=(activity.metadata_ or {}).get("tool_use_id"),
    )
    if approval_id is not None:
        _store(db, approval_id, activity)


def _store(
    db: Session, approval_id: UUID, activity: models.RuntimeSessionActivity
) -> None:
    """Record the run once, on the request and in the audit log."""
    from preloop.services.audit import get_audit_service

    details = activity.metadata_ or {}
    status = "failed" if details.get("is_error") else "executed"
    ended_at = activity.timestamp.isoformat()
    row = crud_approval_request.get_for_update(db, approval_id)
    if row is None or local_run(row.rule_context) is not None:
        db.rollback()
        return
    row.rule_context = {
        **(row.rule_context or {}),
        LOCAL_RUN: {"at": ended_at, "status": status},
    }
    db.commit()
    # Written here, not through the async writer: hook reports are handled in a
    # worker thread without an event loop, where that writer drops the record.
    get_audit_service().log_approval_tool_executed(
        db,
        account_id=row.account_id,
        approval_id=row.id,
        tool_name=row.tool_name,
        status=status,
        duration_ms=details.get("duration_ms"),
        correlation_id=row.correlation_id,
        extra_details={"answered_in": "terminal"},
    )
