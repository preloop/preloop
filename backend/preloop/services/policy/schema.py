"""Pydantic models for YAML-based policy definitions.

This module defines the schema for declarative policy-as-code configuration
for MCP governance. Policies can be defined in YAML/JSON files and imported
via the API to configure:

- MCP servers
- Approval routes
- Tool configurations with conditions
- Default behaviors

Example YAML:
    version: "1.0"
    metadata:
      name: "Production Security Policy"
      description: "Strict approval requirements for production tools"

    mcp_servers:
      - name: "github-mcp"
        url: "https://mcp.github.com"
        transport: "streamable-http"
        auth_type: "bearer"

    approval_routes:
      - name: "high-risk"
        timeout_seconds: null
        require_reason: true
        approvals_required: 1

    tools:
      - name: "execute_command"
        source: "builtin"
        enabled: true
        approval_route: "high-risk"
        conditions:
          - expression: "args.command.contains('rm -rf')"
            action: "require_approval"

    model_io:
      - id: deny-pii-in-prompts
        target: model.request
        detectors:
          pii:
            types: [email, phone, credit_card, iban, employee_id]
        conditions:
          - expression: "pii.found == true"
            action: deny

    sensitive_data:
      detectors:
        locales: [de, nl]
        custom_patterns:
          - name: employee_id
            regex: 'EMP-\\d{6}'
        keywords:
          - name: codenames
            terms: ["Project Phoenix"]
      # This server-scoped allowlist restricts only github-mcp. Account
      # defaults.unknown_tools can instead govern all unmatched MCP calls.
      # The scope names the server
      # defined under mcp_servers; apply rejects a server that neither the
      # file nor the account has.
      rules:
        - id: github-allowlist
          "on": [tool.args]
          scope:
            servers: [github-mcp]
          condition: "!(tool.name in ['get_issue', 'list_issues'])"
          action: deny
"""

import re
from datetime import datetime
from enum import Enum
from uuid import UUID
from typing import Any, Dict, List, Literal, Optional, Union

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
    field_serializer,
    SerializationInfo,
)

from preloop.models.schemas.grant_introspection import IntrospectionConfig
from preloop.models.schemas.mcp_server import AgentKeyHeader
from preloop.models.schemas.rest_api import RestApiDefinition
from preloop.route_fields import ROUTE_FIELDS, RouteFields, policy_output
from preloop.schemas.access_rule import (
    AccessRuleDefinition,
    Action,
    Mode,
    ResourceAccessPolicy,
)
from preloop.schemas.resource_share import ResourceShareDefinition

from preloop.services.policy.classifier_schema import (
    MAX_CLASSIFIERS,
    MAX_CLASSIFIERS_PER_RULE,
    ClassifierDefinition,
    ModelIOClassifierBinding,
    expression_uses_classifier,
)
from preloop.services.sensitive_data.detectors import (
    BUILTIN_TYPE_IDS,
    MAX_CUSTOM_PATTERNS,
    MAX_KEYWORD_LISTS,
    TYPE_NAME_RE,
    UnsafePatternError,
    compile_keyword_pattern,
    compile_mrn_pattern,
    compile_safe_regex,
    registered_type_ids,
)


class PolicyVersion(str, Enum):
    """Supported policy schema versions."""

    V1_0 = "1.0"


class PolicyMetadata(BaseModel):
    """Metadata for a policy definition.

    Attributes:
        name: Human-readable name for the policy.
        description: Optional description of the policy's purpose.
        author: Optional author name or email.
        created_at: Optional creation timestamp (auto-populated on export).
        tags: Optional list of tags for categorization.
    """

    name: str = Field(..., description="Human-readable name for the policy")
    description: Optional[str] = Field(
        None, description="Description of the policy's purpose"
    )
    author: Optional[str] = Field(None, description="Author name or email")
    created_at: Optional[datetime] = Field(
        None, description="Creation timestamp (auto-populated on export)"
    )
    tags: Optional[List[str]] = Field(None, description="Tags for categorization")


class MCPServerAuthType(str, Enum):
    """Authentication types for MCP servers."""

    NONE = "none"
    BEARER = "bearer"
    API_KEY = "api_key"
    OAUTH = "oauth"
    BASIC = "basic"


class MCPServerTransport(str, Enum):
    """Transport types for MCP servers."""

    HTTP_STREAMING = "http-streaming"
    STREAMABLE_HTTP = "streamable-http"
    STDIO = "stdio"
    SSE = "sse"
    RUNNER = "runner"
    REST_API = "rest-api"


class MCPServerDefinition(RouteFields):
    """MCP server definition in policy YAML.

    Attributes:
        name: Unique name for this server (used as reference in tools).
        url: Server URL endpoint.
        transport: Transport protocol to use.
        auth_type: Authentication type.
        auth_config: Authentication configuration; the CLI resolves variable references.
    """

    name: str = Field(..., description="Unique name for this MCP server")
    url: str = Field(..., description="Server URL endpoint")
    server_id: Optional[UUID] = None
    runner_id: UUID | None = None
    tool_prefix: Optional[str] = None

    @field_validator("tool_prefix")
    @classmethod
    def normalize_prefix(cls, value: Optional[str]) -> Optional[str]:
        """Apply the same prefix rules as the MCP server editor."""
        from preloop.services.mcp_tool_collisions import validate_tool_prefix

        return validate_tool_prefix(value)

    transport: MCPServerTransport = Field(
        MCPServerTransport.STREAMABLE_HTTP, description="Transport protocol"
    )
    agent_key_header: AgentKeyHeader = "Authorization"
    connection_mode: Literal["shared", "per_member"] = "shared"
    auth_type: MCPServerAuthType = Field(
        MCPServerAuthType.NONE, description="Authentication type"
    )
    auth_config: Optional[Dict[str, Any]] = Field(
        None,
        description="Auth configuration. The CLI resolves ${ENV_VAR} locally.",
    )
    rest_api: Optional[RestApiDefinition] = Field(
        None,
        description=(
            "Published operations of a REST API. Only with transport 'rest-api', "
            "where url is the base URL."
        ),
    )

    model_config = ConfigDict(use_enum_values=True)

    @model_validator(mode="after")
    def validate_rest_api(self) -> "MCPServerDefinition":
        """Keep the operations with the transport that can call them."""
        if self.transport == "runner":
            if (
                self.url
                or not self.server_id
                or not self.runner_id
                or self.auth_config
                or self.auth_type != "none"
                or self.connection_mode != "shared"
            ):
                raise ValueError(
                    "A runner policy needs an existing binding and no URL or credentials."
                )
        elif self.runner_id:
            raise ValueError("Only runner servers have a runner ID.")
        if (self.transport == MCPServerTransport.REST_API.value) != (
            self.rest_api is not None
        ):
            raise ValueError(
                "rest_api is required with transport 'rest-api' and only valid there"
            )
        return self

    @model_validator(mode="after")
    def validate_introspection(self) -> "MCPServerDefinition":
        """Introspection guards the static bearer or OAuth token we forward."""
        from preloop.models.schemas.external_approval import (
            validate_scope_approval_config,
        )

        self.auth_config = validate_scope_approval_config(self.auth_config)
        if self.auth_config and self.auth_config.get("introspection") is not None:
            if self.auth_type not in ("bearer", "oauth"):
                raise ValueError(
                    "introspection requires bearer or oauth authentication"
                )
            IntrospectionConfig.model_validate(self.auth_config["introspection"])
        return self


class ApprovalWorkflowType(str, Enum):
    """Types of approval routes."""

    SIMPLE = "simple"
    MULTI_STAGE = "multi_stage"
    CONSENSUS = "consensus"


