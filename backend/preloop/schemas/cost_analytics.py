"""Schemas for cost analytics, budgets, and pricing overrides."""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import List, Literal, Optional
from uuid import UUID

from preloop.services.subscription_fees import SubscriptionFees
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from preloop.models.models.budget import BudgetPeriod
from preloop.schemas.gateway_usage import (
    AccountUsageByModel,
    SubscriptionUsageSummary,
    GatewayBudgetSummary,
    GatewayTokenUsage,
    GatewayUsageByDay,
    GatewayUsageByFlow,
    GatewayUsageBySession,
    GatewayUsageByTool,
)


class BudgetPolicyBase(BaseModel):
    """Shared budget policy fields."""

    subject_type: str = Field(..., min_length=1, max_length=64)
    subject_id: Optional[UUID] = None
    model_alias: Optional[str] = Field(default=None, max_length=255)
    period: BudgetPeriod
    hard_limit_usd: Optional[float] = Field(default=None, ge=0)
    soft_limit_usd: Optional[float] = Field(default=None, ge=0)
    notify_on_soft: bool = False
    notify_on_hard: bool = False
    notification_user_ids: Optional[List[UUID]] = None
    notification_team_ids: Optional[List[UUID]] = None
    notification_emails: Optional[List[str]] = None


class BudgetPolicyCreate(BudgetPolicyBase):
    """Payload for creating a budget policy in the open-source core."""

    @model_validator(mode="after")
    def validate_limits(self) -> "BudgetPolicyCreate":
        """Require at least one limit and keep soft <= hard when both exist."""
        if self.hard_limit_usd is None and self.soft_limit_usd is None:
            raise ValueError("At least one budget limit must be configured")
        if (
            self.hard_limit_usd is not None
            and self.soft_limit_usd is not None
            and self.soft_limit_usd > self.hard_limit_usd
        ):
            raise ValueError("Soft limit cannot exceed hard limit")
        return self


class BudgetPolicyUpdate(BaseModel):
    """Payload for updating an existing budget policy."""

    hard_limit_usd: Optional[float] = Field(default=None, ge=0)
    soft_limit_usd: Optional[float] = Field(default=None, ge=0)
    notify_on_soft: Optional[bool] = None
    notify_on_hard: Optional[bool] = None
    notification_user_ids: Optional[List[UUID]] = None
    notification_team_ids: Optional[List[UUID]] = None
    notification_emails: Optional[List[str]] = None

    @model_validator(mode="after")
    def validate_limits(self) -> "BudgetPolicyUpdate":
        """Keep soft <= hard when both are supplied in the same request."""
        if (
            self.hard_limit_usd is not None
            and self.soft_limit_usd is not None
            and self.soft_limit_usd > self.hard_limit_usd
        ):
            raise ValueError("Soft limit cannot exceed hard limit")
        return self


class BudgetPolicyResponse(BudgetPolicyBase):
    """Budget policy returned by the API."""

    id: UUID

    class Config:
        from_attributes = True


class ModelPriceOverrideBase(BaseModel):
    """Shared fields for model price override requests."""

    ai_model_id: Optional[UUID] = None
    provider_name: Optional[str] = Field(default=None, max_length=255)
    model_alias: str = Field(..., min_length=1, max_length=255)
    currency: str = Field(default="USD", min_length=3, max_length=3)
    fx_rate_to_usd: Optional[float] = Field(default=None, gt=0)
    input_price_per_1k: Optional[float] = Field(default=None, ge=0)
    output_price_per_1k: Optional[float] = Field(default=None, ge=0)
    cache_read_input_price_per_1k: Optional[float] = Field(default=None, ge=0)
    cache_creation_input_price_per_1k: Optional[float] = Field(default=None, ge=0)
    price_per_1k: Optional[float] = Field(default=None, ge=0)
    request_price: Optional[float] = Field(default=None, ge=0)
    discount_percent: Optional[float] = Field(default=None, ge=0, le=100)
    prepaid_token_balance: Optional[float] = Field(default=None, ge=0)
    prepaid_credit_balance_usd: Optional[float] = Field(default=None, ge=0)
    effective_from: Optional[datetime] = None
    effective_until: Optional[datetime] = None
    is_active: bool = True
    notes: Optional[str] = None

    @field_validator("provider_name")
    @classmethod
    def normalize_provider_name(cls, value: Optional[str]) -> Optional[str]:
        """Normalize provider names for stable lookup."""
        return (
            value.strip().lower() if isinstance(value, str) and value.strip() else None
        )

    @field_validator("currency")
    @classmethod
    def normalize_currency(cls, value: str) -> str:
        """Normalize ISO currency codes."""
        return value.strip().upper()

    @model_validator(mode="after")
    def validate_pricing(self) -> "ModelPriceOverrideBase":
        """Require a usable pricing field and a valid effective range."""
        has_pricing = any(
            getattr(self, field_name) is not None
            for field_name in (
                "input_price_per_1k",
                "output_price_per_1k",
                "price_per_1k",
                "request_price",
                "discount_percent",
                "prepaid_token_balance",
                "prepaid_credit_balance_usd",
            )
        )
        if not has_pricing:
            raise ValueError("At least one price field must be configured")
        if (
            self.effective_from is not None
            and self.effective_until is not None
            and self.effective_until <= self.effective_from
        ):
            raise ValueError("effective_until must be after effective_from")
        if self.currency != "USD" and not self.fx_rate_to_usd:
            raise ValueError(
                "Non-USD overrides require fx_rate_to_usd (> 0) so costs can "
                "be recorded in USD"
            )
        return self


