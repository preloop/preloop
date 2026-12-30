import uuid
from datetime import UTC, datetime
from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, computed_field

from preloop.schemas.delivery_report import ExecutionPullRequest
from preloop.schemas.gateway_usage import GatewayTokenUsage


class ExecutionModelUsage(BaseModel):
    """One model alias that served requests during an execution."""

    model_alias: str = Field(
        ..., description="Gateway model alias, e.g. 'openai/gpt-5'"
    )
    provider_name: Optional[str] = Field(
        None, description="Provider that served the requests, when recorded"
    )
    request_count: int = Field(
        0, description="Gateway requests this execution sent to that alias"
    )

    model_config = ConfigDict(from_attributes=True, protected_namespaces=())


class ExecutionResumeTotals(BaseModel):
    """Combined tokens and cost for a publishing execution and its repairs."""

    total_tokens: int = Field(0, description="Summed tokens across the resume chain")
    estimated_cost: Optional[float] = Field(
        0.0,
        description=(
            "Summed estimated cost across the resume chain. Null when a member "
            "spent gateway tokens that could not be priced, matching that "
            "member's own null (unknown, not free) cost."
        ),
    )

    model_config = ConfigDict(from_attributes=True)


class ExecutionModelProjection(BaseModel):
    """Recorded harness and models for an execution.

    Mixed into both the list and the detail response so "what ran this" is
    answerable without a second call. Usage supplies the serving model aliases;
    dispatch/routing supplies the selection. Missing facts stay None/empty.
    """

    agent_type: Optional[str] = Field(
        None, description="Execution's recorded harness; null when not recorded."
    )
    ai_model_id: Optional[uuid.UUID] = Field(
        None,
        description="Execution's recorded catalog model id; not the current flow model.",
    )
    model_alias: Optional[str] = Field(
        None,
        description=(
            "Alias of the model that served most of this execution's gateway "
            "requests, or the model identifier recorded at dispatch when no "
            "gateway usage exists. Null when neither was recorded."
        ),
    )
    provider_name: Optional[str] = Field(
        None, description="Provider behind ``model_alias``, when recorded"
    )
    models_used: List[ExecutionModelUsage] = Field(
        default_factory=list,
        description=(
            "Every distinct model alias this execution used with its request "
            "count, most used first."
        ),
    )
    token_usage: Optional[GatewayTokenUsage] = Field(
        None,
        description=(
            "Tokens this execution's gateway traffic consumed, split by "
            "direction and cache participation. Null when the run has no "
            "attributable gateway usage, which is not the same as zero."
        ),
    )
    cost_is_partial: bool = Field(
        False, description="The estimated subtotal excludes unpriced requests."
    )
    cost_withheld: bool = Field(
        False,
        exclude_if=lambda value: not value,
        description="Spend is restricted for this reader, regardless of pricing.",
    )
    cost_priced_at: Optional[datetime] = Field(
        None,
        description=(
            "When the usage rows behind ``estimated_cost`` were last priced "
            "or repriced. Null when the run has no attributable gateway usage."
        ),
    )
    resume_of: Optional[uuid.UUID] = Field(
        None,
        description=(
            "Publishing execution this repair resumes. Null when the row is "
            "not a review/CI resumption. Distinct from parent_execution_id "
            "(delegation)."
        ),
    )
    resume_totals: Optional[ExecutionResumeTotals] = Field(
        None,
        description=(
            "Summed total_tokens and estimated_cost for the publishing "
            "execution and every repair that points at it. Null when the "
            "execution is not part of a multi-turn resume chain or the "
            "caller lacks view_cost."
        ),
    )

    model_config = ConfigDict(from_attributes=True, protected_namespaces=())


