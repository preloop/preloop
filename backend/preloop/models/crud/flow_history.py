"""Bounded scalar projections for flow assessment and verified evidence."""

from datetime import datetime
from typing import Any, NamedTuple
from urllib.parse import urlsplit
from uuid import UUID

from sqlalchemy import (
    Integer,
    Select,
    and_,
    case,
    cast,
    func,
    literal,
    or_,
    select,
    tuple_,
    union_all,
)
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud.flow_visibility import ordinary_flow
from preloop.models.crud import execution_outcome


def _scoped(
    query: Select, account_id: UUID, flow_id: UUID, project_id: UUID | None
) -> Select:
    """Bind all statistics and evidence to the same account and flow."""
    run = models.FlowExecution
    flow = models.Flow
    query = (
        query.select_from(run)
        .join(flow, flow.id == run.flow_id)
        .where(ordinary_flow(), flow.account_id == account_id, flow.id == flow_id)
    )
    if project_id:
        project = execution_outcome.recorded_project()
        query = query.where(
            or_(
                project == str(project_id),
                and_(
                    project.is_(None),
                    run.flow_revision == flow.config_revision,
                    flow.trigger_project_ids == [str(project_id)],
                ),
            )
        )
    return query


def aggregates(
    db: Session,
    *,
    account_id: UUID,
    flow_id: UUID,
    project_id: UUID | None,
    start: datetime,
    end: datetime,
) -> dict[str, Any]:
    """Compute statistics over [start, end), independent of page size."""
    window = AggregateWindow(flow_id, project_id, start, end)
    return window_aggregates(db, account_id=account_id, windows=[window])[0]


class AggregateWindow(NamedTuple):
    """One authorized target and the half-open interval to compare."""

    flow_id: UUID
    project_id: UUID | None
    start: datetime
    end: datetime


def _early_stop(result: Any) -> Any:
    """Read an explicit boolean result marker, preserving unknown values."""
    field = result["early_stop"]
    return case((func.jsonb_typeof(field) == "boolean", field.astext == "true"))


def _array_count(field: Any) -> Any:
    """Count recorded entries without projecting the contents of the array."""
    return case((func.jsonb_typeof(field) == "array", func.jsonb_array_length(field)))


def _reported_count(field: Any) -> Any:
    """Read a bounded nonnegative count or count entries in a result list."""
    return func.coalesce(
        _array_count(field),
        case(
            (
                and_(
                    func.jsonb_typeof(field) == "number",
                    field.astext.op("~")(r"^[0-9]{1,9}([.]0+)?$"),
                ),
                cast(func.split_part(field.astext, ".", 1), Integer),
            )
        ),
    )


def _window_query(account_id: UUID, window: AggregateWindow, index: int) -> Select:
    """Compile the same projection for single reads and batched follow-ups."""
    from preloop.services.flow_failure_category import FAILURE_STATUSES

    flow_id, project_id, start, end = window
    run = models.FlowExecution
    duration = func.extract("epoch", run.end_time - run.start_time)
    early_stop = _early_stop(run.result)
    noop = case((early_stop.is_(True), 1.0), (early_stop.is_(False), 0.0))
    finished = run.end_time.is_not(None)
    succeeded = run.status == "SUCCEEDED"
    failed = run.status.in_(sorted(FAILURE_STATUSES))
    completed = and_(finished, or_(succeeded, failed))
    query = _scoped(
        select(
            literal(index).label("window_index"),
            func.count().label("runs"),
            func.avg(case((succeeded, 1.0), else_=0.0))
            .filter(finished)
            .label("success_rate"),
            func.count().filter(completed).label("completed_runs"),
            func.count().filter(and_(finished, failed)).label("failed_runs"),
            func.avg(case((failed, 1.0), else_=0.0))
            .filter(completed)
            .label("failure_rate"),
            func.avg(noop).filter(finished).label("no_op_rate"),
            func.count(noop)
            .filter(and_(finished, succeeded))
            .label("successful_no_op_observations"),
            func.avg(noop)
            .filter(and_(finished, succeeded))
            .label("successful_no_op_rate"),
            func.percentile_cont(0.5)
            .within_group(duration)
            .label("p50_duration_seconds"),
            func.percentile_cont(0.9)
            .within_group(duration)
            .label("p90_duration_seconds"),
            func.sum(run.total_tokens).label("tokens"),
            func.sum(run.estimated_cost).label("cost_usd"),
        ),
        account_id,
        flow_id,
        project_id,
    ).where(run.start_time >= start, run.start_time < end)
    return query


