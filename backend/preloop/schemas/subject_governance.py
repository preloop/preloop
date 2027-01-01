"""Schemas for subject-scoped governance configuration."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Literal, Optional

from preloop.models.notification_policy import NotificationPolicy

from pydantic import BaseModel, Field

from preloop.route_fields import RouteFields

NATIVE_TOOL_APPROVALS_ENFORCE = "enforce"
NATIVE_TOOL_APPROVALS_OFF = "off"
CLAUDE_CODE_PROMPTS_ASK = "ask"
CLAUDE_CODE_PROMPTS_RULES = "rules"
CLAUDE_CODE_PROMPTS_AUTO = "auto"
CLAUDE_CODE_PROMPTS_TERMINAL = "terminal"

#: How prompts Claude Code raises itself are answered.
ClaudeCodePrompts = Literal["ask", "rules", "auto", "terminal"]


class SubjectGovernanceConfig(RouteFields):
    allowed_models: List[str] = Field(default_factory=list)
    denied_models: List[str] = Field(
        default_factory=list,
        description=(
            "Models this subject may not use, in the same spellings as "
            "allowed_models. A blocked release also stops the family from "
            "following newer releases past it until one is listed. An update "
            "that omits the field keeps the stored value."
        ),
    )
    follow_new_releases: Optional[bool] = Field(
        None,
        description=(
            "Whether allowed_models also admits newer releases of the listed "
            "model families. None inherits: a managed agent uses the account "
            "default, every other subject stays exact. An update that omits "
            "the field keeps the stored value."
        ),
    )
    model_budgets: Dict[str, Dict[str, Any]] = Field(default_factory=dict)
    tool_rules: Dict[str, List[Dict[str, Any]]] = Field(default_factory=dict)
    tool_enabled_overrides: Dict[str, bool] = Field(default_factory=dict)
    approval_workflow_id: Optional[str] = Field(
        None,
        description=(
            "Approval route that governs this subject's native tool-call "
            "approvals (agents permission-check). Falls back to the account "
            "default route when unset."
        ),
    )
    native_tool_approvals: Optional[Literal["enforce", "off"]] = Field(
        None,
        description=(
            "Whether native tool-call approvals (agents permission-check) are "
            'enforced for this subject. "off" makes the server auto-approve '
            "escalated (ask) calls instead of asking a human; the calls are "
            "still recorded as approval requests marked "
            "auto_approved_reason='native_tool_approvals_off' and audited with "
            "no approver, so the audit trail stays complete. Unlike a "
            "time-boxed approval bypass this setting does not expire; it stays "
            'off until changed. Absent/None means "enforce".'
        ),
    )
    claude_code_prompts: Optional[ClaudeCodePrompts] = Field(
        None,
        description=(
            "How prompts Claude Code raises itself are answered, when its "
            'PermissionRequest hook is installed: "ask" asks a person in '
            'Preloop; "rules" lets an allow rule a person wrote, or an AI review '
            "that approves, answer them and asks a person about the rest; "
            '"auto" approves them at once, recorded as '
            "auto_approved_reason='claude_code_prompts_auto'; \"terminal\" "
            "leaves them in the terminal. Deny rules and rules that require "
            'approval apply in every mode. Flow runs treat "rules" and '
            '"auto" as "ask". Independent of native_tool_approvals. None '
            "inherits the account default. An update that omits the field keeps "
            "the stored value."
        ),
    )


class LimitedTool(BaseModel):
    """One tool an agent's sets leave it, by the name it is called with."""

    server_id: str | None
    name: str
    decision: Literal["allow", "require_approval"]


class AgentToolLimitView(BaseModel):
    """The sets that limit an agent and every tool they still allow."""

    sets: list[str]
    tools: list[LimitedTool]


ModelAccessState = Literal["listed", "pinned", "newer_release", "blocked", "configured"]


