"""One bounded delivery receipt per destination, without message content."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import ForeignKey, Index, String, UniqueConstraint, text
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base


class NotificationDelivery(Base):
    """A pending attempt doubles as a durable timer."""

    __tablename__ = "notification_delivery"
    __table_args__ = (
        UniqueConstraint(
            "account_id",
            "item",
            "user_id",
            "channel",
            "phase",
            name="uq_notification_destination",
        ),
        Index(
            "ix_notification_members",
            "summary_id",
            "channel",
            postgresql_where=text("summary_id IS NOT NULL"),
        ),
        Index(
            "ix_notification_due",
            "due",
            "id",
            postgresql_where=text("due IS NOT NULL AND summary_id IS NULL"),
        ),
        Index(
            "ix_notification_lane",
            "channel",
            "due",
            "id",
            postgresql_where=text("due IS NOT NULL AND summary_id IS NULL"),
        ),
    )
    summary_id: Mapped[UUID | None]
    account_id: Mapped[UUID] = mapped_column(
        ForeignKey("account.id", ondelete="CASCADE")
    )
    user_id: Mapped[UUID] = mapped_column(ForeignKey("user.id", ondelete="CASCADE"))
    item: Mapped[str] = mapped_column(String(320))
    kind: Mapped[str] = mapped_column(String(48))
    phase: Mapped[str] = mapped_column(String(80))
    channel: Mapped[str] = mapped_column(String(80))
    state: Mapped[str] = mapped_column(String(16))
    reason: Mapped[str | None] = mapped_column(String(64))
    due: Mapped[datetime | None]
    expires: Mapped[datetime | None]
    attempts: Mapped[int] = mapped_column(default=0)


class NotificationEvent(Base):
    """Transactionally published request key, drained in membership pages."""

    __tablename__ = "notification_event"
    __table_args__ = (
        Index("ix_notification_event_category", "account_id", "kind", "due"),
        Index("ix_notification_event_due", "due", "id"),
        UniqueConstraint("account_id", "item", "phase", name="uq_notification_event"),
    )
    account_id: Mapped[UUID] = mapped_column(
        ForeignKey("account.id", ondelete="CASCADE")
    )
    item: Mapped[str] = mapped_column(String(320))
    kind: Mapped[str] = mapped_column(String(48))
    phase: Mapped[str] = mapped_column(String(80))
    due: Mapped[datetime]
    cursor: Mapped[UUID | None]
    recipient: Mapped[UUID | None]


class NotificationSummary(Base):
    """One open collection window and UTC daily limit per personal category."""

    __tablename__ = "notification_summary"
    __table_args__ = (
        UniqueConstraint(
            "account_id", "user_id", "kind", name="uq_notification_summary"
        ),
        Index(
            "ix_notification_summary_due",
            "due",
            "id",
            postgresql_where=text("due IS NOT NULL"),
        ),
    )
    account_id: Mapped[UUID] = mapped_column(
        ForeignKey("account.id", ondelete="CASCADE")
    )
    user_id: Mapped[UUID] = mapped_column(ForeignKey("user.id", ondelete="CASCADE"))
    kind: Mapped[str] = mapped_column(String(48))
    batch_id: Mapped[UUID]
    due: Mapped[datetime | None]
    available_at: Mapped[datetime]
