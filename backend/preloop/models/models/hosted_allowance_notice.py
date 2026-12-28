"""One durable notice about an account's allowance for built-in models."""

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base

#: ``monthly`` and ``one_time`` are the two allowances a plan can carry.
#: ``introduction`` is the single notice an operator sends before the start.
ALLOWANCE_NOTICE_BASES = ("monthly", "one_time", "introduction")


class HostedAllowanceNotice(Base):
    """A line of the allowance that was crossed, and what was sent about it.

    One row per account, period, line and amount of the allowance. The amount
    is part of the key so that a raised allowance is warned about again; the
    same allowance never is. The row is also the delivery outbox: it is
    written before anything is sent, and ``delivered`` keeps who was reached,
    so a retry cannot write to the same person twice.
    """

    __tablename__ = "hosted_allowance_notice"
    __table_args__ = (
        UniqueConstraint(
            "account_id",
            "basis",
            "period",
            "limit_usd",
            "threshold",
            name="uq_hosted_allowance_notice",
        ),
        CheckConstraint(
            "basis IN ('monthly', 'one_time', 'introduction')",
            name="ck_hosted_allowance_notice_basis",
        ),
        CheckConstraint(
            "threshold IN (0, 50, 75, 90, 100)",
            name="ck_hosted_allowance_notice_threshold",
        ),
        Index(
            "ix_hosted_allowance_notice_due",
            "next_attempt",
            "id",
            postgresql_where=text("next_attempt IS NOT NULL"),
        ),
    )

    account_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("account.id", ondelete="CASCADE")
    )
    basis: Mapped[str] = mapped_column(String(16))
    # The month of a monthly allowance; the day metering began for one-time
    # credit, which has a single period.
    period: Mapped[date] = mapped_column(Date)
    # Percent of the allowance. Zero for the introduction.
    threshold: Mapped[int] = mapped_column(Integer)
    # Lower lines that one jump crossed together with ``threshold``.
    also_crossed: Mapped[list[int]] = mapped_column(
        JSONB, default=list, server_default="[]"
    )
    limit_usd: Mapped[Decimal] = mapped_column(Numeric(20, 10))
    spent_usd: Mapped[Decimal] = mapped_column(Numeric(20, 10))
    # User id -> "sent" | "off" | "failed".
    delivered: Mapped[dict[str, Any]] = mapped_column(
        JSONB, default=dict, server_default="{}"
    )
    attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    next_attempt: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
