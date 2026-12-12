"""Durable registry entry for an onboarded external agent."""

import uuid
from datetime import datetime
from typing import TYPE_CHECKING, List, Optional

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    false,
    ForeignKey,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .base import Base

if TYPE_CHECKING:
    from .account import Account
    from .managed_agent_ai_model_binding import ManagedAgentAIModelBinding
    from .managed_agent_credential import ManagedAgentCredential
    from .managed_agent_enrollment import ManagedAgentEnrollment
    from .runtime_session import RuntimeSession
    from .user import User


class ManagedAgent(Base):
    """Account-scoped durable record for an onboarded external agent."""

    __tablename__ = "managed_agent"
    __table_args__ = (
        CheckConstraint(
            "others_may_start_sessions IN ('ask_me', 'allow', 'deny')",
            name="ck_managed_agent_session_consent",
        ),
        UniqueConstraint(
            "account_id",
            "session_source_type",
            "session_source_id",
            name="uq_managed_agent_account_source",
        ),
    )

    tool_set_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("tool_set.id", deferrable=True, initially="IMMEDIATE"), index=True
    )
    account_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("account.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    runtime_session_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("runtime_session.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    owner_user_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("user.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    others_may_start_sessions: Mapped[str] = mapped_column(
        String(16), nullable=False, default="ask_me", server_default="ask_me"
    )
    agent_kind: Mapped[str] = mapped_column(String(64), nullable=False)
    session_source_type: Mapped[str] = mapped_column(String(64), nullable=False)
    session_source_id: Mapped[str] = mapped_column(String(255), nullable=False)
    session_reference: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    enrollment_hostname: Mapped[Optional[str]] = mapped_column(
        String(255), nullable=True
    )
    enrollment_os_user: Mapped[Optional[str]] = mapped_column(String(128))
    name_is_default: Mapped[Optional[bool]] = mapped_column()
    identity_derivation: Mapped[Optional[str]] = mapped_column(
        String(16), nullable=True
    )
    display_name: Mapped[str] = mapped_column(String(255), nullable=False)
    enrolled_via: Mapped[str] = mapped_column(
        String(64), nullable=False, default="runtime_session_token"
    )
    managed_mcp_servers: Mapped[List[str]] = mapped_column(
        JSONB, nullable=False, default=list
    )
    tags: Mapped[dict[str, str]] = mapped_column(JSONB, nullable=False, default=dict)
    retains_subscription_ownership: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=false()
    )
    lifecycle_state: Mapped[str] = mapped_column(
        String(32), nullable=False, default="active"
    )
    lifecycle_reason: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    lifecycle_updated_at: Mapped[datetime] = mapped_column(nullable=False)
    last_seen_at: Mapped[datetime] = mapped_column(nullable=False)
    control_session_mode: Mapped[Optional[str]] = mapped_column(
        String(16), nullable=True
    )
    # Written only by the Agent Control WebSocket. last_seen_at is stamped by
    # enrollment and by gateway traffic too, so it cannot answer "is the
    # plugin connected" for a process that does not hold the socket.
    control_connection_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True), nullable=True
    )
    control_last_heartbeat_at: Mapped[Optional[datetime]] = mapped_column(nullable=True)
    # Native session ids the connected plugin can drive (SDK-owned sessions
    # and a launcher session in local mode), as last reported in a presence
    # frame. NULL means the plugin never reported the list (older plugins).
    # Stored here, not only in process memory, so every api replica agrees.
    control_reachable_session_ids: Mapped[Optional[list[str]]] = mapped_column(
        JSONB, nullable=True
    )

    account: Mapped["Account"] = relationship(
        "Account", back_populates="managed_agents"
    )
    owner_user: Mapped[Optional["User"]] = relationship("User")
    runtime_session: Mapped[Optional["RuntimeSession"]] = relationship(
        "RuntimeSession", back_populates="managed_agent"
    )
    credentials: Mapped[List["ManagedAgentCredential"]] = relationship(
        "ManagedAgentCredential",
        back_populates="managed_agent",
        cascade="all, delete-orphan",
    )
    enrollments: Mapped[List["ManagedAgentEnrollment"]] = relationship(
        "ManagedAgentEnrollment",
        back_populates="managed_agent",
        cascade="all, delete-orphan",
    )
    model_bindings: Mapped[List["ManagedAgentAIModelBinding"]] = relationship(
        "ManagedAgentAIModelBinding",
        back_populates="managed_agent",
        cascade="all, delete-orphan",
    )

    def __repr__(self) -> str:
        return (
            f"<ManagedAgent(id={self.id}, source={self.session_source_type}:"
            f"{self.session_source_id})>"
        )
