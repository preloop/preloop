"""Account-wide decisions about agent types and versions.

An ``agent_approval`` row says whether an agent type (``claude_code``,
``cursor``, ...) is approved on the account, optionally with a minimum
version and a list of blocked versions. ``agent_decision_event`` is the
append-only history behind it, mirroring ``extension_decision_event``.

No row means "nobody decided": discovered agents of that type need a
decision and are never treated as not allowed.
"""

from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    String,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base

AGENT_APPROVAL_STATES = ("approved", "unapproved", "unknown")


class AgentApproval(Base):
    """One agent-type decision shared by every device in an account."""

    __tablename__ = "agent_approval"
    __table_args__ = (
        UniqueConstraint("account_id", "agent_kind", name="uq_agent_approval"),
        CheckConstraint(
            "approval_state IN ('approved','unapproved','unknown')",
            name="agent_approval_state_check",
        ),
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
    account_id: Mapped[UUID] = mapped_column(
        ForeignKey("account.id", ondelete="CASCADE")
    )
    agent_kind: Mapped[str] = mapped_column(String(64))
    approval_state: Mapped[str] = mapped_column(String(16))
    revision: Mapped[int] = mapped_column(server_default="1")
    exact_version: Mapped[str | None] = mapped_column(String(64))
    min_version: Mapped[str | None] = mapped_column(String(64))
    blocked_versions: Mapped[list[str] | None] = mapped_column(JSONB)
    note: Mapped[str | None] = mapped_column(String(512))
    decided_by_user_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("user.id", ondelete="SET NULL")
    )
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class AgentDecisionEvent(Base):
    """One change to an account's agent-type decision."""

    __tablename__ = "agent_decision_event"
    __table_args__ = (
        Index("ix_agent_decision_event_account_created", "account_id", "created_at"),
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    account_id: Mapped[UUID] = mapped_column(
        ForeignKey("account.id", ondelete="CASCADE")
    )
    agent_kind: Mapped[str] = mapped_column(String(64))
    previous_state: Mapped[str | None] = mapped_column(String(16))
    new_state: Mapped[str] = mapped_column(String(16))
    revision: Mapped[int] = mapped_column(server_default="1")
    exact_version: Mapped[str | None] = mapped_column(String(64))
    min_version: Mapped[str | None] = mapped_column(String(64))
    blocked_versions: Mapped[list[str] | None] = mapped_column(JSONB)
    note: Mapped[str | None] = mapped_column(String(512))
    decided_by_user_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("user.id", ondelete="SET NULL")
    )
