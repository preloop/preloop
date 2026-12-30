"""Reviewer event reservations and the coverage reads of hosted review setup."""

from collections.abc import Iterable
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import Date, String, cast, func, or_
from sqlalchemy.orm import Query, Session, load_only

from preloop.models import models


def repository_candidates(
    db: Session, account_id: UUID, tracker_id: UUID, identifier: str, path: str
) -> list[UUID]:
    """Find up to two matches so callers can reject ambiguous repositories.

    Args:
        db: Request session.
        account_id: Authorized account.
        tracker_id: Flow's tracker.
        identifier: Immutable provider ID, when recorded.
        path: Full repository path, used only without an ID.

    Returns:
        Candidate project IDs before visibility and flow scope checks.
    """
    project, org, tracker = models.Project, models.Organization, models.Tracker
    rows = (
        db.query(project.id)
        .join(org, org.id == project.organization_id)
        .join(tracker, tracker.id == org.tracker_id)
        .filter(
            tracker.account_id == account_id,
            tracker.id == tracker_id,
            project.identifier == identifier
            if identifier
            else func.lower(project.slug) == path.lower(),
        )
        .limit(2)
        .all()
    )
    return [row.id for row in rows]


def for_projects(
    db: Session, account_id: UUID, tracker_id: UUID, project_ids: Iterable[UUID]
) -> list[models.ReviewScope]:
    """Return every reservation on the given repositories of one tracker.

    Args:
        db: Database session.
        account_id: Caller's account.
        tracker_id: Tracker the repositories belong to.
        project_ids: Repositories to read.

    Returns:
        Reservations, any order.
    """
    ids = list(project_ids)
    if not ids:
        return []
    return (
        db.query(models.ReviewScope)
        .filter(
            models.ReviewScope.account_id == account_id,
            models.ReviewScope.tracker_id == tracker_id,
            models.ReviewScope.project_id.in_(ids),
        )
        .all()
    )


def by_request(
    db: Session, account_id: UUID, request_id: UUID
) -> list[models.ReviewScope]:
    """Return the reservations a previous enable with this id wrote.

    Args:
        db: Database session.
        account_id: Caller's account.
        request_id: Client request id of one repository's enable.

    Returns:
        Reservations of that request, empty when it never committed.
    """
    return (
        db.query(models.ReviewScope)
        .filter_by(account_id=account_id, request_id=request_id)
        .all()
    )


def reserve(
    db: Session,
    *,
    account_id: UUID,
    tracker_id: UUID,
    project_id: UUID,
    events: Iterable[str],
    flow_id: UUID,
    request_id: UUID,
    user_id: UUID | None,
) -> None:
    """Add the reservations in the caller's transaction without committing.

    The unique key raises ``IntegrityError`` on flush when another reviewer
    already holds one of the events, so the caller rolls the reviewer back too.

    Args:
        db: Database session holding the open transaction.
        account_id: Caller's account.
        tracker_id: Tracker of the repository.
        project_id: Repository.
        events: Normalized event types the new reviewer handles.
        flow_id: The new reviewer.
        request_id: Client request id of this repository's enable.
        user_id: Administrator enabling it.
    """
    for event in events:
        db.add(
            models.ReviewScope(
                account_id=account_id,
                tracker_id=tracker_id,
                project_id=project_id,
                event=event,
                flow_id=flow_id,
                request_id=request_id,
                created_by=user_id,
            )
        )
    db.flush()


def overlapping_flows(
    db: Session,
    *,
    account_id: UUID,
    tracker_id: UUID,
    organization_id: str | None,
    project_id: UUID,
    events: Iterable[str],
) -> list[models.Flow]:
    """Find existing flows, reserved or legacy, that react to the same events.

    A flow overlaps when it listens on this tracker, its organization filter
    is empty or matches, its repository filter is empty or includes this
    repository, and it shares at least one event. Presets are ignored.

    Args:
        db: Database session.
        account_id: Caller's account.
        tracker_id: Tracker of the repository.
        organization_id: Organization of the repository.
        project_id: Repository.
        events: Normalized event types.

    Returns:
        Overlapping flows, enabled first.
    """
    wanted = list(events)
    flow = models.Flow
    query = db.query(flow).filter(
        flow.account_id == account_id,
        flow.is_preset.is_(False),
        flow.trigger_event_source == str(tracker_id),
        flow.trigger_event_types.overlap(wanted),
        or_(
            flow.trigger_project_ids.is_(None),
            func.cardinality(flow.trigger_project_ids) == 0,
            flow.trigger_project_ids.any(str(project_id)),
        ),
    )
    if organization_id:
        query = query.filter(
            or_(
                flow.trigger_organization_id.is_(None),
                flow.trigger_organization_id == "",
                flow.trigger_organization_id == organization_id,
            )
        )
    return query.order_by(flow.is_enabled.desc(), flow.created_at).all()