class ApprovalWorkflowDefinition(RouteFields):
    """Approval route definition in policy YAML.

    Note: notification_channels is no longer used in the schema. Approvers
    configure their own notification preferences in user settings.

    Attributes:
        name: Unique name for this policy (used as reference in tools).
        description: Optional description of the policy.
        timeout_decision: How to decide when the window closes unanswered.
        question_defaults_on_timeout: Let an unanswered question end with the
            default its agent named. Left out, the account setting decides.
        timeout_seconds: How long to wait for approval before timing out.
        require_reason: Whether approver must provide a reason.
        is_default: Whether this is the default policy for the account.
        workflow_type: Type of approval route.
        approvals_required: Number of approvals needed (quorum).
        approver_users: List of usernames who can approve.
        approver_teams: List of team names whose members can approve.
        escalation_users: Users to escalate to on timeout.
        escalation_teams: Teams to escalate to on timeout.
        channel_configs: Per-channel configuration.
        approval_type: Type of approval - 'standard' for human or 'ai_driven' for AI.
        ai_model: AI model to use for evaluation (required if ai_driven).
        ai_guidelines: Guidelines for the AI to follow when making decisions.
        ai_context: Additional context for the AI (examples, domain knowledge).
        ai_confidence_threshold: Minimum confidence for AI to auto-decide (0.0-1.0).
        ai_fallback_behavior: What to do when AI is uncertain.
        escalation_workflow: Policy to escalate to when AI is uncertain.
    """

    external_approval_link: Optional[bool] = None
    external_approval_hosts: Optional[List[str]] = None
    expose_comment_to_agent: Optional[bool] = None

    name: str = Field(..., description="Unique name for this policy")
    description: Optional[str] = Field(None, description="Policy description")
    close_on_decline: bool = Field(True, description="One decline closes the request")
    timeout_decision: Literal["decline", "approve"] = Field(
        "decline", description="Decision when the approval window closes unanswered"
    )
    wake_after_approval: bool = Field(default=True, strict=True)
    question_defaults_on_timeout: Optional[bool] = Field(
        None,
        description="Let an unanswered ask_user question end with its default option",
    )
    timeout_seconds: int | None = Field(
        None, ge=300, le=2592000, description="Seconds to answer or null to inherit"
    )
    require_reason: bool = Field(
        False, description="Whether approver must provide a reason"
    )
    is_default: bool = Field(False, description="Whether this is the default policy")
    workflow_type: ApprovalWorkflowType = Field(
        ApprovalWorkflowType.SIMPLE, description="Approval route type"
    )
    approvals_required: int = Field(
        1, ge=1, le=10, description="Number of approvals required"
    )
    # Reference by username/team name (resolved to IDs on import)
    approver_users: Optional[List[str]] = Field(
        None, description="Usernames who can approve"
    )
    approver_teams: Optional[List[str]] = Field(
        None, description="Team names whose members can approve"
    )
    escalation_users: Optional[List[str]] = Field(
        None, description="Usernames to escalate to on timeout"
    )
    escalation_teams: Optional[List[str]] = Field(
        None, description="Team names to escalate to on timeout"
    )
    channel_configs: Optional[Dict[str, Any]] = Field(
        None, description="Per-channel configuration"
    )

    # AI-driven approval settings
    approval_type: Literal["standard", "ai_driven"] = Field(
        "standard",
        description="Type of approval: 'standard' for human approvers, 'ai_driven' for AI evaluation",
    )
    ai_model: Optional[str] = Field(
        None,
        description="AI model to use for evaluation (e.g., 'claude-sonnet-4.7', 'gpt-5.4')",
    )
    ai_guidelines: Optional[str] = Field(
        None,
        description="Guidelines for the AI to follow when making decisions",
    )
    ai_context: Optional[Dict[str, Any]] = Field(
        None,
        description="Additional context for the AI (e.g., examples, domain knowledge)",
    )
    ai_confidence_threshold: float = Field(
        0.8,
        ge=0.0,
        le=1.0,
        description="Minimum confidence score for AI to auto-decide (0.0-1.0)",
    )
    ai_fallback_behavior: Literal["escalate", "approve", "deny"] = Field(
        "escalate",
        description="What to do when AI is uncertain: escalate to humans, auto-approve, or auto-deny",
    )
    escalation_workflow: Optional[str] = Field(
        None,
        description="Name of policy to escalate to when AI is uncertain (for fallback_behavior='escalate')",
    )
    blocking_wait_seconds: int = Field(100, ge=1)
    async_approval: bool = Field(
        False,
        description=(
            "Replayable MCP calls and status checks wait up to 40 seconds or "
            "the blocking limit, whichever is shorter. Keep checking while pending."
        ),
    )

    model_config = ConfigDict(use_enum_values=True)

    @model_validator(mode="after")
    def validate_external_options(self) -> "ApprovalWorkflowDefinition":
        """Share external-link validation with the workflow API."""
        from preloop.models.schemas.external_approval import (
            validate_external_workflow_config,
        )

        validate_external_workflow_config(
            {
                key: getattr(self, key)
                for key in (
                    "external_approval_link",
                    "external_approval_hosts",
                    "expose_comment_to_agent",
                )
                if getattr(self, key) is not None
            }
        )
        return self

    @model_validator(mode="after")
    def validate_ai_driven_settings(self) -> "ApprovalWorkflowDefinition":
        """Validate AI-driven approval route settings."""
        if self.approval_type == "ai_driven":
            if not self.ai_model:
                raise ValueError(
                    "ai_model is required when approval_type is 'ai_driven'"
                )
        return self


class ConditionAction(str, Enum):
    """Actions to take when a condition matches."""

    REQUIRE_APPROVAL = "require_approval"
    DENY = "deny"
    ALLOW = "allow"
    # Model I/O rules only: the call proceeds as with allow, and the match is
    # recorded and sent to the policy owners (#959). Tool conditions reject it.
    NOTIFY = "notify"
    # Model I/O and sensitive_data rules only: the call proceeds, stored
    # copies are redacted, and an audit row records counts by type (#1123).
    # Tool conditions reject it.
    REDACT = "redact"


#: Actions a model I/O rule may use but a tool condition may not.
MODEL_IO_ONLY_ACTIONS = frozenset(
    {ConditionAction.NOTIFY.value, ConditionAction.REDACT.value}
)


class ConditionType(str, Enum):
    """Type of condition expression.

    Every edition evaluates both types. Cloud and Enterprise additionally
    reject invalid CEL syntax when a policy is uploaded.

    - SIMPLE: Basic comparisons using Python-like syntax.
      Supports operators: ==, !=, >, <, >=, <=
      Examples:
        - "args.amount > 500"
        - "args.recipient == 'bob'"
        - "args.priority != 'low'"

    - CEL: Full CEL (Common Expression Language) expressions
      with advanced functions and capabilities.
      Examples:
        - "args.command.contains('rm -rf')"
        - "args.path.startsWith('/etc/')"
        - "args.tags.exists(t, t == 'production')"
        - "args.amount > 1000 && args.approved == false"
    """

    SIMPLE = "simple"
    CEL = "cel"


def references_grant(expression: str) -> bool:
    """Find grant attribute/index access while ignoring quoted string literals."""
    tokens = re.finditer(
        r"\"(?:\\.|[^\"\\])*\"|'(?:\\.|[^'\\])*'|(?<![\w.])grant\s*(?:\.|\[)",
        expression,
    )
    return any(token.group()[0] not in ("'", '"') for token in tokens)


class ToolCondition(RouteFields):
    """Condition for when to apply actions to tool invocations.

    Supports two types of conditions, both evaluated in every edition:

    Simple conditions:
        Basic comparisons using Python-like syntax. These are evaluated
        using a lightweight parser that supports basic operators.

        Supported operators: ==, !=, >, <, >=, <=

        Examples:
            - "args.amount > 500"
            - "args.recipient == 'bob'"
            - "args.count <= 10"

    CEL conditions:
        Full CEL (Common Expression Language) expressions with advanced
        functions like contains(), startsWith(), endsWith(), exists(), etc.

        Examples:
            - "args.command.contains('rm -rf')"
            - "args.path.startsWith('/etc/')"
            - "args.environment == 'production' && args.force == true"
            - "args.tags.exists(t, t == 'sensitive')"

    Attributes:
        expression: Expression to evaluate against tool arguments.
        action: Action to take when condition matches.
        condition_type: Type of expression, 'simple' or 'cel'.
        description: Optional human-readable description.
    """

    approval_behavior: Literal["every_call", "attended_only"] | None = None
    approval_workflow: Optional[str] = None
    enabled: bool = True
    expression: str = Field(..., description="Expression to evaluate against tool args")
    action: ConditionAction = Field(
        ConditionAction.REQUIRE_APPROVAL, description="Action when condition matches"
    )
    condition_type: ConditionType = Field(
        ConditionType.SIMPLE,
        description="Expression type: 'simple' or 'cel'",
    )
    description: Optional[str] = Field(
        None, description="Human-readable description of this condition"
    )

    model_config = ConfigDict(use_enum_values=True)

    @field_validator("expression")
    @classmethod
    def validate_expression_not_empty(cls, v: str) -> str:
        """Ensure expression is not empty."""
        if not v.strip():
            raise ValueError("Condition expression cannot be empty")
        return v.strip()