def window_aggregates(
    db: Session, *, account_id: UUID, windows: list[AggregateWindow]
) -> list[dict[str, Any]]:
    """Read each distinct evaluation window in one bounded database round trip."""
    if not windows:
        return []
    query = union_all(
        *(_window_query(account_id, window, i) for i, window in enumerate(windows))
    ).order_by("window_index")
    return [
        _window_values(dict(row), windows[row["window_index"]])
        for row in db.execute(query).mappings()
    ]


def breakdown(
    db: Session,
    *,
    account_id: UUID,
    flow_id: UUID,
    project_id: UUID | None,
    start: datetime,
    end: datetime,
) -> dict[str, Any]:
    """Count the window's runs by status and failed runs by failure category.

    Bounded by the number of distinct statuses and categories, not by the
    number of runs, so a review can screen a busy flow without reading run
    bodies.

    Args:
        db: Database session.
        account_id: Account that owns the flow.
        flow_id: Flow to count.
        project_id: Project filter, as for :func:`aggregates`.
        start: Inclusive window start.
        end: Exclusive window end.

    Returns:
        ``by_status`` maps each status to its run count.
        ``failure_categories`` maps each category of a failed run to its
        count; ``uncategorized`` counts failures without a category.
        ``successful_runs`` counts finished successful runs and
        ``successful_runs_with_recorded_action`` those whose result reports at
        least one action, issue or pull request. Logged commands and tool
        calls do not count.
    """
    from preloop.services.flow_failure_category import FAILURE_STATUSES

    run = models.FlowExecution
    query = _scoped(
        select(run.status, run.failure_category, func.count().label("runs")),
        account_id,
        flow_id,
        project_id,
    ).where(run.start_time >= start, run.start_time < end)
    query = query.group_by(run.status, run.failure_category)
    by_status: dict[str, int] = {}
    categories: dict[str, int] = {}
    for status, category, count in db.execute(query).all():
        by_status[status] = by_status.get(status, 0) + count
        if status in FAILURE_STATUSES:
            key = category or "uncategorized"
            categories[key] = categories.get(key, 0) + count
    # Reported deliverables only: actions_taken_summary logs every command
    # and tool call, which alone does not show that the deliverable happened.
    acted = or_(
        func.coalesce(_reported_count(run.result["actions_taken"]), 0) > 0,
        func.coalesce(
            _reported_count(run.result["issues_created"]),
            _reported_count(run.result["issues_filed"]),
            0,
        )
        > 0,
        func.coalesce(_reported_count(run.result["pull_requests_created"]), 0) > 0,
    )
    succeeded = and_(run.status == "SUCCEEDED", run.end_time.is_not(None))
    output = _scoped(
        select(
            func.count().filter(succeeded),
            func.count().filter(and_(succeeded, acted)),
        ),
        account_id,
        flow_id,
        project_id,
    ).where(run.start_time >= start, run.start_time < end)
    successful, with_action = db.execute(output).one()
    return {
        "by_status": dict(sorted(by_status.items())),
        "successful_runs": successful,
        "successful_runs_with_recorded_action": with_action,
        "failure_categories": dict(
            sorted(categories.items(), key=lambda item: (-item[1], item[0]))
        ),
    }


def _window_values(values: dict[str, Any], window: AggregateWindow) -> dict[str, Any]:
    """Normalize SQL numeric types and compute the rate over the full interval."""
    values.pop("window_index")
    start, end = window.start, window.end
    values["runs_per_day"] = values["runs"] * 86400 / (end - start).total_seconds()
    return {
        key: float(value)
        if value is not None
        and key
        not in {
            "tokens",
            "runs",
            "completed_runs",
            "failed_runs",
            "successful_no_op_observations",
        }
        else value
        for key, value in values.items()
    }


