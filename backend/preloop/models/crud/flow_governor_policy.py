"""CRUD operations for the account flow governor policy (#2542)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from sqlalchemy import and_, func, select, true, tuple_
from typing import Any, List, Optional, Union

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from preloop.models import models

from .base import CRUDBase


class GovernorRevisionConflictError(Exception):
    """The caller's revision is not the stored one."""

    def __init__(self, current: int) -> None:
        super().__init__(f"flow governor policy is at revision {current}")
        self.current = current


class CRUDFlowGovernorPolicy(CRUDBase[models.FlowGovernorPolicy]):
    """Read and replace the one governor policy an account may hold.

    No row reads the same as a disabled policy with no rules at revision 0.
    """

    def get_for_account(
        self, db: Session, *, account_id: Union[uuid.UUID, str]
    ) -> Optional[models.FlowGovernorPolicy]:
        """Return the account's policy row, or None when it never saved one.

        Args:
            db: Database session.
            account_id: Account to read.

        Returns:
            The policy row or None.
        """
        return (
            db.query(models.FlowGovernorPolicy)
            .filter(models.FlowGovernorPolicy.account_id == account_id)
            .first()
        )

    def replace(
        self,
        db: Session,
        *,
        account_id: Union[uuid.UUID, str],
        enabled: bool,
        rules: List[Any],
        escalate_after_hours: Optional[int],
        expected_revision: Optional[int] = None,
        actor: models.User | None = None,
        updated_by_user_id: Optional[Union[uuid.UUID, str]] = None,
    ) -> models.FlowGovernorPolicy:
        """Replace the account's policy, creating the row on first save.

        Args:
            db: Database session; committed here.
            account_id: Account that owns the policy.
            enabled: Whether governed flows are held at all.
            rules: Validated rule documents (JSON-serializable).
            escalate_after_hours: Escalation period, or None to turn it off.
            expected_revision: The revision the caller read (0 when there
                was no row). None skips the check.
            actor: Recheck live authority after any wait for another writer.
            updated_by_user_id: User making the change, for audit.

        Returns:
            The stored row with its new revision.

        Raises:
            GovernorRevisionConflictError: ``expected_revision`` is stale, or
                another first save inserted the row concurrently.
        """
        row = (
            db.query(models.FlowGovernorPolicy)
            .filter(models.FlowGovernorPolicy.account_id == account_id)
            .populate_existing()
            .with_for_update()
            .first()
        )
        if actor is not None:
            from preloop.models.crud.flow_decisions import require_current_permission

            require_current_permission(db, actor, "edit_flows")
        current = int(row.revision) if row is not None else 0
        if expected_revision is not None and expected_revision != current:
            raise GovernorRevisionConflictError(current)
        if row is None:
            row = models.FlowGovernorPolicy(account_id=account_id, revision=0)
            db.add(row)
        row.enabled = enabled
        row.rules = list(rules)
        row.escalate_after_hours = escalate_after_hours
        row.revision = current + 1
        row.updated_by_user_id = (
            uuid.UUID(str(updated_by_user_id)) if updated_by_user_id else None
        )
        try:
            db.commit()
        except IntegrityError:
            # Two first saves raced: the other one inserted the row. The
            # caller read revision 0, which is now stale.
            db.rollback()
            winner = self.get_for_account(db, account_id=account_id)
            raise GovernorRevisionConflictError(
                int(winner.revision) if winner is not None else 0
            ) from None
        db.refresh(row)
        return row


crud_flow_governor_policy = CRUDFlowGovernorPolicy(models.FlowGovernorPolicy)


