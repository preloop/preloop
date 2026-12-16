"""Scoped selectors, claims and checkpoints for one-shot management plans."""

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from preloop.models import models


def candidates(
    db: Session, account_id: UUID, selector: dict[str, Any]
) -> list[tuple[models.Flow, datetime | None]]:
    """Use the indexed last start and bound each selection before materializing."""
    flow, run = models.Flow, models.FlowExecution
    last = (
        select(func.max(run.start_time))
        .where(run.flow_id == flow.id)
        .correlate(flow)
        .scalar_subquery()
    )
    query = select(flow, last).where(
        flow.account_id == account_id,
        flow.builtin_agent.is_(False),
        flow.is_preset.is_(False),
        flow.retired_at.is_(None),
    )
    if selector["action"] == "flow.pause":
        query = query.where(flow.is_enabled.is_(True))
    if "cutoff" in selector:
        query = query.where(
            func.coalesce(last, flow.created_at)
            < datetime.fromisoformat(selector["cutoff"])
        )
    elif "prefix" in selector:
        query = query.where(flow.name.startswith(selector["prefix"], autoescape=True))
    else:
        query = query.where(flow.name == selector["name"])
    return [
        (item, started)
        for item, started in db.execute(
            query.order_by(flow.name, flow.id)
            .limit(1001)
            .execution_options(populate_existing=True)
        )
    ]


def recent(db: Session, account: UUID, owner: UUID) -> int:
    """Bound preview churn per membership, including empty results."""
    return int(
        db.scalar(
            select(func.count())
            .select_from(models.ActionPlan)
            .filter_by(account_id=account, user_id=owner)
            .where(
                models.ActionPlan.created_at
                >= datetime.now(UTC).replace(tzinfo=None) - timedelta(minutes=1)
            )
        )
        or 0
    )


def save(db: Session, plan: models.ActionPlan) -> None:
    """Durably store a dry run or a locked transition before continuing."""
    db.add(plan)
    db.commit()


def get(
    db: Session, account: UUID, owner: UUID, plan_id: UUID, *, lock: bool = False
) -> models.ActionPlan | None:
    """Lock the exact account and owner row before claiming or deciding."""
    query = (
        select(models.ActionPlan)
        .filter_by(account_id=account, user_id=owner, id=plan_id)
        .execution_options(populate_existing=True)
    )
    return db.scalar(query.with_for_update() if lock else query)


def latest(db: Session, thread: models.FlowConversation) -> dict[str, str] | None:
    """Return a revision hint only. The signed contents require a fresh read."""
    plan = models.ActionPlan
    row = db.execute(
        select(plan.id, plan.status, plan.updated_at, plan.expires_at)
        .filter_by(
            account_id=thread.account_id,
            user_id=thread.owner_user_id,
            conversation_id=thread.id,
        )
        .where(plan.payload["turn"].as_integer() == thread.turns)
        .order_by(plan.created_at.desc(), plan.id.desc())
        .limit(1)
    ).first()
    if not row:
        return None
    status = row.status
    if status in {"preview", "awaiting"} and row.expires_at <= datetime.now(UTC):
        status = "expired"
    return {"id": str(row.id), "status": status, "revision": row.updated_at.isoformat()}


def record_consent(
    db: Session,
    plan: models.ActionPlan,
    revision: str,
    *,
    approved: bool,
    reason: str | None = None,
) -> None:
    """Stage an owner decision with its exact list and revision, before dispatch."""
    from .audit_log import crud_audit_log

    event = crud_audit_log.log_action(
        db,
        account_id=plan.account_id,
        user_id=plan.user_id,
        action="agent.approve" if approved else "agent.deny",
        conversation_id=plan.conversation_id,
        acting_agent_id=plan.payload["agent_id"],
        resource_type="management",
        resource_id=str(plan.id),
        status="success",
        details={
            "conversation_id": str(plan.conversation_id),
            "plan_id": str(plan.id),
            "digest": plan.digest,
            "revision": revision,
            "decision": "approved" if approved else "declined",
            "reason": reason,
        },
        commit=False,
    )
    event.plan_id = plan.id
    plan.result = {"decision_audit_id": str(event.id)}


def finish(
    db: Session,
    account: UUID,
    owner: UUID,
    plan_id: UUID,
    status: str,
    result: dict[str, Any],
) -> None:
    """Only the claimant advances a running plan. Never release it for retry."""
    row = get(db, account, owner, plan_id, lock=True)
    if row and row.status == "applying":
        row.status = status
        row.result = {**row.result, **result}
        save(db, row)


def flows(db: Session, account: UUID, ids: set[UUID]) -> list[models.Flow]:
    """Fetch only the bounded plan targets for the visibility check."""
    return list(
        db.scalars(
            select(models.Flow)
            .where(
                models.Flow.account_id == account,
                models.Flow.id.in_(ids),
                models.Flow.builtin_agent.is_(False),
            )
            .execution_options(populate_existing=True)
        )
    )


def last_run(db: Session, flow_id: UUID) -> str | None:
    """Compare the reviewed start time under the same lock as the flow update."""
    run = models.FlowExecution
    last = db.scalar(select(func.max(run.start_time)).where(run.flow_id == flow_id))
    return last.replace(tzinfo=UTC).isoformat() if last else None
