"""Last subscription check and authenticated delivery for a repository."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import ForeignKey, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base


class TrackerHookReceipt(Base):
    """Keep delivery evidence separate from subscription registration."""

    __tablename__ = "tracker_hook_receipt"
    __table_args__ = (UniqueConstraint("tracker_id", "project_id"),)

    tracker_id: Mapped[UUID] = mapped_column(
        ForeignKey("tracker.id", ondelete="CASCADE")
    )
    project_id: Mapped[UUID] = mapped_column(
        ForeignKey("project.id", ondelete="CASCADE")
    )
    subscription: Mapped[str] = mapped_column(String(24), default="pending")
    checked_at: Mapped[datetime | None]
    delivered_at: Mapped[datetime | None]
    delivery_ref: Mapped[str | None] = mapped_column(String(64))
    event: Mapped[str | None] = mapped_column(String(100))