class ExecutionCauseProjection(BaseModel):
    """The one name of a failed run's cause, for every place that shows it."""

    status: str
    failure_category: Optional[str] = None
    error_message: Optional[str] = None

    @computed_field(
        description=(
            "Why a failed execution failed, as Runs groups it: the "
            "failure_category, or the exact limit (limit_turns, limit_tokens, "
            "limit_spend, limit_budget, ...) when a limit stopped it. Null "
            "for an execution that did not fail."
        )
    )
    @property
    def failure_cause(self) -> Optional[str]:
        """Refine the stored category by the reason the error states."""
        from preloop.services.flow_failure_category import FAILURE_STATUSES
        from preloop.services.run_limits import cause_key

        if (self.status or "").upper() not in FAILURE_STATUSES:
            return None
        return cause_key(self.failure_category, self.error_message)


class ExecutionRunner(BaseModel):
    """Where an execution ran: a private CLI runner or Preloop hosted.

    Derived at read time from ``FlowExecution.runner_id`` and
    ``agent_session_reference`` ``runner:...`` forms. An absent runtime
    assignment is unknown until an executor actually starts.
    """

    kind: Literal["private", "hosted", "unknown"] = Field(
        ...,
        description=(
            "private when the run was leased to a self-hosted CLI runner; "
            "hosted when it used the built-in Preloop executor; "
            "unknown when no runtime assignment is recorded"
        ),
    )
    id: Optional[uuid.UUID] = Field(
        None,
        description="FlowRunner id when kind is private and a runner was assigned",
    )
    name: str = Field(
        ...,
        description='Display name. "Preloop hosted" when kind is hosted, or "This installation" on a self-hosted server.',
    )
    pool: Optional[str] = Field(
        None,
        description="Resolved runner pool string, when known",
    )

    model_config = ConfigDict(from_attributes=True)


class ExecutionRunnerSummary(BaseModel):
    """List-row runner: kind and name only."""

    kind: Literal["private", "hosted", "unknown"] = Field(
        ...,
        description="private for a CLI runner; hosted for built-in compute; unknown when unassigned",
    )
    name: str = Field(
        ...,
        description='Display name. "Preloop hosted" when kind is hosted, or "This installation" on a self-hosted server.',
    )

    model_config = ConfigDict(from_attributes=True)


def _unknown_runner() -> ExecutionRunner:
    return ExecutionRunner(kind="unknown", name="Not recorded")


def _unknown_runner_summary() -> ExecutionRunnerSummary:
    return ExecutionRunnerSummary(kind="unknown", name="Not recorded")


class ExecutionPark(BaseModel):
    """Why a ``WAITING_FOR_HUMAN`` execution is waiting, and until when.

    Projected onto the detail response so the console can render "waiting for
    <who> since <when>, expires <when>" without the page having to know how
    approvals are stored. A parked run holds no container and no runner: this
    is a governance object, not a spinner.
    """

    request_id: uuid.UUID = Field(..., description="The pending approval request")
    since: Optional[datetime] = Field(None, description="When the execution was parked")
    expires_at: Optional[datetime] = Field(
        None, description="When the approval window closes"
    )
    waiting_for: Optional[str] = Field(
        None,
        description=(
            "Who the run is waiting on: the approval route's name, which "
            "is the routing decision an operator actually made."
        ),
    )
    tool_name: Optional[str] = Field(
        None, description="The gated call that raised the question"
    )
    question: Optional[str] = Field(
        None, description="The question text, for ask_user requests"
    )

    model_config = ConfigDict(from_attributes=True)


