import logging
import uuid
from contextlib import contextmanager, nullcontext
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import (
    Any,
    Dict,
    Iterable,
    Iterator,
    List,
    Mapping,
    NamedTuple,
    Optional,
    Tuple,
)

from sqlalchemy import (
    ColumnElement,
    Integer,
    Numeric,
    String,
    Text,
    update,
    and_,
    cast,
    case,
    column,
    exists,
    func,
    literal,
    literal_column,
    null,
    or_,
    true,
    tuple_,
    union,
)
from sqlalchemy.engine import Connection, Row
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql import Select
from sqlalchemy.orm import (
    Session,
    Query,
    aliased,
    contains_eager,
    defer,
    joinedload,
    load_only,
    with_expression,
)
from sqlalchemy.orm.attributes import flag_modified
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, UUID
from sqlalchemy.future import select

from preloop.models.crud.model_alias import usage_alias
from preloop.models import models
from preloop.models.crud.flow_visibility import ordinary_execution, ordinary_flow
from preloop.services.flow_execution_outcome import normalize_execution_outcome

from preloop.models.models.flow_execution import (
    AGENT_CONTROL_BINDING_KEY,
    DELEGATION_DETAILS_KEY,
    RESUME_ROOT_SQL,
    STOP_COVERAGE_KEY,
    TRIGGER_SUBJECT_KEY,
    ROUTING_RECORD_KEY,
    FlowExecution,
)
from preloop.models.models.flow import Flow
from preloop.schemas.gateway_usage import GatewayTokenUsage
from preloop.models.schemas.flow_execution import (
    FlowExecutionCreate,
    FlowExecutionUpdate,
)
from .base import CRUDBase

logger = logging.getLogger(__name__)

_execution_lock_connection: ContextVar[Connection | None] = ContextVar(
    "execution_lock_connection", default=None
)

ARTIFACT_TRANSFER_FAILURES = frozenset(
    {"artifact_capture", "artifact_storage", "artifact_quota", "checkpoint_upload"}
)


@dataclass(frozen=True, slots=True)
class FlowExecutionNavigationRow:
    """Small navigation projection, excluding trigger bodies and results."""

    id: uuid.UUID
    status: str
    start_time: datetime
    use_issue: bool | None
    issue_html_url: Any
    issue_web_url: Any
    issue_url: Any
    object_html_url: Any
    object_web_url: Any
    object_url: Any
    result_pr_url: Any
    resume_pr_url: Any
    feedback_pr_url: Any


async def get_flow_execution(
    db: Session, flow_execution_id: uuid.UUID
) -> Optional[FlowExecution]:
    """
    Retrieve a flow execution by its ID.
    """
    result = await db.execute(
        select(FlowExecution).filter(
            ordinary_execution(), FlowExecution.id == flow_execution_id
        )
    )
    return result.scalars().first()


async def get_flow_executions_by_flow(
    db: Session,
    flow_id: uuid.UUID,
    skip: int = 0,
    limit: int = 100,
    account_id: Optional[str] = None,
) -> List[FlowExecution]:
    """
    Retrieve flow executions for a specific flow.
    """
    query = (
        select(FlowExecution)
        .filter(FlowExecution.flow_id == flow_id)
        .order_by(FlowExecution.start_time.desc())
    )
    query = query.join(Flow).filter(ordinary_flow())
    if account_id:
        query = query.filter(Flow.account_id == account_id)

    result = await db.execute(query.offset(skip).limit(limit))
    return result.scalars().all()


async def create_flow_execution(
    db: Session, flow_execution_in: FlowExecutionCreate
) -> FlowExecution:
    """
    Create a new flow execution.
    This is typically called by the Flow Trigger Service.
    """
    values = flow_execution_in.model_dump()
    normalize_execution_outcome(values)
    db_flow_execution = FlowExecution(**values)
    db.add(db_flow_execution)
    await db.commit()
    await db.refresh(db_flow_execution)
    return db_flow_execution


async def update_flow_execution(
    db: Session, flow_execution: FlowExecution, flow_execution_in: FlowExecutionUpdate
) -> FlowExecution:
    """
    Update an existing flow execution.
    This is typically called by the Flow Execution Orchestrator to update status, logs, etc.
    """
    update_data = flow_execution_in.model_dump(exclude_unset=True)
    normalize_execution_outcome(update_data, flow_execution)
    for field, value in update_data.items():
        setattr(flow_execution, field, value)

    await db.commit()
    await db.refresh(flow_execution)
    return flow_execution


async def delete_flow_execution(
    db: Session, flow_execution_id: uuid.UUID
) -> Optional[FlowExecution]:
    """
    Delete a flow execution (primarily for cleanup or testing, not a standard operation).
    """
    db_flow_execution = await get_flow_execution(db, flow_execution_id)
    if db_flow_execution:
        await db.delete(db_flow_execution)
        await db.commit()
    return db_flow_execution


# Worst-case rows loaded for one-object coalescing. The JSONB match should
# return 0 or 1; this only caps a malformed key or a filter miss.
TRACKER_OBJECT_LOOKUP_LIMIT = 16

# Row cap for ``get_active_for_pull_request``: every flow's active runs on
# one pull request, which is a handful in practice.
PR_LIFECYCLE_LOOKUP_LIMIT = 50


def tracker_object_payload_match(object_key: str) -> Optional[ColumnElement[bool]]:
    """SQL filter that narrows trigger payloads to one tracker object.

    The Python extractor remains the source of truth. This only avoids
    loading every active JSONB blob; an over-inclusive match is fine.
    """
    parts = object_key.split(":")
    if len(parts) < 4:
        return None
    source = parts[0].lower()
    ident = parts[-1]
    kind = parts[-2]
    repo = ":".join(parts[1:-2])
    if not source or not kind or not ident or not repo:
        return None

    details = FlowExecution.trigger_event_details
    payload = details["payload"]
    source_col = details["source"].astext

    if source == "github" and kind == "pr":
        return and_(
            source_col == "github",
            payload["repository"]["full_name"].astext == repo,
            payload["pull_request"]["number"].astext == ident,
        )
    if source == "github" and kind == "issue":
        return and_(
            source_col == "github",
            payload["repository"]["full_name"].astext == repo,
            payload["issue"]["number"].astext == ident,
        )
    if source == "gitlab":
        return and_(
            source_col == "gitlab",
            payload["project"]["path_with_namespace"].astext == repo,
            payload["object_kind"].astext == kind,
            payload["object_attributes"]["iid"].astext == ident,
        )
    if source == "bitbucket" and kind == "pr":
        return and_(
            source_col == "bitbucket",
            payload["repository"]["full_name"].astext == repo,
            payload["pullrequest"]["id"].astext == ident,
        )
    if source == "bitbucket_dc" and kind == "pr":
        return and_(
            source_col == "bitbucket_dc",
            payload["repository"]["id"].astext == repo,
            payload["pull_request"]["number"].astext == ident,
        )
    if source == "azure_devops" and kind == "pr":
        return and_(
            source_col == "azure_devops",
            payload["repository"]["id"].astext == repo,
            payload["pull_request"]["number"].astext == ident,
        )
    return None


def pull_request_payload_match(object_key: str) -> Optional[ColumnElement[bool]]:
    """SQL filter for trigger payloads about one pull or merge request.

    Wider than :func:`tracker_object_payload_match`: it also matches the
    comments on the request, whose payload names it differently (a GitHub
    ``issue_comment`` carries the PR as ``issue`` with a ``pull_request``
    link; a GitLab note carries it as ``merge_request``). A run resumed by a
    comment on the request is working on the request too (#1032).
    """
    parts = object_key.split(":")
    if len(parts) < 4:
        return None
    source = parts[0].lower()
    ident = parts[-1]
    kind = parts[-2]
    repo = ":".join(parts[1:-2])
    if not ident or not repo:
        return None
    details = FlowExecution.trigger_event_details
    payload = details["payload"]
    source_col = details["source"].astext
    if source == "github" and kind == "pr":
        return and_(
            source_col == "github",
            payload["repository"]["full_name"].astext == repo,
            or_(
                payload["pull_request"]["number"].astext == ident,
                and_(
                    payload["issue"]["number"].astext == ident,
                    payload["issue"].has_key("pull_request"),
                ),
            ),
        )
    if source == "gitlab" and kind == "merge_request":
        return and_(
            source_col == "gitlab",
            payload["project"]["path_with_namespace"].astext == repo,
            or_(
                and_(
                    payload["object_kind"].astext == "merge_request",
                    payload["object_attributes"]["iid"].astext == ident,
                ),
                payload["merge_request"]["iid"].astext == ident,
            ),
        )
    if source in ("bitbucket", "bitbucket_dc", "azure_devops") and kind == "pr":
        return tracker_object_payload_match(object_key)
    return None


def _parse_iso(value: Any) -> Optional[datetime]:
    """Parse a stored ISO timestamp; None when absent or malformed."""
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


#: Raw statuses per outcome bucket of the grouped runs view. Anything not
#: listed (PENDING, QUEUED, INITIALIZING, the parked states...) is waiting.
RUN_OUTCOME_STATUSES: Dict[str, Tuple[str, ...]] = {
    "running": ("RUNNING", "STARTING", "RESUMING"),
    "succeeded": ("SUCCEEDED", "COMPLETED"),
    "failed": ("FAILED", "TIMEOUT", "TIMED_OUT", "ERROR", "ABORTED"),
    "cancelled": ("STOPPED", "CANCELLED", "CANCELED"),
    "skipped": ("SKIPPED",),
}
#: Fixed display order of outcome groups.
RUN_OUTCOME_ORDER = (
    "waiting",
    "running",
    "failed",
    "cancelled",
    "succeeded",
    "skipped",
)
RUN_GROUP_DIMENSIONS = ("flow", "outcome", "cause")
# The single-run command also accepts work awaiting dispatch.
STOPPABLE_RUN_STATES = ("PENDING", "INITIALIZING", "STARTING", "RUNNING")
RUN_FILTER_STATES = frozenset(
    {
        *STOPPABLE_RUN_STATES,
        "WAITING_FOR_HUMAN",
        "SUCCEEDED",
        "FAILED",
        "TIMEOUT",
        "TIMED_OUT",
        "STOPPED",
        "CANCELLED",
        "SKIPPED",
    }
)


#: Statuses at which a run can no longer change on its own.
TERMINAL_RUN_STATUSES = frozenset(
    {
        "SUCCEEDED",
        "FAILED",
        "STOPPED",
        "TIMEOUT",
        "TIMED_OUT",
        "ABORTED",
        "CANCELLED",
        "CANCELED",
        "SKIPPED",
    }
)


def finished_continuation_status() -> ColumnElement[Optional[str]]:
    """SQL status of the ended run that continued this one, otherwise NULL.

    A parked run is ``RESUMING`` while its continuation works. Once that
    continuation has ended the parked run has ended too, whether or not the
    recovery pass has closed the row yet.
    """
    continuation = aliased(FlowExecution)
    ended: ColumnElement[Optional[str]] = (
        select(continuation.status)
        .where(
            continuation.id == FlowExecution.resume_execution_id,
            continuation.status.in_(sorted(TERMINAL_RUN_STATUSES)),
        )
        .correlate(FlowExecution)
        .scalar_subquery()
    )
    return case((FlowExecution.status == "RESUMING", ended), else_=null())


def run_outcome_expression() -> ColumnElement[str]:
    """SQL outcome bucket of an execution, by its own or its chain's status."""
    status = func.coalesce(finished_continuation_status(), FlowExecution.status)
    return case(
        *[
            (status.in_(values), literal(key))
            for key, values in RUN_OUTCOME_STATUSES.items()
        ],
        else_=literal("waiting"),
    )


def scheduled_run_expression() -> ColumnElement[bool]:
    """Whether a schedule started the run, from its trigger payload."""
    scheduled_at = FlowExecution.trigger_event_details["payload"]["scheduled_at"]
    scheduled: ColumnElement[bool] = scheduled_at.astext.isnot(None)
    return scheduled


def failure_cause_expression() -> ColumnElement[str]:
    """SQL form of :func:`preloop.services.run_limits.cause_key`.

    The message is read only for the few categories that need it.
    """
    from preloop.services import run_limits
    from preloop.services.flow_failure_category import OUT_OF_MEMORY_PATTERN

    category, message = FlowExecution.failure_category, FlowExecution.error_message
    return case(
        (
            category.in_(run_limits.LIMIT_CATEGORIES),
            case(
                *[
                    (message.op("~*")(pattern), literal(key))
                    for key, pattern in run_limits.LIMIT_PATTERNS
                ],
                else_=literal(run_limits.LIMIT_UNKNOWN),
            ),
        ),
        (
            and_(
                category == run_limits.FAILURE_CATEGORY_MODEL_TRANSIENT,
                message.op("~*")(run_limits.RATE_LIMIT_PATTERN),
            ),
            literal(run_limits.PROVIDER_RATE_LIMIT),
        ),
        (
            and_(
                category == run_limits.FAILURE_CATEGORY_RUNNER_ERROR,
                message.op("~*")(OUT_OF_MEMORY_PATTERN),
            ),
            literal(run_limits.OUT_OF_MEMORY),
        ),
        else_=func.coalesce(category, literal("unknown")),
    )


def run_cause_expression() -> ColumnElement[str]:
    """SQL cause key: why a run failed, ``unknown`` or ``none``."""
    return case(
        (
            run_outcome_expression() == literal("failed"),
            failure_cause_expression(),
        ),
        else_=literal("none"),
    )


def _cause_clause(cause: str) -> ColumnElement[bool]:
    """Match one cause. A link saved before limits were named still works."""
    from preloop.services.run_limits import LIMIT_CATEGORIES

    if cause in LIMIT_CATEGORIES:
        return and_(
            FlowExecution.status.in_(RUN_OUTCOME_STATUSES["failed"]),
            FlowExecution.failure_category == cause,
        )
    return run_cause_expression() == cause


@dataclass(frozen=True)
class RunGroupFilter:
    """The shared filter and snapshot of every grouped runs read.

    Attributes:
        account_id: Only runs of this account's own flows.
        as_of: Snapshot upper bound on ``start_time`` (naive UTC).
        owner_user_id: Member scope: only runs of flows this user created.
        visible_flow_ids: Per-row authorizer result, when one is installed.
        search: Flow name or subject text, case-insensitive.
        flow_id: A linked flow, intersected with the visible scope.
        runner_id: Only runs held or recorded on this runner.
        tracker_id: Only runs of flows triggered by this tracker.
        exact_status: Legacy status within an outcome bucket.
        active_only: Limit a Stop preview to live attempts.
        cause: Cause key of a failed run, including unknown.
        outcomes: Outcome buckets to keep; empty keeps all.
        include_skipped: Keep pre-check skips.
        started_after: Inclusive lower bound on ``start_time``.
        started_before: Exclusive upper bound on ``start_time``.
    """

    account_id: Any
    as_of: datetime
    owner_user_id: Any = None
    visible_flow_ids: Optional[Tuple[Any, ...]] = None
    search: Optional[str] = None
    flow_id: Optional[uuid.UUID] = None
    runner_id: Any = None
    tracker_id: Optional[str] = None
    outcomes: Tuple[str, ...] = ()
    exact_status: str | None = None
    cause: str | None = None
    active_only: bool = False
    include_skipped: bool = True
    started_after: Optional[datetime] = None
    started_before: Optional[datetime] = None

    def range_only(self) -> "RunGroupFilter":
        """The same scope and time range without the other filters."""
        return RunGroupFilter(
            account_id=self.account_id,
            as_of=self.as_of,
            owner_user_id=self.owner_user_id,
            visible_flow_ids=self.visible_flow_ids,
            started_after=self.started_after,
            started_before=self.started_before,
        )


def _run_group_key(by: str) -> ColumnElement[Any]:
    """The SQL group key of one grouping dimension."""
    if by == "flow":
        return cast(FlowExecution.flow_id, String)
    if by == "outcome":
        return run_outcome_expression()
    if by == "cause":
        return run_cause_expression()
    raise ValueError(f"Unknown run grouping {by!r}")


def run_filter_clauses(run_filter: RunGroupFilter) -> List[ColumnElement[bool]]:
    """WHERE clauses for a grouped runs read; the caller joins ``Flow``."""
    clauses: List[ColumnElement[bool]] = [
        Flow.account_id == run_filter.account_id,
        Flow.builtin_agent.is_(False),
        FlowExecution.start_time <= run_filter.as_of,
    ]
    if run_filter.owner_user_id is not None:
        clauses.append(Flow.created_by_user_id == run_filter.owner_user_id)
    if run_filter.visible_flow_ids is not None:
        clauses.append(FlowExecution.flow_id.in_(run_filter.visible_flow_ids))
    if run_filter.started_after is not None:
        clauses.append(FlowExecution.start_time >= run_filter.started_after)
    if run_filter.started_before is not None:
        clauses.append(FlowExecution.start_time < run_filter.started_before)
    if run_filter.outcomes:
        clauses.append(run_outcome_expression().in_(run_filter.outcomes))
    if run_filter.active_only:
        clauses.append(FlowExecution.status.in_(STOPPABLE_RUN_STATES))
    if run_filter.cause:
        clauses.append(_cause_clause(run_filter.cause))
    if run_filter.exact_status:
        states = (
            ("TIMEOUT", "TIMED_OUT")
            if run_filter.exact_status in ("TIMEOUT", "TIMED_OUT")
            else (run_filter.exact_status,)
        )
        clauses.append(FlowExecution.status.in_(states))
    if (
        not run_filter.include_skipped
        and run_filter.exact_status != "SKIPPED"
        and run_filter.outcomes != ("skipped",)
    ):
        clauses.append(FlowExecution.status != "SKIPPED")
    if run_filter.flow_id is not None:
        clauses.append(FlowExecution.flow_id == run_filter.flow_id)
    if run_filter.runner_id is not None:
        clauses.append(FlowExecution.runner_id == run_filter.runner_id)
    if run_filter.tracker_id:
        clauses.append(Flow.trigger_event_source == str(run_filter.tracker_id))
    if run_filter.search and run_filter.search.strip():
        pattern = f"%{run_filter.search.strip()}%"
        subject = FlowExecution.trigger_event_details[TRIGGER_SUBJECT_KEY]
        clauses.append(
            or_(Flow.name.ilike(pattern), subject["text"].astext.ilike(pattern))
        )
    return clauses


def _run_tool_count() -> Any:
    """Match the parsed, streamed and activity totals used by the case."""
    from preloop.services.execution_metrics import TOOL_CALL_LOG_TYPES

    log = models.FlowExecutionLog
    activity = models.RuntimeSessionActivity
    parsed: ColumnElement[list[dict[str, Any]]] = FlowExecution.mcp_usage_logs
    parsed_count = case(
        (func.jsonb_typeof(parsed) == "array", func.jsonb_array_length(parsed)),
        else_=0,
    )
    call_id: ColumnElement[str] = log.metadata_["call_id"].astext
    duplicate: ColumnElement[bool] = parsed.contains(
        func.jsonb_build_array(func.jsonb_build_object("call_id", call_id))
    )
    streamed = (
        select(
            func.count(func.distinct(func.coalesce(call_id, cast(log.id, String))))
            - func.count(func.distinct(case((duplicate, call_id))))
        )
        .where(
            log.execution_id == FlowExecution.id, log.log_type.in_(TOOL_CALL_LOG_TYPES)
        )
        .correlate(FlowExecution)
        .scalar_subquery()
    )
    recorded = (
        select(func.count(activity.id))
        .where(
            activity.flow_execution_id == FlowExecution.id,
            activity.activity_type == "tool_call",
        )
        .correlate(FlowExecution)
        .scalar_subquery()
    )
    return func.greatest(
        FlowExecution.tool_calls_count, parsed_count + streamed, recorded
    )


def _run_model_alias(db: Session, account_id: Any) -> Any:
    """Pick the leading serving alias, including usage attributed via a session."""
    from preloop.models.crud.api_usage import exclude_customer_overhead_condition

    usage = models.ApiUsage
    session = models.RuntimeSession
    source = (
        select(session.id)
        .where(
            session.account_id == account_id,
            session.session_source_type == "flow_execution",
            session.session_source_id == cast(FlowExecution.id, String),
        )
        .correlate(FlowExecution)
    )
    name = usage_alias(db, account_id)
    alias = (
        select(name)
        .where(
            or_(
                usage.flow_execution_id == FlowExecution.id,
                and_(
                    usage.flow_execution_id.is_(None),
                    usage.runtime_session_id.in_(source),
                ),
            ),
            usage.action_type == "model_gateway",
            usage.model_alias.isnot(None),
            exclude_customer_overhead_condition(),
        )
        .group_by(name)
        .order_by(func.count().desc(), name)
        .limit(1)
        .correlate(FlowExecution)
        .scalar_subquery()
    )
    return func.coalesce(alias, FlowExecution.recorded_model_identifier)


def _run_member_order(
    db: Session, sort: str, run_filter: RunGroupFilter, subject: Any
) -> list[Any]:
    """Resolve a bounded list of signed column ids to stable SQL ordering."""
    from preloop.models.crud.api_usage import exclude_replay_usage_condition

    usage = models.ApiUsage
    fields: dict[str, Any] = {
        "started": FlowExecution.start_time,
        "flow": Flow.name,
        "subject": subject,
        "status": FlowExecution.status,
        "duration": case(
            (FlowExecution.status == "SKIPPED", None),
            else_=func.coalesce(FlowExecution.end_time, run_filter.as_of)
            - FlowExecution.start_time,
        ),
    }
    aggregates = {
        "tokens": func.coalesce(
            func.nullif(func.sum(usage.total_tokens), 0),
            func.sum(usage.prompt_tokens) + func.sum(usage.completion_tokens),
        ),
        "tokens-in": func.sum(usage.prompt_tokens),
        "tokens-out": func.sum(usage.completion_tokens),
        "tokens-cached": func.sum(usage.cache_read_tokens),
        "cost": case(
            (func.count(usage.id) > 0, func.sum(usage.estimated_cost)),
            else_=func.nullif(FlowExecution.estimated_cost, 0),
        ),
    }
    order = []
    used: set[str] = set()
    for part in sort.split(","):
        column = part.removeprefix("-")
        if column in used:
            raise ValueError("Duplicate run sort")
        used.add(column)
        if column == "model":
            field = _run_model_alias(db, run_filter.account_id)
        elif column == "tools":
            field = _run_tool_count()
        elif column in aggregates:
            field = (
                select(aggregates[column])
                .where(
                    usage.flow_execution_id == FlowExecution.id,
                    usage.action_type == "model_gateway",
                    exclude_replay_usage_condition(),
                )
                .correlate(FlowExecution)
                .scalar_subquery()
            )
        elif column in fields:
            field = fields[column]
        else:
            raise ValueError("Invalid run sort")
        order.append(
            (field.desc() if part.startswith("-") else field.asc()).nullslast()
        )
    return [*order, FlowExecution.id.desc()]


@dataclass(frozen=True)
class RunGroupRow:
    """One aggregated run group."""

    key: str
    runs: int
    failed: int
    affected_flows: int
    estimated_cost: float
    priced_runs: int
    latest_id: uuid.UUID
    latest_flow_id: uuid.UUID
    latest_flow_name: Optional[str]
    latest_subject: Optional[str]
    latest_subject_url: Optional[str]
    latest_start_time: datetime


class ConversationRun(NamedTuple):
    """The fields used to recover a conversation after a disconnect."""

    flow_id: uuid.UUID
    status: str
    error_message: str | None
    cli_session: dict[str, Any] | None


def run_visibility(scope: RunGroupFilter) -> list[Any]:
    """Apply account, resource and creator checks before limiting run links."""
    clauses = [ordinary_flow(), Flow.account_id == scope.account_id]
    if scope.visible_flow_ids is not None:
        clauses.append(Flow.id.in_(scope.visible_flow_ids))
    if scope.owner_user_id is not None:
        clauses.append(Flow.created_by_user_id == scope.owner_user_id)
    return clauses


