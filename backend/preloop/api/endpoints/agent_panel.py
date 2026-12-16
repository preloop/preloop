"""Shared conversation events and checked Undo for the Preloop agent panel.

The panel, the session window and the Audit log read the same owner-checked
projection. Every sentence about a change comes from the audit receipt, never
from model text, so a reply that imitates a card or a receipt renders as text.
"""

import hashlib
from datetime import UTC, datetime
from typing import Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from preloop.api.auth import get_current_active_user
from preloop.models import models
from preloop.models.crud import action_receipt, agent_hold, flow_conversation
from preloop.models.db.session import get_db_session
from preloop.services import action_inverse
from preloop.services import builtin_conversation as agent

router = APIRouter(prefix="/agent", tags=["Preloop agent"])

# The old frame and a disabled instance never expose the panel surface.
HIDDEN = frozenset({"instance_off", "old_console"})
PENDING = frozenset({"held", "ready"})


class PanelMessage(BaseModel):
    """One admitted turn, keyed by its server id for merging across views."""

    id: UUID
    turn: int
    input_source: Literal["typed", "voice"]
    text: str
    answer: str
    status: str


class PanelHold(BaseModel):
    """A server-held request. The card itself is read from its own route."""

    request_id: UUID
    # held, ready, committed, cancelled, expired or failed.
    status: str
    expires_at: datetime
    audit_ids: list[UUID]


class PanelChange(BaseModel):
    """One linked sentence per changed object, from the audit receipt."""

    audit_id: UUID
    change_id: UUID | None
    kind: Literal["change", "undo"]
    sentence: str
    object_id: str
    undo_of: UUID | None = None
    can_undo: bool = False
    undo_reason: str | None = None
    expires_at: datetime | None = None


class PanelEvents(BaseModel):
    """Bounded snapshot; ``revision`` changes whenever any part changes."""

    conversation_id: UUID
    session_id: str
    state: str
    notice: str
    turns: int
    max_turns: int
    idle_deadline: datetime | None
    pending_turn: bool
    messages: list[PanelMessage]
    holds: list[PanelHold]
    changes: list[PanelChange]
    revision: str


class UndoReview(BaseModel):
    """What the person reviews before confirming an Undo."""

    description: str
    revision: str = Field(min_length=64, max_length=64)
    inverse: str


class UndoRequest(BaseModel):
    """Bind the Undo to the exact reviewed inverse and object version."""

    model_config = ConfigDict(extra="forbid")
    revision: str = Field(min_length=64, max_length=64)


class UndoReceipt(BaseModel):
    """The new audit line recorded by the inverse."""

    audit_id: UUID
    change_id: UUID
    conversation_id: UUID | None


def _visible(db: Session, user: models.User) -> dict[str, Any]:
    """Reject direct use when the instance flag or the new console is off."""
    state = agent.eligibility(db, user)
    if state["reason"] in HIDDEN:
        raise HTTPException(404, "The Preloop agent is off.")
    return state


def _sentence(row: models.AuditLog) -> str:
    """Describe a receipt in one sentence without any model-written text."""
    details = row.details if isinstance(row.details, dict) else {}
    change = details.get("change") or {}
    target = str(change.get("target") or row.resource_id or "the object")
    if row.action == "management_undo":
        return {
            "flow.resume": f"Resumed {target}.",
            "invitation.cancel": f"Cancelled the invitation for {target}.",
        }.get(details.get("inverse", ""), f"Undid the change to {target}.")
    forward = details.get("forward")
    if forward == "flow.pause":
        return f"Paused {target}."
    if forward == "person.invite" or target.startswith("Invite "):
        return f"Invited {target.removeprefix('Invite ')}."
    return f"Changed {target}."


def _changes(
    db: Session, user: models.User, thread: models.FlowConversation
) -> list[PanelChange]:
    """Project receipts and Undo lines, marking reversed changes."""
    rows = action_receipt.conversation_changes(db, user.account_id, user.id, thread.id)
    undone = {
        str((r.details or {}).get("undo_of"))
        for r in rows
        if r.action == "management_undo"
    }
    now = datetime.now(UTC)
    result = []
    for row in rows:
        details = row.details if isinstance(row.details, dict) else {}
        expires = details.get("expires_at")
        expires_at = datetime.fromisoformat(expires) if expires else None
        reason = None
        if row.action == "management_change":
            if str(row.change_id) in undone:
                reason = "This change was already undone."
            elif not details.get("inverse_ref"):
                reason = details.get("undo_reason") or action_inverse.NO_INVERSE
            elif expires_at and expires_at <= now:
                reason = "The undo window has closed."
        result.append(
            PanelChange(
                audit_id=row.id,
                change_id=row.change_id,
                kind="undo" if row.action == "management_undo" else "change",
                sentence=_sentence(row),
                object_id=str((details.get("change") or {}).get("id") or ""),
                undo_of=UUID(details["undo_of"]) if details.get("undo_of") else None,
                can_undo=row.action == "management_change" and reason is None,
                undo_reason=reason if row.action == "management_change" else None,
                expires_at=expires_at,
            )
        )
    return result


