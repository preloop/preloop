"""Seats where the organization plugin could not run (issue #2872).

The composed block's own hooks run on every seat even when Claude Code could
not install the Preloop plugin. When the plugin's scripts are missing at
session start, the hook reports why with the organization enrollment key, so
an admin sees seats that are not governed. One row per connection and
anonymous host reference; a later report updates it.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    Index,
    ForeignKey,
    Integer,
    String,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base

#: Why the plugin's scripts were missing.
#: ``read_only``: the plugins directory cannot be written, so Claude Code
#: cannot install the plugin. ``not_installed``: the directory is writable
#: but the plugin was not there yet (a fresh container's first session).
REASONS = ("read_only", "not_installed")


class ClaudeOrgPluginInstallFailure(Base):
    """One seat whose plugin was missing when a session started."""

    __tablename__ = "claude_org_plugin_install_failure"
    __table_args__ = (
        UniqueConstraint(
            "connection_id", "host_ref", name="uq_claude_org_plugin_install_host"
        ),
        CheckConstraint(
            "reason IN ('read_only','not_installed')",
            name="ck_claude_org_plugin_install_reason",
        ),
        Index(
            "ix_claude_org_plugin_install_connection_seen",
            "connection_id",
            "last_seen_at",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    account_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("account.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    connection_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("claude_org_connection.id", ondelete="CASCADE"),
        nullable=False,
    )
    #: ``sha256`` hex of the host and OS user, or ``unknown`` when the seat
    #: has no hashing tool. Never a host name.
    host_ref: Mapped[str] = mapped_column(String(64), nullable=False)
    reason: Mapped[str] = mapped_column(String(16), nullable=False)
    claude_code_version: Mapped[str | None] = mapped_column(String(32))
    report_count: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    first_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    last_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
