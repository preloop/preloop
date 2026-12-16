"""Reviewer event reservations and the coverage reads of hosted review setup."""

from collections.abc import Iterable
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import func, literal, or_
from sqlalchemy.orm import Session

from preloop.models import models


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
    db: Session, *, account_id: UUID, preset_id: UUID, limit: int = 500
) -> list[UUID]:
    """Return ids of the account's flows created from one preset.

    Args:
        db: Database session.
        account_id: Caller's account.
        preset_id: Source preset.
        limit: Maximum ids.

    Returns:
        Flow ids, newest first.
    """
    flow = models.Flow
    rows = (
        db.query(flow.id)
        .filter(
            flow.account_id == account_id,
            flow.source_preset_id == preset_id,
            flow.is_preset.is_(False),
        )
        .order_by(flow.created_at.desc())
        .limit(limit)
        .all()
    )
    return [row[0] for row in rows]


def first_published(
    db: Session, *, account_id: UUID, flow_id: UUID, provider: str
) -> dict[str, Any] | None:
    """Return the first publication with a provider handle for a reviewer.

    Only a receipt from the same provider carrying the provider's review id
    proves a posted review; finishing a run does not.

    Args:
        db: Database session.
        account_id: Caller's account.
        flow_id: Reviewer flow.
        provider: Tracker type the reviewer posts to.

    Returns:
        ``execution_id``, ``repository``, ``pull_request``, ``provider_review_id``
        and ``created_at`` of the first matching receipt, or None.
    """
    receipt = models.ReviewPublicationReceipt
    execution = models.FlowExecution
    row = (
        db.query(receipt)
        .join(execution, execution.id == receipt.execution_id)
        .filter(
            receipt.account_id == account_id,
            execution.flow_id == flow_id,
            func.lower(receipt.provider) == provider.lower(),
            receipt.provider_review_id.isnot(None),
        )
        .order_by(receipt.created_at)
        .first()
    )
    if row is None:
        return None
    return {
        "execution_id": str(row.execution_id),
        "repository": row.repository,
        "pull_request": row.pull_request,
        "provider_review_id": row.provider_review_id,
        "created_at": row.created_at.isoformat() if row.created_at else None,
    }


def posted_review_cost(
    db: Session,
    *,
    account_id: UUID,
    flow_id: UUID,
    provider: str | None,
    since: datetime,
) -> dict[str, Any]:
    """Sum attributable attempt cost over distinct posted reviews.

    The numerator is the metered cost of every attempt of the flow since
    ``since`` that was not skipped. The denominator counts distinct pull
    requests with a publication receipt from the reviewer's provider that
    carries the provider's review id. Requests without a price are counted
    apart, so an incomplete subtotal is never presented as exact.

    Args:
        db: Database session.
        account_id: Caller's account.
        flow_id: Reviewer flow.
        provider: Tracker type the reviewer posts to, None when unknown.
        since: Start of the range.

    Returns:
        ``cost``, ``attempts``, ``posted``, ``unpriced_requests``,
        ``first_posted`` and ``latest_posted``.
    """
    from preloop.models.crud.api_usage import exclude_replay_usage_condition

    execution = models.FlowExecution
    usage = models.ApiUsage
    receipt = models.ReviewPublicationReceipt
    attempt_ids = (
        db.query(execution.id)
        .join(models.Flow, models.Flow.id == execution.flow_id)
        .filter(
            execution.flow_id == flow_id,
            models.Flow.account_id == account_id,
            execution.status != "SKIPPED",
            execution.start_time >= literal(since),
        )
        .subquery()
    )
    attempts = db.query(func.count()).select_from(attempt_ids).scalar() or 0
    priced = usage.estimated_cost.isnot(None) & (
        usage.cost_source.is_(None) | (usage.cost_source != "unpriced")
    )
    cost, unpriced = (
        db.query(
            func.coalesce(
                func.sum(usage.estimated_cost).filter(priced),
                0.0,
            ),
            func.count(usage.id).filter(~priced),
        )
        .filter(
            usage.account_id == account_id,
            usage.flow_execution_id.in_(db.query(attempt_ids.c.id)),
            exclude_replay_usage_condition(),
        )
        .one()
    )
    posted_rows: list[Any] = []
    posted = 0
    if provider:
        matching = (
            db.query(receipt)
            .join(execution, execution.id == receipt.execution_id)
            .filter(
                receipt.account_id == account_id,
                execution.id.in_(db.query(attempt_ids.c.id)),
                func.lower(receipt.provider) == provider.lower(),
                receipt.provider_review_id.isnot(None),
                func.trim(receipt.provider_review_id) != "",
                receipt.created_at >= since,
            )
        )
        posted = (
            matching.with_entities(
                func.count(
                    func.distinct(
                        func.concat(receipt.repository, "#", receipt.pull_request)
                    )
                )
            ).scalar()
            or 0
        )
        first = matching.order_by(receipt.created_at.asc()).first()
        latest = matching.order_by(receipt.created_at.desc()).first()
        posted_rows = [first, latest]

    def serialise(row: Any) -> dict[str, Any] | None:
        if row is None:
            return None
        return {
            "execution_id": str(row.execution_id),
            "repository": row.repository,
            "pull_request": row.pull_request,
            "created_at": row.created_at.isoformat() if row.created_at else None,
        }

    return {
        "cost": float(cost or 0.0),
        "attempts": int(attempts),
        "posted": int(posted),
        "unpriced_requests": int(unpriced or 0),
        "first_posted": serialise(posted_rows[0]) if posted_rows else None,
        "latest_posted": serialise(posted_rows[1]) if posted_rows else None,
    }
