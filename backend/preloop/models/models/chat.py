"""Tenant-owned chat identities and durable ingress/outbox work."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    JSON,
    String,
    Text,
    UniqueConstraint,
    false,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column
from .base import Base


class ChatConnection(Base):
    __tablename__ = "chat_connection"
    __table_args__ = (
        Index(
            "uq_chat_slack_app_workspace",
            "workspace_id",
            unique=True,
            postgresql_where=text("enabled AND slack_oauth_install"),
        ),
    )
    slack_oauth_install: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=false()
    )
    slack_app_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    account_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("account.id", ondelete="CASCADE"), index=True
    )
    provider: Mapped[str] = mapped_column(String(20))
    workspace_id: Mapped[str] = mapped_column(String(256))
    name: Mapped[str] = mapped_column(String(120))
    credentials_encrypted: Mapped[str] = mapped_column(Text)
    default_flow_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("flow.id", ondelete="SET NULL"), nullable=True
    )
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)


class ChatIdentity(Base):
    __tablename__ = "chat_identity"
    approval_notifications: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=false()
    )
    __table_args__ = (
        UniqueConstraint("connection_id", "external_user_id"),
        UniqueConstraint("connection_id", "user_id"),
    )
    account_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("account.id", ondelete="CASCADE"), index=True
    )
    connection_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("chat_connection.id", ondelete="CASCADE")
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("user.id", ondelete="CASCADE")
    )
    external_user_id: Mapped[str] = mapped_column(String(256))
    provider_state: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)


class ChatLinkCode(Base):
    __tablename__ = "chat_link_code"
    approval_notifications: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=false()
    )
    account_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("account.id", ondelete="CASCADE")
    )
    connection_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("chat_connection.id", ondelete="CASCADE")
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("user.id", ondelete="CASCADE")
    )
    digest: Mapped[str] = mapped_column(String(64), unique=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime)
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class ChatWork(Base):
    __tablename__ = "chat_work"
    __table_args__ = (
        UniqueConstraint("connection_id", "event_id"),
        Index(
            "ix_chat_work_run_execution_id",
            "run_execution_id",
            postgresql_where=text("run_execution_id IS NOT NULL"),
        ),
    )
    account_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("account.id", ondelete="CASCADE"), index=True
    )
    connection_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("chat_connection.id", ondelete="CASCADE")
    )
    event_id: Mapped[str] = mapped_column(String(256))
    external_user_id: Mapped[str] = mapped_column(String(256))
    user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("user.id", ondelete="SET NULL"), nullable=True
    )
    run_flow_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("flow.id", ondelete="SET NULL"), nullable=True, index=True
    )
    run_execution_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("flow_execution.id", ondelete="SET NULL"), nullable=True
    )
    run_reserved_at: Mapped[datetime | None] = mapped_column(
        DateTime, nullable=True, index=True
    )
    payload: Mapped[dict[str, Any]] = mapped_column(JSON)
    reply: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(String(24), default="pending", index=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    lease_token: Mapped[str | None] = mapped_column(String(36), nullable=True)
    lease_until: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    next_attempt_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    last_error: Mapped[str | None] = mapped_column(String(160), nullable=True)
    provider_message_id: Mapped[str | None] = mapped_column(String(256), nullable=True)

    def delivery_destination(self, provider: str | None = None) -> str:
        """Describe the provider address used for this work item."""
        payload = self.payload
        channel_id = payload.get("channel_id")
        shared_approval = payload.get("slack_approval") and not payload.get("actor_id")
        thread_reply = (
            provider == "slack"
            and not payload.get("private")
            and not payload.get("private_account_answer")
            and (payload.get("flow_conversation") or payload.get("flow_notice"))
        )
        if channel_id and (shared_approval or thread_reply):
            name = payload.get("channel_name")
            return f"#{name}" if name else f"Slack channel {channel_id}"
        if self.external_user_id and (
            payload.get("slack_approval")
            or payload.get("personal_approval")
            or payload.get("approval_test")
            or payload.get("private")
            or self.status in {"delivered", "reply_ready", "sending"}
        ):
            return f"DM to {self.external_user_id}"
        return "Destination unconfirmed"


class ChatConversationBinding(Base):
    """Reserve a chat address before starting its conversation through the API."""

    __tablename__ = "chat_conversation_binding"
    __table_args__ = (UniqueConstraint("connection_id", "scope"),)
    account_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("account.id", ondelete="CASCADE"), index=True
    )
    connection_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("chat_connection.id", ondelete="CASCADE")
    )
    scope: Mapped[str] = mapped_column(String(600))
    external_user_id: Mapped[str] = mapped_column(String(256))
    owner_user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("user.id", ondelete="CASCADE")
    )
    channel_id: Mapped[str] = mapped_column(String(256), default="")
    thread_id: Mapped[str] = mapped_column(String(256), default="")
    # The API's stable start request ID is reserved before that object exists.
    conversation_id: Mapped[uuid.UUID] = mapped_column()
    closed: Mapped[bool] = mapped_column(default=False)


class ChatSetupDraft(Base):
    """Encrypted actor-bound setup; the ID reserves the final callback URL."""

    __tablename__ = "chat_setup_draft"
    account_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("account.id", ondelete="CASCADE"), index=True
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("user.id", ondelete="CASCADE")
    )
    provider: Mapped[str] = mapped_column(String(20))
    state_encrypted: Mapped[str] = mapped_column(Text)
    expires_at: Mapped[datetime] = mapped_column(DateTime)
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    oauth_digest: Mapped[str | None] = mapped_column(
        String(64), nullable=True, unique=True
    )


class ChatListener(Base):
    """Leased listener ownership and non-secret worker health."""

    __tablename__ = "chat_listener"
    connection_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("chat_connection.id", ondelete="CASCADE"), unique=True
    )
    lease_token: Mapped[str | None] = mapped_column(String(36), nullable=True)
    lease_until: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    status: Mapped[str] = mapped_column(String(24), default="waiting")
    last_event_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    connected_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_error: Mapped[str | None] = mapped_column(String(160), nullable=True)