def flows_from_preset(
    db: Session, *, account_id: UUID, preset_id: UUID
) -> list[models.Flow]:
    """Return the account's flows created from one preset.

    Args:
        db: Database session.
        account_id: Caller's account.
        preset_id: Source preset.

    Returns:
        Flows for visibility filtering.
    """
    flow = models.Flow
    fields: tuple[Any, ...] = (flow.id, flow.account_id, flow.created_by_user_id)
    rows = (
        db.query(flow)
        .options(load_only(*fields))
        .filter(
            flow.account_id == account_id,
            flow.source_preset_id == preset_id,
            flow.is_preset.is_(False),
        )
        .all()
    )
    return rows


def published_candidates(
    db: Session,
    *,
    account_id: UUID,
    flow_id: UUID,
    provider: str,
    execution_id: UUID | None = None,
) -> Iterable[Any]:
    """Stream publication evidence bound by the worker to this precise run."""
    receipt, run = models.ReviewPublicationReceipt, models.FlowExecution
    publication: Any = run.result["review_publication"]
    query: Query[Any] = (
        db.query(receipt, run.trigger_event_details)
        .join(run, run.id == receipt.execution_id)
        .filter(
            receipt.account_id == account_id,
            run.flow_id == flow_id,
            run.status != "SKIPPED",
            publication["status"].as_string() == "published",
            publication["receipt_id"].as_string() == cast(receipt.id, String),
            func.lower(receipt.provider) == provider.lower(),
            func.length(func.trim(receipt.provider_review_id)) > 0,
        )
    )
    if execution_id is not None:
        query = query.filter(run.id == execution_id)
    return query.order_by(receipt.created_at, receipt.id).yield_per(50)


def _case_costs(
    db: Session, *, account_id: UUID, flow_id: UUID, since: datetime, until: datetime
) -> Any:
    """One row per non-skipped execution in range with its metered amounts.

    Args:
        db: Request session.
        account_id: Authorized account.
        flow_id: Visible flow.
        since: Earliest case start in the range.
        until: Latest case start in the range.

    Returns:
        Subquery with ``start_time``, ``cost``, ``requests`` and ``unpriced``.
    """
    from sqlalchemy import and_

    from preloop.models.crud.api_usage import exclude_replay_usage_condition

    execution, usage = models.FlowExecution, models.ApiUsage
    priced = (
        (func.upper(func.coalesce(usage.currency, "USD")) == "USD")
        & usage.estimated_cost.isnot(None)
        & (usage.cost_source.is_(None) | (usage.cost_source != "unpriced"))
    )
    return (
        db.query(
            execution.id,
            execution.start_time,
            func.sum(usage.estimated_cost).filter(priced).label("cost"),
            func.count(usage.id).label("requests"),
            func.count(usage.id).filter(~priced).label("unpriced"),
        )
        .join(models.Flow, models.Flow.id == execution.flow_id)
        .outerjoin(
            usage,
            and_(
                usage.flow_execution_id == execution.id,
                usage.account_id == account_id,
                or_(usage.flow_id.is_(None), usage.flow_id == flow_id),
                usage.action_type.in_(["model_request", "model_gateway"]),
                exclude_replay_usage_condition(),
            ),
        )
        .filter(
            models.Flow.account_id == account_id,
            execution.flow_id == flow_id,
            execution.status != "SKIPPED",
            execution.start_time.between(since, until),
        )
        .group_by(execution.id)
        .subquery()
    )


