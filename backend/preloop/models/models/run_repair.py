"""Caller-scoped receipt for one confirmed Fix and run again plan."""

from typing import Any, Optional
from uuid import UUID

from sqlalchemy import ForeignKey, Index, Integer, String, text, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base

#: Receipt states. ``applying`` is held by exactly one request at a time.
REPAIR_STATES = (
    "applying",
    "save_failed",
    "saved",
    "retry_failed",
    "started",
)


class RunRepair(Base):
    """One request id per confirmed plan, with the save and retry recorded apart.

    The unique ``(account_id, user_id, request_id)`` key makes a resubmitted
    plan (after a lost response or a double click) return this receipt instead
    of saving or starting a second run.
    """

    __tablename__ = "run_repair"
    __table_args__ = (
        Index(
            "ix_run_repair_child_execution_id",
            "child_execution_id",
            postgresql_where=text("child_execution_id IS NOT NULL"),
        ),
        UniqueConstraint(
            "account_id", "user_id", "request_id", name="uq_run_repair_request"
        ),
    )

    account_id: Mapped[UUID] = mapped_column(
        ForeignKey("account.id", ondelete="CASCADE"), index=True
    )
    user_id: Mapped[UUID] = mapped_column(ForeignKey("user.id", ondelete="CASCADE"))
    request_id: Mapped[UUID]
    execution_id: Mapped[UUID] = mapped_column(
        ForeignKey("flow_execution.id", ondelete="CASCADE"), index=True
    )
    flow_id: Mapped[UUID] = mapped_column(ForeignKey("flow.id", ondelete="CASCADE"))
    plan_digest: Mapped[str] = mapped_column(String(64))
    revision_before: Mapped[int] = mapped_column(Integer)
    revision_after: Mapped[Optional[int]] = mapped_column(Integer)
    changes: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    state: Mapped[str] = mapped_column(String(16), default="applying")
    child_execution_id: Mapped[Optional[UUID]] = mapped_column(
        ForeignKey("flow_execution.id", ondelete="SET NULL")
    )
    save_audit_id: Mapped[Optional[UUID]]
    retry_audit_id: Mapped[Optional[UUID]]
    error: Mapped[Optional[str]] = mapped_column(Text)
