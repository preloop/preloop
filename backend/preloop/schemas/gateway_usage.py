"""Schemas for model gateway usage summaries."""

from __future__ import annotations

import shlex
from uuid import UUID
from datetime import datetime
from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, Field, computed_field, field_validator, model_validator

from preloop.models.schemas.terminal_location import TerminalLocation
from preloop.schemas.resource_share import SharedResourceRead

from preloop.services.cache_accounting import compute_cache_hit_ratio
from preloop.utils.agent_kind import (
    AGENT_KIND_SHAPE_ERROR,
    is_valid_agent_kind,
    normalize_agent_kind,
)

UsageBreakdown = Literal["models", "flows", "sessions", "tools", "days", "imported"]
#: ``agents`` is opt-in: an omitted selection keeps the historical sections.
GatewayUsageBreakdown = Literal[
    "models", "flows", "sessions", "tools", "tool_invocations", "days", "agents"
]


def _agree_direction_pair(
    wire: int, product: int, wire_name: str, product_name: str
) -> tuple[int, int]:
    """Return one agreed count for a wire name and its product alias.

    Zero means the caller did not supply that name (the field default). A
    caller that supplies both names must give the same non-zero count.

    Args:
        wire: Provider-facing count (prompt/completion).
        product: Product-facing count (input/output).
        wire_name: Field name used in a mismatch error.
        product_name: Field name used in a mismatch error.

    Returns:
        Both sides filled from whichever the caller set, always equal.

    Raises:
        ValueError: If both sides are non-zero and they differ.
    """
    if wire and product and wire != product:
        raise ValueError(
            f"{wire_name} ({wire}) and {product_name} ({product}) must agree"
        )
    if wire and not product:
        return wire, wire
    if product and not wire:
        return product, product
    return wire, product


class GatewayTokenUsage(BaseModel):
    """Token usage totals, split by direction and by cache participation.

    ``input_tokens`` / ``output_tokens`` are the product-facing names for the
    provider wire names ``prompt_tokens`` / ``completion_tokens``; both pairs
    are always populated and always agree, because the flow-execution endpoint
    already spoke the input/output names and clients should not have to know
    which endpoint they are reading. Callers construct with either pair. A
    payload that sets both names of a pair to different non-zero values is
    rejected rather than left disagreeing.

    The cache fields describe the input side only. ``cache_read_tokens`` is
    input served from a prompt cache, ``cache_write_tokens`` is input written
    into one, and ``uncached_input_tokens`` is the remainder the provider had
    to read afresh (see ``uncached_input_tokens`` in
    ``preloop.services.cache_accounting``), counted over the requests whose
    provider actually reported a cache split. ``cache_hit_ratio`` is ``None``
    when no request in the aggregate reported one: unknown, never "0% hit".
    """

    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    #: Aliases of prompt/completion kept in sync by the validator below.
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    uncached_input_tokens: int = 0
    cache_hit_ratio: Optional[float] = None

    @model_validator(mode="after")
    def _mirror_direction_names(self) -> "GatewayTokenUsage":
        """Keep the wire names and the product names in agreement.

        Whichever pair the caller supplied is copied onto the other, so an
        aggregate built from ``prompt_tokens`` answers ``input_tokens`` too.
        Both names of a pair already set must match; a mismatch is an error
        rather than a silent disagreement. The hit ratio is derived once from
        the shared helper.
        """
        self.prompt_tokens, self.input_tokens = _agree_direction_pair(
            self.prompt_tokens,
            self.input_tokens,
            "prompt_tokens",
            "input_tokens",
        )
        self.completion_tokens, self.output_tokens = _agree_direction_pair(
            self.completion_tokens,
            self.output_tokens,
            "completion_tokens",
            "output_tokens",
        )
        if self.cache_hit_ratio is None:
            self.cache_hit_ratio = compute_cache_hit_ratio(
                cached_tokens=self.cache_read_tokens,
                uncached_tokens=self.uncached_input_tokens,
            )
        return self

    @classmethod
    def from_row(cls, row: Optional[Any]) -> "GatewayTokenUsage":
        """Build totals from an aggregate row mapping, tolerating old shapes.

        Args:
            row: A mapping produced by one of the ``crud_api_usage``
                aggregates, or ``None`` for "no traffic".

        Returns:
            The token totals; missing cache keys mean the aggregate does not
            report a cache split, which surfaces as ``cache_hit_ratio=None``.
        """
        row = row or {}
        return cls(
            prompt_tokens=int(row.get("prompt_tokens") or 0),
            completion_tokens=int(row.get("completion_tokens") or 0),
            total_tokens=int(row.get("total_tokens") or 0),
            cache_read_tokens=int(row.get("cache_read_tokens") or 0),
            cache_write_tokens=int(row.get("cache_write_tokens") or 0),
            uncached_input_tokens=int(row.get("uncached_input_tokens") or 0),
        )


class GatewayBudgetSummary(BaseModel):
    """Budget snapshot for gateway usage."""

    monthly_limit_usd: Optional[float] = None
    soft_limit_usd: Optional[float] = None
    current_spend_usd: float = 0.0
    soft_limit_exceeded: bool = False
    hard_limit_exceeded: bool = False


class GatewayUsageByDay(BaseModel):
    """Daily usage aggregate."""

    date: str
    request_count: int = 0
    estimated_cost: float = 0.0
    total_tokens: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0


class ManagedAgentUsageByModel(BaseModel):
    """One agent's model usage with a nullable priced subtotal."""

    ai_model_id: Optional[str] = None
    model_alias: Optional[str] = None
    provider_name: Optional[str] = None
    request_count: int = 0
    token_usage: GatewayTokenUsage
    estimated_cost: float | None = Field(
        None, description="Priced subtotal. Null when no request supplied a price."
    )
    unpriced_request_count: int = Field(
        default=0,
        description=(
            "Requests that consumed tokens and carried no price at all, so "
            "their cost is missing from every total."
        ),
    )
    zero_priced_request_count: int = Field(
        default=0,
        description=(
            "Requests that consumed tokens and recorded zero cost, excluding "
            "subscription-covered requests and client cancellations (HTTP 499)."
        ),
    )
    subscription_request_count: Optional[int] = Field(
        default=None,
        description=(
            "Requests covered by a subscription. Null when this reader did "
            "not check price coverage, so the other counts are not a claim."
        ),
    )
    failed_request_count: int = Field(
        default=0,
        description="Requests the gateway answered with a 4xx or 5xx status.",
    )
    last_request_at: Optional[datetime] = None


class GatewayUsageByModel(ManagedAgentUsageByModel):
    """Usage aggregate grouped by model."""

    estimated_cost: float = 0.0


class AccountUsageByModel(GatewayUsageByModel):
    """Account usage of one model, with the item that asks if it is free."""

    zero_price_item_id: Optional[str] = Field(
        default=None,
        description=(
            "Attention item that stores whether this model is really free. "
            "Null when no request was recorded at $0."
        ),
    )
    zero_priced_last_at: Optional[datetime] = Field(
        default=None, description="Newest request recorded at $0."
    )


class GatewayToolUsageByAgent(BaseModel):
    """Tool activity attributed to one runtime principal (managed agent)."""

    runtime_principal_type: Optional[str] = None
    runtime_principal_id: Optional[str] = None
    runtime_principal_name: Optional[str] = None
    agent_id: Optional[str] = None
    invocation_count: int = 0
    estimated_schema_cost: float = 0.0


class GatewayUsageByTool(BaseModel):
    """Tool usage aggregate combining invocation counts and schema-injection cost."""

    tool_name: str
    server_name: Optional[str] = None
    invocation_count: int = 0
    successful_invocations: int = 0
    failed_invocations: int = 0
    schema_injections: int = 0
    schema_tokens_total: int = 0
    estimated_schema_cost: float = 0.0
    avg_cost_per_invocation: float = 0.0
    last_activity_at: Optional[datetime] = None
    usage_by_agent: List["GatewayToolUsageByAgent"] = Field(default_factory=list)


