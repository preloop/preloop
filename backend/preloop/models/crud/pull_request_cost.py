"""Tenant-scoped execution facts for cost per pull request."""

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import Numeric, String, and_, case, cast, func, or_, select
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud.api_usage import exclude_customer_overhead_condition

Fact = models.IssueCostExecution
Pull = models.IssueCostPullRequest


def coverage_columns(u: Any) -> list[Any]:
    """Group only metered USD amounts and keep subscription value separate."""
    covered = u.cost_source == "subscription"
    priced = and_(
        func.upper(func.coalesce(u.currency, "USD")) == "USD",
        u.estimated_cost.is_not(None),
        u.cost_source.is_distinct_from("unpriced"),
    )
    equivalent = u.meta_data["api_equivalent_cost"]
    return [
        func.count(u.id).label("request_count"),
        func.count(u.id).filter(~priced).label("unpriced_requests"),
        func.count(u.id).filter(covered & priced).label("subscription_requests"),
        func.sum(
            case(
                (
                    covered & priced & (func.jsonb_typeof(equivalent) == "number"),
                    cast(equivalent, Numeric),
                )
            )
        ).label("api_equivalent_cost"),
        func.sum(case((covered, 0), else_=u.estimated_cost))
        .filter(priced)
        .label("usd"),
    ]


def measures(db: Session, ids: list[UUID]) -> dict[UUID, dict[str, Any]]:
    """Read usage once for a batch, excluding overhead and foreign receipts."""
    u, run, flow = models.ApiUsage, models.FlowExecution, models.Flow
    review = (
        flow.git_clone_config["review_publication"]["required"].as_string() == "true"
    )
    query = (
        select(
            run.id,
            func.coalesce(review, False).label("is_review"),
            *coverage_columns(u),
        )
        .select_from(run)
        .join(flow, flow.id == run.flow_id)
        .outerjoin(
            u,
            and_(
                u.flow_execution_id == run.id,
                u.account_id == flow.account_id,
                or_(u.flow_id.is_(None), u.flow_id == flow.id),
                u.action_type.in_(["model_request", "model_gateway"]),
                exclude_customer_overhead_condition(),
            ),
        )
        .where(run.id.in_(ids))
        .group_by(run.id, flow.id)
    )
    result = {}
    for row in db.execute(query).mappings():
        values = dict(row)
        key = values.pop("id")
        usd = values.pop("usd")
        if values["request_count"]:
            values["estimated_cost"] = usd
        result[key] = values
    return result


def backfill(db: Session, before: datetime | None = None) -> datetime | None:
    """Lock up to 500 pending facts newest first in one interruptible pass."""
    if not db.scalar(select(func.pg_try_advisory_xact_lock(3368, 1))):
        return None
    facts = list(
        db.scalars(
            select(Fact)
            .where(
                Fact.request_count.is_(None),
                Fact.start_time <= before if before else True,
            )
            .order_by(Fact.start_time.desc())
            .limit(500)
            .with_for_update(skip_locked=True)
        )
    )
    if facts:
        values = measures(db, [f.execution_id for f in facts])
        for fact in facts:
            for field, value in values[fact.execution_id].items():
                if field != "is_review" or fact.is_review is None:
                    setattr(fact, field, value)
        db.flush()
    return facts[-1].start_time if len(facts) == 500 else None


