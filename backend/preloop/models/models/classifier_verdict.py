"""Classifier detector verdict cache and per-session segment state (#2760).

Both tables hold no scanned text. A segment is identified only by its
``segment_key``: an HMAC under a per-account secret of the classifier's
configuration hash, the segment's role and its normalized text.
"""

from datetime import datetime
from typing import Optional
import uuid

from sqlalchemy import (
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from preloop.models.models.base import Base


class ClassifierVerdict(Base):
    """One cached classifier verdict for one segment.

    The cache stores the verdict, category and confidence; the classifier's
    ``threshold`` is applied at evaluation, so changing it never rescans.
    ``config_hash`` covers everything the classifier is asked (model,
    policy, categories, examples, template version), so changing any of it
    misses every old row.
    """

    __tablename__ = "classifier_verdict"
    __table_args__ = (
        UniqueConstraint(
            "account_id",
            "classifier_name",
            "config_hash",
            "segment_key",
            name="uq_classifier_verdict_segment",
        ),
        Index("ix_classifier_verdict_expires_at", "expires_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    account_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("account.id", ondelete="CASCADE"),
        nullable=False,
    )
    classifier_name: Mapped[str] = mapped_column(String(64), nullable=False)
    config_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    segment_key: Mapped[str] = mapped_column(String(64), nullable=False)
    verdict: Mapped[str] = mapped_column(
        String(16), nullable=False, comment="sensitive | clean"
    )
    category: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    confidence: Mapped[float] = mapped_column(Float, nullable=False)
    model_alias: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    latency_ms: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    last_used_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        comment="Refreshed on use; the daily sweep deletes expired rows",
    )


class ClassifierSegmentState(Base):
    """What a runtime session has already done with one flagged segment.

    ``approved_at`` is set when a human approved a hold for the segment under
    the rule, so later turns of the same session do not ask again.
    ``hit_at`` is set when the first hit row was written, so repeat denials
    of the same segment write an audit row but no new hit or notification.
    """

    __tablename__ = "classifier_segment_state"
    __table_args__ = (
        UniqueConstraint(
            "account_id",
            "runtime_session_id",
            "rule_id",
            "segment_key",
            name="uq_classifier_segment_state",
        ),
        Index("ix_classifier_segment_state_expires_at", "expires_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    account_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("account.id", ondelete="CASCADE"),
        nullable=False,
    )
    runtime_session_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), nullable=False
    )
    rule_id: Mapped[str] = mapped_column(String(255), nullable=False)
    segment_key: Mapped[str] = mapped_column(String(64), nullable=False)
    approved_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    hit_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
