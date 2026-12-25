"""Account-scoped reads and monotonic writes of provider seat quota."""

from datetime import datetime
from hashlib import sha256
from typing import Any
from uuid import UUID

from sqlalchemy import DateTime, cast, delete, func, literal, or_, select, update
from sqlalchemy.dialects.postgresql import Insert, insert
from sqlalchemy.orm import Session

from preloop.models import models

Window = models.ProviderSeatQuotaWindow
Seat = models.ProviderSubscriptionSeat
_FIELDS = (
    "label",
    "used_percent",
    "resets_at",
    "window_minutes",
    "status",
    "scope_ref",
    "at_limit",
    "source",
    "observed_at",
)


def _bounded_identifier(value: str) -> str:
    """Preserve distinct oversized provider keys without truncating their prefix."""
    if len(value) <= 64:
        return value
    return "~" + sha256(value.encode("utf-8")).hexdigest()[:63]


def _upsert(db: Session, statement: Insert) -> int:
    """Accept an observation only when at least as recent as the stored window."""
    written = db.scalars(
        statement.on_conflict_do_update(
            constraint="uq_provider_seat_window",
            set_={
                **{k: statement.excluded[k] for k in _FIELDS},
                "updated_at": func.now(),
            },
            where=Window.observed_at <= statement.excluded.observed_at,
        ).returning(Window.window_key)
    )
    return len(written.all())


def _record_context(
    db: Session, account_id: UUID, seat_id: UUID, at: datetime, context: dict[str, Any]
) -> None:
    """Keep request attribution independently of identity lookup timestamps."""
    db.execute(
        update(Seat)
        .where(
            Seat.id == seat_id,
            Seat.account_id == account_id,
            or_(
                Seat.last_reading["observed_at"].astext.is_(None),
                cast(Seat.last_reading["observed_at"].astext, DateTime(timezone=True))
                <= at,
            ),
        )
        .values(last_seen_at=at, last_reading=context)
        .execution_options(synchronize_session="fetch")
    )


def record(
    db: Session,
    account_id: UUID,
    seat_id: UUID,
    windows: list[dict[str, Any]],
    source: models.QuotaSource,
    observed_at: datetime,
    *,
    model_id: UUID | None = None,
    user_id: UUID | None = None,
    agent_name: str | None = None,
    status: str | None = None,
    details: dict[str, Any] | None = None,
) -> bool:
    """Upsert reported windows and expire windows at the latest reading.

    Args:
        db: Session whose transaction the caller owns.
        account_id: Owning Preloop account.
        seat_id: Provider seat in that account.
        windows: Parsed windows from this observation.
        source: Origin of the readings.
        observed_at: Time the source observed the windows.
        model_id: Model serving the request, if any.
        user_id: User associated with the request, if known.
        agent_name: Agent associated with the request, if known.
        status: Overall provider verdict, when reported.
        details: Additional provider quota fields for the legacy response.

    Returns:
        Whether all incoming windows won the timestamp comparison.
    """
    if not windows:
        return False
    context = {
        "observed_at": observed_at.isoformat(),
        "source": source,
        "model_id": str(model_id) if model_id else None,
        "user_id": str(user_id) if user_id else None,
        "agent_name": agent_name[:255] if agent_name else None,
        "status": status,
        "details": details,
    }
    _record_context(db, account_id, seat_id, observed_at, context)
    values = []
    for window in sorted(windows, key=lambda w: w["key"]):
        reset = window.get("resets_at")
        values.append(
            {
                **{key: window.get(key) for key in _FIELDS},
                "account_id": account_id,
                "seat_id": seat_id,
                "window_key": _bounded_identifier(window["key"]),
                "label": window["label"][:64],
                "status": window["status"][:64] if window.get("status") else None,
                "scope_ref": _bounded_identifier(window["scope_ref"])
                if window.get("scope_ref")
                else None,
                "resets_at": datetime.fromisoformat(reset)
                if isinstance(reset, str)
                else reset,
                "source": source,
                "observed_at": observed_at,
            }
        )
    count = _upsert(db, insert(Window).values(values))
    db.execute(
        delete(Window)
        .where(
            Window.seat_id == seat_id,
            Window.account_id == account_id,
            # Use the newest reading clock even when an older response arrives late.
            Window.resets_at
            < select(
                cast(Seat.last_reading["observed_at"].astext, DateTime(timezone=True))
            )
            .where(Seat.id == seat_id, Seat.account_id == account_id)
            .scalar_subquery(),
        )
        .execution_options(synchronize_session=False)
    )
    return count == len(values)


def move_placeholder(
    db: Session,
    old: models.ProviderSubscriptionSeat,
    new: models.ProviderSubscriptionSeat,
) -> None:
    """Carry unresolved readings to their identified seat before orphan cleanup."""
    if old.account_id != new.account_id:
        raise ValueError("Both quota seats must belong to the same account")
    if not old.last_reading:
        return
    db.flush([new])
    _record_context(
        db,
        old.account_id,
        new.id,
        datetime.fromisoformat(old.last_reading["observed_at"]),
        old.last_reading,
    )
    columns = ["id", "account_id", "seat_id", "window_key", *_FIELDS]
    rows = (
        select(
            func.gen_random_uuid(),
            Window.account_id,
            literal(new.id),
            Window.window_key,
            *(getattr(Window, key) for key in _FIELDS),
        )
        .where(Window.seat_id == old.id, Window.account_id == new.account_id)
        .order_by(Window.window_key)
    )
    _upsert(db, insert(Window).from_select(columns, rows))
    db.execute(
        delete(Window).where(
            Window.account_id == new.account_id, Window.seat_id == old.id
        )
    )


def list_for_account(
    db: Session, account_id: UUID, *, seat_ids: list[UUID] | None = None
) -> dict[UUID, list[Window]]:
    """Load windows for every seat with one account-scoped query."""
    result: dict[UUID, list[Window]] = {}
    for window in db.scalars(
        select(Window)
        .where(Window.account_id == account_id)
        .where(Window.seat_id.in_(seat_ids) if seat_ids is not None else True)
        .order_by(Window.window_key)
        .execution_options(populate_existing=True)
    ):
        result.setdefault(window.seat_id, []).append(window)
    return result
