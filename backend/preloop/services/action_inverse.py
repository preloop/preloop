"""Resolve and run the checked inverse of one change made through the agent.

The inverse is chosen by the server when the change is recorded, from the
action catalogue, and stored on the audit receipt. Undo never trusts a
browser-supplied operation: the person names a receipt by its change id, the
server reads the receipt, checks that the person who made the change is the
one asking, that the undo window is still open, that their role still allows
the inverse, and that the object is still in the state the change left it in.
A change that someone has since edited is a changed inverse, and Undo refuses
with the reason instead of overwriting the newer edit.
"""

import hashlib
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from preloop.models import models
from preloop.models.crud import action_receipt, crud_flow, crud_user_invitation
from preloop.services.action_catalogue import definitions
from preloop.utils.permissions import user_holds_permission
from sqlalchemy.orm import Session

PAUSE = "flow.pause"
RESUME = "flow.resume"
INVITE = "person.invite"
NO_INVERSE = "This change has no recorded inverse."
# The invitation and its receipt commit in one transaction.
SAME_CHANGE_SECONDS = 60

# Forward actions whose inverse this module can run, and nothing else.
RUNNABLE = frozenset({PAUSE, RESUME, INVITE})
# The inverse runs with the person's current rights, never the agent's.
INVERSE_PERMISSION = {
    "flow.resume": "edit_flows",
    "flow.pause": "edit_flows",
    "invitation.cancel": "invite_users",
}


class UndoRefusedError(Exception):
    """Undo is not possible; ``str(exc)`` is the reason shown to the person."""

    def __init__(self, reason: str, status: int = 409) -> None:
        """Keep the HTTP status beside the sentence.

        Args:
            reason: One sentence a person can act on.
            status: 403 for access, 404 for an unknown receipt, else 409.
        """
        super().__init__(reason)
        self.status = status


@dataclass(frozen=True)
class UndoPreview:
    """The exact inverse, bound to the current object version."""

    change_id: UUID
    inverse: str
    description: str
    revision: str
    target_id: str


def _action_for(operation_id: str, change: dict[str, Any]) -> str | None:
    """Name the catalogue action a recorded change performed."""
    fields = {item.get("field"): item for item in change.get("changes", [])}
    for action in definitions().actions:
        if (
            action.operation_id != operation_id
            or action.id not in RUNNABLE
            or not action.undo
        ):
            continue
        if action.id in {PAUSE, RESUME}:
            enabled = fields.get("is_enabled")
            if enabled and enabled.get("after") is (action.id == RESUME):
                return action.id
            continue
        return action.id
    return None


def stamp(operation_id: str, change: dict[str, Any]) -> dict[str, Any]:
    """Resolve the inverse of one change at the moment it is recorded.

    Args:
        operation_id: The forward operation that made the change.
        change: The redacted ``Change.preview`` projection.

    Returns:
        ``inverse_ref`` with its ``expires_at``, or an ``undo_reason``.
    """
    action_id = _action_for(operation_id, change)
    action = next((a for a in definitions().actions if a.id == action_id), None)
    if not action or not action.undo:
        return {"inverse_ref": None, "expires_at": None, "undo_reason": NO_INVERSE}
    inverse = action.undo[0]
    expires = (
        (datetime.now(UTC) + timedelta(seconds=inverse.seconds)).isoformat()
        if inverse.seconds
        else None
    )
    return {
        "inverse_ref": inverse.target,
        "expires_at": expires,
        "undo_reason": None,
        "forward": action.id,
    }


def _utc(value: datetime) -> datetime:
    """Treat naive database timestamps as UTC."""
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def _revision(*parts: object) -> str:
    """Bind a preview to the exact receipt and current object state."""
    return hashlib.sha256("|".join(map(str, parts)).encode()).hexdigest()


def _receipt(
    db: Session, user: models.User, change_id: UUID, *, lock: bool = False
) -> tuple[models.AuditLog, dict[str, Any]]:
    """Check owner, window, prior Undo and current rights, in that order."""
    row = action_receipt.get_change(db, user.account_id, change_id, lock=lock)
    if row is None or not isinstance(row.details, dict):
        raise UndoRefusedError("Change not found.", 404)
    if row.user_id != user.id:
        raise UndoRefusedError("Only the person who made this change can undo it.", 403)
    if action_receipt.get_undo(db, user.account_id, change_id):
        raise UndoRefusedError("This change was already undone.")
    details = row.details
    inverse = details.get("inverse_ref")
    if not inverse or inverse not in INVERSE_PERMISSION:
        raise UndoRefusedError(details.get("undo_reason") or NO_INVERSE)
    expires = details.get("expires_at")
    if expires and datetime.fromisoformat(expires) <= datetime.now(UTC):
        raise UndoRefusedError("The undo window has closed.")
    if not user_holds_permission(db, user, INVERSE_PERMISSION[inverse]):
        raise UndoRefusedError("Your role no longer allows this Undo.", 403)
    return row, details


