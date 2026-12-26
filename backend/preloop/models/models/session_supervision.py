"""Process supervision and worker-declared outcomes."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import ForeignKey, String, Text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base


class SessionSpawn(Base):
    """One supervised invocation, optionally claimed by a runtime session."""

    __tablename__ = "session_spawn"

    account_id: Mapped[UUID] = mapped_column(
        ForeignKey("account.id", ondelete="CASCADE"), index=True
    )
    parent_session_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("runtime_session.id", ondelete="SET NULL"), index=True
    )
    runtime_session_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("runtime_session.id", ondelete="CASCADE"), index=True
    )
    supervisor_key_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("api_key.id", ondelete="SET NULL")
    )
    ticket_hash: Mapped[str] = mapped_column(String(64), unique=True)
    ticket_expires_at: Mapped[datetime]
    supervisor_handoff_hash: Mapped[str | None] = mapped_column(String(64), unique=True)
    alias: Mapped[str] = mapped_column(String(64))
    task: Mapped[str | None] = mapped_column(String(255))
    harness: Mapped[str | None] = mapped_column(String(64))
    model: Mapped[str | None] = mapped_column(String(255))
    host: Mapped[str | None] = mapped_column(String(255))
    pid: Mapped[int | None]
    process_group: Mapped[int | None]
    claimed_at: Mapped[datetime | None]
    last_heartbeat_at: Mapped[datetime | None]
    exited_at: Mapped[datetime | None]
    finalized_at: Mapped[datetime | None]
    owner_alert_due_at: Mapped[datetime | None]
    owner_alert_pending_state: Mapped[str | None] = mapped_column(String(32))
    owner_alert_attempts: Mapped[int] = mapped_column(default=0, server_default="0")
    owner_alert_state: Mapped[str | None] = mapped_column(String(32))
    exit_code: Mapped[int | None]
    exit_signal: Mapped[int | None]
    stop_requested_at: Mapped[datetime | None]
    stop_reason: Mapped[str | None] = mapped_column(Text)
    parent_note_id: Mapped[str | None] = mapped_column(String(36))
    #: The invocation this one continues after a person answered or decided.
    #: Set only by the server, never by a supervisor.
    continued_from_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("session_spawn.id", ondelete="SET NULL"), index=True
    )


class SessionOutcome(Base):
    """An append-only declaration scoped to one process invocation."""

    __tablename__ = "session_outcome"

    spawn_id: Mapped[UUID] = mapped_column(
        ForeignKey("session_spawn.id", ondelete="CASCADE"), index=True
    )
    declared_by: Mapped[str] = mapped_column(String(16))
    state: Mapped[str] = mapped_column(String(32))
    summary: Mapped[str | None] = mapped_column(Text)
    question: Mapped[str | None] = mapped_column(Text)
    pull_requests: Mapped[list[str]] = mapped_column(JSONB)
