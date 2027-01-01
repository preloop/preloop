"""Pydantic schemas for tool configuration and approval routes."""

from datetime import datetime
from typing import Any, Dict, List, Literal, Optional
from uuid import UUID

from .route_credentials import public_approval_config, public_channel_configs

from preloop.models.notification_policy import NotificationPolicy

from pydantic import ConfigDict, Field, field_serializer, model_validator

from preloop.route_fields import RouteFields


# Tool Configuration Schemas


class ToolConfigurationBase(RouteFields):
    """Base schema for tool configuration."""

    tool_name: Optional[str] = Field(None, description="Name of the tool")
    tool_source: Optional[str] = Field(
        "builtin",
        description="Source type: 'builtin', 'mcp', 'http', 'agent'",
    )
    mcp_server_id: Optional[str] = Field(
        None, description="Reference to MCP server (if tool_source='mcp')"
    )
    http_endpoint_id: Optional[str] = Field(
        None, description="Reference to HTTP endpoint (future: if tool_source='http')"
    )
    is_enabled: Optional[bool] = Field(True, description="Whether the tool is enabled")
    approval_workflow_id: Optional[UUID] = Field(
        None,
        description="Reference to approval route (approval required if set and condition matches)",
    )
    tool_description: Optional[str] = Field(
        None, description="Description of what the tool does"
    )
    tool_schema: Optional[Dict[str, Any]] = Field(
        None, description="JSON schema for tool parameters"
    )
    custom_config: Optional[Dict[str, Any]] = Field(
        None, description="Additional configuration options"
    )
    justification_mode: Optional[Literal["off", "optional", "required"]] = Field(
        None,
        description="Justification parameter mode: null (inherit), 'off', 'optional', or 'required'",
    )


class ToolConfigurationCreate(ToolConfigurationBase):
    """Schema for creating tool configuration."""

    tool_name: str
    account_id: Optional[str] = Field(
        None,
        description=(
            "Ignored by the API: the configuration always belongs to the "
            "caller's account"
        ),
    )
    upstream_name: Optional[str] = Field(None, description="Stable MCP tool name")
    tool_source: str = "builtin"
    managed_agent_id: Optional[str] = Field(
        None,
        description=(
            "Optional managed-agent scope. Null = account-wide (default); "
            "set = the configuration applies only to that agent"
        ),
    )


class ToolConfigurationUpdate(ToolConfigurationBase):
    """Schema for updating tool configuration."""

    pass


class ToolConfigurationResponse(ToolConfigurationBase):
    """Schema for tool configuration response."""

    id: UUID
    account_id: UUID  # Changed from str to UUID for validation, serializer converts to str for JSON
    tool_name: str
    tool_source: str
    mcp_server_id: Optional[UUID] = None
    http_endpoint_id: Optional[UUID] = None
    managed_agent_id: Optional[UUID] = None
    approval_workflow_id: Optional[UUID] = None
    is_enabled: bool
    justification_mode: Optional[str] = None
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)

    @field_serializer(
        "id",
        "account_id",
        "mcp_server_id",
        "http_endpoint_id",
        "managed_agent_id",
        "approval_workflow_id",
    )
    def serialize_uuid(self, value: Optional[UUID]) -> Optional[str]:
        """Serialize UUID to string."""
        return str(value) if value else None


# Approval workflow Schemas


