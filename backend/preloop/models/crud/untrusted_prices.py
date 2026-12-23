"""Find the few stored costs that no spend total may add, without a scan per read.

The stored agent counters and the covering index sum every stored cost and know
neither its source nor its currency. Finding the exceptions
(:func:`untrusted_price_condition`) takes an index-only pass over the account's
traffic, which grows with the account. Current writers do not create such rows,
so each process remembers the ids it found, reads those rows again by primary
key, and looks only at the traffic that arrived since. A row that was repriced
or deleted is therefore corrected at once. A full pass runs once per
``FULL_PASS_EVERY``, for a row that lost its trusted price in place.
"""

from __future__ import annotations

import threading
from collections import OrderedDict
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Optional

from sqlalchemy import ARRAY, any_, bindparam, func, select
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Session

from preloop.models import models

from .api_usage import (
    exclude_customer_overhead_condition,
    gateway_action_condition,
    missing_price_condition,
    untrusted_price_condition,
)

ApiUsage = models.ApiUsage

#: How often a process looks at an account's whole history again.
FULL_PASS_EVERY = timedelta(hours=1)
#: Rows are stamped before they commit. Look back past the longest request.
OVERLAP = timedelta(minutes=15)
#: An account with more of these rows is read in full every time.
MAX_KEPT_IDS = 1000
#: Accounts remembered per process, the least recently read leaves first.
MAX_ACCOUNTS = 2000


@dataclass(frozen=True)
class _Known:
    """What one process knows about one account."""

    ids: frozenset[Any]
    full_pass_at: datetime
    checked_to: datetime


_known: OrderedDict[str, _Known] = OrderedDict()
_lock = threading.Lock()


def forget() -> None:
    """Drop everything this process remembers."""
    with _lock:
        _known.clear()


def _conditions(account_id: str) -> list[Any]:
    """Match the account's rows whose stored cost cannot be trusted.

    Preloop's own review and replay calls are left out, as they are in
    ``ix_api_usage_briefing_traffic``, which serves these conditions.
    """
    return [
        ApiUsage.account_id == account_id,
        gateway_action_condition(),
        exclude_customer_overhead_condition(),
        untrusted_price_condition(),
    ]


def _find(db: Session, account_id: str, since: Optional[datetime]) -> set[Any]:
    """Return up to ``MAX_KEPT_IDS + 1`` ids of such rows from ``since`` on.

    The inner read needs only columns of the index. The table is read for the
    moments it returns and for nothing else.
    """
    conditions = _conditions(account_id)
    if since is not None:
        conditions.append(ApiUsage.timestamp >= since)
    moments = (
        select(ApiUsage.timestamp)
        .where(*conditions)
        .distinct()
        .cte("untrusted_price_moments")
        .prefix_with("MATERIALIZED", dialect="postgresql")
    )
    rows = db.execute(
        select(ApiUsage.id)
        .join(moments, moments.c.timestamp == ApiUsage.timestamp)
        .where(*conditions)
        .limit(MAX_KEPT_IDS + 1)
    ).all()
    return {row.id for row in rows}


def _ids(db: Session, account_id: str) -> Optional[frozenset[Any]]:
    """Return the ids of such rows, or None when there are too many to keep."""
    now = datetime.now(UTC).replace(tzinfo=None)
    with _lock:
        known = _known.get(account_id)
    if known is not None and now - known.full_pass_at < FULL_PASS_EVERY:
        found = _find(db, account_id, known.checked_to - OVERLAP) | known.ids
        full_pass_at = known.full_pass_at
    else:
        found = _find(db, account_id, None)
        full_pass_at = now
    with _lock:
        if len(found) > MAX_KEPT_IDS:
            _known.pop(account_id, None)
            return None
        ids = frozenset(found)
        _known[account_id] = _Known(ids, full_pass_at, now)
        _known.move_to_end(account_id)
        while len(_known) > MAX_ACCOUNTS:
            _known.popitem(last=False)
    return ids


def untrusted_costs(
    db: Session,
    account_id: str,
    *,
    start_date: Optional[datetime] = None,
    end_date: Optional[datetime] = None,
) -> Iterable[Any]:
    """Sum untrusted costs per runtime principal and session.

    Args:
        db: Active database session.
        account_id: Account that owns the usage.
        start_date: Optional inclusive lower bound.
        end_date: Optional inclusive upper bound.

    Returns:
        Rows with ``runtime_principal_type``, ``runtime_principal_id``,
        ``runtime_session_id``, the summed ``cost``, and ``unpriced``: how many
        of the requests have billable tokens and so miss a price.
    """
    conditions = _conditions(account_id)
    ids = _ids(db, account_id)
    if ids is not None:
        if not ids:
            return []
        conditions.append(
            ApiUsage.id
            == any_(
                bindparam(None, value=list(ids), type_=ARRAY(PG_UUID(as_uuid=True)))
            )
        )
    if start_date:
        conditions.append(ApiUsage.timestamp >= start_date)
    if end_date:
        conditions.append(ApiUsage.timestamp <= end_date)
    source = (
        ApiUsage.runtime_principal_type,
        ApiUsage.runtime_principal_id,
        ApiUsage.runtime_session_id,
    )
    return db.execute(
        select(
            *source,
            func.sum(ApiUsage.estimated_cost).label("cost"),
            func.count().filter(missing_price_condition()).label("unpriced"),
        )
        .where(*conditions)
        .group_by(*source)
    ).all()
