"""Management call journal shared by the broker and console decision handlers."""

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import DateTime, ForeignKey, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base


class AgentHold(Base):
    """One frozen request and its eventual linked audit receipts."""

    __tablename__ = "agent_hold"
    __table_args__ = (
        UniqueConstraint(
            "account_id", "user_id", "request_id", name="uq_agent_request"
        ),
    )

    account_id: Mapped[UUID] = mapped_column(
        ForeignKey("account.id", ondelete="CASCADE")
    )
    user_id: Mapped[UUID] = mapped_column(ForeignKey("user.id", ondelete="CASCADE"))
    request_id: Mapped[UUID]
    digest: Mapped[str]
    revision: Mapped[str]
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    status: Mapped[str]
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB)
    receipts: Mapped[list[dict[str, str]]] = mapped_column(JSONB)