class ApprovalWorkflowBase(RouteFields):
    """Base schema for approval route."""

    name: Optional[str] = Field(None, description="Human-readable name for the route")
    description: Optional[str] = Field(
        None, description="Optional description of what this route does"
    )
    approval_type: Optional[str] = Field(
        "slack",
        description="Type of approval: 'slack', 'mattermost', 'webhook', 'manual'",
    )
    channel: Optional[str] = Field(None, description="Channel for approval requests")
    user: Optional[str] = Field(
        None, description="Specific user to request approval from"
    )
    approval_config: Optional[Dict[str, Any]] = Field(
        None,
        description=(
            "Generic configuration for approval mechanism. Credentials are "
            "write-only: reads return a placeholder for a stored value, and an "
            "update that omits it or sends the placeholder keeps it. Send null "
            "to remove it."
        ),
    )
    close_on_decline: bool = Field(True, description="One decline closes the request")
    timeout_decision: Literal["decline", "approve"] = Field(
        "decline", description="Decision when the approval window closes unanswered"
    )
    notification_policy: NotificationPolicy | None = None
    wake_after_approval: bool = Field(default=True, strict=True)
    question_defaults_on_timeout: Optional[bool] = Field(
        None,
        description=(
            "Whether a question of ask_user on this route may end with the "
            "default_option its agent named when nobody answers in time. Null "
            "follows timeout_decision 'approve', else the account setting."
        ),
    )
    timeout_seconds: Optional[int] = Field(
        None, description="Seconds to answer. Null inherits the account setting."
    )
    require_reason: Optional[bool] = Field(
        False, description="Whether approver must provide a reason"
    )
    blocking_wait_seconds: int = Field(
        100,
        ge=1,
        description="Maximum blocking MCP wait before returning polling instructions",
    )
    async_approval_enabled: Optional[bool] = Field(
        False,
        description=(
            "Replayable MCP calls and status checks wait up to 40 seconds or "
            "the blocking limit, whichever is shorter. Keep checking while pending."
        ),
    )
    is_default: Optional[bool] = Field(
        False, description="Whether this is the default route for the account"
    )
    workflow_type: Optional[str] = Field(
        "simple",
        description="Type of approval route: 'simple', 'multi_stage', 'consensus'",
    )
    workflow_config: Optional[Dict[str, Any]] = Field(
        None, description="Route configuration"
    )
    # Proprietary fields
    approver_user_ids: Optional[List[UUID]] = Field(
        None, description="List of user IDs who can approve (proprietary)"
    )
    approver_team_ids: Optional[List[UUID]] = Field(
        None, description="List of team IDs whose members can approve (proprietary)"
    )
    approvals_required: Optional[int] = Field(
        1, description="Number of approvals required (quorum) - proprietary"
    )
    escalation_user_ids: Optional[List[UUID]] = Field(
        None, description="List of user IDs to escalate to on timeout (proprietary)"
    )
    escalation_team_ids: Optional[List[UUID]] = Field(
        None, description="List of team IDs to escalate to on timeout (proprietary)"
    )
    channel_configs: Optional[Dict[str, Any]] = Field(
        None,
        description=(
            "Configuration for notification channels (Slack/Mattermost/webhook "
            "settings). Webhook URLs, tokens and other credentials are "
            "write-only: reads return a placeholder, and an update that omits a "
            "credential of a channel or sends the placeholder keeps it. Other "
            "settings of a channel are replaced as sent. Send null to remove a "
            "credential; leave the channel out to remove the channel."
        ),
    )
    # AI-driven approval fields
    approval_mode: Optional[str] = Field(
        "standard",
        description="Approval mode: 'standard' (human) or 'ai_driven' (AI makes decision)",
    )
    ai_model: Optional[str] = Field(
        None,
        description="AI model for approval decisions (e.g., 'gpt-5.4', 'claude-sonnet-4.7')",
    )
    ai_guidelines: Optional[str] = Field(
        None, description="User-defined guidelines for AI approval decisions"
    )
    ai_context: Optional[Dict[str, Any]] = Field(
        None,
        description="Additional context for AI decisions (e.g., examples, constraints)",
    )
    ai_confidence_threshold: Optional[float] = Field(
        0.8, description="Minimum confidence score required for AI to make a decision"
    )
    ai_fallback_behavior: Optional[str] = Field(
        "escalate",
        description="Behavior when AI confidence is below threshold: 'escalate', 'approve', 'deny'",
    )
    escalation_workflow_id: Optional[UUID] = Field(
        None, description="Route to escalate to when fallback_behavior='escalate'"
    )

    @model_validator(mode="after")
    def validate_external_options(self) -> "ApprovalWorkflowBase":
        """Validate opt-in external settings while preserving legacy config."""
        from preloop.models.schemas.external_approval import (
            validate_external_workflow_config,
        )

        validate_external_workflow_config(self.approval_config)
        return self


