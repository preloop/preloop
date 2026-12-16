"""One audit line per object in a locked management mutation."""

from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4, uuid5

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from preloop.models import models


def record_change(
    db: Session, row: models.AgentHold, change: dict[str, Any]
) -> models.AuditLog:
    """Stage an admitted, redacted projection without committing the handler.

    Args:
        db: The mutation transaction, after locking and checking object versions.
        row: Frozen request with the authenticated person's identity.
        change: One redacted Change.preview from the admitted plan.

    Returns:
        The original receipt when a concurrent retry loses the unique insert.
    """
    log = models.AuditLog
    payload = row.payload
    change_id = uuid5(row.id, change["id"])
    details = {
        "via": "Preloop agent",
        "operation_id": payload["operation_id"],
        "tool": payload["operation_id"],
        "agent_id": payload["agent_id"],
        "conversation_id": payload["conversation_id"],
        "plan_id": payload.get("plan_id"),
        "change_id": str(change_id),
        "request_id": str(row.request_id),
        "decision_digest": row.digest,
        "change": change,
        "inverse_ref": change.get("inverse_ref"),
        "expires_at": change.get("expires_at"),
        "undo_reason": change.get("undo_reason"),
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
