"""Persist subscription history promises without shortening existing retention."""

from __future__ import annotations

from copy import deepcopy
from collections.abc import Sequence
from typing import Any

from sqlalchemy import inspect, select
from sqlalchemy.orm import Session

from preloop.models import models

HISTORY_RETENTION_KEY = "subscription_history_retention_days"

#: Plan feature key for the READ-TIME analytics window, in days. It is not a
#: storage promise and never reaches the purger: a plan may show less history
#: than it stores (the Free plan does), but no plan may show more than
#: ``retention_days`` keeps. Physical deletion follows ``retention_days``
#: alone, which is why :func:`analytics_plan_retention` below does not read
#: this key.
ANALYTICS_WINDOW_KEY = "analytics_window_days"


def preserve_history_retention(
    db: Session, *, account_id: Any, days: int | None
) -> None:
    """Raise the stored history floor in the caller's account transaction.

    Call before replacing subscription terms, for both old and new plans.
    ``-1`` preserves unlimited history. This never commits or lowers a promise.
    """
    if days is None or isinstance(days, bool) or (days != -1 and days <= 0):
        return
    # Select scalar metadata so an already-loaded Account cannot supply a stale
    # value after we acquire the lock. Do not autoflush a stale pending JSON
    # replacement before acquiring that lock.
    with db.no_autoflush:
        row = db.execute(
            select(
                models.Account.meta_data,
                models.Account.subscription_history_retention_days,
            )
            .where(models.Account.id == account_id)
            .with_for_update()
        ).one_or_none()
        if row is None:
            raise ValueError("Account not found")
        account = db.get(models.Account, account_id)
        meta = deepcopy(row[0] or {})
        history = inspect(account).attrs.meta_data.history
        if history.has_changes():
            # Preserve the caller's explicitly changed unrelated metadata keys;
            # do not copy stale unchanged keys back over concurrent updates.
            before = (history.deleted[0] if history.deleted else {}) or {}
            desired = account.meta_data or {}
            for key in before.keys() | desired.keys():
                if key == HISTORY_RETENTION_KEY or before.get(key) == desired.get(key):
                    continue
                if key in desired:
                    meta[key] = deepcopy(desired[key])
                else:
                    meta.pop(key, None)
    previous = longest_history_promise(row[1], meta.get(HISTORY_RETENTION_KEY))
    retained = longest_history_promise(previous, days)
    meta[HISTORY_RETENTION_KEY] = retained
    # Write the dedicated field even if the compatibility mirror was correct.
    account.subscription_history_retention_days = retained
    account.meta_data = meta
    db.add(account)
    db.flush()


def longest_history_promise(*values: Any) -> int:
    """Combine valid promises, with unlimited dominating every finite value."""
    valid = [value for value in values if type(value) is int and value >= -1]
    return -1 if -1 in valid else max([0, *valid])


def analytics_read_window(features: dict[str, Any] | None) -> int | None:
    """Days of analytics a plan SHOWS, which may be fewer than it stores.

    ``analytics_window_days`` when the plan states one, otherwise the plan's
    retention promise, so a plan that says nothing shows everything it keeps.
    Read-time only: callers use it to bound a query, never to delete a row.

    Args:
        features: A plan's feature map, or None.

    Returns:
        Days, ``-1`` for unlimited, or None when the plan states neither.
    """
    days = (features or {}).get(ANALYTICS_WINDOW_KEY)
    if type(days) is int and (days == -1 or days > 0):
        return days
    return analytics_plan_retention(features)


def analytics_plan_retention(features: dict[str, Any] | None) -> int | None:
    """Prefer explicit analytics terms, retaining the legacy audit-only fallback.

    Older plans expressed their history promise only through the audit field.
    When analytics is explicit, audit storage is a separate policy and cannot
    make analytics unlimited. Already materialized account floors are never
    reinterpreted or reduced by this helper.

    This is the STORAGE promise, and the purger's only input. A plan's
    read-time window (``analytics_window_days``, see
    :func:`analytics_read_window`) is deliberately invisible here: a shorter
    window must never shorten what is kept.
    """
    values = features or {}
    key = (
        "retention_days" if "retention_days" in values else "audit_logs_retention_days"
    )
    days = values.get(key)
    return days if type(days) is int and (days == -1 or days > 0) else None


def subscription_history_retention(db: Session, *, account_id: Any) -> int:
    """Read persisted plan promises for a standalone purge without EE hooks.

    Include historical subscription rows conservatively. A canceled contract
    must not silently shorten the retention already promised for its records.
    The monotonic account metadata also covers in-place plan replacements.
    """
    features = (
        db.execute(
            select(models.Plan.features)
            .join(models.Subscription, models.Subscription.plan_id == models.Plan.id)
            .where(models.Subscription.account_id == account_id)
        )
        .scalars()
        .all()
    )
    return longest_history_promise(
        *(analytics_plan_retention(value) for value in features)
    )


def lock_accounts_for_expiry(
    db: Session, account_ids: Sequence[Any]
) -> dict[Any, models.Account]:
    """Lock several accounts against hold and policy changes, and read them fresh.

    Weaker than :func:`lock_account_for_retention`: it conflicts with that lock
    and with updates of the account, but not with the lock an insert takes on
    the account it refers to. The caller sets ``lock_timeout``.
    """
    rows = db.execute(
        select(models.Account)
        .where(models.Account.id.in_(account_ids))
        .order_by(models.Account.id)
        .with_for_update(key_share=True)
        .execution_options(populate_existing=True)
    ).scalars()
    return {row.id: row for row in rows}


def lock_account_for_retention(
    db: Session, *, account_id: Any, skip_locked: bool = True
) -> models.Account | None:
    """Read fresh account policy under a bounded lock for one purge transaction.

    The purge owns its session and enters with no pending writes. Skip accounts
    being changed rather than waiting on a billing/configuration transaction.
    Hold writes pass ``skip_locked=False`` so they wait; the purge then skips
    that account for the current batch. Account-first ordering matches billing
    reconciliation and promise updates.
    """
    with db.no_autoflush:
        return db.execute(
            select(models.Account)
            .where(models.Account.id == account_id)
            .with_for_update(skip_locked=skip_locked)
            .execution_options(populate_existing=True)
        ).scalar_one_or_none()