class AgentModelAccess(BaseModel):
    """How the model rules treat one model an agent could reach."""

    ai_model_id: str
    alias: str
    state: ModelAccessState
    #: The listed release that admitted a newer one.
    via_entry: Optional[str] = None
    first_used_at: Optional[datetime] = None


class SubjectGovernanceResponse(BaseModel):
    subject_type: str
    subject_id: str
    config: SubjectGovernanceConfig
    #: Names exactly this stored config. Send it back with a change, so the
    #: change is refused when somebody else saved in between.
    revision: str | None = None
    #: Set only for an agent whose tools are limited by a tool set.
    tool_limit: AgentToolLimitView | None = None
    #: The agent may be limited, but its sets could not be read.
    tool_limit_unknown: bool = False
    #: The switch after inheritance. Set for agents only.
    follow_new_releases_effective: Optional[bool] = None
    #: Set for agents only.
    model_access: Optional[List[AgentModelAccess]] = None


class AccountGovernanceDefaults(RouteFields):
    """Account-wide governance defaults inherited by managed agents and flows.

    A per-agent or per-flow subject-governance config with an explicit value
    overrides these; an absent/None per-subject value inherits. The final
    fallback when both are unset is "enforce" (fail safe).
    """

    prefix_builtin_tools: bool = False
    justification_mode: Literal["off", "optional", "required"] = "off"
    native_tool_approvals: Optional[Literal["enforce", "off"]] = Field(
        None,
        description=(
            "Account default for native tool-call approvals. Agents and flow "
            "executions without an explicit per-subject setting inherit this; "
            "absent/None means "
            '"enforce".'
        ),
    )
    claude_code_prompts: Optional[ClaudeCodePrompts] = Field(
        None,
        description=(
            "Account default for prompts Claude Code raises itself. Agents "
            'without their own setting inherit this; absent/None means "ask".'
        ),
    )
    follow_new_releases: Optional[bool] = Field(
        None,
        description=(
            "Account default for whether agents may use newer releases of "
            "their allowed model families. Absent/None means on."
        ),
    )
    approval_workflow_id: Optional[str] = Field(
        None,
        description=(
            "Account default approval route for native tool-call "
            "approvals. Agents and flows without their own pin inherit this; "
            "absent falls back to the account's default route."
        ),
    )
    question_window_seconds: int | None = Field(None, strict=True, ge=300, le=2592000)
    approval_window_seconds: int | None = Field(None, strict=True, ge=300, le=2592000)
    notification_policy: NotificationPolicy | None = None
    wake_after_approval: bool = Field(default=True, strict=True)
    question_defaults_on_timeout: Optional[bool] = Field(
        None,
        description=(
            "Whether a question of ask_user may end with the default_option "
            "its agent named when nobody answers in time. Approval routes can "
            "override it; absent/None means off."
        ),
    )


class AccountGovernanceDefaultsResponse(BaseModel):
    mcp_default: Optional[
        Literal["allow", "deny", "require_approval", "approve_first_use"]
    ] = Field(None, description="Account policy for MCP calls without a matching rule.")
    defaults: AccountGovernanceDefaults
    window_cap_seconds: int = 2592000
    default_approval_seconds: int = 86400
    # How many managed agents carry an explicit override, so the console can
    # say "N agents override this" next to the default editor.
    override_agent_ids: List[str] = Field(default_factory=list)
    # Agents with their own newer-release switch.
    follow_override_agent_ids: List[str] = Field(default_factory=list)


class FlowGovernanceResponse(SubjectGovernanceResponse):
    """Per-flow governance override plus the account defaults it inherits.

    ``has_override`` is False when the flow stores no override, in which case
    ``config`` is empty and every execution of the flow is governed by the
    account-wide policy (tool rules, enabled tools) and ``account_defaults``.
    """

    has_override: bool = False
    account_defaults: AccountGovernanceDefaults = Field(
        default_factory=AccountGovernanceDefaults
    )
