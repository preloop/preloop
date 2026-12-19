"""Shared metadata of one step of an account's rollout plan."""

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, String, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base

PLAN_STEP_KEYS = ("team", "agents", "review", "presets", "controls", "reports")


class ConsolePlanStep(Base):
    """Owner, skip reason and audit history of one rollout step.

    There is deliberately no completion column: whether a step is verified is
    derived from live account evidence on each read, so a saved form or an
    earlier visit can never mark it done.

    Attributes:
        account_id: The account whose plan this is.
        step_key: One of ``PLAN_STEP_KEYS``.
        scope: The intended scope of the step (for example selected rails).
        owner_id: The membership responsible; ``None`` means the plan creator.
        assigned_by_id: Who handed the step to ``owner_id``.
        invitation_id: A pending invitation the step waits on; the current
            owner keeps the step until it is accepted.
        skipped_reason: Why the step can wait. Skipping satisfies nothing.
        skipped_by_id: Who skipped it.
        skipped_at: When it was skipped.
        history: Append-only list of ``{action, actor, at, ...}`` entries.
        revision: Compared on every write so a stale edit is refused.
    """

    __tablename__ = "console_plan_step"
    __table_args__ = (
        UniqueConstraint("account_id", "step_key", name="uq_console_plan_step"),
        CheckConstraint(
            "step_key IN ('team','agents','review','presets','controls','reports')",
            name="ck_console_plan_step_key",
        ),
        CheckConstraint(
            "skipped_reason IS NULL OR length(btrim(skipped_reason)) > 0",
            name="ck_console_plan_step_reason",
        ),
    )

    account_id: Mapped[UUID] = mapped_column(
        ForeignKey("account.id", ondelete="CASCADE"), index=True
    )
    step_key: Mapped[str] = mapped_column(String(16))
    scope: Mapped[dict[str, Any]] = mapped_column(
        JSONB, default=dict, server_default="{}"
    )
    owner_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("user.id", ondelete="SET NULL"), index=True
    )
    assigned_by_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("user.id", ondelete="SET NULL")
    )
    invitation_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("user_invitation.id", ondelete="SET NULL")
    )
    skipped_reason: Mapped[str | None] = mapped_column(String(1000))
    skipped_by_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("user.id", ondelete="SET NULL")
    )
    skipped_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    history: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, default=list, server_default="[]"
    )
    revision: Mapped[int] = mapped_column(default=1, server_default="1")
