"""Request and response bodies for agent-type approvals."""

import re
from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator


AgentApprovalState = Literal["approved", "unapproved", "unknown"]
AgentVerdict = Literal["needs_decision", "approved", "not_allowed"]
AgentReason = Literal[
    "undecided",
    "version_unknown",
    "approved",
    "not_allowed",
    "below_minimum",
    "blocked_version",
]
MIN_VERSION_PATTERN = r"^[vV]?\d+(?:\.\d+){0,3}$"
#: An exact version or a numeric series such as ``2.1.*``; both start with a
#: number so that they can be compared with what devices report.
BLOCKED_VERSION_PATTERN = r"^[vV]?\d[A-Za-z0-9.+_\-]*?(?:\.\*)?$"


class AgentApprovalUpdate(BaseModel):
    """Replace the decision for one agent type."""

    model_config = ConfigDict(extra="forbid")

    approval_state: AgentApprovalState
    min_version: str | None = Field(
        default=None, max_length=64, pattern=MIN_VERSION_PATTERN
    )
    blocked_versions: list[str] = Field(default_factory=list, max_length=50)
    note: str | None = Field(default=None, max_length=512)

    @field_validator("blocked_versions")
    @classmethod
    def _check_blocked(cls, value: list[str]) -> list[str]:
        """Validate each blocked entry and drop duplicates, keeping order."""
        out: list[str] = []
        for item in value:
            item = item.strip()
            if not item:
                continue
            if len(item) > 64 or not re.fullmatch(BLOCKED_VERSION_PATTERN, item):
                raise ValueError(f"Not a version or prefix.* pattern: {item!r}")
            if item not in out:
                out.append(item)
        return out


class AgentApprovalSummary(BaseModel):
    """The stored decision for one agent type."""

    model_config = ConfigDict(from_attributes=True)

    agent_kind: str
    approval_state: AgentApprovalState
    min_version: str | None = None
    blocked_versions: list[str] = Field(default_factory=list)
    note: str | None = None
    decided_by_user_id: UUID | None = None
    decided_at: datetime | None = None

    @field_validator("blocked_versions", mode="before")
    @classmethod
    def _none_is_empty(cls, value: list[str] | None) -> list[str]:
        """A NULL column reads as no blocked versions."""
        return value or []


class AgentVersionUse(BaseModel):
    """One version of an agent type in use, with its verdict."""

    version: str | None
    verdict: AgentVerdict
    reason: AgentReason
    device_count: int


class AgentSighting(BaseModel):
    """One device where an agent type was seen."""

    device: str
    version: str | None
    verdict: AgentVerdict
    reason: AgentReason
    source: Literal["discovery", "runner"]
    onboarded: bool
    candidate_id: UUID | None = None
    first_seen_at: datetime | None = None
    last_seen_at: datetime | None = None


class AgentTypeUse(BaseModel):
    """An agent type in use on the account, evaluated against its policy."""

    agent_kind: str
    decision: AgentApprovalSummary | None
    verdict: AgentVerdict
    device_count: int
    not_onboarded_count: int
    versions: list[AgentVersionUse]
    devices: list[AgentSighting]
    devices_truncated: bool
    first_seen_at: datetime | None = None
    last_seen_at: datetime | None = None


class AgentInventory(BaseModel):
    """Every agent type seen or decided on the account."""

    items: list[AgentTypeUse]
    counts: dict[AgentVerdict, int]
    versions_visible: bool
    #: What sent the discovery reports: the Preloop CLI, the Claude Code
    #: plugin, or both. Empty when no device has reported.
    report_sources: list[Literal["cli", "claude_code_plugin"]] = Field(
        default_factory=list
    )


class AgentDecisionEventOut(BaseModel):
    """One agent-type decision change."""

    id: UUID
    created_at: datetime
    agent_kind: str
    previous_state: str | None
    new_state: str
    min_version: str | None
    blocked_versions: list[str]
    note: str | None
    decided_by_user_id: UUID | None
    decided_by: str | None


class AgentDecisionList(BaseModel):
    """Recent agent decisions, newest first."""

    items: list[AgentDecisionEventOut]