@router.get("/conversations/{conversation_id}/events")
def conversation_events(
    conversation_id: UUID,
    response: Response,
    authorization: str = Header(default=""),
    db: Session = Depends(get_db_session),
    current_user: models.User = Depends(get_current_active_user),
) -> PanelEvents:
    """Return the owner's turns, held requests and receipts for every view.

    Each view merges by message, request and receipt id and skips duplicates,
    so a view that missed a hint catches up by reading this again. Prior
    records stay readable after the account turns the agent off.
    """
    agent.human(current_user, authorization)
    response.headers["Cache-Control"] = "private, no-store"
    state = _visible(db, current_user)
    thread = flow_conversation.get(db, conversation_id, current_user.account_id)
    if (
        not thread
        or thread.owner_user_id != current_user.id
        or thread.flow_id != state["history_flow_id"]
    ):
        raise HTTPException(404, "Conversation unavailable.")
    messages = [
        PanelMessage(
            id=m.id,
            turn=m.turn,
            input_source="voice" if m.input_source == "voice" else "typed",
            text=m.text,
            answer=m.answer,
            status=m.status,
        )
        for m in flow_conversation.messages(db, thread.id, limit=200)
    ]
    now = datetime.now(UTC)
    holds = [
        PanelHold(
            request_id=row.request_id,
            status="expired"
            if row.status in PENDING and row.expires_at <= now
            else row.status,
            expires_at=row.expires_at,
            audit_ids=[UUID(entry["audit_id"]) for entry in row.receipts]
            if state["can_audit"]
            else [],
        )
        for row in agent_hold.conversation_decisions(db, thread, offset=0, limit=50)
    ]
    changes = _changes(db, current_user, thread)
    snapshot = PanelEvents(
        conversation_id=thread.id,
        session_id=f"thread-{thread.id}",
        state=thread.state,
        notice=thread.notice,
        turns=thread.turns,
        max_turns=thread.max_turns,
        idle_deadline=thread.idle_deadline,
        pending_turn=any(m.status == "pending" for m in messages),
        messages=messages,
        holds=holds,
        changes=changes,
        revision="",
    )
    digest = hashlib.sha256(
        snapshot.model_dump_json(exclude={"revision"}).encode()
    ).hexdigest()
    return snapshot.model_copy(update={"revision": digest})


def _undo_error(exc: action_inverse.UndoRefusedError) -> HTTPException:
    """Keep the server's reason so the row can show it."""
    return HTTPException(exc.status, str(exc))


@router.post("/changes/{change_id}/undo/preview")
def preview_undo(
    change_id: UUID,
    response: Response,
    authorization: str = Header(default=""),
    db: Session = Depends(get_db_session),
    current_user: models.User = Depends(get_current_active_user),
) -> UndoReview:
    """Show the exact inverse with the person's current rights. Changes nothing."""
    agent.human(current_user, authorization)
    response.headers["Cache-Control"] = "private, no-store"
    _visible(db, current_user)
    try:
        review = action_inverse.preview(db, current_user, change_id)
    except action_inverse.UndoRefusedError as exc:
        raise _undo_error(exc) from exc
    return UndoReview(
        description=review.description,
        revision=review.revision,
        inverse=review.inverse,
    )


@router.post("/changes/{change_id}/undo")
def apply_undo(
    change_id: UUID,
    body: UndoRequest,
    authorization: str = Header(default=""),
    db: Session = Depends(get_db_session),
    current_user: models.User = Depends(get_current_active_user),
) -> UndoReceipt:
    """Run the reviewed inverse once, as the person, and link its new event."""
    agent.human(current_user, authorization)
    _visible(db, current_user)
    try:
        event = action_inverse.apply(db, current_user, change_id, body.revision)
    except action_inverse.UndoRefusedError as exc:
        db.rollback()
        raise _undo_error(exc) from exc
    return UndoReceipt(
        audit_id=event.id,
        change_id=event.change_id or action_receipt.undo_id(change_id),
        conversation_id=event.conversation_id,
    )
