"""Audit events and failures per time bucket, for the Overview histograms.

One account, one window, one bucket size. The read is bounded by
``account_id`` plus a ``timestamp`` range, which
``ix_audit_log_account_timestamp`` serves; its ``INCLUDE (action, status)``
makes the count an index-only scan.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Literal, Tuple

from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session

from ..models.audit_log import AuditLog
from .audit_log import GROUP_CHILD_ACTIONS

Granularity = Literal["hour", "day", "month"]

# The outcomes the Overview "Failures and denials" card counts, so the
# histogram and the card's total agree. Other spellings ("denied" on a
# permission check, "error" on an auth event) are not part of that card.
EXCEPTION_OUTCOMES = ("failed", "upstream_error", "deny", "budget_denied")
FAILURE_STATUSES = EXCEPTION_OUTCOMES
# A standalone policy denial carries the decision in ``details``; its status
# is not a failure word, so the action itself counts.
FAILURE_ACTIONS = ("policy_deny",)

# Upper bound on buckets in one response: a year of days, or 15 days of hours.
MAX_BUCKETS = 400


def bucket_floor(moment: datetime, granularity: Granularity) -> datetime:
    """Start of the UTC bucket holding ``moment``, as naive UTC.

    Args:
        moment: Any datetime; an aware value is converted to UTC first.
        granularity: Bucket size.

    Returns:
        The bucket start, naive UTC.
    """
    if moment.tzinfo is not None:
        moment = moment.astimezone(timezone.utc).replace(tzinfo=None)
    out = moment.replace(minute=0, second=0, microsecond=0)
    if granularity == "hour":
        return out
    out = out.replace(hour=0)
    if granularity == "day":
        return out
    return out.replace(day=1)


def next_bucket(start: datetime, granularity: Granularity) -> datetime:
    """The bucket start after ``start``.

    Args:
        start: A bucket start.
        granularity: Bucket size.

    Returns:
        The following bucket start.
    """
    if granularity == "hour":
        return start + timedelta(hours=1)
    if granularity == "day":
        return start + timedelta(days=1)
    if start.month == 12:
        return start.replace(year=start.year + 1, month=1)
    return start.replace(month=start.month + 1)


def bucket_starts(
    start: datetime, end: datetime, granularity: Granularity
) -> List[datetime]:
    """Every bucket start from the one holding ``start`` up to ``end``.

    Args:
        start: Window start (naive UTC).
        end: Window end, exclusive (naive UTC).
        granularity: Bucket size.

    Returns:
        Bucket starts, oldest first; at most ``MAX_BUCKETS + 1`` of them, so
        a longer list means the window is too wide.
    """
    out: List[datetime] = []
    cursor = bucket_floor(start, granularity)
    # Stop one past the cap: the caller only needs to know it is exceeded,
    # and a window of centuries in hours would otherwise build millions.
    while cursor < end and len(out) <= MAX_BUCKETS:
        out.append(cursor)
        try:
            cursor = next_bucket(cursor, granularity)
        except (OverflowError, ValueError):
            # The bucket after the last representable one (year 9999).
            break
    return out


class CRUDAuditHistogram:
    """Read-only per-bucket counts over ``audit_log``."""

    def bucket_counts(
        self,
        db: Session,
        *,
        account_id: Any,
        start: datetime,
        end: datetime,
        granularity: Granularity,
    ) -> Dict[datetime, Tuple[int, int]]:
        """Count events and failures per bucket.

        Child rows of a grouped event (the policy allow, the approval
        lifecycle) are not events of their own: the Audit page shows them
        inside their tool call. Allowed permission checks are not counted
        either: the console writes one per request it makes.

        Args:
            db: Database session.
            account_id: Account whose rows are counted.
            start: Window start (naive UTC).
            end: Window end, exclusive (naive UTC).
            granularity: Bucket size.

        Returns:
            (events, failures) by bucket start (naive UTC), for the buckets
            that have rows.
        """
        bucket = func.date_trunc(granularity, AuditLog.timestamp).label("bucket")
        is_event = and_(
            AuditLog.action.notin_(GROUP_CHILD_ACTIONS),
            or_(
                AuditLog.action != "permission_check",
                AuditLog.status != "success",
            ),
        )
        is_failure = or_(
            AuditLog.status.in_(FAILURE_STATUSES),
            AuditLog.action.in_(FAILURE_ACTIONS),
        )
        stmt = (
            select(
                bucket,
                func.count().filter(is_event),
                func.count().filter(is_failure),
            )
            .where(
                AuditLog.account_id == account_id,
                AuditLog.timestamp >= start,
                AuditLog.timestamp < end,
            )
            .group_by(bucket)
        )
        counts: Dict[datetime, Tuple[int, int]] = {}
        for when, events, failures in db.execute(stmt):
            if when is None:
                continue
            key = bucket_floor(when, granularity)
            counts[key] = (int(events or 0), int(failures or 0))
        return counts


crud_audit_histogram = CRUDAuditHistogram()