def participants(
    db: Session,
    user: models.User,
    *,
    search: str = "",
    held: bool = False,
    after: uuid.UUID | None = None,
    limit: int | None = None,
    execute: bool = False,
    count: bool = False,
    flow_id: uuid.UUID | None = None,
) -> Any:
    """Page and count the same visible participants, including the last live hold.

    Use the flow/start/id index to inspect just the newest execution per flow.
    Recheck optional per-resource run grants before the cursor or count.
    """
    from preloop.models.crud.flow_decisions import visible_ids
    from preloop.plugins import account_hooks

    flow, run = models.Flow, models.FlowExecution
    ids = visible_ids(db, user, governed=True)
    if execute and account_hooks.get_authorizer() is not None:
        context = account_hooks.AuthorizationContext(
            account_id=user.account_id, db=db, user=user
        )
        allowed = [
            f.id
            for f in db.scalars(
                select(flow).where(flow.id.in_(ids)).execution_options(yield_per=250)
            )
            if account_hooks.authorize(
                context, account_hooks.ACTION_FLOW_RUN, f
            ).allowed
        ]
        ids = allowed
    latest = (
        select(
            run.id.label("execution_id"),
            run.status,
            run.start_time,
            run.trigger_event_details["payload"]["precheck"].label("check_result"),
        )
        .where(run.flow_id == flow.id)
        .order_by(run.start_time.desc(), run.id.desc())
        .limit(1)
        .lateral()
    )
    active = and_(
        latest.c.status == "SKIPPED",
        latest.c.check_result["reason"].astext == "held",
        select(models.FlowGovernorPolicy.account_id)
        .where(
            models.FlowGovernorPolicy.account_id == user.account_id,
            models.FlowGovernorPolicy.enabled.is_(True),
        )
        .exists(),
    )
    query = (
        select(
            flow.id,
            flow.name,
            latest.c.execution_id,
            latest.c.start_time,
            latest.c.check_result,
            active.label("held"),
        )
        .select_from(flow)
        .outerjoin(latest, true())
        .where(flow.id.in_(ids))
    )
    if flow_id:
        query = query.where(flow.id == flow_id)
    if after:
        cursor = (
            select(flow.name, flow.id)
            .where(flow.id == after, flow.id.in_(ids))
            .correlate(None)
            .scalar_subquery()
        )
        query = query.where(tuple_(flow.name, flow.id) > cursor)
    if count:
        match = and_(
            active if held else true(),
            flow.name.icontains(search.strip(), autoescape=True),
        )
        totals = db.execute(
            query.with_only_columns(
                func.count().label("total"),
                func.count().filter(active).label("held"),
                func.count().filter(match).label("matched"),
            )
        ).one()
        return dict(totals._mapping)
    if held:
        query = query.where(active)
    if search.strip():
        query = query.where(flow.name.icontains(search.strip(), autoescape=True))
    return list(db.execute(query.order_by(flow.name, flow.id).limit(limit)))


def hold_details(row: Any, hours: int | None, now: datetime) -> dict[str, Any]:
    """Project one real hold and its stable Inbox identity when due."""
    if not row.held:
        return {}
    check = row.check_result
    try:
        start = datetime.fromisoformat(check.get("first_skipped_at") or "")
    except (ValueError, TypeError):
        start = row.start_time
    if start and not start.tzinfo:
        start = start.replace(tzinfo=UTC)
    due = hours and start and start <= now - timedelta(hours=hours)
    return {
        "execution_id": row.execution_id,
        "held_since": start,
        "governor": check["governor"]
        if isinstance(check.get("governor"), dict)
        else {},
        "inbox_id": f"governor-hold:{row.id}" if due else None,
    }


def hold_fingerprint(row: Any) -> str:
    """Match the original hold timestamp used by the classic attention page."""
    return str(row.check_result.get("first_skipped_at") or row.start_time.isoformat())


def participant_details(
    db: Session, user: models.User, rows: list[Any], hours: int | None, now: datetime
) -> list[dict[str, Any]]:
    """Hide the Inbox link if the matching live hold has been dismissed."""
    from preloop.models.crud.attention_dismissal import crud_attention_dismissal

    dismissed = (
        {
            row.item_id: row.fingerprint
            for row in crud_attention_dismissal.get_active_for_account(
                db, account_id=user.account_id, now=now
            )
        }
        if hours and any(row.held for row in rows)
        else {}
    )
    result = []
    for row in rows:
        details = hold_details(row, hours, now)
        if (item := details.get("inbox_id")) and dismissed.get(
            item
        ) == hold_fingerprint(row):
            details["inbox_id"] = None
        result.append({"flow_id": row.id, "flow_name": row.name, **details})
    return result


def evaluation_flows(
    db: Session, user: models.User, ids: list[uuid.UUID]
) -> list[models.Flow]:
    """Load just the current authorized page of definitions, preserving order."""
    rows = db.scalars(
        select(models.Flow).where(
            models.Flow.account_id == user.account_id, models.Flow.id.in_(ids)
        )
    )
    found = {row.id: row for row in rows}
    return [found[key] for key in ids if key in found]