class ManagedAgentModelBindingSummary(BaseModel):
    """One configured AI model binding for a managed agent."""

    id: str
    ai_model_id: Optional[str] = None
    binding_type: str
    config_key: str
    gateway_alias: str
    is_primary: bool = False
    status: str
    provider_name: Optional[str] = None
    model_identifier: Optional[str] = None
    ai_model_name: Optional[str] = None
    first_seen_at: Optional[datetime] = None
    last_seen_at: Optional[datetime] = None


class ManagedAgentModelBindingSyncItem(BaseModel):
    """Upsert payload for one managed-agent model binding."""

    ai_model_id: str
    binding_type: str = "configured"
    config_key: str
    gateway_alias: str
    is_primary: bool = False
    status: str = "gateway_ready"


class ManagedAgentModelBindingSyncRequest(BaseModel):
    """Replace request for one managed agent's configured model bindings."""

    bindings: List[ManagedAgentModelBindingSyncItem] = Field(default_factory=list)


class GatewayUsageByFlow(BaseModel):
    """Usage aggregate grouped by flow."""

    flow_id: Optional[str] = None
    flow_name: Optional[str] = None
    request_count: int = 0
    token_usage: GatewayTokenUsage
    estimated_cost: float = 0.0


class GatewayUsageByExecution(BaseModel):
    """Usage aggregate grouped by flow execution."""

    flow_execution_id: Optional[str] = None
    request_count: int = 0
    token_usage: GatewayTokenUsage
    estimated_cost: float = 0.0
    last_request_at: Optional[datetime] = None


class GatewayUsageBySession(BaseModel):
    """Recent usage aggregate grouped by execution-backed session slices."""

    ai_model_id: Optional[str] = None
    runtime_session_id: Optional[str] = None
    session_source_type: Optional[str] = None
    session_source_id: Optional[str] = None
    title: Optional[str] = None
    session_summary: Optional[str] = None
    session_summary_updated_at: Optional[datetime] = None
    runtime_principal_type: Optional[str] = None
    runtime_principal_id: Optional[str] = None
    runtime_principal_name: Optional[str] = None
    agent_id: Optional[str] = None
    agent_name: Optional[str] = None
    flow_execution_id: Optional[str] = None
    flow_id: Optional[str] = None
    flow_name: Optional[str] = None
    session_reference: Optional[str] = None
    model_alias: Optional[str] = None
    provider_name: Optional[str] = None
    request_count: int = 0
    token_usage: GatewayTokenUsage
    estimated_cost: float = 0.0
    last_request_at: Optional[datetime] = None
    #: Email of the Claude seat whose own subscription funded this session,
    #: when it was routed through a connected Claude organization.
    claude_seat_email: Optional[str] = None


class RuntimeSessionInteraction(BaseModel):
    """Session interaction with a nullable price."""

    api_usage_id: str
    ai_model_id: Optional[str] = None
    timestamp: datetime
    status_code: int
    outcome: str
    error_class: Optional[str] = None
    endpoint: str
    method: str
    provider_name: Optional[str] = None
    model_alias: Optional[str] = None
    flow_id: Optional[str] = None
    flow_name: Optional[str] = None
    flow_execution_id: Optional[str] = None
    runtime_session_id: Optional[str] = None
    session_source_type: Optional[str] = None
    session_source_id: Optional[str] = None
    session_reference: Optional[str] = None
    runtime_principal_type: Optional[str] = None
    runtime_principal_id: Optional[str] = None
    runtime_principal_name: Optional[str] = None
    auth_subject_type: Optional[str] = None
    api_key_id: Optional[str] = None
    api_key_name: Optional[str] = None
    estimated_cost: float | None = None
    token_usage: GatewayTokenUsage
    #: ``upstream`` when the provider reported a cache split for this request,
    #: ``absent`` when it did not. With ``absent`` the zero cache counts mean
    #: "unknown" (``token_usage.cache_hit_ratio`` is null), not "no cache hit".
    cache_detail_source: Optional[Literal["upstream", "absent"]] = None
    #: Codex upstream transport (#1454): ``http`` or ``ws``; null for
    #: non-Codex rows.
    transport: Optional[str] = None
    #: On ``ws``: ``incremental`` frame or ``full`` resend.
    ws_mode: Optional[str] = None
    #: Which switch decided the Codex transport: the model's
    #: ``meta_data.codex_upstream_websocket``, the account's, or the global
    #: ``CODEX_UPSTREAM_WEBSOCKET`` setting.
    ws_override_source: Optional[Literal["model", "account", "global"]] = None
    #: Where the cost came from (``cost_source``): override, model_config,
    #: provider, catalog, subscription, reconciled, imported or unpriced.
    rate_source: Optional[str] = None
    #: True when the request used tokens and no rate priced it.
    unpriced: bool = False
    excerpt: str
    meta_data: dict = Field(default_factory=dict)


class GatewayUsageSearchResultItem(RuntimeSessionInteraction):
    """One account-scoped gateway interaction search hit."""

    estimated_cost: float = 0.0


class _InteractionPage(BaseModel):
    """Shared interaction search pagination."""

    period_start: Optional[datetime] = None
    period_end: Optional[datetime] = None
    query: Optional[str] = None
    total: Optional[int] = Field(
        default=0,
        description="Matching interactions; null when include_total=false.",
    )
    has_more: bool = Field(
        default=False, description="Whether a later page has more rows."
    )
    limit: int = 20
    offset: int = 0


class AccountGatewayUsageSearchResponse(_InteractionPage):
    """Account-scoped gateway interaction search results."""

    items: List[GatewayUsageSearchResultItem] = Field(default_factory=list)


class RuntimeSessionInteractions(_InteractionPage):
    """Session interactions, retaining permitted content without cost access."""

    items: list[RuntimeSessionInteraction] = Field(default_factory=list)
    cost_withheld: bool = False