def facts(
    db: Session,
    account_id: UUID,
    end: datetime,
    *,
    start: datetime | None = None,
    keys: list[str] | None = None,
    run_id: UUID | None = None,
    flow_id: UUID | None = None,
    project_ids: list[UUID] | None = None,
    owner: UUID | None = None,
    aggregate: bool = False,
    since: datetime | None = None,
) -> list[Any]:
    """Select non-skipped work and at most one confirmed publication per run.

    Args:
        db: Request session.
        account_id: Authorized tenant.
        end: Exclusive upper bound.
        start: Optional inclusive start.
        keys: Restrict to these canonical links.
        run_id: Resolve one run.
        flow_id: Limit to this flow, including attempts with no link.
        project_ids: Schedule repository scope.
        aggregate: Collapse attempts by key and part.
        since: Beginning of review period within a lifetime query.
        owner: Restrict to flows created by this member.

    Returns:
        Scalar columns only, without prompts, events or model requests.
    """
    f, p, r, flow = Fact, Pull, models.ReviewPublicationReceipt, models.Flow
    receipts = (
        select(r.execution_id, r.repository, r.pull_request, r.provider, r.created_at)
        .where(
            r.account_id == account_id, func.length(func.trim(r.provider_review_id)) > 0
        )
        .distinct(r.execution_id)
        .order_by(r.execution_id, r.created_at, r.id)
        .subquery()
    )
    rec = receipts.c
    tracker = models.Tracker
    base = case(
        (
            and_(
                tracker.url.is_not(None),
                tracker.url.not_in(
                    ["https://api.github.com", "https://api.bitbucket.org"]
                ),
            ),
            func.rtrim(tracker.url, "/"),
        ),
        (rec.provider == "github", "https://github.com"),
        (rec.provider == "gitlab", "https://gitlab.com"),
        (rec.provider == "bitbucket", "https://bitbucket.org"),
        else_=func.rtrim(tracker.url, "/"),
    )
    segment = case(
        (rec.provider == "gitlab", "/-/merge_requests/"),
        (rec.provider == "bitbucket", "/pull-requests/"),
        (rec.provider == "azure_devops", "/pullrequest/"),
        else_="/pull/",
    )
    fallback = base + "/" + rec.repository + segment + rec.pull_request
    key = func.coalesce(func.nullif(f.pr_key, ""), fallback)
    posted = rec.execution_id.is_not(None)
    q = (
        select(
            f.execution_id,
            f.flow_id,
            f.status,
            f.start_time,
            f.estimated_cost,
            f.request_count,
            f.unpriced_requests,
            f.subscription_requests,
            f.api_equivalent_cost,
            func.coalesce(f.is_review, posted).label("review"),
            posted.label("posted"),
            rec.created_at.label("posted_at"),
            flow.name,
            key.label("key"),
            p.state,
            p.merged_at,
            p.title,
        )
        .select_from(f)
        .join(flow, and_(flow.id == f.flow_id, flow.account_id == account_id))
        .outerjoin(receipts, rec.execution_id == f.execution_id)
        .outerjoin(
            tracker,
            and_(
                cast(tracker.id, String) == flow.trigger_event_source,
                tracker.account_id == account_id,
            ),
        )
        .outerjoin(p, and_(p.account_id == account_id, p.pr_key == key))
        .where(
            f.account_id == account_id,
            f.status != "SKIPPED",
            f.start_time < end,
            flow.agent_config["report_kind"]
            .as_string()
            .is_distinct_from("delivery_report"),
        )
    )
    if start is not None:
        q = q.where(f.start_time >= start)
    if run_id:
        q = q.where(f.execution_id == run_id)
    if keys is not None:
        q = q.where(
            or_(f.pr_key.in_(keys), and_(f.pr_key.is_(None), fallback.in_(keys)))
        )
    if flow_id:
        q = q.where(f.flow_id == flow_id)
    elif not run_id:
        q = q.where(or_(f.pr_key.is_not(None), posted))
    if project_ids is not None:
        q = q.where(f.project_id.in_(project_ids))
    if owner:
        q = q.where(flow.created_by_user_id == owner)
    if aggregate:
        source = q.subquery().c
        # The same pass supplies lifetime totals and attempts in the review window.
        current = (
            source.start_time >= since if since else source.start_time.is_not(None)
        )
        grouped = [
            source.key,
            source.review,
            source.title,
            source.state,
            source.merged_at,
            current.label("current"),
        ]
        q = select(
            *grouped,
            func.min(source.start_time).label("start_time"),
            func.min(source.start_time)
            .filter(source.request_count.is_not(None))
            .label("filled"),
            func.bool_or(source.request_count.is_(None)).label("pending"),
            func.bool_or(source.request_count == 0).label("unmetered"),
            func.bool_or(source.estimated_cost.is_(None)).label("incomplete"),
            func.count().label("attempts"),
            func.sum(source.estimated_cost).label("estimated_cost"),
            func.sum(source.request_count).label("request_count"),
            func.sum(source.unpriced_requests).label("unpriced_requests"),
            func.sum(source.subscription_requests).label("subscription_requests"),
            func.sum(source.api_equivalent_cost).label("api_equivalent_cost"),
            func.bool_or(source.posted).label("posted"),
            func.max(source.posted_at)
            .filter(source.posted_at < end)
            .label("posted_at"),
        ).group_by(*grouped)
    return list(db.execute(q))


def metadata(db: Session, account_id: UUID, keys: list[str]) -> list[Any]:
    """Resolve session-only identities without crossing accounts."""
    return (
        list(
            db.execute(
                select(Pull.pr_key, Pull.title, Pull.state, Pull.merged_at).where(
                    Pull.account_id == account_id, Pull.pr_key.in_(keys)
                )
            )
        )
        if keys
        else []
    )
