"""Schemas for Claude organizations connected to the Anthropic gateway."""

from __future__ import annotations

import re
import uuid
from datetime import datetime
from typing import Any, Literal, Optional

from pydantic import EmailStr, BaseModel, ConfigDict, Field, field_validator

_REVISION = r"^sha256:[0-9a-f]{64}$"
BlockSection = Literal[
    "tools", "routing", "discovery", "overlay", "telemetry", "local_setup"
]
_DOMAIN = re.compile(r"^(?=.{1,253}$)([a-z0-9-]{1,63}\.)+[a-z]{2,63}$")


def _org_uuid(value: str) -> str:
    try:
        return str(uuid.UUID(value.strip()))
    except (ValueError, AttributeError) as exc:
        raise ValueError("claude_organization_uuid must be a UUID") from exc


def _domains(values: list[str]) -> list[str]:
    cleaned = sorted({v.strip().lower().lstrip("@") for v in values if v.strip()})
    for domain in cleaned:
        if not _DOMAIN.match(domain):
            raise ValueError(f"not an email domain: {domain}")
    return cleaned


class ClaudeOrgConnectionCreate(BaseModel):
    """Connect a Claude organization; the server mints its binding key."""

    name: str = Field(min_length=1, max_length=255)
    claude_organization_uuid: str = Field(
        description="The organization UUID shown by `claude` /status or the admin URL"
    )
    allowed_email_domains: list[str] = Field(default_factory=list, max_length=50)
    transfer: bool = Field(
        default=False,
        description=(
            "Connect even though the organization is connected in another "
            "Preloop account. An admin of that account must disable its connection "
            "to complete the transfer."
        ),
    )

    _uuid = field_validator("claude_organization_uuid")(_org_uuid)
    _dom = field_validator("allowed_email_domains")(_domains)


class ClaudeOrgConnectionUpdate(BaseModel):
    """Change a connection; omitted fields stay as they are."""

    name: Optional[str] = Field(default=None, min_length=1, max_length=255)
    allowed_email_domains: Optional[list[str]] = Field(default=None, max_length=50)
    enabled: Optional[bool] = None
    auto_invite: Optional[bool] = None
    seat_invitation_domains: list[str] | None = Field(default=None, max_length=50)
    invite_claimed: Optional[bool] = None
    seat_invitation_role_id: uuid.UUID | None = None
    #: Let seats claim device tokens with the org enrollment key. Turning it
    #: on the first time mints that key; the response carries it once.
    discovery_enabled: Optional[bool] = None
    max_devices: Optional[int] = Field(default=None, ge=1, le=100_000)
    bootstrap_mode: Optional[Literal["off", "offer", "auto"]] = None
    hook_fail_mode: Optional[Literal["open", "closed"]] = None
    allow_device_opt_out: Optional[bool] = None
    decision_max_age_seconds: Optional[int] = Field(default=None, ge=300, le=7 * 86400)
    #: Sections of the composed block the admin chose (#2868).
    block_sections: Optional[list[BlockSection]] = Field(default=None, max_length=6)
    #: Whether the telemetry section asks for tool details (#2869).
    telemetry_tool_details: Optional[bool] = None
    #: Revision of the block the admin just copied; seats are compared to it.
    block_copied_revision: Optional[str] = Field(default=None, pattern=_REVISION)

    @field_validator("block_sections")
    @classmethod
    def _sections(cls, values: Optional[list[str]]) -> Optional[list[str]]:
        return None if values is None else sorted(set(values))

    @field_validator("allowed_email_domains", "seat_invitation_domains")
    @classmethod
    def _dom(cls, values: Optional[list[str]]) -> Optional[list[str]]:
        return None if values is None else _domains(values)


