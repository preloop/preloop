"""One private agent ceiling and its one-time issuance receipt."""

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import ForeignKey, String, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base


class AgentAccess(Base):
    """Keep immutable public identifiers after deletion to reject late retries."""

    __tablename__ = "agent_access"
    __table_args__ = (
        UniqueConstraint("account_id", "user_id", "operation_id"),
        UniqueConstraint("agent_id"),
        UniqueConstraint("tool_set_id"),
    )
    account_id: Mapped[UUID] = mapped_column(
        ForeignKey("account.id", ondelete="CASCADE")
    )
    user_id: Mapped[UUID]
    operation_id: Mapped[UUID]
    agent_id: Mapped[UUID | None]
    tool_set_id: Mapped[UUID | None]
    credential_id: Mapped[UUID | None]
    issued_at: Mapped[datetime | None]
    previous_credential_id: Mapped[UUID | None]
    revision: Mapped[str | None] = mapped_column(String(64))
    scope_revision: Mapped[str | None] = mapped_column(String(64))
    # Only route identities and the approval workflow. A pre-issue cancellation
    # has no ceiling and consumes the operation id without creating an agent.
    selection: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
