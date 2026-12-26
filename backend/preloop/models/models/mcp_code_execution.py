"""Code Mode receipts. Seal concrete write requests and never store source or output."""

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import JSON, DateTime, ForeignKey, String, false
from sqlalchemy.orm import Mapped, mapped_column

from preloop.models.db.encrypted_types import EncryptedText

from .base import Base


class MCPCodeExecution(Base):
    """The bounded ordered child list is updated under the execution row lock."""

    __tablename__ = "mcp_code_execution"

    account_id: Mapped[UUID] = mapped_column(
        ForeignKey("account.id", ondelete="CASCADE"), index=True
    )
    identity: Mapped[dict[str, str | None]] = mapped_column(JSON)
    source_digest: Mapped[str] = mapped_column(String(64))
    mode: Mapped[str] = mapped_column(String(16))
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    cancel_requested: Mapped[bool]
    state: Mapped[str] = mapped_column(String(24))
    reviews: Mapped[str | None] = mapped_column(EncryptedText())
    policy_id: Mapped[str | None] = mapped_column(String(64))
    model_withheld: Mapped[bool] = mapped_column(server_default=false())
    policy_reason: Mapped[str | None] = mapped_column(String(32))
    error: Mapped[str | None] = mapped_column(String(32))
    limits: Mapped[dict[str, int]] = mapped_column(JSON)
    usage: Mapped[dict[str, int]] = mapped_column(JSON)
    children: Mapped[list[dict[str, Any]]] = mapped_column(JSON)
