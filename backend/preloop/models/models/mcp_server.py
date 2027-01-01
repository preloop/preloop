"""MCPServer model for storing user-configured external MCP servers."""

import uuid
from typing import TYPE_CHECKING, Dict, List, Optional

from sqlalchemy import Boolean, ForeignKey, String, Text, text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from preloop.models.db.encrypted_types import SecretFieldsJSON

from .base import Base

if TYPE_CHECKING:
    from .account import Account
    from .mcp_tool import MCPTool
    from .tool_configuration import ToolConfiguration


class MCPServer(Base):
    """
    Stores user-configured external MCP servers.

    Users can add external MCP servers that provide additional tools.
    Each server configuration includes connection details, authentication,
    and tracking of tool discovery scans.
    """

    __tablename__ = "mcp_server"

    # Ownership
    account_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("account.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )

    owner_user_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("user.id", ondelete="SET NULL"), nullable=True
    )

    only_me: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="false"
    )
    runner_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("flow_runner.id", ondelete="SET NULL")
    )
    runner_generation: Mapped[str | None] = mapped_column(String(64))
    runner_local_name: Mapped[str | None] = mapped_column(String(63))
    runner_revision: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    runner_shared: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="false"
    )

    # Server configuration
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    url: Mapped[str] = mapped_column(String(1024), nullable=False)
    transport: Mapped[str] = mapped_column(
        String(50), nullable=False, default="http-streaming"
    )

    # Optional explicit prefix: when set, this server's tools are exposed as
    # ``<prefix>_<tool>`` for listing, routing, policy and configuration.
    # Never set automatically (#1135).
    tool_prefix: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)

    connection_mode: Mapped[str] = mapped_column(
        String(16), default="shared", server_default="shared"
    )

    agent_key_header: Mapped[str] = mapped_column(
        String(128), default="Authorization", server_default="Authorization"
    )

    # Authentication configuration
    auth_type: Mapped[str] = mapped_column(
        String(50), nullable=False, default="none"
    )  # "none", "bearer", "api_key"
    # Secret fields are sealed at rest (SecretFieldsJSON); ORM reads return
    # plaintext.
    auth_config: Mapped[Optional[Dict]] = mapped_column(
        SecretFieldsJSON("mcp_auth_config", jsonb=True), nullable=True
    )

    # Opaque credential/configuration generation; observations do not rotate it.
    grant_revision: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        nullable=False,
        default=uuid.uuid4,
        server_default=text("gen_random_uuid()"),
    )

    # Status tracking
    status: Mapped[str] = mapped_column(
        String(50), nullable=False, default="active"
    )  # "active", "error", "disabled"
    last_scan_at: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    last_error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    # Relationships
    account: Mapped["Account"] = relationship(back_populates="mcp_servers")
    tools: Mapped[List["MCPTool"]] = relationship(
        back_populates="mcp_server", cascade="all, delete-orphan"
    )
    tool_configurations: Mapped[List["ToolConfiguration"]] = relationship(
        back_populates="mcp_server", cascade="all, delete-orphan"
    )

    def __repr__(self):
        return f"<MCPServer(id={self.id}, name='{self.name}', url='{self.url}')>"
