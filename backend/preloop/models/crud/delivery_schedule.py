"""Tenant-scoped queries for weekly report schedules and work attribution."""

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import String, cast, func, or_, select, true, tuple_
from sqlalchemy.dialects.postgresql import JSONB, JSONPATH
from sqlalchemy.orm import Query, Session, joinedload

from preloop.models.crud.member_display import named_users
from preloop.models import models

Schedule = models.DeliverySchedule
Receipt = models.DeliveryReceipt
FAILED = ("FAILED", "TIMEOUT", "TIMED_OUT")


def members(
    db: Session, account_id: UUID, ids: list[UUID] | None = None, search: str = ""
) -> list[models.User]:
    """Resolve active memberships in this account only."""
    user = models.User
    query = named_users([account_id]).where(
        user.account_id == account_id, user.is_active.is_(True)
    )
    if ids is not None:
        query = query.where(user.id.in_(ids))
    else:
        query = query.where(
            or_(
                user.full_name.icontains(search, autoescape=True),
                user.username.icontains(search, autoescape=True),
            )
        ).limit(50)
    return list(
        db.scalars(
            query.order_by(user.username, user.id).execution_options(
                populate_existing=True
            )
        )
    )


def schedules(
    db: Session, account_id: UUID, project_id: UUID | None = None, *, lock: bool = False
) -> list[Schedule]:
    """Return schedules in next-send order."""
    query = select(Schedule).where(Schedule.account_id == account_id)
    if project_id:
        query = query.where(Schedule.project_id == project_id)
    if lock:
        query = query.with_for_update()
    return list(
        db.scalars(
            query.order_by(Schedule.next_at, Schedule.id).execution_options(
                populate_existing=True
            )
        )
    )


def _scheduled_report_flows(account_id: UUID) -> list[Any]:
    """Conditions for an enabled report flow that runs on its own schedule."""
    flow = models.Flow
    return [
        flow.account_id == account_id,
        flow.agent_config["report_kind"].as_string() == "delivery_report",
        flow.is_preset.is_(False),
        flow.is_enabled.is_(True),
        flow.trigger_event_source == "schedule",
        # A cleared schedule is stored as a JSON null, not as an SQL one.
        func.jsonb_typeof(cast(flow.schedule_config, JSONB)) == "object",
    ]


def flow_schedule(db: Session, account_id: UUID) -> Any | None:
    """One report flow that runs on its own schedule, beside ``schedules``.

    Start and the Reports page both ask here, so they agree on whether a
    weekly report is scheduled.
    """
    flow = models.Flow
    return db.execute(
        select(flow.id, flow.name, flow.schedule_config)
        .where(*_scheduled_report_flows(account_id))
        .order_by(flow.name, flow.id)
        .limit(1)
    ).first()


def failing_schedule(db: Session, account_id: UUID) -> UUID | None:
    """Latest run of a scheduled report flow whose last two scheduled runs failed.

    The same rule as the Reports page's warning: only finished runs that a
    schedule started count, so a report made by hand neither starts nor ends it.
    """
    flow, run = models.Flow, models.FlowExecution
    recent = (
        select(
            run.id,
            run.flow_id,
            run.status,
            func.row_number()
            .over(
                partition_by=run.flow_id,
                order_by=[run.start_time.desc(), run.id.desc()],
            )
            .label("place"),
        )
        .join(flow, flow.id == run.flow_id)
        .where(
            *_scheduled_report_flows(account_id),
            run.trigger_event_details["payload"]["scheduled_at"].astext.is_not(None),
            run.status.in_(("SUCCEEDED", *FAILED)),
        )
        .subquery()
    )
    failed = (
        select(recent.c.flow_id)
        .where(recent.c.place <= 2, recent.c.status.in_(FAILED))
        .group_by(recent.c.flow_id)
        .having(func.count() == 2)
    )
    return db.scalar(
        select(recent.c.id)
        .where(recent.c.place == 1, recent.c.flow_id.in_(failed))
        .order_by(recent.c.id)
        .limit(1)
    )


def save(db: Session, row: Schedule) -> None:
    """Commit a reviewed schedule, releasing the account lock."""
    db.add(row)
    db.commit()


