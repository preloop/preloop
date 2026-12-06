"""Shapes for devices enrolled through a Claude organization (issue #2864)."""

from __future__ import annotations

import re
import uuid
from datetime import datetime
from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator

_HEX64 = r"^[0-9a-f]{64}$"
_PRINTABLE = re.compile(r"^[\x21-\x7e]*$")
_EMAIL = re.compile(r"^[^@\s]{1,64}@[^@\s]{1,255}$")

#: Bootstrap states a device may report itself. ``enrolled`` arrives only
#: through the CLI exchange (issue #2866).
REPORTABLE_BOOTSTRAP_STATES = (
    "running",
    "failed",
    "skipped",
    "opted_out",
    "offboarded",
)

#: Reasons a device may give; anything else is stored as ``other``.
BOOTSTRAP_REASONS = frozenset(
    {
        "container",
        "read_only",
        "unsupported_platform",
        "no_sha_tool",
        "no_service_manager",
        "already_onboarded",
        "checksum_mismatch",
        "binary_guarded",
        "no_manifest",
        "download_failed",
        "exchange_failed",
        "runner_forbidden",
        "service_install_failed",
        "offline",
    }
)


def _printable(value: Optional[str]) -> Optional[str]:
    if value is not None and not _PRINTABLE.match(value):
        raise ValueError("must be printable ASCII without spaces")
    return value


class ClaudeOrgDeviceClaim(BaseModel):
    """What the plugin sends to claim a device token.

    Attributes:
        org: Connection id the block names; must be the key's connection.
        plugin_device_ref: Hex SHA-256 of the connection id and machine id.
        user_ref: Hex SHA-256 of the connection id and OS user id.
        seat_email: Email from ``claude auth status``; absent when unread.
        claude_org_id: Organization UUID from ``claude auth status``.
        session_id: ``CLAUDE_CODE_SESSION_ID`` of the claiming session.
        os: Operating system (``darwin``, ``linux``, ``windows``).
        arch: CPU architecture.
        plugin_version: Plugin version.
    """

    model_config = ConfigDict(extra="forbid")

    org: uuid.UUID
    plugin_device_ref: str = Field(pattern=_HEX64)
    user_ref: str = Field(pattern=_HEX64)
    seat_email: Optional[str] = Field(default=None, max_length=320)
    claude_org_id: uuid.UUID
    session_id: Optional[str] = Field(default=None, max_length=64)
    os: Optional[str] = Field(default=None, max_length=16)
    arch: Optional[str] = Field(default=None, max_length=16)
    plugin_version: Optional[str] = Field(default=None, max_length=32)

    @field_validator("seat_email")
    @classmethod
    def _email(cls, value: Optional[str]) -> Optional[str]:
        if value is None or not value.strip():
            return None
        value = value.strip()
        if not _EMAIL.match(value):
            raise ValueError("not an email address")
        return value

    _session = field_validator("session_id", "os", "arch", "plugin_version")(_printable)


class ClaudeOrgDeviceClaimResult(BaseModel):
    """The device token, shown once.

    Attributes:
        device_id: Device row id.
        token: Device token (``cod_``).
        identity_state: ``claimed`` or ``verified``.
        member: Whether the seat email matched an account member.
    """

    device_id: uuid.UUID
    token: str
    identity_state: str
    member: bool


class ClaudeOrgDeviceBootstrapStatus(BaseModel):
    """A bootstrap state the device reports."""

    model_config = ConfigDict(extra="forbid")

    state: Literal[
        "running", "failed", "skipped", "opted_out", "offboarded", "enrolled"
    ]
    reason: Optional[str] = Field(default=None, max_length=64)
    cli_version: Optional[str] = Field(default=None, max_length=64)

    _cli = field_validator("cli_version")(_printable)


class ClaudeOrgDeviceStatus(BaseModel):
    """Body of ``POST /claude-org/devices/status``."""

    model_config = ConfigDict(extra="forbid")

    bootstrap: ClaudeOrgDeviceBootstrapStatus


class ClaudeOrgDeviceStatusResult(BaseModel):
    """The device's state after a status post.

    Attributes:
        bootstrap_state: Stored bootstrap state.
        bootstrap_reason: Stored reason (``other`` for unknown reasons).
    """

    bootstrap_state: str
    bootstrap_reason: Optional[str]


class ClaudeOrgDeviceRead(BaseModel):
    """A device as the admin API lists it."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    seat_email: Optional[str]
    member_user_id: Optional[uuid.UUID]
    member: bool = False
    identity_state: str
    verified_via: Optional[str]
    verified_at: Optional[datetime]
    bootstrap_state: str
    bootstrap_reason: Optional[str]
    os: Optional[str]
    arch: Optional[str]
    plugin_version: Optional[str]
    cli_version: Optional[str]
    policy_revision: Optional[str]
    has_runner: bool = False
    first_seen_at: datetime
    last_seen_at: datetime
    last_report_at: Optional[datetime]
    offboard_requested_at: Optional[datetime]


class ClaudeOrgDevicePage(BaseModel):
    """One page of devices."""

    items: list[ClaudeOrgDeviceRead]
    total: int
    limit: int
    offset: int


class ClaudeOrgOffboardResult(BaseModel):
    """How many devices an offboard request changed."""

    offboarding: int


class ClaudeOrgEnrollmentKey(BaseModel):
    """A freshly minted org enrollment key, shown once.

    Attributes:
        enrollment_key: The new current key (``enro_``).
        previous_expires_at: When the replaced key stops working, if any.
    """

    enrollment_key: str
    previous_expires_at: Optional[datetime] = None


class ClaudeOrgEnrollmentKeyRevoked(BaseModel):
    """How many keys a revoke deactivated."""

    revoked: int
