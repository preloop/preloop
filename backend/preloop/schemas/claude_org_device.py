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


class ClaudeOrgPluginMissing(BaseModel):
    """What the block's own hook sends when the plugin's scripts are missing.

    Sent with the organization enrollment key at session start, because a
    seat without the plugin has no device token (issue #2872).

    Attributes:
        org: Connection id the block names; must be the key's connection.
        reason: ``read_only`` when the plugins directory cannot be written,
            ``not_installed`` when it can but the plugin was not there yet.
        host_ref: Hex SHA-256 of the connection, host and OS user, or None
            on a seat without a hashing tool.
        claude_code_version: ``CLAUDE_CODE_VERSION`` if the seat has it.
    """

    model_config = ConfigDict(extra="forbid")

    org: uuid.UUID
    reason: Literal["read_only", "not_installed"]
    host_ref: Optional[str] = Field(default=None, pattern=_HEX64)
    claude_code_version: Optional[str] = Field(default=None, max_length=32)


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
    hostname: Optional[str] = Field(default=None, max_length=255)
    os_user: Optional[str] = Field(default=None, max_length=128)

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
    workstation_fingerprint: str | None = None
    device_label: str | None = None
    has_runner: bool = False
    stateless: bool = False
    first_seen_at: datetime
    last_seen_at: datetime
    last_report_at: Optional[datetime]
    offboard_requested_at: Optional[datetime]


class ClaudeOrgDeviceCapacity(BaseModel):
    """Connection-wide active devices and the subset without seat email."""

    active: int
    limit: int
    unidentified: int
    unidentified_limit: int


class ClaudeOrgDevicePage(BaseModel):
    """One page of devices."""

    items: list[ClaudeOrgDeviceRead]
    capacity: ClaudeOrgDeviceCapacity
    total: int
    limit: int
    offset: int
    bootstrap_counts: dict[str, int] = Field(default_factory=dict)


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


# --------------------------------------------------------------------------
# Plugin reports and decisions (issue #2865)
# --------------------------------------------------------------------------

_HASH = r"^sha256:[0-9a-f]{64}$"
_ID = r"^[^\x00-\x1f\x7f/\\]{1,128}$"
_EXT_VERSION = r"^[A-Za-z0-9][A-Za-z0-9.+_\-]{0,63}$"
_APP_VERSION = r"^[0-9A-Za-z][0-9A-Za-z.+_\-]{0,63}$"

PluginKind = Literal["plugin", "skill", "hook", "command", "mcp_server", "subagent"]
Completeness = Literal["complete", "partial", "failed"]


class PluginReportExtension(BaseModel):
    """One extension as the plugin lists it. No content, paths or commands.

    Hooks are not listed by the plugin layer (their rows need the event and
    command count, which takes a JSON parser); report them as ``failed`` in
    ``kind_completeness``.
    """

    model_config = ConfigDict(extra="forbid")

    kind: Literal["plugin", "skill", "command", "mcp_server", "subagent"]
    id: str = Field(pattern=_ID)
    scope: Literal["user", "project"]
    project_ref: Optional[str] = Field(default=None, pattern=_HEX64)
    version: Optional[str] = Field(default=None, pattern=_EXT_VERSION)
    content_hash: Optional[str] = Field(default=None, pattern=_HASH)
    content_hash_status: Literal["ok", "too_large", "unreadable"] = "ok"

    @field_validator("id")
    @classmethod
    def _id_bytes(cls, value: str) -> str:
        if len(value.encode("utf-8")) > 128:
            raise ValueError("id longer than 128 bytes")
        return value


class PluginReportBootstrap(BaseModel):
    """The plugin's local view of the bootstrap; informational."""

    model_config = ConfigDict(extra="forbid")

    state: Literal[
        "none",
        "offered",
        "running",
        "enrolled",
        "failed",
        "skipped",
        "opted_out",
        "offboarding",
        "offboarded",
    ] = "none"
    reason: Optional[str] = Field(default=None, max_length=64)
    cli_version: Optional[str] = Field(default=None, max_length=64)

    _cli = field_validator("cli_version")(_printable)