# Base Pydantic model for FlowExecution attributes
class FlowExecutionBase(BaseModel):
    flow_id: uuid.UUID = Field(..., description="Foreign Key to Flows.id")
    trigger_event_id: Optional[str] = Field(
        None,
        description="Identifier for the specific event that triggered this execution",
    )
    trigger_event_details: Optional[Dict[str, Any]] = Field(
        None, description="A snapshot of the payload of the triggering event"
    )
    status: str = Field(
        "PENDING",
        description="Status of the execution (e.g., PENDING, RUNNING, SUCCEEDED, FAILED)",
    )
    start_time: datetime = Field(
        default_factory=lambda: datetime.now(UTC),
        description="Timestamp when the execution started",
    )
    end_time: Optional[datetime] = Field(
        None, description="Timestamp when the execution ended"
    )
    resolved_input_prompt: Optional[str] = Field(
        None, description="The full prompt after placeholder resolution"
    )
    model_output_summary: Optional[str] = Field(
        None,
        description="A concise summary of the AI model's final output or key findings",
    )
    actions_taken_summary: Optional[List[Dict[str, Any]]] = Field(
        None,
        description="A structured log of significant actions performed by the agent",
    )
    mcp_usage_logs: Optional[List[Dict[str, Any]]] = Field(
        None, description="Detailed log of each MCP tool call"
    )
    result: Optional[Dict[str, Any]] = Field(
        None,
        description=(
            "Structured result artifact reported by the agent "
            "(parsed /workspace/result.json, eval/observe runs)"
        ),
    )
    launch_requested_at: Optional[datetime] = None
    parked_at: Optional[datetime] = Field(
        None,
        description=(
            "When this execution was parked waiting for a human decision "
            "(status WAITING_FOR_HUMAN) or for the flows it started (status "
            "WAITING_FOR_CHILDREN). Cleared when the run is resumed."
        ),
    )
    park_expires_at: Optional[datetime] = Field(
        None,
        description=(
            "When the pending approval window closes, or when a run parked "
            "on its children is resumed anyway"
        ),
    )
    park_request_id: Optional[uuid.UUID] = Field(
        None,
        description=(
            "The approval request this execution is parked on, or the wait "
            "grouping the children it is parked on"
        ),
    )
    stop_requested_at: Optional[datetime] = None
    stop_reason: Optional[str] = None
    stop_source: Optional[str] = None
    stop_confirmed_at: Optional[datetime] = None
    agent_session_reference: Optional[str] = Field(
        None,
        description="Reference to agent session (e.g., session ID, K8s job ID, container ID, process ID)",
    )
    error_message: Optional[str] = Field(
        None, description="Error message if the execution failed"
    )
    failure_category: Optional[str] = Field(
        None,
        description=(
            "Coarse machine-readable reason a terminal execution did not "
            "succeed: one of runner_conflict, runner_error, launch_payload_too_large, model_transient, "
            "model_auth, provider_billing, model_quota (legacy, superseded "
            "by provider_billing), budget_exceeded, default_limit_reached "
            "(a default per-execution ceiling the flow did not set), "
            "repeated_upstream_failure (the gateway stopped a run whose "
            "model calls kept failing identically), model_config, "
            "context_truncated_suspected, no_confirmation, agent_no_progress, publication_missing, "
            "publication_failed (the code host refused the push of a "
            "committed change), "
            "result_schema_invalid (result.json does not match the flow "
            "result schema), result_selection_failed (the agent's answer "
            "arrived but Preloop could not select the result from it), "
            "review_binding_mismatch (a read-only review "
            "result names another revision than the admitted one), "
            "review_degenerate (a review has no usable narrative), "
            "review_not_posted (the review ran but was not found on the pull "
            "request), "
            "review_not_inspected (no command read the bound change), "
            "setup_failed, repository_access (git refused the "
            "repository credential), "
            "verification_failed, verification_blocked, tool_error, "
            "agent_error, model_stream_idle (timed out while the model "
            "stream was silent), approval_denied, approval_timeout, "
            "approval_unavailable (an approval-required rule could not pause "
            "the run), hook_binding_invalid (the native hook credential "
            "was refused before launch), resume_failed (a parked run could not be continued), "
            "gateway_bypassed (a private-runner host CLI made no "
            "request through the Preloop gateway), timeout, cancelled, "
            "flow_config, agent_reported_failure, agent_tool_loop, orchestrator_error, "
            "execution_error, model_policy, runner_unavailable, ci_authorization, "
            "precheck_failed (the flow's pre-check could not read the "
            "tracker, so the agent was not started); "
            "unknown is a legacy value. "
            "Null for successful or still-running executions, and "
            "for executions that predate this field."
        ),
    )
    result_schema_validation: Optional[Dict[str, Any]] = Field(
        None,
        description=(
            "Outcome of checking result.json against the flow result schema "
            "at capture: {valid, errors: [{path, message}], error_count}. "
            "Null when the flow sets no schema, the check is off, or the "
            "flow is a CRA preset with its own validator."
        ),
    )
    queued_reason: Optional[str] = Field(
        None,
        description=(
            "Why a PENDING execution has not been admitted yet: "
            "account_concurrency_cap when the account already has its "
            "maximum number of executions running. Cleared when the "
            "execution is claimed; null for every other row."
        ),
    )
    routing_reason: Optional[str] = Field(
        None,
        description=(
            "Why a harness-routed run (agent_config.harness) is waiting, "
            "failed or fell back: no_runner_with_harness, harness_signed_out, "
            "harness_disabled, model_not_available, runner_offline, runner_asleep, "
            "owner_has_no_runner, queue_timeout, fell_back_to_server. Null "
            "once a runner took the run and for every other execution."
        ),
    )
    billing_mode: Optional[str] = Field(
        None,
        description=(
            "How the model usage of this run is billed: seat (the runner "
            "user's own Copilot or Cursor seat, not metered by the gateway), "
            "metered or unknown. Null for gateway runs."
        ),
    )
    retry_of_execution_id: Optional[uuid.UUID] = Field(
        None, description="ID of the original execution if this is a retry"
    )
    batch_id: Optional[uuid.UUID] = Field(
        None,
        description="Shared ID linking executions created by one matrix/batch trigger",
    )
    parent_execution_id: Optional[uuid.UUID] = Field(
        None,
        description=(
            "Execution that directly started this one (the delegation tree "
            "edge). Null for a root run and for executions created before "
            "lineage was recorded."
        ),
    )
    root_execution_id: Optional[uuid.UUID] = Field(
        None,
        description=(
            "First execution of this lineage. Null on the root itself and "
            "on executions created before lineage was recorded. The whole "
            "tree is the root row matched by its own id plus rows whose "
            "root_execution_id points at that root."
        ),
    )
    delegation_depth: int = Field(
        0,
        description=(
            "Distance from the root of the lineage: 0 for a root run, 1 for "
            "a direct child, and so on. Existing rows backfilled by the "
            "migration read back as 0."
        ),
    )
    tool_calls_count: Optional[int] = Field(
        0, description="Total number of tool/MCP calls made during execution"
    )
    total_tokens: Optional[int] = Field(
        0, description="Total tokens used (input + output) during execution"
    )
    estimated_cost: Optional[float] = Field(
        0.0, description="Estimated cost in USD for this execution"
    )

    model_config = ConfigDict(from_attributes=True)


