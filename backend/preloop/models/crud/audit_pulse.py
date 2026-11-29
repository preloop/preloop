"""Bucketed audit counts for the Overview pulse band.

One account, one window, a fixed number of buckets. Every query here is
bounded twice: by ``account_id`` plus a ``timestamp`` range, which
``ix_audit_log_account_timestamp`` serves (its ``INCLUDE (action, status)``
makes the bucket counts an index-only scan), and by a ``LIMIT`` on anything
that returns rows rather than counts.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, List, Optional, Sequence

from sqlalchemy import Integer, and_, case, cast, func, literal, or_, select
from sqlalchemy.orm import Session

from ..models.audit_log import AuditLog
from ..models.flow import Flow
from ..models.managed_agent import ManagedAgent
from .audit_log import GROUP_CHILD_ACTIONS

# Row statuses that mean a call failed or was refused. They are the Overview
# exception outcomes (``failed``, ``upstream_error``, ``deny``,
# ``budget_denied``) plus the spellings other writers use for the same fact.
PULSE_FAILURE_STATUSES = (
    "failed",
    "failure",
    "error",
    "upstream_error",
    "deny",
    "denied",
    "budget_denied",
)
# A standalone policy denial is written with the decision in ``details``, and
# its row status is not a failure word, so the action itself counts.
PULSE_FAILURE_ACTIONS = ("policy_deny",)

# How far before the window an error type must be absent to count as new.
ERROR_TYPE_LOOKBACK = timedelta(days=30)
# Upper bounds on rows read for the markers. A burst of distinct error codes
# or a bulk import of agents still returns one small response.
MAX_ERROR_TYPE_CANDIDATES = 50
MAX_MARKERS = 24


@dataclass(frozen=True)
class PulseMarker:
    """A source seen for the first time inside the window.

    Attributes:
        kind: ``agent``, ``device``, ``flow`` or ``error_type``.
        key: Stable identifier of the source (id, hostname or error code).
        label: What the console prints next to the marker.
        first_seen: When the source first appeared (naive UTC).
    """

    kind: str
    key: str
    label: str
    first_seen: datetime


def _failure_condition() -> Any:
    return or_(
        AuditLog.status.in_(PULSE_FAILURE_STATUSES),
        AuditLog.action.in_(PULSE_FAILURE_ACTIONS),
    )


def _error_key() -> Any:
    # A gateway failure names its error in ``error_type``, a refusal in
    # ``reason_code`` and an upstream failure in ``error_code``. Rows that
    # carry none of them are grouped by what failed instead.
    details = AuditLog.details
    return func.coalesce(
        details["error_code"].astext,
        details["error_type"].astext,
        details["reason_code"].astext,
        case(
            (AuditLog.action.in_(PULSE_FAILURE_ACTIONS), literal("denied by policy")),
            else_=AuditLog.action + literal(":") + AuditLog.status,
        ),
    )


class CRUDAuditPulse:
    """Read-only aggregates over ``audit_log`` for the pulse band."""

    def bucket_counts(
        self,
        db: Session,
        *,
        account_id: Any,
        start: datetime,
        bucket_seconds: int,
        bucket_count: int,
    ) -> List[tuple[int, int]]:
        """Count events and failures per bucket.

        Child rows of a grouped event (the policy allow, the approval
        lifecycle) are not counted as events of their own: the Audit page
        shows them inside their tool call, and counting them would double a
        burst of approved calls. Allowed permission checks are not counted
        either: the console writes one per request it makes.

        Args:
            db: Database session.
            account_id: Account whose rows are counted.
            start: Window start (naive UTC), aligned to a bucket boundary.
            bucket_seconds: Width of one bucket.
            bucket_count: Number of buckets in the window.

        Returns:
            ``bucket_count`` pairs of (events, failures), oldest first.
        """
        end = start + timedelta(seconds=bucket_seconds * bucket_count)
        index = cast(
            func.floor(
                func.extract("epoch", AuditLog.timestamp - start) / bucket_seconds
            ),
            Integer,
        ).label("bucket")
        is_event = and_(
            AuditLog.action.notin_(GROUP_CHILD_ACTIONS),
            # Every permissioned request writes an allowed check; that is the
            # console reading, not activity. A denied check is a denial.
            or_(
                AuditLog.action != "permission_check",
                AuditLog.status != "success",
            ),
        )
        stmt = (
            select(
                index,
                func.count().filter(is_event),
                func.count().filter(_failure_condition()),
            )
            .where(
                AuditLog.account_id == account_id,
                AuditLog.timestamp >= start,
                AuditLog.timestamp < end,
            )
            .group_by(index)
        )
        counts = [(0, 0)] * bucket_count
        for bucket, events, failures in db.execute(stmt):
            if bucket is not None and 0 <= bucket < bucket_count:
                counts[bucket] = (int(events or 0), int(failures or 0))
        return counts

    def new_error_types(
        self, db: Session, *, account_id: Any, start: datetime, end: datetime
    ) -> List[PulseMarker]:
        """Failure kinds that first appear in the window.

        A kind is new when no failure row with the same key exists in the
        :data:`ERROR_TYPE_LOOKBACK` before ``start``. Both reads are failure
        rows of one account in a bounded time range.

        Args:
            db: Database session.
            account_id: Account to read.
            start: Window start (naive UTC).
            end: Window end (naive UTC, exclusive).

        Returns:
            Markers ordered by first appearance.
        """
        key = _error_key().label("key")
        in_window = (
            select(key, func.min(AuditLog.timestamp).label("first_seen"))
            .where(
                AuditLog.account_id == account_id,
                AuditLog.timestamp >= start,
                AuditLog.timestamp < end,
                _failure_condition(),
            )
            .group_by(key)
            .order_by(func.min(AuditLog.timestamp))
            .limit(MAX_ERROR_TYPE_CANDIDATES)
        )
        candidates = {row.key: row.first_seen for row in db.execute(in_window)}
        candidates.pop(None, None)
        if not candidates:
            return []
        prior_key = _error_key()
        seen_before = {
            value
            for (value,) in db.execute(
                select(prior_key)
                .where(
                    AuditLog.account_id == account_id,
                    AuditLog.timestamp >= start - ERROR_TYPE_LOOKBACK,
                    AuditLog.timestamp < start,
                    _failure_condition(),
                    prior_key.in_(list(candidates)),
                )
                .distinct()
            )
        }
        return [
            PulseMarker(
                kind="error_type",
                key=str(name),
                label=str(name),
                first_seen=first_seen,
            )
            for name, first_seen in sorted(candidates.items(), key=lambda kv: kv[1])
            if name not in seen_before
        ]

    def new_agents_and_devices(
        self, db: Session, *, account_id: Any, start: datetime, end: datetime
    ) -> List[PulseMarker]:
        """Agents created in the window, and hosts first enrolled in it.

        A device is a hostname an agent enrolled from; it is new when the
        earliest agent of the account on that hostname was created in the
        window.

        Args:
            db: Database session.
            account_id: Account to read.
            start: Window start (naive UTC).
            end: Window end (naive UTC, exclusive).

        Returns:
            Agent markers, then device markers, each by first appearance.
        """
        agents: Sequence[Any] = db.execute(
            select(ManagedAgent.id, ManagedAgent.display_name, ManagedAgent.created_at)
            .where(
                ManagedAgent.account_id == account_id,
                ManagedAgent.created_at >= start,
                ManagedAgent.created_at < end,
            )
            .order_by(ManagedAgent.created_at)
            .limit(MAX_MARKERS)
        ).all()
        markers = [
            PulseMarker(kind="agent", key=str(agent_id), label=name, first_seen=created)
            for agent_id, name, created in agents
        ]
        first_on_host = func.min(ManagedAgent.created_at)
        hosts: Sequence[Any] = db.execute(
            select(ManagedAgent.enrollment_hostname, first_on_host)
            .where(
                ManagedAgent.account_id == account_id,
                ManagedAgent.enrollment_hostname.isnot(None),
                ManagedAgent.created_at < end,
            )
            .group_by(ManagedAgent.enrollment_hostname)
            .having(first_on_host >= start)
            .order_by(first_on_host)
            .limit(MAX_MARKERS)
        ).all()
        markers.extend(
            PulseMarker(kind="device", key=host, label=host, first_seen=created)
            for host, created in hosts
            if host
        )
        return markers

    def new_flows(
        self, db: Session, *, account_id: Any, start: datetime, end: datetime
    ) -> List[PulseMarker]:
        """Flows of the account created in the window.

        Args:
            db: Database session.
            account_id: Account to read.
            start: Window start (naive UTC).
            end: Window end (naive UTC, exclusive).

        Returns:
            Flow markers by creation time.
        """
        rows: Sequence[Any] = db.execute(
            select(Flow.id, Flow.name, Flow.created_at)
            .where(
                and_(
                    Flow.account_id == account_id,
                    Flow.created_at >= start,
                    Flow.created_at < end,
                )
            )
            .order_by(Flow.created_at)
            .limit(MAX_MARKERS)
        ).all()
        return [
            PulseMarker(kind="flow", key=str(fid), label=name, first_seen=created)
            for fid, name, created in rows
        ]

    def markers(
        self,
        db: Session,
        *,
        account_id: Any,
        start: datetime,
        end: datetime,
        limit: Optional[int] = None,
    ) -> List[PulseMarker]:
        """Every new source in the window, by first appearance.

        Args:
            db: Database session.
            account_id: Account to read.
            start: Window start (naive UTC).
            end: Window end (naive UTC, exclusive).
            limit: Maximum markers returned; defaults to :data:`MAX_MARKERS`.

        Returns:
            Markers of every kind, oldest first.
        """
        found = [
            *self.new_error_types(db, account_id=account_id, start=start, end=end),
            *self.new_agents_and_devices(
                db, account_id=account_id, start=start, end=end
            ),
            *self.new_flows(db, account_id=account_id, start=start, end=end),
        ]
        found.sort(key=lambda marker: marker.first_seen)
        return found[: limit or MAX_MARKERS]


crud_audit_pulse = CRUDAuditPulse()