class ToolSource(str, Enum):
    """Source types for tools."""

    BUILTIN = "builtin"
    MCP = "mcp"
    HTTP = "http"
    AGENT = "agent"


def is_known_tool_source(source: str) -> bool:
    """Return True if source is a ToolSource value (case-insensitive)."""
    return source.lower() in {item.value for item in ToolSource}


class ToolDefinition(RouteFields):
    """Tool configuration definition in policy YAML.

    Attributes:
        name: Tool name (must match actual tool name).
        source: Source type or MCP server name.
        enabled: Whether the tool is enabled.
        approval_workflow: Name of approval route to use (reference).
        conditions: List of conditions for conditional behavior.
        description: Optional custom description override.
        custom_config: Additional tool-specific configuration.
    """

    name: str = Field(..., description="Tool name")
    server_id: Optional[UUID] = None
    upstream_name: Optional[str] = Field(
        None, description="Stable name on the MCP server"
    )
    source: str = Field(
        "builtin",
        description=(
            "Source: a ToolSource value ('builtin', 'mcp', 'http', 'agent') "
            "or an MCP server name"
        ),
    )

    @field_validator("source")
    @classmethod
    def normalize_tool_source(cls, value: str) -> str:
        """Canonicalize built-in source types while preserving MCP server names."""
        return value.lower() if is_known_tool_source(value) else value

    enabled: bool = Field(True, description="Whether the tool is enabled")
    approval_workflow: Optional[str] = Field(
        None, description="Name of approval route to use"
    )
    conditions: Optional[List[ToolCondition]] = Field(
        None, description="Conditions for conditional behavior"
    )
    description: Optional[str] = Field(None, description="Custom description override")
    justification: Optional[Literal["off", "optional", "required"]] = Field(
        None,
        description="Justification mode: null (inherit), 'off', 'optional' (agent may provide), 'required' (agent must provide)",
    )
    custom_config: Optional[Dict[str, Any]] = Field(
        None, description="Additional tool-specific configuration"
    )

    @field_validator("source")
    @classmethod
    def validate_source(cls, v: str) -> str:
        """Validate source is either a known type or a custom MCP server name."""
        # Allow enum values and custom server names
        if v.lower() in [e.value for e in ToolSource]:
            return v.lower()
        # Custom MCP server names are allowed
        return v

    @field_validator("conditions")
    @classmethod
    def validate_tool_condition_actions(
        cls, value: Optional[List[ToolCondition]]
    ) -> Optional[List[ToolCondition]]:
        """Reject actions only the model I/O evaluator implements.

        The tool evaluator has no notify branch, so a tool condition with
        ``notify`` would silently act as something else.
        """
        for condition in value or []:
            action = getattr(condition.action, "value", condition.action)
            if action in MODEL_IO_ONLY_ACTIONS:
                raise ValueError(
                    f"Tool conditions do not support action '{action}'. "
                    "Use it in a model_io rule."
                )
        return value


class UnknownToolsPolicy(str, Enum):
    """Policy for handling unknown/new tools."""

    ALLOW = "allow"
    DENY = "deny"
    REQUIRE_APPROVAL = "require_approval"


class ModelIOTarget(str, Enum):
    """Stable rule targets for model request and response payloads."""

    REQUEST = "model.request"
    RESPONSE = "model.response"


class DetectorTimeoutFailMode(str, Enum):
    """Fail mode when a detector exceeds its hard timeout.

    Default is ``deny`` (fail closed). Set ``allow`` to skip the timed-out
    rule and continue evaluation.
    """

    ALLOW = "allow"
    DENY = "deny"


#: Types the ``pii`` detector scans when a rule does not list any. New
#: built-in types are opt-in so rules written before they existed keep
#: their behaviour.
SUPPORTED_PII_TYPES = ("email", "phone", "credit_card")

#: Every built-in sensitive-data type a rule may select.
BUILTIN_SENSITIVE_TYPES = BUILTIN_TYPE_IDS

#: Locales ``national_id`` understands.
SUPPORTED_NATIONAL_ID_LOCALES = ("us", "de", "uk", "fr", "nl")


def _validate_type_names(value: List[str], *, label: str) -> List[str]:
    """Accept built-in type ids and well-formed custom names.

    Custom names (patterns, keyword lists, registered detectors) are checked
    against the document's ``sensitive_data.detectors`` block by
    :class:`PolicyDocument`; here only the shape is enforced so a typo such
    as ``Email`` or ``credit-card`` is rejected with the full list.
    """
    if not value:
        raise ValueError(f"{label} must not be empty")
    unknown = [
        item
        for item in value
        if item not in BUILTIN_SENSITIVE_TYPES and not TYPE_NAME_RE.match(str(item))
    ]
    if unknown:
        raise ValueError(
            f"Unknown PII types: {unknown}. Supported: {list(BUILTIN_SENSITIVE_TYPES)} "
            "or the name of a custom pattern or keyword list"
        )
    return list(dict.fromkeys(value))


class PIIDetectorConfig(BaseModel):
    """Deterministic PII detector configuration.

    ``types`` selects which entity recognizers run: any built-in sensitive
    data type or the name of a custom pattern or keyword list declared under
    ``sensitive_data.detectors``. Unknown names are rejected at schema
    validation. Third-party recognizers must be registered explicitly and
    stay off by default.
    """

    types: List[str] = Field(
        default_factory=lambda: list(SUPPORTED_PII_TYPES),
        description=(
            "Sensitive data types to scan (built-in ids or custom entry names); "
            "default email, phone, credit_card"
        ),
    )

    @field_validator("types")
    @classmethod
    def validate_pii_types(cls, value: List[str]) -> List[str]:
        """Reject unknown PII types so YAML cannot silently skip a scan."""
        return _validate_type_names(value, label="pii.types")


class CustomPatternDefinition(BaseModel):
    """Account-defined regex sensitive-data type.

    The regex is compiled through a safety gate: a length cap and a static
    check that rejects nested quantifiers such as ``(a+)+``. It also runs
    under the rule's detector timeout.
    """

    name: str = Field(..., description="Type name used in rules (snake_case)")
    regex: str = Field(..., description="Python regular expression")
    flags: List[Literal["i", "m", "s", "x"]] = Field(
        default_factory=list, description="Regex flags: i, m, s, x"
    )
    description: Optional[str] = Field(None, description="Human-readable note")

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: str) -> str:
        """Names are identifiers and cannot shadow a built-in type."""
        if not TYPE_NAME_RE.match(value or ""):
            raise ValueError(
                f"Custom pattern name {value!r} must match {TYPE_NAME_RE.pattern}"
            )
        if value in BUILTIN_SENSITIVE_TYPES:
            raise ValueError(f"Custom pattern name {value!r} is a built-in type")
        return value

    @model_validator(mode="after")
    def validate_regex(self) -> "CustomPatternDefinition":
        """Compile once so an unsafe pattern fails at validation time."""
        try:
            compile_safe_regex(self.regex, self.flags)
        except UnsafePatternError as exc:
            raise ValueError(f"custom_patterns[{self.name}]: {exc}") from exc
        return self


class KeywordListDefinition(BaseModel):
    """Account-defined keyword list matched on whole words only."""

    name: str = Field(..., description="Type name used in rules (snake_case)")
    terms: List[str] = Field(..., min_length=1, description="Terms to match")
    case_sensitive: bool = Field(False, description="Match case exactly")
    description: Optional[str] = Field(None, description="Human-readable note")

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: str) -> str:
        """Names are identifiers and cannot shadow a built-in type."""
        if not TYPE_NAME_RE.match(value or ""):
            raise ValueError(
                f"Keyword list name {value!r} must match {TYPE_NAME_RE.pattern}"
            )
        if value in BUILTIN_SENSITIVE_TYPES:
            raise ValueError(f"Keyword list name {value!r} is a built-in type")
        return value

    @model_validator(mode="after")
    def validate_terms(self) -> "KeywordListDefinition":
        """Compile once so an empty or oversized list fails at validation."""
        try:
            compile_keyword_pattern(self.terms, self.case_sensitive)
        except ValueError as exc:
            raise ValueError(f"keywords[{self.name}]: {exc}") from exc
        return self


