import uuid
from datetime import UTC, datetime
from typing import Optional

from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    LargeBinary,
    Numeric,
    String,
    Text,
)
from sqlalchemy import case, event, func, select
from sqlalchemy import false as sa_false
from sqlalchemy import text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import (
    Mapped,
    column_property,
    deferred,
    query_expression,
    relationship,
)

from preloop.models.db.encrypted_types import SecretFieldsJSON

from .base import Base
from .flow import Flow

#: SQL for the resume chain root a repair turn stores in its trigger payload.
#: Spelled with ``->``/``->>`` and literal keys (not SQLAlchemy's JSONB
#: subscript with bound keys) so it is textually the expression that
#: ``ix_flow_execution_resume_root`` indexes: an expression index is only used
#: for a query that repeats its expression exactly. Keep it in sync with
#: alembic revision ``20261003_resume_root_idx``.
RESUME_ROOT_SQL = (
    "((flow_execution.trigger_event_details -> '_resume') ->> 'resume_root')"
)
# The same expression unqualified, as an index definition spells it.
_RESUME_ROOT_INDEX_SQL = "((trigger_event_details -> '_resume') ->> 'resume_root')"

# Reserved key under which the compact, human-readable execution subject is
# stored inside FlowExecution.trigger_event_details. Defined here (rather than
# alongside the extraction logic in preloop.sync.event_normalizer) so the CRUD
# layer can project it without models depending on sync.
TRIGGER_SUBJECT_KEY = "_subject"

# Reserved key under which per-cell matrix overrides are stored inside
# FlowExecution.trigger_event_details when an execution was created as part of
# a matrix/batch trigger. Shape:
# {"batch_id": str, "index": int, "agent_type": str?, "ai_model_id": str?}
# Keeping the overrides on the execution makes each cell self-describing (the
# orchestrator applies them without any flow mutation) and lets retries of a
# single cell keep their overrides for free.
MATRIX_OVERRIDES_KEY = "_matrix"

# Reserved key under which a delegated child records the call that created it
# inside FlowExecution.trigger_event_details. Shape:
# {"parent_execution_id", "root_execution_id", "parent_flow_id",
#  "parent_flow_name", "depth", "label"?, "timeout_seconds"?,
#  "correlation_id"?}. Written by preloop.services.flow_delegation_call and
# restated here (rather than imported from it) so the CRUD layer can project
# the label out of the payload without models depending on services; a test
# asserts the two spellings agree.
DELEGATION_DETAILS_KEY = "delegation"

# Reserved key under which a parent that an operator stopped records the
# coverage its delegation tree had reached at that moment inside
# FlowExecution.trigger_event_details. Shape (schema_version 2):
# {"schema_version": 2, "decision", "stopped_at", "children_total",
#  "counts": {"completed", "finished", "stopped", "finished_first",
#  "left_running"}, "children", "children_truncated", "tree_cost_usd",
#  "own_cost_usd", "truncated"}. ``completed`` is SUCCEEDED children;
# ``finished`` is any other already-terminal child. Written only by
# preloop.services.flow_tree_stop when the stop cascades into the children
# (#689); never accepted from a trigger body, which is why it is in
# RESERVED_TRIGGER_KEYS.
STOP_COVERAGE_KEY = "_stop_coverage"

# Reserved key under which the controller records the model/harness chosen
# for one execution (matched routing rule or the flow default). Written only
# by the controller after validating account-owned models. Never accepted
# from webhook bodies, tracker payloads, or an unvalidated trigger body.
# Shape: {"schema_version": 1, "ai_model_id", "agent_type", "source",
# "rule_id"?, "label_snapshot", "reason"}.
# Optional "executed" records dispatch facts after a runner lease or hosted
# fallback: {"agent_type", "ai_model_id", "model_identifier"}. This preserves
# the admission decision while reporting the selection that was dispatched.
ROUTING_RECORD_KEY = "_model_routing"

# Controller-owned opt-out, independent of the selected model and matrix.
SUMMARY_SNAPSHOT = "_disable_session_summaries"

