"""A member asks an admin to connect an MCP server."""

from uuid import UUID

from sqlalchemy import ForeignKey, Index, String, text
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base


class ServerRequest(Base):
    """One person's request. Requests with the same key are one Inbox item."""

    __tablename__ = "server_request"
    __table_args__ = (
        Index(
            "uq_server_request_pending",
            "account_id",
            "requester_id",
            "server_key",
            unique=True,
            postgresql_where=text("state = 'pending'"),
        ),
        Index("ix_server_request_queue", "account_id", "state", "created_at", "id"),
    )

    account_id: Mapped[UUID] = mapped_column(
        ForeignKey("account.id", ondelete="CASCADE")
    )
    requester_id: Mapped[UUID] = mapped_column(
        ForeignKey("user.id", ondelete="CASCADE")
    )
    # The catalog entry, the host of the address, or the name in lower case.
    server_key: Mapped[str] = mapped_column(String(300))
    catalog_id: Mapped[str | None] = mapped_column(String(64))
    name: Mapped[str] = mapped_column(String(100))
    url: Mapped[str | None] = mapped_column(String(2048))
    reason: Mapped[str] = mapped_column(String(300))
    # pending, connected, declined or withdrawn
    state: Mapped[str] = mapped_column(String(16), default="pending")
    decided_by: Mapped[UUID | None]
    decision_reason: Mapped[str | None] = mapped_column(String(300))
    server_id: Mapped[UUID | None]
