"""Member and service credentials and the principals allowed to use them."""

from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    String,
    Text,
    UniqueConstraint,
    false,
)
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base


class UpstreamConnection(Base):
    """One encrypted grant owned by a member or dedicated to a machine."""

    __tablename__ = "upstream_connection"
    __table_args__ = (
        CheckConstraint(
            "num_nonnulls(user_id, agent_id, api_key_id) = 1",
            name="ck_upstream_connection_owner",
        ),
        UniqueConstraint("server_id", "user_id"),
        UniqueConstraint("server_id", "agent_id"),
        UniqueConstraint("server_id", "api_key_id"),
    )
    server_id: Mapped[UUID] = mapped_column(
        ForeignKey("mcp_server.id", ondelete="CASCADE")
    )
    user_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("user.id", ondelete="CASCADE")
    )
    agent_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("managed_agent.id", ondelete="CASCADE")
    )
    api_key_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("api_key.id", ondelete="CASCADE")
    )
    # Only a dedicated key on an OAuth server overrides the server auth type.
    is_service_key: Mapped[bool] = mapped_column(default=False, server_default=false())
    encrypted_config: Mapped[str | None] = mapped_column(Text, deferred=True)
    state: Mapped[str] = mapped_column(String(32), default="disconnected")
    sign_in_error: Mapped[str | None] = mapped_column(String(64))
    version: Mapped[int] = mapped_column(default=1)
    authorization_id: Mapped[UUID] = mapped_column(default=uuid4)
    provider_identity: Mapped[str | None] = mapped_column(String(255))
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    lease_id: Mapped[UUID | None]
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    retry_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # A sign-in that replaces this grant, which stays in use until it completes.
    attempt_id: Mapped[UUID | None]
    # Sign-ins in a row that the provider never returned.
    expired_attempts: Mapped[int] = mapped_column(default=0, server_default="0")

    def to_dict(self) -> dict[str, object]:
        """Return display metadata only."""
        return {
            "id": str(self.id),
            "state": self.state,
            "provider_identity": self.provider_identity,
            "last_used_at": self.last_used_at,
        }


class UpstreamAssignment(Base):
    """Admin-selected connection for one machine, with member consent."""

    __tablename__ = "upstream_assignment"
    __table_args__ = (
        CheckConstraint(
            "num_nonnulls(agent_id, api_key_id) = 1",
            name="ck_upstream_assignment_principal",
        ),
        UniqueConstraint("server_id", "agent_id"),
        UniqueConstraint("server_id", "api_key_id"),
    )
    server_id: Mapped[UUID] = mapped_column(
        ForeignKey("mcp_server.id", ondelete="CASCADE")
    )
    agent_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("managed_agent.id", ondelete="CASCADE")
    )
    api_key_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("api_key.id", ondelete="CASCADE")
    )
    connection_id: Mapped[UUID] = mapped_column(
        ForeignKey("upstream_connection.id", ondelete="CASCADE")
    )
    mode: Mapped[str] = mapped_column(String(16))
    consented_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
