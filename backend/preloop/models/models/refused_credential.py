"""What still uses a credential after it was stopped."""

import uuid
from datetime import datetime
from typing import Optional

from sqlalchemy import DateTime, ForeignKey, Index, Integer, String
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base


class RefusedCredential(Base):
    """One counter for each stopped key, however often it is tried.

    A deleted key leaves its row here, so that it still belongs to an account
    when somebody keeps using it. Only the fingerprint of the key is kept.

    Attributes:
        key_hash: Fingerprint the presented key is found by.
        api_key_id: The key, which may be deleted.
        key_name: Its name when it was stopped.
        user_id: The person whose key it is.
        managed_agent_id: The agent it was issued to.
        reason: Why the last attempt was refused.
        refused_count: Attempts since the stop. Zero until the first one.
        first_refused_at: The first of them.
        last_refused_at: The last of them.
        deleted_at: When the key was deleted.
    """

    __tablename__ = "refused_credential"
    __table_args__ = (
        Index("ix_refused_credential_agent", "account_id", "managed_agent_id"),
    )

    account_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("account.id", ondelete="CASCADE"),
        nullable=False,
    )
    key_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    api_key_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    key_name: Mapped[str] = mapped_column(String(100), nullable=False)
    user_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("user.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )
    managed_agent_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True), nullable=True
    )
    reason: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    refused_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    first_refused_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_refused_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    deleted_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
