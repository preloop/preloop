"""Response shapes of the Spend page reads (series, groups, work, notices)."""

from __future__ import annotations

from datetime import datetime
from typing import Literal, Optional

from preloop.services.subscription_fees import SubscriptionFees
from pydantic import BaseModel, Field

SpendDimension = Literal["person", "agent", "flow", "model"]
SpendRange = Literal["period", "24h", "7d", "30d", "1y"]
GroupState = Literal["Actual", "Estimated", "Partial", "Unpriced", "Free", "Covered"]


class SpendWindow(BaseModel):
    """The selected window and the equal prior window it is compared with."""

    range: SpendRange | Literal["custom"]
    start: datetime
    end: datetime
    prior_start: datetime
    label: str = Field(description="Human label, for example 'November'.")
    closed: bool = Field(description="True when the window ended in the past.")


class SpendLimit(BaseModel):
    """An account-wide dollar limit over exactly the selected window."""

    policy_id: str
    period: str
    limit_usd: float
    threshold_usd: Optional[float] = None
    label: str


class SpendPoint(BaseModel):
    """One day of the cumulative series. Future days carry no value."""

    date: str
    amount: Optional[float] = None
    subscription_fees: float | None = None
    cumulative: Optional[float] = None
    requests: int = 0
    unpriced: int = 0


class SpendVolume(BaseModel):
    """Requests and tokens of the window, and the part a subscription covers."""

    requests: int = 0
    tokens: int = 0
    subscription_requests: int = 0
    subscription_tokens: int = 0


class SpendSeriesResponse(BaseModel):
    """Cumulative priced spend over the window against a matching limit."""

    window: SpendWindow
    points: list[SpendPoint]
    subscription_fees: SubscriptionFees | None = None
    total_cost: float | None = None
    total: float
    unpriced_requests: int
    volume: SpendVolume = Field(default_factory=SpendVolume)
    last_observed: Optional[str] = None
    limit: Optional[SpendLimit] = None
    remaining_usd: Optional[float] = None
    limit_note: Optional[str] = Field(
        default=None,
        description="Why no limit line is drawn, or how the limit's count differs.",
    )


class SpendGroup(BaseModel):
    """One person, agent, flow or model with its spend in the window."""

    key: Optional[str] = Field(description="Group id; null for unassigned work.")
    label: str
    amount: Optional[float] = Field(
        description="Priced estimate in USD; null when no request has a rate."
    )
    share: Optional[float] = Field(
        default=None, description="Fraction of the known total, 0 to 1."
    )
    trend: Optional[float] = Field(
        default=None, description="Change versus the prior window, as a fraction."
    )
    trend_note: Optional[str] = None
    state: GroupState
    requests: int
    unpriced: int
    free: int
    covered: int = Field(default=0, description="Requests a subscription paid for.")
    ranked: bool = Field(
        description="False when the amount is unknown, so the row sorts last."
    )
    note: Optional[str] = None


class SpendGroupsResponse(BaseModel):
    """One page of groups, sorted by amount with a stable id tie-breaker."""

    window: SpendWindow
    dimension: SpendDimension
    total_usd: float
    unpriced_requests: int
    groups: list[SpendGroup]
    offset: int
    limit: int
    has_more: bool


class SpendGroupCount(BaseModel):
    """Number of groups matching the same selection, read on its own."""

    dimension: SpendDimension
    count: int
    named: int = Field(
        description=(
            "Groups that are a person, agent, flow or model: ``count`` "
            "without the rows for unassigned usage and for flow runs."
        )
    )


class SpendWorkUnit(BaseModel):
    """A run, session or single request behind a group."""

    kind: Literal["run", "session", "request"]
    id: str
    label: str
    href: Optional[str] = None
    cost_href: Optional[str] = None
    pull_request: Optional[str] = None
    pull_request_url: Optional[str] = None
    flow_id: Optional[str] = None
    flow_name: Optional[str] = None
    amount: Optional[float] = None
    requests: int
    unpriced: int
    retries: int
    last_at: Optional[datetime] = None


class SpendWorkResponse(BaseModel):
    """The work behind one group, largest estimate first."""

    dimension: SpendDimension
    key: Optional[str]
    units: list[SpendWorkUnit]
    total: int
    offset: int
    limit: int


class SpendPriceGap(BaseModel):
    """A model whose usage in the window had no price."""

    model_alias: str
    ai_model_id: Optional[str] = None
    requests: int
    first_at: Optional[datetime] = None
    last_at: Optional[datetime] = None
    fix_href: str


class SpendBudgetNotice(BaseModel):
    """A budget whose threshold or limit the window has crossed."""

    policy_id: str
    label: str
    spent_usd: float
    threshold_usd: Optional[float] = None
    limit_usd: Optional[float] = None
    level: Literal["warning", "limit"]
    href: str


class SpendAttentionResponse(BaseModel):
    """Budget warnings and price gaps, combined into one sentence."""

    message: Optional[str] = None
    budgets: list[SpendBudgetNotice] = Field(default_factory=list)
    price_gaps: list[SpendPriceGap] = Field(default_factory=list)
    can_set_prices: bool = Field(
        default=False, description="Whether the reader can price these models."
    )


class TrafficCoverageResponse(BaseModel):
    """Request, failure, rate-limit and price coverage for a window."""

    period_start: datetime
    period_end: datetime
    requests: int
    failed: int
    rate_limited: int
    unpriced: int
    unpriced_models: int
    priced: int
    actual: int
    free: int
    price_gaps: list[SpendPriceGap] = Field(default_factory=list)
    headline: str


class TrafficRequest(BaseModel):
    """One gateway request of Gateway traffic, without content."""

    api_usage_id: str
    ai_model_id: Optional[str] = None
    timestamp: datetime
    status_code: int
    error_class: Optional[str] = None
    provider_name: Optional[str] = None
    model_alias: Optional[str] = None
    flow_id: Optional[str] = None
    flow_name: Optional[str] = None
    flow_execution_id: Optional[str] = None
    runtime_session_id: Optional[str] = None
    runtime_principal_type: Optional[str] = None
    runtime_principal_name: Optional[str] = None
    api_key_id: Optional[str] = None
    api_key_name: Optional[str] = None
    estimated_cost: Optional[float] = None
    rate_source: Optional[str] = Field(
        default=None, description="Where the cost came from (cost_source)."
    )
    unpriced: bool = Field(
        default=False, description="A success that used tokens and has no rate."
    )


class TrafficPageResponse(BaseModel):
    """One page of requests, newest first; the count is its own read."""

    period_start: datetime
    period_end: datetime
    items: list[TrafficRequest]
    offset: int
    limit: int
    has_more: bool


class TrafficCountResponse(BaseModel):
    """Requests matching the same selection."""

    count: int
