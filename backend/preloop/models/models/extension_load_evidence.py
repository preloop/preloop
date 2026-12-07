"""Which extensions Claude Code sessions loaded, from its own telemetry (#2869).

Claude Code exports one OpenTelemetry log event per enabled plugin, per
registered hook, per connected MCP server and per activated skill, each
stamped with the seat's email, organization id and session id. The OTLP
receiver folds those events into one row per (seat, extension): when it was
first and last loaded and in how many sessions.

The evidence is reported by whoever holds the ingest key, which every seat
of an organization receives. It is labelled as reported by the seat's
client, never verifies a device and never denies anything.
"""

import uuid
from datetime import datetime
from typing import Optional

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Integer,
    String,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base

#: Extension kinds telemetry can name.
EVIDENCE_EXTENSION_KINDS = ("plugin", "skill", "hook", "mcp_server")


class ExtensionLoadEvidence(Base):
    """One seat's loads of one extension, as its Claude Code reported them.

    Attributes:
        account_id: Owning account.
        connection_id: Claude organization connection whose ingest key
            posted the events; null for an account-wide ingest key.
        seat_email: The seat's email as the event carried it, lowercased.
        agent_kind: Always ``claude_code`` today.
        extension_kind: ``plugin``, ``skill``, ``hook`` or ``mcp_server``.
        extension_id: Plugin ``name@marketplace``, skill name, hook event
            or MCP server name; ``redacted`` when Claude Code withheld it.
        version: Plugin version, when reported.
        scope: Where Claude Code says the extension came from.
        first_loaded_at: Earliest load.
        last_loaded_at: Latest load.
        session_count: Distinct sessions, counted on session change.
        last_session_id: Session of the latest counted load.
    """

    __tablename__ = "extension_load_evidence"
    __table_args__ = (
        CheckConstraint(
            "extension_kind IN ('plugin','skill','hook','mcp_server')",
            name="ck_extension_load_evidence_kind",
        ),
        UniqueConstraint(
            "account_id",
            "connection_id",
            "seat_email",
            "agent_kind",
            "extension_kind",
            "extension_id",
            name="uq_extension_load_evidence",
            postgresql_nulls_not_distinct=True,
        ),
    )

    account_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("account.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    connection_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("claude_org_connection.id", ondelete="SET NULL"),
        nullable=True,
    )
    seat_email: Mapped[Optional[str]] = mapped_column(String(320), nullable=True)
    agent_kind: Mapped[str] = mapped_column(
        String(64), nullable=False, default="claude_code", server_default="claude_code"
    )
    extension_kind: Mapped[str] = mapped_column(String(16), nullable=False)
    extension_id: Mapped[str] = mapped_column(String(128), nullable=False)
    version: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    scope: Mapped[Optional[str]] = mapped_column(String(16), nullable=True)
    first_loaded_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    last_loaded_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, index=True
    )
    session_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1, server_default="1"
    )
    last_session_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)

    def __repr__(self) -> str:
        """Return a short representation."""
        return (
            f"<ExtensionLoadEvidence {self.extension_kind}:{self.extension_id} "
            f"sessions={self.session_count}>"
        )