def attempt_cost(
    db: Session, *, account_id: UUID, flow_id: UUID, since: datetime, until: datetime
) -> dict[str, Any]:
    """Aggregate metered amounts and coverage once per non-skipped execution.

    Args:
        db: Request session.
        account_id: Authorized account.
        flow_id: Visible flow.
        since: Earliest case start in the range.
        until: Latest case start in the range.

    Returns:
        USD subtotal or None, request counts and mutually exclusive counts of
        fully priced cases, cases missing prices and cases without metering.
    """
    cases = _case_costs(
        db, account_id=account_id, flow_id=flow_id, since=since, until=until
    )
    attempts, cost, gaps, unpriced, unmetered, priced_calls = (
        db.query(
            func.count(),
            func.sum(cases.c.cost),
            func.sum(cases.c.unpriced),
            func.count().filter(cases.c.unpriced > 0),
            func.count().filter(cases.c.requests == 0),
            func.sum(cases.c.requests - cases.c.unpriced),
        )
        .select_from(cases)
        .one()
    )
    return {
        "attempts": attempts,
        "cost": float(cost) if cost is not None else None,
        "unpriced_requests": int(gaps or 0),
        "priced_requests": int(priced_calls or 0),
        "unpriced_cases": unpriced,
        "unmetered_cases": unmetered,
        "priced_cases": attempts - unpriced - unmetered,
    }


def daily_attempt_cost(
    db: Session,
    *,
    account_id: UUID,
    flow_id: UUID,
    since: datetime,
    until: datetime,
    timezone: str,
) -> list[dict[str, Any]]:
    """The same totals as ``attempt_cost``, one row per local calendar day.

    Case starts are stored as naive UTC and grouped by their date in
    ``timezone``. Days without a case are absent: the caller says so rather
    than reading them as zero cost.

    Args:
        db: Request session.
        account_id: Authorized account.
        flow_id: Visible flow.
        since: Earliest case start in the range.
        until: Latest case start in the range.
        timezone: A validated IANA zone name.

    Returns:
        Rows of ``day`` (ISO date), ``attempts``, ``cost`` (priced USD subtotal
        or None), ``unpriced_cases`` and ``unmetered_cases``, oldest first.
    """
    cases = _case_costs(
        db, account_id=account_id, flow_id=flow_id, since=since, until=until
    )
    local = func.timezone(timezone, func.timezone("UTC", cases.c.start_time))
    day = cast(local, Date).label("day")
    rows = (
        db.query(
            day,
            func.count(),
            func.sum(cases.c.cost),
            func.count().filter(cases.c.unpriced > 0),
            func.count().filter(cases.c.requests == 0),
        )
        .select_from(cases)
        .group_by(day)
        .order_by(day)
        .all()
    )
    return [
        {
            "day": when.isoformat(),
            "attempts": attempts,
            "cost": float(cost) if cost is not None else None,
            "unpriced_cases": unpriced,
            "unmetered_cases": unmetered,
        }
        for when, attempts, cost, unpriced, unmetered in rows
    ]


def cost_publications(
    db: Session,
    *,
    account_id: UUID,
    flow_id: UUID,
    tracker_id: UUID | None,
    provider: str | None,
    since: datetime,
    until: datetime,
    limit: int | None = None,
) -> Iterable[Any]:
    """Stream publication candidates and their tracker projects in one query.

    A tracker event names its tracker and project, and both must match. A run
    started from CI or the API names neither, so its row has no project and
    the caller compares the receipt with the recorded pull request alone.

    Args:
        db: Request session.
        account_id: Authorized account.
        flow_id: Visible flow.
        tracker_id: Account-scoped event source, or None for a flow without one.
        provider: Expected receipt provider, or None for any.
        since: Earliest case start and publication in the range.
        until: Latest case start and publication in the range.
        limit: Optional candidate bound for legacy readers.

    Returns:
        Matching receipt, trigger event and project (or None), oldest first.
    """
    from sqlalchemy import and_
    from sqlalchemy.orm import Load, contains_eager

    run, receipt = models.FlowExecution, models.ReviewPublicationReceipt
    project, org = models.Project, models.Organization
    event: Any = run.trigger_event_details
    publication: Any = run.result["review_publication"]
    query: Query[Any] = (
        db.query(receipt, event, project)
        .join(run, run.id == receipt.execution_id)
        .join(models.Flow, models.Flow.id == run.flow_id)
        .outerjoin(project, cast(project.id, String) == event["project_id"].as_string())
        .outerjoin(org, org.id == project.organization_id)
        .options(
            contains_eager(project.organization).load_only(org.name),
            Load(project).load_only(project.slug, project.meta_data, project.name),
        )
        .filter(
            models.Flow.account_id == account_id,
            run.flow_id == flow_id,
            run.status != "SKIPPED",
            run.start_time.between(since, until),
            or_(
                and_(
                    org.tracker_id == tracker_id,
                    event["tracker_id"].as_string() == str(tracker_id),
                ),
                and_(
                    event["tracker_id"].as_string().is_(None),
                    event["project_id"].as_string().is_(None),
                ),
            ),
            receipt.account_id == account_id,
            receipt.created_at.between(since, until),
            publication["status"].as_string() == "published",
            publication["receipt_id"].as_string() == cast(receipt.id, String),
            func.lower(receipt.provider) == provider if provider else True,
            func.length(func.trim(receipt.provider_review_id)) > 0,
        )
        .order_by(receipt.created_at, receipt.id)
        .limit(limit)
    )
    return query.yield_per(50)