# Pydantic model for creating a FlowExecution (API input - likely internal)
class FlowExecutionCreate(FlowExecutionBase):
    # Internal creation only; public triggers never accept these fields.
    ci_principal_id: Optional[uuid.UUID] = None
    initiating_ci_key_id: Optional[uuid.UUID] = None
    ci_review_binding: Optional[Dict[str, Any]] = None


# Pydantic model for updating a FlowExecution (API input - likely internal for status changes)
class FlowExecutionUpdate(BaseModel):
    status: Optional[str] = None
    end_time: Optional[datetime] = None
    resolved_input_prompt: Optional[str] = None
    model_output_summary: Optional[str] = None
    actions_taken_summary: Optional[List[Dict[str, Any]]] = None
    mcp_usage_logs: Optional[List[Dict[str, Any]]] = None
    result: Optional[Dict[str, Any]] = None
    agent_session_reference: Optional[str] = None
    error_message: Optional[str] = None
    failure_category: Optional[str] = None
    result_schema_validation: Optional[Dict[str, Any]] = None
    tool_calls_count: Optional[int] = None
    total_tokens: Optional[int] = None
    estimated_cost: Optional[float] = None


# Pydantic model for representing a FlowExecution in API responses (includes DB fields)
class ExecutionFollowUp(BaseModel):
    """A repair execution linked from its publishing execution."""

    id: uuid.UUID
    status: str
    start_time: datetime


class ExecutionContinuationNavigation(BaseModel):
    """Navigation shared by a publisher and its review/CI continuations."""

    original_execution_id: uuid.UUID
    issue_url: Optional[str] = None
    pr_url: Optional[str] = None
    follow_ups: List[ExecutionFollowUp] = Field(default_factory=list)
    follow_ups_truncated: bool = False