# Reserved key under which a persistent Agent Control execution binds the
# dispatched command. Shape: {"command_id", "managed_agent_id",
# "runtime_session_id"?, "history_session_id"?}. Written by
# AgentControlExecutor after dispatch; never accepted from a trigger body.
AGENT_CONTROL_BINDING_KEY = "_agent_control"


def resolve_matrix_agent_selection(
    trigger_event_details: Optional[dict],
    *,
    flow_agent_type: Optional[str] = None,
    flow_ai_model_id: Optional[str] = None,
) -> tuple[Optional[str], Optional[str]]:
    """Effective ``(agent_type, ai_model_id)`` for one execution.

    Matrix cells persist their overrides under ``MATRIX_OVERRIDES_KEY`` in
    ``trigger_event_details``. Every code path that (re)builds an agent
    executor for an execution MUST resolve the agent type through this helper
    (initial run, resume, monitor, recovery) — otherwise an interrupted matrix
    cell would be inspected with the flow-default harness, whose session
    references are not compatible with the cell's actual harness.
    """
    overrides = (trigger_event_details or {}).get(MATRIX_OVERRIDES_KEY) or {}
    return (
        overrides.get("agent_type") or flow_agent_type,
        overrides.get("ai_model_id") or flow_ai_model_id,
    )


def resolve_execution_agent_selection(
    trigger_event_details: Optional[dict],
    *,
    flow_agent_type: Optional[str] = None,
    flow_ai_model_id: Optional[str] = None,
) -> tuple[Optional[str], Optional[str]]:
    """Effective ``(agent_type, ai_model_id)`` including flow routing records.

    Authorized matrix cells still win (eval fan-out is not production
    routing). Otherwise a controller-written ``ROUTING_RECORD_KEY`` pins the
    model and harness for retries and native continuation. Flow defaults are
    used when neither reserved key is present.
    """
    details = trigger_event_details or {}
    overrides = details.get(MATRIX_OVERRIDES_KEY) or {}
    if (
        isinstance(overrides, dict)
        and "agent_type" in overrides
        and "ai_model_id" in overrides
    ):
        return overrides["agent_type"], overrides["ai_model_id"]
    if isinstance(overrides, dict) and (
        overrides.get("agent_type") or overrides.get("ai_model_id")
    ):
        return resolve_matrix_agent_selection(
            details,
            flow_agent_type=flow_agent_type,
            flow_ai_model_id=flow_ai_model_id,
        )
    routing = details.get(ROUTING_RECORD_KEY) or {}
    if isinstance(routing, dict) and (
        routing.get("agent_type") or routing.get("ai_model_id")
    ):
        return (
            routing.get("agent_type"),
            routing.get("ai_model_id"),
        )
    return (flow_agent_type, flow_ai_model_id)


class AgentImagePullFailure(Base):
    """Last failed cold pull for a daemon and image, shared by its waiters."""

    __tablename__ = "agent_image_pull_failure"
    generation = Column(UUID(as_uuid=True), nullable=False)
    reason = Column(String(1024), nullable=False)