class RuntimeSessionSummary(BaseModel):
    """Aggregated runtime session summary for explorer views."""

    id: str
    session_source_type: str
    session_source_id: str
    terminal_location: Optional[TerminalLocation] = None
    session_reference: Optional[str] = None
    #: The session that spawned this one, when the harness reported it.
    #: ``None`` means the lineage is unknown, which is the normal case: most
    #: harnesses do not distinguish a subagent's traffic from their own.
    alias: Optional[str] = None
    parent_session_id: Optional[str] = None
    supervision_state: Optional[str] = None
    subagent_role: Optional[str] = None
    runtime_principal_type: Optional[str] = None
    runtime_principal_id: Optional[str] = None
    runtime_principal_name: Optional[str] = None
    title: Optional[str] = None
    first_prompt: Optional[str] = None
    summary: Optional[str] = None
    summary_updated_at: Optional[datetime] = None
    #: Why the latest summary attempt produced no text, for example
    #: ``output_budget_exhausted`` or ``no_default_model``. It describes the
    #: latest attempt only: a failure after an earlier success keeps that
    #: summary, so both fields can be set. The next successful attempt clears
    #: it; ``None`` also means no attempt has failed yet.
    summary_failure_reason: Optional[str] = None
    started_at: datetime
    last_activity_at: Optional[datetime] = None
    ended_at: Optional[datetime] = None
    agent_id: Optional[str] = None
    agent_name: Optional[str] = None
    agent_href: Optional[str] = None
    flow_href: Optional[str] = None
    flow_id: Optional[str] = None
    flow_name: Optional[str] = None
    flow_execution_id: Optional[str] = None
    latest_model_alias: Optional[str] = None
    latest_provider_name: Optional[str] = None
    is_active_now: bool = False
    activity_status: str = "idle"
    turn_state: Optional[str] = None
    turn_started_at: Optional[datetime] = None
    turn_ended_at: Optional[datetime] = None
    turn_interrupted: Optional[bool] = None
    total_requests: Optional[int] = 0
    usage_source: str = "gateway"
    cost_is_known: bool = True
    successful_requests: int = 0
    failed_requests: int = 0
    token_usage: GatewayTokenUsage
    estimated_cost: float | None = Field(
        None,
        description="Null for unavailable or withheld spend. Zero is a known amount.",
    )
    cost_withheld: bool = Field(
        False, description="The reader may not see spend or potential savings in USD."
    )
    last_request_at: Optional[datetime] = None
    optimization_waste_score: Optional[int] = None
    optimization_potential_savings_tokens: Optional[int] = None
    optimization_potential_savings_usd: Optional[float] = None
    # Notes on this session, carried on the list row so the console can show
    # "noted by" without a second request per row. Zero and no author is the
    # ordinary case: most sessions were never steered.
    note_count: int = 0
    latest_note_author_display: Optional[str] = None
    #: ``agent`` when another agent wrote it, otherwise the human credential
    #: (``session``, ``jwt``, ``api_key``).
    latest_note_author_auth_method: Optional[str] = None
    latest_note_at: Optional[datetime] = None
    legal_hold: bool = Field(
        False,
        description=(
            "True while a legal hold freezes this session: the retention "
            "purge leaves it and its activity alone until the hold is released"
        ),
    )
    # Fields a terminal list needs to pick the session to steer or attach to
    # (#1148). All are filled for the current page in batched lookups and
    # stay at their defaults when a lookup is unavailable.
    managed_agent_id: Optional[str] = Field(
        None, description="Managed agent whose runtime principal owns this session"
    )
    managed_agent_name: Optional[str] = Field(
        None, description="Display name of that managed agent"
    )
    agent_kind: Optional[str] = Field(
        None,
        description=(
            "Agent kind of that managed agent (claude_code, codex, hermes, ...), "
            "or null when the session has no managed agent"
        ),
    )
    start_directory: Optional[str] = None

    def with_cost_visibility(self, *, can_view_cost: bool) -> RuntimeSessionSummary:
        """Project the final session row without modifying the source.

        Args:
            can_view_cost: Effective permission for this session's spend.

        Returns:
            The summary with unknown and restricted prices distinguished.
        """
        withheld = self.cost_withheld or not can_view_cost
        known = not withheld and self.cost_is_known and self.estimated_cost is not None
        return self.model_copy(
            update={
                "estimated_cost": self.estimated_cost if known else None,
                "cost_is_known": known,
                "cost_withheld": withheld,
                "optimization_potential_savings_usd": (
                    None if withheld else self.optimization_potential_savings_usd
                ),
            }
        )

    @computed_field
    @property
    def harness_session_id(self) -> Optional[str]:
        """Native identity suitable for the harness's resume command."""
        from preloop.services.agent_session_headers import harness_resume_id

        if self.session_reference == "Agent Control new session":
            return None
        return harness_resume_id(
            self.session_source_type,
            self.session_source_id,
            self.runtime_principal_id,
        )

    @computed_field
    @property
    def resume_command(self) -> Optional[str]:
        """Shell-quoted command that reopens the conversation's project."""
        if not self.start_directory or not self.harness_session_id:
            return None
        harness = (
            "claude --resume"
            if self.session_source_type == "claude_code"
            else "codex resume"
        )
        return f"cd {shlex.quote(self.start_directory)} && {harness} {shlex.quote(self.harness_session_id)}"

    cwd: Optional[str] = Field(
        None,
        description=(
            "Working directory the agent's hook last reported for this session; "
            "an observation used for labelling, not a trusted path"
        ),
    )
    tool_call_count: int = Field(
        0,
        description=(
            "Largest observed tool-call count from session activity, usage-hook "
            "reports, or parsed events in linked flow executions"
        ),
    )
    pending_approval_count: int = Field(
        0, description="Approval requests for this session still awaiting a decision"
    )
    artifact_counts: Dict[str, int] = Field(
        default_factory=dict,
        description=(
            "Available artifacts on this session by kind (screenshot, "
            "transcript, ...); evicted and expired artifacts are not counted"
        ),
    )


class AccountRuntimeSessionListResponse(BaseModel):
    """Account-scoped runtime session explorer list response."""

    cost_withheld: bool = False

    period_start: datetime
    period_end: datetime
    query: Optional[str] = None
    session_source_type: Optional[str] = None
    status: str = "all"
    total: Optional[int] = Field(
        default=None,
        description=(
            "Matching sessions. Null when another page exists and the exact "
            "count was not computed."
        ),
    )
    has_more: bool = Field(
        default=False,
        description="Whether a later page has more sessions.",
    )
    limit: int = 20
    offset: int = 0
    items: List[RuntimeSessionSummary] = Field(default_factory=list)
    related_sessions: List[RuntimeSessionSummary] = Field(default_factory=list)
    related_truncated: bool = False
    matching_snippets: dict[str, str] = Field(default_factory=dict)
    matching_turns: dict[str, str] = Field(default_factory=dict)
    content_search: dict | None = None
    search_warning: str | None = None
    next_offset: int | None = None


class RuntimeSessionSubscriptionUsage(BaseModel):
    """Session subscription counters and the estimate when available."""

    request_count: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    api_equivalent_cost: float | None = Field(
        None,
        description=(
            "Estimate: sum of the API-equivalent cost over covered rows. "
            "Not a billed amount."
        ),
    )
    api_equivalent_cost_is_estimate: Literal[True] = True
    covered_requests: int = Field(
        0, description="Subscription requests that carry an API-equivalent estimate."
    )
    coverage: Optional[float] = Field(
        None,
        ge=0.0,
        le=1.0,
        description=(
            "Fraction of subscription requests with an API-equivalent "
            "estimate; null when there are none."
        ),
    )
    billed: None = Field(
        None, description="Billed subscription dollars: not tracked, always null."
    )
    billed_available: Literal[False] = False


class SubscriptionUsageSummary(RuntimeSessionSubscriptionUsage):
    """Subscription-covered gateway workload, kept apart from marginal spend.

    Subscription rows record $0 marginal API spend. ``api_equivalent_cost``
    is an ESTIMATE of what the same calls would cost at pay-per-use API
    prices; it is not a bill. Billed subscription dollars and provider
    credits are not tracked, so ``billed`` is always null and
    ``billed_available`` false until an authoritative reconciliation source
    exists. They are never derived from token totals (#1401).
    """

    api_equivalent_cost: float = Field(
        0.0,
        description=(
            "Estimate: sum of the API-equivalent cost over covered rows. "
            "Not a billed amount."
        ),
    )


