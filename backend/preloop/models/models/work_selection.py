"""Scoped work selections: frozen bulk targets and one receipt per target."""

import uuid
from datetime import datetime
from typing import Any, Dict, Optional

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base

#: How a selection's targets may be acted on.
SELECTION_KINDS = ("run", "flow", "runner")
SELECTION_ACTIONS = ("stop", "pause", "resume", "retire", "restore")
#: Stored states. ``expired`` is derived from ``expires_at`` at read time.
SELECTION_STATES = ("previewed", "applying", "applied")


class WorkSelection(Base):
    """One previewed bulk action over a frozen set of targets.

    The person who previewed it is the only one who may apply it, within
    ``expires_at``. ``idempotency_key`` is set by the first apply; a replay
    with the same key returns the stored receipts.
    """

    __tablename__ = "work_selection"
    __table_args__ = (
        CheckConstraint(
            "kind IN ('run', 'flow', 'runner')", name="ck_work_selection_kind"
        ),
        CheckConstraint(
            "state IN ('previewed', 'applying', 'applied')",
            name="ck_work_selection_state",
        ),
        Index("ix_work_selection_account_created", "account_id", "created_at"),
    )

    account_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("account.id", ondelete="CASCADE"),
        nullable=False,
    )
    actor_user_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("user.id", ondelete="SET NULL"),
        nullable=True,
    )
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    action: Mapped[str] = mapped_column(String(16), nullable=False)
    query_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    filters: Mapped[Dict[str, Any]] = mapped_column(
        JSONB, nullable=False, default=dict, server_default="{}"
    )
    state: Mapped[str] = mapped_column(
        String(16), nullable=False, default="previewed", server_default="previewed"
    )
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    idempotency_key: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    applied_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class WorkSelectionItem(Base):
    """One frozen target of a selection with its preview and apply receipts."""

    __tablename__ = "work_selection_item"
    __table_args__ = (
        UniqueConstraint(
            "selection_id", "target_id", name="uq_work_selection_item_target"
        ),
        Index(
            "ix_work_selection_item_selection_position", "selection_id", "position"
        ),
    )

    selection_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("work_selection.id", ondelete="CASCADE"),
        nullable=False,
    )
    #: Preview order, for stable item pages.
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    target_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    #: Revision snapshot: flow config_revision, runner revision or run status.
    revision: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    name: Mapped[Optional[str]] = mapped_column(String(300), nullable=True)
    subject: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)
    preview_outcome: Mapped[str] = mapped_column(String(16), nullable=False)
    preview_reason: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    apply_outcome: Mapped[Optional[str]] = mapped_column(String(16), nullable=True)
    apply_reason: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    applied_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
