"""Closed inputs and review records for the flow definition tools."""

from datetime import datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, create_model, model_validator


class ClosedModel(BaseModel):
    """Reject unrecognized fields at every proposal input boundary."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class InspectFlows(ClosedModel):
    """Supply a flow ID for detail, or a cursor for the next list page."""

    project_id: UUID | None = None
    flow_id: UUID | None = None
    after: UUID | None = None
    include_prompt: bool = Field(
        default=True,
        description=(
            "With flow_id: false omits prompt_template (its length is still "
            "returned as prompt_chars), for screening a flow's settings "
            "before reading its prompt."
        ),
    )

    @model_validator(mode="after")
    def one_operation(self) -> "InspectFlows":
        """Cursors apply only to the list operation."""
        if self.flow_id and self.after:
            raise ValueError("after is only valid when listing flows")
        return self


class FlowTarget(ClosedModel):
    """A target flow with an optional project filter."""

    project_id: UUID | None = None
    flow_id: UUID


class ReviewGrant(ClosedModel):
    """Human-selected review scope. Project mode defaults to the caller's project."""

    mode: Literal["project", "flows", "account"] = "project"
    flow_ids: list[UUID] = Field(default_factory=list, max_length=100)
    project_id: UUID | None = None
    # Broad scopes skip these flows, for example canary or reviewer flows.
    exclude_flow_ids: list[UUID] = Field(default_factory=list, max_length=100)
    # Disabled flows do not run, so broad scopes skip them unless opted in.
    include_disabled: bool = False

    @model_validator(mode="after")
    def consistent(self) -> "ReviewGrant":
        """Require one unambiguous scope."""
        if (self.mode == "flows") != bool(self.flow_ids):
            raise ValueError("Selected flows require a nonempty flow list")
        if self.mode == "flows" and (self.exclude_flow_ids or self.include_disabled):
            raise ValueError("Exclusions apply only to project or account scope")
        if self.project_id and self.mode != "project":
            raise ValueError("Project applies only to project scope")
        return self


class HistoryCursor(ClosedModel):
    """Stable continuation within a fixed window."""

    start_time: datetime
    execution_id: UUID


class FlowReviewThresholds(ClosedModel):
    """Window thresholds for screening execution history during a review."""

    minimum_runs: int = Field(ge=1)
    failure_rate_threshold: float = Field(ge=0, le=1)
    no_action_rate_threshold: float = Field(gt=0, le=1)


class FlowHistory(ClosedModel):
    """Omitting the flow reads this execution's own flow history."""

    flow_id: UUID | None = None
    project_id: UUID | None = None
    days: int = Field(default=14, ge=1, le=90)
    limit: int = Field(default=10, ge=1, le=25)
    before: HistoryCursor | None = None
    review_thresholds: FlowReviewThresholds | None = None
    compact: bool = Field(
        default=False,
        description=(
            "Return only the window's aggregates, run counts by status, "
            "failure counts by category and review_signals, without per-run "
            "bodies. limit and before are ignored."
        ),
    )


class ExecutionSummary(ClosedModel):
    """Read one bounded execution outcome in the authorized flow."""

    flow_id: UUID | None = None
    project_id: UUID | None = None
    execution_id: UUID


class CronEdit(ClosedModel):
    """Editable timing fields of a cron schedule."""

    type: Literal["cron"]
    expr: str = Field(max_length=128)
    timezone: str = Field(default="UTC", max_length=80)


class IntervalEdit(ClosedModel):
    """Editable timing fields of an interval schedule."""

    type: Literal["interval"]
    every: int = Field(ge=1, le=527040)
    unit: Literal["minutes", "hours", "days"]
    timezone: str = Field(default="UTC", max_length=80)


class ToolGrant(ClosedModel):
    """Identifying fields of an existing grant. Additional authority is refused."""

    name: str | None = Field(default=None, max_length=256)
    tool_name: str | None = Field(default=None, max_length=256)
    source: str | None = Field(default=None, max_length=256)
    server_id: UUID | None = None
    server_name: str | None = Field(default=None, max_length=256)


class RunSettings(ClosedModel):
    """Allowlisted edits to the target definition."""

    prompt_template: str | None = Field(default=None, min_length=1, max_length=32768)
    ai_model_id: UUID | None = None
    schedule: CronEdit | IntervalEdit | None = None
    allowed_mcp_tools: list[ToolGrant] | None = Field(default=None, max_length=128)
    trigger_event_source: Literal["manual", "schedule"] | None = None
    trigger_event_types: list[str] | None = Field(
        default=None, min_length=1, max_length=32
    )
    source_preset_id: UUID | None = None
    timeout_seconds: Annotated[int, Field(strict=True, ge=60, le=86400)] | None = None
    max_budget: Annotated[float, Field(strict=True, gt=0, le=1_000_000)] | None = None
    max_iterations: Annotated[int, Field(strict=True, ge=1, le=1_000_000)] | None = None
    interval_every: Annotated[int, Field(strict=True, ge=1, le=527040)] | None = Field(
        default=None,
        description=(
            "Change the count of an existing interval schedule in its current unit."
        ),
    )

    @model_validator(mode="after")
    def require_values(self) -> "RunSettings":
        """Require at least one explicit finite ceiling or interval."""
        if not self.model_fields_set or any(
            getattr(self, field) is None for field in self.model_fields_set
        ):
            raise ValueError("Supply at least one non-null setting")
        return self


class Observation(ClosedModel):
    """Caller-reported measurements; no execution contents are copied."""

    metric: Literal["duration_seconds", "cost_usd", "iterations", "runs_per_day"]
    observed_mean: Annotated[float, Field(strict=True, ge=0)]
    sample_count: Annotated[int, Field(strict=True, ge=1, le=1_000_000)]