class ExecutionUpstreamProvider(BaseModel):
    """One OpenRouter upstream provider and the requests it served."""

    provider: str
    request_count: int


class ExecutionUpstreamRoute(BaseModel):
    """Which upstream providers served an OpenRouter-routed execution."""

    upstream_providers: List[ExecutionUpstreamProvider] = Field(default_factory=list)
    final_answer_upstream_provider: Optional[str] = Field(
        None, description="Upstream provider of the last request that ended with stop."
    )
    upstream_provider_pinned: bool = False
    upstream_hint: Optional[str] = Field(
        None,
        description=(
            "One sentence added to a native-result failure on an unpinned or "
            "multi-provider OpenRouter route."
        ),
    )


class ExecutionEffectiveRequest(BaseModel):
    """Controls that reached the model provider, grouped across requests."""

    model: Optional[str] = None
    provider: Optional[str] = None
    reasoning_effort: Optional[str] = Field(
        None,
        description=(
            "Reasoning effort sent to the provider; null when none was sent "
            "and the provider used its own default."
        ),
    )
    max_output_tokens: Optional[int] = None
    request_count: int
    upstream_parameters: Optional[Dict[str, Any]] = None
    upstream_provider: Optional[str] = None


class ForwardedCIEventReceipt(BaseModel):
    """Delivery or re-admission of a CI event forwarded to this execution."""

    note_id: str
    state: Literal[
        "pending",
        "claimed",
        "delivered",
        "acknowledged",
        "cancelled",
        "expired",
        "failed",
        "undeliverable",
        "re_admitted",
        "skipped",
    ]
    delivery_channel: Optional[str] = None
    delivered_at: Optional[datetime] = None
    execution_id: Optional[uuid.UUID] = Field(
        None,
        description="Execution created when the original target ended without delivery.",
    )
    reason: Optional[str] = Field(None, description="Why re-admission was skipped.")


