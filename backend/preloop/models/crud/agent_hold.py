"""Transactional idempotency and audit records for management calls."""

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import crud_audit_log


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


def stage_receipts(db: Session, row: models.AgentHold) -> None:
    """Record each change once inside the handler's own mutation transaction.

    The caller locks the request, checks its state, and verifies all target
    versions under lock. A handler rollback also rolls back these audit rows.
    """
    receipts = []
    for index, change in enumerate(row.payload["changes"]):
        event = crud_audit_log.log_action(
            db,
            account_id=row.account_id,
            user_id=row.user_id,
            action="management_change",
            resource_type="management",
            resource_id=change["id"],
            status="success",
            details={
                "via": "Preloop agent",
                "operation_id": row.payload["operation_id"],
                "agent_id": row.payload["agent_id"],
                "conversation_id": row.payload["conversation_id"],
                "change_id": f"{row.id}:{index}",
                "request_id": str(row.request_id),
                "decision_digest": row.digest,
                "change": change,
            },
            commit=False,
        )
        receipts.append({"object_id": change["id"], "audit_id": str(event.id)})
    row.receipts = receipts
    row.status = "committed"
    db.flush()
