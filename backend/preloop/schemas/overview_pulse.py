"""Response of ``GET /overview/pulse``."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field


class PulseDefinition(BaseModel):
    """What Fleet activity counts, so a link can ask Audit for the same rows."""

    event_type: str = Field(description="The audit action counted: tool_call.")
    error_statuses: list[str] = Field(
        description="Statuses counted as errors (failed or refused)."
    )
    ran_statuses: list[str] = Field(description="Statuses of a call that ran.")
    work_tools: list[str] = Field(
        description="Tools whose call that ran is counted as work."
    )


class PulseActivity(BaseModel):
    """Tool calls per bucket in three disjoint series."""

    activity: list[int] = Field(
        description="Tool calls that are neither errors nor work, per bucket."
    )
    errors: list[int] = Field(
        description="Tool calls that failed or were refused, per bucket."
    )
    work: list[int] = Field(
        default_factory=list,
        description="Calls of a work tool that ran, per bucket.",
    )
    activity_total: int
    errors_total: int
    work_total: int = 0
    definition: PulseDefinition | None = None


class PulseCost(BaseModel):
    """Estimated spend per output, from the sessions and runs behind them."""

    per_outcome_usd: float | None = Field(
        description=(
            "Mean USD share of the outputs whose spend is known; null when none is."
        )
    )
    attributed: int = Field(description="Outputs with a known spend share.")
    total: int = Field(description="Outputs in the group.")


class PulseOutcomeValue(BaseModel):
    """What the counted outcomes are worth (count times the unit value)."""

    amount: str
    currency: str


class PulseOutcomeCount(BaseModel):
    """Distinct outputs of one account-defined outcome in the window."""

    definition_id: str
    name: str
    unit_label: str
    count: int
    value: PulseOutcomeValue | None = None
    cost: PulseCost


class PulseOutput(BaseModel):
    """One agent output, counted once in the window."""

    kind: Literal["pull_request", "merge_request", "issue", "artifact", "outcome"]
    subject: str = Field(max_length=300)
    action: str = Field(
        description=(
            "What was done in the window, oldest first, joined by '+': "
            "opened, merged, pull_request_updated, issue_opened, issue_updated,"
            " published, delivered or reported."
        )
    )
    at: datetime = Field(description="First time the output was seen.")
    agent: str | None = None
    url: str | None = Field(
        default=None, description="Forge URL, or the console session it is in."
    )
    session_id: str | None = None
    definition_id: str | None = Field(
        default=None, description="The outcome definition met (outcome only)."
    )
    self_reported: bool = Field(
        default=False,
        description="Reported by the agent with no approval behind the report.",
    )


class PulseDelivery(BaseModel):
    """Distinct agent outputs in the window."""

    total: int
    pull_requests: int
    merge_requests: int
    issues: int
    artifacts: int
    buckets: list[int] = Field(
        description="Outputs per bucket, by the first time each was seen."
    )
    call_buckets: list[int] = Field(
        default_factory=list,
        description=(
            "Per bucket, the outputs a classified tool call produced; those "
            "calls are also counted in the activity series."
        ),
    )
    items: list[PulseOutput] = Field(
        default_factory=list, description="Newest outputs, at most 30."
    )
    truncated: bool = Field(
        default=False,
        description="A source read stopped at its row cap; totals are a floor.",
    )
    outcomes: list[PulseOutcomeCount] = Field(
        default_factory=list,
        description="Account-defined outcomes with at least one output.",
    )
    kind_costs: dict[str, PulseCost] = Field(
        default_factory=dict, description="Cost per output of each built-in kind."
    )
    cost: PulseCost | None = Field(
        default=None, description="Cost per output over every output."
    )
    prior: PulseDeliveryCounts | None = Field(
        default=None,
        description=(
            "The same counts for the previous window, when one was asked for "
            "(prior_start_date and prior_end_date)."
        ),
    )


class PulseDeliveryCounts(BaseModel):
    """Distinct outputs of a window, in total and per kind."""

    total: int
    pull_requests: int
    merge_requests: int
    issues: int
    artifacts: int
    truncated: bool = False


class PulseGovernance(BaseModel):
    """Policy decisions in the window."""

    policy_blocks: int
    redactions: int


class OverviewPulseResponse(BaseModel):
    """Fleet activity, delivery and policy figures for one window."""

    since: datetime
    until: datetime
    granularity: Literal["hour", "day", "month"]
    buckets: list[datetime] = Field(description="Bucket starts, UTC.")
    activity: PulseActivity
    delivery: PulseDelivery
    governance: PulseGovernance
