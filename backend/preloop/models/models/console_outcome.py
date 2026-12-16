"""Outcomes an account chose on Start, kept apart from any setup they lead to."""

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, String, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base

OUTCOME_CHOICES = ("approve", "review", "govern", "automate", "team")


class ConsoleOutcome(Base):
    """One chosen outcome per account and choice.

    A row records intent only. It never grants access, never writes setup and
    never marks a step done: plan progress is derived from account evidence on
    every read.

    Attributes:
        account_id: The account the outcome belongs to.
        choice: One of ``OUTCOME_CHOICES``.
        chosen_by_id: The membership that first chose it, if still present.
        chosen_at: When it was first chosen. Re-choosing keeps the first time.
        targets: Optional references the rail resumes with (server, flow,
            tracker ids). Never credentials.
        revision: Bumped on every change to this row.
    """

    __tablename__ = "console_outcome"
    __table_args__ = (
        UniqueConstraint("account_id", "choice", name="uq_console_outcome_choice"),
        CheckConstraint(
            "choice IN ('approve','review','govern','automate','team')",
            name="ck_console_outcome_choice",
        ),
    )

    account_id: Mapped[UUID] = mapped_column(
        ForeignKey("account.id", ondelete="CASCADE"), index=True
    )
    choice: Mapped[str] = mapped_column(String(16))
    chosen_by_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("user.id", ondelete="SET NULL")
    )
    chosen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    targets: Mapped[dict[str, Any]] = mapped_column(
        JSONB, default=dict, server_default="{}"
    )
    revision: Mapped[int] = mapped_column(default=1, server_default="1")