class ManagedAgentSummary(BaseModel):
    """Read-only summary for one enrolled external agent."""

    tool_set_name: str | None = None
    id: str
    runtime_session_id: Optional[str] = None
    owner_user_id: Optional[str] = None
    others_may_start_sessions: Literal["ask_me", "allow", "deny"] = "ask_me"
    owner_username: Optional[str] = None
    owner_display_name: str | None = Field(
        None,
        description=(
            "Name to show for the owner. People can edit it: match on "
            "owner_user_id or owner_username instead."
        ),
    )
    owner_email: Optional[str] = None
    owner_claimed: bool = Field(
        False,
        description=(
            "The owner comes from a Claude seat that claimed their email and "
            "is not verified yet."
        ),
    )
    agent_kind: Optional[str] = None
    display_name: str
    session_source_type: str
    session_source_id: str
    session_reference: Optional[str] = None
    enrollment_hostname: Optional[str] = None
    name_is_default: Optional[bool] = None
    identity_derivation: Optional[str] = None
    enrolled_via: str
    managed_mcp_servers: List[str] = Field(default_factory=list)
    lifecycle_state: str = "active"
    lifecycle_reason: Optional[str] = None
    lifecycle_updated_at: Optional[datetime] = None
    is_active_now: bool = False
    activity_status: str = "idle"
    turn_state: Optional[str] = None
    turn_started_at: Optional[datetime] = None
    turn_ended_at: Optional[datetime] = None
    turn_interrupted: Optional[bool] = None
    last_seen_at: datetime
    started_at: Optional[datetime] = None
    last_activity_at: Optional[datetime] = None
    ended_at: Optional[datetime] = None
    usage_computed: bool = Field(
        True,
        description="False for lightweight identity reads; usage totals are unavailable.",
    )
    total_requests: int = 0
    successful_requests: int = 0
    failed_requests: int = 0
    #: Tokens before cost: the agents list leads with volume and prices it
    #: second, so the registry row carries the same split as every other
    #: aggregate instead of cost alone.
    token_usage: GatewayTokenUsage = Field(default_factory=GatewayTokenUsage)
    estimated_cost: Optional[float] = Field(
        None,
        description=(
            "Spend of the priced requests. Null when cost_withheld (the reader "
            "may not see cost), when usage was not read, or when every request "
            "with tokens is unpriced: unknown, not zero. 0 is a real zero."
        ),
    )
    cost_unpriced_requests: Optional[int] = Field(
        None,
        description=(
            "Requests with tokens and no resolved price. With a non-null "
            "estimated_cost above 0 the figure is partial: it leaves these out. "
            "Null when coverage was not counted or cost is withheld."
        ),
    )
    cost_withheld: bool = Field(
        False,
        description=(
            "The reader lacks view_cost for this agent, so estimated_cost and "
            "subscription_usage are withheld. Requests and tokens still show."
        ),
    )
    subscription_usage: Optional[SubscriptionUsageSummary] = Field(
        None,
        description=(
            "Subscription-routed requests: $0 spend, with an API-equivalent "
            "estimate and its coverage. Null when pricing was not computed or there are no subscription requests. See subscription_usage_computed for list responses."
        ),
    )
    subscription_usage_computed: bool = Field(
        False,
        description="Whether subscription usage was computed. List responses require complete stored totals.",
    )
    configured_model_alias: Optional[str] = None
    configured_model_id: Optional[str] = None
    configured_models: List[ManagedAgentModelBindingSummary] = Field(
        default_factory=list
    )
    latest_model_alias: Optional[str] = None
    latest_provider_name: Optional[str] = None
    last_request_at: Optional[datetime] = None
    mcp_proxy_configured: bool = False
    model_gateway_configured: bool = False
    #: The operator turned model routing off at onboarding: the agent keeps
    #: calling its provider with its own login or key (a choice, not a gap).
    model_routing_disabled: bool = False
    onboarding_state: str = "incomplete"
    live_validation_supported: bool = False
    live_validation_passed: Optional[bool] = None
    live_validation_status: str = "unsupported"
    last_validated_at: Optional[datetime] = None
    tags: dict[str, str] = Field(default_factory=dict)
    control_feature_name: str = "Agent Control"
    control_capabilities: List[str] = Field(default_factory=list)
    #: Why the agent cannot take a prompt now; None when online.
    control_offline_reason: Optional[str] = None
    #: Models and modes the plugin reported as selectable (``{id, label}``).
    control_models: List[dict[str, str]] = Field(default_factory=list)
    control_modes: List[dict[str, str]] = Field(default_factory=list)
    control_current_model: Optional[str] = None
    control_current_mode: Optional[str] = None
    control_state: str = "unsupported"
    control_enabled: bool = False
    control_online: bool = False
    supports_new_session: bool = False
    supports_existing_session: bool = False
    supports_voice: bool = False
    supports_interrupt: bool = False
    #: Loopback desktop the runtime plugin advertised. ``none`` when the key
    #: is missing or not a known desktop kind.
    desktop: Literal["vnc", "rdp", "none"] = "none"
    desktop_display: Optional[str] = None
    control_session_mode: str = "offline"
    #: Last Agent Control heartbeat this agent's plugin sent. Exposed so an
    #: operator (and staging debugging) can tell "no plugin" from "the plugin
    #: stopped beating", which the online flag alone cannot say.
    control_last_heartbeat_at: Optional[datetime] = None
    supported_input_modes: List[str] = Field(default_factory=list)
    supported_output_modes: List[str] = Field(default_factory=list)
    #: Whether an operator note can reach this agent (gateway or a harness
    #: hook). False for an MCP-only agent, which has no way to read one.
    supports_operator_notes: bool = True

    @field_validator("control_session_mode", mode="before")
    @classmethod
    def _offline_if_unset(cls, value: object) -> object:
        if value is None or value == "":
            return "offline"
        return value


class GatewayUsageByAgent(BaseModel):
    """One managed agent's gateway usage in a window.

    A row counts for an agent when its runtime principal is the agent's base
    source id, or when it ran in a session the agent owns (the bound session,
    or a per-run ``<base>:<run>`` / ``<base>-<run>`` session).
    """

    agent_id: str
    session_count: int = 0
    request_count: int = 0
    successful_requests: int = 0
    failed_requests: int = 0
    token_usage: GatewayTokenUsage
    estimated_cost: float = 0.0
    last_request_at: Optional[datetime] = None
    deferred_subscription_requests: Optional[int] = Field(
        default=None,
        exclude_if=lambda value: value is None,
        description="Only when defer_agent_estimates=true. Subscription request count in place of subscription_usage.",
    )
    subscription_usage: Optional[SubscriptionUsageSummary] = Field(
        None,
        description=(
            "Subscription-routed requests in the period: $0 spend, with an "
            "API-equivalent estimate and its coverage. Null without any."
        ),
    )


class ManagedAgentUsageAggregate(BaseModel):
    """Historical usage aggregate across all sessions for one managed agent."""

    session_count: int = 0
    total_requests: int = 0
    successful_requests: int = 0
    failed_requests: int = 0
    token_usage: GatewayTokenUsage
    estimated_cost: float | None = Field(
        None, description="Priced subtotal. Null when no price could be established."
    )
    unpriced_requests: int | None = Field(
        None,
        description="Requests with tokens omitted from the price. Null when coverage is unchecked.",
    )
    latest_model_alias: Optional[str] = None
    latest_provider_name: Optional[str] = None
    last_request_at: Optional[datetime] = None
    subscription_usage: Optional[SubscriptionUsageSummary] = None


class ManagedAgentServerActivitySummary(BaseModel):
    """Historical tool activity grouped by MCP server for one managed agent."""

    server_name: Optional[str] = None
    call_count: int = 0
    successful_calls: int = 0
    failed_calls: int = 0
    last_activity_at: Optional[datetime] = None


class ManagedAgentToolActivitySummary(BaseModel):
    """Historical tool activity grouped by MCP server and tool name."""

    server_name: Optional[str] = None
    tool_name: Optional[str] = None
    call_count: int = 0
    successful_calls: int = 0
    failed_calls: int = 0
    last_activity_at: Optional[datetime] = None


class ManagedAgentCredentialSummary(BaseModel):
    """Durable credential metadata for one managed agent."""

    id: str
    api_key_id: str
    tool_set_id: UUID | None = None
    tool_set_name: str | None = None
    created_by_user_id: Optional[str] = None
    name: str
    description: Optional[str] = None
    credential_type: str
    status: str
    scopes: List[str] = Field(default_factory=list)
    key_prefix: Optional[str] = None
    created_at: datetime
    updated_at: datetime
    last_issued_at: datetime
    last_used_at: Optional[datetime] = None
    expires_at: Optional[datetime] = None
    revoked_at: Optional[datetime] = None
    revoked_reason: Optional[str] = None


class ManagedAgentCredentialFirstUse(BaseModel):
    """Completed calls since issuance, scoped to one current setup credential."""

    agent_id: UUID
    owner_user_id: UUID
    credential_id: UUID
    api_key_id: UUID
    last_issued_at: datetime
    model_succeeded: bool
    mcp_succeeded: bool


class ManagedAgentRegisterRequest(BaseModel):
    """Request to register a custom managed agent the CLI cannot discover.

    Used when an operator wants to onboard an agent (for example a customer's
    LangGraph agent) that has never connected through a runtime session, so a
    gateway credential can subsequently be minted for it.
    """

    display_name: str = Field(..., min_length=1, max_length=255)
    description: Optional[str] = None
    owner_user_id: UUID | None = None
    tool_set_id: UUID | None = None
    agent_kind: Optional[str] = Field(
        default=None,
        min_length=1,
        max_length=64,
        description=(
            "Product kind for the agent, for example 'cursor' or 'windsurf'. "
            "Defaults to 'custom' when omitted. This records what the agent "
            "is; it does not change how it connects."
        ),
    )

    @field_validator("agent_kind")
    @classmethod
    def _normalize_agent_kind(cls, value: Optional[str]) -> Optional[str]:
        """Lowercase and underscore the kind so lookups stay case-insensitive."""
        if value is None:
            return None
        normalized = normalize_agent_kind(value)
        if not normalized:
            raise ValueError("agent_kind must not be blank")
        if not is_valid_agent_kind(normalized):
            raise ValueError(AGENT_KIND_SHAPE_ERROR)
        return normalized


