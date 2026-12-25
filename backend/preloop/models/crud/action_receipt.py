"""One audit line per object in a locked management mutation."""

from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4, uuid5

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from preloop.models import models

INVERSE_FIELDS = ("inverse_ref", "expires_at", "undo_reason")


def record_change(
    db: Session,
    row: models.AgentHold,
    change: dict[str, Any],
    inverse: dict[str, Any] | None = None,
) -> models.AuditLog:
    """Stage an admitted, redacted projection without committing the handler.

    Args:
        db: The mutation transaction, after locking and checking object versions.
        row: Frozen request with the authenticated person's identity.
        change: One redacted Change.preview from the admitted plan.
        inverse: Server-resolved inverse reference, window and reason.

    Returns:
        The original receipt when a concurrent retry loses the unique insert.
    """
    log = models.AuditLog
    payload = row.payload
    change_id = uuid5(row.id, change["id"])
    inverse = {**{k: change.get(k) for k in INVERSE_FIELDS}, **(inverse or {})}
    details = {
        "via": "Preloop agent",
        "operation_id": payload["operation_id"],
        "tool": payload["operation_id"],
        "agent_id": payload["agent_id"],
        "conversation_id": payload["conversation_id"],
        "plan_id": payload.get("plan_id"),
        **({"plan_index": payload["plan_index"]} if "plan_index" in payload else {}),
        "change_id": str(change_id),
        "request_id": str(row.request_id),
        "decision_digest": row.digest,
        **(
            {"approval_ids": payload["approval_ids"]}
            if payload.get("approval_ids")
            else {}
        ),
        "change": change,
        **inverse,
    }
    db.execute(
        insert(log)
        .values(
            account_id=row.account_id,
            user_id=row.user_id,
            id=uuid4(),
            acting_agent_id=payload["agent_id"],
            conversation_id=UUID(payload["conversation_id"]),
            plan_id=UUID(payload["plan_id"]) if payload.get("plan_id") else None,
            change_id=change_id,
            timestamp=datetime.now(UTC).replace(tzinfo=None),
            action="management_change",
            resource_type="management",
            resource_id=change["id"],
            status="success",
            details=details,
        )
        .on_conflict_do_nothing(
            index_elements=[log.account_id, log.change_id],
            index_where=log.change_id.is_not(None),
        )
    )
    return db.scalars(
        select(log).where(
            log.account_id == row.account_id,
            log.user_id == row.user_id,
            log.change_id == change_id,
        )
    ).one()


def undo_id(change_id: UUID) -> UUID:
    """Derive the one change id an Undo of ``change_id`` may ever record."""
    return uuid5(change_id, "undo")


def get_change(
    db: Session, account_id: UUID, change_id: UUID, *, lock: bool = False
) -> models.AuditLog | None:
    """Read one agent change receipt inside the caller's account.

    Args:
        db: Database session.
        account_id: The signed-in person's active account.
        change_id: The receipt's unique change id.
        lock: Lock the receipt row so two Undo requests serialize.

    Returns:
        The receipt, or None for another account, a non-agent row or no row.
    """
    log = models.AuditLog
    query = select(log).where(
        log.account_id == account_id,
        log.change_id == change_id,
        log.acting_agent_id.is_not(None),
        log.action == "management_change",
    )
    if lock:
        query = query.with_for_update()
    return db.scalars(query).one_or_none()


def get_undo(db: Session, account_id: UUID, change_id: UUID) -> models.AuditLog | None:
    """Return the Undo receipt of a change, when one was recorded."""
    log = models.AuditLog
    return db.scalars(
        select(log).where(
            log.account_id == account_id, log.change_id == undo_id(change_id)
        )
    ).one_or_none()


def record_undo(
    db: Session,
    original: models.AuditLog,
    *,
    user_id: UUID,
    inverse: str,
    change: dict[str, Any],
) -> models.AuditLog:
    """Stage the person's Undo line, linked to the original agent change.

    The Undo is made by the person in the console, not by the agent, so the
    line carries no acting agent. It keeps the conversation and the original
    change id so the Audit log and the conversation both find it.

    Args:
        db: The inverse mutation's transaction.
        original: The locked receipt being reversed.
        user_id: The person performing the Undo.
        inverse: Catalogue id of the inverse action.
        change: Redacted before and after of the reversed object.

    Returns:
        The staged audit row.

    Raises:
        ValueError: The original line is not an agent change receipt.
    """
    if original.change_id is None:
        raise ValueError("Only an agent change receipt can be undone.")
    row = models.AuditLog(
        id=uuid4(),
        account_id=original.account_id,
        user_id=user_id,
        conversation_id=original.conversation_id,
        change_id=undo_id(original.change_id),
        timestamp=datetime.now(UTC).replace(tzinfo=None),
        action="management_undo",
        resource_type="management",
        resource_id=original.resource_id,
        status="success",
        details={
            "undo_of": str(original.change_id),
            "undo_of_audit_id": str(original.id),
            "inverse": inverse,
            "conversation_id": str(original.conversation_id)
            if original.conversation_id
            else None,
            "change": change,
        },
    )
    db.add(row)
    db.flush()
    return row


def conversation_changes(
    db: Session, account_id: UUID, user_id: UUID, conversation_id: UUID
) -> list[models.AuditLog]:
    """List the owner's change and Undo lines of one conversation, oldest first.

    Bounded by the conversation's turn limit and the plan size, so no paging.
    """
    log = models.AuditLog
    return list(
        db.scalars(
            select(log)
            .where(
                log.account_id == account_id,
                log.user_id == user_id,
                log.conversation_id == conversation_id,
                log.action.in_(("management_change", "management_undo")),
            )
            .order_by(log.timestamp, log.id)
            .limit(500)
        )
    )
