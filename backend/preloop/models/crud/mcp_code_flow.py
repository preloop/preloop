"""Version storage and atomic transitions for Code Mode flows."""

from typing import Any
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from preloop.models import models


def owned(
    db: Session, *, account_id: UUID, owner_id: UUID, flow_id: UUID, lock: bool = False
) -> models.Flow | None:
    """Read the current owner-scoped definition and serialize concurrent edits."""
    flow = models.Flow
    scope = (
        flow.id == flow_id,
        flow.account_id == account_id,
        flow.created_by_user_id == owner_id,
        flow.agent_type == "mcp_code",
        flow.retired_at.is_(None),
    )
    if lock and db.get_bind().dialect.name == "sqlite":
        db.execute(update(flow).where(*scope).values(updated_at=flow.updated_at))
    query = select(flow).where(*scope).execution_options(populate_existing=True)
    return db.scalar(query.with_for_update() if lock else query)


def version(db: Session, flow: models.Flow, number: int) -> str | None:
    """Read only the encrypted definition belonging to this flow and owner."""
    row = models.MCPCodeFlowVersion
    return db.scalar(
        select(row.definition).where(
            row.flow_id == flow.id,
            row.owner_id == flow.created_by_user_id,
            row.version == number,
        )
    )


def append(
    db: Session,
    flow: models.Flow,
    number: int,
    definition: str,
    *,
    schedule: dict[str, Any] | None,
) -> None:
    """Append within the locked flow transaction, discarding any prior review."""
    trigger = "schedule" if schedule else "manual"
    flow.trigger_event_source = trigger
    flow.trigger_event_types = [trigger]
    flow.schedule_config = schedule
    flow.agent_config = {"code_version": number}
    flow.is_enabled = False
    db.add(
        models.MCPCodeFlowVersion(
            flow_id=flow.id,
            owner_id=flow.created_by_user_id,
            version=number,
            definition=definition,
        )
    )
    db.flush()


def publish(db: Session, flow: models.Flow, digest: str | None) -> None:
    """Commit a reviewed version, a disabled draft or an explicit revocation."""
    config = {"code_version": flow.agent_config["code_version"]}
    if digest is not None:
        config["code_review"] = digest
    flow.agent_config = config
    flow.is_enabled = digest is not None
    db.commit()
    db.refresh(flow)


def active_owner(db: Session, flow: models.Flow) -> models.User | None:
    """Resolve current membership without relying on the session's cached user."""
    return db.scalar(
        select(models.User)
        .where(
            models.User.id == flow.created_by_user_id,
            models.User.account_id == flow.account_id,
            models.User.is_active.is_(True),
        )
        .execution_options(populate_existing=True)
    )
