"""Bounded scalar projections for flow assessment and verified evidence."""

from datetime import datetime
from typing import Any
from uuid import UUID
from urllib.parse import urlsplit

from sqlalchemy import Select, and_, case, func, or_, select, tuple_
from sqlalchemy.orm import Session

from preloop.models import models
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
        .where(flow.account_id == account_id, flow.id == flow_id)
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
    run = models.FlowExecution
    duration = func.extract("epoch", run.end_time - run.start_time)
    # Only explicit outcome markers count as known no-op observations.
    noop = case(
        (run.result["early_stop"].astext == "true", 1.0),
        (run.result["early_stop"].astext == "false", 0.0),
    )
    finished = run.end_time.is_not(None)
    query = _scoped(
        select(
            func.count().label("runs"),
            func.avg(case((run.status == "SUCCEEDED", 1.0), else_=0.0))
            .filter(finished)
            .label("success_rate"),
            func.avg(noop).filter(finished).label("no_op_rate"),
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
    values = dict(db.execute(query).one()._mapping)
    values["runs_per_day"] = values["runs"] * 86400 / (end - start).total_seconds()
    return {
        key: float(value)
        if value is not None and key not in {"tokens", "runs"}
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
    """Page by start and ID, projecting only bounded, non-secret run fields."""
    run = models.FlowExecution
    query = _scoped(
        select(
            run.id.label("execution_id"),
            run.status,
            run.start_time,
            func.extract("epoch", run.end_time - run.start_time).label(
                "duration_seconds"
            ),
            run.total_tokens.label("tokens"),
            run.estimated_cost,
            run.tool_calls_count,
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


def delivery_state(
    db: Session, *, account_id: UUID, execution_id: UUID, destination: dict[str, Any]
) -> str | None:
    """Match the confirmed destination against this execution's recorded forge URL."""
    pr = models.IssueCostPullRequest
    binding = models.IssueCostExecution
    row = db.execute(
        select(binding.pr_key, pr.state, pr.merged_at)
        .join(
            pr, and_(pr.account_id == binding.account_id, pr.pr_key == binding.pr_key)
        )
        .where(binding.account_id == account_id, binding.execution_id == execution_id)
    ).one_or_none()
    if row is None:
        return None
    paths = {
        "github": "pull",
        "gitlab": "-/merge_requests",
        "bitbucket": "pull-requests",
    }
    segment = paths.get(destination.get("provider", ""))
    if not segment:
        return None
    expected = f"/{destination['repository']}/{segment}/{destination['pull_request']}"
    if urlsplit(row.pr_key).path.rstrip("/").lower() != expected.lower():
        return None
    return "merged" if row.merged_at else row.state
