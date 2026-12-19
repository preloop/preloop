"""Serialize per-person model admissions across workers, threads and attempts."""

from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from preloop.models import models


def charged(
    db: Session, account_id: UUID, owner_id: UUID, now: datetime | None = None
) -> Decimal:
    """Return measured charges plus outstanding maxima for one UTC date."""
    ledger = models.AgentReservation
    day = (now or datetime.now(UTC)).astimezone(UTC).date()
    return db.scalar(
        select(func.sum(func.coalesce(ledger.measured, ledger.maximum))).filter_by(
            account_id=account_id, owner_user_id=owner_id, day=day
        )
    ) or Decimal(0)


def reserve(
    db: Session,
    row: models.FlowConversation,
    maximum: Decimal,
    *,
    now: datetime | None = None,
) -> UUID:
    """Persist an upper bound before provider dispatch or refuse the request."""
    if not maximum.is_finite() or maximum <= 0 or not row.execution_id:
        raise ValueError("Fix price before asking the Preloop agent.")
    owner = db.scalar(
        select(models.User.id)
        .filter_by(account_id=row.account_id, id=row.owner_user_id, is_active=True)
        .with_for_update()
    )
    if not owner:
        raise ValueError("The conversation owner is no longer active.")
    policy = db.scalar(
        select(models.AgentSettings)
        .filter_by(account_id=row.account_id, enabled=True, flow_id=row.flow_id)
        .with_for_update(read=True)
        .execution_options(populate_existing=True)
    )
    active = db.scalar(
        select(models.FlowConversation.id)
        .filter_by(
            account_id=row.account_id,
            id=row.id,
            owner_user_id=owner,
            flow_id=row.flow_id,
            execution_id=row.execution_id,
            end_requested=False,
        )
        .where(models.FlowConversation.state.in_(("starting", "working")))
        .with_for_update(read=True)
    )
    if not active:
        raise ValueError("This agent request is no longer authorized.")
    instant = (now or datetime.now(UTC)).astimezone(UTC)
    if (
        not policy
        or not policy.daily_usd
        or maximum + charged(db, row.account_id, row.owner_user_id, instant)
        > policy.daily_usd
    ):
        raise ValueError("This request would exceed your daily Preloop agent limit.")
    entry = models.AgentReservation(
        account_id=row.account_id,
        owner_user_id=row.owner_user_id,
        day=instant.date(),
        conversation_id=row.id,
        flow_id=row.flow_id,
        execution_id=row.execution_id,
        maximum=maximum,
    )
    db.add(entry)
    db.flush()
    key = entry.id
    db.commit()
    return key


def hosted_actual(
    db: Session, *, account_id: UUID, reservation_id: UUID
) -> Decimal | None:
    """Read only the confirmed USD charge for this exact hosted attempt."""
    return db.scalar(
        select(models.HostedSpendReservation.actual).filter_by(
            id=reservation_id, account_id=account_id, status="settled"
        )
    )


def settle(db: Session, key: UUID, measured: Decimal | None) -> None:
    """Unknown usage remains reserved until a trusted measurement is available."""
    if measured is None or not measured.is_finite() or measured < 0:
        return
    entry = db.scalar(
        select(models.AgentReservation)
        .filter_by(id=key)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if entry and entry.measured is None:
        entry.measured = measured
    db.commit()


def conversation_totals(
    db: Session, thread: models.FlowConversation
) -> tuple[Decimal, Decimal, int]:
    """Separate confirmed spend from unsettled upper bounds across all attempts."""
    ledger = models.AgentReservation
    measured, reserved, count = db.execute(
        select(
            func.sum(ledger.measured),
            func.sum(ledger.maximum).filter(ledger.measured.is_(None)),
            func.count(ledger.id),
        ).filter_by(
            account_id=thread.account_id,
            owner_user_id=thread.owner_user_id,
            conversation_id=thread.id,
            flow_id=thread.flow_id,
        )
    ).one()
    return measured or Decimal(0), reserved or Decimal(0), count
