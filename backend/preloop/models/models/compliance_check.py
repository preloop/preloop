"""Immutable control snapshots and the weekly project delivery ledger."""

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import DateTime, ForeignKey, Index, text, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base


class ComplianceCheck(Base):
    """Coverage and evidence as observed at check time, including silent devices."""

    __tablename__ = "compliance_check"
    __table_args__ = (Index("ix_checks_account_time", "account_id", "created_at"),)
    account_id: Mapped[UUID] = mapped_column(
        ForeignKey("account.id", ondelete="CASCADE")
    )
    owner_id: Mapped[UUID]
    snapshot: Mapped[dict[str, Any]] = mapped_column(JSONB)


class DeliverySchedule(Base):
    """One local wall-clock schedule per account and project."""

    __tablename__ = "delivery_schedule"
    __table_args__ = (UniqueConstraint("account_id", "project_id"),)
    account_id: Mapped[UUID] = mapped_column(
        ForeignKey("account.id", ondelete="CASCADE")
    )
    project_id: Mapped[UUID] = mapped_column(
        ForeignKey("project.id", ondelete="CASCADE")
    )
    owner_id: Mapped[UUID]
    settings: Mapped[dict[str, Any]] = mapped_column(JSONB)
    revision: Mapped[int]
    next_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


class DeliveryReceipt(Base):
    """A single recipient's result for a scheduled occurrence."""

    __tablename__ = "delivery_receipt"
    __table_args__ = (
        Index(
            "ix_delivery_receipt_execution_id",
            "execution_id",
            postgresql_where=text("execution_id IS NOT NULL"),
        ),
        UniqueConstraint("schedule_id", "due_at", "recipient_id"),
        Index("ix_report_recipient", "recipient_id", "due_at"),
    )
    schedule_id: Mapped[UUID] = mapped_column(
        ForeignKey("delivery_schedule.id", ondelete="CASCADE")
    )
    due_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    recipient_id: Mapped[UUID]
    execution_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("flow_execution.id", ondelete="SET NULL")
    )
    status: Mapped[str]
    email: Mapped[str]