def latest_receipts(db: Session, account_id: UUID, user_id: UUID) -> list[Receipt]:
    """Return the last outcome per schedule and recipient, scoped to owner or self."""
    return list(
        db.scalars(
            select(Receipt)
            .join(Schedule)
            .where(
                Schedule.account_id == account_id,
                or_(Schedule.owner_id == user_id, Receipt.recipient_id == user_id),
            )
            .distinct(Receipt.schedule_id, Receipt.recipient_id)
            .order_by(Receipt.schedule_id, Receipt.recipient_id, Receipt.due_at.desc())
        )
    )


def last_successes(
    db: Session, account_id: UUID, user_id: UUID
) -> dict[UUID, datetime]:
    """Retain the last confirmed delivery even when the latest attempt failed."""
    return dict(
        db.execute(
            select(Receipt.schedule_id, func.max(Receipt.due_at))
            .join(Schedule)
            .where(
                Schedule.account_id == account_id,
                or_(Schedule.owner_id == user_id, Receipt.recipient_id == user_id),
                Receipt.status == "delivered",
            )
            .group_by(Receipt.schedule_id)
        ).all()
    )


def previous_report(db: Session, schedule: Schedule) -> dict[str, Any] | None:
    """Compare only with the last delivered week of this same project."""
    run = models.FlowExecution
    return db.scalar(
        select(run.result)
        .join(Receipt, Receipt.execution_id == run.id)
        .join(models.Flow, models.Flow.id == run.flow_id)
        .where(
            models.Flow.account_id == schedule.account_id,
            Receipt.schedule_id == schedule.id,
            Receipt.status == "delivered",
            Receipt.due_at < schedule.next_at,
        )
        .order_by(Receipt.due_at.desc())
        .limit(1)
    )


def claim_due(db: Session, now: datetime) -> Schedule | None:
    """Serialize a tick with edits and skip schedules being sent by another worker."""
    return db.scalar(
        select(Schedule)
        .where(Schedule.next_at <= now)
        .order_by(Schedule.next_at, Schedule.id)
        .limit(1)
        .with_for_update(skip_locked=True)
    )


def publish(
    db: Session,
    schedule: Schedule,
    flow_id: UUID | None,
    report: dict[str, Any] | None,
    recipients: dict[UUID, tuple[str, str]],
    next_at: datetime,
) -> list[Receipt]:
    """Commit the report, Inbox results and next occurrence in one transaction."""
    execution = None
    if report is not None:
        stamp = schedule.next_at.replace(tzinfo=None)
        execution = models.FlowExecution(
            flow_id=flow_id,
            status="SUCCEEDED",
            start_time=stamp,
            end_time=stamp,
            result=report,
            trigger_event_details={
                "payload": {
                    "project": schedule.settings["project"],
                    "scheduled_at": schedule.next_at.isoformat(),
                }
            },
        )
        db.add(execution)
        db.flush()
    receipts = [
        Receipt(
            schedule_id=schedule.id,
            due_at=schedule.next_at,
            recipient_id=recipient,
            status=status,
            email=email,
            execution_id=execution.id if execution and status == "delivered" else None,
        )
        for recipient, (status, email) in recipients.items()
    ]
    db.add_all(receipts)
    schedule.next_at = next_at
    schedule.revision += 1
    db.commit()
    return receipts


def finish_email(db: Session, receipt: Receipt, status: str) -> None:
    """Persist the outcome separately so an ambiguous send is never replayed."""
    receipt.email = status
    db.commit()


def delivered_runs(db: Session, account_id: UUID, ids: list[UUID]) -> set[UUID]:
    """Only committed Inbox receipts count as delivered."""
    return set(
        db.scalars(
            select(Receipt.execution_id)
            .join(Schedule)
            .where(
                Schedule.account_id == account_id,
                Receipt.execution_id.in_(ids),
                Receipt.status == "delivered",
            )
        )
    )