class FlowExecutionResponse(
    FlowExecutionBase, ExecutionCauseProjection, ExecutionModelProjection
):
    native_review_recoverable: bool = False
    paused_project_revision: int | None = None
    refinalization: Optional[Dict[str, Any]] = Field(
        None,
        description="Controller audit mark: when and by whom this stored review was re-finalized.",
    )
    pull_request: Optional[ExecutionPullRequest] = None
    runtime_session_id: Optional[str] = Field(
        None, description="Runtime tracking session for persistent Agent Control runs."
    )
    forwarded_ci_events: list[ForwardedCIEventReceipt] = Field(
        default_factory=list,
        description="Recent CI failures forwarded to this execution, newest first.",
    )
    id: uuid.UUID
    created_at: datetime
    updated_at: datetime
    flow_revision: Optional[int] = Field(
        None,
        description=(
            "The flow's configuration revision when this execution was "
            "created. Null for executions created before revisions existed."
        ),
    )

    # Include flow name for display purposes
    flow_name: Optional[str] = None
    continuation_navigation: Optional[ExecutionContinuationNavigation] = None
    upstream_route: Optional[ExecutionUpstreamRoute] = Field(
        None,
        description=(
            "Upstream providers recorded for this execution's model requests. "
            "Set on the execution detail read; null in lists."
        ),
    )
    effective_requests: Optional[List[ExecutionEffectiveRequest]] = Field(
        None,
        description=(
            "What reached the model provider for this execution's recorded "
            "requests (model, reasoning effort, output cap), grouped. Set on "
            "the execution detail read; null in lists."
        ),
    )
    park: Optional[ExecutionPark] = Field(
        None,
        description=(
            "Present while the execution is parked on a human decision "
            "(status WAITING_FOR_HUMAN)."
        ),
    )
    resume_execution_id: Optional[uuid.UUID] = Field(
        None,
        description=(
            "The execution that continued this one after it parked (on an "
            "approval or on its child runs). Null when it never resumed."
        ),
    )
    runner: ExecutionRunner = Field(
        default_factory=_unknown_runner,
        description=(
            "Where this execution ran. Hosted when the built-in executor "
            "ran it; private when a self-hosted CLI runner did; unknown until assigned."
        ),
    )
    platform_review: Optional[Dict[str, Any]] = Field(
        None,
        description=(
            "What Preloop posted on the pull request for a read-only review "
            "flow with platform_review on: the publication record, plus "
            "pull_request_url, review_url and commit_url built from the "
            "execution's own binding. readback_check names the last "
            "comparison that failed. It can stay set when a later attempt "
            "fails for another reason while that read-back is still owed, "
            "and is null once the publication is posted or no read-back has "
            "failed. review is incomplete when the reviewer reported that it "
            "could not finish and what it found was posted as a comment "
            "marked as incomplete: not a review, so status is not posted. "
            "Null without the opt-in."
        ),
    )

    @computed_field(
        description=(
            "The limit that stopped a failed execution: key, label, the flow "
            "setting that holds it (null when it is not a setting of the "
            "flow), the allowed value when recorded, and whether that value "
            "is the instance default. Null when no limit was involved."
        )
    )
    @property
    def stop_limit(self) -> Optional[Dict[str, Any]]:
        """Name the limit from the stored refusal, never by guessing."""
        from preloop.services.flow_failure_category import FAILURE_STATUSES
        from preloop.services.run_limits import describe_limit

        if (self.status or "").upper() not in FAILURE_STATUSES:
            return None
        return describe_limit(self.failure_category, self.error_message)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def precheck(self) -> Optional[Dict[str, Any]]:
        """The flow pre-check's decision document for this execution (#2541).

        Read from ``trigger_event_details.payload.precheck``: the matched
        items a run was started with, the summary and fold count of a
        ``SKIPPED`` execution, or the error of a pre-check that failed. Null
        when no pre-check was evaluated.
        """
        details = self.trigger_event_details
        payload = details.get("payload") if isinstance(details, dict) else None
        document = payload.get("precheck") if isinstance(payload, dict) else None
        return document if isinstance(document, dict) else None

    # Example of how to include related data if needed
    # flow: Optional[FlowResponse] = None # Assuming a FlowResponse Pydantic schema exists


ExecutionRetryKind = Literal["ordinary", "manual_repair", "blocked"]


