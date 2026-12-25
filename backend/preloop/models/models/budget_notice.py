"""One durable Inbox item and its delivery outbox for a budget recipient."""

import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Index, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base


class BudgetNotice(Base):
    """Deduplicate projected crossings even for a period with no reset."""

    __tablename__ = "budget_notice"
    __table_args__ = (
        UniqueConstraint(
            "account_id",
            "policy_id",
            "period_start",
            "kind",
            "recipient",
            name="uq_budget_notice_crossing",
            postgresql_nulls_not_distinct=True,
        ),
        Index("ix_budget_notice_inbox", "account_id", "user_id", "period_start"),
        Index("ix_budget_notice_due", "next_attempt"),
    )

    account_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("account.id", ondelete="CASCADE")
    )
    policy_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("budget_policies.id", ondelete="CASCADE")
    )
    period_start: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    kind: Mapped[str]
    recipient: Mapped[str]
    user_id: Mapped[uuid.UUID | None]
    crossing_id: Mapped[uuid.UUID]
    spent: Mapped[float]
    projected: Mapped[float | None]
    threshold: Mapped[float | None]
    refused: Mapped[bool]
    advance_impossible: Mapped[bool]
    email: Mapped[str]
    mobile: Mapped[str]
    attempts: Mapped[int] = mapped_column(default=0)
    next_attempt: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
