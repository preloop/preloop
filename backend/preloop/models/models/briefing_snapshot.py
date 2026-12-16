"""Operational measurements for Home, partitioned by visible scope."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import BigInteger, ForeignKey, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base


class BriefingSnapshot(Base):
    """Last observed count in a UTC bucket. No subjects or event payloads."""

    __tablename__ = "briefing_snapshot"
    __table_args__ = (
        UniqueConstraint(
            "account_id", "scope", "metric", "bucket", name="uq_briefing_sample"
        ),
    )
    account_id: Mapped[UUID] = mapped_column(
        ForeignKey("account.id", ondelete="CASCADE")
    )
    scope: Mapped[str] = mapped_column(String(64))
    metric: Mapped[str] = mapped_column(String(48))
    bucket: Mapped[datetime]
    observed_at: Mapped[datetime]
    value: Mapped[int] = mapped_column(BigInteger)
