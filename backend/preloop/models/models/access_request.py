"""A member's request and the transactional Inbox delivery log."""

from uuid import UUID

from sqlalchemy import ForeignKey, Index, String, UniqueConstraint, text
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base


class AccessRequest(Base):
    """Minimal durable facts. A purged approval leaves the status available."""

    __tablename__ = "access_request"
    __table_args__ = (
        Index(
            "uq_access_request_pending",
            "account_id",
            "requester_id",
            "case_id",
            unique=True,
            postgresql_where=text("state = 'pending'"),
        ),
        Index(
            "uq_pending_agent_access",
            "account_id",
            "requester_id",
            unique=True,
            postgresql_where=text("agent_access AND state = 'pending'"),
        ),
        Index("ix_access_request_queue", "account_id", "state", "created_at", "id"),
    )

    account_id: Mapped[UUID] = mapped_column(
        ForeignKey("account.id", ondelete="CASCADE")
    )
    requester_id: Mapped[UUID] = mapped_column(
        ForeignKey("user.id", ondelete="CASCADE")
    )
    # Agent requests refer to the audit refusal, never to an approval case.
    agent_access: Mapped[bool] = mapped_column(
        default=False, server_default=text("false")
    )
    case_id: Mapped[UUID]
    server_id: Mapped[UUID | None]
    tool_name: Mapped[str] = mapped_column(String(255))
    reason: Mapped[str] = mapped_column(String(500))
    state: Mapped[str] = mapped_column(String(32), default="pending")
    revision: Mapped[int] = mapped_column(default=1)
    decided_by: Mapped[UUID | None]
    decision_reason: Mapped[str | None] = mapped_column(String(500))


class AccessNotice(Base):
    """One event per transition. Inbox resolves the audience at read time."""

    __tablename__ = "access_notice"
    __table_args__ = (UniqueConstraint("request_id", "revision"),)

    request_id: Mapped[UUID] = mapped_column(
        ForeignKey("access_request.id", ondelete="CASCADE")
    )
    revision: Mapped[int]
    state: Mapped[str] = mapped_column(String(32))
    actor_id: Mapped[UUID]
