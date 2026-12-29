"""Private, expiring MCP result mappings. Never part of account content."""

from typing import Any
from uuid import UUID

from sqlalchemy import ForeignKey, Index
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base


class ToolPlaceholder(Base):
    """Keep only ciphertext, opaque identifiers and the original delivery grants."""

    __tablename__ = "tool_placeholder"
    __table_args__ = (
        Index("ix_placeholder_account_expiry", "account_id", "retain_until"),
        Index("ix_placeholder_scope_expiry", "scope", "retain_until"),
    )

    account_id: Mapped[UUID] = mapped_column(
        ForeignKey("account.id", ondelete="CASCADE")
    )
    user_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("user.id", ondelete="CASCADE"), index=True
    )
    api_key_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("api_key.id", ondelete="CASCADE"), index=True
    )
    family_id: Mapped[UUID | None] = mapped_column(index=True)
    scope: Mapped[bytes]
    token: Mapped[str] = mapped_column(unique=True)
    fingerprint: Mapped[bytes | None] = mapped_column(unique=True)
    ciphertext: Mapped[str]
    grants: Mapped[dict[str, Any]] = mapped_column(JSONB)
    expires_at: Mapped[float]
    retain_until: Mapped[float] = mapped_column(index=True)
    holds: Mapped[dict[str, float]] = mapped_column(JSONB, default=dict)

    def to_dict(self) -> dict[str, Any]:
        """Do not serialize private material via the generic ORM helper."""
        return {}