class ManagedAgentCredentialCreateRequest(BaseModel):
    """Request to create a durable credential for one managed agent."""

    name: str = Field(..., min_length=1, max_length=100)
    description: Optional[str] = None
    expires_in_days: Optional[int] = Field(default=365, ge=1, le=3650)
    scopes: List[str] = Field(default_factory=lambda: ["mcp:read", "mcp:write"])


class ManagedAgentCredentialCreateResponse(BaseModel):
    """One-time response payload for a newly created agent credential."""

    credential: ManagedAgentCredentialSummary
    token: str


class ManagedAgentEnrollmentSummary(BaseModel):
    """Durable enrollment state for one managed agent."""

    id: str
    created_by_user_id: Optional[str] = None
    enrollment_type: str
    adapter_key: Optional[str] = None
    status: str
    target_config_path: Optional[str] = None
    discovered_config: dict = Field(default_factory=dict)
    managed_config: dict = Field(default_factory=dict)
    backup_metadata: dict = Field(default_factory=dict)
    validation_result: dict = Field(default_factory=dict)
    restore_available: bool = False
    last_applied_at: Optional[datetime] = None
    last_validated_at: Optional[datetime] = None
    last_restored_at: Optional[datetime] = None
    created_at: datetime
    updated_at: datetime
    # Set only while the enrollment waits in ``pending_local_config``:
    # ``created_at`` plus PRELOOP_PENDING_ENROLLMENT_TTL_HOURS.
    expires_at: Optional[datetime] = None


class OnboardingCreatedResources(BaseModel):
    """What one onboarding run created, as opposed to reused.

    Recorded under ``backup_metadata.created_resources`` of a pending
    enrollment and sent to the rollback endpoint, so a cancelled, failed or
    expired onboarding removes only its own resources.
    """

    agent_created: bool = False
    # The onboarding reactivated a decommissioned agent instead of creating it.
    agent_revived: bool = False
    credential_ids: List[str] = Field(default_factory=list, max_length=200)
    ai_model_ids: List[str] = Field(default_factory=list, max_length=200)
    # Accepted and ignored: the account's MCP servers are never removed.
    mcp_server_ids: List[str] = Field(default_factory=list, max_length=200)


class OnboardingCleanupRemoved(BaseModel):
    """Counts of what an onboarding cleanup removed."""

    credentials: int = 0
    ai_models: int = 0
    retained_subscription_models: List[str] = Field(
        default_factory=list,
        exclude_if=lambda ids: not ids,
        description="Models retained with their agent for subscription hand-back.",
    )
    agent: Literal["deleted", "decommissioned", "kept"] = "kept"


class ManagedAgentOnboardingRollbackRequest(BaseModel):
    """Request to undo a failed or cancelled onboarding."""

    created_resources: OnboardingCreatedResources = Field(
        default_factory=OnboardingCreatedResources
    )
    reason: Optional[str] = Field(default=None, max_length=500)


class ManagedAgentOnboardingRollbackResponse(BaseModel):
    """Result of an onboarding rollback."""

    removed: OnboardingCleanupRemoved


class ManagedAgentEnrollmentCancelRequest(BaseModel):
    """Optional body of a pending-enrollment cancel."""

    reason: Optional[str] = Field(default=None, max_length=500)


class ManagedAgentEnrollmentCancelResponse(BaseModel):
    """A cancelled pending enrollment and what its cleanup removed."""

    enrollment: ManagedAgentEnrollmentSummary
    removed: OnboardingCleanupRemoved


class ManagedAgentManualSetupPending(BaseModel):
    """The pending enrollment a manual setup guide belongs to."""

    enrollment_id: str
    status: str
    created_at: datetime
    expires_at: Optional[datetime] = None


class ManagedAgentManualSetupResponse(BaseModel):
    """Config changes a user applies by hand to route an agent via Preloop.

    ``instructions`` has the ``manual_apply`` shape: ``files`` (each with
    ``path``, ``format``, ``exists``, ``merge``, ``remove``, ``host_source``),
    ``env``, ``settings_flag`` and ``limitations``. Every secret is the
    literal placeholder ``<AGENT_KEY>``.
    """

    agent_id: str
    agent_kind: Optional[str] = None
    display_name: str
    pending: Optional[ManagedAgentManualSetupPending] = None
    instructions: Optional[dict] = None
    resume_command: str


class ManagedAgentDeviceLinkFields(BaseModel):
    """Optional device link sent with any enrollment write.

    The CLI sends the same salted hashes it would report with
    ``agents discover --report`` so the managed agent is attached to the
    workstation it was onboarded from, whatever the enrollment's status.
    Never a clear id or path.
    """

    workstation_fingerprint: Optional[str] = Field(
        default=None, pattern=r"^[0-9a-f]{64}$"
    )
    config_path_hash: Optional[str] = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    # Same enumerated values a discovery report carries; recorded on the
    # workstation candidate the link creates.
    os_family: Optional[Literal["darwin", "linux", "windows", "other"]] = None
    cli_version: Optional[str] = Field(
        default=None, pattern=r"^[A-Za-z0-9][A-Za-z0-9.+_\-]{0,63}$"
    )


class ManagedAgentEnrollmentCreateRequest(ManagedAgentDeviceLinkFields):
    """Request to persist an enrollment record for one managed agent."""

    enrollment_type: str = Field(..., min_length=1, max_length=64)
    adapter_key: Optional[str] = Field(default=None, max_length=64)
    status: str = Field(default="pending", min_length=1, max_length=32)
    target_config_path: Optional[str] = Field(default=None, max_length=512)
    discovered_config: dict = Field(default_factory=dict)
    managed_config: dict = Field(default_factory=dict)
    backup_metadata: dict = Field(default_factory=dict)
    validation_result: dict = Field(default_factory=dict)
    restore_available: bool = False
    last_applied_at: Optional[datetime] = None
    last_validated_at: Optional[datetime] = None
    last_restored_at: Optional[datetime] = None


class ManagedAgentEnrollmentValidateRequest(ManagedAgentDeviceLinkFields):
    """Request to update validation state for one enrollment."""

    status: str = Field(default="validated", min_length=1, max_length=32)
    validation_result: dict = Field(default_factory=dict)


class ManagedAgentEnrollmentRestoreRequest(BaseModel):
    """Request to mark one enrollment as restored."""

    status: str = Field(default="restored", min_length=1, max_length=32)
    backup_metadata: dict = Field(default_factory=dict)
    validation_result: dict = Field(default_factory=dict)


class AccountManagedAgentListResponse(BaseModel):
    """Account-scoped managed-agent registry response."""

    query: Optional[str] = None
    agent_kind: Optional[str] = None
    last_seen_after: Optional[datetime] = None
    status: str = "all"
    total: int = 0
    limit: int = 20
    offset: int = 0
    items: List[SharedResourceRead | ManagedAgentSummary] = Field(default_factory=list)


class ManagedAgentDeviceSummary(BaseModel):
    """An explicitly associated device from the optional fleet projection."""

    device_key: str
    hostname: Optional[str] = None
    os: Optional[str] = None
    runner_state: str
    last_seen_at: Optional[datetime] = None


class ManagedAgentToolSetup(BaseModel):
    """How a tools-only agent connects. Never the key, which is shown once."""

    endpoint: Optional[str] = Field(
        None,
        description=(
            "Relative address of the agent's tools. Null when the agent no "
            "longer uses the tool set it was created with."
        ),
    )
    last_used_at: Optional[datetime] = Field(
        None, description="When any key of this agent was last used."
    )
    operation_id: Optional[UUID] = Field(
        None, description="Only for the person who created the agent."
    )


class ManagedAgentPrivateServers(BaseModel):
    """Whether an agent can use its owner's private servers."""

    available: bool
    reason: Optional[str] = Field(
        None, description="Why it cannot, in one sentence. Null when it can."
    )
    can_confirm: bool = Field(
        False, description="The owner can allow it by confirming the agent as theirs."
    )


class RefusedAttempts(BaseModel):
    """Attempts with the keys of an agent since it was stopped."""

    count: int
    first_at: datetime
    last_at: datetime


