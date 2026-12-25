"""Cloud funding is separate from conversation spend."""

from datetime import date
from uuid import UUID

from sqlalchemy import CheckConstraint, ForeignKey, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base


class ContributionQuota(Base):
    """One serialized UTC calendar bucket per account."""

    __tablename__ = "contribution_quota"
    __table_args__ = (
        UniqueConstraint("account_id", "month", name="uq_contribution_month"),
        CheckConstraint("used >= 0 AND reserved >= 0", name="ck_contribution_balance"),
    )

    account_id: Mapped[UUID] = mapped_column(
        ForeignKey("account.id", ondelete="CASCADE")
    )
    month: Mapped[date]
    used: Mapped[int]
    reserved: Mapped[int]
