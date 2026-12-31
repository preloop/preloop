"""One durable, coalescing Linear webhook request per tracker."""

from collections.abc import Iterator
from contextlib import contextmanager
from hashlib import sha256
from time import time
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session, load_only

from preloop.models import models

KEY = "linear_refresh"
MIN_GAP = 60
DISPATCH_LEASE = 120


def _save(tracker: models.Tracker, state: dict[str, Any]) -> None:
    """Replace only the reserved metadata on a locked tracker."""
    tracker.meta_data = {**(tracker.meta_data or {}), KEY: state}


@contextmanager
def _edit(db: Session, tracker_id: UUID) -> Iterator[dict[str, Any] | None]:
    """Serialize short state transitions, refreshing any stale identity map."""
    tracker = db.get(
        models.Tracker, tracker_id, populate_existing=True, with_for_update=True
    )
    if (
        not tracker
        or tracker.tracker_type != "linear"
        or tracker.is_deleted
        or not tracker.is_active
    ):
        yield None
    else:
        state = dict((tracker.meta_data or {}).get(KEY) or {})
        yield state
        _save(tracker, state)
    db.commit()


def enqueue(db: Session, tracker_id: UUID, team: str | None) -> None:
    """Merge a signed wake-up. Mixed or unknown teams need a full scoped scan."""
    with _edit(db, tracker_id) as state:
        if state is not None:
            if state.get("pending") and state.get("team") != team:
                team = None
            state.update(pending=uuid4().hex, team=team)
            state.setdefault("due", 0)


def defer(db: Session, tracker_id: UUID, seconds: float) -> None:
    """Preserve the longest reported quota pause, even without pending work."""
    with _edit(db, tracker_id) as state:
        if state is not None:
            state["due"] = max(state.get("due", 0), time() + seconds)


def _lock_key(tracker_id: UUID) -> int:
    """Use a stable namespaced signed bigint for the per-tracker scan lock."""
    digest = sha256(f"linear-refresh:{tracker_id}".encode()).digest()
    return int.from_bytes(digest[:8], "big", signed=True)


def claim_due(db: Session) -> list[str]:
    """Reserve a bounded batch for NATS. Lost publications expire automatically."""
    tracker = models.Tracker
    refresh = tracker.meta_data[KEY]
    due = func.greatest(refresh["due"].as_float(), refresh["leased_until"].as_float())
    now = time()
    rows = db.scalars(
        select(tracker)
        .options(load_only(tracker.id, tracker.meta_data))
        .where(
            tracker.tracker_type == "linear",
            tracker.is_active,
            ~tracker.is_deleted,
            refresh["pending"].as_string().is_not(None),
            due <= now,
        )
        .order_by(due, tracker.id)
        .limit(50)
        .with_for_update(skip_locked=True)
        .execution_options(populate_existing=True)
    ).all()
    ids = []
    for row in rows:
        state = dict(row.meta_data[KEY])
        if db.scalar(select(func.pg_try_advisory_xact_lock(_lock_key(row.id)))):
            ids.append(str(row.id))
            state["leased_until"] = now + DISPATCH_LEASE
        else:
            # A long scan still owns the request. Let other trackers go first.
            state["leased_until"] = now + 15
        _save(row, state)
    db.commit()
    return ids


@contextmanager
def scan_lock(db: Session, tracker_id: UUID) -> Iterator[bool]:
    """Try once, holding the session lock across scanner commits without a txn."""
    key = {"key": _lock_key(tracker_id)}
    with db.get_bind().engine.connect() as connection:
        connection.execution_options(isolation_level="AUTOCOMMIT")
        acquired = connection.scalar(text("SELECT pg_try_advisory_lock(:key)"), key)
        try:
            yield bool(acquired)
        finally:
            if acquired:
                try:
                    connection.execute(text("SELECT pg_advisory_unlock(:key)"), key)
                except BaseException:
                    connection.invalidate()
                    raise


def begin(db: Session, tracker_id: UUID) -> tuple[str, str | None] | None:
    """Recheck the deadline under the scan lock. Keep work durable until success."""
    with _edit(db, tracker_id) as state:
        now = time()
        if not state or not state.get("pending") or state["due"] > now:
            return None
        state.pop("leased_until", None)
        state["due"] = now + MIN_GAP
        return state["pending"], state.get("team")


def finish(db: Session, tracker_id: UUID, pending: str) -> None:
    """Acknowledge only the generation observed before the first provider call."""
    with _edit(db, tracker_id) as state:
        if state is not None:
            state.pop("leased_until", None)
            if state.get("pending") == pending:
                state.pop("pending")
                state.pop("team", None)