class ApprovalWorkflowCreate(ApprovalWorkflowBase):
    """Schema for creating approval route."""

    name: str
    timeout_seconds: int | None = Field(None, strict=True, ge=300, le=2592000)
    approval_type: str = "slack"


class ApprovalWorkflowUpdate(ApprovalWorkflowBase):
    """Schema for updating approval route."""

    timeout_seconds: int | None = Field(
        None,
        strict=True,
        ge=1,
        le=2592000,
        description="Use at least 300 seconds unless keeping a saved shorter value.",
    )

    def validate_window(self, saved: int | None) -> None:
        """Permit an unchanged legacy override in a full settings update."""
        seconds = self.timeout_seconds
        if seconds is not None and seconds != saved and seconds < 300:
            raise ValueError("Choose at least five minutes or inherit.")


class ApprovalWorkflowResponse(ApprovalWorkflowBase):
    """Schema for approval route response."""

    id: UUID
    account_id: UUID
    name: str
    approval_type: str
    is_default: bool
    async_approval_enabled: bool = False
    # AI-driven approval fields
    approval_mode: str
    ai_model: Optional[str] = None
    ai_guidelines: Optional[str] = None
    ai_context: Optional[Dict[str, Any]] = None
    ai_confidence_threshold: float
    ai_fallback_behavior: str
    escalation_workflow_id: Optional[UUID] = None
    timeout_decision_set: bool = Field(
        False,
        description=(
            "True once somebody chose timeout_decision. While no route of the "
            "account has a choice, an unanswered native-tool approval of an "
            "interactive agent goes back to the agent's own permission prompt."
        ),
    )
    expired_unanswered_30d: int = 0
    generated: Optional[bool] = Field(
        None,
        description=(
            "True for a route Preloop made to ask an owner one question, which "
            "nothing uses since. Null when the answer did not check."
        ),
    )
    # Webhook signing. The secret itself is returned once: in the response
    # that generated it (create, or rotate). Reads carry only the hint.
    webhook_secret: Optional[str] = Field(
        None,
        description=(
            "Webhook signing secret. Present only in the response that "
            "generated it; store it, it is not shown again."
        ),
    )
    webhook_secret_hint: Optional[str] = Field(
        None, description="Last characters of the webhook signing secret"
    )
    # Timestamps
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)

    @model_validator(mode="after")
    def _hide_webhook_secret(self) -> "ApprovalWorkflowResponse":
        """Publish listed settings only; every credential is write-only."""
        config = self.approval_config
        if isinstance(config, dict) and "webhook_secret" in config:
            secret = config.get("webhook_secret")
            if isinstance(secret, str) and len(secret) >= 4:
                # Same hint the deliveries list shows (signing.secret_hint).
                self.webhook_secret_hint = secret[-4:]
            self.approval_config = {
                k: v for k, v in config.items() if k != "webhook_secret"
            }
        self.approval_config = public_approval_config(self.approval_config)
        self.channel_configs = public_channel_configs(self.channel_configs)
        return self

    @field_serializer("id", "account_id", "escalation_workflow_id")
    def serialize_uuid(self, value: Optional[UUID]) -> Optional[str]:
        """Serialize UUID to string."""
        return str(value) if value else None

    @field_serializer(
        "approver_user_ids",
        "approver_team_ids",
        "escalation_user_ids",
        "escalation_team_ids",
    )
    def serialize_uuid_list(self, value: Optional[List[UUID]]) -> Optional[List[str]]:
        """Serialize list of UUIDs to strings."""
        if value is None:
            return None
        return [str(v) for v in value]
