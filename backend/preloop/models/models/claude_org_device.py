"""Devices enrolled through a Claude organization's plugin (issue #2864).

The Preloop plugin for Claude Code is force-enabled on every seat of a
connected Claude organization by the organization's managed settings. On its
first session the plugin claims a device token with the connection's org
enrollment key (``enro_``). Each claim lands on one row here, keyed on
``(connection_id, plugin_device_ref, user_ref)``: one machine with two OS
users gives two rows, as the discovery models do with ``profile_ref``.

The seat email is claimed by the plugin, so a row starts ``claimed``. It
becomes ``verified`` only through the gateway (the same Claude Code session
id arrived on a request with a validated seat token for the same email) or
an admin; a contradiction from the gateway sets ``rejected``.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Optional

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base

#: Identity states. ``claimed`` is the plugin's word only.
IDENTITY_STATES = ("claimed", "verified", "rejected")

#: How a ``verified`` identity was established.
VERIFIED_VIA = ("gateway", "admin")

#: Bootstrap lifecycle of the device (the CLI layer, issue #2866).
BOOTSTRAP_STATES = (
    "none",
    "offered",
    "running",
    "enrolled",
    "failed",
    "skipped",
    "opted_out",
    "offboarding",
    "offboarded",
)


def _in(column: str, values: tuple[str, ...]) -> str:
    quoted = ",".join(f"'{value}'" for value in values)
    return f"{column} IN ({quoted})"


class ClaudeOrgDevice(Base):
    """One (device, OS user) seen through a Claude organization connection.

    Attributes:
        account_id: Owning Preloop account.
        connection_id: The Claude organization connection it enrolled under.
        plugin_device_ref: Hex SHA-256 the plugin derives from the connection
            id and the machine id.
        user_ref: Hex SHA-256 of the connection id and the OS user id.
        workstation_fingerprint: The CLI's salted fingerprint, once the CLI
            layer enrolls (issue #2866).
        seat_email: Email the plugin read from ``claude auth status``.
        member_user_id: The account member with that email, if any.
        identity_state: ``claimed``, ``verified`` or ``rejected``.
        verified_via: ``gateway`` or ``admin`` once verified.
        api_key_id: The current device token (``cod_``).
        runner_id: The inventory-only runner, once enrolled.
        bootstrap_state: Where the CLI bootstrap stands.
        offboard_requested_at: When an admin asked for offboarding; a
            device that never confirms is forced after 30 days.
    """

    __tablename__ = "claude_org_device"
    __table_args__ = (
        UniqueConstraint(
            "connection_id",
            "plugin_device_ref",
            "user_ref",
            name="uq_claude_org_device",
        ),
        CheckConstraint(
            _in("identity_state", IDENTITY_STATES),
            name="ck_claude_org_device_identity_state",
        ),
        CheckConstraint(
            f"verified_via IS NULL OR {_in('verified_via', VERIFIED_VIA)}",
            name="ck_claude_org_device_verified_via",
        ),
        CheckConstraint(
            _in("bootstrap_state", BOOTSTRAP_STATES),
            name="ck_claude_org_device_bootstrap_state",
        ),
        Index(
            "ix_claude_org_device_fingerprint",
            "account_id",
            "workstation_fingerprint",
        ),
        Index(
            "ix_claude_org_device_email",
            "connection_id",
            text("lower(seat_email)"),
        ),
        Index(
            "ix_claude_org_device_session",
            "connection_id",
            "last_session_id",
        ),
        # Every device-token request resolves its device by api_key_id.
        Index(
            "ix_claude_org_device_api_key",
            "api_key_id",
            unique=True,
            postgresql_where=text("api_key_id IS NOT NULL"),
        ),
    )

    account_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("account.id", ondelete="CASCADE"),
        nullable=False,
    )
    connection_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("claude_org_connection.id", ondelete="CASCADE"),
        nullable=False,
    )
    plugin_device_ref: Mapped[str] = mapped_column(String(64), nullable=False)
    user_ref: Mapped[str] = mapped_column(String(64), nullable=False)
    workstation_fingerprint: Mapped[Optional[str]] = mapped_column(
        String(128), nullable=True
    )
    enrollment_hostname: Mapped[Optional[str]] = mapped_column(String(128))
    enrollment_os_user: Mapped[Optional[str]] = mapped_column(String(128))
    seat_email: Mapped[Optional[str]] = mapped_column(String(320), nullable=True)
    member_user_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("user.id", ondelete="SET NULL"),
        nullable=True,
    )
    identity_state: Mapped[str] = mapped_column(
        String(16), nullable=False, default="claimed", server_default="claimed"
    )
    verified_via: Mapped[Optional[str]] = mapped_column(String(16), nullable=True)
    verified_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    api_key_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("api_key.id", ondelete="SET NULL"),
        nullable=True,
    )
    runner_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("flow_runner.id", ondelete="SET NULL"),
        nullable=True,
    )
    bootstrap_state: Mapped[str] = mapped_column(
        String(24), nullable=False, default="none", server_default="none"
    )
    bootstrap_reason: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    os: Mapped[Optional[str]] = mapped_column(String(16), nullable=True)
    arch: Mapped[Optional[str]] = mapped_column(String(16), nullable=True)
    plugin_version: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    cli_version: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    policy_revision: Mapped[Optional[str]] = mapped_column(String(80), nullable=True)
    last_session_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    offboard_requested_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    #: When ``bootstrap_state`` last changed; starts the retry window.
    bootstrap_changed_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    #: Decision set revision last served to the device.
    decision_revision: Mapped[Optional[str]] = mapped_column(String(80), nullable=True)
    first_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    last_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    last_report_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    #: The latest report came from a plugin without a writable data directory
    #: (read-only or ephemeral environment, issue #2870).
    stateless: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )

    def __repr__(self) -> str:
        """Return a short representation."""
        return f"<ClaudeOrgDevice {self.id} state={self.identity_state!r}>"
