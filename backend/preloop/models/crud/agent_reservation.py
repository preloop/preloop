"""Serialize per-person model admissions across workers, threads and attempts.

A hold ends with its request: the gateway settles it on every exit. One whose
gateway process died is never settled, so it stops counting on its own after
``HOLD_SECONDS``. The gateway ends every such request before that.
"""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID

from sqlalchemy import ColumnElement, func, select
from sqlalchemy.orm import Session

from preloop.models import models

#: How long an unsettled hold counts. It must exceed the longest agent request
#: (``AGENT_REQUEST_SECONDS`` plus one ``AGENT_UPSTREAM_SECONDS`` read).
HOLD_SECONDS = 600

SPENT = "This request would exceed your daily Preloop agent limit."
# Nothing more was spent. Earlier requests still hold their worst case.
RESERVED = (
    "Requests still in progress are holding the rest of your daily Preloop "
    "agent limit. Nothing more was spent. Try again when they finish."
)


class AgentDayFullError(ValueError):
    """What was spent today leaves no room for this request until midnight UTC."""


class AgentDayHeldError(ValueError):
    """Only requests still in progress stand in the way of this one."""


def _live_hold() -> ColumnElement[bool]:
    """An unsettled hold that its request can still be using."""
    ledger = models.AgentReservation
    return ledger.measured.is_(None) & (
        ledger.created_at > func.now() - timedelta(seconds=HOLD_SECONDS)
    )


def day_totals(
    db: Session, account_id: UUID, owner_id: UUID, now: datetime | None = None
) -> tuple[Decimal, Decimal]:
    """Return settled charges and live holds for one UTC date, separately."""
    ledger = models.AgentReservation
    day = (now or datetime.now(UTC)).astimezone(UTC).date()
    spent, held = db.execute(
        select(
            func.sum(ledger.measured), func.sum(ledger.maximum).filter(_live_hold())
        ).filter_by(account_id=account_id, owner_user_id=owner_id, day=day)
    ).one()
    return spent or Decimal(0), held or Decimal(0)


def charged(
    db: Session, account_id: UUID, owner_id: UUID, now: datetime | None = None
) -> Decimal:
    """Return settled charges plus live holds for one UTC date."""
    return sum(day_totals(db, account_id, owner_id, now), Decimal(0))


def _require_room(
    policy: models.AgentSettings | None, maximum: Decimal, spent: Decimal, held: Decimal
) -> None:
    """Refuse an amount that does not fit, telling a hold from spend."""
    if not policy or not policy.daily_usd or maximum + spent > policy.daily_usd:
        raise AgentDayFullError(SPENT)
    if maximum + spent + held > policy.daily_usd:
        raise AgentDayHeldError(RESERVED)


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
        AgentDayFullError: Today's spending leaves no room for the request.
        AgentDayHeldError: Only live holds leave no room for it.
        ValueError: The price is unusable or access changed.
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
    _require_room(policy, maximum, *day_totals(db, account_id, owner_id, instant))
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
    extend: UUID | None = None,
) -> UUID:
    """Persist an upper bound before provider dispatch or refuse the request.

    Args:
        db: Database session.
        row: The conversation the request belongs to.
        maximum: The most this request can cost.
        now: Admission time, which selects the UTC day.
        extend: A hold not dispatched yet, to raise instead of opening another.

    Returns:
        The hold's id.

    Raises:
        AgentDayFullError: Today's spending leaves no room for the request.
        AgentDayHeldError: Only live holds leave no room for it.
        ValueError: The request has no valid bound or is not authorized.
    """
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
    spent, held = day_totals(db, row.account_id, row.owner_user_id, instant)
    current = (
        db.scalar(
            select(models.AgentReservation).filter_by(
                id=extend, conversation_id=row.id, day=instant.date(), measured=None
            )
        )
        if extend
        else None
    )
    if current:
        # The owner lock above serializes this with every other admission.
        held = max(Decimal(0), held - current.maximum)
    _require_room(policy, maximum, spent, held)
    if current:
        current.maximum = max(current.maximum, maximum)
        db.commit()
        return current.id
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


def settle(
    db: Session, key: UUID, measured: Decimal | None, *, unknown: bool = False
) -> None:
    """End a hold once, at what its request was charged.

    Args:
        db: Database session.
        key: The hold.
        measured: The confirmed charge, zero when nothing was sent.
        unknown: The provider may have charged an amount nobody can confirm.
            The hold's own bound is then the only amount that cannot be low.
    """
    if not unknown and (measured is None or not measured.is_finite() or measured < 0):
        return
    entry = db.scalar(
        select(models.AgentReservation)
        .filter_by(id=key)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if entry and entry.measured is None:
        entry.measured = entry.maximum if unknown else measured
    db.commit()


def last_maximum(db: Session, thread: models.FlowConversation) -> Decimal | None:
    """Return what the latest request of a conversation was bounded by.

    The days since it started bound the read. A conversation that goes on
    after midnight still sends its earlier turns.
    """
    ledger = models.AgentReservation
    return db.scalar(
        select(ledger.maximum)
        .filter_by(
            account_id=thread.account_id,
            owner_user_id=thread.owner_user_id,
            conversation_id=thread.id,
        )
        .where(
            ledger.day >= thread.created_at.date(),
            ledger.execution_id.is_not(None),
        )
        .order_by(ledger.created_at.desc())
        .limit(1)
    )


def conversation_totals(
    db: Session, thread: models.FlowConversation
) -> tuple[Decimal, Decimal, int]:
    """Separate settled spend from live upper bounds across all attempts."""
    ledger = models.AgentReservation
    measured, reserved, count = db.execute(
        select(
            func.sum(ledger.measured),
            func.sum(ledger.maximum).filter(_live_hold()),
            func.count(ledger.id),
        ).filter_by(
            account_id=thread.account_id,
            owner_user_id=thread.owner_user_id,
            conversation_id=thread.id,
            flow_id=thread.flow_id,
        )
    ).one()
    return measured or Decimal(0), reserved or Decimal(0), count