def hook(
    db: Session, tracker_id: UUID, project_id: UUID
) -> models.TrackerHookReceipt | None:
    """Get registration and last authenticated event for a scoped repository."""
    return (
        db.query(models.TrackerHookReceipt)
        .filter_by(tracker_id=tracker_id, project_id=project_id)
        .one_or_none()
    )


def comparable_usage(
    db: Session,
    account_id: UUID,
    flow_ids: list[UUID],
    *,
    attempt_ids: list[UUID] | None = None,
) -> list[Any]:
    """Group metered requests of the last hundred completed review attempts."""
    from preloop.models.crud.api_usage import exclude_replay_usage_condition

    run, usage = models.FlowExecution, models.ApiUsage
    query: Query[Any] = db.query(run.id, run.status, run.flow_id).filter(
        run.flow_id.in_(flow_ids),
        run.status.in_(["SUCCEEDED", "FAILED", "COMPLETED"]),
    )
    if attempt_ids is not None:
        query = query.filter(run.id.in_(attempt_ids))
    attempts = query.order_by(run.start_time.desc(), run.id).limit(100).subquery()
    return (
        db.query(
            attempts.c.id,
            attempts.c.status,
            # Keep mixed and unidentified requests in the group. Filtering by
            # model before grouping would make a partial run look complete.
            func.min(cast(usage.ai_model_id, String)).label("model_id"),
            func.count(usage.ai_model_id.distinct()).label("models"),
            func.count(usage.id)
            .filter(
                usage.ai_model_id.is_(None)
                | usage.usage_source.in_(["partial", "estimated"])
                | (usage.status_code >= 400)
                | (usage.prompt_tokens < 0)
                | (usage.completion_tokens < 0)
                | (usage.cache_read_tokens < 0)
                | (usage.cache_read_tokens > usage.prompt_tokens)
            )
            .label("incomplete"),
            func.count(usage.id).label("requests"),
            func.count(usage.estimated_cost)
            .filter(
                or_(usage.cost_source.is_(None), usage.cost_source != "unpriced"),
                func.upper(func.coalesce(usage.currency, "USD")) == "USD",
            )
            .label("priced"),
            func.sum(usage.estimated_cost).label("cost"),
            func.count(usage.prompt_tokens).label("inputs"),
            func.count(usage.completion_tokens).label("outputs"),
            func.sum(usage.prompt_tokens).label("prompt"),
            func.sum(usage.completion_tokens).label("completion"),
            func.sum(usage.cache_read_tokens).label("cached"),
        )
        .select_from(attempts)
        .outerjoin(
            usage,
            (usage.flow_execution_id == attempts.c.id)
            & (usage.account_id == account_id)
            & or_(usage.flow_id.is_(None), usage.flow_id == attempts.c.flow_id)
            & usage.action_type.in_(["model_request", "model_gateway"])
            & exclude_replay_usage_condition(),
        )
        .group_by(attempts.c.id, attempts.c.status)
        .all()
    )