class FlowExecutionListResponse(ExecutionCauseProjection, ExecutionModelProjection):
    """Lightweight flow execution row for list views."""

    id: uuid.UUID
    flow_id: uuid.UUID
    status: str
    start_time: datetime
    end_time: Optional[datetime] = None
    error_message: Optional[str] = None
    repair_stop_reason: Optional[str] = None
    retry_kind: ExecutionRetryKind | None = None
    park_resume_of: Optional[uuid.UUID] = Field(
        None, description="ID of the paused execution this run continued."
    )
    failure_category: Optional[str] = Field(
        None,
        description=(
            "Coarse machine-readable failure class for terminal executions "
            "(runner_conflict, model_transient, agent_error, ...). Null when "
            "the execution succeeded, is still running, or predates the field."
        ),
    )
    queued_reason: Optional[str] = Field(
        None,
        description=(
            "Why a PENDING execution has not been admitted yet "
            "(account_concurrency_cap). Null for every other row."
        ),
    )
    routing_reason: Optional[str] = Field(
        None,
        description=(
            "Why a harness-routed run (agent_config.harness) is waiting, "
            "failed or fell back: no_runner_with_harness, harness_signed_out, "
            "harness_disabled, model_not_available, runner_offline, runner_asleep, "
            "owner_has_no_runner, queue_timeout, fell_back_to_server. Null "
            "once a runner took the run and for every other execution."
        ),
    )
    billing_mode: Optional[str] = Field(
        None,
        description=(
            "How the model usage of this run is billed: seat (the runner "
            "user's own Copilot or Cursor seat, not metered by the gateway), "
            "metered or unknown. Null for gateway runs."
        ),
    )
    retry_of_execution_id: Optional[uuid.UUID] = None
    parent_execution_id: Optional[uuid.UUID] = Field(
        None, description="Execution that directly started this run; null for a root."
    )
    root_execution_id: Optional[uuid.UUID] = Field(
        None, description="First execution of this lineage; null on the root itself."
    )
    delegation_depth: int = Field(
        0, description="Distance from the lineage root; 0 for roots and existing rows."
    )
    batch_id: Optional[uuid.UUID] = None
    tool_calls_count: Optional[int] = 0
    total_tokens: Optional[int] = 0
    estimated_cost: Optional[float] = 0.0
    created_at: datetime
    updated_at: datetime
    flow_name: Optional[str] = None
    parked_at: Optional[datetime] = Field(
        None,
        description=(
            "When this execution was parked waiting for a human decision "
            "(status WAITING_FOR_HUMAN). Null for every other row."
        ),
    )
    park_expires_at: Optional[datetime] = Field(
        None, description="When the pending approval window closes"
    )
    trigger_subject: Optional[str] = Field(
        None,
        description=(
            "Short human-readable description of what triggered this "
            "execution, e.g. 'preloop/preloop #78 · Pull Request Updated · "
            "5167595c'. Null for executions created before subjects were "
            "recorded, or where no identifying detail could be derived."
        ),
    )
    trigger_subject_url: Optional[str] = Field(
        None,
        description=(
            "Link to the resource that triggered this execution (e.g. the "
            "pull request or merge request), when the trigger payload "
            "carries one."
        ),
    )
    trigger_subject_ci: Optional[str] = Field(
        None,
        description=(
            "Human-readable CI provider that dispatched this execution (e.g. "
            "'GitHub Actions'), when a CI job triggered it with a 'ci' "
            "provenance block. Null for runs a person or webhook started."
        ),
    )
    trigger_subject_ci_url: Optional[str] = Field(
        None,
        description=(
            "Link to the CI run that dispatched this execution, when the CI "
            "provenance block carries a run URL."
        ),
    )
    runner: ExecutionRunnerSummary = Field(
        default_factory=_unknown_runner_summary,
        description=(
            "Where this execution ran. List rows carry kind and name; "
            "detail adds id and pool."
        ),
    )
    precheck_decision: Optional[str] = Field(
        None,
        description=(
            "The flow pre-check's decision for this row: run, skip or fail. "
            "Null when no pre-check was evaluated."
        ),
    )
    precheck_reason: Optional[str] = Field(
        None,
        description="Why a SKIPPED row skipped: nothing_to_do, unchanged or held.",
    )
    precheck_skip_count: Optional[int] = Field(
        None,
        description=(
            "How many consecutive skips with the same reason this SKIPPED row "
            "folds. Null on every other row."
        ),
    )
    precheck_first_skipped_at: Optional[datetime] = Field(
        None, description="First skip folded into this SKIPPED row."
    )
    precheck_last_skipped_at: Optional[datetime] = Field(
        None, description="Latest skip folded into this SKIPPED row."
    )
    precheck_summary: Optional[str] = Field(
        None,
        description=(
            "The pre-check's one-line summary of a SKIPPED row. Null on rows that ran."
        ),
    )

    model_config = ConfigDict(from_attributes=True)


# Schema for FlowExecution as stored in DB (identical to Response for now)
class FlowExecutionInDB(FlowExecutionResponse):
    pass


# --- Matrix / batch fan-out schemas ---


class FlowMatrixEntry(BaseModel):
    """One cell of a matrix trigger. Empty entry means 'flow defaults'."""

    agent_type: Optional[str] = Field(
        None,
        description="Agent harness override (e.g. 'opencode'); None = flow default",
    )
    ai_model_id: Optional[uuid.UUID] = Field(
        None, description="AI model override; None = flow default"
    )

    model_config = ConfigDict(extra="forbid")


class BatchExecutionRef(BaseModel):
    """Per-cell execution reference in a batch trigger response."""

    index: int
    # Both keys are provided on purpose: "id" matches the existing single
    # trigger response, "execution_id" matches the webhook trigger response
    # shape (see fix/webhook-trigger-execution-id).
    id: uuid.UUID
    execution_id: uuid.UUID
    status: str
    agent_type: Optional[str] = None
    ai_model_id: Optional[uuid.UUID] = None