class ModelPriceOverrideCreate(ModelPriceOverrideBase):
    """Payload for creating a pricing override."""


class ModelPriceOverrideUpdate(BaseModel):
    """Payload for updating a pricing override."""

    ai_model_id: Optional[UUID] = None
    provider_name: Optional[str] = Field(default=None, max_length=255)
    model_alias: Optional[str] = Field(default=None, min_length=1, max_length=255)
    currency: Optional[str] = Field(default=None, min_length=3, max_length=3)
    fx_rate_to_usd: Optional[float] = Field(default=None, gt=0)
    input_price_per_1k: Optional[float] = Field(default=None, ge=0)
    output_price_per_1k: Optional[float] = Field(default=None, ge=0)
    cache_read_input_price_per_1k: Optional[float] = Field(default=None, ge=0)
    cache_creation_input_price_per_1k: Optional[float] = Field(default=None, ge=0)
    price_per_1k: Optional[float] = Field(default=None, ge=0)
    request_price: Optional[float] = Field(default=None, ge=0)
    discount_percent: Optional[float] = Field(default=None, ge=0, le=100)
    prepaid_token_balance: Optional[float] = Field(default=None, ge=0)
    prepaid_credit_balance_usd: Optional[float] = Field(default=None, ge=0)
    effective_from: Optional[datetime] = None
    effective_until: Optional[datetime] = None
    is_active: Optional[bool] = None
    notes: Optional[str] = None

    @field_validator("provider_name")
    @classmethod
    def normalize_provider_name(cls, value: Optional[str]) -> Optional[str]:
        """Normalize provider names for stable lookup."""
        return (
            value.strip().lower() if isinstance(value, str) and value.strip() else None
        )

    @field_validator("currency")
    @classmethod
    def normalize_currency(cls, value: Optional[str]) -> Optional[str]:
        """Normalize ISO currency codes."""
        return value.strip().upper() if isinstance(value, str) else value


class ModelPriceOverrideResponse(ModelPriceOverrideBase):
    """Pricing override returned by the API."""

    id: UUID
    account_id: UUID
    created_at: datetime
    updated_at: datetime

    class Config:
        from_attributes = True


class PriceCatalogInfo(BaseModel):
    """Provenance of the vendored model-price catalog."""

    source_url: Optional[str] = None
    fetched_at: Optional[datetime] = None
    model_count: Optional[int] = None


class ImportedUsageByModel(BaseModel):
    """Imported (observed) usage aggregate grouped by source model."""

    model_alias: Optional[str] = None
    source: Optional[str] = None
    request_count: int = 0
    total_tokens: int = 0
    imported_cost: float = 0.0
    last_event_at: Optional[datetime] = None


class ImportedUsageByConversation(BaseModel):
    """Imported usage rolled up by source-side conversation.

    ``estimated_cost`` (hook/transcript-derived) and ``reconciled_cost``
    (billing export) are reported as SEPARATE fields and must never be
    summed into one number by any consumer. ``None`` means the source
    reported nothing for that quantity ("not reported") — it is not zero.
    Entries whose ``parent_conversation_id`` matches another entry's
    ``conversation_id`` are subagent workers of that parent thread.
    """

    conversation_id: str
    #: The same id under the console's name for it. ``conversation_id`` stays
    #: for existing clients.
    session_id: Optional[str] = None
    parent_conversation_id: Optional[str] = None
    source: Optional[str] = None
    #: The runtime session push ingest registered for this conversation, for
    #: a link to the Sessions page; ``None`` for rows imported before it.
    runtime_session_id: Optional[str] = None
    #: The session's title, else a deterministic one from source, model and
    #: start time (``session_title_generated`` says which).
    session_title: Optional[str] = None
    session_title_generated: bool = True
    #: Managed agent the rows are attributed to, for a link to its page.
    agent_id: Optional[str] = None
    agent_name: Optional[str] = None
    model: Optional[str] = None
    first_event_at: Optional[datetime] = None
    event_count: int = 0
    total_tokens: Optional[int] = None
    estimated_cost: Optional[float] = None
    reconciled_cost: Optional[float] = None
    last_event_at: Optional[datetime] = None


