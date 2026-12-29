"""Lightweight tool catalogue rows for console lists."""

from typing import Any, Literal

from pydantic import Field

from preloop.route_fields import RouteFields


class ToolSummaryResponse(RouteFields):
    """Tool metadata and policy state without its potentially large schema.

    Schema token estimates still describe the full tool definition served to
    agents. Access rules remain available for list filtering and policy editing.
    """

    gateway_block: str | None = None
    code_inspection: bool = False
    in_tool_sets: bool | None = None
    missing_tool: bool = False
    inspection_profile: Literal["cloudflare", "fetch", "unsupported"] | None = None
    free_form_code: bool = False
    read_only_hint: bool | None = None
    destructive_hint: bool | None = None
    upstream_name: str | None = None
    name: str
    description: str
    source: Literal["builtin", "mcp", "agent"]
    source_id: str | None
    source_name: str
    is_enabled: bool
    requires_tracker: bool
    required_tracker_types: list[str]
    is_supported: bool
    unsupported_reason: str | None
    approval_workflow_id: str | None
    config_id: str | None
    has_approval_condition: bool
    access_rules: list[dict[str, Any]]
    caller_rules: list[dict[str, Any]] = Field(default_factory=list)
    justification_mode: str | None
    enabled_for_agents: list[str]
    schema_tokens_estimate: int = Field(ge=0)
    adapters: list[str] = Field(default_factory=list)
    has_condition: bool = False
    shadowed: bool = Field(
        default=False,
        description=(
            "MCP tool hidden from agents: an older active server in the "
            "account exposes the same name and owns it."
        ),
    )
    warnings: list[str] = Field(default_factory=list)


class ToolRuleIndexRow(RouteFields):
    """The policy state of one tool, for building the Policies rules list.

    Carries no description, schema or token estimate: the rules list and the
    rule editor's tool picker need the tool's identity and its configuration
    only, and the full catalogue is several times larger.
    """

    shadowed: bool = False
    managed_agent_name: str | None = None
    missing_tool: bool = False
    inspection_profile: Literal["cloudflare", "fetch", "unsupported"] | None = None
    free_form_code: bool = False
    upstream_name: str | None = None
    name: str
    source: Literal["builtin", "mcp", "agent"]
    source_id: str | None
    source_name: str
    is_enabled: bool
    approval_workflow_id: str | None
    config_id: str | None
    has_approval_condition: bool
    access_rules: list[dict[str, Any]]
    caller_rules: list[dict[str, Any]] = Field(default_factory=list)
