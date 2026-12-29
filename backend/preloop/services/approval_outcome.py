"""Approval decisions returned to the calling agent."""

import logging
import re
from contextvars import ContextVar
from datetime import datetime, timezone
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, Field
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from preloop.models.crud.member_display import INTERNAL_USERNAME, member_name
from preloop.models import models
from preloop.models.crud import crud_user
from preloop.models.schemas.approval_request import utc_isoformat
from preloop.services.external_approval import hide_agent_comment

logger = logging.getLogger(__name__)

# A list belongs to one MCP call, including any gates in its middleware chain.
mcp_approval_outcomes: ContextVar[list["ApprovalOutcome | PendingApproval"] | None] = (
    ContextVar("mcp_approval_outcomes", default=None)
)


class PendingApproval(BaseModel):
    """A call that returned before anybody decided. It has not run."""

    required: Literal[True] = True
    request_id: str
    status: Literal["pending"] = "pending"
    #: The tool that returns the decision and, once approved, runs the call.
    poll_tool: Literal["get_approval_status"] = "get_approval_status"
    poll_interval_seconds: int
    timeout_seconds: int


class ChangedArgument(BaseModel):
    """One argument of the call that a person changed before approving it."""

    name: str
    #: What ran instead. Left out for an argument that was removed.
    value: Any = None
    removed: bool = False


class ApprovalOutcome(BaseModel):
    """Terminal decision for a call that required approval."""

    required: Literal[True] = True
    request_id: str
    status: Literal["approved", "declined", "expired", "cancelled"]
    decided_by: str | None = None
    resolved_at: str | None = None
    waited_seconds: int | None = None
    comment: str | None = None
    reason: str | None = None
    auto_approved_reason: Literal["timeout", "question_default"] | None = Field(
        None, exclude_if=lambda reason: reason is None
    )
    #: Set only when a person corrected the call: it ran with these arguments,
    #: and the call the agent sent did not run.
    changed_arguments: list[ChangedArgument] | None = Field(
        None, exclude_if=lambda changes: changes is None
    )
    arguments_changed_by: str | None = Field(None, exclude_if=lambda who: who is None)


def decline_count(request: models.ApprovalRequest) -> int:
    """Count recorded declines without exposing voters or private comments."""
    return sum(
        1
        for vote in (request.responses or [])
        if isinstance(vote, dict) and vote.get("decision") == "declined"
    )


def remaining_approver_label(
    db: Session, request: models.ApprovalRequest
) -> str | None:
    """Name the last direct voter only when the workflow has a known electorate."""
    from preloop.models.crud import crud_approval_workflow

    workflow = crud_approval_workflow.get(
        db,
        id=request.approval_workflow_id,
        account_id=str(request.account_id),
        include_member=True,
    )
    if not workflow or workflow.approver_team_ids:
        return None
    voted = {
        vote.get("user_id")
        for vote in request.responses or []
        if isinstance(vote, dict)
    }
    remaining = {str(uid) for uid in workflow.approver_user_ids or []} - voted
    if len(remaining) != 1:
        return None
    return approval_user_label(db, str(request.account_id), remaining.pop())


def approval_user_label(
    db: Session,
    account_id: str,
    user_id: UUID | str | None,
    *,
    shared: bool = False,
    prefer_email: bool = False,
) -> str:
    """Resolve an account-scoped voter to a label.

    Args:
        db: Database session.
        account_id: Account the voter must belong to.
        user_id: The voter.
        shared: The reader may be outside the account, so never an address.
        prefer_email: Name the voter by the verified address. A person can
            change their display name, or an address nobody verified, to
            another person's. Without a verified address the voter is named by
            username, or by member id when the username would mislead.

    Returns:
        The label, never a generated username.
    """
    fallback = "Unknown approver"
    if user_id is None or user_id == "anonymous":
        return "anonymous"
    try:
        # Keep a failed lookup from poisoning the enclosing decision transaction.
        with db.begin_nested():
            user = crud_user.get(db, id=UUID(str(user_id)), account_id=account_id)
            if user:
                if prefer_email:
                    if user.email and user.email_verified:
                        return str(user.email)
                    username = str(user.username or "")
                    if (
                        username
                        and "@" not in username
                        and not re.fullmatch(INTERNAL_USERNAME, username, re.I)
                    ):
                        return username
                    return f"member {user.id}"
                name = member_name(user, fallback=fallback)
                return fallback if shared and "@" in name else name
    except (ValueError, SQLAlchemyError) as exc:
        logger.debug("Could not look up the approval voter (%s)", type(exc).__name__)
    return fallback