Metric = Literal[
    "runs",
    "runs_per_day",
    "success_rate",
    "failure_rate",
    "no_op_rate",
    "p50_duration_seconds",
    "p90_duration_seconds",
    "tokens",
    "cost_usd",
]


class Evidence(ClosedModel):
    """Request an observed metric and optionally cite specific runs."""

    metric: Metric | None = None
    execution_ids: list[UUID] = Field(default_factory=list, max_length=25)

    @model_validator(mode="after")
    def references_required(self) -> "Evidence":
        """A claim must be verifiable."""
        if not self.metric and not self.execution_ids:
            raise ValueError("Reference a metric or at least one execution")
        return self


class VerifiedEvidence(Evidence):
    """Server result for the fixed baseline window."""

    start: datetime
    end: datetime
    runs: int
    value: float | None


Reason = Literal["excessive_cost", "run_timeouts", "iteration_limit", "run_frequency"]
Outcome = Literal[
    "lower_run_cost", "fewer_timeouts", "more_completed_runs", "adjust_run_frequency"
]


class ProposeFlowChange(FlowTarget):
    """Review material for a change at one exact configuration revision."""

    base_revision: Annotated[int, Field(strict=True, ge=1)]
    changes: RunSettings
    reason: str = Field(min_length=1, max_length=1000)
    evidence: Evidence
    expected_outcome: str = Field(min_length=1, max_length=1000)
    evaluation_window_days: Annotated[int, Field(strict=True, ge=1, le=90)]


class ReadFlowProposal(FlowTarget):
    """Read the stored proposal by its canonical SHA-256 digest."""

    digest: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]


class SettingChange(ClosedModel):
    """The stored numeric value before and after one proposed edit."""

    field: Literal["timeout_seconds", "max_budget", "max_iterations", "interval_every"]
    before: int | float | None
    after: int | float


class ProposalDocument(FlowTarget):
    """Immutable review content, with server-resolved scope and authorship."""

    version: Literal[1] = 1
    account_id: UUID
    proposer_user_id: UUID
    proposer_execution_id: UUID
    base_revision: int
    diff: list[SettingChange]
    interval_unit: Literal["minutes", "hours", "days"] | None
    reason: Reason
    evidence: Observation
    expected_outcome: Outcome
    evaluation_window_days: int
    # This version has no operation capable of changing access.
    access_changes: tuple[()] = ()


class FieldChange(ClosedModel):
    """A redacted, canonical change to one explicitly supported field."""

    field: str
    before: Any
    after: Any


class VerifiedProposal(FlowTarget):
    """Immutable version two document bound to its proposing flow."""

    version: Literal[2] = 2
    account_id: UUID
    proposer_user_id: UUID
    proposer_flow_id: UUID
    proposer_execution_id: UUID
    base_revision: int
    diff: list[FieldChange]
    requested_changes: dict[str, Any]
    interval_unit: str | None
    reason: str
    expected_outcome: str
    evidence: VerifiedEvidence
    evaluation_window_days: int
    access_changes: list[FieldChange]


class ProposalFeedback(ClosedModel):
    """Read earlier decisions belonging to this flow."""

    after: UUID | None = None
    limit: int = Field(default=10, ge=1, le=25)


class ProposalReceipt(ClosedModel):
    """The canonical document and its review identifier."""

    digest: str
    document: VerifiedProposal | ProposalDocument


class ProposalReview(ProposalReceipt):
    """The stored review with a fresh target revision for comparison."""

    current_revision: int


ReviewStatus = Literal["pending", "accepted", "rejected", "applied", "stale"]


class HumanProposalReview(ProposalReceipt):
    """Review document and durable human decision returned by the console API."""

    status: ReviewStatus
    current_revision: int | None = None
    source_name: str | None = None
    source_revision: int | None = None
    can_apply: bool = False
    samples: list[dict[str, Any]] = Field(default_factory=list)
    flow_name: str | None = None
    note: str | None
    created_at: datetime
    decided_at: datetime | None
    applied_revision: int | None


class ProposalPage(ClosedModel):
    """One bounded page of proposals visible to the operator."""

    proposals: list[HumanProposalReview]
    next_after: UUID | None


def _tool(name: str, description: str, request: type[ClosedModel]) -> dict[str, Any]:
    """Generate the catalog and wire schemas from the same request model."""
    arguments = create_model(
        request.__name__ + "Arguments", __base__=ClosedModel, request=(request, ...)
    )
    return dict(
        name=name,
        description=description,
        source="builtin",
        default_enabled=False,
        requires_tracker=False,
        required_tracker_types=[],
        schema=arguments.model_json_schema(),
    )


FLOW_DEFINITION_TOOLS = (
    _tool(
        "inspect_flows",
        "List flows in the operator-granted scope, or inspect one "
        "current redacted definition.",
        InspectFlows,
    ),
    _tool(
        "propose_flow_change",
        "Record a reviewable field-level flow change at an "
        "exact current base revision. Submission grants no authority to apply it.",
        ProposeFlowChange,
    ),
    _tool(
        "get_flow_change_proposal",
        "Read the original scoped change proposal by its digest, including its "
        "base revision and field-level diff.",
        ReadFlowProposal,
    ),
    _tool(
        "list_flow_executions",
        "List past runs and window aggregates. Omit flow_id for your own history.",
        FlowHistory,
    ),
    _tool(
        "get_flow_execution_summary",
        "Read a bounded execution summary and recorded delivery evidence.",
        ExecutionSummary,
    ),
    _tool(
        "list_flow_change_decisions",
        "Read your previous proposals, human decisions and measured follow-up.",
        ProposalFeedback,
    ),
)