class ManagedAgentDetailResponse(BaseModel):
    """Restricted sections have empty arrays and null totals."""

    agent: ManagedAgentSummary
    refused_attempts: Optional[RefusedAttempts] = Field(
        None,
        description=(
            "Attempts refused since the agent was paused or decommissioned. "
            "Null while it is active, and when nothing tried."
        ),
    )
    devices: List[ManagedAgentDeviceSummary] = Field(default_factory=list)
    aggregate: Optional[ManagedAgentUsageAggregate] = None
    usage_by_model: List[ManagedAgentUsageByModel] = Field(default_factory=list)
    activity_by_server: List[ManagedAgentServerActivitySummary] = Field(
        default_factory=list
    )
    activity_by_tool: List[ManagedAgentToolActivitySummary] = Field(
        default_factory=list
    )
    sessions: List[RuntimeSessionSummary] = Field(default_factory=list)
    sessions_withheld: bool = Field(
        False,
        description="Session and activity access denied. Clear previously loaded pages.",
        exclude_if=lambda value: not value,
    )
    tool_setup: Optional[ManagedAgentToolSetup] = Field(
        None,
        description=(
            "Only on identity reads of a tools-only agent the reader may manage."
        ),
        exclude_if=lambda value: value is None,
    )
    private_servers: Optional[ManagedAgentPrivateServers] = Field(
        None,
        description=(
            "Only on identity reads by the agent's owner, when they have a "
            "private server."
        ),
        exclude_if=lambda value: value is None,
    )
    #: Sessions across all pages (``session_limit``/``session_offset``);
    #: null when the sessions section was not requested.
    session_total: Optional[int] = None
    credentials: List[ManagedAgentCredentialSummary] = Field(default_factory=list)
    enrollments: List[ManagedAgentEnrollmentSummary] = Field(default_factory=list)


class OffboardTarget(BaseModel):
    """A visible flow or replacement target."""

    id: UUID
    name: str


class OffboardFlow(OffboardTarget):
    """Which selections on a flow need a replacement."""

    uses_agent: bool
    uses_model: bool
    is_enabled: bool


class OffboardFlowPlan(BaseModel):
    """Dependencies and replacements valid for all affected selections."""

    flows: list[OffboardFlow]
    agents: list[OffboardTarget]
    next_agent_cursor: UUID | None = None
    models: list[OffboardTarget]
    can_edit: bool
    hidden_flows: int
    handback_pending: bool


class OffboardFlowChoice(BaseModel):
    """Apply a decision to exactly the flows the operator reviewed."""

    action: Literal["disable", "retarget"]
    flow_ids: set[UUID]
    agent_id: UUID | None = None
    model_id: UUID | None = None


class ManagedAgentUpdateRequest(BaseModel):
    """Operator-driven updates for one managed agent."""

    access_revision: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    offboard_flows: OffboardFlowChoice | None = None

    owner_user_id: Optional[str] = None
    others_may_start_sessions: Optional[Literal["ask_me", "allow", "deny"]] = None
    display_name: Optional[str] = Field(default=None, min_length=1, max_length=255)
    lifecycle_action: Optional[str] = Field(
        default=None, pattern="^(suspend|suspend_block|resume|decommission|reenroll)$"
    )
    reason: Optional[str] = None
    tags: Optional[dict[str, str]] = None


class PrincipalIdentityLite(BaseModel):
    """Identity metadata accepted on rekey/token flows."""

    hostname: Optional[str] = Field(None, max_length=255)
    config_path: Optional[str] = Field(None, max_length=1024)
    source_type: Optional[str] = Field(None, max_length=64)
    derivation: Optional[str] = Field(None, max_length=16)


class ManagedAgentRekeyRequest(BaseModel):
    """Request body for rewriting a managed agent's durable principal id."""

    new_session_source_id: str = Field(..., min_length=1, max_length=255)
    principal_identity: Optional[PrincipalIdentityLite] = None


class ManagedAgentMergeRequest(BaseModel):
    """Request body for merging a duplicate managed agent into a survivor."""

    duplicate_agent_id: str = Field(..., min_length=1)
    dry_run: bool = False


class ManagedAgentIdentityMutationCounts(BaseModel):
    """Row counts returned by rekey/merge dry-run and execute responses."""

    usage_moved: int = 0
    usage_deleted: int = 0
    runtime_sessions_moved: int = 0
    budget_spend_moved: int = 0
    budget_spend_merged: int = 0
    budget_policies_moved: int = 0
    budget_policies_dropped: int = 0
    approvals_moved: int = 0
    keys_deactivated: int = 0
    dropped_budget_policies: List[Dict[str, Any]] = Field(default_factory=list)


class ManagedAgentRekeyResponse(BaseModel):
    """Response for a successful rekey."""

    agent: ManagedAgentSummary
    counts: ManagedAgentIdentityMutationCounts


class ManagedAgentMergeResponse(BaseModel):
    """Response for a merge dry-run or execute."""

    survivor: ManagedAgentSummary
    duplicate: ManagedAgentSummary
    dry_run: bool
    counts: ManagedAgentIdentityMutationCounts


class RuntimeSessionUpdateRequest(BaseModel):
    """Operator-driven updates for one runtime session."""

    action: str = Field(pattern="^(end)$")
    reason: Optional[str] = None


class RuntimeSessionEndAgent(BaseModel):
    """The agent whose key outlives a session, and who may pause it."""

    id: str
    name: str
    can_pause: bool = False


class RuntimeSessionEndEffect(BaseModel):
    """What ending a session would leave running, read before it is ended."""

    key_keeps_working: Optional[bool] = Field(
        default=None,
        description=(
            "True when the agent holds a key this session does not own, so its "
            "next call opens the session again. Null when no agent is known."
        ),
    )
    agent: Optional[RuntimeSessionEndAgent] = None


class RuntimeSessionActivityItem(BaseModel):
    """One activity item in a runtime session timeline."""

    activity_id: Optional[str] = None
    activity_type: str
    timestamp: datetime
    title: str
    summary: Optional[str] = None
    status: Optional[str] = None
    api_usage_id: Optional[str] = None
    tool_name: Optional[str] = None
    server_name: Optional[str] = None
    auth_subject_type: Optional[str] = None
    api_key_id: Optional[str] = None
    api_key_name: Optional[str] = None
    estimated_cost: Optional[float] = None
    total_tokens: Optional[int] = None
    request_fingerprint: Optional[str] = None
    gateway_attempt: Optional[int] = None
    is_retry: bool = False
    retry_of_api_usage_id: Optional[str] = None
    metadata: dict = Field(default_factory=dict)
    arguments: Optional[dict] = Field(
        None,
        description=(
            "What a tool call was asked to do, as the audit log shows it. Only "
            "with `arguments=true`, for readers who may view the audit log."
        ),
    )
    arguments_state: Optional[
        Literal["recorded", "cut", "names_only", "withheld", "absent"]
    ] = Field(
        None,
        description=(
            "Why `arguments` is or is not set: recorded in full, cut to a "
            "preview, reduced to names by a rule, withheld because the reader "
            "may not view the audit log, or absent from the audit log."
        ),
    )
    audit_event_id: Optional[str] = None


class RuntimeSessionActivityListResponse(BaseModel):
    """List of activity items for a runtime session."""

    has_more: bool = False
    next_before: Optional[str] = None
    has_newer: bool = False
    next_after: Optional[str] = None
    partial_turn: bool = False
    items: List[RuntimeSessionActivityItem] = Field(default_factory=list)
    cost_withheld: bool = False


class RuntimeSessionRequestTool(BaseModel):
    """One tool carried by a single gateway request."""

    name: Optional[str] = None
    source: Optional[str] = None
    schema_tokens_estimate: int = 0
    stripped: bool = False


class RuntimeSessionRequestCache(BaseModel):
    """Prompt-cache accounting for one gateway request.

    Every token field is ``Optional`` on purpose: ``None`` means *the provider
    did not report this*, and clients MUST render it as "not reported" rather
    than as zero. A ``0`` here is a real, provider-reported zero.

    ``cache_miss_source`` distinguishes a miss count the provider sent us
    (``reported`` — today only DeepSeek's ``prompt_cache_miss_tokens``) from one
    we derived arithmetically as ``prompt - read - write`` (``derived``).
    """

    cache_read_tokens: Optional[int] = None
    cache_creation_tokens: Optional[int] = None
    cache_miss_tokens: Optional[int] = None
    cache_miss_source: Optional[str] = None
    has_cache_data: bool = False
    usage_source: Optional[str] = None


