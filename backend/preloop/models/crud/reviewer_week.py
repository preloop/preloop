"""Scalar, bounded inputs to the weekly GitHub reviewer assessment."""

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import Select, and_, case, func, or_, select, tuple_
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud.api_usage import exclude_customer_overhead_condition

MATCH_EVENT = "reviewer_trigger_matched"
FACT_LIMIT = 1000
REQUEST_LIMIT = 10_000


class EvidenceLimitError(ValueError):
    """A complete comparison needs more facts than one report may read."""


def _rows(db: Session, query: Select, source: str) -> list[Any]:
    """Refuse incomplete denominators when a scoped input hits its bound."""
    rows = list(db.execute(query.limit(FACT_LIMIT + 1)))
    if len(rows) > FACT_LIMIT:
        raise EvidenceLimitError(f"{source} exceeds the weekly limit of {FACT_LIMIT}")
    return rows


def trigger_matches(
    db: Session,
    account: UUID,
    project: UUID,
    reviewer: UUID,
    start: datetime,
    end: datetime,
    *,
    repository: str,
    target_heads: set[tuple[str, str]] | None = None,
) -> list[Any]:
    """Read the independent trigger decisions recorded in this interval."""
    e = models.Event
    data = e.event_data
    target = tuple_(data["number"].astext, data["head"].astext)
    return _rows(
        db,
        select(
            e.timestamp,
            data["repository"].astext.label("repository"),
            data["number"].astext.label("number"),
            data["head"].astext.label("head"),
            data["received_at"].astext.label("received_at"),
            data["stage"].astext.label("stage"),
        )
        .where(
            e.account_id == account,
            e.event_type == MATCH_EVENT,
            e.user_id.is_(None),
            e.session_id.is_(None),
            data["project_id"].astext == str(project),
            data["flow_id"].astext == str(reviewer),
            data["repository"].astext == repository,
            e.timestamp >= start,
            e.timestamp < end,
            *([target.in_(target_heads)] if target_heads is not None else []),
        )
        .order_by(e.timestamp, e.id),
        "trigger matches",
    )


def record_match(
    db: Session,
    *,
    account: UUID,
    tracker_id: str | None,
    delivery_id: str | None,
    data: dict[str, Any],
) -> None:
    """Commit trigger evidence independently of dispatch and its transaction."""
    from preloop.models.crud import crud_event

    d = models.ForgeWebhookDelivery
    with Session(db.get_bind(), join_transaction_mode="create_savepoint") as writer:
        arrival = (
            writer.scalar(
                select(d.received_at).where(
                    d.tracker_id == tracker_id, d.delivery_id == delivery_id
                )
            )
            if tracker_id and delivery_id
            else None
        )
        crud_event.log_event(
            writer,
            account_id=account,
            event_type=MATCH_EVENT,
            event_data={
                **data,
                "received_at": arrival.isoformat() if arrival else None,
            },
        )


def pull_requests(
    db: Session,
    account: UUID,
    base: str,
    start: datetime,
    end: datetime,
) -> list[Any]:
    """Read open/merge facts without assigning the latest SHA to an earlier event."""
    p = models.IssueCostPullRequest
    return _rows(
        db,
        select(func.lower(p.pr_key).label("pr_key"), p.head_sha, p.updated_at)
        .where(
            p.account_id == account,
            func.lower(p.pr_key).startswith(base, autoescape=True),
            p.created_at < end.replace(tzinfo=None),
            or_(
                and_(p.opened_at >= start, p.opened_at < end),
                and_(p.merged_at >= start, p.merged_at < end),
                and_(p.details_observed_at >= start, p.details_observed_at < end),
                and_(p.refreshed_at >= start, p.refreshed_at < end),
            ),
        )
        .order_by(p.pr_key),
        "pull requests",
    )