class ImportedUsageSummary(BaseModel):
    """Spend ingested from outside the gateway (``usage_source='imported'``).

    Kept as a separate block — never merged into ``estimated_cost`` or the
    budget figures — so gateway-metered and imported spend cannot be
    silently mixed.
    """

    event_count: int = 0
    total_tokens: int = 0
    imported_cost: float = 0.0
    usage_by_model: List[ImportedUsageByModel] = Field(default_factory=list)
    usage_by_conversation: List[ImportedUsageByConversation] = Field(
        default_factory=list
    )


class UnpricedModelUsage(BaseModel):
    """One model's share of the window's unpriced gateway usage.

    Names the models behind ``unpriced_requests``/``unpriced_tokens`` so the
    console can say WHICH models are missing from the price catalog instead
    of only how many requests are affected.
    """

    model: str
    requests: int = 0
    tokens: int = 0


class CostAttribution(BaseModel):
    """One disjoint bucket of gateway spending."""

    key: str
    name: str
    agent_id: Optional[str] = None
    flow_id: Optional[str] = None
    request_count: int
    token_usage: GatewayTokenUsage
    estimated_cost: float


class CostSections(BaseModel):
    """Selected detail sections, without synthetic zero totals."""

    period_start: datetime
    period_end: datetime
    attribution: Optional[List[CostAttribution]] = None
    unpriced_models: List[UnpricedModelUsage] = Field(default_factory=list)
    price_catalog: Optional[PriceCatalogInfo] = None
    requests_by_day: List[GatewayUsageByDay] = Field(default_factory=list)
    usage_by_model: List[AccountUsageByModel] = Field(default_factory=list)
    usage_by_flow: List[GatewayUsageByFlow] = Field(default_factory=list)
    usage_by_session: List[GatewayUsageBySession] = Field(default_factory=list)
    total_sessions: Optional[int] = Field(
        None,
        description=(
            "Sessions in the period when the session breakdown is paged "
            "(session_limit), on the first page only."
        ),
    )
    usage_by_tool: List[GatewayUsageByTool] = Field(default_factory=list)
    imported_usage: Optional[ImportedUsageSummary] = None
    subscription_usage: Optional[SubscriptionUsageSummary] = None


class CostComparison(BaseModel):
    """Scalar spend for a history-restricted comparison period."""

    period_start: datetime
    period_end: datetime
    estimated_cost: float


class CostAnalyticsSummaryResponse(CostSections):
    """Open-source cost overview response."""

    subscription_fees: SubscriptionFees | None = None
    total_cost: float = 0
    has_imported_usage: Optional[bool] = Field(
        None, description="Whether the headline window contains imported events."
    )

    total_requests: int = 0
    successful_requests: int = 0
    failed_requests: int = 0
    token_usage: GatewayTokenUsage
    estimated_cost: float = 0.0
    unpriced_requests: int = 0
    unpriced_tokens: int = 0
    budget: GatewayBudgetSummary
    previous: Optional["CostAnalyticsSummaryResponse"] = Field(
        default=None,
        description=(
            "Totals for the comparison window (compare_start_date and "
            "compare_end_date), without breakdowns. Null unless asked for."
        ),
    )


class RepriceRequest(BaseModel):
    """Request body for re-pricing historical gateway usage."""

    reviewed: bool = False
    start_date: datetime
    end_date: datetime
    only_unpriced: bool = True
    dry_run: bool = False
    preview_token: Optional[str] = Field(
        default=None,
        description=(
            "Token of the preview this apply confirms. When given and the "
            "rates, cost revision or dates changed since, the apply is refused "
            "with 409 so the person reviews the change again."
        ),
    )

    @model_validator(mode="after")
    def validate_window(self) -> "RepriceRequest":
        """Require a positive time window."""
        if self.reviewed:
            if not self.start_date.tzinfo or not self.end_date.tzinfo:
                raise ValueError("Both dates require a UTC offset.")
            self.start_date = self.start_date.astimezone(UTC)
            self.end_date = self.end_date.astimezone(UTC)
            if not self.dry_run and not self.preview_token:
                raise ValueError("Review the change again.")
        if self.end_date <= self.start_date:
            raise ValueError("end_date must be after start_date")
        return self


