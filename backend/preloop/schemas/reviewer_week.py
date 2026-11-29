"""Project-scoped weekly reviewer report."""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field


class ReviewerAttempt(BaseModel):
    id: UUID
    status: str
    created_at: datetime
    first_confirmed_delivery_at: datetime | None
    retry_of: UUID | None
    capture: Literal["captured", "absent", "unknown"]
    queue_seconds: float | None


class ReviewerHead(BaseModel):
    number: int
    head_sha: str
    eligibility: Literal["eligible", "unknown"]
    trigger_matches: int
    in_pr_ledger: bool
    trigger_at: datetime | None
    trigger_time_source: Literal["webhook_received_at", "trigger_matched_at"] | None
    attempts: list[ReviewerAttempt]
    state: Literal["delivered", "pending", "missed", "unknown", "unconfirmed"]
    first_delivery_at: datetime | None
    delivery_time_source: Literal["receipt_created_at", "platform_posted_at"] | None
    receipt_id: UUID | None
    latency_seconds: float | None


class ReviewerLatency(BaseModel):
    median_seconds: float | None
    measured_heads: int


class ReviewerSpend(BaseModel):
    priced_usd: float | None
    provider_reported_usd: float | None
    priced_requests: int
    requests: int
    executions_with_prices: int
    attributed_executions: int


class ReviewerWindow(BaseModel):
    start: datetime = Field(alias="from")
    history_from: datetime = Field(
        description="Earliest earlier attempt or trigger considered for these heads."
    )
    to: datetime
    heads: list[ReviewerHead]
    eligibility_coverage: Literal["observed_only", "unknown"]
    eligible_delivered_heads: int
    eligible_heads: int
    unknown_heads: int
    missed_heads: int
    unconfirmed_heads: int
    pending_heads: int
    delivered_heads: int
    unresolved_pr_numbers: list[str]
    unattributed_executions: list[UUID]
    latency: ReviewerLatency
    cost: ReviewerSpend


class ReviewerRecommendation(BaseModel):
    action: Literal["inspect_trigger_dispatch", "no_change"]
    reason: str | None = None
    number: int | None = None
    head_sha: str | None = None


class ReviewerWeek(BaseModel):
    project_id: UUID
    reviewer_flow_id: UUID
    repository: str
    as_of: datetime
    current: ReviewerWindow
    previous: ReviewerWindow
    eligible_delivery_rate_change: float | None = Field(
        description="Current minus previous delivered fraction among observed eligible heads. Null with an empty denominator."
    )
    recommendation: ReviewerRecommendation