def executions(
    db: Session,
    account: UUID,
    project: UUID,
    reviewer: UUID,
    start: datetime,
    end: datetime,
    *,
    target_heads: set[tuple[str, str]] | None = None,
    repository: str,
    tracker_id: UUID,
) -> list[Any]:
    """Read selected runs without loading results, logs or webhook bodies."""
    r = models.FlowExecution.__table__.c
    b, d = r.ci_review_binding, r.trigger_event_details
    p = d["payload"]
    c = r.startup_receipt["_completion"]
    repo = func.lower(
        func.coalesce(b["repository_slug"].astext, p["repository"]["full_name"].astext)
    )
    number = func.coalesce(
        b["pr_number"].astext, p["pull_request"]["number"].astext, p["number"].astext
    )
    head = func.lower(
        func.coalesce(b["head_sha"].astext, p["pull_request"]["head"]["sha"].astext)
    )
    arrival = models.ForgeWebhookDelivery
    lower = start.replace(tzinfo=None)
    return _rows(
        db,
        select(
            r.id,
            r.created_at,
            r.launch_requested_at,
            r.end_time,
            r.updated_at,
            r.status,
            r.retry_of_execution_id,
            r.webhook_delivery_key,
            arrival.received_at,
            repo.label("repository"),
            number.label("number"),
            head.label("head"),
            c["capture_state"].astext.label("capture"),
            c["result_captured_at"].astext.label("captured_at"),
            b["version"].astext.label("binding_version"),
        )
        .join(models.Flow, models.Flow.id == r.flow_id)
        .outerjoin(
            arrival,
            and_(
                arrival.tracker_id == tracker_id,
                r.webhook_delivery_key == "delivery:" + arrival.delivery_id,
            ),
        )
        .where(
            models.Flow.account_id == account,
            r.flow_id == reviewer,
            func.coalesce(b["tracker_type"].astext, d["source"].astext) == "github",
            func.coalesce(b["tracker_id"].astext, d["tracker_id"].astext)
            == str(tracker_id),
            func.coalesce(b["project_id"].astext, d["project_id"].astext)
            == str(project),
            or_(repo == repository, repo.is_(None)),
            d["test_mode"].astext.is_distinct_from("true"),
            r.created_at >= lower,
            *(
                [tuple_(number, head).in_(target_heads)]
                if target_heads is not None
                else []
            ),
            r.created_at < end.replace(tzinfo=None),
        )
        .order_by(r.created_at, r.id),
        "executions",
    )


def publications(
    db: Session,
    account: UUID,
    run_ids: list[UUID],
    repository: str,
    end: datetime,
) -> list[Any]:
    """Read accepted reviews and pending platform publication for the selected runs."""
    receipt, platform = (
        models.ReviewPublicationReceipt,
        models.PlatformReviewPublication,
    )
    cutoff = end.replace(tzinfo=None)
    receipts = select(
        receipt.execution_id,
        receipt.pull_request.label("number"),
        receipt.head_sha.label("head"),
        receipt.created_at.label("at"),
        receipt.id,
    ).where(
        receipt.account_id == account,
        receipt.execution_id.in_(run_ids),
        receipt.provider == "github",
        receipt.repository == repository,
        receipt.head_sha.is_not(None),
        receipt.created_at < cutoff,
    )
    rows = _rows(
        db, receipts.order_by(receipt.created_at, receipt.id), "review receipts"
    )
    platform_rows = _rows(
        db,
        select(
            platform.execution_id,
            platform.pull_request.label("number"),
            platform.head_sha.label("head"),
            platform.posted_at.label("at"),
            platform.id,
            platform.state,
            platform.review_state,
            platform.retryable,
            platform.updated_at,
        )
        .where(
            platform.account_id == account,
            platform.execution_id.in_(run_ids),
            platform.repository == repository,
            platform.created_at < cutoff,
        )
        .order_by(platform.id),
        "platform publications",
    )
    return rows + platform_rows


def spend(db: Session, account: UUID, run_ids: list[UUID], end: datetime) -> list[Any]:
    """Sum customer gateway request prices once per execution, preserving gaps."""
    u = models.ApiUsage
    cutoff = end.replace(tzinfo=None)
    usd = case(
        (
            and_(func.coalesce(u.currency, "USD") == "USD", u.updated_at < cutoff),
            u.estimated_cost,
        )
    )
    requests = (
        select(u.flow_execution_id, usd.label("usd"), u.cost_source)
        .where(
            u.account_id == account,
            u.flow_execution_id.in_(run_ids),
            u.action_type == "model_gateway",
            exclude_customer_overhead_condition(),
            u.timestamp < cutoff,
            u.created_at < cutoff,
        )
        .limit(REQUEST_LIMIT + 1)
        .subquery()
    )
    rows = _rows(
        db,
        select(
            requests.c.flow_execution_id,
            func.sum(requests.c.usd).label("usd"),
            func.count(requests.c.usd).label("priced"),
            func.count().label("requests"),
            func.sum(
                case((requests.c.cost_source == "provider", requests.c.usd))
            ).label("provider_usd"),
        ).group_by(requests.c.flow_execution_id),
        "execution cost",
    )
    if sum(row.requests for row in rows) > REQUEST_LIMIT:
        raise EvidenceLimitError(
            f"Gateway requests exceed the weekly limit of {REQUEST_LIMIT}"
        )
    return rows