class RuntimeSessionRequestItem(BaseModel):
    """One per-request gateway usage row for the unified session timeline."""

    id: str
    timestamp: Optional[datetime] = None
    model_alias: Optional[str] = None
    provider_name: Optional[str] = None
    status_code: int = 0
    is_error: bool = False
    #: Stable failure taxonomy (see ``preloop.services.upstream_errors``).
    #: Distinguishes failures that share a status code — notably a stream the
    #: client never consumed because something in front of the gateway timed
    #: it out (``stream_abandoned``) from a client that cancelled a stream it
    #: was reading (``client_cancelled``); both are recorded as 499.
    error_class: Optional[str] = None
    finish_reason: Optional[str] = None
    is_retry: bool = False
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    estimated_cost: float | None = None
    api_equivalent_cost: Optional[float] = Field(
        None,
        description=(
            "Subscription requests only: an ESTIMATE of what the call would "
            "cost at pay-per-use API prices. Never a billed amount; null for "
            "metered or unpriced requests."
        ),
    )
    endpoint: Optional[str] = None
    #: Credential class that authorized the request (``api_key``,
    #: ``oauth_mcp_token`` or ``user_token``). API consumers can tell a
    #: plain-key session from a principal session; the console timeline
    #: does not render this field yet.
    auth_subject_type: Optional[str] = None
    tools: List[RuntimeSessionRequestTool] = Field(default_factory=list)
    tools_total_schema_tokens: int = 0
    cache: RuntimeSessionRequestCache = Field(
        default_factory=RuntimeSessionRequestCache
    )


class RuntimeSessionCacheModelGroup(BaseModel):
    """Per-(model, provider) breakdown inside the session cache rollup.

    ``requests_with_unknown_prompt_tokens`` counts this group's rows whose
    provider reported no prompt total; their tokens are excluded from
    ``prompt_tokens`` rather than counted as zero.
    """

    model_alias: Optional[str] = None
    provider_name: Optional[str] = None
    requests: int = 0
    cache_read_tokens: int = 0
    cache_creation_tokens: int = 0
    prompt_tokens: int = 0
    requests_with_unknown_prompt_tokens: int = 0
    write_reported: bool = False


class RuntimeSessionCacheSummary(BaseModel):
    """Whole-session prompt-cache rollup.

    The ratio's denominator is the *covered* traffic only: requests whose
    provider actually reported a cache split. ``uncovered_prompt_tokens`` is
    surfaced next to it so the UI can state coverage instead of folding blind
    rows in as misses. ``requests_with_unknown_prompt_tokens`` counts rows
    whose provider reported no prompt total at all; their tokens are excluded
    from both sums rather than counted as zero.

    ``cache_write_tokens`` is ``None`` when no provider in this session has a
    billable cache-write concept at all (OpenAI, Gemini, DeepSeek), which is
    not the same statement as zero rewritten tokens.

    ``estimated_cache_savings_usd`` is computed only from explicit catalog
    input AND cache-read prices — never a multiplier-based approximation.
    ``savings_basis`` is ``catalog_exact`` when every model that contributed
    cache reads was priced, ``catalog_exact_partial`` when the figure is a
    lower bound covering only the priced models. When no contributing model is
    priced the figure is ``None`` and ``savings_omitted_reason`` says why.
    """

    requests_total: int = 0
    requests_with_cache_data: int = 0
    requests_without_cache_data: int = 0
    covered_prompt_tokens: int = 0
    uncovered_prompt_tokens: int = 0
    cached_prompt_tokens: int = 0
    uncached_prompt_tokens: int = 0
    cache_write_tokens: Optional[int] = None
    cache_hit_ratio: Optional[float] = None
    estimated_cache_savings_usd: Optional[float] = None
    savings_basis: Optional[str] = None
    savings_omitted_reason: Optional[str] = None
    requests_with_unknown_prompt_tokens: int = 0
    models: List[RuntimeSessionCacheModelGroup] = Field(default_factory=list)


class RuntimeSessionRequestListResponse(BaseModel):
    """Paginated per-request rows for one runtime session."""

    items: List[RuntimeSessionRequestItem] = Field(default_factory=list)
    total: int = 0
    failed_count: int = 0
    limit: int = 100
    offset: int = 0
    next_offset: Optional[int] = None
    has_more: bool = False
    # Rollup over the whole session, not just the returned page, so the summary
    # does not change as the user pages through requests. Required on purpose:
    # a defaulted zeroed-out summary would silently mask an endpoint that
    # forgot to compute it.
    cache_summary: RuntimeSessionCacheSummary
    # Subscription workload over the whole session: $0 spend, with the
    # API-equivalent ESTIMATE kept apart from it. Null without subscription
    # requests (#2592).
    subscription_usage: RuntimeSessionSubscriptionUsage | None = None
    cost_withheld: bool = False


class RuntimeSessionSummaryInsight(BaseModel):
    """Generated or locally derived summary for one runtime session."""

    title: str
    description: str
    risk_level: str = "low"
    highlights: List[str] = Field(default_factory=list)
    next_action: Optional[str] = None
    generated_by: str = "local"
    fast_model_name: Optional[str] = None
    estimated_summary_cost: float | None = None
    cost_withheld: bool = False


class RuntimeSessionInteractionSummary(BaseModel):
    """Generated or locally derived summary for one gateway interaction."""

    event_id: str
    title: str
    summary: str
    key_points: List[str] = Field(default_factory=list)
    risk_level: str = "low"
    next_action: Optional[str] = None
    generated_by: str = "local"
    model_name: Optional[str] = None
    estimated_summary_cost: float = 0.0


class RuntimeSessionOptimizationActionSpec(BaseModel):
    """Machine-applicable action attached to one optimization suggestion.

    Supported types: ``scope_tools`` (disable unused tools via subject-scoped
    governance), ``set_budget`` (create a scoped budget policy),
    ``enable_compression`` / ``cap_tool_results`` (subject-scoped context
    optimization transforms), ``manage_output_filter`` (open the output-filter
    UI to drop unused bulky tool-result fields; ``params``: ``server_name``,
    ``tool_name``, ``suggested_fields``, ``managed_agent_id``), and
    ``open_events`` (client-side replay deep-link to evidence events).
    """

    type: str
    params: Dict[str, Any] = Field(default_factory=dict)


class RuntimeSessionOptimizationSuggestion(BaseModel):
    """One actionable optimization suggestion for a runtime session."""

    id: str
    title: str
    description: str
    expected_savings_tokens: int = 0
    expected_savings_usd: float = 0.0
    confidence: str = "medium"
    action_label: str
    evidence: List[str] = Field(default_factory=list)
    evidence_event_ids: List[str] = Field(default_factory=list)
    action: Optional[RuntimeSessionOptimizationActionSpec] = None


class RuntimeSessionOptimizationApplyRequest(BaseModel):
    """Request payload to apply one suggestion's action server-side."""

    suggestion_id: str
    suggestion_title: Optional[str] = None
    action: RuntimeSessionOptimizationActionSpec


class RuntimeSessionOptimizationAppliedAction(BaseModel):
    """One applied optimization action, with measured outcome when available."""

    id: str
    runtime_session_id: str
    suggestion_id: str
    suggestion_title: Optional[str] = None
    action_type: str
    params: Dict[str, Any] = Field(default_factory=dict)
    status: str = "applied"
    applied_by: Optional[str] = None
    applied_by_display_name: str | None = None
    applied_at: datetime
    result: Dict[str, Any] = Field(default_factory=dict)
    baseline: Optional[Dict[str, Any]] = None
    outcome: Optional[Dict[str, Any]] = None


class RuntimeSessionOptimizationActionListResponse(BaseModel):
    """Applied optimization actions for one runtime session."""

    items: List[RuntimeSessionOptimizationAppliedAction] = Field(default_factory=list)


class RuntimeSessionOptimizationRequest(BaseModel):
    """Generation controls for runtime-session optimization suggestions."""

    model_id: Optional[str] = None
    event_ids: List[str] = Field(default_factory=list)
    source_kinds: List[str] = Field(default_factory=list)
    from_index: Optional[int] = None
    to_index: Optional[int] = None
    regenerate: bool = False
    # When true, return the latest cached result for the session without
    # generating anything (used to surface previously generated suggestions on
    # panel open). A miss returns ``cache_miss=True`` instead of generating.
    cache_only: bool = False


