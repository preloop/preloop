"""Named account-owned subsets of the MCP catalogue."""

from uuid import UUID

from sqlalchemy import (
    CheckConstraint,
    ForeignKey,
    String,
    Text,
    UniqueConstraint,
    false,
    true,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .base import Base


class ToolSet(Base):
    """An endpoint and optional credential ceiling."""

    __tablename__ = "tool_set"
    __table_args__ = (UniqueConstraint("account_id", "slug"),)

    account_id: Mapped[UUID] = mapped_column(
        ForeignKey("account.id", ondelete="CASCADE")
    )
    created_by: Mapped[UUID | None] = mapped_column(
        ForeignKey("user.id", ondelete="SET NULL")
    )
    name: Mapped[str] = mapped_column(String(100))
    slug: Mapped[str] = mapped_column(String(80))
    description: Mapped[str] = mapped_column(Text, default="")
    protected_empty: Mapped[bool] = mapped_column(server_default=false())
    enabled: Mapped[bool] = mapped_column(server_default=true())
    include_builtins: Mapped[bool] = mapped_column(server_default=true())
    approve_changes: Mapped[bool] = mapped_column(server_default=false())
    read_only: Mapped[bool] = mapped_column(server_default=false())
    rules: Mapped[list["ToolSetRule"]] = relationship(
        cascade="all, delete-orphan", passive_deletes=True, lazy="selectin"
    )
    members: Mapped[list["ToolSetMember"]] = relationship(
        cascade="all, delete-orphan", passive_deletes=True, lazy="selectin"
    )


class ToolSetMember(Base):
    """A whole server, upstream name on that server, or built-in name."""

    __tablename__ = "tool_set_member"
    __table_args__ = (
        CheckConstraint("mcp_server_id IS NOT NULL OR tool_name IS NOT NULL"),
    )

    tool_set_id: Mapped[UUID] = mapped_column(
        ForeignKey("tool_set.id", ondelete="CASCADE"), index=True
    )
    mcp_server_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("mcp_server.id", ondelete="CASCADE"), index=True
    )
    tool_name: Mapped[str | None] = mapped_column(String(255))


class ToolSetRule(Base):
    """A decision for one upstream identity, independent of discovery lifetime."""

    __tablename__ = "tool_set_rule"
    __table_args__ = (
        CheckConstraint("decision IN ('deny', 'require_approval', 'allow')"),
    )

    tool_set_id: Mapped[UUID] = mapped_column(
        ForeignKey("tool_set.id", ondelete="CASCADE"), index=True
    )
    mcp_server_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("mcp_server.id", ondelete="CASCADE")
    )
    tool_name: Mapped[str] = mapped_column(String(255))
    preset: Mapped[str | None] = mapped_column(String(32))
    decision: Mapped[str] = mapped_column(String(20))
