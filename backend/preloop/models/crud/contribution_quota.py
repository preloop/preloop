"""Atomic reservation and settlement of the account's Cloud allowance."""

from datetime import date, timedelta
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from preloop.models import models

Bucket = models.ContributionQuota


def balance(
    db: Session, account_id: UUID, month: date, cap: int | None
) -> dict[str, int | str | None]:
    """Read an unreserved quote. Unknown entitlement never implies unlimited use."""
    bucket = db.scalar(
        select(Bucket)
        .filter_by(account_id=account_id, month=month)
        .execution_options(populate_existing=True)
    )
    used, reserved = (bucket.used, bucket.reserved) if bucket else (0, 0)
    return dict(
        month=month.isoformat(),
        reset=(month + timedelta(days=32)).replace(day=1).isoformat(),
        cap=cap,
        used=used,
        reserved=reserved,
        remaining=max(0, cap - used - reserved) if cap is not None else None,
    )


def reserve(db: Session, account_id: UUID, month: date, cap: int) -> bool:
    """Spend the last free slot at most once, even on first bucket creation."""
    if cap <= 0:
        return False
    statement = insert(Bucket).values(
        account_id=account_id, month=month, used=0, reserved=1
    )
    result = db.scalar(
        statement.on_conflict_do_update(
            constraint="uq_contribution_month",
            set_={"reserved": Bucket.reserved + 1},
            where=Bucket.used + Bucket.reserved < cap,
        ).returning(Bucket.id)
    )
    return result is not None


def settle(db: Session, row: models.Contribution, *, started: bool) -> None:
    """Consume or release under the locked request in the original month."""
    if row.status != "reserved" or row.review["funding"]["mode"] != "cloud":
        return
    month = date.fromisoformat(row.review["funding"]["month"])
    bucket = db.scalars(
        select(Bucket)
        .filter_by(account_id=row.account_id, month=month)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).one()
    bucket.reserved -= 1
    if started:
        bucket.used += 1
    db.flush()