class RuntimeSessionOptimizationResponse(BaseModel):
    """Optimization suggestions for a runtime session."""

    generated_by: str = "local"
    # True only for a cache_only request that found no cached result; signals the
    # UI to show the "generate" prompt rather than an empty-suggestions state.
    cache_miss: bool = False
    fast_model_name: Optional[str] = None
    model_id: Optional[str] = None
    model_name: Optional[str] = None
    token_usage: GatewayTokenUsage = Field(default_factory=GatewayTokenUsage)
    estimated_optimization_cost: float = 0.0
    generated_at: Optional[datetime] = None
    from_cache: bool = False
    llm_skipped_reason: Optional[str] = None
    waste_score: Optional[int] = None
    potential_savings_tokens: int = 0
    potential_savings_usd: float = 0.0
    # Totals for the analyzed scope (the events actually fed to the optimizer),
    # so the UI can show savings against a coherent baseline instead of the
    # whole-session summary, which may be unloaded or wider than the scope.
    analyzed_scope_total_tokens: int = 0
    analyzed_scope_estimated_cost: float = 0.0
    context_profile: Optional[Dict[str, Any]] = None
    suggestions: List[RuntimeSessionOptimizationSuggestion] = Field(
        default_factory=list
    )
    # Example-session labelling. ``is_example`` is True ONLY for the bundled
    # sample analyzed by preloop.services.example_optimization; it is never set
    # for a real session. Clients must label such a response unmistakably as
    # sample data and must not fold its figures into the account's own totals.
    is_example: bool = False
    example_notice: Optional[str] = None
    example_provenance: Optional[str] = None
    example_title: Optional[str] = None
    example_pricing_note: Optional[str] = None


class RuntimeSessionUsageByModel(BaseModel):
    """Model workload for one session, including only permitted price facts."""

    ai_model_id: str | None = None
    model_alias: str | None = None
    provider_name: str | None = None
    request_count: int
    token_usage: GatewayTokenUsage
    estimated_cost: float | None = Field(
        default=None, description="Priced subtotal, null when unavailable or withheld."
    )
    unpriced_request_count: int = 0
    subscription_request_count: int | None = None
    zero_priced_request_count: int | None = Field(
        default=None,
        description=(
            "Token-bearing zero-priced requests excluding subscriptions and "
            "client cancellations (HTTP 499), null when cost is withheld."
        ),
    )
    failed_request_count: int = 0
    last_request_at: datetime | None = None


class AccountRuntimeSessionDetailResponse(BaseModel):
    """One runtime session detail summary. (Interactions and activity moved to sub-endpoints)."""

    period_start: Optional[datetime] = None
    period_end: Optional[datetime] = None
    session: RuntimeSessionSummary
    related_sessions: List[RuntimeSessionSummary] = Field(default_factory=list)
    related_truncated: bool = False
    usage_by_model: list[RuntimeSessionUsageByModel] = Field(default_factory=list)


class RateLimitTotals(BaseModel):
    """Aggregate 429 telemetry for the report window.

    ``blocked_ms`` sums the provider-advised ``Retry-After`` values observed
    on 429 responses: a lower bound on real wall-clock stall, taken directly
    from provider responses (never estimated). Subtype counts come from the
    per-row classification recorded at capture time; rows recorded before
    this feature carry no subtype and appear in neither count.
    """

    rate_limited_requests: int = 0
    blocked_ms: int = 0
    last_rate_limited_at: Optional[datetime] = None
    quota_exhausted_count: int = 0
    transient_count: int = 0


class RateLimitByModel(BaseModel):
    """429 telemetry grouped by model."""

    model_alias: Optional[str] = None
    provider_name: Optional[str] = None
    rate_limited_requests: int = 0
    blocked_ms: int = 0
    last_rate_limited_at: Optional[datetime] = None


class RateLimitBySession(BaseModel):
    """429 telemetry grouped by runtime session (agent run)."""

    runtime_session_id: Optional[str] = None
    runtime_principal_name: Optional[str] = None
    rate_limited_requests: int = 0
    blocked_ms: int = 0
    last_rate_limited_at: Optional[datetime] = None


class RateLimitSnapshotItem(BaseModel):
    """Latest observed rate-limit headers for one provider/model pair.

    ``rate_limit`` echoes the snapshot persisted from a real upstream
    response (normalized fields plus the verbatim ``headers`` map);
    ``observed_at`` timestamps that observation so consumers can label
    staleness. Nothing here is inferred.
    """

    provider_name: Optional[str] = None
    model_alias: Optional[str] = None
    observed_at: datetime
    status_code: int
    upstream_credential_type: Optional[str] = None
    rate_limit: Dict[str, Any] = Field(default_factory=dict)


class AccountRateLimitReportResponse(BaseModel):
    """Account-scoped rate-limit telemetry and observed headroom report."""

    period_start: datetime
    period_end: datetime
    totals: RateLimitTotals
    by_model: List[RateLimitByModel] = Field(default_factory=list)
    by_session: List[RateLimitBySession] = Field(default_factory=list)
    latest_snapshots: List[RateLimitSnapshotItem] = Field(default_factory=list)


class AccountGatewayUsageSummaryResponse(BaseModel):
    """Account-scoped gateway usage summary."""

    period_start: datetime
    period_end: datetime
    total_requests: int = 0
    successful_requests: int = 0
    failed_requests: int = 0
    token_usage: GatewayTokenUsage
    estimated_cost: float = 0.0
    unpriced_requests: int = 0
    unpriced_tokens: int = 0
    budget: GatewayBudgetSummary
    requests_by_day: List[GatewayUsageByDay] = Field(default_factory=list)
    usage_by_model: List[AccountUsageByModel] = Field(default_factory=list)
    usage_by_flow: List[GatewayUsageByFlow] = Field(default_factory=list)
    usage_by_session: List[GatewayUsageBySession] = Field(default_factory=list)
    total_sessions: Optional[int] = Field(
        None,
        description=(
            "Sessions in the period when the session breakdown is paged "
            "(session_limit), on the first page only. A session can span "
            "several rows, one per model."
        ),
    )
    usage_by_tool: List[GatewayUsageByTool] = Field(default_factory=list)
    tool_invocations_truncated: Optional[bool] = Field(
        default=None,
        description="Whether invocation counts were capped. Only set for tool_invocations.",
    )
    usage_by_agent: List[GatewayUsageByAgent] = Field(
        default_factory=list,
        description=(
            "Per-agent totals in the period, by the same attribution as the "
            "agents list and agent detail. Only with breakdown=agents."
        ),
    )


class ApiKeyGatewayUsageSummaryResponse(BaseModel):
    """API Key-scoped gateway usage summary."""

    api_key_id: str
    period_start: datetime
    period_end: datetime
    total_requests: int = 0
    successful_requests: int = 0
    failed_requests: int = 0
    token_usage: GatewayTokenUsage
    estimated_cost: float = 0.0
    requests_by_day: List[GatewayUsageByDay] = Field(default_factory=list)
    usage_by_model: List[GatewayUsageByModel] = Field(default_factory=list)
    usage_by_session: List[GatewayUsageBySession] = Field(default_factory=list)


class FlowGatewayUsageSummaryResponse(BaseModel):
    """Flow-scoped gateway usage summary."""

    flow_id: str
    flow_name: Optional[str] = None
    period_start: datetime
    period_end: datetime
    total_requests: int = 0
    successful_requests: int = 0
    failed_requests: int = 0
    token_usage: GatewayTokenUsage
    estimated_cost: float = 0.0
    budget: GatewayBudgetSummary
    usage_by_model: List[GatewayUsageByModel] = Field(default_factory=list)
    usage_by_execution: List[GatewayUsageByExecution] = Field(default_factory=list)


class DashboardTelemetryResponse(BaseModel):
    """Aggregate high-level metrics for the global dashboard control plane."""

    active_agents: int = 0
    total_tool_calls: int = 0
    daily_cost: float = 0.0
    success_rate: float = 0.0