class FlowExecution(Base):
    __tablename__ = "flow_execution"
    __table_args__ = (
        Index("uq_flow_execution_flow_id_id", "flow_id", "id", unique=True),
        # Backward scans satisfy default start_time DESC, id DESC pagination.
        Index("ix_flow_execution_start_time_id", "start_time", "id"),
        # Account-scoped retention looks up old executions through their flows.
        Index("ix_flow_execution_flow_created", "flow_id", "created_at"),
        # Grouped run reads (work_09): by cause and by flow inside a start
        # window, members newest first.
        Index(
            "ix_flow_execution_cause_start_id", "failure_category", "start_time", "id"
        ),
        Index("ix_flow_execution_flow_start_id", "flow_id", "start_time", "id"),
        # Failure monitoring orders by completion and counts recent endings.
        # PostgreSQL needs the explicit NULLS LAST order to avoid a sort.
        Index(
            "ix_flow_execution_status_completion",
            "status",
            text("end_time DESC NULLS LAST"),
            text("id DESC"),
        ).ddl_if(dialect="postgresql"),
        # Resume chain members (repair turns only), for the chain cost rollup
        # on the executions list. Created by 20261003_resume_root_idx;
        # declared here so autogenerate does not propose dropping it.
        Index(
            "ix_flow_execution_resume_root",
            text(_RESUME_ROOT_INDEX_SQL),
            postgresql_where=text(f"{_RESUME_ROOT_INDEX_SQL} IS NOT NULL"),
        ),
    )

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    ci_principal_id = Column(
        UUID(as_uuid=True),
        ForeignKey("ci_principal.id", deferrable=True, initially="IMMEDIATE"),
        nullable=True,
        index=True,
    )
    initiating_ci_key_id = Column(
        UUID(as_uuid=True),
        ForeignKey("api_key.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    ci_review_binding = Column(JSONB, nullable=True)
    flow_id = Column(
        UUID(as_uuid=True),
        ForeignKey("flow.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    trigger_event_id = Column(
        String, nullable=True, index=True
    )  # From StandardizedNatsEvent.event_id
    trigger_event_details = Column(
        JSONB, nullable=True
    )  # Snapshot of StandardizedNatsEvent.data or full event
    status = Column(
        String, nullable=False, default="PENDING", index=True
    )  # PENDING, INITIALIZING, RUNNING, etc.
    start_time = Column(
        DateTime, default=lambda: datetime.now(UTC), nullable=False, index=True
    )
    end_time = Column(DateTime, nullable=True)
    resolved_input_prompt = Column(Text, nullable=True)
    model_output_summary = Column(Text, nullable=True)
    actions_taken_summary = Column(
        JSONB, nullable=True
    )  # Structured log of agent actions
    mcp_usage_logs = Column(JSONB, nullable=True)  # Detailed log of MCP tool calls
    # Structured result artifact reported by the agent (eval/observe runs):
    # the parsed contents of /workspace/result.json captured by the runner
    # after the agent finishes. First-class alternative to scraping logs.
    result = Column(JSONB, nullable=True)
    credential_fingerprints = Column(
        SecretFieldsJSON("legacy_fingerprints", jsonb=True), nullable=True
    )
    # Evidence pack (tar.gz of /workspace/evidence) captured by the runner for
    # audit-style flows. Size-capped at capture time
    # (MAX_EVIDENCE_ARCHIVE_BYTES); served by
    # GET /flows/executions/{id}/evidence. Deliberately NOT exposed on the
    # execution response schemas.
    evidence_archive = Column(LargeBinary, nullable=True)
    # Availability/retention receipt for captured evidence. Small JSON so a
    # release consumer can distinguish available / missing / expired / failed
    # without downloading the pack. The legal_hold field it carries is the
    # artifact's own flag, not a storage-layer object-lock claim.
    evidence_receipt = Column(JSONB, nullable=True)
    # Capture-time result schema outcome (#868): {"valid", "errors",
    # "error_count"}; null when the flow sets no schema or it was exempt.
    result_schema_validation = Column(JSONB, nullable=True)
    # Controller-written startup receipt for a hosted read-only review:
    # admitted commit, pinned checkout verified, setup completed, agent
    # started, and later whether the read lease was revoked. Reserved
    # _phases/_completion members retain controller observations separately
    # from agent-authored results, including for executions without a checkout.
    startup_receipt = Column(JSONB, nullable=True)
    # Derived legal-hold enforcement flag. The account-visible record (actor,
    # reason, release) is a legal_hold row; this column is what the retention
    # purge tests, in the same transaction, so a batch DELETE stays a single
    # table query. A hold here also covers this execution's evidence packs.
    legal_hold = Column(
        Boolean, nullable=False, server_default=sa_false(), default=False, index=True
    )
    # Workspace snapshot (tar.gz of /workspace, .git included) captured by the
    # runner on every terminal path so work that was never pushed survives the
    # container. Size-capped at capture time
    # (settings.workspace_snapshot_max_bytes); served by
    # GET /flows/executions/{id}/workspace, restored on a correlated resume,
    # and reaped by the workspace janitor after
    # settings.workspace_snapshot_ttl_hours. Deliberately NOT exposed on the
    # execution response schemas.
    workspace_snapshot = Column(LargeBinary, nullable=True)
    execution_logs = Column(
        JSONB, nullable=True
    )  # Full execution logs (array of log messages)
    runtime_attempt_id = Column(UUID(as_uuid=True), nullable=True)
    runtime_launch_name = Column(String(80), nullable=True)
    # Trusted controller state. Never merge agent output or webhook data here.
    monitor_config = deferred(Column(JSONB, nullable=True))
    external_effect_claimed_at = Column(DateTime(timezone=True), nullable=True)
    terminal_effects_claimed_at = Column(DateTime(timezone=True), nullable=True)
    agent_session_reference = Column(
        String, nullable=True
    )  # e.g., agent session ID, K8s job ID, Docker container ID, process ID
    # Durable emergency-stop intent survives worker restarts and scope recovery.
    launch_requested_at = Column(DateTime(timezone=True), nullable=True)
    stop_requested_at = Column(DateTime(timezone=True), nullable=True)
    stop_reason = Column(String(500), nullable=True)
    stop_source = Column(String(32), nullable=True)
    stop_confirmed_at = Column(DateTime(timezone=True), nullable=True)
    # Native CLI agent session (OpenCode/Codex) captured from the container
    # log stream via the PRELOOP_AGENT_SESSION marker:
    # {"agent_type": "opencode", "session_id": "ses_..."}. A correlated
    # PR-comment resume hands it back to the agent script so it can restore
    # the packed session storage and invoke the CLI resume flag. Deliberately
    # NOT exposed on the execution response schemas.
    cli_session = Column(JSONB, nullable=True)
    # Park state (status WAITING_FOR_HUMAN or WAITING_FOR_CHILDREN). An
    # execution that raised a question a human has not answered yet, or that
    # is waiting for the flows it started with run_flow, holds no container,
    # no runner and no worker: it is parked, and the decision (or the last
    # child finishing) resumes it as a new execution that natively continues
    # this one's agent session.
    #
    # park_request_id is written by a different process from the orchestrator
    # (the approval path, or the run_flow tool call) and is the signal the
    # monitor loop polls, exactly like stop_requested_at. parked_at is
    # stamped when the orchestrator has actually released the runtime, so
    # "requested" and "parked" stay distinguishable.
    park_request_id = Column(UUID(as_uuid=True), nullable=True, index=True)
    # What this run is parked on, from a closed vocabulary: "human" (an
    # approval request, the id above is that request) or "children" (the
    # executions it started with run_flow, the id above is the wait that
    # groups them). The status says the same thing (WAITING_FOR_HUMAN /
    # WAITING_FOR_CHILDREN), and this column is what the orchestrator reads
    # while the row is still RUNNING, before either status is written. NULL
    # on rows that predate the column, which are all human parks.
    park_kind = Column(String(16), nullable=True)
    park_requested_at = Column(DateTime(timezone=True), nullable=True)
    parked_at = Column(DateTime(timezone=True), nullable=True)
    park_expires_at = Column(DateTime(timezone=True), nullable=True)
    # Agent wall-clock already spent by this park chain, in seconds. Time
    # waiting for a human is NOT in here: the flow's timeout budget pauses
    # while parked, and a resumed execution starts with the remainder.
    parked_compute_seconds = Column(Integer, nullable=True)
    # The execution that continued this parked run. Written in the same
    # transaction as that row's INSERT, so a crash cannot leave a PENDING
    # resume without a consumed park claim (or a RESUMING claim with no child).
    resume_execution_id = Column(
        UUID(as_uuid=True),
        ForeignKey("flow_execution.id", deferrable=True, initially="IMMEDIATE"),
        nullable=True,
        index=True,
    )
    error_message = Column(Text, nullable=True)
    # Coarse machine-readable reason a terminal execution did not succeed, from
    # the closed vocabulary in preloop.services.flow_failure_category (e.g.
    # "runner_conflict", "model_transient", "agent_error"). error_message stays
    # the human-readable detail; this column is what you group by when asking
    # "what is actually breaking?" — indexed for exactly that query. NULL for
    # successful runs, for still-running rows, and for rows that predate the
    # column.
    failure_category = Column(String(32), nullable=True, index=True)

    # Why a PENDING execution has not been admitted yet, from a closed
    # vocabulary (today: "account_concurrency_cap", see
    # preloop.services.execution_concurrency). Set by claim_execution when it
    # refuses admission and cleared the moment the execution is claimed, so
    # "nothing is happening" has an answer on the row itself rather than in a
    # worker log. A log line per refusal is not an option: the recovery loop
    # revisits every unclaimed execution every 30 seconds.
    queued_reason = Column(String(200), nullable=True)

    # Harness routing (#1481, contract B). ``routing_reason`` names why a
    # harness-routed run is waiting, failed or fell back (no_runner_with_harness,
    # harness_signed_out, harness_disabled, model_not_available, runner_offline,
    # owner_has_no_runner, queue_timeout, fell_back_to_server); NULL once a
    # runner took it. ``billing_mode`` is seat | metered | unknown, taken from
    # the runner's harness inventory at lease time; NULL is a gateway run.
    routing_reason = Column(String(64), nullable=True)
    billing_mode = Column(String(16), nullable=True)

    # Read only execution facts. Project JSON scalars so list/tree reads do
    # not load the trigger body or consult the flow's mutable configuration.
    # The dispatched selection wins over the initial routing decision (a
    # native lease or hosted fallback can select a different model).
    agent_type = column_property(
        func.coalesce(
            trigger_event_details[ROUTING_RECORD_KEY]["executed"]["agent_type"].astext,
            case((routing_reason == "fell_back_to_server", "codex")),
            trigger_event_details[MATRIX_OVERRIDES_KEY]["agent_type"].astext,
            trigger_event_details[ROUTING_RECORD_KEY]["agent_type"].astext,
            cli_session["agent_type"].astext,
        )
    )
    ai_model_id = column_property(
        case(
            (
                trigger_event_details[ROUTING_RECORD_KEY]["executed"].has_key(
                    "ai_model_id"
                ),
                trigger_event_details[ROUTING_RECORD_KEY]["executed"][
                    "ai_model_id"
                ].astext,
            ),
            # Older hosted fallbacks recorded their reason but not the
            # replacement catalog id. The admission id is not that model.
            (routing_reason == "fell_back_to_server", None),
            else_=func.coalesce(
                trigger_event_details[MATRIX_OVERRIDES_KEY]["ai_model_id"].astext,
                trigger_event_details[ROUTING_RECORD_KEY]["ai_model_id"].astext,
            ),
        )
    )
    recorded_model_identifier = column_property(
        trigger_event_details[ROUTING_RECORD_KEY]["executed"]["model_identifier"].astext
    )

    # Stale-claim reaper backoff. How many times the reaper has re-published
    # a task for this execution without it ever being claimed, and when it
    # last did so. Shared state on purpose: every replica reads the same two
    # numbers, so an execution nothing can claim is republished on a growing
    # delay instead of once per replica per interval. Both are reset the
    # moment a worker claims the execution, so a run whose owner dies is
    # recovered promptly however many times it was queued before.
    redispatch_count = Column(Integer, nullable=False, server_default="0", default=0)
    last_redispatch_at = Column(DateTime(timezone=True), nullable=True)

    # Retry tracking
    retry_of_execution_id = Column(
        UUID(as_uuid=True),
        ForeignKey("flow_execution.id", deferrable=True, initially="IMMEDIATE"),
        nullable=True,
        index=True,
    )  # Links to the original execution this is a retry of

    # Execution lineage. Every run that was started by another run (a
    # delegated child, a continued park, ...) points at the execution that
    # started it, so the whole delegation tree is answerable from the table
    # without walking logs. NULL on root runs and on every row created before
    # the columns existed.
    #
    # parent_execution_id is the direct caller (indexed: the children lookup
    # is "who did I start?"). root_execution_id is the first execution of the
    # chain (indexed so descendants of a root can be listed together) and is
    # also NULL on the root itself. The whole tree is the root row matched
    # by its own id plus rows whose root_execution_id points at that root.
    # delegation_depth is the distance from the root (0 = root, 1 = direct
    # child), so a budget or depth cap can be enforced with a single
    # comparison instead of a recursive query.
    parent_execution_id = Column(
        UUID(as_uuid=True),
        ForeignKey("flow_execution.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    root_execution_id = Column(UUID(as_uuid=True), nullable=True, index=True)
    delegation_depth = Column(Integer, nullable=False, default=0, server_default="0")

    # Delivery-level idempotency key of the webhook delivery that created this
    # execution: "delivery:<X-GitHub-Delivery / X-Gitlab-Event-UUID>", or
    # "content:<sha256 prefix>" for tracker sources that send no delivery id.
    # Written only when a webhook-sourced event creates a NEW execution (never
    # for retries, matrix cells, manual or scheduled triggers), so a
    # redelivered message cannot create a second row: a partial unique index
    # on (flow_id, webhook_delivery_key) covers the "delivery:" form.
    # See preloop.services.webhook_delivery_dedupe.
    webhook_delivery_key = Column(String(200), nullable=True)

    # Batch/matrix fan-out: executions created from one matrix trigger share a
    # batch_id so the whole batch can be listed and rolled up as a unit.
    batch_id = Column(UUID(as_uuid=True), nullable=True, index=True)
    runner_id = Column(UUID(as_uuid=True), nullable=True, index=True)
    # The flow's config_revision when this execution was created (#2375),
    # copied by the INSERT itself (see _record_flow_revision). NULL for
    # executions created before the column existed.
    flow_revision = Column(Integer, nullable=True)

    # Execution metrics
    tool_calls_count = Column(
        Integer, nullable=True, default=0
    )  # Total number of tool/MCP calls made
    total_tokens = Column(
        Integer, nullable=True, default=0
    )  # Total tokens used (input + output)
    estimated_cost = Column(
        Numeric(10, 4), nullable=True, default=0.0
    )  # Estimated cost in USD

    # Worker claim lease for multi-replica-safe orchestration
    orchestrator_worker_id = Column(String(255), nullable=True, index=True)
    orchestrator_claimed_at = Column(DateTime(timezone=True), nullable=True)
    orchestrator_heartbeat_at = Column(
        DateTime(timezone=True), nullable=True, index=True
    )

    created_at = Column(DateTime, default=lambda: datetime.now(UTC), nullable=False)
    updated_at = Column(
        DateTime,
        default=lambda: datetime.now(UTC),
        onupdate=lambda: datetime.now(UTC),
        nullable=False,
    )

    # Human-readable subject for list views (e.g.
    # "preloop/preloop #78 · Pull Request Updated · 5167595c").
    #
    # Not a real column: the value is stored denormalized inside
    # trigger_event_details under the "_subject" key when the execution is
    # created, and projected out by the query rather than shipping the whole
    # trigger payload to list callers. Populated via with_expression() in
    # CRUDFlowExecution.get_multi; None on rows created before subjects
    # existed, and on any query that does not request it.
    trigger_subject: Mapped[Optional[str]] = query_expression()
    trigger_subject_url: Mapped[Optional[str]] = query_expression()

    # Human-readable CI provider (e.g. "GitHub Actions") and the link back to
    # the CI run that dispatched this execution, for runs a CI job triggered
    # with a ``ci`` provenance block. Projected out of the subject the same
    # way ``trigger_subject``/``trigger_subject_url`` are; None on runs a
    # person or webhook started, and on any query that does not request them.
    trigger_subject_ci: Mapped[Optional[str]] = query_expression()
    trigger_subject_ci_url: Mapped[Optional[str]] = query_expression()

    # The label the caller passed to run_flow ("lint the diff"), for tree
    # views that answer "what was this child asked to do?".
    #
    # Not a real column either: it lives inside trigger_event_details under
    # DELEGATION_DETAILS_KEY and is projected out by the query, so listing a
    # delegation tree never loads a webhook payload per row. Populated via
    # with_expression() in CRUDFlowExecution.get_lineage; None on a run that
    # was not delegated, on a call that passed no label, and on any query that
    # does not request it.
    delegation_label: Mapped[Optional[str]] = query_expression()

    # Publishing execution id for a review/CI repair turn. Stored under
    # trigger_event_details._resume.resume_root and projected for list rows
    # the same way subjects are. Null on a first publication and on queries
    # that do not request it.
    resume_of: Mapped[Optional[str]] = query_expression()
    # Parked execution this run continued after approval or child completion.
    park_resume_of: Mapped[Optional[str]] = query_expression()
    # Status of the ended run that continued a row still marked RESUMING.
    continuation_status: Mapped[Optional[str]] = query_expression()
    repair_stop_reason: Mapped[Optional[str]] = query_expression()
    retry_kind: Mapped[Optional[str]] = query_expression()

    # Flow pre-check facts for list rows (#2541), projected out of
    # trigger_event_details.payload.precheck so the list never loads the
    # decision document. The summary is the skip's model_output_summary and
    # is projected for SKIPPED rows only. None on queries that do not ask.
    precheck_decision: Mapped[Optional[str]] = query_expression()
    precheck_reason: Mapped[Optional[str]] = query_expression()
    precheck_skip_count: Mapped[Optional[int]] = query_expression()
    precheck_first_skipped_at: Mapped[Optional[str]] = query_expression()
    precheck_last_skipped_at: Mapped[Optional[str]] = query_expression()
    precheck_summary: Mapped[Optional[str]] = query_expression()

    # Relationships
    flow = relationship(
        "Flow", back_populates="executions"
    )  # Assuming Flow model has 'executions'
    log_entries = relationship(
        "FlowExecutionLog", back_populates="execution", cascade="all, delete-orphan"
    )

    @property
    def runtime_session_id(self) -> Optional[str]:
        """Resolve a persistent execution's tracking session, not its command ID."""
        details = self.trigger_event_details or {}
        binding = details.get("_agent_control")
        if not isinstance(binding, dict):
            return None
        value = binding.get("history_session_id") or binding.get("runtime_session_id")
        return value if isinstance(value, str) else None

    def __repr__(self):
        return f"<FlowExecution(id={self.id}, flow_id={self.flow_id}, status='{self.status}')>"


@event.listens_for(FlowExecution, "before_insert")
def _record_flow_revision(mapper: object, connection: object, target: object) -> None:
    """Record the flow's configuration revision in the execution's INSERT.

    A scalar subquery rather than a Python value, so the INSERT reads the row
    as the inserting transaction sees it, including a ``FOR SHARE`` lock a
    conditional trigger holds on it, whichever creation path is used.
    """
    if getattr(target, "flow_revision", None) is None:
        target.flow_revision = (  # type: ignore[attr-defined]
            select(Flow.config_revision)
            .where(Flow.id == target.flow_id)  # type: ignore[attr-defined]
            .scalar_subquery()
        )


class SignedWebhookDelivery(Base):
    """A verified delivery accepted onto a new or existing execution."""

    __tablename__ = "signed_webhook_delivery"
    __table_args__ = (
        ForeignKeyConstraint(
            ["flow_id", "execution_id"],
            ["flow_execution.flow_id", "flow_execution.id"],
            ondelete="CASCADE",
        ),
        Index("ix_signed_delivery_execution", "execution_id"),
        Index(
            "uq_signed_webhook_delivery",
            "flow_id",
            "delivery_key",
            unique=True,
            postgresql_where=text("delivery_key LIKE 'delivery:%'"),
        ),
        Index(
            "ix_signed_webhook_content",
            "flow_id",
            "delivery_key",
            "created_at",
            postgresql_where=text("delivery_key LIKE 'content:%'"),
        ),
    )

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    flow_id = Column(UUID(as_uuid=True), nullable=False)
    execution_id = Column(UUID(as_uuid=True), nullable=False)
    delivery_key = Column(String(200), nullable=False)
