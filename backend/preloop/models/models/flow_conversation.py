"""Durable, single-owner conversations with hosted flow runtimes."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    FetchedValue,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.dialects.postgresql import JSONB
from typing import Any

from preloop.models.db.encrypted_types import EncryptedText
from .base import Base


class FlowConversation(Base):
    """Identity and admission lock shared by every client and runtime turn."""

    __tablename__ = "flow_conversation"
    __table_args__ = (
        Index(
            "ix_flow_conversation_execution_id",
            "execution_id",
            postgresql_where=text("execution_id IS NOT NULL"),
        ),
    )

    account_id: Mapped[UUID] = mapped_column(
        ForeignKey("account.id", ondelete="CASCADE"), index=True
    )
    flow_id: Mapped[UUID] = mapped_column(
        ForeignKey("flow.id", ondelete="CASCADE"), index=True
    )
    owner_user_id: Mapped[UUID] = mapped_column(
        ForeignKey("user.id", ondelete="CASCADE")
    )
    execution_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("flow_execution.id", ondelete="SET NULL")
    )
    state: Mapped[str] = mapped_column(String(20), default="starting")
    notice: Mapped[str] = mapped_column(Text, default="Starting your conversation.")
    turns: Mapped[int] = mapped_column(Integer, default=0)
    max_turns: Mapped[int] = mapped_column(Integer)
    idle_timeout_seconds: Mapped[int] = mapped_column(Integer)
    idle_deadline: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    end_requested: Mapped[bool] = mapped_column(default=False)
    stop_reason: Mapped[str | None] = mapped_column(String(40))
    broker_session: Mapped[str | None] = mapped_column(EncryptedText(), deferred=True)
    origin: Mapped[str] = mapped_column(String(20), default="console")


class FlowConversationMessage(Base):
    """One admitted user turn and its durable streamed answer."""

    __tablename__ = "flow_conversation_message"
    __table_args__ = (
        Index(
            "ix_flow_conversation_message_execution_id",
            "execution_id",
            postgresql_where=text("execution_id IS NOT NULL"),
        ),
        UniqueConstraint("conversation_id", "turn", name="uq_conversation_turn"),
        UniqueConstraint(
            "conversation_id", "request_id", name="uq_conversation_request"
        ),
        CheckConstraint(
            "input_source IN ('typed', 'voice', 'server')",
            name="ck_flow_conversation_message_input_source",
        ),
    )

    conversation_id: Mapped[UUID] = mapped_column(
        ForeignKey("flow_conversation.id", ondelete="CASCADE"), index=True
    )
    request_id: Mapped[UUID] = mapped_column()
    reader_revision: Mapped[int] = mapped_column(
        BigInteger,
        server_default="0",
        server_onupdate=FetchedValue(),
        deferred=True,
    )
    turn: Mapped[int] = mapped_column(Integer)
    agent_intent: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    # Server-kept counters and read record of a Preloop agent turn.
    agent_usage: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    input_source: Mapped[str] = mapped_column(
        String(8), default="typed", server_default="typed"
    )
    text: Mapped[str] = mapped_column(Text)
    answer: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(20), default="pending")
    execution_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("flow_execution.id", ondelete="SET NULL")
    )


class SessionBinding(Base):
    """A runtime alias for one explicit run of a hosted thread."""

    __tablename__ = "session_binding"
    __table_args__ = (
        Index("ix_session_binding_execution_id", "execution_id"),
        UniqueConstraint(
            "account_id", "runtime_session_id", name="uq_session_binding_alias"
        ),
        UniqueConstraint("account_id", "execution_id", name="uq_session_binding_run"),
    )
    account_id: Mapped[UUID] = mapped_column(
        ForeignKey("account.id", ondelete="CASCADE")
    )
    conversation_id: Mapped[UUID] = mapped_column(
        ForeignKey("flow_conversation.id", ondelete="CASCADE"), index=True
    )
    runtime_session_id: Mapped[UUID] = mapped_column(
        ForeignKey("runtime_session.id", ondelete="CASCADE")
    )
    execution_id: Mapped[UUID] = mapped_column(
        ForeignKey("flow_execution.id", ondelete="CASCADE")
    )
    first_turn: Mapped[int] = mapped_column(Integer)