def rows(
    db: Session,
    *,
    account_id: UUID,
    flow_id: UUID,
    project_id: UUID | None,
    start: datetime | None = None,
    end: datetime | None = None,
    before: tuple[datetime, UUID] | None = None,
    ids: list[UUID] | None = None,
    limit: int = 20,
    exclude: UUID | None = None,
) -> list[dict[str, Any]]:
    """Page by start and ID, projecting only bounded, non-secret run fields.

    ``model_requests`` is the number of model gateway requests the run made
    (one per model turn, the same count ``max_turns`` is enforced on).
    """
    from preloop.models.crud.api_usage import exclude_customer_overhead_condition

    run = models.FlowExecution
    usage = models.ApiUsage
    model_requests = (
        select(func.count(usage.id))
        .where(
            usage.flow_execution_id == run.id,
            usage.action_type == "model_gateway",
            exclude_customer_overhead_condition(),
        )
        .correlate(run)
        .scalar_subquery()
        .label("model_requests")
    )
    query = _scoped(
        select(
            run.id.label("execution_id"),
            run.status,
            run.failure_category,
            run.start_time,
            func.extract("epoch", run.end_time - run.start_time).label(
                "duration_seconds"
            ),
            run.total_tokens.label("tokens"),
            run.estimated_cost,
            run.tool_calls_count,
            model_requests,
            _early_stop(run.result).label("early_stop"),
            _array_count(run.actions_taken_summary).label("recorded_actions"),
            _reported_count(run.result["actions_taken"]).label("actions_taken"),
            func.coalesce(
                _reported_count(run.result["issues_created"]),
                _reported_count(run.result["issues_filed"]),
            ).label("issues_created"),
            _reported_count(run.result["pull_requests_created"]).label(
                "pull_requests_created"
            ),
            case(
                (
                    and_(
                        func.jsonb_typeof(run.result["summary"]) == "string",
                        func.length(run.result["summary"].astext) <= 4096,
                    ),
                    run.result["summary"].astext,
                )
            ).label("summary"),
        ),
        account_id,
        flow_id,
        project_id,
    )
    if ids is not None:
        query = query.where(run.id.in_(ids))
    if start is not None and end is not None:
        query = query.where(run.start_time >= start, run.start_time < end)
    if before:
        query = query.where(tuple_(run.start_time, run.id) < before)
    if exclude:
        query = query.where(run.id != exclude)
    return [
        dict(row._mapping)
        for row in db.execute(
            query.order_by(run.start_time.desc(), run.id.desc()).limit(limit)
        )
    ]


def delivery_states(
    db: Session, *, account_id: UUID, destinations: dict[UUID, dict[str, Any]]
) -> dict[UUID, str]:
    """Match the confirmed destination against this execution's recorded forge URL."""
    if not destinations:
        return {}
    pr = models.IssueCostPullRequest
    binding = models.IssueCostExecution
    rows = db.execute(
        select(binding.execution_id, binding.pr_key, pr.state, pr.merged_at)
        .join(
            pr, and_(pr.account_id == binding.account_id, pr.pr_key == binding.pr_key)
        )
        .where(binding.account_id == account_id, binding.execution_id.in_(destinations))
    ).all()
    paths = {
        "github": "pull",
        "gitlab": "-/merge_requests",
        "bitbucket": "pull-requests",
    }
    states = {}
    for row in rows:
        destination = destinations[row.execution_id]
        segment = paths.get(destination.get("provider", ""))
        if not segment:
            continue
        expected = (
            f"/{destination['repository']}/{segment}/{destination['pull_request']}"
        )
        if urlsplit(row.pr_key).path.rstrip("/").lower() == expected.lower() and (
            row.merged_at or row.state
        ):
            states[row.execution_id] = "merged" if row.merged_at else row.state
    return states
