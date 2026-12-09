"""Request and response shapes for opt-in agent discovery reporting.

The request models forbid unknown fields and constrain every string to a
narrow alphabet. That is the privacy rule in executable form: a client that
tries to send a clear path, MCP URL or argument has nowhere to put it, and
the request is rejected rather than stored.

The one exception is the optional ``device`` block, which names the machine
(hostname, signed-in OS user, OS version, hardware model, serial number) so
an admin can act on what is reported. It is printable text with bounded
length, stored once per device, and refused with the rest of the report when
the account's inventory switch is off.
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal, Optional
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from preloop.schemas.discovered_extension import ExtensionMetadata
from preloop.schemas.discovery_evidence import DiscoveryEvidence

HEX_SHA256_PATTERN = r"^[0-9a-f]{64}$"
AGENT_KIND_PATTERN = r"^[a-z0-9][a-z0-9_\-]{0,63}$"
VERSION_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9.+_\-]{0,63}$"

#: Upper bound on candidates in one report. A workstation has a dozen known
#: agent tools at most; anything near this is not a discovery report.
MAX_CANDIDATES_PER_REPORT = 100

OsFamily = Literal["darwin", "linux", "windows", "other"]
CandidateStatus = Literal["new", "onboarded", "ignored"]


class DiscoverySaltResponse(BaseModel):
    """The per-account hash salt and current inventory collection settings."""

    salt: str
    algorithm: Literal["hmac-sha256"] = "hmac-sha256"
    retention_days: int
    inventory_enabled: bool = True
    extension_content_enabled: bool = True


class ExtensionInventorySettings(BaseModel):
    """Whether the account collects workstation inventory."""

    collect_enabled: bool


class DiscoveryReportCandidate(BaseModel):
    """One agent tool found on the workstation."""

    model_config = ConfigDict(extra="forbid")

    agent_kind: str = Field(pattern=AGENT_KIND_PATTERN)
    agent_version: Optional[str] = Field(default=None, pattern=VERSION_PATTERN)
    config_path_hash: str = Field(pattern=HEX_SHA256_PATTERN)
    mcp_server_count: int = Field(default=0, ge=0, le=10_000)
    enrolled: bool = False
    extensions: list[ExtensionMetadata] | None = Field(default=None, max_length=200)


def _printable(value: Optional[str]) -> Optional[str]:
    """Trim a reported device field; control characters are refused."""
    if value is None:
        return None
    value = value.strip()
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
        raise ValueError("Device fields must be printable text")
    return value or None


class ReportedDevice(BaseModel):
    """How the machine names itself; every field optional."""

    model_config = ConfigDict(extra="forbid")

    hostname: Optional[str] = Field(default=None, max_length=255)
    os_user: Optional[str] = Field(default=None, max_length=128)
    os_version: Optional[str] = Field(default=None, max_length=64)
    hardware_model: Optional[str] = Field(default=None, max_length=128)
    serial_number: Optional[str] = Field(default=None, max_length=128)

    @model_validator(mode="after")
    def printable(self) -> "ReportedDevice":
        """Trim each field and refuse control characters."""
        for name in type(self).model_fields:
            object.__setattr__(self, name, _printable(getattr(self, name)))
        return self


class DiscoveryReportRequest(BaseModel):
    """Body of ``POST /api/v1/agents/discovery-reports``."""

    model_config = ConfigDict(extra="forbid")

    workstation_fingerprint: str = Field(pattern=HEX_SHA256_PATTERN)
    #: The CLI's own random fallback workstation id, sent when a device
    #: reference took over from it. The server recomputes its salted
    #: fingerprint, which proves the reporter holds that machine's earlier
    #: identity, folds that device into this one and does not store the id.
    #: Never an OS machine id.
    replaces_workstation_id: Optional[str] = Field(
        default=None, pattern=r"^[0-9a-f]{32}$"
    )
    cli_version: Optional[str] = Field(default=None, pattern=VERSION_PATTERN)
    os: Optional[OsFamily] = None
    device: Optional[ReportedDevice] = None
    evidence: Optional[DiscoveryEvidence] = None
    candidates: list[DiscoveryReportCandidate] = Field(
        default_factory=list, max_length=MAX_CANDIDATES_PER_REPORT
    )

    @model_validator(mode="after")
    def match_extension_contexts(self) -> "DiscoveryReportRequest":
        """Bind every extension list to the identical evidence app context."""
        if self.evidence is None or self.evidence.schema_version < 3:
            if any(candidate.extensions is not None for candidate in self.candidates):
                raise ValueError("Extensions require evidence schema version 3")
            return self
        apps = {
            (app.agent_kind, app.config_path_hash): app
            for app in self.evidence.applications
            if app.config_scope != "managed_config"
        }
        keys = [
            (candidate.agent_kind, candidate.config_path_hash)
            for candidate in self.candidates
        ]
        if len(set(keys)) != len(keys) or set(keys) != set(apps):
            raise ValueError(
                "Version 3 candidates must match evidence application contexts"
            )
        for candidate in self.candidates:
            if (
                candidate.extensions
                != apps[(candidate.agent_kind, candidate.config_path_hash)].extensions
            ):
                raise ValueError(
                    "Candidate extensions must match application extensions"
                )
        return self


class DiscoveryReportResponse(BaseModel):
    """What the server did with a report."""

    received: int
    created: int
    updated: int


class DiscoveredAgentCandidateSummary(BaseModel):
    """One row of the console's "Not yet governed" list."""

    id: UUID
    agent_kind: str
    display_name: Optional[str] = None
    hostname: Optional[str] = None
    agent_version: Optional[str] = None
    workstation_fingerprint: str
    config_path_hash: str
    mcp_server_count: int
    enrolled: bool
    os_family: Optional[str] = None
    status: CandidateStatus
    managed_agent_id: Optional[UUID] = None
    first_seen_at: datetime
    last_seen_at: datetime


class DiscoveredAgentCandidateList(BaseModel):
    """Capped console list plus the count of every matching candidate."""

    items: list[DiscoveredAgentCandidateSummary]
    total: int
    truncated: bool


class DiscoveredAgentCandidateUpdate(BaseModel):
    """Console action on a candidate: mark ignored, or un-ignore."""

    model_config = ConfigDict(extra="forbid")

    status: Literal["new", "ignored"]
