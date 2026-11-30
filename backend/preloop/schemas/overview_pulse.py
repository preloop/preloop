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


class PulseOutput(BaseModel):
    """One agent output, counted once in the window."""

    kind: Literal["pull_request", "merge_request", "issue", "artifact"]
    subject: str = Field(max_length=300)
    action: str = Field(
        description=(
            "What was done in the window, oldest first, joined by '+': "
            "opened, merged, pull_request_updated, issue_opened, issue_updated"
            " or published."
        )
    )
    at: datetime = Field(description="First time the output was seen.")
    agent: str | None = None
    url: str | None = Field(
        default=None, description="Forge URL, or the console session it is in."
    )
    session_id: str | None = None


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