class CRUDFlowExecution(CRUDBase[FlowExecution]):
    """CRUD operations for FlowExecution model."""

    def record_configuration(
        self, db: Session, execution_id: uuid.UUID, flow: models.Flow, stage: str
    ) -> None:
        """Bind the selected in-memory definition to this run before dispatch.

        Concurrent runs may select the same revision. Both the snapshot and
        its per-execution stage reference are insert-only and idempotent.
        """
        from sqlalchemy.dialects.postgresql import insert
        from preloop.services.execution_definition import definition_json

        if type(getattr(flow, "config_revision", None)) is not int:
            return
        snapshot = models.FlowDefinitionSnapshot
        key = (snapshot.flow_id == flow.id, snapshot.revision == flow.config_revision)
        snapshot_id = db.scalar(select(snapshot.id).where(*key))
        if snapshot_id is None:
            snapshot_id = db.scalar(
                insert(snapshot)
                .values(
                    flow_id=flow.id,
                    account_id=flow.account_id,
                    revision=flow.config_revision,
                    definition=definition_json(flow),
                )
                .on_conflict_do_nothing(index_elements=["flow_id", "revision"])
                .returning(snapshot.id)
            )
            if snapshot_id is None:
                snapshot_id = db.execute(select(snapshot.id).where(*key)).scalar_one()
        db.execute(
            insert(models.ExecutionConfigurationSelection)
            .values(execution_id=execution_id, snapshot_id=snapshot_id, stage=stage)
            .on_conflict_do_nothing(
                index_elements=["execution_id", "stage", "snapshot_id"]
            )
        )

    def gateway_routing(
        self, db: Session, *, execution_id: str, flow_id: str, account_id: Any
    ) -> tuple[str, dict[str, Any]] | None:
        """Read the controller's route and cancellation state by execution id."""
        run = models.FlowExecution
        row = (
            db.query(run.status, run.trigger_event_details[ROUTING_RECORD_KEY])
            .join(models.Flow)
            .filter(
                run.id == execution_id,
                run.flow_id == flow_id,
                models.Flow.account_id == account_id,
                ordinary_execution(),
            )
            .first()
        )
        return (row[0], row[1] or {}) if row else None

    def record_gateway_fallback(
        self, db: Session, *, execution_id: str, flow_id: str, record: dict[str, Any]
    ) -> None:
        """Stage a forward-only routing update with the corresponding usage row."""
        run = models.FlowExecution
        path = [ROUTING_RECORD_KEY, "fallback"]
        details = run.trigger_event_details
        # A concurrent, slower turn cannot move the conversation backwards.
        # Patch just this key so approval and runtime metadata survive.
        depth = func.jsonb_array_length(details[path + ["skipped"]])
        db.execute(
            update(run)
            .where(
                run.id == execution_id,
                run.flow_id == flow_id,
                func.coalesce(depth, 0) <= len(record["skipped"]),
                details[path].is_distinct_from(cast(record, JSONB)),
            )
            .values(
                trigger_event_details=func.jsonb_set(
                    details, cast(path, ARRAY(Text)), cast(record, JSONB), True
                )
            )
            .execution_options(synchronize_session="fetch")
        )

    def record_runtime_selection(
        self,
        execution: models.FlowExecution,
        *,
        agent_type: str,
        model_identifier: Optional[str],
        ai_model_id: Optional[Any],
    ) -> None:
        """Stage dispatch facts in the existing routing record for the next commit.

        Preserve the admission decision, which retries and continuations use.
        A lease's requested alias survives release of its temporary assignment.
        """
        details = dict(getattr(execution, "trigger_event_details", None) or {})
        routing = dict(details.get(ROUTING_RECORD_KEY) or {})
        routing["executed"] = {
            "agent_type": agent_type,
            "ai_model_id": str(ai_model_id) if ai_model_id is not None else None,
            "model_identifier": model_identifier,
        }
        details[ROUTING_RECORD_KEY] = routing
        execution.trigger_event_details = details

    def add_published_pr(
        self, db: Session, *, execution_id: uuid.UUID, publication: dict[str, str]
    ) -> None:
        """Append a wrapper publication once without changing the primary binding."""
        with db.no_autoflush:
            execution = (
                db.query(FlowExecution)
                .filter(FlowExecution.id == execution_id)
                .populate_existing()
                .with_for_update()
                .one_or_none()
            )
        if execution is None:
            return
        current = execution.result if isinstance(execution.result, dict) else {}
        publications = current.get("published_prs")
        items = list(publications) if isinstance(publications, list) else []
        from preloop.services.flow_pr_binding import MAX_PUBLISHED_PRS, normalize_pr_url

        incoming = normalize_pr_url(publication["url"]) or publication["url"]
        primary_url = current.get("pr_url")
        if (
            not items
            and isinstance(primary_url, str)
            and (normalize_pr_url(primary_url) or primary_url) != incoming
        ):
            primary = {"url": primary_url}
            if current.get("pr_source_branch"):
                primary["branch"] = current["pr_source_branch"]
            items.append(primary)
        if any(
            isinstance(item, dict)
            and (normalize_pr_url(item.get("url")) or item.get("url")) == incoming
            for item in items
        ):
            return
        if len(items) >= MAX_PUBLISHED_PRS:
            if not current.get("published_prs_truncated"):
                execution.result = {**current, "published_prs_truncated": True}
                db.commit()
            return
        execution.result = {**current, "published_prs": [*items, publication]}
        db.commit()

    def add_decision(
        self, db: Session, *, execution_id: uuid.UUID, decision: dict[str, Any]
    ) -> None:
        """Append an agent decision once, up to ``MAX_DECISIONS`` per execution."""
        with db.no_autoflush:
            execution = (
                db.query(FlowExecution)
                .filter(FlowExecution.id == execution_id)
                .populate_existing()
                .with_for_update()
                .one_or_none()
            )
        if execution is None:
            return
        current = execution.result if isinstance(execution.result, dict) else {}
        existing = current.get("decisions")
        items = list(existing) if isinstance(existing, list) else []
        from preloop.services.flow_pr_binding import MAX_DECISIONS

        if decision in items:
            return
        if len(items) >= MAX_DECISIONS:
            if not current.get("decisions_truncated"):
                execution.result = {**current, "decisions_truncated": True}
                db.commit()
            return
        execution.result = {**current, "decisions": [*items, decision]}
        db.commit()

    def get_continuation_navigation(
        self, db: Session, *, root_id: uuid.UUID, account_id: uuid.UUID
    ) -> List[FlowExecutionNavigationRow]:
        """Read the publisher and repairs without loading logs or prompts.

        Ownership is checked on every member, including the publisher.
        """
        details = models.FlowExecution.trigger_event_details
        issue = details["payload"]["issue"]
        attributes = details["payload"]["object_attributes"]
        # Match Python's issue-or-object_attributes choice without returning
        # either complete object (an issue body can be very large).
        use_issue = and_(
            issue.isnot(None),
            func.jsonb_typeof(issue) != "null",
            ~issue.in_([{}, [], False, 0, ""]),
        )
        rows = (
            db.query(
                models.FlowExecution.id,
                models.FlowExecution.status,
                models.FlowExecution.start_time,
                use_issue.label("use_issue"),
                issue["html_url"].label("issue_html_url"),
                issue["web_url"].label("issue_web_url"),
                issue["url"].label("issue_url"),
                attributes["html_url"].label("object_html_url"),
                attributes["web_url"].label("object_web_url"),
                attributes["url"].label("object_url"),
                models.FlowExecution.result["pr_url"].label("result_pr_url"),
                details["_resume"]["pr_url"].label("resume_pr_url"),
                details["_feedback"]["pr_url"].label("feedback_pr_url"),
            )
            .join(models.Flow, models.Flow.id == models.FlowExecution.flow_id)
            .filter(
                ordinary_flow(),
                models.Flow.account_id == account_id,
                or_(
                    models.FlowExecution.id == root_id,
                    models.FlowExecution.trigger_event_details["_resume"][
                        "resume_root"
                    ].astext
                    == str(root_id),
                ),
            )
            .order_by(
                case((models.FlowExecution.id == root_id, 0), else_=1),
                models.FlowExecution.start_time,
                models.FlowExecution.id,
            )
            # Publisher, the first 100 repairs, and one overflow sentinel.
            .limit(102)
            .all()
        )
        return [FlowExecutionNavigationRow(*row) for row in rows]

    def __init__(self):
        """Initialize with the FlowExecution model."""
        super().__init__(model=FlowExecution)

    def get_flow_for_execution(
        self, db: Session, *, execution_id: str, flow_id: str
    ) -> Optional[Flow]:
        """Return the flow when ``execution_id`` belongs to ``flow_id``.

        One joined lookup for the gateway hot path.

        Args:
            db: Active database session.
            execution_id: Flow execution id.
            flow_id: Flow the caller claims the execution belongs to.

        Returns:
            The flow, or ``None`` when the pair does not match.
        """
        try:
            execution_uuid = uuid.UUID(str(execution_id))
            flow_uuid = uuid.UUID(str(flow_id))
        except ValueError:
            return None
        return (
            db.query(Flow)
            .join(FlowExecution, FlowExecution.flow_id == Flow.id)
            .filter(FlowExecution.id == execution_uuid, Flow.id == flow_uuid)
            .first()
        )

    def get(
        self,
        db: Session,
        id: Any,
        *,
        account_id: Optional[str] = None,
        refresh: bool = False,
    ) -> Optional[FlowExecution]:
        """Get flow execution by ID.

        Overrides base get to properly filter by account_id through Flow relationship.
        Set refresh for monitors that must replace cached attributes with updates
        committed by another session, such as a runner WebSocket handler.
        """
        query = db.query(FlowExecution).filter(FlowExecution.id == id)
        if refresh:
            query = query.populate_existing()
        if account_id:
            query = query.join(Flow).filter(Flow.account_id == account_id)
            query = self._private_execution(db, query)
        return query.first()

    def conversation_start_failed(
        self, db: Session, thread: models.FlowConversation
    ) -> bool:
        """Check the authorized owner's current launch without loading run content.

        Preparation already sets the attempt id and requests launch. The hosted
        runtime records its launch name before start and its reference afterwards.
        """
        run, flow = models.FlowExecution, models.Flow
        event = run.trigger_event_details
        query = (
            db.query(run)
            .join(flow, flow.id == run.flow_id)
            .filter(
                flow.account_id == thread.account_id,
                flow.builtin_agent.is_(True),
                run.flow_id == thread.flow_id,
                run.id == thread.execution_id,
                event["_conversation_id"].astext == str(thread.id),
                event["_conversation_owner_user_id"].astext
                == str(thread.owner_user_id),
                event["_session_thread_id"].astext == str(thread.id),
                run.status == "FAILED",
                run.end_time.is_not(None),
                run.runtime_launch_name.is_(None),
                run.agent_session_reference.is_(None),
                run.stop_requested_at.is_(None),
                run.park_request_id.is_(None),
            )
        )
        # The panel has already authorized this owner and the exact host.
        # Return only a failure bit, even for an owner without session history.
        subject = db.info.get("artifact_reader")
        if isinstance(subject, dict) and (
            str(thread.owner_user_id) != subject.get("user_id")
            or str(thread.account_id) != subject.get("account_id")
        ):
            return False
        return query.with_entities(run.id).first() is not None

    def conversation_page_executions(
        self, db: Session, rows: list[models.FlowConversation]
    ) -> dict[uuid.UUID, ConversationRun]:
        """Fetch only lifecycle fields for the already authorized page."""
        if not rows:
            return {}
        run = models.FlowExecution
        query = (
            db.query(run)
            .join(models.Flow, models.Flow.id == run.flow_id)
            .filter(
                models.Flow.account_id == rows[0].account_id,
                tuple_(run.flow_id, run.id).in_(
                    [(row.flow_id, row.execution_id) for row in rows]
                ),
            )
        )
        projected = self._private_execution(db, query).with_entities(
            run.id, run.flow_id, run.status, run.error_message, run.cli_session
        )
        return {key: ConversationRun(*fields) for key, *fields in projected}

    @staticmethod
    def _private_execution(
        db: Session, query: Query[FlowExecution]
    ) -> Query[FlowExecution]:
        """Filter legacy execution reads using the authenticated subject only."""
        from .agent_settings import history_owner

        subject = db.info.get("artifact_reader")
        if not isinstance(subject, dict):
            return query
        owner = history_owner(db, subject["account_id"])
        if not owner:
            return query.filter(Flow.builtin_agent.is_(False))
        user_id, host = owner
        thread = models.FlowConversation
        message = models.FlowConversationMessage
        owned = (
            select(message.execution_id)
            .join(thread, thread.id == message.conversation_id)
            .where(
                thread.account_id == subject["account_id"],
                thread.owner_user_id == user_id,
                thread.flow_id == host,
                message.execution_id.is_not(None),
            )
        )
        return query.filter(
            or_(
                Flow.builtin_agent.is_(False),
                and_(Flow.id == host, FlowExecution.id.in_(owned)),
            )
        )

    @staticmethod
    def retry_projection() -> tuple[Any, ...]:
        """Classify a snapshot without loading full trigger or result documents.

        A publisher link alone also occurs on conversations. Only the feedback
        controller can decide whether a stopped attempt is still current.
        """
        event = FlowExecution.trigger_event_details
        resume = event["_resume"]
        thread = resume["thread_id"].astext
        continuation = FlowExecution.result["continuation"]
        reason = continuation["stop_reason"].astext
        feedback = event["type"].astext == "implementation_feedback"
        parked = or_(
            event["_answers"]["resumed_from_execution_id"].astext.is_not(None),
            event["_children"]["resumed_from_execution_id"].astext.is_not(None),
        )
        controller = and_(feedback, thread != "")
        manual = and_(
            controller,
            FlowExecution.status.in_(("FAILED", "TIMED_OUT")),
            continuation["thread_id"].astext == thread,
            continuation["state"].astext == "stopped",
            reason.in_(("repair_runtime_failed", "turn_budget_exhausted")),
        )
        kind = case(
            # Code Mode accepts new reviewed starts only, never replay.
            (FlowExecution.agent_type == "mcp_code", "blocked"),
            (parked, "blocked"),
            (manual, "manual_repair"),
            (
                or_(
                    feedback,
                    thread.is_not(None),
                    resume["resume_root"].astext.is_not(None),
                ),
                "blocked",
            ),
            else_="ordinary",
        )
        return (
            with_expression(
                FlowExecution.repair_stop_reason, case((controller, reason))
            ),
            with_expression(FlowExecution.retry_kind, kind),
        )

    @staticmethod
    def _park_resume_projection() -> Any:
        """Project park lineage without reading the full trigger payload."""
        details = FlowExecution.trigger_event_details
        return with_expression(
            FlowExecution.park_resume_of,
            func.coalesce(
                details["_answers"]["resumed_from_execution_id"].astext,
                details["_children"]["resumed_from_execution_id"].astext,
            ),
        )

    def origin(
        self, db: Session, id: Any, *, account_id: Any
    ) -> Optional[tuple[dict[str, Any], Any, Any]]:
        """Read only what says how one run of this account was started.

        One row by primary key, joined to its flow for the account. No run
        content is loaded.

        Args:
            db: Session to read with.
            id: The execution id.
            account_id: The account the run's flow must belong to.

        Returns:
            The run's trigger details, its parent and its root execution id,
            or None when the account has no such run.
        """
        run = models.FlowExecution
        row = (
            db.query(run)
            .join(models.Flow, models.Flow.id == run.flow_id)
            .filter(run.id == id, models.Flow.account_id == account_id)
            .with_entities(
                run.trigger_event_details,
                run.parent_execution_id,
                run.root_execution_id,
            )
            .first()
        )
        if row is None:
            return None
        details = row[0] if isinstance(row[0], dict) else {}
        return details, row[1], row[2]

    def get_without_workspace(
        self, db: Session, id: Any, *, account_id: Any, refresh: bool = False
    ) -> Optional[models.FlowExecution]:
        """Read an owned execution without transferring its workspace archive.

        Subresources still need legacy logs, evidence and relationships. Only
        the unrelated workspace BYTEA is excluded; accidental lazy access raises
        instead of silently adding a large query. Workspace download uses get.
        """
        query = (
            db.query(models.FlowExecution)
            .options(defer(models.FlowExecution.workspace_snapshot, raiseload=True))
            .join(models.Flow)
            .filter(
                models.FlowExecution.id == id,
                models.Flow.account_id == account_id,
            )
        )
        if refresh:
            query = query.populate_existing()
        return self._private_execution(db, query).first()

    def get_flow_id(self, db: Session, id: Any) -> Optional[uuid.UUID]:
        """Read the parent id for callers that authorize the flow separately."""
        row = (
            db.query(models.FlowExecution.flow_id)
            .filter(ordinary_execution(), models.FlowExecution.id == id)
            .first()
        )
        return row[0] if row is not None else None

    def _attribution_statement(
        self, ids: Iterable[Any], account_ids: Iterable[Any]
    ) -> Select:
        """Only the execution identity and flow label needed for attribution."""
        return (
            select(models.FlowExecution, models.Flow)
            .join(models.Flow, models.Flow.id == models.FlowExecution.flow_id)
            .where(
                models.FlowExecution.id.in_(list(ids)),
                ordinary_flow(),
                models.Flow.account_id.in_(list(account_ids)),
            )
            .options(
                load_only(
                    models.FlowExecution.id,
                    models.FlowExecution.flow_id,
                    raiseload=True,
                ),
                load_only(models.Flow.id, models.Flow.name, raiseload=True),
            )
        )

    def get_for_attribution(
        self, db: Session, *, ids: Iterable[Any], account_ids: Iterable[Any]
    ) -> dict[Any, tuple[models.FlowExecution, models.Flow]]:
        """Batch runs with their flow, preserving an empty account scope."""
        rows = db.execute(self._attribution_statement(ids, account_ids)).all()
        return {execution.id: (execution, flow) for execution, flow in rows}

    async def get_for_attribution_async(
        self, db: AsyncSession, *, ids: Iterable[Any], account_ids: Iterable[Any]
    ) -> dict[Any, tuple[models.FlowExecution, models.Flow]]:
        """Async batch lookup for approval decision responses."""
        result = await db.execute(self._attribution_statement(ids, account_ids))
        return {execution.id: (execution, flow) for execution, flow in result.all()}

    def get_end_time(
        self, db: Session, *, execution_id: Any, account_id: Any
    ) -> Optional[datetime]:
        """Read an owned execution's end time for bounded final output delivery."""
        try:
            parsed = uuid.UUID(str(execution_id))
        except (ValueError, AttributeError, TypeError):
            return None
        row = (
            db.query(models.FlowExecution.end_time)
            .join(models.Flow)
            .filter(
                models.FlowExecution.id == parsed, models.Flow.account_id == account_id
            )
            .first()
        )
        return row[0] if row else None

    def get_status(
        self, db: Session, *, execution_id: Any, account_id: Any
    ) -> Optional[str]:
        """Return an execution's status without loading the row.

        Used on the credential path for every call made with a flow token,
        so it selects the one column. Ids that are not UUIDs have no row.

        Args:
            db: Database session.
            execution_id: Flow execution id (str or UUID).
            account_id: Account that must own the execution's flow.

        Returns:
            The status string, or None when no such execution exists.
        """
        try:
            parsed = uuid.UUID(str(execution_id))
        except (ValueError, AttributeError, TypeError):
            return None
        row = (
            db.query(FlowExecution.status)
            .join(Flow, Flow.id == FlowExecution.flow_id)
            .filter(FlowExecution.id == parsed, Flow.account_id == account_id)
            .first()
        )
        return None if row is None else row[0]

    def first_and_latest_attempts(
        self, db: Session, *, flow_id: Any, account_id: Any
    ) -> tuple[Optional[Any], Optional[Any]]:
        """Return the first and the latest attempt of a flow that was not skipped.

        Only the columns a setup receipt shows are loaded.

        Args:
            db: Database session.
            flow_id: Flow id.
            account_id: Account that must own the flow.

        Returns:
            ``(first, latest)`` rows with ``id``, ``status``, ``result`` and
            ``start_time``; both None before the first attempt.
        """
        columns = (
            FlowExecution.id,
            FlowExecution.status,
            FlowExecution.result,
            FlowExecution.start_time,
        )
        base: Query[Any] = (
            db.query(*columns)
            .join(Flow, Flow.id == FlowExecution.flow_id)
            .filter(
                FlowExecution.flow_id == flow_id,
                Flow.account_id == account_id,
                FlowExecution.status != "SKIPPED",
            )
        )
        first = base.order_by(
            FlowExecution.start_time.asc(), FlowExecution.id.asc()
        ).first()
        latest = base.order_by(
            FlowExecution.start_time.desc(), FlowExecution.id.desc()
        ).first()
        return first, latest

    def first_run_id(self, db: Session, *, flow_id: uuid.UUID) -> str | None:
        """Return the earliest non-skipped case for a visible flow."""
        first = (
            db.query(self.model.id)
            .filter(
                self.model.flow_id == flow_id, self.model.status != self.STATUS_SKIPPED
            )
            .order_by(self.model.start_time.asc(), self.model.id.asc())
            .first()
        )
        return str(first[0]) if first else None

    def recent_ids(
        self,
        db: Session,
        *,
        flow_id: Any,
        account_id: Any,
        since: datetime,
        limit: int = 20,
    ) -> List[str]:
        """Return ids of a flow's runs started since ``since``, newest first.

        A run's calls carry its execution id as their runtime principal, so
        these ids find what the flow itself called recently.

        Args:
            db: Database session; read only.
            flow_id: Flow id.
            account_id: Account that must own the flow.
            since: Oldest start time considered.
            limit: Most ids returned.

        Returns:
            Execution ids as strings.
        """
        ids: Iterable[uuid.UUID] = db.scalars(
            select(self.model.id)
            .join(Flow, Flow.id == self.model.flow_id)
            .where(
                self.model.flow_id == flow_id,
                Flow.account_id == account_id,
                self.model.start_time >= literal(since),
            )
            .order_by(self.model.start_time.desc(), self.model.id.desc())
            .limit(limit)
        )
        return [str(value) for value in ids]

    def purge_workspace_snapshots(self, db: Session, *, cutoff: Any) -> int:
        """Release terminal and orphaned snapshots; recent active runs retain state."""
        from preloop.models import models

        count = (
            db.query(models.FlowExecution)
            .filter(
                models.FlowExecution.workspace_snapshot.isnot(None),
                or_(
                    and_(
                        models.FlowExecution.end_time < cutoff,
                        models.FlowExecution.status.in_(
                            [
                                "SUCCEEDED",
                                "FAILED",
                                "STOPPED",
                                "CANCELLED",
                                "TIMED_OUT",
                            ]
                        ),
                    ),
                    and_(
                        models.FlowExecution.end_time.is_(None),
                        models.FlowExecution.start_time < cutoff,
                    ),
                ),
            )
            .update(
                {models.FlowExecution.workspace_snapshot: None},
                synchronize_session=False,
            )
        )
        if count:
            db.commit()
        return count

    def existing_ids(self, db: Session, ids: List[Any]) -> set:
        """Return the subset of ``ids`` that exist as flow execution rows.

        Used by the log persister to distinguish logs for a since-deleted
        execution (drop quietly) from real persistence failures. Ids that are
        not valid UUIDs cannot exist and are simply excluded from the result.

        Args:
            db: Database session.
            ids: Candidate execution ids (str or UUID).

        Returns:
            Set of canonical string forms of the ids that exist.
        """
        candidates: dict[uuid.UUID, str] = {}
        for raw_id in ids:
            try:
                candidates[uuid.UUID(str(raw_id))] = str(raw_id)
            except (ValueError, AttributeError, TypeError):
                continue
        if not candidates:
            return set()
        rows = (
            db.query(FlowExecution.id)
            .filter(FlowExecution.id.in_(list(candidates)))
            .all()
        )
        return {candidates[row[0]] for row in rows}

    def reserve_employee_event(
        self,
        db: Session,
        *,
        flow_id: uuid.UUID,
        account_id: str,
        event: Dict[str, Any],
        delivery_key: str,
    ) -> tuple[models.FlowExecution, bool]:
        """Atomically reserve one account-owned event, including concurrent replay."""
        from sqlalchemy.exc import IntegrityError
        from preloop.services.webhook_delivery_dedupe import is_delivery_key_conflict

        def existing() -> Optional[models.FlowExecution]:
            return (
                db.query(models.FlowExecution)
                .join(models.Flow)
                .filter(
                    models.FlowExecution.flow_id == flow_id,
                    models.Flow.account_id == uuid.UUID(account_id),
                    models.FlowExecution.webhook_delivery_key == delivery_key,
                )
                .first()
            )

        previous = existing()
        if previous is not None:
            return previous, True
        row = models.FlowExecution(
            flow_id=flow_id,
            status="PENDING",
            trigger_event_details=event,
            webhook_delivery_key=delivery_key,
        )
        db.add(row)
        try:
            db.commit()
        except IntegrityError as exc:
            db.rollback()
            if not is_delivery_key_conflict(exc):
                raise
            winner = existing()
            if winner is None:
                raise
            return winner, True
        db.refresh(row)
        return row, False

    def create(self, db: Session, obj_in: FlowExecutionCreate) -> FlowExecution:
        """Create a new flow execution (synchronous)."""
        values = obj_in.model_dump()
        normalize_execution_outcome(values)
        db_obj = FlowExecution(**values)
        db.add(db_obj)
        db.flush()  # Use flush instead of commit to stay in transaction
        return db_obj

    def update(
        self,
        db: Session,
        db_obj: FlowExecution,
        obj_in: FlowExecutionUpdate | dict[str, Any],
    ) -> FlowExecution:
        """Update an existing flow execution (synchronous).

        Args:
            db: Database session.
            db_obj: Execution to update.
            obj_in: Update schema, or a plain mapping of column values for
                columns the schema does not carry (such as
                ``trigger_event_details``).

        Returns:
            The updated execution.

        Raises:
            ValueError: A mapping names a key that is not a column.
        """
        if isinstance(obj_in, dict):
            unknown = set(obj_in) - {c.key for c in FlowExecution.__table__.columns}
            if unknown:
                raise ValueError(
                    "Unknown flow execution columns: " + ", ".join(sorted(unknown))
                )
            update_data = dict(obj_in)
        else:
            update_data = obj_in.model_dump(exclude_unset=True)
        from preloop.models.crud.execution_credentials import for_execution

        masker = for_execution(db, db_obj.id)
        for field in (
            "result",
            "error_message",
            "model_output_summary",
            "mcp_usage_logs",
            "actions_taken_summary",
            "execution_logs",
            "cli_session",
        ):
            if field in update_data:
                update_data[field] = masker.mask(update_data[field])
        if "result" in update_data:
            # Result writers may hold an old ORM snapshot while the runner
            # advances publication. Lock/read the current protected state and
            # preserve it in the same transaction as this terminal update.
            with db.no_autoflush:
                stored = (
                    db.query(
                        FlowExecution.result,
                        FlowExecution.result_schema_validation,
                        FlowExecution.startup_receipt,
                    )
                    .filter(FlowExecution.id == db_obj.id)
                    .with_for_update()
                    .first()
                )
            existing = stored[0] if stored is not None else None
            incoming = update_data["result"]
            if stored is not None and incoming is None and isinstance(existing, dict):
                validation, receipt = stored[1], stored[2]
                capture = (
                    receipt.get("_completion") if isinstance(receipt, dict) else None
                )
                late = (
                    isinstance(capture, dict)
                    and capture.get("reported_after_stop") is True
                )
                if (
                    isinstance(capture, dict)
                    and capture.get("result_captured_at")
                    and (
                        late
                        or (
                            isinstance(validation, dict)
                            and validation.get("valid") is True
                        )
                    )
                ):
                    incoming = existing
                    # A verdict computed for "no result" says nothing about the
                    # report that arrived late; that one was checked on its own.
                    if late or update_data.get("result_schema_validation") is None:
                        update_data.pop("result_schema_validation", None)
            if isinstance(incoming, dict):
                incoming = dict(incoming)
                incoming.pop("_private_publication", None)
            state = (
                existing.get("_private_publication")
                if isinstance(existing, dict)
                else None
            )
            if isinstance(state, dict):
                incoming = dict(incoming) if isinstance(incoming, dict) else {}
                incoming["_private_publication"] = state
                incoming.pop("trusted_publication", None)
                if (
                    state.get("phase") == "complete"
                    and isinstance(state.get("receipt"), dict)
                    and existing.get("trusted_publication") == state["receipt"]
                ):
                    incoming["trusted_publication"] = state["receipt"]
            if isinstance(existing, dict):
                for key in (
                    "pr_url",
                    "pr_source_branch",
                    "native_resume",
                    "continuation",
                    "pending_followup",
                    "pending_followup_comment_url",
                    "resume_count",
                ):
                    if key in existing:
                        incoming = dict(incoming) if isinstance(incoming, dict) else {}
                        incoming[key] = existing[key]
            update_data["result"] = incoming

        normalize_execution_outcome(update_data, db_obj)

        # Debug logging for metrics updates
        if "tool_calls_count" in update_data or "total_tokens" in update_data:
            logger.debug(
                f"CRUD update - Setting metrics on FlowExecution {db_obj.id}: "
                f"tool_calls_count={update_data.get('tool_calls_count')}, "
                f"total_tokens={update_data.get('total_tokens')}, "
                f"estimated_cost={update_data.get('estimated_cost')}"
            )
            logger.debug(
                f"Current DB values before update: tool_calls_count={db_obj.tool_calls_count}, "
                f"total_tokens={db_obj.total_tokens}, estimated_cost={db_obj.estimated_cost}"
            )

        for field, value in update_data.items():
            setattr(db_obj, field, value)

        db.flush()  # Use flush instead of commit to stay in transaction

        # Orchestrator, stop, and cancel finish a resume child through this
        # path rather than apply_runner_completion. Close the parked parent
        # so it does not stay RESUMING after the child is terminal.
        terminal_status = update_data.get("status")
        if terminal_status in self.PARK_PARENT_CLOSE_STATUSES:
            # Alert only once the decision links and report are durable together.
            result = update_data.get("result")
            if isinstance(result, dict) and (
                result.get("follow_ups") or result.get("reopen_requests")
            ):
                from .notification_delivery import publish

                flow = db.get(Flow, db_obj.flow_id)
                if (
                    flow
                    and (flow.agent_config or {}).get("report_kind")
                    == "delivery_report"
                ):
                    publish(
                        db,
                        flow.account_id,
                        f"delivery_report:{db_obj.id}",
                        "report_review",
                        phase=str(db_obj.id),
                    )
            self.close_parked_parent_for_resume(
                db,
                resume_execution_id=db_obj.id,
                status=terminal_status,
                end_time=getattr(db_obj, "end_time", None),
                commit=False,
            )

        # Debug logging after flush
        if "tool_calls_count" in update_data or "total_tokens" in update_data:
            logger.debug(
                f"After flush: tool_calls_count={db_obj.tool_calls_count}, "
                f"total_tokens={db_obj.total_tokens}, estimated_cost={db_obj.estimated_cost}"
            )

        return db_obj

    def bind_agent_control_command(
        self,
        db: Session,
        *,
        execution_id: Any,
        command_id: str,
        managed_agent_id: Any,
        runtime_session_id: Any = None,
        history_session_id: Any = None,
        session_reference: Optional[str] = None,
        commit: bool = True,
    ) -> Optional[FlowExecution]:
        """Bind a persistent Agent Control command to one flow execution.

        Stores the command id under ``AGENT_CONTROL_BINDING_KEY`` in
        ``trigger_event_details`` and sets ``agent_session_reference`` to
        ``control:{managed_agent_id}:{command_id}`` so the stop path can
        recover both ids without a migration.

        Args:
            db: Database session.
            execution_id: Flow execution to update.
            command_id: Persisted Agent Control command id.
            managed_agent_id: Target managed agent.
            runtime_session_id: Live control session at dispatch, if any.
            history_session_id: Tracking session minted for a new session.
            session_reference: Override for ``agent_session_reference``.
            commit: Whether to commit.

        Returns:
            The updated execution, or None when it does not exist.
        """
        execution = self.get(db, id=execution_id)
        if execution is None:
            return None
        details = dict(execution.trigger_event_details or {})
        details[AGENT_CONTROL_BINDING_KEY] = {
            "command_id": command_id,
            "managed_agent_id": str(managed_agent_id),
            "runtime_session_id": (
                str(runtime_session_id) if runtime_session_id else None
            ),
            "history_session_id": (
                str(history_session_id) if history_session_id else None
            ),
        }
        execution.trigger_event_details = details
        flag_modified(execution, "trigger_event_details")
        execution.agent_session_reference = session_reference or (
            f"control:{managed_agent_id}:{command_id}"
        )
        db.add(execution)
        if commit:
            db.commit()
            db.refresh(execution)
        else:
            db.flush()
        return execution

    def bind_approval_session(
        self,
        db: Session,
        *,
        execution_id: Any,
        account_id: str,
        managed_agent_id: str,
        session_id: str,
        cwd: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        """Bind a persistent execution's approval policy to one native session.

        The first hook call that presents this execution id records its
        native session id (and cwd) under ``AGENT_CONTROL_BINDING_KEY``.
        Later calls read the stored binding, so a second session cannot use
        the grant. Only the managed agent the execution was dispatched to
        can bind.

        Args:
            db: Database session.
            execution_id: Flow execution id.
            account_id: Caller's account.
            managed_agent_id: Managed agent the caller authenticated as.
            session_id: Native session id from the hook.
            cwd: Session working directory from the hook.

        Returns:
            The stored binding, or None when the execution is not a
            persistent dispatch to that agent in that account.
        """
        execution = (
            db.query(FlowExecution)
            .join(Flow, Flow.id == FlowExecution.flow_id)
            .filter(
                FlowExecution.id == execution_id,
                Flow.account_id == account_id,
            )
            .with_for_update(of=FlowExecution)
            .first()
        )
        if execution is None:
            return None
        details = dict(execution.trigger_event_details or {})
        binding = details.get(AGENT_CONTROL_BINDING_KEY)
        if not isinstance(binding, dict):
            db.commit()  # releases the row lock
            return None
        if str(binding.get("managed_agent_id")) != str(managed_agent_id):
            db.commit()  # releases the row lock
            return None
        if not binding.get("approval_session_id"):
            binding = {
                **binding,
                "approval_session_id": session_id,
                "approval_cwd": cwd if cwd and cwd.startswith("/") else None,
            }
            details[AGENT_CONTROL_BINDING_KEY] = binding
            execution.trigger_event_details = details
            flag_modified(execution, "trigger_event_details")
            db.add(execution)
            db.commit()
        else:
            db.commit()  # releases the row lock
        return dict(binding)

    def set_evidence_archive(
        self, db: Session, *, db_obj: FlowExecution, archive: bytes
    ) -> FlowExecution:
        """Persist the captured evidence pack archive (tar.gz bytes).

        Separate from ``update`` because the archive is binary and must never
        travel through the FlowExecutionUpdate schema (which is serialized to
        NATS for UI updates).
        """
        from preloop.models.crud.execution_credentials import for_execution

        db_obj.evidence_archive = for_execution(db, db_obj.id).mask_archive(archive)
        db.flush()
        return db_obj

    OPEN_ARTIFACT_PUT_STATUSES = (
        "PENDING",
        "INITIALIZING",
        "RUNNING",
    )

    def set_evidence_receipt(
        self, db: Session, *, db_obj: FlowExecution, receipt: dict[str, Any]
    ) -> FlowExecution:
        """Persist the evidence availability receipt without NATS binary payload.

        The receipt is metadata only (digest, size, expiry, status). It must
        not carry archive bytes or transport credentials.
        """
        db_obj.evidence_receipt = receipt  # type: ignore[assignment]
        db.flush()
        return db_obj

    def lock_for_artifact_put(
        self,
        db: Session,
        *,
        execution_id: uuid.UUID,
        require_open: bool = True,
    ) -> FlowExecution:
        """Lock the execution and refresh identity before authorizing a PUT.

        ``populate_existing`` replaces a stale identity-map status so a
        completion committed on another session is visible. External uploads
        pass ``require_open=True``; controller retention after terminal
        failure passes False.

        NO KEY UPDATE still excludes the status UPDATE of a terminal close,
        but lets concurrent usage, log and activity inserts take the KEY
        SHARE their foreign key needs instead of queueing behind the PUT.
        """
        execution = (
            db.query(FlowExecution)
            .filter(FlowExecution.id == execution_id)
            .populate_existing()
            .with_for_update(key_share=True)
            .first()
        )
        if execution is None:
            raise ValueError("artifact_execution_missing")
        if require_open and execution.status not in self.OPEN_ARTIFACT_PUT_STATUSES:
            raise ValueError("artifact_execution_closed")
        return execution

    def apply_runner_completion(
        self,
        db: Session,
        *,
        db_obj: FlowExecution,
        status: str,
        error: str | None = None,
        result: dict[str, Any] | None = None,
    ) -> FlowExecution:
        """Persist terminal runner status and sanitized result via CRUD.

        Protected publication keys are merged from the locked current row
        inside ``update``; this method does not refresh the whole identity.
        """
        if status in {"SUCCEEDED", "FAILED", "STOPPED"}:
            self.confirm_stop(db, execution_id=db_obj.id, commit=False)
        payload: dict[str, Any] = {
            "status": status,
            "end_time": datetime.now(timezone.utc),
        }
        if error:
            payload["error_message"] = error
        if result is not None:
            payload["result"] = result
        updated = self.update(db, db_obj=db_obj, obj_in=FlowExecutionUpdate(**payload))
        # A parked parent stays RESUMING until this child finishes; copy the
        # terminal status so the console does not keep a blue "Resuming" chip.
        # Prefer the payload timestamp when update() did not apply end_time.
        self.close_parked_parent_for_resume(
            db,
            resume_execution_id=updated.id,
            status=updated.status,
            end_time=getattr(updated, "end_time", None) or payload["end_time"],
            commit=False,
        )
        return updated

    def record_controller_failure(
        self,
        db: Session,
        *,
        execution_id: uuid.UUID,
        error_message: str,
        failure_category: str,
    ) -> bool:
        """Mark a live run FAILED before its runtime has been told to stop.

        Args:
            db: Database session; committed when the row changes.
            execution_id: The run being stopped.
            error_message: Why the controller stops it.
            failure_category: The category for that reason.

        Returns:
            False when the row was already terminal and is left alone.
        """
        execution = (
            db.query(models.FlowExecution)
            .filter(models.FlowExecution.id == execution_id)
            .populate_existing()
            .with_for_update()
            .one_or_none()
        )
        if execution is None or execution.status in self.TERMINAL_EXECUTION_STATUSES:
            db.commit()
            return False
        self.update(
            db,
            db_obj=execution,
            obj_in={
                "status": "FAILED",
                "error_message": error_message,
                "failure_category": failure_category,
                "end_time": datetime.now(timezone.utc),
            },
        )
        db.commit()
        return True

    def attach_interrupted_result(
        self,
        db: Session,
        *,
        db_obj: FlowExecution,
        result: dict[str, Any],
        validation: dict[str, Any] | None = None,
    ) -> bool:
        """Keep the result a runner reports for a run that was already stopped.

        A ceiling marks the row FAILED while the agent process is still alive,
        so its runner always reports second. The recorded status, category and
        message stay; only a missing result is filled in. The caller holds the
        row lock and commits.

        Args:
            db: Database session.
            db_obj: The locked, terminal execution.
            result: The sanitized document from the runner.
            validation: Result schema outcome for the document, if any.

        Returns:
            Whether the document was stored.
        """
        from preloop.services.flow_result_schema import has_agent_document

        if (
            db_obj.status == "SUCCEEDED"
            or has_agent_document(db_obj.result)
            or not has_agent_document(result)
        ):
            return False
        receipt = dict(db_obj.startup_receipt or {})
        completion = dict(receipt.get("_completion") or {})
        completion.update(
            result_captured_at=datetime.now(timezone.utc).isoformat(),
            result_source="file",
            reported_after_stop=True,
        )
        # A pending capture belongs to the controller, which settles it.
        if completion.get("capture_state") != "pending":
            completion["capture_state"] = "captured"
        receipt["_completion"] = completion
        self.update(
            db,
            db_obj=db_obj,
            obj_in={
                "startup_receipt": receipt,
                "result": {**(db_obj.result or {}), **result},
                "result_schema_validation": validation,
            },
        )
        return True

    def set_workspace_snapshot(
        self, db: Session, *, db_obj: FlowExecution, archive: Optional[bytes]
    ) -> FlowExecution:
        """Persist (or clear) the captured workspace snapshot (tar.gz bytes).

        Separate from ``update`` for the same reason as the evidence pack: the
        archive is binary and must never travel through the
        FlowExecutionUpdate schema that is serialized to NATS.
        """
        from preloop.models.crud.execution_credentials import for_execution

        db_obj.workspace_snapshot = (
            for_execution(db, db_obj.id).mask_archive(archive)
            if archive is not None
            else None
        )
        db.flush()
        return db_obj

    def capture_publication_recovery(
        self,
        db: Session,
        *,
        db_obj: FlowExecution,
        archive: bytes | None,
        workspace: bytes | None,
    ) -> FlowExecution:
        """Commit recovery bytes before a publisher destroys the owned agent runtime."""
        if archive is None and workspace is None:
            raise ValueError("Publication recovery artifacts are missing")
        try:
            if archive is not None:
                self.set_evidence_archive(db, db_obj=db_obj, archive=archive)
            if workspace is not None:
                self.set_workspace_snapshot(db, db_obj=db_obj, archive=workspace)
            db.commit()
        except Exception:
            db.rollback()
            raise
        return db_obj

    def get_trigger_details(self, db: Session, id: Any) -> Optional[dict[str, Any]]:
        """Read routing/trigger metadata without materializing execution payloads."""
        row = (
            db.query(models.FlowExecution.trigger_event_details)
            .filter(ordinary_execution(), models.FlowExecution.id == id)
            .first()
        )
        return row[0] if row is not None else None

    def get_for_runner(
        self,
        db: Session,
        id: Any,
        *,
        account_id: Any = None,
        refresh: bool = False,
    ) -> Optional[models.FlowExecution]:
        """Read runner metadata without materializing the saved workspace.

        Assignment ownership is checked by the caller; account scope is also
        applied where the handler previously required it. This does not change
        the full getter used by workspace recovery and download.
        """
        query = (
            db.query(models.FlowExecution)
            .options(defer(models.FlowExecution.workspace_snapshot, raiseload=True))
            .filter(models.FlowExecution.id == id)
        )
        if account_id:
            query = query.join(models.Flow).filter(models.Flow.account_id == account_id)
        if refresh:
            query = query.populate_existing()
        return query.first()

    def refresh_runner_metadata(
        self, db: Session, execution: models.FlowExecution
    ) -> None:
        """Reload metadata after lease clearing expires the locked execution.

        Explicit column names prevent SQLAlchemy's expired-identity refresh
        from fetching the workspace archive. The caller retains its completion
        row lock and transaction; expiration of other identities is preserved.
        """
        db.refresh(
            execution,
            attribute_names=[
                column.key
                for column in models.FlowExecution.__table__.columns
                if column.key != "workspace_snapshot"
            ],
        )

    def lock_for_runner_completion(
        self, db: Session, *, execution_id: uuid.UUID, account_id: uuid.UUID
    ) -> Optional[FlowExecution]:
        """Refresh and lock one owned execution without committing its transaction."""
        with db.no_autoflush:
            return (
                db.query(FlowExecution)
                .options(defer(models.FlowExecution.workspace_snapshot, raiseload=True))
                .join(Flow, Flow.id == FlowExecution.flow_id)
                .filter(FlowExecution.id == execution_id, Flow.account_id == account_id)
                .populate_existing()
                .with_for_update(of=FlowExecution)
                .one_or_none()
            )

    def bind_publication(
        self,
        db: Session,
        *,
        execution_id: uuid.UUID,
        pr_url: str,
        source_branch: Optional[str] = None,
        commit: bool = True,
    ) -> Optional[FlowExecution]:
        """Merge one publication under a row lock; never replace a different PR.

        The caller resolves ownership before calling this internal write. The
        lock protects concurrent result writers and refreshes stale ORM state.
        An identical URL (and branch, when supplied) is a no-op. Explicit
        adoption can defer commit to its thread-registration boundary.
        """
        with db.no_autoflush:
            execution = (
                db.query(FlowExecution)
                .filter(FlowExecution.id == execution_id)
                .populate_existing()
                .with_for_update()
                .one_or_none()
            )
        if execution is None:
            return None
        current = execution.result if isinstance(execution.result, dict) else {}
        stored_url = current.get("pr_url")
        if stored_url and stored_url != pr_url:
            from preloop.services.flow_pr_binding import normalize_pr_url

            stored_key = normalize_pr_url(stored_url) or stored_url
            incoming_key = normalize_pr_url(pr_url) or pr_url
            if stored_key != incoming_key:
                raise ValueError("Publishing execution binding changed")
        if (
            source_branch
            and current.get("pr_source_branch")
            and current["pr_source_branch"] != source_branch
        ):
            raise ValueError("Publishing execution binding changed")
        if current.get("pr_url") == pr_url and (
            not source_branch or current.get("pr_source_branch") == source_branch
        ):
            return execution
        execution.result = {
            **current,
            "pr_url": pr_url,
            **({"pr_source_branch": source_branch} if source_branch else {}),
        }
        db.flush()
        if commit:
            db.commit()
        return execution

    def set_cli_session(
        self, db: Session, *, db_obj: FlowExecution, cli_session: Optional[dict]
    ) -> FlowExecution:
        """Persist (or clear) the agent CLI session reference.

        Separate from ``update`` because the value is written from the log
        streaming task the moment the agent reports it (and from the terminal
        rescan fallback), outside any FlowExecutionUpdate round trip. Shape:
        ``{"agent_type": "opencode", "session_id": "ses_..."}``.
        """
        with db.no_autoflush:
            stored = (
                db.query(FlowExecution.cli_session)
                .filter(FlowExecution.id == db_obj.id)
                .with_for_update()
                .first()
            )
        existing = stored[0] if stored is not None else None
        if (
            isinstance(existing, dict)
            and isinstance(cli_session, dict)
            and existing.get("session_id") == cli_session.get("session_id")
        ):
            cli_session = {**existing, **cli_session}
        from preloop.models.crud.execution_credentials import for_execution

        db_obj.cli_session = for_execution(db, db_obj.id).mask(cli_session)
        db.flush()
        return db_obj

    def record_context_truncation(
        self,
        db: Session,
        *,
        execution_id: uuid.UUID | str,
        signal: dict[str, Any],
        message: str,
        category: str,
    ) -> None:
        """Keep prompt-loss evidence and fail the run under its row lock.

        A late usage record can correct a no-confirmation diagnosis or a
        claimed success. Unrelated terminal outcomes retain their diagnosis.
        """
        execution = (
            db.query(models.FlowExecution)
            .filter(models.FlowExecution.id == execution_id)
            .populate_existing()
            .with_for_update()
            .one_or_none()
        )
        if execution is None:
            return
        receipt = dict(execution.startup_receipt or {})
        receipt[category] = signal
        changes: dict[str, Any] = {"startup_receipt": receipt}
        replace_outcome = execution.status in self.LIVE_LAUNCH_STATUSES | {
            "PENDING",
            "SUCCEEDED",
        } or (
            execution.status == "FAILED"
            and execution.failure_category
            in {None, "unknown", "no_confirmation", category}
        )
        if replace_outcome:
            changes.update(
                status="FAILED",
                failure_category=category,
                error_message=message,
                end_time=execution.end_time or datetime.now(timezone.utc),
            )
        self.update(db, db_obj=execution, obj_in=changes)
        db.commit()

    def record_startup_receipt(
        self, db: Session, *, execution_id: uuid.UUID, receipt: dict[str, Any]
    ) -> None:
        """Persist the controller-observed startup receipt and commit.

        Args:
            db: Database session.
            execution_id: Execution the receipt describes.
            receipt: Bounded receipt fields; never agent output or credentials.
        """
        execution = (
            db.query(models.FlowExecution)
            .filter(models.FlowExecution.id == execution_id)
            .populate_existing()
            .with_for_update()
            .one_or_none()
        )
        if execution is None:
            return
        execution.startup_receipt = {  # type: ignore[assignment]
            **(execution.startup_receipt or {}),
            **receipt,
        }
        db.commit()

    def record_completion_evidence(
        self,
        db: Session,
        *,
        execution_id: uuid.UUID,
        facts: dict[str, Any],
        result: dict[str, Any] | None = None,
        validation: dict[str, Any] | None = None,
    ) -> None:
        """Commit a captured result independently of later finalization work.

        Args:
            db: Database session.
            execution_id: Controller-owned execution.
            facts: Controller observations, never parsed model claims.
            result: Captured document, or None to leave it untouched.
            validation: Capture-time schema outcome for this document.
        """
        execution = (
            db.query(models.FlowExecution)
            .filter(models.FlowExecution.id == execution_id)
            .populate_existing()
            .with_for_update()
            .one_or_none()
        )
        if execution is None:
            return
        receipt = dict(execution.startup_receipt or {})
        completion = dict(receipt.get("_completion") or {})
        failures = facts.get("post_result_failures")
        if failures:
            failures = list(
                dict.fromkeys(
                    [*(completion.get("post_result_failures") or []), *failures]
                )
            )
        completion.update(facts)
        if failures:
            completion["post_result_failures"] = failures
        receipt["_completion"] = completion
        changes: dict[str, Any] = {"startup_receipt": receipt}
        if result is not None:
            from preloop.services.flow_pr_binding import merge_result_with_brief

            changes["result"] = merge_result_with_brief(execution.result, result)
            changes["result_schema_validation"] = validation
        self.update(db, db_obj=execution, obj_in=changes)
        db.commit()

    #: Key in ``startup_receipt`` recording the commit status of the run.
    COMMIT_STATUS_KEY = "_commit_status"
    #: Final status attempts before the sweep stops trying.
    COMMIT_STATUS_MAX_ATTEMPTS = 3

    def _locked(self, db: Session, execution_id: Any) -> Any:
        return (
            db.query(models.FlowExecution)
            .filter(ordinary_execution(), models.FlowExecution.id == execution_id)
            .populate_existing()
            .with_for_update()
            .one_or_none()
        )

    def commit_status_record(self, execution: Any) -> dict[str, Any]:
        """The commit status record of an execution (empty when none).

        Shape: ``{"pending": {sha, context, refname, at}, "final": {state,
        claimed_at, attempts, posted_at?, gave_up?}}``.
        """
        receipt = getattr(execution, "startup_receipt", None)
        record: Any = (
            receipt.get(self.COMMIT_STATUS_KEY) if isinstance(receipt, dict) else None
        )
        return dict(record) if isinstance(record, dict) else {}

    def _write_commit_status(
        self, db: Session, execution: Any, record: dict[str, Any]
    ) -> None:
        receipt = dict(execution.startup_receipt or {})
        receipt[self.COMMIT_STATUS_KEY] = record
        self.update(db, db_obj=execution, obj_in={"startup_receipt": receipt})
        db.commit()

    def record_pending_commit_status(
        self,
        db: Session,
        *,
        execution_id: Any,
        sha: str,
        context: str,
        refname: str | None,
        eyes: dict[str, Any] | None = None,
    ) -> None:
        """Record that a pending commit status was set for this execution.

        Args:
            db: Database session.
            execution_id: The execution.
            sha: Commit the pending status was set on.
            context: Status context.
            refname: Source branch, when the provider needs one.
            eyes: GitHub reaction created by this execution, if any.
        """
        execution = self._locked(db, execution_id)
        if execution is None:
            return
        record = self.commit_status_record(execution)
        record["pending"] = {
            "sha": sha,
            "context": context,
            "refname": refname,
            "at": datetime.now(timezone.utc).isoformat(),
        }
        if eyes:
            record["pending"]["eyes"] = eyes
        self._write_commit_status(db, execution, record)

    def claim_final_commit_status(
        self,
        db: Session,
        *,
        execution_id: Any,
        state: str,
        stale_after: timedelta | None = None,
    ) -> bool:
        """Take the one right to set the final commit status of an execution.

        Exactly one terminal path wins: the claim is taken under the row
        lock and a posted final status is never claimed again. A claim whose
        post never completed can be taken over after ``stale_after`` (the
        settlement sweep), up to :data:`COMMIT_STATUS_MAX_ATTEMPTS`.

        Args:
            db: Database session.
            execution_id: The execution.
            state: Final state about to be posted.
            stale_after: Take over an unfinished claim older than this; None
                never takes one over.

        Returns:
            True when the caller should post the final status now. An
            execution without a row has nothing to record against, so its
            status is posted as before.
        """
        execution = self._locked(db, execution_id)
        if execution is None:
            return True
        record: dict[str, Any] = self.commit_status_record(execution)
        final: Any = record.get("final")
        now = datetime.now(timezone.utc)
        attempts = 0
        if isinstance(final, dict):
            if final.get("posted_at") or final.get("gave_up"):
                db.commit()
                return False
            claimed = _parse_iso(final.get("claimed_at"))
            if stale_after is None or (
                claimed is not None and now - claimed < stale_after
            ):
                db.commit()
                return False
            attempts = int(final.get("attempts") or 0)
            if attempts >= self.COMMIT_STATUS_MAX_ATTEMPTS:
                record["final"] = {**final, "gave_up": True}
                self._write_commit_status(db, execution, record)
                return False
        record["final"] = {
            "state": state,
            "claimed_at": now.isoformat(),
            "attempts": attempts + 1,
        }
        self._write_commit_status(db, execution, record)
        return True

    def record_final_commit_status(
        self,
        db: Session,
        *,
        execution_id: Any,
        posted: bool,
        handed_to: Any = None,
    ) -> None:
        """Record the outcome of a claimed final commit status post.

        Args:
            db: Database session.
            execution_id: The execution.
            posted: The provider accepted the status.
            handed_to: A continuation execution that set the final status on
                the same commit instead (a released park); nothing was posted
                for this execution and nothing will be.
        """
        execution = self._locked(db, execution_id)
        if execution is None:
            return
        record = self.commit_status_record(execution)
        final = dict(record.get("final") or {})
        if handed_to is not None:
            final["handed_to"] = str(handed_to)
            final["gave_up"] = True
        elif posted:
            final["posted_at"] = datetime.now(timezone.utc).isoformat()
        else:
            final["failed_at"] = datetime.now(timezone.utc).isoformat()
            if int(final.get("attempts") or 0) >= self.COMMIT_STATUS_MAX_ATTEMPTS:
                final["gave_up"] = True
        record["final"] = final
        self._write_commit_status(db, execution, record)

    def unsettled_commit_status_ids(
        self,
        db: Session,
        *,
        ended_within: timedelta,
        settle_after: timedelta,
        limit: int = 50,
    ) -> list[uuid.UUID]:
        """Terminal executions whose pending commit status was never replaced.

        Args:
            db: Database session.
            ended_within: Only executions that ended this recently.
            settle_after: Leave the finishing worker this long first.
            limit: Batch size.

        Returns:
            Execution ids, oldest end first.
        """
        model = models.FlowExecution
        record: Any = model.startup_receipt[self.COMMIT_STATUS_KEY]
        final: Any = model.startup_receipt[(self.COMMIT_STATUS_KEY, "final")]
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        rows: list[Any] = (
            db.query(model.id)
            .filter(
                model.status.in_(sorted(self.TERMINAL_EXECUTION_STATUSES)),
                model.end_time.isnot(None),
                model.end_time >= now - ended_within,
                model.end_time <= now - settle_after,
                record.has_key("pending"),  # noqa: W601 - JSONB operator
                or_(
                    ~record.has_key("final"),  # noqa: W601
                    ~(
                        final.has_key("posted_at")  # noqa: W601
                        | final.has_key("gave_up")  # noqa: W601
                    ),
                ),
            )
            .order_by(model.end_time.asc())
            .limit(max(1, min(limit, 200)))
            .all()
        )
        return [row[0] for row in rows]

    def settle_result_capture(
        self,
        db: Session,
        *,
        execution_id: uuid.UUID,
        captured: bool = False,
        source: str | None = None,
    ) -> None:
        """Settle capture in the same transaction as a controller terminal write.

        External stop/limit writes leave pending capture alone; only the
        controller that collected the artifacts calls this method.
        """
        execution = (
            db.query(models.FlowExecution)
            .filter(models.FlowExecution.id == execution_id)
            .populate_existing()
            .with_for_update()
            .one_or_none()
        )
        if execution is None:
            return
        receipt = execution.startup_receipt
        if not isinstance(receipt, dict):
            return
        facts = receipt.get("_completion")
        if not isinstance(facts, dict):
            return
        if (
            facts.get("capture_state") != "pending"
            and facts.get("finalization_state") != "pending"
        ):
            return
        facts = dict(facts)
        if captured:
            # The early commit may have failed. The controller is writing
            # its retained document in this same terminal transaction.
            facts.setdefault(
                "result_captured_at", datetime.now(timezone.utc).isoformat()
            )
            if source in {"native_structured_result", "file"}:
                facts.setdefault("result_source", source)
        state = (
            "captured"
            if captured
            or (
                facts.get("capture_state") == "captured"
                and execution.result is not None
            )
            or (facts.get("result_captured_at") and execution.result is not None)
            else "absent"
        )
        execution.startup_receipt = {
            **receipt,
            "_completion": {
                **facts,
                "capture_state": state,
                "finalization_state": "settled",
            },
        }
        db.flush()

    def current_completion_claim(
        self,
        db: Session,
        *,
        delivery_id: uuid.UUID,
        endpoint_id: uuid.UUID,
        claimed_at: datetime,
        attempt: int,
    ) -> tuple[models.WebhookDelivery, models.WebhookEndpoint] | None:
        """Reauthorize the same pending claim after waiting for a send slot."""
        from .ci_subscription import is_ci_endpoint

        row, target = models.WebhookDelivery, models.WebhookEndpoint
        current = db.execute(
            select(row, target)
            .join(target, target.id == row.endpoint_id)
            .where(
                row.id == delivery_id,
                row.endpoint_id == endpoint_id,
                row.status == "pending",
                row.claimed_at == claimed_at,
                row.attempt_count == attempt - 1,
            )
            .execution_options(populate_existing=True)
            .with_for_update(of=row)
        ).one_or_none()
        if current is None:
            return None
        delivery, endpoint = current
        if not self.check_claimed_completion(db, delivery=delivery, endpoint=endpoint):
            return None
        if not endpoint.active or is_ci_endpoint(endpoint):
            return None
        return delivery, endpoint

    def check_claimed_completion(
        self,
        db: Session,
        *,
        delivery: models.WebhookDelivery,
        endpoint: models.WebhookEndpoint,
    ) -> bool:
        """Record a denial before a claim can be parked or materialized."""
        from preloop.services.event_webhooks.visibility import (
            WITHHELD_REASON,
            completion_allowed,
        )

        if completion_allowed(db, delivery, endpoint.account_id):
            return True
        # Keep history and deduplication intact. No receiver was contacted.
        delivery.status = "dead"
        delivery.claimed_at = None
        delivery.last_error = WITHHELD_REASON
        return False

    def prepare_completion_delivery(
        self,
        db: Session,
        *,
        delivery: models.WebhookDelivery,
        endpoint: models.WebhookEndpoint,
        now: datetime,
    ) -> bool:
        """Defer a durable finished event until capture has settled.

        A confirmed stop with an expired controller claim can settle without
        its original worker. Unconfirmed runtime termination stays pending;
        waiting does not consume delivery attempts or fabricate an absence.

        Args:
            db: Outbox worker transaction.
            delivery: Claimed delivery row.
            endpoint: Delivery's endpoint.
            now: Worker observation time.

        Returns:
            Whether the refreshed envelope is ready for delivery.
        """
        from preloop.config import settings
        from preloop.models.crud.ci_subscription import is_ci_endpoint
        from preloop.services.event_webhooks.emitters import (
            flow_execution_finished_data,
        )
        from preloop.services.event_webhooks.events import EVENT_FLOW_EXECUTION_FINISHED
        from preloop.services.review_completion_evidence import result_availability

        if not self.check_claimed_completion(db, delivery=delivery, endpoint=endpoint):
            return False
        if delivery.event_type != EVENT_FLOW_EXECUTION_FINISHED:
            return True
        row = (
            db.query(models.FlowExecution, models.Flow)
            .join(models.Flow, models.Flow.id == models.FlowExecution.flow_id)
            .filter(
                models.FlowExecution.id == delivery.subject_id,
                models.Flow.account_id == delivery.account_id,
            )
            .first()
        )
        if row is None:
            return True
        execution, flow = row
        moment = now.replace(tzinfo=timezone.utc) if now.tzinfo is None else now

        def defer() -> bool:
            delivery.claimed_at = None
            delivery.next_attempt_at = (moment + timedelta(seconds=30)).replace(
                tzinfo=None
            )
            delivery.last_error = "result capture pending"
            return False

        if execution.status not in self.TERMINAL_EXECUTION_STATUSES:
            return defer()
        if result_availability(execution) == "pending":
            # The stop writer locks execution before enqueueing. Never wait
            # for that lock while the outbox worker holds a delivery lock.
            execution = (
                db.query(models.FlowExecution)
                .filter(models.FlowExecution.id == execution.id)
                .populate_existing()
                .with_for_update(skip_locked=True)
                .one_or_none()
            )
            if execution is None:
                return defer()
            heartbeat = (
                execution.orchestrator_heartbeat_at
                or execution.orchestrator_claimed_at
                or execution.end_time
            )
            if heartbeat is not None and heartbeat.tzinfo is None:
                heartbeat = heartbeat.replace(tzinfo=timezone.utc)
            stale = heartbeat is not None and heartbeat <= moment - timedelta(
                seconds=max(1, settings.flow_execution_claim_stale_seconds)
            )
            never_launched = (
                execution.launch_requested_at is None
                and execution.agent_session_reference is None
            )
            if execution.status == "STOPPED" and (
                never_launched or (execution.stop_confirmed_at is not None and stale)
            ):
                self.settle_result_capture(db, execution_id=execution.id)
            if result_availability(execution) == "pending":
                return defer()
        if is_ci_endpoint(endpoint):
            # The send path reauthorizes and materializes CI payloads just
            # before POST. Keep transient authorization failures there so
            # existing attempt accounting and retry policy still apply.
            return True
        if delivery.payload.get("data", {}).get("status") != execution.status:
            # A retry can reuse an execution id. Preserve the earlier
            # terminal event instead of rewriting it into the later outcome.
            return True
        data = flow_execution_finished_data(
            execution,
            flow,
            status=execution.status,
            failure_category=execution.failure_category,
            db=db,
        )
        delivery.payload = {**delivery.payload, "data": data}
        delivery.last_error = None
        return True

    def record_native_resume(
        self, db: Session, *, execution_id: uuid.UUID, outcome: dict
    ) -> None:
        """Persist only the native resume outcome, never session content."""
        execution = self.get(db, id=execution_id)
        if execution is None:
            return
        execution.result = {
            **(execution.result or {}),
            "native_resume": {
                key: outcome[key]
                for key in ("mode", "reason", "session_id")
                if key in outcome
            },
        }
        db.commit()

    def get_by_flow(
        self,
        db: Session,
        flow_id: uuid.UUID,
        skip: int = 0,
        limit: int = 100,
        account_id: Optional[str] = None,
        order_by_completion: bool = False,
    ) -> List[FlowExecution]:
        """Get flow executions for a specific flow (synchronous).

        Args:
            db: Database session.
            flow_id: Flow whose executions to return.
            skip: Number of rows to skip.
            limit: Maximum number of rows to return.
            account_id: When set, keep only executions whose flow belongs
                to this account.
            order_by_completion: When true, order by completion time
                (``end_time``, falling back to ``start_time``) newest first.
                The default stays start time, which other callers use.
        """
        query = db.query(FlowExecution).filter(FlowExecution.flow_id == flow_id)
        if order_by_completion:
            completed_at = func.coalesce(
                FlowExecution.end_time, FlowExecution.start_time
            )
            query = query.order_by(completed_at.desc(), FlowExecution.start_time.desc())
        else:
            query = query.order_by(FlowExecution.start_time.desc())
        query = query.join(Flow).filter(ordinary_flow())
        if account_id:
            query = query.filter(Flow.account_id == account_id)
        return query.offset(skip).limit(limit).all()

    def latest_with_result(
        self,
        db: Session,
        *,
        flow_id: Any,
        account_id: Optional[str] = None,
        exclude_execution_id: Any = None,
        succeeded_only: bool = False,
    ) -> Optional[FlowExecution]:
        """Newest execution of this flow that stored a result artifact.

        ``succeeded_only`` skips runs that did not end SUCCEEDED, for a
        caller whose baseline must be a completed report rather than a
        failed run's error result.

        Backs the ``previous_result_execution_id: "last"`` payload
        sentinel, which is how a scheduled review run diffs against its own
        previous run: a schedule cannot know an execution id in advance,
        and a pinned id would freeze every future run against one baseline.
        The current execution is excluded explicitly, so a run started
        before the query cannot pick itself.
        """
        # "Stored a result" means a JSON document, not the JSON literal
        # ``null``: a row created with ``result=None`` persists as JSON null,
        # which satisfies ``IS NOT NULL`` and would otherwise be picked as a
        # baseline that contains nothing.
        query = db.query(FlowExecution).filter(
            FlowExecution.flow_id == flow_id,
            FlowExecution.result.isnot(None),
            func.jsonb_typeof(FlowExecution.result) != "null",
        )
        if exclude_execution_id:
            query = query.filter(FlowExecution.id != exclude_execution_id)
        if succeeded_only:
            query = query.filter(FlowExecution.status == "SUCCEEDED")
        query = query.join(Flow).filter(ordinary_flow())
        if account_id:
            query = query.filter(Flow.account_id == account_id)
        return query.order_by(FlowExecution.start_time.desc()).first()

    def published_default_branch_fixes(
        self,
        db: Session,
        *,
        flow_id: uuid.UUID,
        account_id: uuid.UUID,
        candidates: Mapping[str, bool],
    ) -> set[str]:
        """Identify open URLs this flow published as default-branch repairs.

        Args:
            db: Scoped read session.
            flow_id: Flow that must have published the pull request.
            account_id: Account owning the flow.
            candidates: Forge URLs mapped to whether their current title identifies a repair.

        Returns:
            Candidate URLs with a matching publication and red evidence.
        """
        url = FlowExecution.result["pr_url"].astext
        red = func.jsonb_typeof(FlowExecution.result["default_branch_red"]) == "object"
        rows = db.execute(
            select(url, red)
            .select_from(FlowExecution)
            .join(Flow, Flow.id == FlowExecution.flow_id)
            .where(
                FlowExecution.flow_id == flow_id,
                ordinary_flow(),
                Flow.account_id == account_id,
                url.in_(candidates),
            )
        )
        return {
            href
            for href, red_at_publication in rows
            if red_at_publication or candidates[href]
        }

    def list_outcomes(
        self,
        db: Session,
        *,
        flow_id: Any,
        account_id: Any,
        since: Optional[datetime] = None,
        limit: int = 200,
    ) -> List[Dict[str, Any]]:
        """Lean outcome rows of one flow's executions, newest first.

        Reads only the columns value reporting needs (status, times, result,
        tokens, cost), never the evidence archive or workspace snapshot.

        Args:
            db: Database session.
            flow_id: Flow whose executions to read.
            account_id: Owning account of the flow.
            since: Only executions started at or after this time.
            limit: Maximum rows.

        Returns:
            Dicts with ``id``, ``status``, ``start_time``, ``end_time``,
            ``result``, ``total_tokens`` and ``estimated_cost``.
        """
        query = (
            db.query(
                FlowExecution.id,
                FlowExecution.status,
                FlowExecution.start_time,
                FlowExecution.end_time,
                FlowExecution.result,
                FlowExecution.total_tokens,
                FlowExecution.estimated_cost,
            )
            .join(Flow, Flow.id == FlowExecution.flow_id)
            .filter(
                ordinary_flow(),
                FlowExecution.flow_id == flow_id,
                Flow.account_id == account_id,
            )
        )
        if since is not None:
            query = query.filter(FlowExecution.start_time >= since)
        rows = query.order_by(FlowExecution.start_time.desc()).limit(limit).all()
        return [dict(row._mapping) for row in rows]

    def completed_merge_audits(
        self,
        db: Session,
        *,
        account_id: str,
        since: Optional[datetime] = None,
        limit: int = 500,
    ) -> List[FlowExecution]:
        """SUCCEEDED runs of this account's merge-audit flows, newest first.

        A merge-audit flow is one whose ``agent_config.lifecycle_kind`` is
        ``merge_audit`` (preset 013). ``agent_config`` is plain JSON, so the
        flows are picked in Python; an account has few flows. Backs the
        Delivery Report's audit reuse: a closed issue with a completed audit
        is not assessed again.
        """
        if not account_id:
            return []
        flow_ids = [
            flow.id
            for flow in db.query(Flow)
            .filter(ordinary_flow(), Flow.account_id == account_id)
            .all()
            if isinstance(flow.agent_config, dict)
            and flow.agent_config.get("lifecycle_kind") == "merge_audit"
        ]
        if not flow_ids:
            return []
        query = db.query(FlowExecution).filter(
            FlowExecution.flow_id.in_(flow_ids),
            FlowExecution.status == "SUCCEEDED",
            FlowExecution.result.isnot(None),
        )
        if since is not None:
            query = query.filter(FlowExecution.start_time >= since)
        return query.order_by(FlowExecution.start_time.desc()).limit(limit).all()

    def list_delivery_reports(
        self,
        db: Session,
        *,
        account_id: str,
        skip: int = 0,
        limit: int = 25,
        since: Optional[datetime] = None,
    ) -> Tuple[List[FlowExecution], int]:
        """Runs of this account's Delivery Report flows that stored a result.

        A Delivery Report flow is one whose ``agent_config.report_kind`` is
        ``delivery_report`` (preset 022). ``agent_config`` is plain JSON, so
        the flows are picked in Python, as for merge audits. Newest first.

        Returns:
            The page of executions and the total that matched the filter.
        """
        if not account_id:
            return [], 0
        flow_ids = [
            flow.id
            for flow in db.query(Flow)
            .filter(ordinary_flow(), Flow.account_id == account_id)
            .all()
            if isinstance(flow.agent_config, dict)
            and flow.agent_config.get("report_kind") == "delivery_report"
        ]
        if not flow_ids:
            return [], 0
        query = db.query(FlowExecution).filter(
            FlowExecution.flow_id.in_(flow_ids),
            or_(
                func.jsonb_typeof(FlowExecution.result) == "object",
                FlowExecution.status.in_(["FAILED", "TIMEOUT", "TIMED_OUT"]),
            ),
        )
        if since is not None:
            query = query.filter(FlowExecution.start_time >= since)
        total = query.count()
        rows = (
            query.order_by(FlowExecution.start_time.desc(), FlowExecution.id.desc())
            .offset(skip)
            .limit(limit)
            .all()
        )
        return rows, total

    def report_scheduled_failure_streaks(
        self, db: Session, *, account_id: str, threshold: int = 2
    ) -> List[Dict[str, Any]]:
        """Delivery Report flows whose latest scheduled runs all failed.

        Only runs a schedule started count (their trigger payload carries
        ``scheduled_at``); manual runs neither start nor break a streak.
        Stopped and still-running runs are skipped.

        Args:
            db: Database session.
            account_id: The account whose report flows are read.
            threshold: Consecutive failed scheduled runs that flag a flow.

        Returns:
            One entry per flagged flow: ``flow_id``, ``flow_name``,
            ``consecutive_failures``, ``first_failed_at``,
            ``latest_execution_id``, ``latest_failed_at``,
            ``latest_failure_category`` and ``latest_error_message``.
        """
        from preloop.services.flow_failure_category import FAILURE_STATUSES

        if not account_id:
            return []
        flows = [
            flow
            for flow in db.query(Flow)
            .filter(ordinary_flow(), Flow.account_id == account_id)
            .all()
            if isinstance(flow.agent_config, dict)
            and flow.agent_config.get("report_kind") == "delivery_report"
        ]
        flagged: List[Dict[str, Any]] = []
        for flow in flows:
            scheduled = db.query(FlowExecution).filter(
                FlowExecution.flow_id == flow.id, scheduled_run_expression()
            )
            succeeded_at = (
                scheduled.filter(FlowExecution.status == "SUCCEEDED")
                .with_entities(func.max(FlowExecution.start_time))
                .scalar()
            )
            streak = scheduled.filter(FlowExecution.status.in_(FAILURE_STATUSES))
            if succeeded_at is not None:
                streak = streak.filter(FlowExecution.start_time > succeeded_at)
            count, first = streak.with_entities(
                func.count(FlowExecution.id), func.min(FlowExecution.start_time)
            ).one()
            if count < max(threshold, 1):
                continue
            latest = (
                streak.with_entities(
                    FlowExecution.id,
                    FlowExecution.start_time,
                    FlowExecution.failure_category,
                    FlowExecution.error_message,
                )
                .order_by(FlowExecution.start_time.desc(), FlowExecution.id.desc())
                .first()
            )
            if latest is None:  # Removed between the two reads.
                continue
            flagged.append(
                {
                    "flow_id": flow.id,
                    "flow_name": flow.name,
                    "consecutive_failures": int(count),
                    "first_failed_at": first,
                    "latest_execution_id": latest.id,
                    "latest_failed_at": latest.start_time,
                    "latest_failure_category": latest.failure_category,
                    "latest_error_message": latest.error_message,
                }
            )
        return flagged

    def claim_report_failure_notice(
        self, db: Session, *, execution_id: Any, account_id: Any
    ) -> bool:
        """Persist a per-run claim before SMTP, serialized across workers."""
        row = (
            db.query(models.FlowExecution)
            .join(models.Flow)
            .filter(
                models.FlowExecution.id == execution_id,
                ordinary_flow(),
                models.Flow.account_id == account_id,
            )
            .populate_existing()
            .with_for_update(of=models.FlowExecution)
            .first()
        )
        if row is None or row.status not in {"FAILED", "TIMEOUT", "TIMED_OUT"}:
            db.commit()
            return False
        result = dict(row.result) if isinstance(row.result, dict) else {}
        if "failure_notice" in result:
            db.commit()
            return False
        row.result = {
            **result,
            "failure_notice": {
                "status": "claimed",
                "at": datetime.now(timezone.utc).isoformat(),
            },
        }
        db.commit()
        return True

    def finish_report_failure_notice(
        self,
        db: Session,
        *,
        execution_id: Any,
        account_id: Any,
        record: Dict[str, Any],
    ) -> None:
        """Record the send outcome without overwriting other result fields."""
        row = (
            db.query(models.FlowExecution)
            .join(models.Flow)
            .filter(
                models.FlowExecution.id == execution_id,
                ordinary_flow(),
                models.Flow.account_id == account_id,
            )
            .populate_existing()
            .with_for_update(of=models.FlowExecution)
            .first()
        )
        if row is not None:
            result = dict(row.result) if isinstance(row.result, dict) else {}
            row.result = {**result, "failure_notice": record}
            db.commit()

    def delivery_reports_with_proposals(
        self, db: Session, *, account_id: str, limit: int = 100
    ) -> List[models.FlowExecution]:
        """Newest candidate reports, filtering settled actions before the bound.

        There is no age cutoff: an older undecided report survives any number
        of newer reports whose proposals are already settled. Staleness and
        claim liveness are checked by the view only for these bounded rows.
        """
        result = models.FlowExecution.result

        def pending(section: str, kind: str) -> ColumnElement[bool]:
            entries = (
                func.jsonb_array_elements(
                    case(
                        (
                            func.jsonb_typeof(result[section]) == "array",
                            result[section],
                        ),
                        else_=literal([], type_=JSONB),
                    )
                )
                .table_valued(column("value", JSONB), with_ordinality="ordinality")
                .render_derived(name=kind)
            )
            entry = entries.c.value
            key = (
                (literal("reopen:") + entry["ref"].astext)
                if kind == "reopen"
                else (literal("follow_up:") + cast(entries.c.ordinality - 1, String))
            )
            status = result["proposal_actions"][key]["status"].astext
            eligible = (
                and_(
                    func.coalesce(entry["ref"].astext, "") != "",
                    func.coalesce(entry["applied"].astext, "false") != "true",
                )
                if kind == "reopen"
                else func.coalesce(entry["issue_url"].astext, "") == ""
            )
            return (
                select(1)
                .select_from(entries)
                .where(
                    eligible,
                    func.coalesce(status, "").notin_(("applied", "dismissed")),
                )
                .correlate(models.FlowExecution)
                .exists()
            )

        return (
            db.query(models.FlowExecution)
            .join(models.Flow)
            .options(
                load_only(
                    models.FlowExecution.id,
                    models.FlowExecution.start_time,
                    models.FlowExecution.result,
                )
            )
            .filter(
                ordinary_flow(),
                models.Flow.account_id == account_id,
                models.Flow.agent_config["report_kind"].as_string()
                == "delivery_report",
                or_(
                    pending("follow_ups", "follow_up"),
                    pending("reopen_requests", "reopen"),
                ),
            )
            .order_by(models.FlowExecution.start_time.desc())
            .limit(limit)
            .all()
        )

    def get_delivery_report(
        self, db: Session, *, execution_id: Any, account_id: str
    ) -> Optional[FlowExecution]:
        """One Delivery Report run of this account, or None."""
        row = (
            db.query(FlowExecution)
            .join(Flow)
            .filter(
                ordinary_flow(),
                FlowExecution.id == execution_id,
                Flow.account_id == account_id,
            )
            .first()
        )
        if row is None:
            return None
        config = row.flow.agent_config if row.flow is not None else None
        if not (
            isinstance(config, dict) and config.get("report_kind") == "delivery_report"
        ):
            return None
        return row

    def set_delivery_report_action(
        self,
        db: Session,
        *,
        execution_id: Any,
        key: str,
        record: Optional[Dict[str, Any]],
        claim: bool = False,
    ) -> Optional[Dict[str, Any]]:
        """Write or clear one decision in a report's ``proposal_actions``.

        The run's row is locked for the read and the write, so two clicks on
        the same proposal cannot both claim it. Every other key of the
        stored result (including the private publication state) is kept.

        Args:
            db: Session.
            execution_id: The Delivery Report run.
            key: The proposal key, ``follow_up:<index>`` or ``reopen:<ref>``.
            record: The decision to store, or None to clear the key.
            claim: Only write when the key holds no decision yet.

        Returns:
            The decision already stored when ``claim`` found one, else None.
        """
        row = (
            db.query(FlowExecution)
            .filter(FlowExecution.id == execution_id)
            .with_for_update()
            .first()
        )
        if row is None or not isinstance(row.result, dict):
            return None
        result = dict(row.result)
        raw = result.get("proposal_actions")
        actions = dict(raw) if isinstance(raw, dict) else {}
        existing = actions.get(key)
        if claim and isinstance(existing, dict):
            db.commit()
            return existing
        if record is None:
            actions.pop(key, None)
        else:
            actions[key] = record
        result["proposal_actions"] = actions
        row.result = result
        db.commit()
        return None

    def flow_has_succeeded(self, db: Session, *, flow_id: Any) -> bool:
        """Whether any run of the flow ever finished SUCCEEDED."""
        return (
            db.query(FlowExecution.id)
            .filter(
                FlowExecution.flow_id == flow_id,
                FlowExecution.status == "SUCCEEDED",
            )
            .first()
            is not None
        )

    def last_successful_scheduled_at(
        self, db: Session, *, flow_id: Any
    ) -> Optional[str]:
        """``scheduled_at`` of this flow's newest SUCCEEDED scheduled run.

        Read from the trigger payload the schedule tick wrote, so the value
        is the tick time the run saw, not when it finished. None when no
        scheduled run of the flow has succeeded yet.
        """
        scheduled_at = FlowExecution.trigger_event_details["payload"][
            "scheduled_at"
        ].astext
        row = (
            db.query(scheduled_at)
            .filter(
                FlowExecution.flow_id == flow_id,
                FlowExecution.status == "SUCCEEDED",
                scheduled_at.isnot(None),
            )
            .order_by(FlowExecution.start_time.desc())
            .first()
        )
        return row[0] if row else None

    # --- Pre-check outcomes (#2541) ------------------------------------------

    #: Status of an execution a pre-check skipped: inserted already terminal,
    #: no agent, no tokens, no cost.
    STATUS_SKIPPED = "SKIPPED"

    def last_non_skipped(self, db: Session, *, flow_id: Any) -> Optional[FlowExecution]:
        """Newest execution of the flow that a pre-check neither skipped nor failed.

        The cursor ``since: last_run`` and ``max_skip_hours`` read: a skip
        must not move it, or work that arrived during a quiet period would
        be lost.

        Args:
            db: Database session.
            flow_id: Flow to read.

        Returns:
            The execution, or None when every execution so far was skipped
            or failed in its pre-check (or there is none).
        """
        decision = FlowExecution.trigger_event_details["payload"]["precheck"][
            "decision"
        ].astext
        return (
            db.query(FlowExecution)
            .options(
                load_only(
                    FlowExecution.id,
                    FlowExecution.status,
                    FlowExecution.start_time,
                    FlowExecution.trigger_event_details,
                )
            )
            .filter(
                FlowExecution.flow_id == flow_id,
                FlowExecution.status != self.STATUS_SKIPPED,
                # A pre-check failure read nothing from the tracker either:
                # it must not move the cursor, or the window it failed to read
                # would be skipped by the next successful evaluation.
                or_(
                    decision.is_(None),
                    decision != "fail",
                ),
            )
            .order_by(FlowExecution.start_time.desc())
            .first()
        )

    def active_holds(
        self, db: Session, *, flow_ids: Any, account_id: Any = None
    ) -> Dict[str, Dict[str, Any]]:
        """Flows the account governor is holding right now (#2542).

        A flow is held when its newest execution is a ``SKIPPED`` row whose
        pre-check reason is ``held``. Consecutive holds fold into that row,
        so its ``first_skipped_at`` is when the hold began; a run, a failure
        or another skip reason starts a new row and ends the hold.

        Args:
            db: Database session.
            flow_ids: Flows to read.
            account_id: When given, nothing is held unless this account's
                governor policy is enabled: switching the policy off ends
                every hold at once, not at each flow's next tick.

        Returns:
            ``{flow_id: {"held_by", "held_since", "governor"}}`` for the held
            flows only; ``held_since`` is an ISO 8601 string.
        """
        ids = list(flow_ids)
        if not ids:
            return {}
        if account_id is not None:
            from preloop.models.crud.flow_governor_policy import (
                crud_flow_governor_policy,
            )

            policy = crud_flow_governor_policy.get_for_account(
                db, account_id=account_id
            )
            if policy is None or not policy.enabled:
                return {}
        rows = (
            db.query(
                FlowExecution.flow_id,
                FlowExecution.status,
                FlowExecution.start_time,
                FlowExecution.trigger_event_details["payload"]["precheck"].label(
                    "precheck"
                ),
            )
            .filter(FlowExecution.flow_id.in_(ids))
            .distinct(FlowExecution.flow_id)
            .order_by(FlowExecution.flow_id, FlowExecution.start_time.desc())
            .all()
        )
        holds: Dict[str, Dict[str, Any]] = {}
        for row in rows:
            document = row.precheck if isinstance(row.precheck, dict) else {}
            if row.status != self.STATUS_SKIPPED or document.get("reason") != "held":
                continue
            governor = document.get("governor")
            governor = governor if isinstance(governor, dict) else {}
            since = document.get("first_skipped_at") or (
                row.start_time.isoformat() if row.start_time else None
            )
            holds[str(row.flow_id)] = {
                "held_by": governor.get("held_by"),
                "held_since": since,
                "governor": governor,
            }
        return holds

    def record_precheck_skip(
        self,
        db: Session,
        *,
        flow_id: Any,
        trigger_event_details: Dict[str, Any],
        reason: str,
        summary: str,
        now: Optional[datetime] = None,
    ) -> FlowExecution:
        """Record a skipped tick, folding it into the previous skip if any.

        When the flow's newest execution is already ``SKIPPED`` for the same
        reason, that row is updated instead of inserting another: its
        ``end_time`` moves to now and ``payload.precheck.skip_count`` grows by
        one. A run, a failure or a different reason starts a new row.

        Args:
            db: Database session; committed here.
            flow_id: Flow the tick belongs to.
            trigger_event_details: Trigger snapshot with the decision document
                at ``payload.precheck``.
            reason: Skip reason (``nothing_to_do`` ...), the fold key.
            summary: One-line summary for ``model_output_summary``.
            now: Clock override for tests.

        Returns:
            The inserted or folded execution.
        """
        moment = now or datetime.now(timezone.utc)
        stamp = moment.isoformat()
        newest = (
            db.query(FlowExecution)
            .filter(FlowExecution.flow_id == flow_id)
            .order_by(FlowExecution.start_time.desc())
            .with_for_update()
            .first()
        )
        if newest is not None and newest.status == self.STATUS_SKIPPED:
            details = dict(newest.trigger_event_details or {})
            payload = dict(details.get("payload") or {})
            previous = payload.get("precheck")
            if isinstance(previous, dict) and previous.get("reason") == reason:
                incoming = dict(
                    (trigger_event_details.get("payload") or {}).get("precheck") or {}
                )
                count = int(previous.get("skip_count") or 1) + 1
                incoming.update(
                    {
                        "skip_count": count,
                        "first_skipped_at": previous.get("first_skipped_at") or stamp,
                        "last_skipped_at": stamp,
                    }
                )
                payload["precheck"] = incoming
                details["payload"] = payload
                newest.trigger_event_details = details
                newest.end_time = moment
                newest.model_output_summary = summary
                db.commit()
                db.refresh(newest)
                return newest
        details = dict(trigger_event_details)
        payload = dict(details.get("payload") or {})
        document = dict(payload.get("precheck") or {})
        document.update(
            {"skip_count": 1, "first_skipped_at": stamp, "last_skipped_at": stamp}
        )
        payload["precheck"] = document
        details["payload"] = payload
        execution = self.create(
            db,
            obj_in=FlowExecutionCreate(
                flow_id=flow_id,
                status=self.STATUS_SKIPPED,
                start_time=moment,
                end_time=moment,
                trigger_event_details=details,
                model_output_summary=summary,
            ),
        )
        if document.get("governor"):
            from datetime import timedelta
            from .flow_governor_policy import crud_flow_governor_policy
            from .notification_delivery import publish
            from preloop.models import models

            flow = db.get(models.Flow, flow_id)
            policy = crud_flow_governor_policy.get_for_account(
                db, account_id=flow.account_id
            )
            if policy and policy.enabled and policy.escalate_after_hours:
                publish(
                    db,
                    flow.account_id,
                    f"governor-hold:{flow_id}",
                    "governor",
                    phase=str(execution.id),
                    due=moment.replace(tzinfo=None)
                    + timedelta(hours=policy.escalate_after_hours),
                )
        db.commit()
        db.refresh(execution)
        return execution

    def record_precheck_failure(
        self,
        db: Session,
        *,
        flow_id: Any,
        trigger_event_details: Dict[str, Any],
        error_message: str,
        failure_category: str,
        now: Optional[datetime] = None,
    ) -> FlowExecution:
        """Insert a ``FAILED`` execution for a pre-check that could not decide.

        The row is terminal on insert; no agent was started for it.

        Args:
            db: Database session; committed here.
            flow_id: Flow the trigger belongs to.
            trigger_event_details: Trigger snapshot with the decision document
                at ``payload.precheck``.
            error_message: Names the check and the cause; no credentials.
            failure_category: ``precheck_failed`` or ``flow_config``.
            now: Clock override for tests.

        Returns:
            The new execution.
        """
        moment = now or datetime.now(timezone.utc)
        execution = self.create(
            db,
            obj_in=FlowExecutionCreate(
                flow_id=flow_id,
                status="FAILED",
                start_time=moment,
                end_time=moment,
                trigger_event_details=trigger_event_details,
                error_message=error_message,
                failure_category=failure_category,
            ),
        )
        db.commit()
        db.refresh(execution)
        return execution

    #: Statuses that still own a resource, including queued and parked runs.
    RESOURCE_ACTIVE_STATUSES = (
        "PENDING",
        "QUEUED",
        "INITIALIZING",
        "STARTING",
        "RUNNING",
        "WAITING_FOR_HUMAN",
        "WAITING_FOR_CHILDREN",
    )
    PRECHECK_ACTIVE_STATUSES = RESOURCE_ACTIVE_STATUSES

    def active_pull_request_urls(
        self, db: Session, *, account_id: Any, limit: int = 500
    ) -> List[str]:
        """Pull request URLs that a non-terminal execution is bound to.

        An execution is bound to a pull request when the pull request
        triggered it (``payload.pull_request.html_url``, or the issue a
        comment was made on) or when the run publishes to it
        (``result.pr_url``). Read across every flow of the account: whoever
        is working on the pull request, the pre-check leaves it alone.

        Args:
            db: Database session.
            account_id: Account whose executions count.
            limit: Most executions read.

        Returns:
            Raw URLs, not normalized; the caller normalizes.
        """
        details = FlowExecution.trigger_event_details
        rows = (
            db.query(
                FlowExecution.result["pr_url"].astext,
                details["payload"]["pull_request"]["html_url"].astext,
                details["payload"]["issue"]["pull_request"]["html_url"].astext,
            )
            .join(Flow, Flow.id == FlowExecution.flow_id)
            .filter(
                ordinary_flow(),
                Flow.account_id == account_id,
                FlowExecution.status.in_(self.PRECHECK_ACTIVE_STATUSES),
            )
            .order_by(FlowExecution.start_time.desc())
            .limit(limit)
            .all()
        )
        return [url for row in rows for url in row if url]

    def get_by_result_pr_url(
        self,
        db: Session,
        flow_id: Any,
        pr_url: str,
    ) -> Optional[FlowExecution]:
        """Return the newest execution of this flow that recorded ``pr_url``.

        Matches ``FlowExecution.result['pr_url']`` exactly so resume does not
        depend on a recency window. Callers should pass a normalized URL.
        """
        if not pr_url:
            return None
        return (
            db.query(FlowExecution)
            .filter(
                ordinary_execution(),
                FlowExecution.flow_id == flow_id,
                FlowExecution.result["pr_url"].astext == pr_url,
            )
            .order_by(FlowExecution.start_time.desc())
            .first()
        )

    def get_by_batch(
        self,
        db: Session,
        batch_id: uuid.UUID,
        account_id: Optional[str] = None,
        *,
        without_workspace: bool = False,
    ) -> List[FlowExecution]:
        """Get all executions created by one matrix/batch trigger.

        Ordered by creation time as a stable default; note this does NOT
        guarantee matrix-cell order (ids are random UUIDs and created_at has
        limited resolution) — callers that need cell order must sort by the
        recorded matrix index, as the batch listing endpoint does. Batches are
        capped at trigger time, so no pagination is needed. The flow
        relationship is eagerly loaded because callers render flow names per
        row. Set without_workspace for response projections that never read
        the saved archive; default callers retain the full row.
        """
        query = (
            db.query(FlowExecution)
            .options(joinedload(FlowExecution.flow))
            .filter(FlowExecution.batch_id == batch_id)
            .order_by(FlowExecution.created_at.asc(), FlowExecution.id.asc())
        )
        if without_workspace:
            query = query.options(
                defer(FlowExecution.workspace_snapshot, raiseload=True)
            )
        query = query.join(Flow).filter(ordinary_flow())
        if account_id:
            query = query.filter(Flow.account_id == account_id)
        return query.all()

    def get_children(
        self,
        db: Session,
        parent_execution_id: uuid.UUID,
        account_id: uuid.UUID,
    ) -> List[FlowExecution]:
        """Get the executions started directly by one execution.

        Direct children only: a grandchild carries its own parent id, so a
        caller that wants the whole tree matches the root by its own id and
        the descendants by ``root_execution_id``. Ordered deterministically
        (``start_time``, with ``id`` as the tiebreak for rows that share a
        timestamp) so a tree renders in a stable order across calls. Returns
        an empty list for a leaf, which is the common case: most executions
        start nothing.

        ``account_id`` is required and joins through ``flow``: an execution
        id alone must not cross accounts.
        """
        return (
            db.query(FlowExecution)
            .options(joinedload(FlowExecution.flow))
            .join(Flow)
            .filter(
                FlowExecution.parent_execution_id == parent_execution_id,
                ordinary_flow(),
                Flow.account_id == account_id,
            )
            .order_by(FlowExecution.start_time.asc(), FlowExecution.id.asc())
            .all()
        )

    def get_by_root(
        self,
        db: Session,
        root_execution_id: uuid.UUID,
        account_id: uuid.UUID,
    ) -> List[FlowExecution]:
        """Get every descendant of one root execution, at any depth.

        Full rows, including ``trigger_event_details``: a cost rollup reads
        each child's admitted ceiling from the delegation record. The UI tree
        uses :meth:`get_lineage` instead, which projects a lighter column
        set.

        The root row itself is NOT in the result: ``root_execution_id`` is
        null on the root (it is the root), so the whole tree is this list
        plus the row whose id is ``root_execution_id``. One indexed query
        rather than a recursive walk over ``parent_execution_id``, which is
        the reason the column exists (#626): a cost rollup over a tree is a
        single filter.

        ``account_id`` is required and joins through ``flow``: an execution
        id alone must not cross accounts. Ordered by start time so a tree
        renders in a stable order.
        """
        return (
            db.query(FlowExecution)
            .options(joinedload(FlowExecution.flow))
            .join(Flow)
            .filter(
                FlowExecution.root_execution_id == root_execution_id,
                ordinary_flow(),
                Flow.account_id == account_id,
            )
            .order_by(FlowExecution.start_time.asc(), FlowExecution.id.asc())
            .all()
        )

    @staticmethod
    def visible_references(
        db: Session, *, scope: RunGroupFilter, ids: set[uuid.UUID]
    ) -> set[uuid.UUID]:
        """Resolve referenced runs under the same visibility as the anchor."""
        if not ids:
            return set()
        return set(
            db.scalars(
                select(FlowExecution.id)
                .join(Flow)
                .where(FlowExecution.id.in_(ids), *run_visibility(scope))
            )
        )

    def get_lineage(
        self,
        db: Session,
        root_execution_id: uuid.UUID,
        account_id: uuid.UUID,
        limit: int = 1000,
        scope: RunGroupFilter | None = None,
    ) -> List[FlowExecution]:
        """Get every execution started under one lineage root.

        One query for a whole delegation tree: the root row is the caller's
        own execution and every descendant carries the root's id in
        ``root_execution_id`` (indexed), so no recursive walk is needed and
        depth is read off each row. The root itself is NOT returned: its own
        ``root_execution_id`` is NULL by definition, and a caller that has the
        root already does not need it back.

        Rows are lightly loaded on purpose. A tree row shows flow, label,
        state, times and cost, so the large JSON columns (trigger payload,
        result, prompt) stay out of the read and the delegation label is
        projected out of ``trigger_event_details`` instead of shipping it.

        Ordered by depth, then start time, then id, so a tree renders parents
        before children and in a stable order across calls.

        ``limit`` bounds the read: the fan-out and depth caps already bound a
        tree, but a configurable cap is not a guarantee, so a caller can tell
        a truncated answer from a complete one by asking for one row more than
        it means to show.

        ``account_id`` is required and joins through ``flow``: an execution
        id alone must not cross accounts.
        """
        label = FlowExecution.trigger_event_details[DELEGATION_DETAILS_KEY][
            "label"
        ].astext
        subject = FlowExecution.trigger_event_details[TRIGGER_SUBJECT_KEY]
        return (
            db.query(FlowExecution)
            .options(
                load_only(
                    FlowExecution.id,
                    FlowExecution.flow_id,
                    FlowExecution.status,
                    FlowExecution.start_time,
                    FlowExecution.end_time,
                    FlowExecution.error_message,
                    FlowExecution.failure_category,
                    FlowExecution.queued_reason,
                    FlowExecution.routing_reason,
                    FlowExecution.billing_mode,
                    FlowExecution.agent_type,
                    FlowExecution.ai_model_id,
                    FlowExecution.recorded_model_identifier,
                    # Why a row in this tree changed state, which for a
                    # cascading stop (#689) is the only place the tree can
                    # say "stopped with its parent" rather than "stopped".
                    FlowExecution.stop_reason,
                    FlowExecution.parent_execution_id,
                    FlowExecution.root_execution_id,
                    FlowExecution.delegation_depth,
                    FlowExecution.retry_of_execution_id,
                    FlowExecution.batch_id,
                    FlowExecution.parked_at,
                    FlowExecution.park_expires_at,
                    FlowExecution.tool_calls_count,
                    FlowExecution.total_tokens,
                    FlowExecution.estimated_cost,
                    FlowExecution.created_at,
                    FlowExecution.updated_at,
                ),
                with_expression(FlowExecution.delegation_label, label),
                # Projected for the same reason the list view projects them:
                # the row is rendered with a subject, and a deferred query
                # expression that nothing populates cannot even be read.
                with_expression(FlowExecution.trigger_subject, subject["text"].astext),
                with_expression(
                    FlowExecution.trigger_subject_url, subject["url"].astext
                ),
                with_expression(FlowExecution.trigger_subject_ci, subject["ci"].astext),
                with_expression(
                    FlowExecution.trigger_subject_ci_url, subject["ci_url"].astext
                ),
                # Same as the list projection: ExecutionTreeNode inherits
                # resume_of, and an unpopulated query expression cannot be read.
                with_expression(
                    FlowExecution.resume_of,
                    FlowExecution.trigger_event_details["_resume"][
                        "resume_root"
                    ].astext,
                ),
                *self.retry_projection(),
                self._park_resume_projection(),
                *self._precheck_projection(),
                joinedload(FlowExecution.flow).load_only(Flow.id, Flow.name),
            )
            .join(Flow)
            .filter(
                FlowExecution.root_execution_id == root_execution_id,
                ordinary_flow(),
                Flow.account_id == account_id,
                *(run_visibility(scope) if scope else []),
            )
            .order_by(
                FlowExecution.delegation_depth.asc(),
                FlowExecution.start_time.asc(),
                FlowExecution.id.asc(),
            )
            .limit(max(1, int(limit)))
            .all()
        )

    def get_reviewed_github_head(
        self,
        db: Session,
        *,
        flow_id: uuid.UUID,
        account_id: uuid.UUID,
        tracker_object_key: str,
        head_sha: str,
        base_ref: str,
    ) -> Optional[FlowExecution]:
        """Require a successful run and its own GitHub receipt for this PR head."""
        match = tracker_object_payload_match(tracker_object_key)
        if (
            match is None
            or not tracker_object_key.startswith("github:")
            or ":pr:" not in tracker_object_key
            or not base_ref
        ):
            return None
        repository, number = tracker_object_key.removeprefix("github:").rsplit(
            ":pr:", 1
        )
        pr = FlowExecution.trigger_event_details["payload"]["pull_request"]
        receipt = models.ReviewPublicationReceipt
        return (
            db.query(FlowExecution)
            .options(load_only(FlowExecution.id, FlowExecution.status))
            .join(Flow, Flow.id == FlowExecution.flow_id)
            .join(receipt, receipt.execution_id == FlowExecution.id)
            .filter(
                FlowExecution.flow_id == flow_id,
                Flow.account_id == account_id,
                FlowExecution.status == "SUCCEEDED",
                match,
                pr["head"]["sha"].astext == head_sha,
                pr["base"]["ref"].astext == base_ref,
                receipt.account_id == account_id,
                receipt.provider == "github",
                receipt.repository == repository.lower(),
                receipt.pull_request == number,
                receipt.head_sha == head_sha.lower(),
            )
            .order_by(FlowExecution.start_time.desc())
            .first()
        )

    def get_successful_for_bitbucket_head(
        self,
        db: Session,
        *,
        flow_id: uuid.UUID,
        account_id: uuid.UUID,
        tracker_object_key: str,
        head_sha: str,
    ) -> Optional[models.FlowExecution]:
        """Find a successful review of this Bitbucket PR head, across history.

        Args:
            db: Database session.
            flow_id: Flow receiving the update.
            account_id: Owning account.
            tracker_object_key: Bitbucket repository and pull request identity.
            head_sha: Current source commit hash.

        Returns:
            A successful execution on this PR head, or None.
        """
        if not tracker_object_key.startswith("bitbucket:"):
            return None
        payload_match = tracker_object_payload_match(tracker_object_key)
        if payload_match is None:
            return None
        details = models.FlowExecution.trigger_event_details
        return (
            db.query(models.FlowExecution)
            .options(load_only(models.FlowExecution.id))
            .join(models.Flow)
            .filter(
                models.FlowExecution.flow_id == flow_id,
                ordinary_flow(),
                models.Flow.account_id == account_id,
                models.FlowExecution.status == "SUCCEEDED",
                payload_match,
                details["payload"]["pullrequest"]["source"]["commit"]["hash"].astext
                == head_sha,
            )
            .order_by(models.FlowExecution.start_time.desc())
            .first()
        )

    def get_recent_for_pull_request(
        self,
        db: Session,
        *,
        flow_id: uuid.UUID,
        tracker_object_key: str,
        account_id: Optional[uuid.UUID] = None,
        limit: int = TRACKER_OBJECT_LOOKUP_LIMIT,
    ) -> List[FlowExecution]:
        """This flow's most recent executions on one pull request, any status.

        Used to recognise a late provider delivery: a pull request state that
        is older than one a run has already seen, whether that run is still
        active or has finished.

        Args:
            db: Database session.
            flow_id: Flow to look in.
            tracker_object_key: ``source:repo:pr:id`` key of the request.
            account_id: Optional owning account.
            limit: Maximum rows, newest first.

        Returns:
            Executions with ``id``, ``status`` and ``trigger_event_details``
            loaded. Empty when the key has no payload filter.
        """
        payload_match = pull_request_payload_match(tracker_object_key)
        if payload_match is None:
            return []
        query = (
            db.query(FlowExecution)
            .options(
                load_only(
                    FlowExecution.id,
                    FlowExecution.status,
                    FlowExecution.trigger_event_details,
                )
            )
            .filter(FlowExecution.flow_id == flow_id, payload_match)
        )
        query = query.join(Flow).filter(ordinary_flow())
        if account_id:
            query = query.filter(Flow.account_id == account_id)
        return (
            query.order_by(FlowExecution.start_time.desc())
            .limit(max(1, int(limit)))
            .all()
        )

    def record_signed_delivery(
        self,
        db: Session,
        *,
        flow_id: uuid.UUID,
        execution_id: uuid.UUID,
        delivery_key: str,
    ) -> None:
        """Stage a receipt in the same transaction as admission or forwarding."""
        db.add(
            models.SignedWebhookDelivery(
                flow_id=flow_id,
                execution_id=execution_id,
                delivery_key=delivery_key,
                created_at=datetime.now(timezone.utc).replace(tzinfo=None),
            )
        )

    def get_signed_delivery_execution(
        self,
        db: Session,
        *,
        flow_id: uuid.UUID,
        delivery_key: str,
        since: datetime | None,
    ) -> FlowExecution | None:
        """Match receipt time even if the target started before the window."""
        receipt = models.SignedWebhookDelivery
        query = (
            db.query(FlowExecution)
            .join(receipt, receipt.execution_id == FlowExecution.id)
            .filter(receipt.flow_id == flow_id, receipt.delivery_key == delivery_key)
        )
        # Spell out the partial index predicate for parameterized lookups.
        if delivery_key.startswith("delivery:"):
            return query.filter(receipt.delivery_key.like("delivery:%")).first()
        query = query.filter(receipt.delivery_key.like("content:%"))
        if since is not None:
            query = query.filter(receipt.created_at >= since)
        return query.order_by(receipt.created_at.asc()).first()

    def lock_webhook_admission(self, db: Session, flow_id: uuid.UUID) -> None:
        """Serialize one flow's admission decision through its insert or note."""
        from sqlalchemy import text

        db.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
            {"key": f"flow_webhook_admission:{flow_id}"},
        )

    def list_native_review_recoveries(
        self, db: Session, *, flow_id: uuid.UUID, recovery_key: str
    ) -> list[FlowExecution]:
        """List the recoveries reserved for an original App review, oldest first.

        The first attempt carries ``recovery_key`` itself and each later
        attempt carries ``recovery_key`` followed by ``:<attempt number>``.

        Args:
            db: Database session.
            flow_id: Flow that owns the original execution.
            recovery_key: First-attempt key of the original execution.

        Returns:
            Every recovery attempt for the original, in reservation order.
        """
        key = FlowExecution.webhook_delivery_key
        return (
            db.query(FlowExecution)
            .filter(
                FlowExecution.flow_id == flow_id,
                or_(
                    key == recovery_key,
                    key.startswith(f"{recovery_key}:", autoescape=True),
                ),
            )
            .order_by(FlowExecution.created_at, FlowExecution.id)
            .all()
        )

    def has_competing_bound_review(
        self,
        db: Session,
        *,
        flow_id: uuid.UUID,
        project_id: uuid.UUID,
        pr_number: int,
        head_sha: str,
        base_sha: str,
    ) -> bool:
        """Protect active PR work and an existing verdict for the exact candidate."""
        binding = FlowExecution.ci_review_binding
        return bool(
            db.query(
                exists().where(
                    FlowExecution.flow_id == flow_id,
                    binding["project_id"].astext == str(project_id),
                    binding["pr_number"].astext == str(pr_number),
                    or_(
                        FlowExecution.status.in_(self.RESOURCE_ACTIVE_STATUSES),
                        and_(
                            FlowExecution.status.in_(("SUCCEEDED", "COMPLETED")),
                            binding["head_sha"].astext == head_sha,
                            binding["base_sha"].astext == base_sha,
                        ),
                    ),
                )
            ).scalar()
        )

    def lock_active_for_webhook(
        self, db: Session, *, execution_id: uuid.UUID
    ) -> FlowExecution | None:
        """Hold an active target through note creation or the skip decision."""
        return (
            db.query(FlowExecution)
            .filter(
                FlowExecution.id == execution_id,
                FlowExecution.status.in_(self.RESOURCE_ACTIVE_STATUSES),
            )
            .with_for_update()
            .populate_existing()
            .one_or_none()
        )

    def count_native_ci_starts(
        self, db: Session, *, flow_id: uuid.UUID, since: datetime
    ) -> int:
        """Count native CI execution reservations since the UTC day boundary."""
        if since.tzinfo is not None:
            since = since.astimezone(timezone.utc).replace(tzinfo=None)
        return (
            db.query(FlowExecution)
            .filter(
                FlowExecution.flow_id == flow_id,
                FlowExecution.start_time >= since,
                FlowExecution.webhook_delivery_key.like("delivery:native-ci:%"),
            )
            .count()
        )

    def get_running_by_flow(
        self,
        db: Session,
        flow_id: uuid.UUID,
        account_id: Optional[uuid.UUID] = None,
        running_statuses: Optional[List[str]] = None,
        *,
        tracker_object_key: Optional[str] = None,
        limit: Optional[int] = None,
    ) -> List[FlowExecution]:
        """Get running flow executions for a specific flow.

        Unlike get_by_flow, this specifically queries for executions in running states
        without a limit, ensuring long-running executions are not missed.

        When ``tracker_object_key`` is set (one-active-run coalescing), the
        query loads only ``id``, ``status`` and ``trigger_event_details``,
        pushes the object-key match into JSONB, and caps the rows read.

        Args:
            db: Database session
            flow_id: The flow ID to query
            account_id: Optional account ID to filter by
            running_statuses: List of statuses considered "running".
                             Defaults to ["PENDING", "INITIALIZING", "STARTING", "RUNNING"]
            tracker_object_key: Optional ``source:repo:kind:id`` key. When
                set, only matching payloads are loaded.
            limit: Optional row cap. Defaults to
                ``TRACKER_OBJECT_LOOKUP_LIMIT`` when ``tracker_object_key``
                is set, otherwise unbounded.

        Returns:
            List of flow executions in running states
        """
        if running_statuses is None:
            running_statuses = ["PENDING", "INITIALIZING", "STARTING", "RUNNING"]

        query = db.query(FlowExecution).filter(
            FlowExecution.flow_id == flow_id,
            FlowExecution.status.in_(running_statuses),
        )
        query = query.join(Flow).filter(ordinary_flow())
        if account_id:
            query = query.filter(Flow.account_id == account_id)
        if tracker_object_key is not None:
            query = query.options(
                load_only(
                    FlowExecution.id,
                    FlowExecution.status,
                    FlowExecution.trigger_event_details,
                )
            )
            payload_match = tracker_object_payload_match(tracker_object_key)
            if payload_match is not None:
                query = query.filter(payload_match)
            row_limit = (
                TRACKER_OBJECT_LOOKUP_LIMIT if limit is None else max(1, int(limit))
            )
            rows = query.limit(row_limit + 1).all()
            if len(rows) > row_limit:
                logger.debug(
                    "Tracker-object lookup for flow %s key %s exceeded "
                    "limit %s; extra rows are ignored",
                    flow_id,
                    tracker_object_key,
                    row_limit,
                )
                return rows[:row_limit]
            return rows
        if limit is not None:
            return query.limit(max(1, int(limit))).all()
        return query.all()

    def get_active_for_pull_request(
        self,
        db: Session,
        *,
        account_id: Any,
        tracker_object_key: str,
        statuses: Iterable[str],
        limit: int = PR_LIFECYCLE_LOOKUP_LIMIT,
    ) -> List[FlowExecution]:
        """Executions of any flow in the account still working on one PR.

        Used when the pull or merge request goes away (merged or closed,
        #1032): every flow's run on it is stale, not only one flow's, and so
        is a run a comment on it started.
        The JSONB match narrows the read; callers re-check each row with the
        Python extractor, which stays the source of truth. A key the SQL
        filter cannot express returns nothing rather than every active row in
        the account.

        Args:
            db: Database session.
            account_id: Account the executions' flows belong to.
            tracker_object_key: ``source:repo:pr:N`` or
                ``gitlab:path:merge_request:iid`` key of the request.
            statuses: Statuses that count as still working on it.
            limit: Row cap. More active runs than this on one pull request is
                not a shape any flow produces; the extra rows are ignored.

        Returns:
            Matching executions, oldest first, with their flow loaded.
        """
        payload_match = pull_request_payload_match(tracker_object_key)
        if payload_match is None:
            return []
        return (
            db.query(FlowExecution)
            .join(Flow)
            .options(contains_eager(FlowExecution.flow))
            .filter(
                ordinary_flow(),
                Flow.account_id == account_id,
                FlowExecution.status.in_(list(statuses)),
                payload_match,
            )
            .order_by(FlowExecution.start_time.asc(), FlowExecution.id.asc())
            .limit(max(1, int(limit)))
            .all()
        )

    def fail_if_active(
        self,
        db: Session,
        *,
        execution_id: Any,
        error_message: str,
        failure_category: str,
        now: Optional[datetime] = None,
    ) -> bool:
        """Mark an execution FAILED only when it has not ended; never commits.

        One conditional UPDATE, so of several concurrent callers exactly one
        sees ``True`` and owns any side effect of the transition (#1336).

        Returns:
            True when this call moved the row to FAILED.
        """
        count = (
            db.query(models.FlowExecution)
            .filter(
                models.FlowExecution.id == execution_id,
                models.FlowExecution.status.notin_(
                    sorted(self.TERMINAL_EXECUTION_STATUSES)
                ),
            )
            .update(
                {
                    models.FlowExecution.status: "FAILED",
                    models.FlowExecution.error_message: error_message,
                    models.FlowExecution.failure_category: failure_category,
                    models.FlowExecution.end_time: now or datetime.now(timezone.utc),
                },
                synchronize_session=False,
            )
        )
        return bool(count)

    def mark_stopped(
        self,
        db: Session,
        *,
        execution_id: Any,
        error_message: str,
        stop_reason: Optional[str] = None,
        stop_source: Optional[str] = None,
        now: Optional[datetime] = None,
        confirmed: bool = False,
        unconfirmed_reason: Optional[str] = None,
        confirm_if_never_launched: bool = False,
        commit: bool = True,
    ) -> bool:
        """Record that an execution was stopped, unless it already ended.

        The status write of ``preloop.services.flow_execution_stop``, which
        both an operator's stop and an automatic stop (#1032) go through.
        Conditional on the row not being terminal, so a run that finished
        while its runtime was being torn down keeps its own status, result
        and cost, and a second stop changes nothing.

        The same write records the durable stop intent: ``stop_requested_at``
        (kept when already set, otherwise ``now``) and ``stop_source``
        (``manual`` unless the caller names one). That intent is what launch
        admission and the monitor read, so a stop issued before the runtime
        exists still prevents it from running. ``STOPPED`` means the stop
        was accepted; ``stop_confirmed_at`` is only written here when the
        caller verified that the runtime is gone (``confirmed``). Otherwise
        it stays null until the orchestrator confirms termination, and
        ``unconfirmed_reason`` says why the stop path could not.

        ``confirm_if_never_launched`` is for a stop that found no runtime
        reference: when, at the moment of this UPDATE, the row was never
        admitted (no ``launch_requested_at``) and has no runtime reference,
        nothing can be running and the stop is confirmed in the same write.
        Decided in SQL, under the row lock, so it cannot race admission.

        Returns:
            True when this call moved the row to ``STOPPED``.
        """
        moment = now or datetime.now(timezone.utc)
        reason = (
            "; ".join(part for part in (stop_reason, unconfirmed_reason) if part)
            or None
        )
        values: Dict[Any, Any] = {
            models.FlowExecution.status: "STOPPED",
            models.FlowExecution.failure_category: "cancelled",
            models.FlowExecution.end_time: moment,
            models.FlowExecution.error_message: error_message,
            models.FlowExecution.stop_requested_at: func.coalesce(
                models.FlowExecution.stop_requested_at, moment
            ),
            models.FlowExecution.stop_source: (
                stop_source[:32]
                if stop_source is not None
                else func.coalesce(
                    models.FlowExecution.stop_source, self.STOP_SOURCE_MANUAL
                )
            ),
        }
        never_launched = and_(
            models.FlowExecution.launch_requested_at.is_(None),
            models.FlowExecution.agent_session_reference.is_(None),
        )
        if reason is not None:
            if confirm_if_never_launched and unconfirmed_reason:
                values[models.FlowExecution.stop_reason] = case(
                    (
                        never_launched,
                        stop_reason[:500]
                        if stop_reason is not None
                        else models.FlowExecution.stop_reason,
                    ),
                    else_=reason[:500],
                )
            else:
                values[models.FlowExecution.stop_reason] = reason[:500]
        if confirmed:
            values[models.FlowExecution.stop_confirmed_at] = func.coalesce(
                models.FlowExecution.stop_confirmed_at, moment
            )
        elif confirm_if_never_launched:
            values[models.FlowExecution.stop_confirmed_at] = case(
                (
                    never_launched,
                    func.coalesce(models.FlowExecution.stop_confirmed_at, moment),
                ),
                else_=models.FlowExecution.stop_confirmed_at,
            )
        count = (
            db.query(models.FlowExecution)
            .filter(
                models.FlowExecution.id == execution_id,
                models.FlowExecution.status.notin_(
                    sorted(self.TERMINAL_EXECUTION_STATUSES)
                ),
            )
            .update(values, synchronize_session=False)
        )
        if count:
            # Persist the authenticated callback outbox alongside the status.
            # A missing/crashed orchestrator cannot be the only delivery owner.
            # The execution/status natural key deduplicates its later emit.
            execution = (
                db.query(models.FlowExecution)
                .populate_existing()
                .filter(models.FlowExecution.id == execution_id)
                .one()
            )
            flow = (
                db.query(models.Flow).filter(models.Flow.id == execution.flow_id).one()
            )
            from preloop.services.event_webhooks.emitters import (
                emit_flow_execution_finished,
            )

            emit_flow_execution_finished(
                db,
                execution,
                flow,
                status="STOPPED",
                failure_category=execution.failure_category,
            )
        if commit:
            db.commit()
        return bool(count)

    def get_multi(
        self,
        db: Session,
        *,
        skip: int = 0,
        limit: int = 100,
        account_id: Optional[str] = None,
        flow_id: Optional[Any] = None,
        statuses: Optional[List[str]] = None,
        exclude_statuses: Optional[List[str]] = None,
        search: Optional[str] = None,
        started_after: Optional[datetime] = None,
        ended_after: Optional[datetime] = None,
        sort_by: str = "start_time",
        eager_load: bool = False,
        lightweight: bool = False,
        owner_user_id: Optional[Any] = None,
        **filters,
    ) -> List[FlowExecution]:
        """Get multiple flow executions with optional filtering.

        Overrides base get_multi to properly filter by account_id through Flow relationship.

        Args:
            eager_load: If True, eagerly load the flow relationship to avoid N+1 queries.
            lightweight: If True, defer heavy text/JSON columns used only by detail views.
            exclude_statuses: Statuses to leave out (the console's "Hide skipped").
            search: Case-insensitive match on the flow name or the trigger subject.
            started_after: Only runs that started at or after this instant.
            ended_after: Only runs that ended at or after this instant.
            sort_by: start_time (default) or end_time for newest completed runs.
            owner_user_id: Only runs of flows this user created.
        """
        if sort_by not in {"start_time", "end_time"}:
            raise ValueError("sort_by must be start_time or end_time")
        query = db.query(FlowExecution)

        if lightweight:
            query = query.options(
                load_only(
                    FlowExecution.id,
                    FlowExecution.flow_id,
                    FlowExecution.status,
                    FlowExecution.start_time,
                    FlowExecution.end_time,
                    FlowExecution.error_message,
                    # Small and the whole point of the list view for
                    # failures; omitting it here would make the schema
                    # projection lazy-load it one row at a time.
                    FlowExecution.failure_category,
                    # Same reason: the list view is where a queued run is
                    # noticed, so "why is it not starting" must not be a
                    # per-row lazy load.
                    FlowExecution.queued_reason,
                    # Harness routing (#1481): why a harness-routed run waits
                    # and whether it ran on a seat. Same per-row reason.
                    FlowExecution.routing_reason,
                    FlowExecution.billing_mode,
                    FlowExecution.agent_type,
                    FlowExecution.ai_model_id,
                    FlowExecution.recorded_model_identifier,
                    FlowExecution.runner_id,
                    FlowExecution.agent_session_reference,
                    FlowExecution.retry_of_execution_id,
                    FlowExecution.parent_execution_id,
                    FlowExecution.root_execution_id,
                    FlowExecution.delegation_depth,
                    FlowExecution.parked_at,
                    FlowExecution.park_expires_at,
                    FlowExecution.batch_id,
                    FlowExecution.tool_calls_count,
                    FlowExecution.total_tokens,
                    FlowExecution.estimated_cost,
                    FlowExecution.created_at,
                    FlowExecution.updated_at,
                )
            )
            # Project the precomputed subject out of the trigger payload
            # instead of loading the (potentially very large) JSONB column.
            # Rows created before subjects existed simply yield NULL.
            subject = FlowExecution.trigger_event_details[TRIGGER_SUBJECT_KEY]
            query = query.options(
                with_expression(
                    FlowExecution.trigger_subject,
                    subject["text"].astext,
                ),
                with_expression(
                    FlowExecution.trigger_subject_url,
                    subject["url"].astext,
                ),
                with_expression(
                    FlowExecution.trigger_subject_ci,
                    subject["ci"].astext,
                ),
                with_expression(
                    FlowExecution.trigger_subject_ci_url,
                    subject["ci_url"].astext,
                ),
                with_expression(
                    FlowExecution.resume_of,
                    FlowExecution.trigger_event_details["_resume"][
                        "resume_root"
                    ].astext,
                ),
                *self.retry_projection(),
                self._park_resume_projection(),
                *self._precheck_projection(),
            )

        # Eagerly load flow relationship to avoid N+1 queries
        if eager_load:
            flow_loader = joinedload(FlowExecution.flow)
            if lightweight:
                flow_loader = flow_loader.load_only(Flow.id, Flow.name, Flow.account_id)
            query = query.options(flow_loader)

        query = self._apply_list_filters(
            query,
            account_id=account_id,
            flow_id=flow_id,
            statuses=statuses,
            exclude_statuses=exclude_statuses,
            search=search,
            started_after=started_after,
            ended_after=ended_after,
            owner_user_id=owner_user_id,
            filters=filters,
        )

        # Stable pagination, including runs with identical timestamps.
        timestamp = getattr(FlowExecution, sort_by)
        ordering = (
            timestamp.desc().nullslast() if sort_by == "end_time" else timestamp.desc()
        )
        query = query.order_by(ordering, FlowExecution.id.desc())

        return query.offset(skip).limit(limit).all()

    def _precheck_projection(self) -> List[Any]:
        """List-row projections of the pre-check decision (#2541).

        Small scalars only: the console folds a skip into one row with its
        count and summary, and never needs the matched items in a list.
        """
        document = FlowExecution.trigger_event_details["payload"]["precheck"]
        return [
            with_expression(
                FlowExecution.precheck_decision, document["decision"].astext
            ),
            with_expression(FlowExecution.precheck_reason, document["reason"].astext),
            with_expression(
                FlowExecution.precheck_skip_count,
                cast(document["skip_count"].astext, Integer),
            ),
            with_expression(
                FlowExecution.precheck_first_skipped_at,
                document["first_skipped_at"].astext,
            ),
            with_expression(
                FlowExecution.precheck_last_skipped_at,
                document["last_skipped_at"].astext,
            ),
            with_expression(
                FlowExecution.precheck_summary,
                case(
                    (
                        FlowExecution.status == self.STATUS_SKIPPED,
                        func.left(FlowExecution.model_output_summary, 1000),
                    ),
                    else_=None,
                ),
            ),
        ]

    def count(
        self,
        db: Session,
        *,
        account_id: Optional[str] = None,
        flow_id: Optional[Any] = None,
        statuses: Optional[List[str]] = None,
        exclude_statuses: Optional[List[str]] = None,
        search: Optional[str] = None,
        started_after: Optional[datetime] = None,
        ended_after: Optional[datetime] = None,
        owner_user_id: Optional[Any] = None,
        **filters,
    ) -> int:
        """How many executions match the filters, ignoring the page window.

        The console prints "25 of N executions" over a page of 25, and N has
        to be the number the filters actually matched, not the page size.
        """
        query = self._apply_list_filters(
            db.query(FlowExecution),
            account_id=account_id,
            flow_id=flow_id,
            statuses=statuses,
            exclude_statuses=exclude_statuses,
            search=search,
            started_after=started_after,
            ended_after=ended_after,
            owner_user_id=owner_user_id,
            filters=filters,
        )
        return query.count()

    def _apply_list_filters(
        self,
        query,
        *,
        account_id: Optional[str],
        flow_id: Optional[Any],
        statuses: Optional[List[str]],
        exclude_statuses: Optional[List[str]] = None,
        search: Optional[str] = None,
        started_after: Optional[datetime] = None,
        ended_after: Optional[datetime] = None,
        owner_user_id: Optional[Any] = None,
        filters: Optional[Dict[str, Any]] = None,
    ):
        """The list filters, shared by the page query and its count."""
        # Filter by account_id through the Flow relationship. Search reads the
        # flow name, so it needs the same join even without an account.
        if account_id or search or owner_user_id:
            query = query.join(Flow)
        if account_id:
            query = query.filter(
                Flow.account_id == account_id, Flow.builtin_agent.is_(False)
            )
        if owner_user_id:
            # A run belongs to the member who created its flow.
            query = query.filter(Flow.created_by_user_id == owner_user_id)

        if flow_id:
            query = query.filter(FlowExecution.flow_id == flow_id)

        if statuses:
            query = query.filter(FlowExecution.status.in_(statuses))
            if self.RESUMING_STATUS in statuses:
                query = query.filter(finished_continuation_status().is_(None))

        if exclude_statuses:
            query = query.filter(FlowExecution.status.notin_(exclude_statuses))

        if started_after is not None:
            query = query.filter(FlowExecution.start_time >= started_after)

        if ended_after is not None:
            query = query.filter(FlowExecution.end_time >= ended_after)

        if search:
            # Both halves of what the row shows: the flow it belongs to and
            # the subject that tells one run of that flow from the next.
            pattern = f"%{search.strip()}%"
            subject = FlowExecution.trigger_event_details[TRIGGER_SUBJECT_KEY]
            query = query.filter(
                or_(
                    Flow.name.ilike(pattern),
                    subject["text"].astext.ilike(pattern),
                )
            )

        # Apply any additional filters
        for key, value in (filters or {}).items():
            if hasattr(FlowExecution, key):
                query = query.filter(getattr(FlowExecution, key) == value)

        return query

    def owner_user_id_for(
        self, db: Session, *, account_id: Any, execution_id: Any
    ) -> tuple[bool, Optional[uuid.UUID]]:
        """Whether an execution exists in the account, and whose it is.

        A run belongs to the member who created its flow.

        Args:
            db: Database session.
            account_id: Account the execution must belong to.
            execution_id: Execution id; a malformed id reads as missing.

        Returns:
            ``(exists, owner_user_id)``.
        """
        try:
            execution_uuid = uuid.UUID(str(execution_id))
        except ValueError:
            return False, None
        row = (
            db.query(Flow.created_by_user_id)
            .join(FlowExecution, FlowExecution.flow_id == Flow.id)
            .filter(
                FlowExecution.id == execution_uuid,
                ordinary_flow(),
                Flow.account_id == account_id,
            )
            .first()
        )
        if row is None:
            return False, None
        return True, row[0]

    def get_resume_chain_cost_totals(
        self,
        db: Session,
        *,
        account_id: Any,
        roots: List[uuid.UUID],
        root_texts: List[str],
    ) -> List[Any]:
        """Chain totals summed from each member's displayed per-run figures.

        A chain is the publishing execution (``id`` in ``roots``) plus every
        repair turn whose ``_resume.resume_root`` names it. Both halves are
        index lookups: the primary key, and the partial expression index
        ``ix_flow_execution_resume_root`` that holds repair turns only. The
        expression is spelled as :data:`RESUME_ROOT_SQL` so the planner can
        match it to that index; written any other way the lookup reads (and
        detoasts) the trigger payload of every execution in the account.

        Each member
        contributes the figure the list and the execution page show for it:
        the sum of its attributed gateway usage rows (``model_gateway``,
        replay traffic excluded, rounded like
        ``execution_metrics.get_execution_totals``) when it has any, the
        stored rollup otherwise. The stored rollup alone lags usage priced
        after the run, which is how the chain total came to match neither the
        list nor the header (issue #1275). One statement, so the executions
        list keeps its query budget.

        Returns:
            Rows of ``(chain_root, total_tokens, estimated_cost, members,
            unpriced)``; ``unpriced`` counts members whose gateway usage could
            not be priced at all.
        """
        if not roots and not root_texts:
            return []
        from preloop.models.crud.api_usage import exclude_replay_usage_condition
        from preloop.models.models.api_usage import ApiUsage

        resume_root = literal_column(RESUME_ROOT_SQL, type_=String)
        chain_key = func.coalesce(resume_root, cast(FlowExecution.id, String))

        def _members(condition: Any) -> Any:
            return (
                select(
                    chain_key.label("chain_root"),
                    FlowExecution.id.label("execution_id"),
                    FlowExecution.total_tokens.label("stored_tokens"),
                    FlowExecution.estimated_cost.label("stored_cost"),
                )
                .join(Flow, Flow.id == FlowExecution.flow_id)
                .where(ordinary_flow(), Flow.account_id == account_id, condition)
            )

        # Two branches, each an index lookup: the publishing runs by primary
        # key, the repair turns through the partial resume-root index (whose
        # predicate the IS NOT NULL repeats). One OR across both made the
        # planner filter every execution of the account's flows instead.
        members = union(
            _members(FlowExecution.id.in_(list(roots))),
            _members(and_(resume_root.isnot(None), resume_root.in_(list(root_texts)))),
        ).subquery()
        # LATERAL: one ix_api_usage_flow_execution_id range per member. As a
        # semi join the planner walked that whole index (every execution's
        # usage) and kept the page's rows: ~450 ms on prod for 100 rows.
        usage = (
            select(
                func.count(ApiUsage.id).label("requests"),
                func.coalesce(func.sum(ApiUsage.total_tokens), 0).label("tokens"),
                func.round(cast(func.sum(ApiUsage.estimated_cost), Numeric), 4).label(
                    "cost"
                ),
            )
            .where(
                ApiUsage.flow_execution_id == members.c.execution_id,
                ApiUsage.action_type == "model_gateway",
                exclude_replay_usage_condition(),
            )
            .lateral("usage")
        )
        has_usage = func.coalesce(usage.c.requests, 0) > 0
        member_tokens = case(
            (has_usage, usage.c.tokens),
            else_=func.coalesce(members.c.stored_tokens, 0),
        )
        member_cost = case(
            (has_usage, func.coalesce(usage.c.cost, 0)),
            else_=func.coalesce(members.c.stored_cost, 0),
        )
        # A member with gateway usage none of which could be priced shows
        # "Not priced" on its own row; the chain cannot claim a dollar figure.
        unpriced_member = case(
            (and_(has_usage, usage.c.cost.is_(None)), 1),
            else_=0,
        )
        return db.execute(
            select(
                members.c.chain_root,
                func.coalesce(func.sum(member_tokens), 0),
                func.coalesce(func.sum(member_cost), 0),
                func.count(members.c.execution_id),
                func.coalesce(func.sum(unpriced_member), 0).label("unpriced"),
            )
            .select_from(members.outerjoin(usage, true()))
            .group_by(members.c.chain_root)
        ).all()

    def get_by_statuses(
        self, db: Session, statuses: List[str], account_id: Optional[str] = None
    ) -> List[FlowExecution]:
        """Get flow executions filtered by status list."""
        query = db.query(FlowExecution).filter(FlowExecution.status.in_(statuses))
        query = query.join(Flow).filter(ordinary_flow())
        if account_id:
            query = query.filter(Flow.account_id == account_id)
        return query.all()

    def get_execution_stats_for_flows(
        self,
        db: Session,
        flow_ids: List[Any],
        start_date: Optional[datetime] = None,
        *,
        include_lifetime_usage: bool = True,
        include_window_usage: bool = True,
        recent_since: Optional[datetime] = None,
    ) -> List[Any]:
        """Get execution statistics for a list of flow IDs.

        Args:
            db: Database session.
            flow_ids: Flows to aggregate.
            start_date: When given, each row also carries the counts for that
                window (``runs``, ``failed``, ``cost``, ``last_run_at``,
                ``since``). The flows list states one period in its header
                ("in the last 30d") and used to fill it from two sources: runs
                counted client-side from a sample of the 200 most recent
                executions, spend from a per-range usage endpoint. A flow
                whose runs fell outside the sample then read "No run in the
                last 30d" beside a real spend. These fields answer runs,
                failures and spend for the same window, from the database.
                The all-time fields keep their meaning either way, because
                other callers (the agents view) show lifetime totals.
                ``token_usage`` follows the counts it sits beside: the window
                when one is given, all time otherwise.

            include_lifetime_usage: Sum every gateway row the flows ever
                made for the all-time ``estimated_cost`` and tokens. That
                scan grows with each run, and the windowed flows list does
                not show either figure, so it passes ``False`` and gets
                ``estimated_cost=None`` instead.
            include_window_usage: Sum the gateway rows of the window's runs.
                Pass ``False`` when the caller does not show spend or tokens:
                the counts are then the whole read.
            recent_since: Also count ``recent_runs`` and ``recent_failed``
                from this time, in the scan that is made anyway and without
                the usage reads a full window needs.

        Returns:
            One row per flow that has ever executed. Lifetime and window costs
            sum only priced USD receipts. Null means no priced receipt. A positive
            unpriced request count alongside a number makes it a subtotal.
        """
        if not flow_ids:
            return []

        from preloop.models.crud.api_usage import (
            cache_split_columns,
            cache_split_from_row,
            exclude_replay_usage_condition,
            flow_price_columns,
        )
        from preloop.services.flow_failure_category import FAILURE_STATUSES

        receipt = models.ApiUsage

        # One scan answers the lifetime and the window counts: the lifetime
        # ones already read every execution of these flows.
        window_columns = []
        if start_date is not None:
            # A pre-check skip is not a run (#2541); it is counted on its own
            # below.
            in_window = and_(
                self.model.start_time >= start_date,
                self.model.status != self.STATUS_SKIPPED,
            )
            window_columns = [
                func.count(self.model.id).filter(in_window).label("runs"),
                func.count(self.model.id)
                .filter(in_window, self.model.status.in_(FAILURE_STATUSES))
                .label("failed"),
                func.max(self.model.start_time).filter(in_window).label("last_run_at"),
            ]
        if recent_since is not None:
            recent = and_(
                self.model.start_time >= recent_since,
                self.model.status != self.STATUS_SKIPPED,
            )
            window_columns += [
                func.count(self.model.id).filter(recent).label("recent_runs"),
                func.count(self.model.id)
                .filter(recent, self.model.status.in_(FAILURE_STATUSES))
                .label("recent_failed"),
            ]
        exec_stats = (
            db.query(
                self.model.flow_id,
                func.count(self.model.id)
                .filter(self.model.status != self.STATUS_SKIPPED)
                .label("lifetime_runs"),
                func.count(self.model.id)
                .filter(self.model.status.in_(FAILURE_STATUSES))
                .label("lifetime_failed"),
                func.count(self.model.id).label("total_execs"),
                func.sum(
                    case(
                        (
                            self.model.status.in_(
                                ["PENDING", "INITIALIZING", "STARTING", "RUNNING"]
                            ),
                            1,
                        ),
                        else_=0,
                    )
                ).label("running_execs"),
                func.max(self.model.updated_at).label("last_seen_at"),
                *window_columns,
            )
            .filter(self.model.flow_id.in_(flow_ids))
            .group_by(self.model.flow_id)
            .all()
        )

        # Fetch cost and token stats from actual API usage. Tokens are
        # summed beside the money because a row that states spend and leaves
        # the token cell empty reads as "we measured nothing" on traffic we
        # did measure (the agents list asks for these lifetime figures).
        usage_columns = (
            *flow_price_columns(),
            func.coalesce(func.sum(receipt.prompt_tokens), 0).label("prompt_tokens"),
            func.coalesce(func.sum(receipt.completion_tokens), 0).label(
                "completion_tokens"
            ),
            func.coalesce(func.sum(receipt.total_tokens), 0).label("total_tokens"),
            *cache_split_columns(),
        )
        cost_stats = []
        if include_lifetime_usage:
            cost_stats = (
                db.query(receipt.flow_id, *usage_columns)
                .filter(
                    receipt.flow_id.in_(flow_ids),
                    receipt.action_type == "model_gateway",
                    # Replay-validation traffic is not the flow's spend. The
                    # Overview usage summary and the per-execution aggregation
                    # both exclude it, so this had to as well or the same window
                    # would read differently in two places.
                    exclude_replay_usage_condition(),
                )
                .group_by(receipt.flow_id)
                .all()
            )

        lifetime = {str(row.flow_id): row for row in cost_stats}
        window_usage: Dict[str, Any] = {}

        window_map: Dict[str, Dict[str, Any]] = {}
        if start_date is not None:
            # Skipped ticks in the window. Consecutive skips fold into one
            # row carrying skip_count, so the count is the sum of those, for
            # the rows whose last skip falls in the window. A row is counted
            # whole: the fold keeps a count, not each tick's time, so a row
            # that started before the window also brings its earlier skips.
            # Documented as such; an exact count would need a row per tick,
            # which is what folding exists to avoid.
            skip_count = cast(
                self.model.trigger_event_details["payload"]["precheck"][
                    "skip_count"
                ].astext,
                Numeric,
            )
            skipped_map = {
                str(row.flow_id): row
                for row in db.query(
                    self.model.flow_id,
                    func.coalesce(func.sum(func.coalesce(skip_count, 1)), 0).label(
                        "skipped"
                    ),
                    func.max(self.model.end_time).label("last_skipped_at"),
                )
                .filter(
                    self.model.flow_id.in_(flow_ids),
                    self.model.status == self.STATUS_SKIPPED,
                    self.model.end_time >= start_date,
                )
                .group_by(self.model.flow_id)
                .all()
            }
            # Spend belongs to the run, so the window is the run's
            # start_time, not the usage row's timestamp. A long run, a
            # delayed gateway write, or a backdated start_time would
            # otherwise print cost for a period the runs count does not.
            # Aggregated per execution first, through a LATERAL subquery on
            # ``ix_api_usage_flow_execution_id``, and only then per flow. The
            # plain join this replaces let the planner hash the window's
            # executions against a sequential scan of every account's
            # gateway rows (issue #1197). GROUP BY keeps the subquery from
            # being flattened back into that join, and drops executions with
            # no usage, exactly as the inner join did.
            per_execution = (
                select(*usage_columns)
                .where(
                    receipt.flow_execution_id == self.model.id,
                    receipt.action_type == "model_gateway",
                    exclude_replay_usage_condition(),
                )
                .group_by(receipt.flow_execution_id)
                .lateral("per_execution")
            )

            def _total(column: str) -> Any:
                return func.coalesce(
                    func.sum(getattr(per_execution.c, column)), 0
                ).label(column)

            if include_window_usage:
                window_cost = db.execute(
                    select(
                        self.model.flow_id,
                        func.sum(per_execution.c.estimated_cost).label(
                            "estimated_cost"
                        ),
                        _total("unpriced_requests"),
                        _total("prompt_tokens"),
                        _total("completion_tokens"),
                        _total("total_tokens"),
                        _total("cache_read_tokens"),
                        _total("cache_write_tokens"),
                        _total("covered_prompt_tokens"),
                    )
                    .select_from(self.model)
                    .join(per_execution, true())
                    .where(
                        self.model.flow_id.in_(flow_ids),
                        self.model.start_time >= start_date,
                    )
                    .group_by(self.model.flow_id)
                ).all()
                window_usage = {str(row.flow_id): row for row in window_cost}
            for row in exec_stats:
                window_map[str(row.flow_id)] = {
                    "runs": int(row.runs or 0),
                    "failed": int(row.failed or 0),
                    "last_run_at": row.last_run_at,
                }
            for flow_key, row in skipped_map.items():
                window = window_map.setdefault(
                    flow_key,
                    {
                        "runs": 0,
                        "failed": 0,
                        "last_run_at": None,
                    },
                )
                window["skipped_count"] = int(row.skipped or 0)
                window["last_skipped_at"] = row.last_skipped_at

        class FlowStatResponse:
            def __init__(self, row: Any) -> None:
                self.flow_id = row.flow_id
                self.lifetime_runs = row.lifetime_runs
                self.lifetime_failed = row.lifetime_failed
                self.recent_runs = getattr(row, "recent_runs", 0)
                self.recent_failed = getattr(row, "recent_failed", 0)
                self.total_execs = row.total_execs
                self.running_execs = row.running_execs
                self.last_seen_at = row.last_seen_at
                key = str(row.flow_id)
                all_time = lifetime.get(key)
                self.estimated_cost = all_time.estimated_cost if all_time else None
                self.unpriced_requests = (
                    int(all_time.unpriced_requests) if all_time else None
                )
                self.has_priced_usage = self.estimated_cost is not None
                self.lifetime_unpriced = self.unpriced_requests
                self.since = start_date
                window = window_map.get(key)
                self.runs = window["runs"] if window else 0
                self.failed = window["failed"] if window else 0
                self.last_run_at = window["last_run_at"] if window else None
                period = window_usage.get(key) if self.runs else None
                self.cost = period.estimated_cost if period else None
                self.window_unpriced_requests = (
                    int(period.unpriced_requests) if period else None
                )
                self.skipped_count = (window or {}).get("skipped_count", 0)
                self.last_skipped_at = (window or {}).get("last_skipped_at")
                # Keep the measured volume even if none of it has a price.
                usage = period if start_date is not None else all_time
                self.token_usage = (
                    GatewayTokenUsage.from_row(
                        {
                            "prompt_tokens": int(usage.prompt_tokens or 0),
                            "completion_tokens": int(usage.completion_tokens or 0),
                            "total_tokens": int(usage.total_tokens or 0),
                            **cache_split_from_row(usage),
                        }
                    ).model_dump()
                    if usage
                    else None
                )

        return [FlowStatResponse(row) for row in exec_stats]

    def get_last_runs_for_flows(
        self, db: Session, flow_ids: List[Any]
    ) -> Dict[str, Dict[str, Any]]:
        """Return the most recent execution of each flow, in list-row form.

        The flows list prints the last run's outcome, subject and a link to
        it. It used to find that run in a sample of the 200 most recent
        executions across the account, which also cost the page a second,
        larger call; this answers it per flow from the database.

        Args:
            db: Database session.
            flow_ids: Flows to look up.

        Returns:
            A map of flow id (as a string) to ``id``, ``status``,
            ``start_time``, ``end_time``, ``trigger_subject``,
            ``trigger_subject_url``, ``trigger_subject_ci`` and
            ``trigger_subject_ci_url``. Flows that never ran are absent.
        """
        if not flow_ids:
            return {}
        # One index probe per flow (ix_flow_execution_flow_start_id). DISTINCT
        # ON read the trigger payload of every execution the flows ever had,
        # then sorted them all to keep one row per flow.
        flow = select(func.unnest(cast(flow_ids, ARRAY(UUID))).label("id")).subquery()
        subject = FlowExecution.trigger_event_details[TRIGGER_SUBJECT_KEY]
        last_run = (
            select(
                FlowExecution.flow_id,
                FlowExecution.id,
                FlowExecution.status,
                FlowExecution.start_time,
                FlowExecution.end_time,
                subject["text"].astext.label("trigger_subject"),
                subject["url"].astext.label("trigger_subject_url"),
                subject["ci"].astext.label("trigger_subject_ci"),
                subject["ci_url"].astext.label("trigger_subject_ci_url"),
            )
            .where(FlowExecution.flow_id == flow.c.id)
            .order_by(FlowExecution.start_time.desc(), FlowExecution.id.desc())
            .limit(1)
            .lateral()
        )
        rows = db.execute(
            select(last_run).select_from(flow).join(last_run, true())
        ).all()
        return {
            str(row.flow_id): {
                "id": str(row.id),
                "status": row.status,
                "start_time": row.start_time.isoformat() if row.start_time else None,
                "end_time": row.end_time.isoformat() if row.end_time else None,
                "trigger_subject": row.trigger_subject,
                "trigger_subject_url": row.trigger_subject_url,
                "trigger_subject_ci": row.trigger_subject_ci,
                "trigger_subject_ci_url": row.trigger_subject_ci_url,
            }
            for row in rows
        }

    def append_log(
        self, db: Session, execution_id: str, log_data: dict, *, commit: bool = True
    ) -> None:
        """Append a log entry to the flow_execution_log table.

        Uses a simple INSERT instead of rewriting the JSONB execution_logs
        column, avoiding O(n) write amplification per append.

        Args:
            db: Database session
            execution_id: ID of the flow execution
            log_data: Log message data to append
            commit: If True (default), commit after the insert. Set to
                False when batching many entries and commit manually
                after the loop.
        """
        from preloop.models.crud.flow_execution_log import (
            storable_log_message,
            storable_log_metadata,
            stored_log_metadata,
        )
        from preloop.models.models.flow_execution_log import FlowExecutionLog

        # NATS messages nest actual content under "payload" (e.g. payload.line
        # for agent_log_line).  Derive message from the best available field
        # and persist the full payload as metadata so nothing is lost.
        from preloop.models.crud.execution_credentials import for_execution

        log_data = for_execution(db, execution_id).mask(log_data)
        payload = log_data.get("payload") or {}
        message = (
            log_data.get("message") or payload.get("line") or payload.get("message")
        )
        metadata = payload or log_data.get("metadata") or log_data.get("data")

        if log_data.get("type") == "agent_log_line":
            from preloop.models.crud.execution_tool_evidence import (
                persist_native_command_evidence,
            )

            persist_native_command_evidence(db, execution_id=execution_id, line=message)

        # Last gate before persistence: redact known credential formats so a
        # secret cannot be stored even if its producer skipped scrubbing
        # (issue #173), and drop NUL bytes PostgreSQL rejects (#1196).
        log_entry = FlowExecutionLog(
            execution_id=execution_id,
            log_type=log_data.get("type", "log"),
            message=storable_log_message(message),
            metadata_=stored_log_metadata(
                db,
                execution_id,
                log_data.get("type"),
                storable_log_metadata(metadata),
            ),
        )
        db.add(log_entry)
        if commit:
            db.commit()

    #: Written to ``stop_reason`` by :meth:`abandon_unverified_stop`. A
    #: terminal row carrying it is out of recovery with its stop unconfirmed.
    RECOVERY_EXHAUSTED_MARKER = "recovery exhausted, termination not verified"

    ACTIVE_ORCHESTRATOR_STATUSES = (
        "PENDING",
        "INITIALIZING",
        "STARTING",
        "RUNNING",
    )

    def request_account_stop(
        self,
        db: Session,
        *,
        account_id: Any,
        now: datetime,
        reason: Optional[str],
    ) -> int:
        """Persist stop intent for every admitted runtime under the account lock."""
        return (
            db.query(models.FlowExecution)
            .filter(
                models.FlowExecution.flow_id.in_(
                    db.query(models.Flow.id).filter(
                        models.Flow.account_id == account_id
                    )
                ),
                models.FlowExecution.status.in_(self.ACTIVE_ORCHESTRATOR_STATUSES),
                or_(
                    models.FlowExecution.status != "PENDING",
                    models.FlowExecution.agent_session_reference.isnot(None),
                    models.FlowExecution.orchestrator_worker_id.isnot(None),
                ),
                models.FlowExecution.stop_requested_at.is_(None),
            )
            .update(
                {
                    models.FlowExecution.stop_requested_at: now,
                    models.FlowExecution.stop_reason: reason,
                    models.FlowExecution.stop_source: "account_halt",
                },
                synchronize_session=False,
            )
        )

    def admit_runtime_start(
        self,
        db: Session,
        *,
        execution_id: Any,
        commit: bool = True,
        monitor_config: dict[str, Any] | None = None,
        worker_id: str | None = None,
    ) -> bool:
        """Serialize launch admission against halt activation and queued leasing.

        A launch admitted first is included in activation's stop snapshot. A
        launch arriving after activation never dispatches. No lock spans I/O.

        Admission is also refused for a row that carries a stop request or
        already ended (an operator stopped it while it was being prepared):
        the row is left exactly as it is, and in particular is never moved
        back to ``STARTING``. That refusal is the UPDATE's WHERE clause, not
        a read followed by an unconditional write: a stop that commits after
        the account lock is taken and before this statement still matches
        nothing.
        """
        from .account_halt import crud_account_halt

        account_id = (
            db.query(models.Flow.account_id)
            .join(
                models.FlowExecution,
                models.FlowExecution.flow_id == models.Flow.id,
            )
            .filter(models.FlowExecution.id == execution_id)
            .scalar()
        )
        if account_id is None:
            raise ValueError("Execution flow not found")
        crud_account_halt.lock_account(db, account_id=account_id)
        if "flows" in crud_account_halt.active_scopes(db, account_id=account_id):
            if commit:
                db.commit()
            return False
        moment = datetime.now(timezone.utc)
        updates: dict[Any, Any] = {
            FlowExecution.launch_requested_at: func.coalesce(
                FlowExecution.launch_requested_at, moment
            ),
            FlowExecution.status: "STARTING",
        }
        if monitor_config is not None:
            # Even a retry or confirmation nudge retains the first launch.
            updates[FlowExecution.monitor_config] = func.coalesce(
                FlowExecution.monitor_config, cast(monitor_config, JSONB)
            )
        count = (
            db.query(models.FlowExecution)
            .filter(
                models.FlowExecution.id == execution_id,
                models.FlowExecution.stop_requested_at.is_(None),
                FlowExecution.orchestrator_worker_id == worker_id
                if worker_id
                else true(),
                models.FlowExecution.status.notin_(
                    sorted(self.TERMINAL_EXECUTION_STATUSES)
                ),
            )
            .update(updates, synchronize_session=False)
        )
        if commit:
            db.commit()
        return bool(count)

    def lock_owned_execution(
        self, db: Session, *, execution_id: Any, worker_id: str
    ) -> bool:
        """Fence a status write until its transaction commits."""
        return (
            db.query(FlowExecution.id)
            .filter(
                FlowExecution.id == execution_id,
                FlowExecution.orchestrator_worker_id == worker_id,
            )
            .with_for_update()
            .first()
            is not None
        )

    def claim_external_effect(
        self, db: Session, *, execution_id: Any, worker_id: str | None
    ) -> bool:
        """Reserve the one non-replayable backport or hosted publication."""
        count = (
            db.query(FlowExecution)
            .filter(
                FlowExecution.id == execution_id,
                FlowExecution.orchestrator_worker_id == worker_id,
                FlowExecution.external_effect_claimed_at.is_(None),
                FlowExecution.stop_requested_at.is_(None),
                FlowExecution.status.notin_(sorted(self.TERMINAL_EXECUTION_STATUSES)),
            )
            .update(
                {FlowExecution.external_effect_claimed_at: datetime.now(timezone.utc)}
            )
        )
        db.commit()
        return bool(count)

    def cancel_unstarted_stop(self, db: Session, *, execution_id: Any) -> bool:
        """Complete a durable stop when no runtime was ever dispatched."""
        from datetime import timezone

        count = (
            db.query(models.FlowExecution)
            .filter(
                models.FlowExecution.id == execution_id,
                models.FlowExecution.agent_session_reference.is_(None),
                models.FlowExecution.launch_requested_at.is_(None),
                models.FlowExecution.stop_requested_at.isnot(None),
            )
            .update(
                {
                    models.FlowExecution.status: "STOPPED",
                    models.FlowExecution.stop_confirmed_at: datetime.now(timezone.utc),
                },
                synchronize_session=False,
            )
        )
        db.commit()
        return bool(count)

    # --- Park / resume on a human decision ---------------------------------
    #
    # The approval path and the orchestrator run in different processes, so
    # the park handshake is three durable steps on this row: request (approval
    # path), confirm (orchestrator, once the runtime is released), claim
    # (decision path, exactly once).

    WAITING_FOR_HUMAN_STATUS = "WAITING_FOR_HUMAN"
    #: Sibling park: the run is waiting for the executions it started (#633).
    WAITING_FOR_CHILDREN_STATUS = "WAITING_FOR_CHILDREN"
    RESUMING_STATUS = "RESUMING"
    #: What a parked run is waiting on. Closed vocabulary, written on the row
    #: by whoever requests the park and read by the orchestrator to decide
    #: which parked status to confirm into.
    PARK_KIND_HUMAN = "human"
    PARK_KIND_CHILDREN = "children"
    PARKED_STATUS_BY_KIND = {
        PARK_KIND_HUMAN: WAITING_FOR_HUMAN_STATUS,
        PARK_KIND_CHILDREN: WAITING_FOR_CHILDREN_STATUS,
    }
    #: Any end of a continuation ends the runs it continued.
    PARK_PARENT_CLOSE_STATUSES = TERMINAL_RUN_STATUSES
    #: Most links followed in one park chain; only a corrupt chain is longer.
    MAX_PARK_CHAIN_LINKS = 100
    #: The runtime is released and its cost is spent, but the work goes on.
    PARKED_EXECUTION_STATUSES = frozenset(
        {WAITING_FOR_HUMAN_STATUS, WAITING_FOR_CHILDREN_STATUS, RESUMING_STATUS}
    )

    def parked_status_for_kind(self, kind: Optional[str]) -> str:
        """Which parked status one park kind confirms into.

        An unknown or missing kind reads as a human park: rows written before
        the column existed are all approval parks, and a typo must not invent
        a status nothing sweeps.
        """
        return self.PARKED_STATUS_BY_KIND.get(
            str(kind or self.PARK_KIND_HUMAN), self.WAITING_FOR_HUMAN_STATUS
        )

    def request_park(
        self,
        db: Session,
        *,
        execution_id: Any,
        approval_request_id: Any,
        expires_at: Optional[datetime] = None,
        kind: str = PARK_KIND_HUMAN,
        commit: bool = True,
    ) -> bool:
        """Ask the orchestrator to park this execution on an approval.

        Only a live execution can be parked; a run that already finished
        (the human answered a question its agent had abandoned) must not be
        resurrected into a park. Returns True when the request was recorded.

        ``kind`` says what the run is waiting on: an approval request by
        default, or the children it started (``PARK_KIND_CHILDREN``, #633),
        in which case ``approval_request_id`` is the wait id grouping them.

        A human park is refused when that approval is no longer pending.
        The decision and this write run in different transactions; without
        the check, a decision that commits first resumes nothing, and the
        park then suspends a run whose answer is already on the request.
        Children parks are not approval requests and skip the check.
        """
        if kind == self.PARK_KIND_HUMAN and not self._approval_still_pending(
            db, approval_request_id
        ):
            return False
        count = (
            db.query(models.FlowExecution)
            .filter(
                models.FlowExecution.id == execution_id,
                models.FlowExecution.status.in_(self.ACTIVE_ORCHESTRATOR_STATUSES),
                models.FlowExecution.park_request_id.is_(None),
                # Interactive sessions wait in the live runtime for decisions.
                # Their controller owns checkpointing and native resume; the
                # independent approval/child park controller cannot rebind it.
                models.FlowExecution.trigger_event_details.op("->>")(
                    "_conversation_id"
                ).is_(None),
            )
            .update(
                {
                    models.FlowExecution.park_request_id: approval_request_id,
                    models.FlowExecution.park_kind: kind,
                    models.FlowExecution.park_requested_at: datetime.now(timezone.utc),
                    models.FlowExecution.park_expires_at: expires_at,
                },
                synchronize_session=False,
            )
        )
        if commit:
            db.commit()
        return bool(count)

    def _approval_still_pending(self, db: Session, approval_request_id: Any) -> bool:
        """Lock the approval row and report whether it is still pending.

        Same transaction as the park write that follows. A missing row is
        not pending: there is nothing to wait on.
        """
        from preloop.models.models.approval_request import ApprovalRequest

        row = (
            db.query(ApprovalRequest.id)
            .filter(
                ApprovalRequest.id == approval_request_id,
                ApprovalRequest.status == "pending",
            )
            .with_for_update()
            .first()
        )
        return row is not None

    def get_park_request(self, db: Session, *, execution_id: Any) -> Optional[dict]:
        """Read park intent fresh on each monitor poll (see get_stop_request)."""
        row = (
            db.query(
                models.FlowExecution.park_request_id,
                models.FlowExecution.park_kind,
                models.FlowExecution.park_requested_at,
                models.FlowExecution.park_expires_at,
                models.FlowExecution.parked_at,
            )
            .filter(models.FlowExecution.id == execution_id)
            .first()
        )
        if row is None or row.park_request_id is None:
            return None
        return {
            "request_id": row.park_request_id,
            "kind": str(row.park_kind or self.PARK_KIND_HUMAN),
            "requested_at": row.park_requested_at,
            "expires_at": row.park_expires_at,
            "parked_at": row.parked_at,
        }

    def holds_park(self, execution: Any) -> bool:
        """True when a runner's exit must not end this execution.

        Parking stops the runner job on purpose. The runner then reports
        ``complete`` with ``STOPPED``, which would overwrite the parked
        status and strand the decision with nothing to resume (#2598).
        Covers the parked and resuming statuses, and a park request the
        orchestrator has not confirmed yet (the exit can arrive first).

        Args:
            execution: The flow execution row.

        Returns:
            True when the row is parked, resuming, or about to park.
        """
        status = str(getattr(execution, "status", "") or "")
        if status in {
            self.WAITING_FOR_HUMAN_STATUS,
            self.WAITING_FOR_CHILDREN_STATUS,
            self.RESUMING_STATUS,
        }:
            return True
        return (
            status not in self.TERMINAL_EXECUTION_STATUSES
            and getattr(execution, "park_request_id", None) is not None
            and getattr(execution, "resume_execution_id", None) is None
            and getattr(execution, "stop_requested_at", None) is None
        )

    def confirm_park(
        self,
        db: Session,
        *,
        execution_id: Any,
        compute_seconds: int,
        kind: str = PARK_KIND_HUMAN,
        commit: bool = True,
    ) -> bool:
        """Record that the runtime is released and the run is genuinely parked.

        ``compute_seconds`` is the agent wall clock this park chain has spent
        so far. Time spent waiting (for a human, or for a child) is never
        added to it, which is what makes the flow's timeout budget pause
        while parked.

        Returns:
            True if this update matched exactly one execution and any requested
            commit succeeded. With ``commit=False`` the caller owns the transaction.
        """
        query = db.query(models.FlowExecution).filter(
            models.FlowExecution.id == execution_id,
            models.FlowExecution.status.notin_(tuple(self.TERMINAL_EXECUTION_STATUSES)),
            models.FlowExecution.stop_requested_at.is_(None),
            models.FlowExecution.parked_at.is_(None),
        )
        count = query.update(
            {
                models.FlowExecution.status: self.parked_status_for_kind(kind),
                models.FlowExecution.parked_at: datetime.now(timezone.utc),
                models.FlowExecution.parked_compute_seconds: max(0, compute_seconds),
            },
            synchronize_session=False,
        )
        if commit:
            db.commit()
        return count == 1

    def claim_parked_for_resume(
        self, db: Session, *, execution_id: Any, approval_request_id: Any
    ) -> bool:
        """Claim a parked execution for exactly one resume.

        A decision can arrive twice (console and mobile, a retried webhook, an
        expiry sweep racing a late approval). The conditional update is the
        whole idempotency story: the second caller claims zero rows and does
        nothing.

        The heartbeat is the lease: if this process dies before the resume
        execution is committed, ``reclaim_stale_resuming_claims`` returns the
        row to WAITING_FOR_HUMAN after the same stale timeout other claims
        use.
        """
        now = datetime.now(timezone.utc)
        count = (
            db.query(models.FlowExecution)
            .filter(
                models.FlowExecution.id == execution_id,
                models.FlowExecution.status == self.WAITING_FOR_HUMAN_STATUS,
                models.FlowExecution.park_request_id == approval_request_id,
                models.FlowExecution.resume_execution_id.is_(None),
            )
            .update(
                {
                    models.FlowExecution.status: self.RESUMING_STATUS,
                    models.FlowExecution.orchestrator_claimed_at: now,
                    models.FlowExecution.orchestrator_heartbeat_at: now,
                },
                synchronize_session=False,
            )
        )
        db.commit()
        return bool(count)

    def fail_parked_for_request(
        self,
        db: Session,
        *,
        execution_id: Any,
        approval_request_id: Any,
        failure_category: str,
        error_message: str,
        commit: bool = True,
    ) -> bool:
        """End a run parked on a refused or expired approval, failed closed.

        Used for native command parks, where a refusal must not continue the
        run: the command was the reason for the park, and an unattended agent
        that is told "no" has no human to agree a different plan with. The
        same conditional shape as :meth:`claim_parked_for_resume`, so a
        decision that arrives twice fails the row once and never fails a
        row that a resume already claimed.

        Args:
            db: Database session.
            execution_id: Parked execution.
            approval_request_id: Approval the row is parked on.
            failure_category: Stored ``failure_category``.
            error_message: Operator-visible reason.
            commit: Commit the update.

        Returns:
            True when this call failed the row.
        """
        now = datetime.now(timezone.utc)
        count = (
            db.query(models.FlowExecution)
            .filter(
                models.FlowExecution.id == execution_id,
                models.FlowExecution.status == self.WAITING_FOR_HUMAN_STATUS,
                models.FlowExecution.park_request_id == approval_request_id,
                models.FlowExecution.resume_execution_id.is_(None),
            )
            .update(
                {
                    models.FlowExecution.status: "FAILED",
                    models.FlowExecution.failure_category: failure_category,
                    models.FlowExecution.error_message: error_message,
                    models.FlowExecution.end_time: now,
                    models.FlowExecution.park_expires_at: None,
                },
                synchronize_session=False,
            )
        )
        if count:
            self.close_parked_parent_for_resume(
                db, resume_execution_id=execution_id, status="FAILED", end_time=now
            )
        if commit:
            db.commit()
        return bool(count)

    def claim_parked_children_for_resume(
        self, db: Session, *, execution_id: Any, wait_id: Any
    ) -> bool:
        """Claim a parent parked on children for exactly one resume (#633).

        The sibling of ``claim_parked_for_resume``, and the same single
        conditional UPDATE: two children finishing at the same instant both
        try to resume the parent, and the second one claims zero rows. The
        wait id is matched too, so a park that was already consumed and
        re-requested cannot be claimed by a late child of the previous wait.
        A durable stop intent also refuses the claim: a park-finalize that
        overwrote STOPPED into WAITING_FOR_CHILDREN must not resume spend
        after the operator stopped the tree.
        """
        now = datetime.now(timezone.utc)
        count = (
            db.query(models.FlowExecution)
            .filter(
                models.FlowExecution.id == execution_id,
                models.FlowExecution.status == self.WAITING_FOR_CHILDREN_STATUS,
                models.FlowExecution.park_request_id == wait_id,
                models.FlowExecution.resume_execution_id.is_(None),
                models.FlowExecution.stop_requested_at.is_(None),
            )
            .update(
                {
                    models.FlowExecution.status: self.RESUMING_STATUS,
                    models.FlowExecution.orchestrator_claimed_at: now,
                    models.FlowExecution.orchestrator_heartbeat_at: now,
                },
                synchronize_session=False,
            )
        )
        db.commit()
        return bool(count)

    def release_children_claim(self, db: Session, *, execution_id: Any) -> bool:
        """Return an unconsumed children claim to WAITING_FOR_CHILDREN.

        Used when the resume could not be created: the row goes back to
        parked so the sweep retries it. A claim that already has a resume
        execution is left alone, or the sweep would start a second one.
        """
        count = (
            db.query(models.FlowExecution)
            .filter(
                models.FlowExecution.id == execution_id,
                models.FlowExecution.status == self.RESUMING_STATUS,
                models.FlowExecution.resume_execution_id.is_(None),
            )
            .update(
                {
                    models.FlowExecution.status: self.WAITING_FOR_CHILDREN_STATUS,
                    models.FlowExecution.orchestrator_worker_id: None,
                    models.FlowExecution.orchestrator_claimed_at: None,
                    models.FlowExecution.orchestrator_heartbeat_at: None,
                },
                synchronize_session=False,
            )
        )
        db.commit()
        return bool(count)

    def list_parked_on_children(
        self, db: Session, *, limit: int = 200
    ) -> List[FlowExecution]:
        """Every execution currently parked on the children it started."""
        return (
            db.query(FlowExecution)
            .filter(
                FlowExecution.status == self.WAITING_FOR_CHILDREN_STATUS,
                FlowExecution.stop_requested_at.is_(None),
            )
            .order_by(FlowExecution.park_requested_at.asc(), FlowExecution.id.asc())
            .limit(limit)
            .all()
        )

    # --- Stopping a parent, and the tree it is parked on (#689) ------------

    #: Statuses at which an execution can no longer change on its own. Same
    #: set ``flow_delegation_budget.TERMINAL_STATUSES`` uses, restated here so
    #: the CRUD layer does not import a service; a test asserts the two
    #: spellings agree. A cascading stop must never write over a row that
    #: already finished, however it finished.
    TERMINAL_EXECUTION_STATUSES = TERMINAL_RUN_STATUSES

    #: ``stop_source`` written on an execution stopped because the parent it
    #: was started by was stopped. Distinct from ``account_halt`` so the tree
    #: can say why a row changed: a kill switch and a parent's stop are not
    #: the same event to whoever is reading the run afterwards.
    STOP_SOURCE_PARENT_STOP = "parent_stop"

    #: ``stop_source`` written on an execution stopped because an operator
    #: force-deleted the runner that held it (#841).
    STOP_SOURCE_RUNNER_DELETED = "runner_deleted"

    #: ``stop_source`` written by an operator's stop (the stop command on the
    #: execution) when the caller names no other source.
    STOP_SOURCE_MANUAL = "manual"

    #: ``stop_source`` written by the account kill switch.
    STOP_SOURCE_ACCOUNT_HALT = "account_halt"

    #: Statuses the orchestrator writes while it brings a runtime up. None of
    #: them may replace a terminal status (see :meth:`claim_live_status`).
    LIVE_LAUNCH_STATUSES = frozenset({"INITIALIZING", "STARTING", "RUNNING"})

    def claim_live_status(self, db: Session, *, execution_id: Any, status: str) -> bool:
        """Move a row to a launch status, unless it already ended.

        The orchestrator's ``INITIALIZING``/``STARTING``/``RUNNING`` writes
        go through here before anything else on the row changes. The UPDATE
        is conditional on the row not being terminal, so an operator's stop
        that landed while the runtime was being prepared is never overwritten
        by a later launch write; the caller learns it lost the race and tears
        down whatever it already created. The row lock taken by the UPDATE
        is held until the caller commits, so a concurrent stop waits for the
        whole launch write instead of interleaving with it.

        Not committed: the caller commits with the rest of its update.

        Returns:
            True when the row now carries ``status``; False when it is
            terminal (the caller must not launch or keep a runtime).
        """
        if status not in self.LIVE_LAUNCH_STATUSES:
            raise ValueError(f"not a launch status: {status}")
        count = (
            db.query(models.FlowExecution)
            .filter(
                models.FlowExecution.id == execution_id,
                models.FlowExecution.status.notin_(
                    sorted(self.TERMINAL_EXECUTION_STATUSES)
                ),
            )
            .update({models.FlowExecution.status: status}, synchronize_session=False)
        )
        return bool(count)

    def current_failure(
        self, db: Session, *, execution_id: Any
    ) -> dict[str, Any] | None:
        """Read the stored failure without reusing a stale ORM snapshot."""
        row = (
            db.query(
                models.FlowExecution.failure_category,
                models.FlowExecution.error_message,
            )
            .filter(
                models.FlowExecution.id == execution_id,
                models.FlowExecution.status == "FAILED",
            )
            .first()
        )
        if row is None:
            return None
        return {
            "failure_category": row.failure_category,
            "error_message": row.error_message,
        }

    def current_status(
        self, db: Session, *, execution_id: Any, lock: bool = False
    ) -> Optional[str]:
        """Read the stored status, bypassing any stale ORM snapshot."""
        query = db.query(models.FlowExecution.status).filter(
            models.FlowExecution.id == execution_id
        )
        if lock:
            query = query.with_for_update()
        row = query.first()
        return row[0] if row is not None else None

    def record_session_reference(
        self, db: Session, *, execution_id: Any, session_reference: str
    ) -> None:
        """Store the runtime a lost launch race created, without its status.

        The row keeps its terminal status. The reference is what lets the
        stop be confirmed later (and keeps the runtime counted against the
        account until it is).
        """
        db.query(models.FlowExecution).filter(
            models.FlowExecution.id == execution_id
        ).update(
            {models.FlowExecution.agent_session_reference: session_reference},
            synchronize_session=False,
        )
        db.commit()

    def stop_for_runner_removal(
        self,
        db: Session,
        *,
        execution_id: Any,
        reason: str,
        now: Optional[datetime] = None,
    ) -> bool:
        """Stop and settle one execution whose runner is being deleted.

        The stop intent is written the way an account halt writes it, with
        its own ``stop_source``. It is also confirmed here: termination is
        normally confirmed only by the owning runner's completion frame, and
        the runner is losing its credential in the same transaction, so no
        such frame can arrive. Leaving the stop unconfirmed would keep the
        execution monitor waiting on a runner that can no longer connect.

        A row that is already terminal keeps its status, result and cost;
        only a pending stop request on it is settled.

        An isolated publication that has not completed is marked failed, as
        an abandoned controller phase is, so its writer lease cannot be
        completed later.

        Args:
            db: Database session. The caller owns the transaction.
            execution_id: Execution held by the runner.
            reason: Operator-visible stop reason.
            now: Stop timestamp; defaults to ``datetime.now(UTC)``.

        Returns:
            True when this call moved the execution to ``STOPPED``.
        """
        moment = now or datetime.now(timezone.utc)
        stopped = (
            db.query(models.FlowExecution)
            .filter(
                models.FlowExecution.id == execution_id,
                models.FlowExecution.status.notin_(
                    sorted(self.TERMINAL_EXECUTION_STATUSES)
                ),
            )
            .update(
                {
                    models.FlowExecution.status: "STOPPED",
                    models.FlowExecution.end_time: moment,
                    models.FlowExecution.error_message: reason,
                    models.FlowExecution.park_expires_at: None,
                    models.FlowExecution.stop_requested_at: func.coalesce(
                        models.FlowExecution.stop_requested_at, moment
                    ),
                    models.FlowExecution.stop_reason: reason[:500],
                    models.FlowExecution.stop_source: self.STOP_SOURCE_RUNNER_DELETED,
                },
                synchronize_session=False,
            )
        )
        self.confirm_stop(db, execution_id=execution_id, commit=False)
        execution = (
            db.query(models.FlowExecution)
            .filter(models.FlowExecution.id == execution_id)
            .populate_existing()
            .first()
        )
        state = (
            (execution.result or {}).get("_private_publication") if execution else None
        )
        if isinstance(state, dict) and state.get("phase") not in {
            "complete",
            "failed",
        }:
            execution.result = {
                **(execution.result or {}),
                "_private_publication": {**state, "phase": "failed"},
            }
            db.add(execution)
        if stopped:
            self.close_parked_parent_for_resume(
                db,
                resume_execution_id=execution_id,
                status="STOPPED",
                end_time=moment,
                commit=False,
            )
        db.flush()
        return bool(stopped)

    def close_children_park_for_stop(
        self,
        db: Session,
        *,
        execution_id: Any,
        reason: str,
        now: Optional[datetime] = None,
        commit: bool = True,
        stop_source: Optional[str] = None,
    ) -> bool:
        """Close a park on children because the parent was stopped.

        One conditional UPDATE, and it is the whole race: it matches a row
        still sitting on ``WAITING_FOR_CHILDREN``, or a still-live row that
        has requested a children park but has not been confirmed yet. A
        child that finishes at the same instant either claims the park first
        (and this returns False, the caller then stops the resume it
        created) or claims nothing, because the row is already ``STOPPED``.
        Both orders leave exactly one outcome and no second resume.

        The park row is closed rather than left claimable: the expiry is
        cleared so no sweep looks at it again, while ``park_request_id`` and
        ``park_kind`` stay for the audit trail. ``stop_source`` is the
        automatic cause when the caller names one (``pr_merged`` and the
        like, #1032). An operator's stop names none, so this write records
        ``manual``, the same provenance as a plain stop: ``mark_stopped``
        matches nothing once the row is already terminal. When that operator
        stop has no runtime reference, ``stop_confirmed_at`` is set here too,
        because nothing else will confirm a parked row. ``parent_stop`` is
        reserved for children this stop ends.
        """
        moment = now or datetime.now(timezone.utc)
        values = {
            models.FlowExecution.status: "STOPPED",
            models.FlowExecution.end_time: moment,
            models.FlowExecution.error_message: reason,
            models.FlowExecution.park_expires_at: None,
            models.FlowExecution.stop_requested_at: func.coalesce(
                models.FlowExecution.stop_requested_at, moment
            ),
            models.FlowExecution.stop_reason: reason[:500],
            models.FlowExecution.orchestrator_worker_id: None,
            models.FlowExecution.orchestrator_claimed_at: None,
            models.FlowExecution.orchestrator_heartbeat_at: None,
        }
        if stop_source:
            values[models.FlowExecution.stop_source] = stop_source[:32]
        else:
            # The following mark_stopped misses a row this UPDATE just made
            # terminal, so an operator's provenance has to land here.
            values[models.FlowExecution.stop_source] = func.coalesce(
                models.FlowExecution.stop_source, self.STOP_SOURCE_MANUAL
            )
            values[models.FlowExecution.stop_confirmed_at] = case(
                (
                    models.FlowExecution.agent_session_reference.is_(None),
                    func.coalesce(models.FlowExecution.stop_confirmed_at, moment),
                ),
                else_=models.FlowExecution.stop_confirmed_at,
            )
        count = (
            db.query(models.FlowExecution)
            .filter(
                models.FlowExecution.id == execution_id,
                models.FlowExecution.resume_execution_id.is_(None),
                or_(
                    models.FlowExecution.status == self.WAITING_FOR_CHILDREN_STATUS,
                    and_(
                        models.FlowExecution.status == "RUNNING",
                        models.FlowExecution.park_kind == self.PARK_KIND_CHILDREN,
                        models.FlowExecution.parked_at.is_(None),
                    ),
                ),
            )
            .update(values, synchronize_session=False)
        )
        if count:
            self.close_parked_parent_for_resume(
                db, resume_execution_id=execution_id, status="STOPPED", end_time=moment
            )
        if commit:
            db.commit()
        return bool(count)

    def stop_for_parent_stop(
        self,
        db: Session,
        *,
        execution_id: Any,
        reason: str,
        now: Optional[datetime] = None,
        commit: bool = True,
    ) -> bool:
        """Stop one execution because the run that started it was stopped.

        Conditional on the row not being terminal already, which is what
        keeps a child that completed while the stop was in flight: it keeps
        its own terminal status, its result and its cost, and this returns
        False rather than overwriting any of them.

        The durable stop intent is written alongside the status so a runtime
        that is still alive is actually torn down: the orchestrator polls
        ``stop_requested_at`` on every loop and a runner reads it through the
        same path an account halt uses. ``stop_reason`` is what the execution
        tree shows for a row this stop changed.
        """
        moment = now or datetime.now(timezone.utc)
        count = (
            db.query(models.FlowExecution)
            .filter(
                models.FlowExecution.id == execution_id,
                models.FlowExecution.status.notin_(
                    sorted(self.TERMINAL_EXECUTION_STATUSES)
                ),
            )
            .update(
                {
                    models.FlowExecution.status: "STOPPED",
                    models.FlowExecution.end_time: moment,
                    models.FlowExecution.error_message: reason,
                    models.FlowExecution.park_expires_at: None,
                    models.FlowExecution.stop_requested_at: func.coalesce(
                        models.FlowExecution.stop_requested_at, moment
                    ),
                    models.FlowExecution.stop_reason: reason[:500],
                    models.FlowExecution.stop_source: self.STOP_SOURCE_PARENT_STOP,
                },
                synchronize_session=False,
            )
        )
        if count:
            self.close_parked_parent_for_resume(
                db, resume_execution_id=execution_id, status="STOPPED", end_time=moment
            )
        if commit:
            db.commit()
        return bool(count)

    def record_stop_coverage(
        self,
        db: Session,
        *,
        execution_id: Any,
        coverage: Dict[str, Any],
        commit: bool = True,
    ) -> bool:
        """Record on a stopped parent how far its tree got (#689).

        Written under the reserved ``_stop_coverage`` key of the execution's
        own trigger details, next to the other platform-authored blocks, so
        the record of a stopped tree is the execution row rather than a log
        line somebody has to find.
        """
        row = self.get(db, id=execution_id)
        if row is None:
            return False
        details = dict(row.trigger_event_details or {})
        details[STOP_COVERAGE_KEY] = coverage
        row.trigger_event_details = details
        db.add(row)
        if commit:
            db.commit()
        else:
            db.flush()
        return True

    def mark_park_resumed(
        self,
        db: Session,
        *,
        execution_id: Any,
        resume_execution_id: Any,
        commit: bool = True,
    ) -> bool:
        """Link a RESUMING park claim to the resume execution just flushed.

        After this write the claim is consumed: a later dispatch failure
        must not release it, and the sweep must not create a second resume.
        """
        count = (
            db.query(models.FlowExecution)
            .filter(
                models.FlowExecution.id == execution_id,
                models.FlowExecution.status == self.RESUMING_STATUS,
                models.FlowExecution.resume_execution_id.is_(None),
            )
            .update(
                {models.FlowExecution.resume_execution_id: resume_execution_id},
                synchronize_session=False,
            )
        )
        if commit:
            db.commit()
        return bool(count)

    def park_ancestor_ids(self, db: Session, *, execution_id: Any) -> List[uuid.UUID]:
        """Ids of the parked runs this execution continues, nearest first.

        Follows ``resume_execution_id`` backwards, so only a resume the
        platform committed counts. Bounded by ``MAX_PARK_CHAIN_LINKS``.

        Args:
            db: Database session.
            execution_id: Any run of a chain.

        Returns:
            The earlier runs of the chain, without ``execution_id``.
        """
        row = models.FlowExecution
        chain = (
            select(row.id.label("id"), literal(1).label("depth"))
            .where(row.resume_execution_id == execution_id)
            .cte("park_chain", recursive=True)
        )
        chain = chain.union_all(
            select(row.id, chain.c.depth + 1).where(
                row.resume_execution_id == chain.c.id,
                chain.c.depth < self.MAX_PARK_CHAIN_LINKS,
            )
        )
        rows = db.execute(select(chain.c.id).order_by(chain.c.depth)).all()
        return [
            found
            for found in dict.fromkeys(r.id for r in rows)
            if found != execution_id
        ]

    def park_continuation_ids(
        self, db: Session, *, execution_id: Any
    ) -> List[uuid.UUID]:
        """Ids of the runs that continued this one after a park, in order.

        Args:
            db: Database session.
            execution_id: Any run of a chain.

        Returns:
            The later runs of the chain, without ``execution_id``.
        """
        row = models.FlowExecution
        chain = (
            select(row.resume_execution_id.label("id"), literal(1).label("depth"))
            .where(row.id == execution_id, row.resume_execution_id.is_not(None))
            .cte("park_chain", recursive=True)
        )
        chain = chain.union_all(
            select(row.resume_execution_id, chain.c.depth + 1).where(
                row.id == chain.c.id,
                row.resume_execution_id.is_not(None),
                chain.c.depth < self.MAX_PARK_CHAIN_LINKS,
            )
        )
        rows = db.execute(select(chain.c.id).order_by(chain.c.depth)).all()
        return [
            found
            for found in dict.fromkeys(r.id for r in rows)
            if found != execution_id
        ]

    def park_chain_results(self, db: Session, *, execution_id: Any) -> List[Row[Any]]:
        """``(id, result)`` of the other runs of a park chain, nearest first.

        Args:
            db: Database session.
            execution_id: Any run of a chain.

        Returns:
            Earlier runs first, then the later ones.
        """
        ids = [
            *self.park_ancestor_ids(db, execution_id=execution_id),
            *self.park_continuation_ids(db, execution_id=execution_id),
        ]
        if not ids:
            return []
        row = models.FlowExecution
        found = {
            item.id: item
            for item in db.execute(select(row.id, row.result).where(row.id.in_(ids)))
        }
        return [found[item] for item in ids if item in found]

    def close_parked_parent_for_resume(
        self,
        db: Session,
        *,
        resume_execution_id: Any,
        status: str,
        end_time: Optional[datetime] = None,
        commit: bool = False,
    ) -> int:
        """Mark every parked run of a chain terminal once its last run ends.

        Starts at the row whose ``resume_execution_id`` is this child and
        follows the chain back to the first parked run, because each approval
        in a run adds one more ``RESUMING`` row. Rows that already ended keep
        their status. Crash-stranded claims (RESUMING with no child) are left
        for ``reclaim_stale_resuming_claims``.

        Returns:
            How many rows were closed.
        """
        if status not in self.PARK_PARENT_CLOSE_STATUSES:
            return 0
        if resume_execution_id is None:
            return 0
        from preloop.services.flow_failure_category import (
            FAILURE_CATEGORY_CANCELLED,
            FAILURE_CATEGORY_RESUME_FAILED,
        )

        closed_at = end_time or datetime.now(timezone.utc)
        values: dict[Any, Any] = {
            models.FlowExecution.status: status,
            models.FlowExecution.end_time: closed_at,
        }
        # The parked row ends with its continuation. A failed continuation
        # must not leave the parked row as an uncategorised failure.
        if status in RUN_OUTCOME_STATUSES["failed"]:
            values[models.FlowExecution.failure_category] = (
                FAILURE_CATEGORY_RESUME_FAILED
            )
        elif status in RUN_OUTCOME_STATUSES["cancelled"]:
            values[models.FlowExecution.failure_category] = FAILURE_CATEGORY_CANCELLED
        count = (
            db.query(models.FlowExecution)
            .filter(
                models.FlowExecution.resume_execution_id == resume_execution_id,
                models.FlowExecution.status == self.RESUMING_STATUS,
                models.FlowExecution.resume_execution_id.isnot(None),
            )
            .update(values, synchronize_session=False)
        )
        # A chain left open by a direct parent that was already closed is
        # found by ``close_finished_park_chains``, so the ordinary end of a
        # run that never parked costs one indexed update.
        if count:
            earlier = self.park_ancestor_ids(db, execution_id=resume_execution_id)
            if len(earlier) > 1:
                count += (
                    db.query(models.FlowExecution)
                    .filter(
                        models.FlowExecution.id.in_(earlier),
                        models.FlowExecution.status == self.RESUMING_STATUS,
                    )
                    .update(values, synchronize_session=False)
                )
        if commit:
            db.commit()
        return count

    def close_finished_park_chains(
        self, db: Session, *, limit: int = 100
    ) -> List[uuid.UUID]:
        """Close parked runs whose continuation ended without closing them.

        Repairs chains recorded before the whole chain was closed, and any
        chain whose last run ended on a path that does not close it.

        Args:
            db: Database session.
            limit: Most chains to repair in one call.

        Returns:
            Ids of the runs that were closed.
        """
        continuation = aliased(models.FlowExecution)
        stuck = db.execute(
            select(
                models.FlowExecution.id,
                continuation.id.label("continuation_id"),
                continuation.status,
                continuation.end_time,
            )
            .join(
                continuation,
                continuation.id == models.FlowExecution.resume_execution_id,
            )
            .where(
                models.FlowExecution.status == self.RESUMING_STATUS,
                continuation.status.in_(sorted(self.TERMINAL_EXECUTION_STATUSES)),
            )
            .order_by(models.FlowExecution.id)
            .limit(limit)
        ).all()
        closed: List[uuid.UUID] = []
        for row in stuck:
            candidates = self.park_ancestor_ids(db, execution_id=row.continuation_id)
            open_ids = list(
                db.scalars(
                    select(models.FlowExecution.id).where(
                        models.FlowExecution.id.in_(candidates),
                        models.FlowExecution.status == self.RESUMING_STATUS,
                    )
                )
            )
            if self.close_parked_parent_for_resume(
                db,
                resume_execution_id=row.continuation_id,
                status=row.status,
                end_time=row.end_time,
            ):
                closed.extend(open_ids)
        db.commit()
        return closed

    def reclaim_stale_resuming_claims(
        self,
        db: Session,
        *,
        now: datetime,
        stale_after_seconds: Optional[int] = None,
    ) -> int:
        """Return stranded RESUMING claims whose lease has expired.

        A crash between ``claim_parked_for_resume`` and committing the resume
        execution leaves status RESUMING with no child. No other sweep looks
        at that status. Same stale window as orchestrator worker claims.
        Consumed claims (``resume_execution_id`` set) are left alone so a
        failed dispatch cannot double-run.

        Human parks only: a claim on a children park goes back to
        WAITING_FOR_CHILDREN instead, which is
        ``reclaim_stale_children_claims``. Rows written before ``park_kind``
        existed are human parks, so a NULL kind belongs here.
        """
        return self._reclaim_stale_claims(
            db,
            now=now,
            stale_after_seconds=stale_after_seconds,
            kind=self.PARK_KIND_HUMAN,
        )

    def reclaim_stale_children_claims(
        self,
        db: Session,
        *,
        now: datetime,
        stale_after_seconds: Optional[int] = None,
    ) -> int:
        """Return stranded children-park claims to WAITING_FOR_CHILDREN (#633).

        Same lease, same reasoning, different parked status: a parent whose
        resume was never created has to become claimable again by the next
        child completion or by the sweep.
        """
        return self._reclaim_stale_claims(
            db,
            now=now,
            stale_after_seconds=stale_after_seconds,
            kind=self.PARK_KIND_CHILDREN,
        )

    def _reclaim_stale_claims(
        self,
        db: Session,
        *,
        now: datetime,
        stale_after_seconds: Optional[int],
        kind: str,
    ) -> int:
        """One conditional UPDATE returning expired claims of one park kind."""
        from preloop.config import settings

        stale_after = (
            stale_after_seconds
            if stale_after_seconds is not None
            else int(settings.flow_execution_claim_stale_seconds)
        )
        stale_before = now - timedelta(seconds=max(1, stale_after))
        if kind == self.PARK_KIND_CHILDREN:
            kind_filter = models.FlowExecution.park_kind == self.PARK_KIND_CHILDREN
        else:
            kind_filter = or_(
                models.FlowExecution.park_kind.is_(None),
                models.FlowExecution.park_kind != self.PARK_KIND_CHILDREN,
            )
        count = (
            db.query(models.FlowExecution)
            .filter(
                models.FlowExecution.status == self.RESUMING_STATUS,
                models.FlowExecution.resume_execution_id.is_(None),
                or_(
                    models.FlowExecution.orchestrator_heartbeat_at.is_(None),
                    models.FlowExecution.orchestrator_heartbeat_at < stale_before,
                ),
                kind_filter,
            )
            .update(
                {
                    models.FlowExecution.status: self.parked_status_for_kind(kind),
                    models.FlowExecution.orchestrator_worker_id: None,
                    models.FlowExecution.orchestrator_claimed_at: None,
                    models.FlowExecution.orchestrator_heartbeat_at: None,
                },
                synchronize_session=False,
            )
        )
        db.commit()
        return int(count or 0)

    def list_parked_for_request(
        self, db: Session, *, approval_request_id: Any
    ) -> List[FlowExecution]:
        """Every execution parked on one approval request."""
        return (
            db.query(FlowExecution)
            .filter(
                FlowExecution.park_request_id == approval_request_id,
                FlowExecution.status == self.WAITING_FOR_HUMAN_STATUS,
            )
            .all()
        )

    def list_parked_expired(
        self, db: Session, *, now: datetime, limit: int = 50
    ) -> List[FlowExecution]:
        """Parked executions whose approval window has closed."""
        return (
            db.query(FlowExecution)
            .filter(
                FlowExecution.status == self.WAITING_FOR_HUMAN_STATUS,
                FlowExecution.park_expires_at.isnot(None),
                FlowExecution.park_expires_at <= now,
            )
            .order_by(FlowExecution.park_expires_at.asc())
            .limit(limit)
            .all()
        )

    def get_stop_request(self, db: Session, *, execution_id: Any) -> Optional[dict]:
        """Read intent fresh on each monitor poll, independent of halt caching."""
        row = (
            db.query(
                models.FlowExecution.stop_requested_at,
                models.FlowExecution.stop_reason,
                models.FlowExecution.stop_source,
                models.FlowExecution.stop_confirmed_at,
            )
            .filter(models.FlowExecution.id == execution_id)
            .first()
        )
        if row is None or row.stop_requested_at is None:
            return None
        return {
            "requested_at": row.stop_requested_at,
            "reason": row.stop_reason,
            "source": row.stop_source,
            "confirmed_at": row.stop_confirmed_at,
        }

    def confirm_stop(
        self,
        db: Session,
        *,
        execution_id: Any,
        commit: bool = True,
        drop_unconfirmed_reason: Optional[str] = None,
    ) -> None:
        """Record confirmed terminal runtime evidence, never an optimistic request.

        ``drop_unconfirmed_reason``, when set, is removed from ``stop_reason``
        in the same write. That sentence only explained why termination was
        still outstanding, and it contradicts ``stop_confirmed_at``.
        """
        from datetime import timezone

        values: Dict[Any, Any] = {
            models.FlowExecution.stop_confirmed_at: datetime.now(timezone.utc),
        }
        if drop_unconfirmed_reason:
            stripped = func.nullif(
                func.btrim(
                    func.replace(
                        func.coalesce(models.FlowExecution.stop_reason, ""),
                        drop_unconfirmed_reason,
                        "",
                    ),
                    "; ",
                ),
                "",
            )
            values[models.FlowExecution.stop_reason] = case(
                (
                    models.FlowExecution.stop_reason.contains(drop_unconfirmed_reason),
                    stripped,
                ),
                else_=models.FlowExecution.stop_reason,
            )
        db.query(models.FlowExecution).filter(
            models.FlowExecution.id == execution_id,
            models.FlowExecution.stop_requested_at.isnot(None),
            models.FlowExecution.stop_confirmed_at.is_(None),
        ).update(values, synchronize_session=False)
        if commit:
            db.commit()

    def abandon_unverified_stop(
        self,
        db: Session,
        *,
        execution_id: Any,
        attempts: int,
    ) -> None:
        """Take a terminal run out of recovery without claiming termination.

        Only the recovery bound calls this, after repeated attempts could not
        confirm the stop. ``stop_confirmed_at`` stays NULL, because nobody saw
        the runtime end. :data:`RECOVERY_EXHAUSTED_MARKER` is appended to
        ``stop_reason`` instead, and the recovery predicate skips a terminal
        row that carries it, so the row leaves recovery while still reading
        as unconfirmed.
        """
        reason = (
            f"{self.RECOVERY_EXHAUSTED_MARKER} after {int(attempts)} attempts; "
            "operator inspection required"
        )
        reason_value = case(
            (
                func.coalesce(models.FlowExecution.stop_reason, "") == "",
                reason,
            ),
            # Trim the earlier reason, never the marker: the predicate and
            # the operator both read it.
            else_=func.left(
                models.FlowExecution.stop_reason, max(0, 500 - len(reason) - 2)
            )
            + "; "
            + reason,
        )
        db.query(models.FlowExecution).filter(
            models.FlowExecution.id == execution_id,
            models.FlowExecution.stop_requested_at.isnot(None),
            models.FlowExecution.stop_confirmed_at.is_(None),
            models.FlowExecution.status.in_(self.TERMINAL_EXECUTION_STATUSES),
            ~func.coalesce(models.FlowExecution.stop_reason, "").contains(
                self.RECOVERY_EXHAUSTED_MARKER
            ),
        ).update(
            {models.FlowExecution.stop_reason: reason_value},
            synchronize_session=False,
        )
        db.commit()

    def fail_unleased_runner_execution(
        self,
        db: Session,
        *,
        execution_id: Any,
        pool: str,
        wait_seconds: int,
        detail: str | None = None,
    ) -> bool:
        """Fail an expired queue wait without manufacturing a user cancellation.

        The account lock is the same lock used by runner admission and stop.
        An assignment or a user's stop that wins first keeps its own outcome.
        """
        from .account_halt import crud_account_halt
        from preloop.services.flow_failure_messages import RUNNER_UNAVAILABLE

        account_id = (
            db.query(models.Flow.account_id)
            .join(models.FlowExecution, models.FlowExecution.flow_id == models.Flow.id)
            .filter(models.FlowExecution.id == execution_id)
            .scalar()
        )
        if account_id is None:
            return False
        crud_account_halt.lock_account(db, account_id=account_id)
        execution = self.get(db, id=execution_id, refresh=True)
        assignment = (
            db.query(models.FlowRunnerAssignment)
            .filter(models.FlowRunnerAssignment.execution_id == execution_id)
            .with_for_update()
            .first()
        )
        if (
            execution is None
            or assignment is not None
            or execution.runner_id is not None
            or execution.stop_requested_at is not None
            or execution.status in self.TERMINAL_EXECUTION_STATUSES
            or not str(execution.agent_session_reference or "").startswith(
                "runner:queued:"
            )
        ):
            db.commit()
            return False
        self.update(
            db,
            db_obj=execution,
            obj_in={
                "status": "FAILED",
                "failure_category": "runner_unavailable",
                "routing_reason": "queue_timeout",
                "error_message": RUNNER_UNAVAILABLE.format(
                    pool=pool, wait_seconds=wait_seconds
                )
                + (f" {detail}" if detail else ""),
                "end_time": datetime.now(timezone.utc),
            },
        )
        db.commit()
        return True

    def request_runner_stop(self, db: Session, *, execution_id: Any) -> None:
        """Signal only this execution's runner, or confirm cancellation before lease."""
        from .account_halt import crud_account_halt

        account_id = (
            db.query(models.Flow.account_id)
            .join(
                models.FlowExecution,
                models.FlowExecution.flow_id == models.Flow.id,
            )
            .filter(models.FlowExecution.id == execution_id)
            .scalar()
        )
        if account_id is None:
            raise ValueError("Execution flow not found")
        crud_account_halt.lock_account(db, account_id=account_id)
        execution = self.get(db, id=execution_id, refresh=True)
        # Halt the one assignment, not the runner: the same machine may be
        # running other executions that were not stopped.
        assignment = (
            db.query(models.FlowRunnerAssignment)
            .filter(models.FlowRunnerAssignment.execution_id == execution_id)
            .with_for_update()
            .first()
        )
        if assignment is not None:
            assignment.halt_requested = True
        elif execution.status not in self.TERMINAL_EXECUTION_STATUSES and str(
            execution.agent_session_reference or ""
        ).startswith("runner:queued:"):
            execution.status = "STOPPED"
            execution.failure_category = "cancelled"
            stopped_at = datetime.now(timezone.utc)
            execution.end_time = stopped_at
            self.confirm_stop(db, execution_id=execution_id, commit=False)
            self.close_parked_parent_for_resume(
                db,
                resume_execution_id=execution_id,
                status="STOPPED",
                end_time=stopped_at,
                commit=False,
            )
        db.commit()

    @staticmethod
    def _recovery_eligible() -> ColumnElement[bool]:
        """Keep monitoring pending stops during halt; exclude unstarted halt churn."""
        from sqlalchemy import exists

        halted = exists().where(
            models.AccountHalt.account_id == models.Flow.account_id,
            models.AccountHalt.scope == "flows",
            models.AccountHalt.is_active,
            models.Flow.id == models.FlowExecution.flow_id,
        )
        return or_(
            models.FlowExecution.agent_session_reference.isnot(None),
            models.FlowExecution.stop_requested_at.isnot(None),
            ~halted,
        )

    @classmethod
    def _active_or_unconfirmed_stop(cls) -> ColumnElement[bool]:
        from sqlalchemy import and_

        return or_(
            models.FlowExecution.status.in_(cls.ACTIVE_ORCHESTRATOR_STATUSES),
            and_(
                models.FlowExecution.stop_requested_at.isnot(None),
                models.FlowExecution.stop_confirmed_at.is_(None),
                models.FlowExecution.agent_session_reference.isnot(None),
                # A terminal run the recovery bound gave up on stays
                # unconfirmed but is no longer recovered.
                or_(
                    ~models.FlowExecution.status.in_(cls.TERMINAL_EXECUTION_STATUSES),
                    ~func.coalesce(models.FlowExecution.stop_reason, "").contains(
                        cls.RECOVERY_EXHAUSTED_MARKER
                    ),
                ),
            ),
        )

    @staticmethod
    def _admitted_predicate(stale_before: datetime) -> ColumnElement[bool]:
        """Executions that hold, or are about to hold, a runtime slot.

        An agent session means a container exists whatever the worker is
        doing. A live claim heartbeat means a worker is starting one. A claim
        whose heartbeat went stale is a dead worker and must not keep an
        account's slot occupied forever.
        """
        from sqlalchemy import and_

        return or_(
            models.FlowExecution.agent_session_reference.isnot(None),
            and_(
                models.FlowExecution.orchestrator_worker_id.isnot(None),
                models.FlowExecution.orchestrator_heartbeat_at.isnot(None),
                models.FlowExecution.orchestrator_heartbeat_at >= stale_before,
            ),
        )

    def admitted_flow_ids(
        self, db: Session, *, account_id: Any, stale_after_seconds: int = 120
    ) -> list[uuid.UUID]:
        """Name the flow of every hosted run that holds a slot of one account."""
        from preloop.services.runner_service import runner_assigned_execution_clause

        run = models.FlowExecution
        stale_before = datetime.now(timezone.utc) - timedelta(
            seconds=max(1, stale_after_seconds)
        )
        query = (
            select(run.flow_id)
            .join(models.Flow, models.Flow.id == run.flow_id)
            .where(
                models.Flow.account_id == account_id,
                run.status.in_(self.ACTIVE_ORCHESTRATOR_STATUSES),
                self._admitted_predicate(stale_before),
                ~runner_assigned_execution_clause(
                    reference_column=run.agent_session_reference,
                    runner_id_column=run.runner_id,
                ),
            )
        )
        return list(db.scalars(query))

    def count_admitted_by_account(
        self,
        db: Session,
        *,
        stale_after_seconds: int = 120,
        account_id: Optional[Any] = None,
        exclude_execution_id: Optional[Any] = None,
        hosted_only: bool = False,
    ) -> Dict[Any, int]:
        """How many executions each account currently has admitted.

        Parked runs (WAITING_FOR_HUMAN, WAITING_FOR_CHILDREN) are deliberately
        absent: they hold no container, no runner and no worker, so counting
        them would let one human decision, or one slow child, block an
        account's remaining slots for days.

        Args:
            db: Database session.
            stale_after_seconds: Seconds after which a claim heartbeat is dead.
            account_id: Count one account instead of every account.
            exclude_execution_id: Leave this execution out of the count.
            hosted_only: Count executions that need hosted compute and skip
                the ones a private runner already holds. The per-account cap
                bounds a shared pool; an account's own runners are bounded by
                their own concurrency, so counting them there would punish
                exactly the accounts that bring capacity.
        """
        from datetime import datetime, timedelta, timezone

        from sqlalchemy import func

        from preloop.services.runner_service import runner_assigned_execution_clause

        stale_before = datetime.now(timezone.utc) - timedelta(
            seconds=max(1, stale_after_seconds)
        )
        query = (
            db.query(
                models.Flow.account_id,
                func.count(models.FlowExecution.id),
            )
            .join(models.Flow, models.Flow.id == models.FlowExecution.flow_id)
            .filter(
                models.FlowExecution.status.in_(self.ACTIVE_ORCHESTRATOR_STATUSES),
                self._admitted_predicate(stale_before),
            )
        )
        if hosted_only:
            query = query.filter(
                ~runner_assigned_execution_clause(
                    reference_column=models.FlowExecution.agent_session_reference,
                    runner_id_column=models.FlowExecution.runner_id,
                )
            )
        if account_id is not None:
            query = query.filter(models.Flow.account_id == account_id)
        if exclude_execution_id is not None:
            query = query.filter(models.FlowExecution.id != exclude_execution_id)
        return {
            row_account: int(count)
            for row_account, count in query.group_by(models.Flow.account_id).all()
        }

    @contextmanager
    def stale_claim_reaper_lease(
        self,
        db: Session,
        *,
        holder: str = "",
    ) -> Iterator[bool]:
        """Hold "one stale-claim reaper pass at a time", instance wide.

        Yields True to the single caller that took the lease and False to
        every other caller, which then skips its pass. Losing is not an
        error: the pass runs on a timer and the holder is doing the same
        work.

        A session-level ``pg_try_advisory_lock``, not a leased row: it is
        released by ``pg_advisory_unlock`` on the way out, and by Postgres
        itself if the holder's connection dies, so a crashed reaper cannot
        wedge every replica the way an expiring row lease would until its
        deadline passed. The lock is pinned to a dedicated checkout from
        the bind, not the Session's connection. ``record_redispatch``
        commits mid-pass; SQLAlchemy 2 then returns the Session checkout
        to the pool, so unlocking on ``db`` can land on a different
        connection, return false, and strand the lock until recycle.
        Unlock still rolls the Session back first so an aborted pass
        cannot raise ``PendingRollbackError`` on later Session use.
        Rollback failure does not skip the unlock. If unlock does not
        verifiably succeed, the dedicated checkout is invalidated so
        Postgres drops the lock now instead of at pool recycle.
        Non-Postgres dialects (single-process dev, SQLite tests) always
        win the lease: there is no second reaper to exclude.

        Args:
            db: Database session for the pass. The lock lives on a
                dedicated connection from the same bind.
            holder: Optional worker id, logged so "who is reaping?" has an
                answer.

        Yields:
            True when this caller may run the pass.
        """
        from preloop.services.execution_reaper import STALE_CLAIM_REAPER_LOCK_KEY

        with self.runtime_lease(db, key=STALE_CLAIM_REAPER_LOCK_KEY) as acquired:
            try:
                yield acquired
            finally:
                if acquired:
                    try:
                        db.rollback()
                    except Exception:
                        logger.warning(
                            "Rollback after the stale-claim reaper pass failed"
                        )

    @contextmanager
    def runtime_lease(self, db: Session, *, key: str) -> Iterator[bool]:
        """Try a named session lock on a dedicated checkout across awaits/commits.

        A process exit releases the lock even during a cold pull. Keep this
        connection out of transactions while the caller talks to the runtime.
        """
        from sqlalchemy import text
        from sqlalchemy.engine import Engine

        bind = db.get_bind()
        dialect = getattr(getattr(bind, "dialect", None), "name", None)
        if bind is None or dialect != "postgresql":
            yield True
            return

        engine = bind if isinstance(bind, Engine) else bind.engine
        # An image pull nested inside the execution lease can take its second
        # advisory lock on the same connection. Ten cold starts must not need
        # twenty pinned checkouts before any of their heartbeats can run.
        parent = (
            _execution_lock_connection.get() if key.startswith("agent-image:") else None
        )
        checkout = nullcontext(parent) if parent is not None else engine.connect()
        with checkout as lock_conn:
            acquired = bool(
                lock_conn.execute(
                    text("SELECT pg_try_advisory_lock(hashtextextended(:key, 0))"),
                    {"key": key},
                ).scalar()
            )
            # Session-level lock survives commit. End autobegin so this
            # checkout is not idle-in-transaction across the pass.
            lock_conn.commit()
            if not acquired:
                yield False
                return
            token = (
                _execution_lock_connection.set(lock_conn)
                if key.startswith("flow-run:")
                else None
            )
            try:
                yield True
            finally:
                if token is not None:
                    _execution_lock_connection.reset(token)
                released = False
                try:
                    released = bool(
                        lock_conn.execute(
                            text(
                                "SELECT pg_advisory_unlock(hashtextextended(:key, 0))"
                            ),
                            {"key": key},
                        ).scalar()
                    )
                    lock_conn.commit()
                except Exception:  # noqa: BLE001
                    logger.warning("Failed to release the runtime lease")
                if not released:
                    logger.error(
                        "Runtime lease was not released; closing the "
                        "connection so Postgres drops the lock now, not at recycle"
                    )
                    lock_conn.invalidate()

    def record_redispatch(
        self,
        db: Session,
        *,
        execution_ids: Iterable[Any],
        now: Optional[datetime] = None,
    ) -> int:
        """Count a reaper re-publish against each execution.

        The counter is what the backoff grows on, and it lives on the row
        rather than in a worker process so every replica applies the same
        schedule to the same execution.

        Returns:
            How many rows were updated.
        """
        from sqlalchemy import func

        ids = [execution_id for execution_id in execution_ids]
        if not ids:
            return 0
        moment = now or datetime.now(timezone.utc)
        updated = (
            db.query(FlowExecution)
            .filter(FlowExecution.id.in_(ids))
            .update(
                {
                    FlowExecution.redispatch_count: func.coalesce(
                        FlowExecution.redispatch_count, 0
                    )
                    + 1,
                    FlowExecution.last_redispatch_at: moment,
                },
                synchronize_session=False,
            )
        )
        db.commit()
        return int(updated or 0)

    def image_pull_failure(
        self, db: Session, *, key: uuid.UUID
    ) -> tuple[uuid.UUID, str] | None:
        """Read a cold-pull outcome without holding a transaction while waiting."""
        row = (
            db.query(
                models.AgentImagePullFailure.generation,
                models.AgentImagePullFailure.reason,
            )
            .filter_by(id=key)
            .first()
        )
        db.commit()
        return (row[0], row[1]) if row else None

    def finish_image_pull(
        self, db: Session, *, key: uuid.UUID, failure: str | None
    ) -> None:
        """Record a failure for current waiters, or clear it after a successful retry."""
        if failure is None:
            db.query(models.AgentImagePullFailure).filter_by(id=key).delete()
        else:
            db.merge(
                models.AgentImagePullFailure(
                    id=key, generation=uuid.uuid4(), reason=failure[:1024]
                )
            )
        db.commit()

    def container_lifetime(
        self, db: Session, *, execution_id: uuid.UUID
    ) -> tuple[uuid.UUID, str, datetime | None, bool] | None:
        """Read ownership, retention clock and recorded artifact-transfer failures."""
        row = (
            db.query(
                FlowExecution.flow_id,
                FlowExecution.status,
                FlowExecution.end_time,
                FlowExecution.startup_receipt["_completion"]["post_result_failures"],
            )
            .filter(FlowExecution.id == execution_id)
            .first()
        )
        db.commit()
        if row is None:
            return None
        failed = set(row[3] or []) & ARTIFACT_TRANSFER_FAILURES
        return row[0], row[1], row[2], bool(failed)

    def lock_runtime_source(
        self,
        db: Session,
        *,
        account_id: uuid.UUID | str,
        flow_id: uuid.UUID | str,
        execution_id: uuid.UUID,
        runtime_session_id: uuid.UUID | None = None,
        attempt_id: uuid.UUID | None = None,
        builtin: bool | None = None,
    ) -> bool:
        """Keep the worker's stored binding stable through the current write.

        A recovered monitor can maintain a run independently of reader access.
        For a session credential, also match the session and launch attempt
        after the worker's intervening commits.

        Args:
            db: Transaction that will write the session or credential.
            account_id: Account expected to own the flow.
            flow_id: Flow selected for launch or recovery.
            execution_id: Run being maintained.
            runtime_session_id: Canonical session for credential preparation.
            attempt_id: Launch attempt when the credential is attempt-bound.
            builtin: Expected flow marker for a session credential.

        Returns:
            Whether the matching rows are locked until the transaction ends.
        """
        query = (
            select(FlowExecution.id)
            .join(Flow, Flow.id == FlowExecution.flow_id)
            .where(
                FlowExecution.id == execution_id,
                Flow.id == flow_id,
                Flow.account_id == account_id,
            )
        )
        if runtime_session_id is not None:
            runtime = models.RuntimeSession
            query = query.join(runtime, runtime.account_id == Flow.account_id).where(
                runtime.id == runtime_session_id,
                runtime.session_source_type == "flow_execution",
                runtime.session_source_id == str(execution_id),
                Flow.builtin_agent.is_(builtin),
            )
            if attempt_id is not None:
                query = query.where(FlowExecution.runtime_attempt_id == attempt_id)
        with db.no_autoflush:
            return db.scalar(query.with_for_update(read=True)) is not None

    def record_runtime_attempt(
        self,
        db: Session,
        *,
        account_id: uuid.UUID | str,
        flow_id: uuid.UUID | str,
        execution_id: Any,
        attempt_id: uuid.UUID,
        launch_name: str | None = None,
    ) -> None:
        """Persist the credential scope and runtime name before launch.

        Raises:
            ValueError: The execution no longer matches the worker's flow and account.
        """
        parent = (
            select(Flow.id)
            .where(Flow.id == flow_id, Flow.account_id == account_id)
            .with_for_update(read=True)
            .scalar_subquery()
        )
        count = (
            db.query(FlowExecution)
            .execution_options(autoflush=False)
            .filter(FlowExecution.id == execution_id, FlowExecution.flow_id == parent)
            .update(
                {
                    FlowExecution.runtime_attempt_id: attempt_id,
                    FlowExecution.runtime_launch_name: launch_name,
                }
            )
        )
        if count != 1:
            raise ValueError("Runtime source unavailable")
        db.commit()

    def claim_terminal_effects(self, db: Session, *, execution_id: Any) -> bool:
        """Reserve terminal notifications before calling external services."""
        count = (
            db.query(FlowExecution)
            .filter(
                FlowExecution.id == execution_id,
                FlowExecution.terminal_effects_claimed_at.is_(None),
            )
            .update(
                {FlowExecution.terminal_effects_claimed_at: datetime.now(timezone.utc)}
            )
        )
        db.commit()
        return bool(count)

    def get_queued_reason(self, db: Session, *, execution_id: Any) -> Optional[str]:
        """Return a queue reason only while the execution still awaits admission."""
        return (
            db.query(FlowExecution.queued_reason)
            .filter(
                FlowExecution.id == execution_id,
                FlowExecution.status == "PENDING",
                FlowExecution.stop_requested_at.is_(None),
            )
            .scalar()
        )

    def claim_execution(
        self,
        db: Session,
        *,
        execution_id: Any,
        worker_id: str,
        stale_after_seconds: int = 120,
        account_cap: Optional[int] = None,
        enforce_account_cap: bool = True,
        allow_same_worker: bool = True,
    ) -> Optional[FlowExecution]:
        """Atomically claim an active execution for a worker.

        Uses ``FOR UPDATE SKIP LOCKED`` so concurrent workers never double-claim.
        An execution is claimable when unclaimed, claimed by this worker, or the
        previous claim heartbeat is older than ``stale_after_seconds``.

        Admission is additionally bounded per account. A fresh PENDING
        execution whose account already has its cap admitted is NOT claimed:
        it stays PENDING with ``queued_reason`` set so the instance-wide
        worker pool cannot be monopolised by one account. The count and the
        claim happen under one transaction-scoped advisory lock keyed on the
        account, so two workers cannot both take the last slot.

        The cap bounds hosted compute only. An execution assigned to one of
        the account's private runners is bounded by that runner's own
        capacity (one job per runner today), so it is neither counted nor
        held back here.

        The cap applies to admission only. An execution that already has an
        agent session, or that this worker already owns, is always claimable:
        refusing it would leave a live container unmonitored, which is worse
        than being one over the cap for one run.

        Args:
            db: Database session.
            execution_id: Flow execution id.
            worker_id: Stable id for the claiming worker (pod name / hostname).
            stale_after_seconds: Seconds after last heartbeat before a claim is
                considered abandoned.
            account_cap: Override the resolved per-account cap (tests, callers
                that already know it).
            enforce_account_cap: Set False to skip the cap entirely.
            allow_same_worker: Allow reentry by the same worker identity. Durable
                triage disables this so duplicate local or broker callbacks
                cannot concurrently orchestrate the same execution.

        Returns:
            The claimed execution row, or ``None`` if another worker holds a
            fresh claim, the execution is not claimable, or the account is at
            its concurrency cap (``queued_reason`` says which).
        """
        from datetime import datetime, timedelta, timezone

        from sqlalchemy import or_, text

        from preloop.services.execution_concurrency import (
            QUEUED_REASON_ACCOUNT_CAP,
            account_running_cap,
        )
        from preloop.services.runner_service import is_runner_assigned_reference

        now = datetime.now(timezone.utc)
        stale_before = now - timedelta(seconds=max(1, stale_after_seconds))

        row = (
            db.query(FlowExecution)
            .filter(
                FlowExecution.id == execution_id,
                self._active_or_unconfirmed_stop(),
                self._recovery_eligible(),
                or_(
                    FlowExecution.orchestrator_worker_id.is_(None),
                    (FlowExecution.orchestrator_worker_id == worker_id)
                    if allow_same_worker
                    else False,
                    FlowExecution.orchestrator_heartbeat_at.is_(None),
                    FlowExecution.orchestrator_heartbeat_at < stale_before,
                ),
            )
            .with_for_update(skip_locked=True)
            .first()
        )
        if row is None:
            return None

        # A runner-assigned execution runs on the account's own compute. Its
        # bound is the runner's free capacity, applied when the job is leased,
        # not the shared hosted cap.
        is_runner_assigned = (
            is_runner_assigned_reference(row.agent_session_reference)
            or row.runner_id is not None
        )
        is_fresh_admission = (
            row.agent_session_reference is None
            and row.status == "PENDING"
            and row.orchestrator_worker_id != worker_id
        )
        if enforce_account_cap and is_fresh_admission and not is_runner_assigned:
            account_id = (
                db.query(models.Flow.account_id)
                .filter(models.Flow.id == row.flow_id)
                .scalar()
            )
        else:
            account_id = None
        if account_id is not None:
            # Serialize admission decisions for this account so two workers
            # cannot both take the last slot. Transaction scoped: every path
            # below commits, which releases it. Taken after the row lock on
            # purpose, so a worker never holds it while waiting for a row.
            # Postgres only; other dialects keep the pre-cap behaviour.
            if db.bind is not None and db.bind.dialect.name == "postgresql":
                db.execute(
                    text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
                    {"key": f"flow_execution_account_cap:{account_id}"},
                )
            if account_cap is None:
                cap = account_running_cap(db.get(models.Account, account_id))
            else:
                cap = max(1, int(account_cap))
            admitted = self.count_admitted_by_account(
                db,
                stale_after_seconds=stale_after_seconds,
                account_id=account_id,
                exclude_execution_id=row.id,
                hosted_only=True,
            ).get(account_id, 0)
            from .agent_slots import make_room

            if admitted >= cap:
                if row.queued_reason != QUEUED_REASON_ACCOUNT_CAP:
                    row.queued_reason = QUEUED_REASON_ACCOUNT_CAP
                    db.add(row)
                    db.flush()
                # A person's question does not wait behind idle conversations.
                make_room(db, row, free=cap - admitted, admitted=False)
                db.commit()
                logger.info(
                    "Not claiming execution %s: account %s already has %s/%s "
                    "admitted executions; it stays PENDING (%s)",
                    row.id,
                    account_id,
                    admitted,
                    cap,
                    QUEUED_REASON_ACCOUNT_CAP,
                )
                return None
            make_room(db, row, free=cap - admitted - 1, admitted=True)

        row.orchestrator_worker_id = worker_id
        row.orchestrator_claimed_at = now
        row.orchestrator_heartbeat_at = now
        row.queued_reason = None
        # Claiming an unfinished run is progress, so the reaper's backoff for it
        # starts again from zero. Without this, a run that queued for an hour
        # and then died on its new owner would wait out a fifteen minute gap
        # before anyone adopted it. A run that is already terminal is only
        # claimed to finish its stop; that claim proves nothing, and resetting
        # here is what let such a row be re-dispatched forever.
        if row.status not in self.TERMINAL_EXECUTION_STATUSES:
            row.redispatch_count = 0
            row.last_redispatch_at = None
        db.add(row)
        db.commit()
        db.refresh(row)
        return row

    def touch_heartbeat(
        self,
        db: Session,
        *,
        execution_id: Any,
        worker_id: str,
    ) -> bool:
        """Refresh the claim heartbeat for the owning worker.

        Returns:
            True if the heartbeat was updated for this worker.
        """
        from datetime import datetime, timezone

        row = (
            db.query(FlowExecution)
            .filter(
                FlowExecution.id == execution_id,
                FlowExecution.orchestrator_worker_id == worker_id,
            )
            .with_for_update()
            .first()
        )
        if row is None:
            return False
        row.orchestrator_heartbeat_at = datetime.now(timezone.utc)
        db.add(row)
        db.commit()
        return True

    def release_claim(
        self,
        db: Session,
        *,
        execution_id: Any,
        worker_id: Optional[str] = None,
    ) -> bool:
        """Clear orchestrator claim fields after terminal status or abort.

        Args:
            db: Database session.
            execution_id: Flow execution id.
            worker_id: When set, only release if this worker still owns the claim.

        Returns:
            True if a claim was cleared.
        """
        query = db.query(FlowExecution).filter(FlowExecution.id == execution_id)
        if worker_id is not None:
            query = query.filter(FlowExecution.orchestrator_worker_id == worker_id)
        row = query.with_for_update().first()
        if row is None:
            return False
        row.orchestrator_worker_id = None
        row.orchestrator_claimed_at = None
        row.orchestrator_heartbeat_at = None
        db.add(row)
        db.commit()
        return True

    def list_stale_or_unclaimed_active(
        self,
        db: Session,
        *,
        stale_after_seconds: int = 120,
        limit: int = 200,
    ) -> List[FlowExecution]:
        """List active executions that need dispatch/resume (unclaimed or stale)."""
        from datetime import datetime, timedelta, timezone

        from sqlalchemy import or_

        now = datetime.now(timezone.utc)
        stale_before = now - timedelta(seconds=max(1, stale_after_seconds))
        return (
            db.query(FlowExecution)
            .options(joinedload(FlowExecution.flow))
            .filter(
                self._active_or_unconfirmed_stop(),
                self._recovery_eligible(),
                or_(
                    FlowExecution.orchestrator_worker_id.is_(None),
                    FlowExecution.orchestrator_heartbeat_at.is_(None),
                    FlowExecution.orchestrator_heartbeat_at < stale_before,
                ),
            )
            .order_by(FlowExecution.start_time.asc())
            .limit(limit)
            .all()
        )

    def list_claimed_by_worker(
        self,
        db: Session,
        *,
        worker_id: str,
        active_only: bool = True,
    ) -> List[FlowExecution]:
        """List executions currently claimed by ``worker_id``."""
        query = db.query(FlowExecution).filter(
            FlowExecution.orchestrator_worker_id == worker_id
        )
        if active_only:
            query = query.filter(
                FlowExecution.status.in_(self.ACTIVE_ORCHESTRATOR_STATUSES)
            )
        return query.order_by(FlowExecution.start_time.asc()).all()

    #: Statuses of runs that wait for a runner and have not started yet.
    WAITING_FOR_RUNNER_STATUSES = ("PENDING", "QUEUED", "INITIALIZING")

    def flows_waiting_for_sign_in(
        self, db: Session, *, account_id: Any, agent_type: str
    ) -> int:
        """Count flows whose queued runs wait for a signed-in agent.

        Args:
            db: Database session.
            account_id: Account of the flows.
            agent_type: The agent the flows run, for example ``codex``.

        Returns:
            Distinct flows with a run that no runner takes for that reason.
        """
        return (
            db.query(func.count(func.distinct(FlowExecution.flow_id)))
            .join(Flow, Flow.id == FlowExecution.flow_id)
            .filter(
                Flow.account_id == account_id,
                Flow.agent_type == agent_type,
                FlowExecution.status.in_(self.WAITING_FOR_RUNNER_STATUSES),
                FlowExecution.routing_reason == "harness_signed_out",
            )
            .scalar()
            or 0
        )

    def count_waiting_by_flow(
        self, db: Session, *, flow_ids: List[Any]
    ) -> Dict[str, int]:
        """Runs of these flows that have not started on a runner yet.

        Args:
            db: Database session.
            flow_ids: Flows to count; an empty list reads nothing.

        Returns:
            Waiting run count by flow id (string), only for flows with some.
        """
        if not flow_ids:
            return {}
        rows: list[Row[Any, int]] = (
            db.query(FlowExecution.flow_id, func.count(FlowExecution.id))
            .filter(
                FlowExecution.flow_id.in_(flow_ids),
                FlowExecution.status.in_(self.WAITING_FOR_RUNNER_STATUSES),
            )
            .group_by(FlowExecution.flow_id)
            .all()
        )
        return {str(flow_id): int(count) for flow_id, count in rows}

    def run_groups(
        self,
        db: Session,
        *,
        run_filter: RunGroupFilter,
        by: str,
        offset: int = 0,
        limit: int = 50,
    ) -> List[RunGroupRow]:
        """One page of run groups, aggregated in SQL.

        Counts, distinct flows, cost and the latest run of every group come
        from one statement: a window picks each group's newest row and a
        GROUP BY folds the rest, so no run is loaded into Python.

        Args:
            db: Database session.
            run_filter: Scope, snapshot and filters.
            by: ``flow``, ``outcome`` or ``cause``.
            offset: Groups to skip (the decoded cursor).
            limit: Groups to return.

        Returns:
            The page of groups in the dimension's display order.
        """
        from preloop.models.crud.api_usage import (
            exclude_replay_usage_condition,
            flow_price_columns,
        )

        receipt = models.ApiUsage
        # The Flows page reads the same receipts with the same price rule. The
        # run's own rollup is written once and misses a price set later, so it
        # only speaks for a run without receipts, as in the run's own row. One
        # index lookup per run, as in ``get_execution_stats_for_flows``.
        spend = (
            select(
                case(
                    (func.count(receipt.id) > 0, flow_price_columns()[0]),
                    else_=func.nullif(FlowExecution.estimated_cost, 0),
                )
            )
            .where(
                receipt.flow_execution_id == FlowExecution.id,
                receipt.action_type == "model_gateway",
                exclude_replay_usage_condition(),
            )
            .correlate(FlowExecution)
            .scalar_subquery()
        )
        key = _run_group_key(by).label("key")
        outcome = run_outcome_expression()
        subject = FlowExecution.trigger_event_details[TRIGGER_SUBJECT_KEY]
        rank = (
            func.row_number()
            .over(
                partition_by=_run_group_key(by),
                order_by=(FlowExecution.start_time.desc(), FlowExecution.id.desc()),
            )
            .label("rank")
        )
        base = (
            select(
                key,
                FlowExecution.id.label("id"),
                FlowExecution.flow_id.label("flow_id"),
                FlowExecution.start_time.label("start_time"),
                spend.label("cost"),
                (outcome == literal("failed")).label("is_failed"),
                Flow.name.label("flow_name"),
                subject["text"].astext.label("subject"),
                subject["url"].astext.label("subject_url"),
                rank,
            )
            .select_from(FlowExecution)
            .join(Flow, Flow.id == FlowExecution.flow_id)
            .where(*run_filter_clauses(run_filter))
            .cte("runs")
        )
        aggregate = (
            select(
                base.c.key,
                func.count().label("runs"),
                func.count().filter(base.c.is_failed).label("failed"),
                func.count(func.distinct(base.c.flow_id)).label("affected_flows"),
                func.coalesce(func.sum(base.c.cost), 0).label("cost"),
                func.count().filter(base.c.cost > 0).label("priced_runs"),
            )
            .group_by(base.c.key)
            .subquery("groups")
        )
        latest = select(base).where(base.c.rank == 1).subquery("latest")
        statement = select(
            aggregate,
            latest.c.id,
            latest.c.flow_id,
            latest.c.flow_name,
            latest.c.subject,
            latest.c.subject_url,
            latest.c.start_time,
        ).join(latest, latest.c.key == aggregate.c.key)
        if by == "outcome":
            order = case(
                *[
                    (aggregate.c.key == value, index)
                    for index, value in enumerate(RUN_OUTCOME_ORDER)
                ],
                else_=len(RUN_OUTCOME_ORDER),
            )
            statement = statement.order_by(order, aggregate.c.key)
        elif by == "cause":
            statement = statement.order_by(
                aggregate.c.failed.desc(),
                latest.c.start_time.desc(),
                aggregate.c.key,
            )
        else:
            statement = statement.order_by(latest.c.start_time.desc(), aggregate.c.key)
        rows = db.execute(statement.offset(max(offset, 0)).limit(limit)).all()
        return [
            RunGroupRow(
                key=str(row.key),
                runs=int(row.runs),
                failed=int(row.failed),
                affected_flows=int(row.affected_flows),
                estimated_cost=float(row.cost or 0),
                priced_runs=int(row.priced_runs),
                latest_id=row.id,
                latest_flow_id=row.flow_id,
                latest_flow_name=row.flow_name,
                latest_subject=row.subject,
                latest_subject_url=row.subject_url,
                latest_start_time=row.start_time,
            )
            for row in rows
        ]

    def run_group_counts(
        self, db: Session, *, run_filter: RunGroupFilter
    ) -> Dict[str, int]:
        """Matched runs and the number of groups per dimension, in one query.

        Args:
            db: Database session.
            run_filter: Scope, snapshot and filters.

        Returns:
            ``matched``, ``flow``, ``outcome`` and ``cause``.
        """
        row = db.execute(
            select(
                func.count().label("matched"),
                func.count(func.distinct(FlowExecution.flow_id)).label("flow"),
                func.count(func.distinct(run_outcome_expression())).label("outcome"),
                func.count(func.distinct(run_cause_expression())).label("cause"),
            )
            .select_from(FlowExecution)
            .join(Flow, Flow.id == FlowExecution.flow_id)
            .where(*run_filter_clauses(run_filter))
        ).one()
        return {
            "matched": int(row.matched),
            "flow": int(row.flow),
            "outcome": int(row.outcome),
            "cause": int(row.cause),
        }

    def _group_member_query(
        self, db: Session, *, run_filter: RunGroupFilter, by: str, key: str
    ) -> Any:
        """Runs of one group under the shared filter, joined to their flow."""
        return (
            db.query(FlowExecution)
            .join(Flow, Flow.id == FlowExecution.flow_id)
            .filter(*run_filter_clauses(run_filter))
            .filter(_run_group_key(by) == key)
        )

    def run_group_members(
        self,
        db: Session,
        *,
        run_filter: RunGroupFilter,
        by: str,
        key: str,
        after: Optional[Tuple[datetime, uuid.UUID]] = None,
        limit: int = 50,
        sort: str = "-started",
        offset: int = 0,
    ) -> List[FlowExecution]:
        """One page of a group's runs. Default to the newest-first keyset.

        Args:
            db: Database session.
            run_filter: Scope, snapshot and filters.
            by: Grouping dimension.
            key: Group key.
            after: ``(start_time, id)`` of the last row of the previous page.
            limit: Rows to return.
            sort: Optional signed member column.
            offset: Position in an explicitly sorted group.

        Returns:
            Executions with ``trigger_subject``/``trigger_subject_url``
            projected and the flow name loaded.
        """
        subject = FlowExecution.trigger_event_details[TRIGGER_SUBJECT_KEY]
        query = self._group_member_query(
            db, run_filter=run_filter, by=by, key=key
        ).options(
            load_only(
                *(
                    getattr(FlowExecution, name)
                    for name in (
                        "id",
                        "flow_id",
                        "status",
                        "failure_category",
                        "start_time",
                        "end_time",
                        "estimated_cost",
                        "runner_id",
                        "agent_session_reference",
                        "ai_model_id",
                        "agent_type",
                        "recorded_model_identifier",
                        "tool_calls_count",
                        "total_tokens",
                        "queued_reason",
                        "routing_reason",
                        "parked_at",
                        "park_expires_at",
                        "error_message",
                    )
                )
            ),
            contains_eager(FlowExecution.flow).load_only(
                *(
                    getattr(Flow, name)
                    for name in (
                        "id",
                        "name",
                        "account_id",
                        "retired_at",
                        "is_enabled",
                        "publication_mode",
                    )
                )
            ),
            with_expression(FlowExecution.trigger_subject, subject["text"].astext),
            with_expression(FlowExecution.trigger_subject_url, subject["url"].astext),
            with_expression(FlowExecution.trigger_subject_ci, subject["ci"].astext),
            with_expression(
                FlowExecution.trigger_subject_ci_url, subject["ci_url"].astext
            ),
            with_expression(
                FlowExecution.resume_of,
                FlowExecution.trigger_event_details["_resume"]["resume_root"].astext,
            ),
            with_expression(
                FlowExecution.continuation_status, finished_continuation_status()
            ),
            *self.retry_projection(),
            self._park_resume_projection(),
            *self._precheck_projection(),
        )
        if sort == "-started":
            if after is not None:
                from sqlalchemy import tuple_

                query = query.filter(
                    tuple_(FlowExecution.start_time, FlowExecution.id)
                    < tuple_(literal(after[0]), literal(after[1]))
                )
            return list(
                query.order_by(
                    FlowExecution.start_time.desc(), FlowExecution.id.desc()
                ).limit(limit)
            )
        order = _run_member_order(db, sort, run_filter, subject["text"].astext)
        return list(query.order_by(*order).offset(offset).limit(limit))

    def count_run_group_members(
        self, db: Session, *, run_filter: RunGroupFilter, by: str, key: str
    ) -> int:
        """How many runs one group holds under the shared filter."""
        return int(
            self._group_member_query(db, run_filter=run_filter, by=by, key=key)
            .with_entities(func.count(FlowExecution.id))
            .scalar()
            or 0
        )

    def run_group_member_ids(
        self,
        db: Session,
        *,
        run_filter: RunGroupFilter,
        by: Optional[str],
        key: Optional[str],
        limit: int,
    ) -> List[uuid.UUID]:
        """Ids of every run a scoped selection names, newest first, capped.

        Args:
            db: Database session.
            run_filter: Scope, snapshot and filters.
            by: Grouping dimension, or None for the whole filter.
            key: Group key, or None for the whole filter.
            limit: Most ids to return.

        Returns:
            Run ids.
        """
        query = (
            db.query(FlowExecution.id)
            .join(Flow, Flow.id == FlowExecution.flow_id)
            .filter(*run_filter_clauses(run_filter))
        )
        if by is not None and key is not None:
            query = query.filter(_run_group_key(by) == key)
        rows = (
            query.order_by(FlowExecution.start_time.desc(), FlowExecution.id.desc())
            .limit(limit)
            .all()
        )
        return [row[0] for row in rows]

    def selection_targets(
        self, db: Session, *, account_id: Any, ids: List[Any], owner_user_id: Any
    ) -> List[Any]:
        """Runs among ``ids`` that the caller may see, with their flow name.

        Args:
            db: Database session.
            account_id: Caller's account; runs of other accounts are dropped.
            ids: Requested run ids.
            owner_user_id: Member scope, or None.

        Returns:
            Rows of ``(id, status, flow_id, flow_name, subject)``.
        """
        if not ids:
            return []
        subject = FlowExecution.trigger_event_details[TRIGGER_SUBJECT_KEY]
        query = (
            db.query(
                FlowExecution.id,
                FlowExecution.status,
                FlowExecution.flow_id,
                Flow.name,
                subject["text"].astext,
            )
            .join(Flow, Flow.id == FlowExecution.flow_id)
            .filter(
                Flow.account_id == account_id,
                Flow.builtin_agent.is_(False),
                FlowExecution.id.in_(ids),
            )
        )
        if owner_user_id is not None:
            query = query.filter(Flow.created_by_user_id == owner_user_id)
        return list(query.all())

    def flow_run_summary(
        self, db: Session, *, flow_ids: List[Any], since: datetime | None = None
    ) -> Dict[str, Dict[str, Any]]:
        """Total runs and the newest run of each flow, in one statement.

        Args:
            db: Database session.
            flow_ids: Flows to summarise.
            since: Count non-skipped runs in this window. Keep the latest run overall.

        Returns:
            ``{flow_id: {"total_runs", "id", "status", "start_time"}}``;
            flows that never ran are absent.
        """
        if not flow_ids:
            return {}
        count = (
            func.count().filter(
                FlowExecution.start_time >= since, FlowExecution.status != "SKIPPED"
            )
            if since is not None
            else func.count()
        )
        ranked = (
            select(
                FlowExecution.flow_id,
                FlowExecution.id,
                FlowExecution.status,
                FlowExecution.start_time,
                count.over(partition_by=FlowExecution.flow_id).label("total"),
                func.row_number()
                .over(
                    partition_by=FlowExecution.flow_id,
                    order_by=(
                        FlowExecution.start_time.desc(),
                        FlowExecution.id.desc(),
                    ),
                )
                .label("rank"),
            )
            .where(FlowExecution.flow_id.in_(flow_ids))
            .subquery()
        )
        rows = db.execute(select(ranked).where(ranked.c.rank == 1)).all()
        return {
            str(row.flow_id): {
                "total_runs": int(row.total),
                "id": row.id,
                "status": row.status,
                "start_time": row.start_time,
            }
            for row in rows
        }
