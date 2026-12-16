"""A private proposal, its signed review and verified public outcome."""

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import DateTime, ForeignKey, Index
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base


class Contribution(Base):
    """Only the result may change after human confirmation."""

    __tablename__ = "contribution"
    __table_args__ = (
        Index("ix_contribution_owner", "account_id", "user_id", "updated_at"),
        Index("ix_contribution_thread", "conversation_id", "confirmed_at", "id"),
    )

    account_id: Mapped[UUID] = mapped_column(
        ForeignKey("account.id", ondelete="CASCADE")
    )
    user_id: Mapped[UUID] = mapped_column(ForeignKey("user.id", ondelete="CASCADE"))
    conversation_id: Mapped[UUID] = mapped_column(
        ForeignKey("flow_conversation.id", ondelete="CASCADE")
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revision: Mapped[str]
    review: Mapped[dict[str, Any]] = mapped_column(JSONB)
    status: Mapped[str]
    result: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
