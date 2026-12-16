"""Revoke pending agent authority without reopening a thread on recovery."""

from uuid import UUID

from preloop.models.crud import agent_settings
from sqlalchemy.orm import Session


def cancel_owner(db: Session, account_id: UUID, owner_id: UUID) -> None:
    """Persist the access-loss boundary even if the request itself is refused."""
    agent_settings.cancel(
        db, account_id, "Access changed. Start a new conversation.", owner_id=owner_id
    )
    db.commit()