def _flow_state(
    db: Session, row: models.AuditLog, details: dict[str, Any], *, lock: bool
) -> tuple[models.Flow, str]:
    """Return the flow if nobody changed it after the agent paused or resumed it."""
    change = details.get("change") or {}
    resumed = details.get("inverse_ref") == PAUSE
    flow = crud_flow.get(
        db, id=change.get("id", ""), account_id=row.account_id, for_update=lock
    )
    if flow is None:
        raise UndoRefusedError("The flow no longer exists.")
    if flow.retired_at is not None:
        raise UndoRefusedError("The flow was retired after this change.")
    if flow.is_enabled != resumed:
        raise UndoRefusedError(
            "Someone already paused this flow."
            if resumed
            else "Someone already resumed this flow."
        )
    try:
        paused_at = int(change.get("version", "")) + 1
    except ValueError:
        paused_at = None
    if paused_at is None or flow.config_revision != paused_at:
        raise UndoRefusedError(
            "The flow changed after this change. Review it on the flow page."
            if resumed
            else "The flow changed after this pause. Review it on the flow page."
        )
    return flow, str(flow.config_revision)


def _invitation_state(
    db: Session, row: models.AuditLog, details: dict[str, Any], *, lock: bool
) -> tuple[models.UserInvitation, str]:
    """Return the still-pending invitation the agent created."""
    email = (details.get("change") or {}).get("id", "")
    pending = crud_user_invitation.get_by_email(
        db, email=email, account_id=row.account_id
    )
    # A later invitation to the same address is someone else's change.
    if pending is None or abs(
        _utc(pending.created_at) - _utc(row.timestamp)
    ) > timedelta(seconds=SAME_CHANGE_SECONDS):
        raise UndoRefusedError(
            "The invitation was already accepted, cancelled or expired."
        )
    if lock:
        locked = crud_user_invitation.lock(
            db, invitation_id=pending.id, account_id=row.account_id
        )
        if locked is None or locked.status != "pending":
            raise UndoRefusedError(
                "The invitation was already accepted, cancelled or expired."
            )
        pending = locked
    return pending, f"{pending.id}:{pending.status}"


def preview(db: Session, user: models.User, change_id: UUID) -> UndoPreview:
    """Describe the exact inverse without changing anything.

    Raises:
        UndoRefusedError: With the reason a person sees beside the row.
    """
    row, details = _receipt(db, user, change_id)
    inverse = details["inverse_ref"]
    if inverse in {"flow.resume", PAUSE}:
        flow, version = _flow_state(db, row, details, lock=False)
        description = (
            f"Pause {flow.name}. New runs will not start."
            if inverse == PAUSE
            else f"Resume {flow.name}. New runs can start again."
        )
        target = str(flow.id)
    else:
        invitation, version = _invitation_state(db, row, details, lock=False)
        description = f"Cancel the invitation for {invitation.email}."
        target = str(invitation.id)
    return UndoPreview(
        change_id=change_id,
        inverse=inverse,
        description=description,
        revision=_revision(change_id, inverse, target, version),
        target_id=target,
    )


def apply(
    db: Session, user: models.User, change_id: UUID, revision: str
) -> models.AuditLog:
    """Run the reviewed inverse once, as the person, and record it.

    The receipt row is locked first, so two Undo requests serialize and the
    second sees the first one's line. The target is locked and rechecked
    against the reviewed revision before the inverse runs.

    Raises:
        UndoRefusedError: The receipt, rights or object changed since the preview.
    """
    row, details = _receipt(db, user, change_id, lock=True)
    inverse = details["inverse_ref"]
    if inverse in {"flow.resume", PAUSE}:
        flow, version = _flow_state(db, row, details, lock=True)
        target = str(flow.id)
        if _revision(change_id, inverse, target, version) != revision:
            raise UndoRefusedError("Review the change again.")
        enable = inverse == "flow.resume"
        crud_flow.set_lifecycle(db, flow=flow, is_enabled=enable, commit=False)
        change = {
            "id": target,
            "target": flow.name,
            "changes": [{"field": "is_enabled", "before": not enable, "after": enable}],
        }
    else:
        invitation, version = _invitation_state(db, row, details, lock=True)
        target = str(invitation.id)
        if _revision(change_id, inverse, target, version) != revision:
            raise UndoRefusedError("Review the change again.")
        crud_user_invitation.cancel_locked(db, invitation=invitation)
        change = {
            "id": target,
            "target": invitation.email,
            "changes": [{"field": "status", "before": "pending", "after": "cancelled"}],
        }
    event = action_receipt.record_undo(
        db, row, user_id=user.id, inverse=inverse, change=change
    )
    db.commit()
    return event