def read_approval_outcome(
    db: Session,
    request: models.ApprovalRequest,
    *,
    workflow: Any = None,
) -> ApprovalOutcome | None:
    """Read a terminal decision, honoring the workflow's comment visibility."""
    status = request.status
    if status not in ("approved", "declined", "expired", "cancelled"):
        return None
    automatic = getattr(request, "auto_approved_reason", None)
    if not isinstance(automatic, str) or not automatic:
        automatic = None
    if automatic not in (None, "timeout", "question_default"):
        return None

    decided_by = None
    if status in ("approved", "declined"):
        if automatic == "timeout":
            decided_by = "Preloop (approval timeout)"
        elif automatic == "question_default":
            decided_by = "Preloop (nobody answered, default applied)"
        elif getattr(request, "decided_by_ai", False) is True:
            decided_by = "AI review"
        else:
            vote = next(
                (
                    vote
                    for vote in reversed(getattr(request, "responses", None) or [])
                    if isinstance(vote, dict) and vote.get("decision") == status
                ),
                None,
            )
            decided_by = (
                approval_user_label(db, str(request.account_id), vote.get("user_id"))
                if vote is not None
                else "Unknown approver"
            )

    resolved_at = getattr(request, "resolved_at", None)
    if status == "expired" and not isinstance(resolved_at, datetime):
        resolved_at = getattr(request, "expires_at", None)
    requested_at = getattr(request, "requested_at", None)
    waited_seconds = (
        max(
            0,
            int(
                (
                    (
                        resolved_at
                        if resolved_at.tzinfo
                        else resolved_at.replace(tzinfo=timezone.utc)
                    )
                    - (
                        requested_at
                        if requested_at.tzinfo
                        else requested_at.replace(tzinfo=timezone.utc)
                    )
                ).total_seconds()
            ),
        )
        if isinstance(requested_at, datetime) and isinstance(resolved_at, datetime)
        else None
    )
    context = getattr(request, "rule_context", None)
    hide_comment = (
        isinstance(context, dict) and context.get("source") == "upstream_scope_refusal"
    )
    comment = None
    if (
        status != "expired"
        and not hide_comment
        and not hide_agent_comment(request, workflow)
    ):
        value = getattr(request, "approver_comment", None)
        if isinstance(value, str) and value:
            comment = value
    return ApprovalOutcome(
        request_id=str(request.id),
        status=status,
        decided_by=decided_by,
        resolved_at=utc_isoformat(resolved_at)
        if isinstance(resolved_at, datetime)
        else None,
        waited_seconds=waited_seconds,
        comment=comment,
        reason=(comment or "Approval declined") if status == "declined" else None,
        auto_approved_reason=automatic,
        **_changes_told(request, status),
    )


def _changes_told(request: models.ApprovalRequest, status: str) -> dict[str, Any]:
    """What an approved call has instead of the agent's arguments."""
    from preloop.services.approval_edit import edits_of, shown_changes

    changes = shown_changes(request) if status == "approved" else []
    if not changes:
        return {}
    return {
        "changed_arguments": [
            ChangedArgument(
                name=change["name"], value=change["after"], removed=change["removed"]
            )
            for change in changes
        ],
        "arguments_changed_by": edits_of(request)[-1].get("by_name"),
    }
