"""Transactional idempotency and audit records for management calls."""

from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid5

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import action_receipt


def get(
    db: Session,
    account_id: UUID,
    user_id: UUID,
    request_id: UUID,
    *,
    lock: bool = False,
) -> models.AgentHold | None:
    """Retrieve a request within the exact account and owner scope."""
    query = db.query(models.AgentHold).filter_by(
        account_id=account_id, user_id=user_id, request_id=request_id
    )
    if lock:
        query = query.populate_existing().with_for_update()
    return query.one_or_none()


def freeze(
    db: Session,
    *,
    account_id: UUID,
    user_id: UUID,
    request_id: UUID,
    revision: str,
    digest: str,
    expires_at: datetime,
    payload: dict[str, Any],
    held: bool,
) -> models.AgentHold:
    """Keep the original immutable request if two workers present the same key."""
    db.execute(
        insert(models.AgentHold)
        .values(
            account_id=account_id,
            user_id=user_id,
            request_id=request_id,
            revision=revision,
            digest=digest,
            expires_at=expires_at,
            payload=payload,
            status="held" if held else "ready",
            receipts=[],
        )
        .on_conflict_do_nothing(constraint="uq_agent_request")
    )
    db.commit()
    row = get(db, account_id, user_id, request_id)
    if row is None:
        raise LookupError("Management request unavailable")
    return row


def stage_receipts(
    db: Session,
    row: models.AgentHold,
    inverse: Callable[[str, dict[str, Any]], dict[str, Any]] | None = None,
) -> None:
    """Record each change once inside the handler's own mutation transaction.

    The caller locks the request, checks its state, and verifies all target
    versions under lock. A handler rollback also rolls back these audit rows.

    Args:
        db: The mutation transaction.
        row: The locked request.
        inverse: Resolves the inverse of one change from the operation id.
    """
    receipts = []
    for change in row.payload["changes"]:
        event = action_receipt.record_change(
            db,
            row,
            change,
            inverse(row.payload["operation_id"], change) if inverse else None,
        )
        receipts.append({"object_id": change["id"], "audit_id": str(event.id)})
    row.receipts = receipts
    row.status = "committed"
    db.flush()


def begin(db: Session, row: models.AgentHold) -> None:
    """Consume a locked request before a handler that may not commit runs.

    Such a handler can deliver outside the database, or leave its session
    uncommitted. Marking the request first makes it single use: it can never
    be dispatched twice. Its receipt is written by ``complete`` only after
    the handler reports success.
    """
    row.status = "applying"
    db.commit()


def complete(
    db: Session,
    account_id: UUID,
    user_id: UUID,
    request_id: UUID,
    digest: str,
    inverse: Callable[[str, dict[str, Any]], dict[str, Any]] | None = None,
) -> None:
    """Write the receipts of a consumed request whose handler succeeded."""
    row = get(db, account_id, user_id, request_id, lock=True)
    if row is not None and row.status == "applying" and row.digest == digest:
        stage_receipts(db, row, inverse)
    db.commit()


def fail(
    db: Session, account_id: UUID, user_id: UUID, request_id: UUID, digest: str
) -> None:
    """Close a consumed request whose handler refused or did not answer.

    It stays closed: the outcome is unknown, so it is never sent again.
    """
    row = get(db, account_id, user_id, request_id, lock=True)
    if row is not None and row.status == "applying" and row.digest == digest:
        row.status = "failed"
    db.commit()


def conversation_decisions(
    db: Session, thread: models.FlowConversation, *, offset: int, limit: int
) -> list[models.AgentHold]:
    """Return only the owner's journal for this account and hosted conversation."""
    hold = models.AgentHold
    return list(
        db.scalars(
            select(hold)
            .where(
                hold.account_id == thread.account_id,
                hold.user_id == thread.owner_user_id,
                hold.payload["agent_id"].astext == "preloop_agent",
                hold.payload["conversation_id"].astext == str(thread.id),
            )
            .order_by(hold.created_at.desc(), hold.id.desc())
            .offset(offset)
            .limit(limit)
        )
    )


def changes_today(
    db: Session, account_id: UUID, user_id: UUID, now: datetime | None = None
) -> int:
    """Count objects changed through the agent for one person this UTC day.

    Bounded by ``ix_agent_hold_person_day``: one person's requests frozen
    since midnight, never an account's history.
    """
    hold = models.AgentHold
    instant = (now or datetime.now(UTC)).astimezone(UTC)
    start = instant.replace(hour=0, minute=0, second=0, microsecond=0)
    return int(
        db.scalar(
            select(
                func.coalesce(func.sum(func.jsonb_array_length(hold.receipts)), 0)
            ).where(
                hold.account_id == account_id,
                hold.user_id == user_id,
                hold.created_at >= start.replace(tzinfo=None),
                hold.status == "committed",
            )
        )
        or 0
    )


def denied(db: Session, hold: models.AgentHold) -> bool:
    """Whether the person refused this request, rather than it being closed."""
    if hold.status != "cancelled":
        return False
    log = models.AuditLog
    return bool(
        db.scalar(
            select(log.id)
            .where(
                log.account_id == hold.account_id,
                log.user_id == hold.user_id,
                log.action == "agent.deny",
                log.resource_id == str(hold.request_id),
            )
            .limit(1)
        )
    )


def committed_receipts(db: Session, hold: models.AgentHold) -> list[dict[str, str]]:
    """Match every committed object to its exact scoped, successful audit receipt."""
    db.refresh(hold)
    changes = hold.payload["changes"]
    if hold.status != "committed" or not changes or len(changes) != len(hold.receipts):
        raise ValueError("Incomplete change receipt")
    log = models.AuditLog
    events = {
        str(event.id): event
        for event in db.scalars(
            select(log).where(
                log.account_id == hold.account_id,
                log.user_id == hold.user_id,
                log.acting_agent_id == hold.payload["agent_id"],
                log.conversation_id == UUID(hold.payload["conversation_id"]),
                log.action == "management_change",
                log.status == "success",
                log.id.in_([UUID(r["audit_id"]) for r in hold.receipts]),
            )
        )
    }
    for change, receipt in zip(changes, hold.receipts, strict=True):
        event = events.get(receipt["audit_id"])
        if (
            not event
            or event.change_id != uuid5(hold.id, change["id"])
            or event.resource_id != change["id"]
            or receipt["object_id"] != change["id"]
            or not event.details
            or event.details.get("decision_digest") != hold.digest
            or event.details.get("approval_ids") != hold.payload.get("approval_ids")
            or event.details.get("request_id") != str(hold.request_id)
            or event.details.get("operation_id") != hold.payload["operation_id"]
            or event.details.get("change") != change
        ):
            raise ValueError("Unverified change receipt")
    return hold.receipts
