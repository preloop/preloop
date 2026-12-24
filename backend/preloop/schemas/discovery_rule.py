"""Reviewed scope for discovery routing and device repairs."""

from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StrictBool, model_validator

from preloop.route_fields import RouteFields
from preloop.schemas.agent_discovery import AGENT_KIND_PATTERN

Kind = Literal["skill", "command", "subagent", "mcp_server", "plugin", "hook", "agent"]
SUPPORTED = {"skill", "command", "subagent", "mcp_server"}


class DiscoveryRuleDraft(RouteFields):
    """No implicit backlog, installation changes or call holds."""

    model_config = ConfigDict(extra="forbid")
    enabled: StrictBool = False
    mode: Literal["review", "refuse"] = "review"
    agent_kinds: list[
        Annotated[str, Field(pattern=AGENT_KIND_PATTERN, max_length=64)]
    ] = Field(default=["claude_code"], min_length=1, max_length=64)
    extension_kinds: list[Kind] = Field(
        default=[
            "skill",
            "command",
            "subagent",
            "mcp_server",
            "plugin",
            "hook",
            "agent",
        ],
        min_length=1,
        max_length=7,
    )
    include_backlog: StrictBool = False
    workflow_id: UUID | None = None

    @model_validator(mode="after")
    def check_scope(self) -> Self:
        """Reject ambiguous kinds and unsupported blanket restrictions."""
        for values in (self.agent_kinds, self.extension_kinds):
            if len(set(values)) != len(values):
                raise ValueError("Choose each kind once")
        if (
            self.enabled
            and self.mode == "refuse"
            and (
                "claude_code" not in self.agent_kinds
                or not SUPPORTED.intersection(self.extension_kinds)
            )
        ):
            raise ValueError("Choose a supported Claude Code check")
        return self


class DiscoveryRuleChange(BaseModel):
    """Bind the proposed document to an actor and the reviewed facts."""

    model_config = ConfigDict(extra="forbid")
    draft: DiscoveryRuleDraft
    token: str = Field(pattern=r"^[a-f0-9]{64}$")


class Assignment(BaseModel):
    """One explicit, revision-bound recipient and repair."""

    model_config = ConfigDict(extra="forbid")
    assignment_id: UUID | None = None
    recipient_id: UUID | None = None
    reason: Literal["failed", "missing", "stale", "removed", "version"]
    token: str = Field(pattern=r"^[a-f0-9]{64}$")
    withdraw: StrictBool = False
