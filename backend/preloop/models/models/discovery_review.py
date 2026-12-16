"""Durable discovery work and its transactionally delivered Inbox event."""

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import DateTime, ForeignKey, Index, String, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base


class DiscoveryReview(Base):
    """One exact definition, observed release or device repair at a revision."""

    __tablename__ = "discovery_review"
    __table_args__ = (
        UniqueConstraint("account_id", "event_key", name="uq_discovery_review_event"),
        Index("ix_discovery_queue", "account_id", "state", "opened_at", "id"),
        Index("ix_discovery_subject", "account_id", "agent_kind", "kind", "subject"),
    )
    account_id: Mapped[UUID] = mapped_column(
        ForeignKey("account.id", ondelete="CASCADE")
    )
    rule_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("discovery_rule.id", ondelete="CASCADE")
    )
    revision: Mapped[int]
    event_key: Mapped[str] = mapped_column(String(64))
    agent_kind: Mapped[str] = mapped_column(String(64))
    kind: Mapped[str] = mapped_column(String(16))
    subject: Mapped[str] = mapped_column(String(128))
    state: Mapped[str] = mapped_column(String(16))
    facts: Mapped[dict[str, Any]] = mapped_column(JSONB)
    recipient_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("user.id", ondelete="SET NULL")
    )
    opened_by: Mapped[UUID | None] = mapped_column(
        ForeignKey("user.id", ondelete="SET NULL")
    )
    opened_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    closed_by: Mapped[UUID | None] = mapped_column(
        ForeignKey("user.id", ondelete="SET NULL")
    )


class DiscoveryNotice(Base):
    """The Inbox outbox. Only the routing key leaves the review transaction."""

    __tablename__ = "discovery_notice"
    review_id: Mapped[UUID] = mapped_column(
        ForeignKey("discovery_review.id", ondelete="CASCADE"), unique=True
    )


class DiscoveryReceipt(Base):
    """Minimal immutable delivery metadata. Never store paths or diagnostic text."""

    __tablename__ = "discovery_receipt"
    __table_args__ = (
        UniqueConstraint(
            "account_id",
            "workstation_fingerprint",
            "source_ref",
            "event_id",
            name="uq_discovery_receipt_event",
        ),
        Index(
            "ix_discovery_receipt_device",
            "account_id",
            "workstation_fingerprint",
            "received_at",
        ),
    )
    account_id: Mapped[UUID] = mapped_column(
        ForeignKey("account.id", ondelete="CASCADE")
    )
    workstation_fingerprint: Mapped[str] = mapped_column(String(128))
    source_ref: Mapped[UUID]
    event_id: Mapped[UUID]
    runner: Mapped[bool]
    platform: Mapped[str] = mapped_column(String(16))
    state: Mapped[str] = mapped_column(String(16))
    policy_hash: Mapped[str | None] = mapped_column(String(64))
    observed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