class PluginReport(BaseModel):
    """Body of ``POST /claude-org/devices/report``."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    schema_name: Literal["preloop.plugin-report.v1"] = Field(alias="schema")
    session_id: Optional[str] = Field(default=None, max_length=64)
    rev: Optional[str] = Field(default=None, max_length=80)
    plugin_version: Optional[str] = Field(default=None, max_length=32)
    claude_code_version: Optional[str] = Field(default=None, pattern=_APP_VERSION)
    trigger: Literal["session_start", "config_change"]
    kind_completeness: dict[PluginKind, Completeness] = Field(
        default_factory=dict, max_length=6
    )
    extensions: list[PluginReportExtension] = Field(
        default_factory=list, max_length=200
    )
    bootstrap: Optional[PluginReportBootstrap] = None
    #: True when the plugin has no writable data directory (issue #2870).
    stateless: bool = False

    _text = field_validator("session_id", "rev", "plugin_version")(_printable)


class PluginNotice(BaseModel):
    """The one-line notice the plugin shows once."""

    pending: bool
    org_name: str
    mode: str


class LocalSetupTarget(BaseModel):
    """Match the signed-in member and installed runner. Grants no authority."""

    account_id: uuid.UUID
    member_id: uuid.UUID
    connection_id: uuid.UUID
    runner_id: uuid.UUID


class PluginPolicy(BaseModel):
    """How the plugin behaves; always fetched, never baked in."""

    discovery: bool
    fail_mode: str
    decision_max_age_s: int
    unknown_policy: str
    allow_opt_out: bool
    notice: PluginNotice
    local_setup: LocalSetupTarget | None = Field(
        default=None, exclude_if=lambda value: value is None
    )


class PluginDecisionsRef(BaseModel):
    """The current decision set revision and whether the device lacks it."""

    revision: str
    changed: bool


class PluginBootstrapInstruction(BaseModel):
    """What the plugin's bootstrap starter should do."""

    action: Literal["start", "none", "remove"]
    mode: str


class PluginBlockRef(BaseModel):
    """Whether the seat's pasted block is behind the connection's policy."""

    current_rev: str
    stale: bool


class PluginReportResult(BaseModel):
    """Response of ``POST /claude-org/devices/report``."""

    policy: PluginPolicy
    decisions: PluginDecisionsRef
    bootstrap: PluginBootstrapInstruction
    block: PluginBlockRef


class DecisionEntry(BaseModel):
    """One decision line (JSON form)."""

    kind: str
    id: str
    decision: Literal["allow", "deny"]
    reason: str
    pins: list[str] = Field(default_factory=list)
    content_scope: Optional[str] = None


class DecisionSetJson(BaseModel):
    """``GET /claude-org/devices/decisions`` with ``Accept: application/json``."""

    model_config = ConfigDict(populate_by_name=True)

    schema_name: Literal["preloop.decisions.v1"] = Field(
        default="preloop.decisions.v1", alias="schema"
    )
    revision: str
    unknown: str
    generated: datetime
    truncated: bool
    undecided_local: Literal["allow", "deny"] = Field(
        default="allow",
        description=(
            "Under Block, deny a call that resolves to a local skill, command "
            "or subagent definition this set does not name yet."
        ),
    )
    entries: list[DecisionEntry]


class CliManifestSignature(BaseModel):
    """Platform signature an asset must carry, when signing exists (#1343)."""

    kind: Literal["apple-notarized", "authenticode"]
    identity: str = Field(
        max_length=256,
        description="Apple Team ID, or the Authenticode signer subject",
    )


class CliManifestAsset(BaseModel):
    """One CLI release asset and its pinned hash."""

    url: str
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    size: int
    signature: Optional[CliManifestSignature] = None


class CliManifest(BaseModel):
    """``preloop.cli-manifest.v1``: the CLI release this instance pins (#2867)."""

    schema_name: Literal["preloop.cli-manifest.v1"] = Field(alias="schema")
    version: str
    min_version: str
    assets: dict[str, CliManifestAsset]
