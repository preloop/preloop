"""Transactional idempotency and audit records for management calls."""

from collections.abc import Callable
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import select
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
