"""Reviewable, single-use policy changes."""

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import DateTime, ForeignKey, Index, String, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base


class PolicyProposal(Base):
    """Keep immutable review evidence separate from executable tool approvals."""

    __tablename__ = "policy_proposal"
    __table_args__ = (
        Index(
            "ix_policy_notice_due",
            "notice_at",
            postgresql_where=text("notice_at IS NOT NULL"),
        ),
        Index("ix_policy_queue", "account_id", "status", "expires_at"),
        Index("ix_policy_author", "account_id", "author", "created_at"),
    )

    account_id: Mapped[UUID] = mapped_column(
        ForeignKey("account.id", ondelete="CASCADE")
    )
    proposer: Mapped[dict[str, Any]] = mapped_column(JSONB)
    author: Mapped[str] = mapped_column(String(64))
    base_digest: Mapped[str] = mapped_column(String(64))
    patch: Mapped[dict[str, Any]] = mapped_column(JSONB)
    review: Mapped[dict[str, Any]] = mapped_column(JSONB)
    status: Mapped[str] = mapped_column(String(16), default="pending")
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    decided_by: Mapped[UUID | None]
    delivery: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    notice_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
