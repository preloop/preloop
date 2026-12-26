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


SPENT = "This request would exceed your daily Preloop agent limit."
# Nothing more was spent. Earlier requests still hold their worst case.
RESERVED = (
    "Requests still in progress are holding the rest of your daily Preloop "
    "agent limit. Nothing more was spent. Try again when they finish."
)


def day_totals(
    db: Session, account_id: UUID, owner_id: UUID, now: datetime | None = None
) -> tuple[Decimal, Decimal]:
    """Return confirmed spend and outstanding reservations for one UTC date."""
    ledger = models.AgentReservation
    day = (now or datetime.now(UTC)).astimezone(UTC).date()
    measured, reserved = db.execute(
        select(
            func.sum(ledger.measured),
            func.sum(ledger.maximum).filter(ledger.measured.is_(None)),
        ).filter_by(account_id=account_id, owner_user_id=owner_id, day=day)
    ).one()
    return measured or Decimal(0), reserved or Decimal(0)


def _refusal(
    db: Session,
    account_id: UUID,
    owner_id: UUID,
    cap: Decimal,
    maximum: Decimal,
    instant: datetime,
) -> str | None:
    """Say why a request does not fit, telling a reservation from spend."""
    measured, reserved = day_totals(db, account_id, owner_id, instant)
    if maximum + measured + reserved <= cap:
        return None
    return RESERVED if reserved and maximum + measured <= cap else SPENT


def reserve_reading(
    db: Session,
    *,
    account_id: UUID,
    owner_id: UUID,
    flow_id: UUID,
    conversation_id: UUID,
    maximum: Decimal,
    now: datetime | None = None,
) -> UUID:
    """Reserve the request that reads a message, before its run exists.

    It is charged to the person's day like any other request. The caller has
    already checked admission; the amount is checked again under the lock.

    Raises:
        ValueError: The price is unusable, access changed or the day is full.
    """
    if not maximum.is_finite() or maximum <= 0:
        raise ValueError("Fix price before asking the Preloop agent.")
    owner = db.scalar(
        select(models.User.id)
        .filter_by(account_id=account_id, id=owner_id, is_active=True)
        .with_for_update()
    )
    if not owner:
        raise ValueError("The conversation owner is no longer active.")
    policy = db.scalar(
        select(models.AgentSettings)
        .filter_by(account_id=account_id, enabled=True, flow_id=flow_id)
        .with_for_update(read=True)
        .execution_options(populate_existing=True)
    )
    instant = (now or datetime.now(UTC)).astimezone(UTC)
    if not policy or not policy.daily_usd:
        raise ValueError(SPENT)
    refusal = _refusal(db, account_id, owner_id, policy.daily_usd, maximum, instant)
    if refusal:
        raise ValueError(refusal)
    entry = models.AgentReservation(
        account_id=account_id,
        owner_user_id=owner_id,
        day=instant.date(),
        conversation_id=conversation_id,
        flow_id=flow_id,
        execution_id=None,
        maximum=maximum,
    )
    db.add(entry)
    db.flush()
    key = entry.id
    db.commit()
    return key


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
    if not policy or not policy.daily_usd:
        raise ValueError(SPENT)
    refusal = _refusal(
        db, row.account_id, row.owner_user_id, policy.daily_usd, maximum, instant
    )
    if refusal:
        raise ValueError(refusal)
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
