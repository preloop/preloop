"""Append-only device receipts for the managed extension overlay."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, String
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base


class ExtensionReceipt(Base):
    """One delivery result exactly as one device reported it.

    ``ExtensionPolicyDelivery`` keeps only the newest result per device. Every
    report is also kept here, so a late or out-of-order report never rewrites
    the history. ``source`` is ``runner`` when the device's own runner
    credential sent it and ``manual`` when an administrator asserted it.
    Fetching the overlay never creates a receipt, and a receipt says that the
    settings were written, not that any extension was used.
    """

    __tablename__ = "extension_receipt"
    __table_args__ = (
        CheckConstraint(
            "result IN ('delivered','not_delivered','removed')",
            name="ck_extension_receipt_result",
        ),
        CheckConstraint(
            "source IN ('runner','manual')", name="ck_extension_receipt_source"
        ),
        Index(
            "ix_extension_receipt_history",
            "account_id",
            "agent_kind",
            "observed_at",
            "id",
        ),
        Index(
            "ix_extension_receipt_device",
            "account_id",
            "agent_kind",
            "workstation_fingerprint",
            "observed_at",
            "id",
        ),
    )

    account_id: Mapped[UUID] = mapped_column(
        ForeignKey("account.id", ondelete="CASCADE")
    )
    agent_kind: Mapped[str] = mapped_column(String(64))
    workstation_fingerprint: Mapped[str] = mapped_column(String(128))
    source: Mapped[str] = mapped_column(String(16))
    runner_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("flow_runner.id", ondelete="SET NULL")
    )
    reported_by_user_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("user.id", ondelete="SET NULL")
    )
    platform: Mapped[str] = mapped_column(String(16))
    result: Mapped[str] = mapped_column(String(16))
    policy_revision_hash: Mapped[str | None] = mapped_column(String(64))
    reason: Mapped[str | None] = mapped_column(String(500))
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