def report_query(
    db: Session, account_id: UUID, filters: dict[str, Any]
) -> Query[models.FlowExecution]:
    """Use one SQL predicate for the count and the ordered report page."""
    flow, run = models.Flow, models.FlowExecution
    query = (
        db.query(run)
        .join(flow)
        .filter(
            flow.account_id == account_id,
            flow.agent_config["report_kind"].as_string() == "delivery_report",
            or_(
                func.jsonb_typeof(run.result) == "object",
                run.status.in_(FAILED),
            ),
        )
    )
    if filters.get("owner"):
        query = query.filter(flow.created_by_user_id == filters["owner"])
    if filters.get("since"):
        query = query.filter(run.start_time >= filters["since"])
    if filters.get("until"):
        query = query.filter(run.start_time < filters["until"])
    if filters.get("state"):
        if filters["state"] == "Delivered":
            sent = (
                select(Receipt.id)
                .where(Receipt.execution_id == run.id, Receipt.status == "delivered")
                .exists()
            )
            query = query.filter(
                or_(sent, run.result["distribution"]["status"].astext == "sent")
            )
        else:
            query = query.filter(run.status == filters["state"])
    if filters.get("project"):
        project = filters["project"]
        query = query.filter(
            or_(
                run.result["project"].astext == project,
                run.result["shipped"].contains([{"project": project}]),
                *(
                    cast(run.result[section], String).icontains(
                        project + "#", autoescape=True
                    )
                    for section in (
                        "closed_issues",
                        "open_past_window",
                        "follow_ups",
                        "reopen_requests",
                    )
                ),
            )
        )
    if filters.get("q"):
        term = filters["q"]
        query = query.filter(
            or_(
                flow.name.icontains(term, autoescape=True),
                run.status.icontains(term, autoescape=True),
                run.result["project"].astext.icontains(term, autoescape=True),
                cast(run.result["window"], String).icontains(term, autoescape=True),
                *(
                    func.jsonb_path_query_array(
                        run.result, cast(f"$.{key}[*].{field}", JSONPATH)
                    )
                    .cast(String)
                    .icontains(term, autoescape=True)
                    for key, field in (
                        ("shipped", "project"),
                        ("closed_issues", "ref"),
                        ("open_past_window", "ref"),
                    )
                ),
            )
        )
    return query


def reports(
    db: Session,
    account_id: UUID,
    filters: dict[str, Any],
    cursor: UUID | None,
    limit: int,
) -> list[models.FlowExecution]:
    """Keyset page with an account-local anchor, ordered by start time and id."""
    run = models.FlowExecution
    query = report_query(db, account_id, filters)
    if cursor:
        anchor = query.filter(run.id == cursor).first()
        if not anchor:
            return []
        query = query.filter(
            tuple_(run.start_time, run.id) < (anchor.start_time, cursor)
        )
    return (
        query.options(joinedload(run.flow))
        .order_by(run.start_time.desc(), run.id.desc())
        .limit(limit)
        .all()
    )


def report_counts(
    db: Session, account_id: UUID, filters: dict[str, Any]
) -> dict[str, int]:
    """Count directly, without materializing execution documents."""
    total = report_query(db, account_id, {"owner": filters.get("owner")}).count()
    return {
        "total": total,
        "matched": report_query(db, account_id, filters).count() if filters else total,
    }


def contributions(
    db: Session,
    account_id: UUID,
    keys: list[str],
    start: datetime,
    end: datetime,
    owner: UUID | None = None,
) -> dict[str, list[dict[str, Any]]]:
    """Keep distinct runs, missing prices and retries within the requested week."""
    cost, usage = models.IssueCostExecution, models.ApiUsage
    rows = db.execute(
        select(
            cost.pr_key,
            cost.execution_id,
            cost.status,
            cost.estimated_cost,
            func.count(usage.id).filter(usage.is_retry.is_(True)),
            func.count(usage.id).filter(
                usage.estimated_cost.is_(None), usage.total_tokens > 0
            ),
        )
        .outerjoin(
            usage,
            (usage.flow_execution_id == cost.execution_id)
            & (usage.account_id == account_id),
        )
        .where(
            cost.account_id == account_id,
            cost.pr_key.in_(keys),
            cost.flow_id.in_(
                select(models.Flow.id).where(
                    models.Flow.account_id == account_id,
                    models.Flow.created_by_user_id == owner,
                )
            )
            if owner
            else true(),
            cost.start_time >= start,
            cost.start_time < end,
        )
        .group_by(cost.id)
        .order_by(cost.start_time.desc(), cost.id)
    )
    result: dict[str, list[dict[str, Any]]] = {}
    for key, execution, status, amount, retries, missing in rows:
        if key is None:
            continue
        result.setdefault(key, []).append(
            {
                "id": str(execution),
                "status": status,
                "cost_usd": float(amount) if amount is not None else None,
                "retries": retries,
                "unpriced": bool(missing or amount is None),
            }
        )
    return result


def report_flow(db: Session, account_id: UUID) -> models.Flow | None:
    """Resolve the connected tracker's existing report flow."""
    flow = models.Flow
    return db.scalar(
        select(flow)
        .where(
            flow.account_id == account_id,
            flow.agent_config["report_kind"].as_string() == "delivery_report",
        )
        .order_by(flow.id)
        .limit(1)
    )
