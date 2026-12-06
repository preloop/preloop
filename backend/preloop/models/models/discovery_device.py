"""What the server knows about one reporting device, beyond its fingerprint.

A discovery report names a workstation by a salted fingerprint. Since
reports carry a ``device`` block (hostname, signed-in OS user, OS version,
hardware model, serial number), the latest values are kept here, one row per
fingerprint, next to an optional admin-given label that overrides the
hostname in the console. The account's inventory switch refuses whole
reports, so with it off nothing new is written here.
"""

from datetime import datetime
from uuid import UUID

from sqlalchemy import DateTime, ForeignKey, String, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base

DEVICE_LABEL_MAX_LENGTH = 80
#: Column widths for the reported ``device`` block.
DEVICE_FIELD_LENGTHS = {
    "hostname": 255,
    "os_user": 128,
    "os_version": 64,
    "hardware_model": 128,
    "serial_number": 128,
}


class DiscoveryDevice(Base):
    """One reporting workstation in an account, keyed by its fingerprint."""

    __tablename__ = "discovery_device"
    __table_args__ = (
        UniqueConstraint(
            "account_id", "workstation_fingerprint", name="uq_discovery_device"
        ),
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
    account_id: Mapped[UUID] = mapped_column(
        ForeignKey("account.id", ondelete="CASCADE")
    )
    workstation_fingerprint: Mapped[str] = mapped_column(String(128))
    label: Mapped[str | None] = mapped_column(String(DEVICE_LABEL_MAX_LENGTH))
    label_updated_by_user_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("user.id", ondelete="SET NULL")
    )
    hostname: Mapped[str | None] = mapped_column(String(255))
    os_user: Mapped[str | None] = mapped_column(String(128))
    os_version: Mapped[str | None] = mapped_column(String(64))
    hardware_model: Mapped[str | None] = mapped_column(String(128))
    serial_number: Mapped[str | None] = mapped_column(String(128))
    cli_version: Mapped[str | None] = mapped_column(String(64))
    #: The Preloop user whose credential sent the latest report, if any.
    reported_by_user_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("user.id", ondelete="SET NULL")
    )
    reported_by_org_device_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("claude_org_device.id", ondelete="SET NULL")
    )
    reported_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
