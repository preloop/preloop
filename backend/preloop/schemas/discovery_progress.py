"""Bounded filters and secret-free confirmations for discovery."""

from typing import Annotated, Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from preloop.schemas.agent_discovery import HEX_SHA256_PATTERN

Fingerprint = Annotated[str, Field(pattern=HEX_SHA256_PATTERN)]


class ProgressQuery(BaseModel):
    """Select an authorized roster subset and an inventory freshness window."""

    model_config = ConfigDict(extra="forbid")
    scope: Literal["all", "expected", "unmatched"] = "all"
    fingerprint: list[Fingerprint] = Field(default_factory=list, max_length=500)
    since: AwareDatetime | None = None
    state: Literal[
        "current",
        "partial",
        "failed",
        "unsupported",
        "opted_out",
        "missing",
        "stale",
        "unverified",
        "",
    ] = ""
    channel: Literal[
        "organization", "mdm", "managed_settings", "cli", "unknown", ""
    ] = ""
    settings: Literal[
        "locked",
        "failed",
        "removed",
        "manual",
        "current",
        "missing",
        "stale",
        "unverified",
        "",
    ] = ""
    governance: Literal["governed", "discovered", "unassigned", ""] = ""
    #: Runner presence on the machine from runners the caller may view.
    #: ``with_offline`` keeps any machine with an asleep or offline runner.
    runner: Literal[
        "online", "busy", "idle", "asleep", "offline", "never", "with_offline", ""
    ] = ""
    #: Machines with at least one open fleet finding.
    findings: Literal["open", ""] = ""
    #: Machines by the account decision on their reported extensions, as in
    #: the classic fleet list. ``none`` keeps machines with none present.
    inventory: Literal[
        "needs_decision", "not_allowed", "content_changed", "none", ""
    ] = ""
    query: str = Field(default="", max_length=128)
    sort: str = Field(
        default="device", pattern=r"^-?(device|label|report|state|channel)$"
    )
    count: bool = False
    limit: int = Field(default=50, ge=1, le=200)
    cursor: str | None = Field(default=None, max_length=1024)
    installation_id: UUID | None = None
    decision_key: UUID | None = None


Destination = Literal["unknown", "read_only", "writable", "manual", "locked"]


class PendingKeyChange(BaseModel):
    """Confirm one specific destination and the credential being replaced."""

    model_config = ConfigDict(extra="forbid")
    action: Literal["issue", "replace", "cancel"]
    destination: Destination
    preview: str = Field(pattern=r"^[a-f0-9]{64}$")
    credential_id: UUID | None = None
