"""Authenticated extension loads, separate from unbound seat telemetry."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import DateTime, ForeignKey, Index, String
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base


class ExtensionLoadLink(Base):
    """One load observed on an authenticated agent session and machine."""

    __tablename__ = "extension_load_link"
    __table_args__ = (
        Index("ix_extension_load_principal", "account_id", "agent_id", "observed_at"),
    )

    account_id: Mapped[UUID] = mapped_column(
        ForeignKey("account.id", ondelete="CASCADE")
    )
    agent_id: Mapped[UUID] = mapped_column(
        ForeignKey("managed_agent.id", ondelete="CASCADE")
    )
    session_id: Mapped[UUID] = mapped_column(
        ForeignKey("runtime_session.id", ondelete="CASCADE")
    )
    fingerprint: Mapped[str] = mapped_column(String(128))
    agent_kind: Mapped[str] = mapped_column(String(64))
    extension_kind: Mapped[str] = mapped_column(String(16))
    extension_id: Mapped[str] = mapped_column(String(128))
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
