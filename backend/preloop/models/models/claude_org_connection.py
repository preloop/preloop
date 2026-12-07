"""Claude organizations whose seats may call the Anthropic gateway directly.

A Claude Team or Enterprise admin can push ``env.ANTHROPIC_BASE_URL`` to
every seat through Claude's own organization managed settings. Claude Code
then sends the seat's subscription OAuth access token to Preloop's
``/anthropic/v1`` routes, with no Preloop key on the device. A
``ClaudeOrgConnection`` row tells the gateway which Claude organization
belongs to which Preloop account, and which Preloop API key (the binding
key) supplies the account, allowed models and per-subject budget for those
requests.

Two invariants are enforced by the database:

* ``(account_id, claude_organization_uuid)`` is unique. The org UUID alone
  is not: a seat is routed by the signed connection header its org's managed
  settings carry, never by the UUID, so claiming another tenant's UUID gains
  nothing and cannot block the real owner.
* ``api_key_id`` is unique, so a binding key serves one connection and the
  ``gateway_subject`` rows it owns are keyed on one Claude organization.
"""

import uuid
from typing import Optional

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    ForeignKey,
    Integer,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from preloop.models.db.encrypted_types import EncryptedText

from .base import Base


class ClaudeOrgConnection(Base):
    """One Claude organization delivered through org managed settings.

    Attributes:
        account_id: Owning Preloop account.
        name: Admin label.
        claude_organization_uuid: The Claude organization's UUID, as Anthropic's
            OAuth profile endpoint reports it for a seat token.
        api_key_id: Binding key (same account) whose models, budgets and
            gateway subjects the seats' requests use.
        allowed_email_domains: Lowercase domains; empty means any.
        enabled: Disabled connections are ignored (seat tokens get 401).
        discovery_enabled: Seats may claim device tokens with the org
            enrollment key and report through the plugin (issue #2864).
        max_devices: Cap on enrolled devices for the connection.
        bootstrap_mode: ``auto`` installs the CLI layer in the background,
            ``offer`` only tells the developer how, ``off`` does neither.
        hook_fail_mode: What the plugin's PreToolUse hook does when it
            cannot evaluate a call: ``open`` allows, ``closed`` denies.
        allow_device_opt_out: Whether a developer may opt their device out.
        decision_max_age_seconds: How old the plugin's decision cache may be.
        block_sections: Sections of the composed block the admin chose
            (issue #2868): ``tools``, ``routing``, ``discovery``, ``overlay``.
        block_copied_revision: Revision of the block the admin last copied.
        enrollment_key_sealed: The current org enrollment key, sealed, so
            the console can put it into the block again.
        telemetry_tool_details: Whether the telemetry section asks Claude
            Code for tool details (``OTEL_LOG_TOOL_DETAILS``); without them
            extension names arrive redacted (issue #2869).
        telemetry_key_sealed: The current telemetry ingest key, sealed, for
            the telemetry section of the block.
    """

    __tablename__ = "claude_org_connection"
    __table_args__ = (
        UniqueConstraint(
            "account_id",
            "claude_organization_uuid",
            name="uq_claude_org_connection_account_org",
        ),
        UniqueConstraint("api_key_id", name="uq_claude_org_connection_api_key"),
        CheckConstraint(
            "bootstrap_mode IN ('off','offer','auto')",
            name="ck_claude_org_connection_bootstrap_mode",
        ),
        CheckConstraint(
            "hook_fail_mode IN ('open','closed')",
            name="ck_claude_org_connection_hook_fail_mode",
        ),
    )

    account_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("account.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    claude_organization_uuid: Mapped[str] = mapped_column(String(64), nullable=False)
    api_key_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("api_key.id", ondelete="CASCADE"),
        nullable=False,
    )
    allowed_email_domains: Mapped[list[str]] = mapped_column(
        JSONB, nullable=False, default=list
    )
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    discovery_enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    max_devices: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1000, server_default="1000"
    )
    bootstrap_mode: Mapped[str] = mapped_column(
        String(8), nullable=False, default="auto", server_default="auto"
    )
    hook_fail_mode: Mapped[str] = mapped_column(
        String(8), nullable=False, default="open", server_default="open"
    )
    allow_device_opt_out: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="true"
    )
    decision_max_age_seconds: Mapped[int] = mapped_column(
        Integer, nullable=False, default=86400, server_default="86400"
    )
    block_sections: Mapped[list[str]] = mapped_column(
        JSONB,
        nullable=False,
        default=lambda: ["tools"],
        server_default=text("'[\"tools\"]'::jsonb"),
    )
    block_copied_revision: Mapped[Optional[str]] = mapped_column(
        String(80), nullable=True
    )
    enrollment_key_sealed: Mapped[Optional[str]] = mapped_column(
        EncryptedText, nullable=True
    )
    telemetry_tool_details: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="true"
    )
    telemetry_key_sealed: Mapped[Optional[str]] = mapped_column(
        EncryptedText, nullable=True
    )

    auto_invite: Mapped[bool] = mapped_column(
        Boolean, server_default="false", default=False
    )
    invite_claimed: Mapped[bool] = mapped_column(
        Boolean, server_default="false", default=False
    )
    seat_invitation_domains: Mapped[Optional[list[str]]] = mapped_column(
        JSONB(none_as_null=True)
    )
    seat_invitation_role_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True)
    )
    seat_inviter_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        ForeignKey("user.id", ondelete="SET NULL")
    )

    def __repr__(self) -> str:
        """Return a short representation."""
        return f"<ClaudeOrgConnection {self.id} org={self.claude_organization_uuid!r}>"
