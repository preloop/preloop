"""Per-device record of the managed extension overlay a device last applied."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base


class ExtensionPolicyDelivery(Base):
    """What one device reported after trying to write the enforcement overlay.

    ``state`` is ``delivered`` when the device wrote ``policy_revision_hash``,
    ``not_delivered`` when it could not (``reason`` says why) and ``removed``
    when enforcement was turned off and the device deleted its overlay.
    """

    __tablename__ = "extension_policy_delivery"
    __table_args__ = (
        UniqueConstraint(
            "account_id",
            "agent_kind",
            "workstation_fingerprint",
            name="uq_extension_policy_delivery_device",
        ),
        CheckConstraint(
            "state IN ('delivered','not_delivered','removed')",
            name="extension_policy_delivery_state_check",
        ),
    )
    account_id: Mapped[UUID] = mapped_column(
        ForeignKey("account.id", ondelete="CASCADE"), index=True
    )
    agent_kind: Mapped[str] = mapped_column(String(64))
    workstation_fingerprint: Mapped[str] = mapped_column(String(128))
    platform: Mapped[str] = mapped_column(String(16))
    state: Mapped[str] = mapped_column(String(16))
    policy_revision_hash: Mapped[str | None] = mapped_column(String(64))
    reason: Mapped[str | None] = mapped_column(String(500))
    target_path: Mapped[str | None] = mapped_column(String(500))
    reported_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    receipt_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("extension_receipt.id", ondelete="SET NULL")
    )