class ReviewedRepriceRequest(RepriceRequest):
    """Explicit preview or token-bound apply for the selected usage window."""

    model_config = ConfigDict(extra="forbid")
    reviewed: Literal[True]
    dry_run: bool
    only_unpriced: bool


class RepriceResponse(BaseModel):
    """Result of a repricing run (or async submission).

    The counters are ``None`` — not ``0`` — when the run was dispatched to a
    background worker (``submitted_async=True``): nothing has been scanned in
    this request, so reporting zeros would be indistinguishable from "the
    window really contained no rows" (the exact confusion behind "reprice
    examined 0 rows" on large windows).
    """

    account_label: str | None = None
    source_changes: dict[str, int] | None = None
    submitted_async: bool = False
    provider_lookup: Optional[dict[str, int]] = None
    job_id: Optional[UUID] = None
    status_url: Optional[str] = None
    rows_examined: Optional[int] = None
    rows_updated: Optional[int] = None
    rows_skipped: Optional[int] = None
    cost_before: Optional[float] = None
    cost_after: Optional[float] = None
    dry_run: bool = False
    preview_token: Optional[str] = Field(
        default=None,
        description="Returned by a dry run; send it back to apply that preview.",
    )


class RepriceJobResponse(RepriceResponse):
    """Durable outcome; counters cover the latest worker attempt only."""

    id: UUID
    status: Literal["queued", "running", "succeeded", "failed"]
    attempts: int
    error: Optional[str] = None
    stalled: bool = False
    created_at: datetime
    started_at: Optional[datetime] = None
    finished_at: Optional[datetime] = None
    heartbeat_at: Optional[datetime] = None


class LedgerBackfillBucket(BaseModel):
    """One (day x model family) allocation bucket of a ledger backfill."""

    day: date
    family: str
    ledger_total: float
    row_count: int
    allocated_total: float
    ledger_models: List[str] = Field(default_factory=list)


class LedgerBackfillResidual(BaseModel):
    """Ledger spend with no eligible usage rows to receive it."""

    day: date
    family: str
    amount_usd: float


class LedgerBackfillUnmatched(BaseModel):
    """Unpriced usage rows whose family had no ledger spend that day."""

    day: date
    family: str
    row_count: int


class LedgerBackfillResponse(BaseModel):
    """Outcome (or dry-run preview) of a provider daily-ledger backfill.

    ``rows_updated`` is ``None`` on a dry run — nothing was written, which is
    different from "wrote 0 rows". ``other_residual_usd`` is the export's
    "Other" bucket inside the window: the provider does not say which models
    it covers, so that spend is reported but never allocated and the matching
    rows stay unpriced.
    """

    dry_run: bool = True
    provider: str
    start: date
    end: date
    ledger_entries: int = 0
    eligible_rows: int = 0
    rows_to_reconcile: int = 0
    total_allocated: float = 0.0
    rows_updated: Optional[int] = None
    other_residual_usd: float = 0.0
    buckets: List[LedgerBackfillBucket] = Field(default_factory=list)
    unallocated_ledger: List[LedgerBackfillResidual] = Field(default_factory=list)
    unmatched_rows: List[LedgerBackfillUnmatched] = Field(default_factory=list)
    skipped_csv_rows: List[str] = Field(default_factory=list)


class CostHealthCheck(BaseModel):
    """One entry in the gateway accounting self-check checklist."""

    key: str
    status: str = Field(..., pattern="^(pass|warn|fail|skip)$")
    detail: str


class CostHealthResponse(BaseModel):
    """Account-scoped gateway accounting self-check result."""

    window_hours: int
    checks: List[CostHealthCheck] = Field(default_factory=list)
    status: str = Field(..., pattern="^(pass|warn|fail|skip)$")


class CostBucket(GatewayUsageByDay):
    """Preserve the metered-only shape unless fees were requested."""

    subscription_fees: float | None = Field(
        default=None, exclude_if=lambda value: value is None
    )


class CostTimeseriesResponse(BaseModel):
    """Gateway spend bucketed by UTC hour, day, week or month for one window."""

    period_start: datetime
    period_end: datetime
    granularity: Literal["hour", "day", "week", "month"]
    buckets: list[CostBucket] = Field(default_factory=list)
