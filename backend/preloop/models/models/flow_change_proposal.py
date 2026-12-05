"""Immutable review documents for proposed flow configuration changes."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import DateTime, ForeignKey, Index, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base


class FlowChangeProposal(Base):
    """A proposal binds its author, target, base and review content by digest."""

    __tablename__ = "flow_change_proposal"

    __table_args__ = (
        Index("ix_flow_change_proposal_queue", "account_id", "created_at", "id"),
    )

    account_id: Mapped[UUID] = mapped_column(
        ForeignKey("account.id", ondelete="CASCADE")
    )
    project_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("project.id", ondelete="CASCADE")
    )
    flow_id: Mapped[UUID] = mapped_column(ForeignKey("flow.id", ondelete="CASCADE"))
    digest: Mapped[str] = mapped_column(String(64), unique=True)
    document: Mapped[str] = mapped_column(Text)
    proposer_flow_id: Mapped[UUID | None] = mapped_column(index=True)
    proposer_execution_id: Mapped[UUID | None] = mapped_column(index=True)
    status: Mapped[str] = mapped_column(String(16), server_default="pending")
    note: Mapped[str | None] = mapped_column(Text)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    decided_by: Mapped[UUID | None]
    applied_revision: Mapped[int | None]