class ClaudeOrgConnectionRead(BaseModel):
    """A connection as the admin API returns it."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    claude_organization_uuid: str
    api_key_id: uuid.UUID
    allowed_email_domains: list[str]
    enabled: bool
    created_at: datetime
    updated_at: datetime
    failure_count: int = 0
    last_error: str | None = None
    last_error_at: datetime | None = None
    #: HTTP status of the latest failure, as the seat received it.
    last_error_status_code: int | None = None
    #: Error type of the latest failure (upstream type or refusal reason).
    last_error_type: str | None = None
    #: Whether the latest failure is one that passes on its own (a rate
    #: limit, an overload or a dropped connection) rather than a setup fault.
    last_error_transient: bool | None = None
    auto_invite: bool = False
    seat_invitation_domains: list[str] | None = None
    invite_claimed: bool = False
    seat_invitation_role_id: uuid.UUID | None = None
    seat_count: int = 0
    last_seat_at: datetime | None = None
    discovery_enabled: bool = False
    max_devices: int = 1000
    bootstrap_mode: str = "auto"
    hook_fail_mode: str = "open"
    allow_device_opt_out: bool = True
    decision_max_age_seconds: int = 86400
    block_sections: list[str] = Field(default_factory=lambda: ["tools"])
    block_copied_revision: str | None = None
    telemetry_tool_details: bool = True
    #: Returned directly on mint and inside the admin-only composed block.
    enrollment_key: str | None = None
    #: Seats whose plugin could not run in the last 7 days (issue #2872):
    #: ``read_only`` plugins directories, and sessions that started before
    #: the plugin was installed.
    plugin_read_only_seats: int = 0
    plugin_not_installed_seats: int = 0
    plugin_missing_last_at: datetime | None = None


class ClaudeOrgSeat(BaseModel):
    """A Claude seat that has called the gateway through a connection.

    Attributes:
        id: Connection-scoped continuation key on paged reads.
        email: The seat's email as Claude reports it.
        linked_user_id: The Preloop member with the same email, if any.
        first_seen_at: First routed request.
        last_seen_at: Latest routed request.
    """

    model_config = ConfigDict(from_attributes=True)

    id: str | None = None
    identity_state: Literal["claimed", "verified"] = "verified"
    has_claimed_devices: bool = False
    email: str | None
    linked_user_id: uuid.UUID | None
    first_seen_at: datetime
    last_seen_at: datetime


class ClaudeSeatInvite(BaseModel):
    """The observed seat an admin selected."""

    seat_confirmation: str | None = Field(
        default=None,
        max_length=128,
        description=(
            "After reviewing a seat_confirmation_required response, send its "
            "confirmation to approve the quoted recurring cost for this invitation."
        ),
    )
    email: EmailStr


class ClaudeSeatPendingInvite(BaseModel):
    """Invitation metadata safe to show in the seats table."""

    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    email: EmailStr


class ClaudeOrgManagedSettings(BaseModel):
    """What the Claude admin pastes into claude.ai managed settings.

    Attributes:
        tool_governance_settings: Managed MCP delivery for tool governance.
        managed_settings: Managed MCP delivery and model routing together.
        hooks_block: Optional; Preloop approval and session hooks. Only for
            devices that already hold a Preloop hook credential.
        notes: Plain-language caveats shown next to the JSON.
    """

    tool_governance_settings: dict[str, Any]
    managed_settings: dict[str, Any]
    hooks_block: dict[str, Any]
    notes: list[str]


class ClaudeOrgBlockSection(BaseModel):
    """One section of the composed block.

    Attributes:
        id: ``tools``, ``routing``, ``discovery`` or ``overlay``.
        enabled: Whether it contributed to ``composed_settings``.
        keys: Dotted settings keys it wrote.
        review_items: What claude.ai's save dialog lists for it.
    """

    id: str
    enabled: bool
    keys: list[str]
    review_items: list[str]


class ClaudeOrgSeatsOnRevision(BaseModel):
    """Live devices by the block revision they last reported.

    Attributes:
        current: On the current ``revision``.
        older: On another revision.
        unknown: No revision reported yet.
    """

    current: int = 0
    older: int = 0
    unknown: int = 0


class ClaudeOrgComposedSettings(ClaudeOrgManagedSettings):
    """The managed settings response with the one composed block (#2868).

    The fields of :class:`ClaudeOrgManagedSettings` stay for one release so
    an older console keeps working.

    Attributes:
        composed_settings: The one block to paste; ``rev`` included.
        revision: ``sha256:`` of the canonical block without ``rev``.
        sections: Every section, enabled or not.
        warnings: Why something was left out.
        seats_on_revision: Live devices by reported block revision.
        block_copied_revision: Revision the admin last copied.
        enrollment_key_created_at: When the current enrollment key was
            minted, if there is one.
        review_items_as_of: Date the review item wording was observed.
    """

    composed_settings: dict[str, Any]
    revision: str
    sections: list[ClaudeOrgBlockSection]
    warnings: list[str]
    seats_on_revision: ClaudeOrgSeatsOnRevision
    block_copied_revision: str | None = None
    enrollment_key_created_at: datetime | None = None
    review_items_as_of: str
    initial_bootstrap_mode: Literal["offer", "auto"] = "offer"