class SensitiveDataDetectorsConfig(BaseModel):
    """Account-wide detector configuration shared by every rule.

    ``types`` is the default scan set for rules that do not list their own.
    ``locales`` narrows ``national_id``. Custom patterns and keyword lists
    become selectable type names.
    """

    types: Optional[List[str]] = Field(
        None,
        description="Default types to scan; omit for every built-in and custom type",
    )
    locales: List[str] = Field(
        default_factory=list,
        description="national_id locales (us, de, uk, fr, nl); empty means all",
    )
    custom_patterns: List[CustomPatternDefinition] = Field(
        default_factory=list, max_length=MAX_CUSTOM_PATTERNS
    )
    keywords: List[KeywordListDefinition] = Field(
        default_factory=list, max_length=MAX_KEYWORD_LISTS
    )
    classifiers: List[ClassifierDefinition] = Field(
        default_factory=list,
        max_length=MAX_CLASSIFIERS,
        description=(
            "Model classifiers that judge meaning (Phase A of #2760: "
            "configuration and evaluation harness; rules that use one fail "
            "closed until enforcement ships)"
        ),
    )
    medical_record_number_pattern: Optional[str] = Field(
        None,
        description="Identifier regex that follows an MRN keyword (default digits)",
    )

    @field_validator("types")
    @classmethod
    def validate_types(cls, value: Optional[List[str]]) -> Optional[List[str]]:
        """Shape check; names are cross-checked in ``validate_names``."""
        if value is None:
            return None
        return _validate_type_names(value, label="sensitive_data.detectors.types")

    @field_validator("locales")
    @classmethod
    def validate_locales(cls, value: List[str]) -> List[str]:
        """Only locales with a detector are accepted."""
        lowered = [str(item).lower() for item in value]
        unknown = [
            item for item in lowered if item not in SUPPORTED_NATIONAL_ID_LOCALES
        ]
        if unknown:
            raise ValueError(
                f"Unknown national_id locales: {unknown}. "
                f"Supported: {list(SUPPORTED_NATIONAL_ID_LOCALES)}"
            )
        return list(dict.fromkeys(lowered))

    @field_validator("medical_record_number_pattern")
    @classmethod
    def validate_mrn_pattern(cls, value: Optional[str]) -> Optional[str]:
        """Same safety gate as custom patterns, plus the composed form."""
        if value is None:
            return None
        try:
            compile_mrn_pattern(value)
        except UnsafePatternError as exc:
            raise ValueError(f"medical_record_number_pattern: {exc}") from exc
        return value

    @model_validator(mode="after")
    def validate_names(self) -> "SensitiveDataDetectorsConfig":
        """Custom names are unique and ``types`` only names known entries."""
        seen: set[str] = set()
        for name in self.custom_names():
            if name in seen:
                raise ValueError(f"Duplicate sensitive_data detector name: '{name}'")
            seen.add(name)
        classifier_names: set[str] = set()
        for classifier in self.classifiers:
            if classifier.name in classifier_names:
                raise ValueError(
                    f"Duplicate sensitive_data classifier name: '{classifier.name}'"
                )
            classifier_names.add(classifier.name)
        if self.types:
            registered = set(registered_type_ids())
            unknown = [
                item
                for item in self.types
                if item not in BUILTIN_SENSITIVE_TYPES
                and item not in seen
                and item not in registered
            ]
            if unknown:
                raise ValueError(
                    f"sensitive_data.detectors.types references unknown types "
                    f"{unknown}. Define them under custom_patterns or keywords."
                )
        return self

    def custom_names(self) -> List[str]:
        """Names of custom patterns and keyword lists."""
        return [item.name for item in self.custom_patterns] + [
            item.name for item in self.keywords
        ]

    def known_types(self) -> List[str]:
        """Built-in ids, registered detector names and this block's custom names."""
        return (
            list(BUILTIN_SENSITIVE_TYPES) + registered_type_ids() + self.custom_names()
        )

    def classifier_names(self) -> List[str]:
        """Names of the configured classifiers."""
        return [item.name for item in self.classifiers]

    def classifier(self, name: str) -> Optional[ClassifierDefinition]:
        """The classifier called ``name``, or ``None``."""
        for item in self.classifiers:
            if item.name == name:
                return item
        return None


class SensitiveDataTarget(str, Enum):
    """Payloads a sensitive-data rule can watch."""

    TOOL_ARGS = "tool.args"
    TOOL_RESULT = "tool.result"
    MODEL_REQUEST = "model.request"
    MODEL_RESPONSE = "model.response"


#: Targets evaluated on the MCP tool path.
TOOL_TARGETS = frozenset(
    {SensitiveDataTarget.TOOL_ARGS.value, SensitiveDataTarget.TOOL_RESULT.value}
)
#: Targets compiled into model I/O rules.
MODEL_TARGETS = frozenset(
    {SensitiveDataTarget.MODEL_REQUEST.value, SensitiveDataTarget.MODEL_RESPONSE.value}
)
#: Targets whose upstream copy can be rewritten by ``redact_upstream``.
UPSTREAM_REDACTABLE_TARGETS = frozenset(
    {
        SensitiveDataTarget.TOOL_ARGS.value,
        SensitiveDataTarget.TOOL_RESULT.value,
        SensitiveDataTarget.MODEL_REQUEST.value,
    }
)

#: Actions a sensitive-data rule may take. ``allow`` is not one of them: a
#: rule exists to react to a match.
SENSITIVE_DATA_RULE_ACTIONS = frozenset(
    {
        ConditionAction.NOTIFY.value,
        ConditionAction.DENY.value,
        ConditionAction.REQUIRE_APPROVAL.value,
        ConditionAction.REDACT.value,
    }
)


class ToolException(BaseModel):
    """One exact client-visible route, including the server to avoid collisions."""

    model_config = ConfigDict(extra="forbid")
    server: str = Field(min_length=1, max_length=255)
    tool: str = Field(min_length=1, max_length=255)


class SensitiveDataScope(BaseModel):
    """Where a rule applies. Empty lists mean every agent, tool or server.

    ``agents`` holds managed agent ids. ``tools`` holds client-visible tool
    names. ``servers`` holds MCP server names; builtin tools belong to the
    ``preloop-mcp`` pseudo server. Scopes only narrow tool targets; model
    targets honour only ``agents``. Exceptions require a known server.
    """

    model_config = ConfigDict(extra="forbid")

    agents: List[str] = Field(default_factory=list, description="Managed agent ids")
    tools: List[str] = Field(default_factory=list, description="Tool names")
    servers: List[str] = Field(default_factory=list, description="MCP server names")

    exclude_tools: List[ToolException] = Field(
        default_factory=list, exclude_if=lambda v: not v
    )
    exclude_servers: List[str] = Field(default_factory=list, exclude_if=lambda v: not v)

    def is_empty(self) -> bool:
        """True when the rule applies everywhere."""
        return not (
            self.agents
            or self.tools
            or self.servers
            or self.exclude_tools
            or self.exclude_servers
        )

    def matches(
        self,
        *,
        tool_name: Optional[str] = None,
        server_name: Optional[str] = None,
        managed_agent_id: Optional[str] = None,
    ) -> bool:
        """Intersect inclusions, then subtract exact exceptions."""
        if server_name and (
            server_name in self.exclude_servers
            or any(
                route.server == server_name and route.tool == tool_name
                for route in self.exclude_tools
            )
        ):
            return False
        if self.agents and (
            managed_agent_id is None or str(managed_agent_id) not in self.agents
        ):
            return False
        if self.tools and (tool_name is None or tool_name not in self.tools):
            return False
        if self.servers and (
            server_name is None
            or server_name.lower() not in {item.lower() for item in self.servers}
        ):
            return False
        return True


class ApproverView(str, Enum):
    """What an approver can see while a request is pending."""

    REDACTED = "redacted"
    ORIGINAL_UNTIL_DECIDED = "original_until_decided"