class BatchTriggerResponse(BaseModel):
    """Response for a trigger request that carried a matrix."""

    batch_id: uuid.UUID
    flow_id: uuid.UUID
    executions: List[BatchExecutionRef]


class BatchRollup(BaseModel):
    """Aggregate metrics over the executions of one batch."""

    total: int
    by_status: Dict[str, int]
    completed: int = Field(
        0, description="Executions in a terminal state (succeeded/failed/etc.)"
    )
    # Older readers accept omitted totals but reject explicit nulls.
    total_tokens: int | None = Field(
        None,
        exclude_if=lambda value: value is None,
        description="Omitted when usage is withheld.",
    )
    total_estimated_cost: float | None = Field(
        None,
        exclude_if=lambda value: value is None,
        description="Reported subtotal. Omitted when withheld or wholly unknown.",
    )
    total_tool_calls: int = 0


class BatchExecutionListItem(FlowExecutionListResponse):
    """Execution row in a batch listing, annotated with its matrix cell."""

    matrix: Optional[Dict[str, Any]] = Field(
        None,
        description="Matrix cell overrides this execution was created with "
        "(index, agent_type, ai_model_id)",
    )


class BatchExecutionsResponse(BaseModel):
    """Executions of one batch plus a status/cost/token rollup."""

    batch_id: uuid.UUID
    flow_id: uuid.UUID
    rollup: BatchRollup
    executions: List[BatchExecutionListItem]


# --- Delegation tree schemas (#634) ---


class ExecutionTreeNode(FlowExecutionListResponse):
    """One execution in a delegation tree, as the console draws the row.

    A list row plus the two things only a tree knows: who started it
    (``parent_execution_id``, already on the list row) and what it was asked
    to do (``label``).
    """

    label: Optional[str] = Field(
        None,
        description=(
            "Label the caller passed to run_flow for this child, e.g. "
            "'lint the diff'. Null on a run that was not delegated and on a "
            "delegation that passed no label."
        ),
    )
    stop_reason: Optional[str] = Field(
        None,
        description=(
            "Why this execution was stopped, when something other than the "
            "run itself ended it: an account kill switch, or the stop of the "
            "execution that started it. Null for every row nobody stopped, "
            "which lets the tree show which children a parent's stop ended "
            "and which had finished on their own."
        ),
    )


class ExecutionTreeResponse(BaseModel):
    """One execution's subtree plus the rollup over it.

    ``execution`` is the run that was asked about and its rollup fields are
    its own; ``rollup`` covers the descendants only. The two are deliberately
    never added together: "this run cost X, the work it delegated cost Y" is
    the question the tree exists to answer, and one number would hide it.
    """

    execution_id: uuid.UUID = Field(..., description="The execution asked about")
    root_execution_id: uuid.UUID = Field(
        ...,
        description=(
            "Root of the lineage this execution belongs to; the execution's "
            "own id when it is the root."
        ),
    )
    execution: ExecutionTreeNode = Field(
        ..., description="The execution asked about, with its own cost and tokens"
    )
    executions: List[ExecutionTreeNode] = Field(
        default_factory=list,
        description=(
            "Every descendant of this execution, parents before children. "
            "Empty for the overwhelming majority of runs, which delegate "
            "nothing."
        ),
    )
    rollup: BatchRollup = Field(
        ...,
        description=(
            "Status counts, tokens, tool calls and estimated cost summed over "
            "the descendants, in the same shape the batch listing uses. "
            "Excludes the execution itself."
        ),
    )
    truncated: bool = Field(
        False,
        description=(
            "True when the lineage holds more executions than one read "
            "returns, so the tree and the rollup are partial."
        ),
    )


# Pydantic model for sending commands to a flow execution
class FlowExecutionCommand(BaseModel):
    command: str = Field(..., description="Command to send (e.g., 'stop', 'pause')")
    payload: Optional[Dict[str, Any]] = Field(
        None, description="Optional payload for the command"
    )
