"""Owner-scoped, immutable dry runs and their application state."""

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import DateTime, ForeignKey, Index
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base


class ActionPlan(Base):
    """The signature covers payload and identity. Only the result may advance."""

    __tablename__ = "action_plan"
    __table_args__ = (
        Index("ix_action_plan_owner", "account_id", "user_id", "created_at"),
        Index("ix_action_plan_thread", "conversation_id", "created_at"),
    )

    account_id: Mapped[UUID] = mapped_column(
        ForeignKey("account.id", ondelete="CASCADE")
    )
    user_id: Mapped[UUID] = mapped_column(ForeignKey("user.id", ondelete="CASCADE"))
    conversation_id: Mapped[UUID] = mapped_column(
        ForeignKey("flow_conversation.id", ondelete="CASCADE")
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    digest: Mapped[str]
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB)
    status: Mapped[str]
    result: Mapped[dict[str, Any]] = mapped_column(JSONB)
