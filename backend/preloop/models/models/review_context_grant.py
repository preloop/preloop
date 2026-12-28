"""Private approval for one pinned dependency set on a hosted review flow."""

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import DateTime, ForeignKey, Index, String, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base


class ReviewContextGrant(Base):
    """Retain revoked approvals. A replacement has a new identity."""

    __tablename__ = "review_context_grant"
    __table_args__ = (
        Index(
            "uq_review_context_grant_active",
            "flow_id",
            unique=True,
            postgresql_where=text("revoked_at IS NULL"),
        ),
    )
    account_id: Mapped[UUID] = mapped_column(
        ForeignKey("account.id", ondelete="CASCADE")
    )
    flow_id: Mapped[UUID] = mapped_column(ForeignKey("flow.id", ondelete="CASCADE"))
    granted_by_user_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("user.id", ondelete="SET NULL")
    )
    scope: Mapped[dict[str, Any]] = mapped_column(JSONB)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_by_user_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("user.id", ondelete="SET NULL")
    )


class ReviewContextReceipt(Base):
    """Controller-only commitment to one run's original source and read evidence."""

    __tablename__ = "review_context_receipt"
    id: Mapped[UUID] = mapped_column(
        ForeignKey("flow_execution.id", ondelete="CASCADE"), primary_key=True
    )
    grant_id: Mapped[UUID] = mapped_column(
        ForeignKey("review_context_grant.id", ondelete="CASCADE")
    )
    digest: Mapped[str] = mapped_column(String(64))