class RestoreDestination(BaseModel):
    """Exact proxied tool and declared argument paths allowed to receive values."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    server: str = Field(min_length=1, max_length=255, pattern=r"^[^*?]+$")
    tool: str = Field(min_length=1, max_length=255, pattern=r"^[a-zA-Z0-9_.-]+$")
    arguments: List[str] = Field(min_length=1, max_length=64)

    @field_validator("arguments")
    @classmethod
    def validate_paths(cls, paths: List[str]) -> List[str]:
        """Accept only exact properties and explicit array steps."""
        for path in paths:
            if len(path) > 512 or not re.fullmatch(
                r"[a-zA-Z0-9_-]+(?:\[\]|\.[a-zA-Z0-9_-]+)*", path
            ):
                raise ValueError("Use exact argument paths such as recipients[].email")
        return paths


class SensitiveDataRule(RouteFields):
    """One rule: which payloads to scan, for which types, and what to do.

    Model targets compile to ordinary model I/O rules so there is one
    evaluator per path. Tool targets run on MCP tool arguments before the
    call and on the result after it.
    """

    id: str = Field(..., min_length=1, description="Stable rule identifier")
    enabled: bool = Field(True, description="Whether this rule is evaluated")
    description: Optional[str] = Field(None, description="Human-readable description")
    on: List[SensitiveDataTarget] = Field(
        ..., min_length=1, description="Targets: tool.args, tool.result, model.*"
    )
    scope: SensitiveDataScope = Field(
        default_factory=SensitiveDataScope, description="Agents, tools, servers"
    )
    types: Optional[List[str]] = Field(
        None,
        description="Types to scan; default the detectors block types or every type",
    )
    action: ConditionAction = Field(
        ..., description="notify, deny, require_approval or redact"
    )
    approver_view: Optional[ApproverView] = Field(
        None,
        description=(
            "Pending content visibility override. Defaults to the classifier "
            "setting or original_until_decided."
        ),
    )
    approval_workflow: Optional[str] = Field(
        None, description="Approval route name for require_approval"
    )
    classifiers: Optional[List[str]] = Field(
        None,
        min_length=1,
        max_length=MAX_CLASSIFIERS_PER_RULE,
        description=(
            "Classifier to run (one per rule). Without types the rule runs "
            "only the classifier"
        ),
    )
    condition: Optional[str] = Field(
        None,
        min_length=1,
        max_length=10000,
        description=(
            "CEL predicate instead of a detector scan, for tool.args only. "
            "Bindings: args, tool.name and tool.server. Errors skip notify rules; others deny."
        ),
    )

    @model_validator(mode="after")
    def validate_condition(self) -> "SensitiveDataRule":
        """Keep predicate rules distinct from detector and redaction rules."""
        if self.condition is None:
            return self
        if self.target_values() != ["tool.args"]:
            raise ValueError("condition rules require on: [tool.args]")
        if self.types is not None or self.action_value() == "redact":
            raise ValueError("condition rules cannot set types or redact")
        if self.classifiers:
            raise ValueError("condition rules cannot set classifiers")
        from preloop.services.cel_programs import compile_cel_program

        try:
            compile_cel_program(self.condition)
        except Exception as exc:
            raise ValueError("Invalid CEL condition") from exc
        return self

    restore_to: Optional[List[RestoreDestination]] = Field(
        None,
        min_length=1,
        max_length=64,
        description="Issue scoped placeholders in live tool results for these destinations.",
    )

    @model_validator(mode="after")
    def validate_restore_to(self) -> "SensitiveDataRule":
        """Only deterministic live result redaction can issue placeholders."""
        if self.restore_to and (
            self.action_value() != "redact"
            or not self.redact_upstream
            or "tool.result" not in self.target_values()
            or self.classifiers
            or not {"email", "phone"}.intersection(self.types or [])
            or self.on_detector_timeout == "allow"
        ):
            raise ValueError(
                "restore_to requires live tool.result redaction with explicit "
                "email or phone types, no classifier and fail-closed detection"
            )
        return self

    redact_upstream: bool = Field(
        False,
        description=(
            "With action redact, also rewrite what goes upstream: the tool "
            "arguments sent to the server, the tool result returned to the "
            "agent, the model request sent to the provider. Default keeps the "
            "original upstream and redacts stored copies only. Tools that need "
            "the value break when this is on."
        ),
    )
    detector_timeout_ms: int = Field(
        500, ge=50, le=30000, description="Hard timeout for detectors on this rule"
    )
    on_detector_timeout: DetectorTimeoutFailMode = Field(
        DetectorTimeoutFailMode.DENY,
        description="Fail mode when detectors time out (default deny)",
    )

    model_config = ConfigDict(use_enum_values=True)

    @field_validator("id")
    @classmethod
    def validate_id(cls, value: str) -> str:
        """Rule ids appear in audit rows and approval tickets."""
        stripped = value.strip()
        if not stripped:
            raise ValueError("sensitive_data rule id cannot be empty")
        return stripped

    @model_validator(mode="after")
    def validate_redact_upstream(self) -> "SensitiveDataRule":
        """``redact_upstream`` needs the redact action and a rewritable target.

        Upstream rewriting exists for tool arguments, tool results and
        model requests. A model response reaches the client through the
        provider adapters and is not rewritten; stored copies still are.
        """
        if not self.redact_upstream:
            return self
        if self.action_value() != ConditionAction.REDACT.value:
            raise ValueError(
                f"sensitive_data rule '{self.id}': redact_upstream requires "
                "action 'redact'"
            )
        if not any(
            item in UPSTREAM_REDACTABLE_TARGETS for item in self.target_values()
        ):
            raise ValueError(
                f"sensitive_data rule '{self.id}': redact_upstream applies to "
                f"{sorted(UPSTREAM_REDACTABLE_TARGETS)}; model.response is "
                "redacted at rest only"
            )
        return self

    @model_validator(mode="after")
    def validate_classifier_rule(self) -> "SensitiveDataRule":
        """Classifier rules: v1 targets; redact means segment redaction.

        The classifier returns no spans, so ``redact`` replaces a whole
        flagged segment (#2760 section 8). That only means something when
        the upstream copy is rewritten, so it needs ``redact_upstream``, and
        it applies to segments (``model.request``, ``tool.result``), not to
        the structured arguments of a tool call.
        """
        if not self.classifiers:
            return self
        targets = self.target_values()
        if SensitiveDataTarget.MODEL_RESPONSE.value in targets:
            raise ValueError(
                f"sensitive_data rule '{self.id}': classifiers do not scan "
                "model.response; use model.request, tool.args or tool.result"
            )
        if self.action_value() == ConditionAction.REDACT.value:
            if not self.redact_upstream:
                raise ValueError(
                    f"sensitive_data rule '{self.id}': redact_upstream: action "
                    "'redact' on a rule with classifiers replaces whole flagged "
                    "segments upstream and needs redact_upstream: true"
                )
            if SensitiveDataTarget.TOOL_ARGS.value in targets:
                raise ValueError(
                    f"sensitive_data rule '{self.id}': on: action 'redact' on a "
                    "rule with classifiers applies to model.request and "
                    "tool.result segments, not tool.args"
                )
        return self

    @field_validator("classifiers")
    @classmethod
    def validate_classifier_names(
        cls, value: Optional[List[str]]
    ) -> Optional[List[str]]:
        """Shape check; names are cross-checked by ``SensitiveDataConfig``."""
        if value is None:
            return None
        for name in value:
            if not TYPE_NAME_RE.match(str(name)):
                raise ValueError(
                    f"Classifier name {name!r} must match {TYPE_NAME_RE.pattern}"
                )
        return list(dict.fromkeys(value))

    @field_validator("on")
    @classmethod
    def validate_targets(cls, value: List[Any]) -> List[Any]:
        """Deduplicate targets, keeping order."""
        return list(dict.fromkeys(value))

    @field_validator("types")
    @classmethod
    def validate_types(cls, value: Optional[List[str]]) -> Optional[List[str]]:
        """Shape check; names are cross-checked by ``SensitiveDataConfig``."""
        if value is None:
            return None
        return _validate_type_names(value, label="sensitive_data.rules[].types")

    @field_validator("action")
    @classmethod
    def validate_action(cls, value: Any) -> Any:
        """Only reactions to a match are meaningful here."""
        action = getattr(value, "value", value)
        if action not in SENSITIVE_DATA_RULE_ACTIONS:
            raise ValueError(
                f"sensitive_data rules do not support action '{action}'. "
                f"Supported: {sorted(SENSITIVE_DATA_RULE_ACTIONS)}"
            )
        return value

    def target_values(self) -> List[str]:
        """Targets as plain strings."""
        return [getattr(item, "value", item) for item in self.on]

    def has_tool_target(self) -> bool:
        """True when the rule watches tool arguments or results."""
        return any(item in TOOL_TARGETS for item in self.target_values())

    def has_model_target(self) -> bool:
        """True when the rule watches model requests or responses."""
        return any(item in MODEL_TARGETS for item in self.target_values())

    def uses_classifier(self) -> bool:
        """True when the rule runs a classifier."""
        return bool(self.classifiers)

    def scans_types(self) -> bool:
        """True when the rule runs the deterministic type scan.

        A classifier rule without its own ``types`` runs only the
        classifier; every other detector rule scans types.
        """
        if self.condition is not None:
            return False
        return not (self.classifiers and self.types is None)

    def action_value(self) -> str:
        """Action as a plain string."""
        return str(getattr(self.action, "value", self.action))


#: JSONPath subset for ``keep_fields``: dotted keys, ``[n]`` and ``[*]``.
#: ``$result`` as the root reads the tool result instead of the arguments.
KEEP_FIELD_RE = re.compile(
    r"^\$(?:result)?(?:\.[A-Za-z_][A-Za-z0-9_\-]*|\[\d+\]|\[\*\])+$"
)
MAX_KEEP_FIELDS = 32


class ReferenceOnlyRule(BaseModel):
    """Store references, never payloads, for the calls in scope (#1124).

    Every store that would hold the arguments or the result of an in-scope
    call holds a reference record instead: tool, server, principal, rule
    id, the values named by ``keep_fields``, HMAC-SHA256 fingerprints of
    the arguments and the result under a per-account salt, byte sizes,
    key names, timing and cost.
    """

    id: str = Field(..., min_length=1, description="Stable rule identifier")
    enabled: bool = Field(True, description="Whether this rule applies")
    description: Optional[str] = Field(None, description="Human-readable description")
    scope: SensitiveDataScope = Field(
        default_factory=SensitiveDataScope, description="Agents, tools, servers"
    )
    keep_fields: List[str] = Field(
        default_factory=list,
        max_length=MAX_KEEP_FIELDS,
        description=(
            "JSONPath subset of fields kept in the record. $.x reads the "
            "arguments (record key kept); $result.x reads the tool result's "
            "structuredContent, or its first JSON text block (record key "
            "kept_result)"
        ),
    )
    approver_view: ApproverView = Field(
        ApproverView.REDACTED,
        description=(
            "redacted: approvers see the reference record. "
            "original_until_decided: the raw arguments are kept encrypted on "
            "the pending approval, shown in the console only, and deleted "
            "at decision."
        ),
    )

    model_config = ConfigDict(use_enum_values=True)

    @field_validator("id")
    @classmethod
    def validate_id(cls, value: str) -> str:
        """Rule ids appear in reference records."""
        stripped = value.strip()
        if not stripped:
            raise ValueError("reference_only rule id cannot be empty")
        return stripped

    @field_validator("keep_fields")
    @classmethod
    def validate_keep_fields(cls, value: List[str]) -> List[str]:
        """Only the documented JSONPath subset is accepted."""
        for path in value:
            if not KEEP_FIELD_RE.match(path or ""):
                raise ValueError(
                    f"keep_fields entry {path!r} is not supported. Use dotted "
                    "keys, [n] or [*] after $ (arguments) or $result (tool "
                    "result), for example $.consent_id, $.items[*].id or "
                    "$result.consent_id"
                )
        return list(dict.fromkeys(value))

    @model_validator(mode="after")
    def validate_scope_names_something(self) -> "ReferenceOnlyRule":
        """A reference-only rule must name a tool, a server or an agent."""
        if self.scope.is_empty():
            raise ValueError(
                f"reference_only rule '{self.id}' must set scope.tools, "
                "scope.servers, scope.agents or an exception; an empty scope would stop "
                "every store from holding any tool payload"
            )
        return self

    def approver_view_value(self) -> str:
        """Approver view as a plain string."""
        return str(getattr(self.approver_view, "value", self.approver_view))


class SensitiveDataConfig(BaseModel):
    """Top-level ``sensitive_data`` block.

    ``detectors`` is shared configuration; ``rules`` react to matches on
    tool and model payloads. The redact action (#1123) and reference-only
    logging (#1124) extend this block.
    """

    placeholder_ttl_seconds: int = Field(
        3600,
        strict=True,
        ge=1,
        le=86400,
        description="Lifetime from first issue of a reversible tool placeholder.",
    )
    detectors: Optional[SensitiveDataDetectorsConfig] = Field(
        None, description="Types, locales, custom patterns and keyword lists"
    )
    rules: List[SensitiveDataRule] = Field(
        default_factory=list, description="Rules over tool and model payloads"
    )
    reference_only: List[ReferenceOnlyRule] = Field(
        default_factory=list,
        description="Tools, servers and agents whose calls are stored as references",
    )

    @model_validator(mode="after")
    def validate_rules(self) -> "SensitiveDataConfig":
        """Rule ids are unique and rule types are declared."""
        known = self.known_types()
        seen: set[str] = set()
        reference_ids: set[str] = set()
        for reference in self.reference_only:
            if reference.id in reference_ids:
                raise ValueError(
                    f"Duplicate sensitive_data reference_only id: '{reference.id}'"
                )
            reference_ids.add(reference.id)
        for rule in self.rules:
            if rule.id in seen:
                raise ValueError(f"Duplicate sensitive_data rule id: '{rule.id}'")
            seen.add(rule.id)
            unknown = [item for item in (rule.types or []) if item not in known]
            if unknown:
                raise ValueError(
                    f"sensitive_data rule '{rule.id}' scans unknown types {unknown}. "
                    "Define them under sensitive_data.detectors.custom_patterns "
                    "or keywords."
                )
            missing = [
                name
                for name in rule.classifiers or []
                if name not in self.classifier_names()
            ]
            if missing:
                raise ValueError(
                    f"sensitive_data rule '{rule.id}' references unknown "
                    f"classifiers {missing}. Define them under "
                    "sensitive_data.detectors.classifiers."
                )
        return self

    def classifier_names(self) -> List[str]:
        """Names of the configured classifiers."""
        if self.detectors is None:
            return []
        return self.detectors.classifier_names()

    def classifier(self, name: str) -> Optional[ClassifierDefinition]:
        """The classifier called ``name``, or ``None``."""
        if self.detectors is None:
            return None
        return self.detectors.classifier(name)

    def known_types(self) -> List[str]:
        """Built-in ids, registered detector names and configured custom names."""
        if self.detectors is None:
            return list(BUILTIN_SENSITIVE_TYPES) + registered_type_ids()
        return self.detectors.known_types()

    def default_types(self) -> List[str]:
        """Types a rule without its own list scans."""
        if self.detectors is not None and self.detectors.types:
            return list(self.detectors.types)
        return self.known_types()

    def types_for_rule(self, rule: SensitiveDataRule) -> List[str]:
        """Resolved type list for ``rule``."""
        return list(rule.types) if rule.types else self.default_types()

    def enabled_rules(self) -> List[SensitiveDataRule]:
        """Rules that are switched on, in document order."""
        return [rule for rule in self.rules if rule.enabled]

    def has_tool_rules(self) -> bool:
        """True when any enabled rule watches a tool target."""
        return any(rule.has_tool_target() for rule in self.enabled_rules())

    def enabled_reference_rules(self) -> List[ReferenceOnlyRule]:
        """Reference-only rules that are switched on, in document order."""
        return [rule for rule in self.reference_only if rule.enabled]

    def has_redact_rules(self) -> bool:
        """True when any enabled rule redacts."""
        return any(
            rule.action_value() == ConditionAction.REDACT.value
            for rule in self.enabled_rules()
        )


class ModerationDetectorConfig(BaseModel):
    """Moderation detector configuration.

    ``backend`` names a registered checker. The built-in ``local`` backend
    is a keyword ruleset and works without a live provider. Tests register
    a ``fake`` backend.
    """

    backend: str = Field(
        "local",
        description="Registered moderation backend name (default: local)",
    )


class ModelIODetectors(BaseModel):
    """Detectors enabled for one model I/O rule.

    A detector runs only when this block enables it or when a condition
    expression references its attributes (pii., injection., moderation.).
    """

    pii: Optional[Union[bool, PIIDetectorConfig]] = Field(
        None, description="Enable PII scan, optionally with entity types"
    )
    injection: Optional[bool] = Field(
        None, description="Enable prompt-injection heuristics"
    )
    moderation: Optional[Union[bool, ModerationDetectorConfig]] = Field(
        None, description="Enable moderation check"
    )
    classifier: Optional[ModelIOClassifierBinding] = Field(
        None,
        description=(
            "Run a configured classifier (model.request only). Phase A of "
            "#2760: rules that use one fail closed until enforcement ships"
        ),
    )


class ModelIORule(RouteFields):
    """Content policy rule targeting model.request or model.response.

    Conditions use the same simple/CEL style as tool rules. Documented
    attributes include model.id, model.provider, model.name, session.id,
    request.text, response.text, pii.found, pii.types_found,
    injection.score, injection.matched_patterns, moderation.flagged,
    and moderation.categories.
    """

    id: str = Field(..., min_length=1, description="Stable rule identifier")
    target: ModelIOTarget = Field(..., description="model.request or model.response")
    enabled: bool = Field(True, description="Whether this rule is evaluated")
    description: Optional[str] = Field(None, description="Human-readable description")
    approver_view: Optional[ApproverView] = Field(
        None,
        description=(
            "Pending content visibility override. Defaults to the classifier "
            "setting or original_until_decided."
        ),
    )
    approval_workflow: Optional[str] = Field(
        None, description="Approval route name for require_approval"
    )
    detectors: Optional[ModelIODetectors] = Field(
        None, description="Detectors to run for this rule"
    )
    detector_timeout_ms: int = Field(
        500,
        ge=50,
        le=30000,
        description="Hard timeout for detectors on this rule",
    )
    on_detector_timeout: DetectorTimeoutFailMode = Field(
        DetectorTimeoutFailMode.DENY,
        description="Fail mode when detectors time out (default deny)",
    )
    conditions: List[ToolCondition] = Field(
        ...,
        min_length=1,
        description="First matching condition wins, same as tools",
    )
    redact_upstream: bool = Field(
        False,
        description=(
            "With a redact condition on model.request, also rewrite the request "
            "sent to the provider. Default keeps the original upstream and "
            "redacts at rest. Not available for model.response."
        ),
    )

    model_config = ConfigDict(use_enum_values=True)

    @field_validator("id")
    @classmethod
    def validate_id_not_empty(cls, value: str) -> str:
        """Rule ids are used in audit and approval tickets."""
        stripped = value.strip()
        if not stripped:
            raise ValueError("model_io rule id cannot be empty")
        return stripped

    def classifier_name(self) -> Optional[str]:
        """Name of the classifier this rule binds, or ``None``."""
        if self.detectors is None or self.detectors.classifier is None:
            return None
        return self.detectors.classifier.name

    def uses_classifier(self) -> bool:
        """True when the rule binds a classifier or reads its attributes."""
        return self.classifier_name() is not None or any(
            expression_uses_classifier(condition.expression)
            for condition in self.conditions or []
        )

    @model_validator(mode="after")
    def validate_classifier_binding(self) -> "ModelIORule":
        """Classifier rules: model.request only, bound by name.

        A ``redact`` condition that reads ``classifier.*`` replaces whole
        flagged segments upstream, so the rule needs ``redact_upstream``.
        """
        if not self.uses_classifier():
            return self
        if self.classifier_name() is None:
            raise ValueError(
                f"model_io rule '{self.id}': conditions read classifier.* but "
                "detectors.classifier is not set; name the classifier with "
                "detectors.classifier.name"
            )
        target = str(getattr(self.target, "value", self.target))
        if target != ModelIOTarget.REQUEST.value:
            raise ValueError(
                f"model_io rule '{self.id}': detectors.classifier is only "
                "available on model.request"
            )
        for condition in self.conditions or []:
            action = str(getattr(condition.action, "value", condition.action))
            if action == ConditionAction.REDACT.value and not self.redact_upstream:
                raise ValueError(
                    f"model_io rule '{self.id}': redact_upstream: action "
                    "'redact' on a rule with detectors.classifier replaces whole "
                    "flagged segments upstream and needs redact_upstream: true"
                )
        return self

    @model_validator(mode="after")
    def validate_redact_upstream_target(self) -> "ModelIORule":
        """Response bodies are not rewritten upstream; reject a silent no-op."""
        target = str(getattr(self.target, "value", self.target))
        if self.redact_upstream and target == ModelIOTarget.RESPONSE.value:
            raise ValueError(
                f"model_io rule '{self.id}': redact_upstream is not available for "
                "model.response; responses are redacted at rest only"
            )
        return self


def _rule_pii_types(rule: ModelIORule) -> List[str]:
    """Types a model_io rule's ``pii`` detector lists (empty when implicit)."""
    detectors = rule.detectors
    if detectors is None or not isinstance(detectors.pii, PIIDetectorConfig):
        return []
    return list(detectors.pii.types)


class DefaultsDefinition(RouteFields):
    """Account defaults for unmatched MCP calls; native tools keep client fallback.

    Missing defaults preserve allow/false. ``inherit_from_parent`` is accepted
    and remains unread; scoped defaults are unsupported.
    """

    unknown_tools: UnknownToolsPolicy = Field(
        UnknownToolsPolicy.ALLOW,
        description="Action for unmatched MCP calls; defaults to allow for existing accounts",
    )
    require_approval_for_new_tools: bool = Field(
        False,
        description="Require one approval per previously unlisted MCP tool route",
    )
    default_approval_workflow: Optional[str] = Field(
        None,
        description="Resolvable route name required for approval defaults",
    )
    inherit_from_parent: bool = Field(
        True,
        description="Not used; apply accepts any value and ignores it",
    )
    model_config = ConfigDict(use_enum_values=True)


class PolicySetMember(BaseModel):
    """Portable server and upstream tool names, with no credential data."""

    server: str | None = Field(default=None, min_length=1)
    tool_name: str | None = Field(default=None, min_length=1, max_length=255)

    @model_validator(mode="after")
    def check_identity(self) -> "PolicySetMember":
        """Require a concrete builtin for a member without a server."""
        if self.server is None:
            from preloop.api.endpoints.tools import BUILTIN_TOOLS

            if self.tool_name not in {tool["name"] for tool in BUILTIN_TOOLS}:
                raise ValueError("Select a server or a built-in tool")
        return self


class PolicySetRule(PolicySetMember):
    """Set-local decision attached to an exact tool name."""

    tool_name: str = Field(min_length=1, max_length=255)
    decision: Literal["allow", "deny", "require_approval"]
    preset: Literal["code_writes", "code_no_delete", "treat_as_read"] | None = Field(
        default=None, exclude_if=lambda value: value is None
    )

    @model_validator(mode="after")
    def check_preset(self) -> "PolicySetRule":
        """Conditional presets always fall back to requiring approval."""
        if self.preset == "treat_as_read":
            if self.decision != "allow" or self.server is None:
                raise ValueError("Only an allowed server tool can be treated as a read")
        elif self.preset and self.decision != "require_approval":
            raise ValueError("A code preset requires an approval fallback")
        return self


class PolicyToolSet(BaseModel):
    """A portable set, upserted by slug while retaining existing assignments."""

    name: str = Field(min_length=1, max_length=100)
    slug: str = Field(max_length=80, pattern=r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
    description: str = Field(default="", max_length=4000)
    enabled: bool = True
    include_builtins: bool = True
    read_only: bool = False
    approve_changes: bool = False
    members: list[PolicySetMember] = Field(default_factory=list)
    rules: list[PolicySetRule] = Field(default_factory=list)

    @model_validator(mode="after")
    def unique_rules(self) -> "PolicyToolSet":
        """Reject ambiguous decisions before import."""
        if len({(r.server, r.tool_name) for r in self.rules}) != len(self.rules):
            raise ValueError("Duplicate tool set rule")
        # Selection and decision precedence are independent of YAML list order.
        self.members.sort(
            key=lambda member: (member.server or "", member.tool_name or "")
        )
        self.rules.sort(key=lambda rule: (rule.server or "", rule.tool_name))
        return self


class PolicyDocument(RouteFields):
    """Complete policy document schema.

    This is the root model for YAML/JSON policy files.

    Attributes:
        version: Schema version for compatibility checking.
        metadata: Policy metadata (name, description, etc.).
        mcp_servers: List of MCP server definitions.
        approval_workflows: List of approval route definitions.
        tools: List of tool configuration definitions.
        model_io: List of model request/response content policy rules.
        sensitive_data: Detector configuration shared by model and tool rules.
        defaults: Default behavior settings.
    """

    version: PolicyVersion = Field(
        PolicyVersion.V1_0, description="Policy schema version"
    )
    metadata: PolicyMetadata = Field(..., description="Policy metadata")
    mcp_servers: Optional[List[MCPServerDefinition]] = Field(
        None, description="MCP server definitions"
    )
    approval_workflows: Optional[List[ApprovalWorkflowDefinition]] = Field(
        None, description="Approval route definitions"
    )
    tools: Optional[List[ToolDefinition]] = Field(
        None, description="Tool configuration definitions"
    )
    model_io: Optional[List[ModelIORule]] = Field(
        None,
        description=(
            "Model request and response content policy rules. Omitted or null "
            "preserves existing rules on import; an explicit list replaces "
            "them, and [] removes all model I/O rules."
        ),
    )
    sensitive_data: Optional[SensitiveDataConfig] = Field(
        None, description="Sensitive data detectors shared by model and tool rules"
    )
    tool_sets: list[PolicyToolSet] | None = None
    resource_shares: list[ResourceShareDefinition] | None = None
    access_rules: list[AccessRuleDefinition] | None = None
    access_rule_mode: dict[Action, Mode] | None = None
    resource_access: list[ResourceAccessPolicy] | None = Field(None, max_length=1000)

    defaults: Optional[DefaultsDefinition] = Field(
        None, description="Default behavior settings"
    )

    model_config = ConfigDict(use_enum_values=True)

    @model_validator(mode="before")
    @classmethod
    def reject_scoped_defaults(cls, data: Any) -> Any:
        """Reject defaults attached to a scope instead of the account."""
        if isinstance(data, dict):
            if "decide_own_asks" in data or "subject_governance" in data:
                raise ValueError(
                    "Only a signed-in owner can change decide_own_asks in People."
                )
            metadata = data.get("metadata") or {}
            scoped = data.get("scope") or (
                metadata.get("scope") if isinstance(metadata, dict) else None
            )
            if scoped and data.get("defaults") is not None:
                raise ValueError(
                    "defaults is only supported at account level; scoped defaults are unsupported"
                )
            for index, tool in enumerate(data.get("tools") or []):
                if isinstance(tool, dict) and "defaults" in tool:
                    raise ValueError(
                        f"tools[{index}].defaults is unsupported; use account defaults"
                    )
        return data

    @model_validator(mode="after")
    def validate_references(self) -> "PolicyDocument":
        """Validate intra-document consistency (duplicate names and ids).

        Cross-references to MCP servers and approval routes are not checked
        here: they may point at objects already configured in the account, so
        they are resolved by the account-aware check in ``PolicyApplier`` and
        the ``/policies/validate`` endpoint.
        """
        slugs = [item.slug for item in self.tool_sets or []]
        if len(set(slugs)) != len(slugs):
            raise ValueError("Duplicate tool set slug")
        mcp_server_names: set[str] = set()
        for server in self.mcp_servers or []:
            if server.name in mcp_server_names:
                raise ValueError(f"Duplicate MCP server name: '{server.name}'")
            mcp_server_names.add(server.name)

        workflow_names: set[str] = set()
        for workflow in self.approval_workflows or []:
            if workflow.name in workflow_names:
                raise ValueError(f"Duplicate approval route name: '{workflow.name}'")
            workflow_names.add(workflow.name)

        known_sensitive_types = (
            self.sensitive_data.known_types()
            if self.sensitive_data is not None
            else list(BUILTIN_SENSITIVE_TYPES) + registered_type_ids()
        )

        model_io_ids: set[str] = set()
        for rule in self.model_io or []:
            if rule.id in model_io_ids:
                raise ValueError(f"Duplicate model_io rule id: '{rule.id}'")
            model_io_ids.add(rule.id)
            # Intra-document: a rule may only scan types the document
            # declares (built-ins, registered detectors, custom entries).
            unknown_types = [
                item
                for item in _rule_pii_types(rule)
                if item not in known_sensitive_types
            ]
            if unknown_types:
                raise ValueError(
                    f"model_io rule '{rule.id}' scans unknown PII types "
                    f"{unknown_types}. Define them under "
                    "sensitive_data.detectors.custom_patterns or keywords."
                )
            # A document without a sensitive_data block keeps the stored
            # one; that reference is resolved by the account-aware check.
            classifier_name = rule.classifier_name()
            if (
                classifier_name is not None
                and self.sensitive_data is not None
                and classifier_name not in self.sensitive_data.classifier_names()
            ):
                raise ValueError(
                    f"model_io rule '{rule.id}': detectors.classifier.name "
                    f"'{classifier_name}' is not defined under "
                    "sensitive_data.detectors.classifiers"
                )

        return self


def policy_schema(*, include_deprecated: bool = False) -> dict[str, Any]:
    """Describe canonical policy keys for generation and editor completion."""
    schema = PolicyDocument.model_json_schema()
    for model in [schema, *schema.get("$defs", {}).values()]:
        fields = model.get("properties", {})
        for old in sorted(fields.keys() & ROUTE_FIELDS.keys()):
            new = ROUTE_FIELDS[old]
            field = fields.pop(old)
            fields[new] = {**field, "title": new.replace("_", " ").capitalize()}
            if include_deprecated:
                fields[old] = {**field, "deprecated": True}
    return schema


# Export/Import result schemas


class PolicyValidationError(BaseModel):
    """Validation error details."""

    error_code: str = "policy_invalid"
    path: str = Field(..., description="JSON path to the error location")
    message: str = Field(..., description="Error message")
    value: Optional[Any] = Field(None, description="The invalid value")


class PolicyValidationResult(BaseModel):
    """Result of policy validation."""

    is_valid: bool = Field(..., description="Whether the policy is valid")
    errors: List[PolicyValidationError] = Field(
        default_factory=list, description="List of validation errors"
    )
    warnings: List[str] = Field(default_factory=list, description="Non-fatal warnings")


class PolicyDiffItem(BaseModel):
    """Single diff item between policies."""

    path: str = Field(..., description="JSON path to the changed item")
    operation: Literal["add", "remove", "modify"] = Field(
        ..., description="Type of change"
    )
    old_value: Optional[Any] = Field(None, description="Previous value")
    new_value: Optional[Any] = Field(None, description="New value")

    @field_serializer("old_value", "new_value")
    def _response_aliases(self, value: Any, info: SerializationInfo) -> Optional[Any]:
        """Expose both spellings without changing internal diff comparisons."""
        if info.by_alias and isinstance(value, dict):
            return policy_output(value)
        return value


class PolicyDiffResult(BaseModel):
    """Result of comparing two policies."""

    warnings: List[str] = Field(default_factory=list)

    has_changes: bool = Field(..., description="Whether there are any changes")
    changes: List[PolicyDiffItem] = Field(
        default_factory=list, description="List of changes"
    )
    summary: str = Field(..., description="Human-readable summary of changes")


class PolicyImportResult(BaseModel):
    """Result of importing a policy."""

    success: bool = Field(..., description="Whether import was successful")
    policy_name: str = Field(..., description="Name of the imported policy")
    mcp_servers_created: int = Field(0, description="Number of MCP servers created")
    mcp_servers_updated: int = Field(0, description="Number of MCP servers updated")
    policies_created: int = Field(0, description="Number of approval routes created")
    policies_updated: int = Field(0, description="Number of approval routes updated")
    tools_created: int = Field(0, description="Number of tool configs created")
    tools_removed: int = Field(0, description="Number of tool configurations pruned")
    tools_updated: int = Field(0, description="Number of tool configs updated")
    tools_skipped: int = Field(
        0,
        description=(
            "Number of tools skipped due to missing server references "
            "(when skip_missing_servers=true)"
        ),
    )
    model_io_rules_applied: int = Field(
        0, description="Number of model I/O content rules applied"
    )
    sensitive_data_applied: bool = Field(
        False, description="Whether the sensitive_data block was applied"
    )
    policy_version: Optional[int] = Field(
        None,
        description=(
            "Version number recorded for this apply; null for a dry run or when "
            "no version could be recorded"
        ),
    )
    warnings: List[str] = Field(default_factory=list, description="Non-fatal warnings")
    errors: List[str] = Field(default_factory=list, description="Errors that occurred")
