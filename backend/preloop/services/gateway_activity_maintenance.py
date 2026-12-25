"""Bounded maintenance of stored model gateway call rows.

Passes over stored ``model_gateway_call`` rows, all batched, idempotent and
resumable:

* **Compaction** rewrites rows stored before slim storage into the slim form
  (:func:`preloop.services.gateway_activity_body.slim_gateway_payload`). It
  only visits rows whose stored (compressed) metadata is larger than 2 KB
  and that carry no compaction marker. Each batch bounds the raw rows
  checked even when every call is already compacted.
* **Flow log compaction** (off by default) does the same for the
  ``model_gateway_call`` rows of ``flow_execution_log``, which flow runs
  write instead of session activity rows. Executions under legal hold are
  skipped.
* **Body retention** (off by default) strips message content from rows older
  than the account's plan history window, keeping tokens, cost and timing.
  Rows are never deleted here; deleting whole sessions is the retention
  purge's job (``RETENTION_PURGE_ENABLED``).
* **Call bodies**: calls written since ``gateway_call_body`` exists keep their
  content there, in one partition per month in which retention ends. Every
  pass adds the partitions the coming months need and removes shared request
  context that no call refers to. With body retention on, partitions whose
  month has passed are emptied and dropped. Rows under legal hold, and rows
  whose retention was extended, are moved out first, and each account gets one
  audit row with its count.
* **Size backfill** (on by default) fills ``metadata_bytes`` on gateway call
  rows written before that column existed, so payload readers stop
  detoasting them to measure their size. It writes only the size column.

Sessions and flow executions under legal hold are skipped by compaction and
retention; the size backfill does not need to, since it only records a size
derived from the stored value. Each batch is its own transaction, so stopping
a pass at any point loses at most one batch of work and the next pass carries
on. The pass runs hourly from the sync scheduler
(task ``maintain_gateway_activity``) and can be run by hand::

    python -m preloop.services.gateway_activity_maintenance --max-batches 100

Progress is logged per batch (rows visited, bytes before and after) and the
summary is printed as JSON.
"""

from __future__ import annotations

import argparse
import json
import logging
import time
from dataclasses import asdict, dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any, Callable, Optional

from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from preloop.config import settings
from preloop.models import models
from preloop.models.crud import crud_audit_log
from preloop.models.crud.flow_execution_log import crud_flow_execution_log
from preloop.models.crud.gateway_call_body import crud_gateway_call_body
from preloop.models.crud.history_policy import lock_accounts_for_expiry
from preloop.models.crud.runtime_session_activity import crud_runtime_session_activity
from preloop.services.gateway_activity_body import (
    payload_bytes,
    slim_gateway_payload,
    strip_gateway_bodies,
)

logger = logging.getLogger(__name__)

# Stored size, as Postgres reports it after TOAST compression, below which a
# row is not worth visiting: a slim or stripped row of a typical call is
# under this, and a row this small costs little whatever it holds.
_MIN_STORED_BYTES = 2048
#: Batches per account and pass that bring expired content forward.
_EXPIRE_EARLY_BATCHES = 50

# Resume in memory between hourly passes. On restart a worker repeats
# bounded windows. Revisit skipped rows (including released holds) daily
# once the previous walk has reached the tail.
_compaction_cursor: dict[str, Any] = {}
# The same walk over flow_execution_log, which flow runs write to instead.
_flow_log_cursor: dict[str, Any] = {}
_CURSOR_MAX_AGE_S = 24 * 3600


# Size backfill walk. Every write sets the size, so no row becomes unsized
# behind the walk: one complete walk finishes the backlog, after which
# ``done`` makes later passes return at once. In memory on purpose, like the
# compaction cursor: a restarted worker walks once more, in bounded windows
# that find nothing to fill.
_size_backfill_cursor: dict[str, Any] = {}


def reset_compaction_cursor() -> None:
    """Forget the in-process walk cursors (tests and operators)."""
    _compaction_cursor.clear()
    _flow_log_cursor.clear()
    _size_backfill_cursor.clear()


@dataclass
class MaintenanceResult:
    """Counts from one maintenance pass."""

    compacted_rows: int = 0
    stripped_rows: int = 0
    sized_rows: int = 0
    batches: int = 0
    bytes_before: int = 0
    bytes_after: int = 0
    exhausted: bool = False
    dry_run: bool = False

    def as_dict(self) -> dict[str, Any]:
        """Return the counts as a JSON-serializable dict."""
        return asdict(self)


@dataclass
class CallBodyResult:
    """Counts from one pass over the content of gateway calls."""

    partitions_added: int = 0
    partitions_dropped: int = 0
    #: Partitions left for the next pass: locked, or changed meanwhile.
    partitions_postponed: int = 0
    expired_calls: int = 0
    kept_calls: int = 0
    contexts_removed: int = 0
    dry_run: bool = False

    def as_dict(self) -> dict[str, Any]:
        """Return the counts as a JSON-serializable dict."""
        return asdict(self)


def _rewrite_batch(
    db: Session,
    rows: list[Any],
    transform: Callable[[Any], Any],
    result: MaintenanceResult,
    *,
    dry_run: bool,
) -> int:
    changed = 0
    for row in rows:
        before = row.metadata_
        after = transform(before)
        if after is before:
            continue
        result.bytes_before += payload_bytes(before)
        result.bytes_after += payload_bytes(after)
        changed += 1
        if not dry_run:
            row.metadata_ = after
    if not dry_run:
        db.commit()
    return changed


def compact_existing_rows(
    db: Session,
    *,
    batch_size: int,
    max_batches: int,
    max_bytes: Optional[int] = None,
    dry_run: bool = False,
    result: Optional[MaintenanceResult] = None,
) -> MaintenanceResult:
    """Rewrite legacy gateway call rows into the slim stored form.

    Args:
        db: Database session. Committed once per batch.
        batch_size: Rows per batch.
        max_batches: Batches before returning; the rest waits for next pass.
        max_bytes: Byte cap for the slim form, defaults to the setting.
        dry_run: Count what would change, write nothing.
        result: Accumulator to add to.

    Returns:
        The accumulated counts. ``exhausted`` is True when no candidate rows
        were left.
    """
    return _compact_walk(
        db,
        fetch=lambda after: crud_runtime_session_activity.gateway_compaction_page(
            db, min_stored_bytes=_MIN_STORED_BYTES, limit=batch_size, after=after
        ),
        cursor=_compaction_cursor,
        label="Gateway activity",
        max_batches=max_batches,
        max_bytes=max_bytes,
        dry_run=dry_run,
        result=result,
    )


def compact_flow_log_rows(
    db: Session,
    *,
    batch_size: int,
    max_batches: int,
    max_bytes: Optional[int] = None,
    dry_run: bool = False,
    result: Optional[MaintenanceResult] = None,
) -> MaintenanceResult:
    """Rewrite legacy ``model_gateway_call`` rows of ``flow_execution_log``.

    Flow runs log each model call on their execution's log instead of a
    session activity row, with the same payload, so the same slim form
    applies. Rows of an execution under legal hold are skipped.

    Args:
        db: Database session. Committed once per batch.
        batch_size: Rows per batch.
        max_batches: Batches before returning; the rest waits for next pass.
        max_bytes: Byte cap for the slim form, defaults to the setting.
        dry_run: Count what would change, write nothing.
        result: Accumulator to add to.

    Returns:
        The accumulated counts. ``exhausted`` is True when no candidate rows
        were left.
    """
    return _compact_walk(
        db,
        fetch=lambda after: (
            crud_flow_execution_log.gateway_call_batch(
                db, min_stored_bytes=_MIN_STORED_BYTES, limit=batch_size, after=after
            ),
            None,
        ),
        cursor=_flow_log_cursor,
        label="Flow log",
        max_batches=max_batches,
        max_bytes=max_bytes,
        dry_run=dry_run,
        result=result,
    )


_Cursor = Optional[tuple[datetime, Any]]


def _compact_walk(
    db: Session,
    *,
    fetch: Callable[[_Cursor], tuple[list[Any], _Cursor]],
    cursor: dict[str, Any],
    label: str,
    max_batches: int,
    max_bytes: Optional[int],
    dry_run: bool,
    result: Optional[MaintenanceResult],
) -> MaintenanceResult:
    """Walk keyset pages from ``fetch`` and slim every row it returns."""
    cap = (
        settings.model_gateway_activity_max_stored_bytes
        if max_bytes is None
        else max_bytes
    )
    result = result or MaintenanceResult(dry_run=dry_run)
    started_at = cursor.get("started_at")
    if started_at is None or (
        time.monotonic() - started_at > _CURSOR_MAX_AGE_S and not cursor.get("windowed")
    ):
        # A long windowed walk may need more than a day to reach the tail.
        cursor.clear()
        cursor["started_at"] = time.monotonic()
    after: Optional[tuple[datetime, Any]] = cursor.get("after")
    for _ in range(max(0, max_batches)):
        rows, through = fetch(after)
        if not rows and through is None:
            result.exhausted = True
            if not dry_run:
                cursor.pop("windowed", None)
            break
        after = through or (rows[-1].timestamp, rows[-1].id)
        changed = _rewrite_batch(
            db,
            rows,
            lambda value: slim_gateway_payload(value, max_bytes=cap),
            result,
            dry_run=dry_run,
        )
        # Only after the batch committed: a batch that raised is retried by
        # the next pass instead of being skipped until a restart.
        if not dry_run:
            cursor["after"] = after
            # Finish large walks before the daily reset or the same old
            # compacted prefix can permanently starve later legacy calls.
            if through is not None:
                cursor["windowed"] = True
        result.compacted_rows += changed
        result.batches += 1
        logger.info(
            "%s compaction batch: %d rows, %d rewritten, cursor %s",
            label,
            len(rows),
            changed,
            after[0].isoformat(),
        )
    return result


def strip_expired_bodies(
    db: Session,
    *,
    batch_size: int,
    max_batches: int,
    now: Optional[datetime] = None,
    dry_run: bool = False,
    result: Optional[MaintenanceResult] = None,
) -> MaintenanceResult:
    """Strip message content from rows older than each account's window.

    The window is the account's plan history retention
    (:func:`preloop.services.analytics_history.storage_history_days`); an
    account with unlimited history is skipped. ``max_batches`` is shared by
    all accounts in the pass. Rows that keep their content in
    ``gateway_call_body`` are left to :func:`expire_call_bodies`.
    """
    from preloop.services.analytics_history import storage_history_days

    result = result or MaintenanceResult(dry_run=dry_run)
    current = now or datetime.now(UTC)
    budget = max(0, max_batches)
    for account in crud_runtime_session_activity.maintenance_accounts(db):
        if budget <= 0:
            return result
        days = storage_history_days(db, account=account)
        if days is None or days <= 0:
            continue
        cutoff = current - timedelta(days=days)
        after: Optional[tuple[datetime, Any]] = None
        while budget > 0:
            # No size floor here: retention promises that old content is
            # gone, however short it was. The marker bounds repeat work.
            rows = crud_runtime_session_activity.gateway_call_batch(
                db,
                min_stored_bytes=0,
                limit=batch_size,
                after=after,
                account_id=account.id,
                before_timestamp=cutoff,
                skip_marker="bodies_stripped",
            )
            if not rows:
                break
            after = (rows[-1].timestamp, rows[-1].id)
            budget -= 1
            result.batches += 1
            result.stripped_rows += _rewrite_batch(
                db, rows, strip_gateway_bodies, result, dry_run=dry_run
            )
    result.exhausted = budget > 0
    return result


def maintain_call_bodies(
    db: Session,
    *,
    batch_size: int,
    retention: bool,
    now: Optional[datetime] = None,
    dry_run: bool = False,
) -> CallBodyResult:
    """Keep the partitions of ``gateway_call_body`` and its context in order.

    Args:
        db: Database session. Committed in several steps.
        batch_size: Rows per account or table to move or delete in one step.
        retention: Remove content whose retention has ended.
        now: Clock, for tests.
        dry_run: Only count the calls of partitions that are due.
    """
    current = now or datetime.now(UTC)
    result = CallBodyResult(dry_run=dry_run)
    if not dry_run:
        try:
            added = crud_gateway_call_body.add_partitions(db, now=current)
            result.partitions_added = len(added)
        except OperationalError:
            # There are two years of partitions ahead, and rows of a missing
            # month go to the default partition.
            db.rollback()
            logger.info("Adding a gateway_call_body partition was postponed")
    if retention:
        expire_call_bodies(
            db, batch_size=batch_size, now=current, dry_run=dry_run, result=result
        )
    if not dry_run:
        result.contexts_removed = crud_gateway_call_body.prune_contexts(
            db, now=current, limit=batch_size
        )
        db.commit()
    return result


def expire_call_bodies(
    db: Session,
    *,
    batch_size: int,
    now: datetime,
    result: CallBodyResult,
    dry_run: bool = False,
) -> None:
    """Empty and drop the partitions whose month has passed.

    A row lives until the end of the month in which its retention ends, so it
    can stay up to a month longer than the setting and never less.
    """
    if not dry_run:
        for account in crud_runtime_session_activity.maintenance_accounts(db):
            for _ in range(_EXPIRE_EARLY_BATCHES):
                moved = crud_gateway_call_body.expire_early(
                    db, account=account, now=now, limit=batch_size
                )
                db.commit()
                if not moved:
                    break
    for month in crud_gateway_call_body.due_months(db, now=now):
        if dry_run:
            counts = crud_gateway_call_body.month_counts(db, month)
            result.expired_calls += sum(counts.values())
            continue
        try:
            emptied = _empty_month(
                db, month, now=now, batch_size=batch_size, result=result
            )
        except OperationalError:
            db.rollback()
            emptied = False
        if not emptied:
            result.partitions_postponed += 1
            continue
        try:
            crud_gateway_call_body.drop_month(db, month)
            db.commit()
            result.partitions_dropped += 1
        except OperationalError:
            # The content is gone. An empty table waits for a quieter hour.
            db.rollback()
            result.partitions_postponed += 1


def _empty_month(
    db: Session,
    month: date,
    *,
    now: datetime,
    batch_size: int,
    result: CallBodyResult,
) -> bool:
    """Remove one due month after moving out what has to stay.

    Returns:
        False when a hold or a retention change arrived in between. Nothing
        was removed and the next pass starts over.
    """
    crud = crud_gateway_call_body

    def windows(account: Any) -> tuple[Optional[int], Optional[int]]:
        return (
            crud.window_days(db, account=account, flow=False),
            crud.window_days(db, account=account, flow=True),
        )

    seen: dict[Any, tuple[Optional[int], Optional[int]]] = {}
    for account_id in crud.month_counts(db, month):
        account = db.get(models.Account, account_id)
        if account is None:
            continue
        seen[account_id] = windows(account)
        # In batches, each with its own commit: a pass that is cut short
        # leaves less for the next one.
        while moved := crud.keep_unexpired(
            db, account=account, month=month, now=now, limit=batch_size
        ):
            db.commit()
            result.kept_calls += moved
    counts = crud.month_counts(db, month)
    # Placing a hold and changing retention take the same account lock, so
    # from here on neither can happen until the month is gone. New calls of
    # these accounts are not held up.
    crud.limit_lock_wait(db)
    accounts = lock_accounts_for_expiry(db, list(counts))
    for account_id in counts:
        account = accounts.get(account_id)
        if (
            account is None
            or seen.get(account_id) != windows(account)
            or crud.has_held(db, account_id=account_id, month=month)
        ):
            db.rollback()
            return False
    for account_id, count in counts.items():
        crud_audit_log.log_action(
            db,
            account_id=account_id,
            action="gateway_content_expired",
            resource_type="gateway_call_body",
            resource_id=f"{month:%Y-%m}",
            status="success",
            details={"calls": count, "retention_ended": f"{month:%Y-%m}"},
            commit=False,
        )
    crud.empty_month(db, month)
    db.commit()
    result.expired_calls += sum(counts.values())
    return True


def backfill_metadata_sizes(
    db: Session,
    *,
    batch_size: int,
    max_batches: int,
    dry_run: bool = False,
    result: Optional[MaintenanceResult] = None,
) -> MaintenanceResult:
    """Fill ``metadata_bytes`` on gateway call rows that predate the column.

    Walks the table in primary-key windows of ``batch_size`` rows; each
    window is one UPDATE and its own transaction, so the work per batch is
    bounded however many rows still need a size. Measuring a legacy row
    reads it once; afterwards readers use the stored size.

    Args:
        db: Database session. Committed once per batch.
        batch_size: Rows per batch.
        max_batches: Batches before returning; the rest waits for next pass.
        dry_run: Skip the pass entirely (sizing writes no payload data, so
            there is nothing useful to preview).
        result: Accumulator to add to.

    Returns:
        The accumulated counts. ``exhausted`` is True once a complete walk
        has finished.
    """
    result = result or MaintenanceResult(dry_run=dry_run)
    if dry_run:
        return result
    if _size_backfill_cursor.get("done"):
        result.exhausted = True
        return result
    after: Optional[Any] = _size_backfill_cursor.get("after")
    for _ in range(max(0, max_batches)):
        updated, last_id = crud_runtime_session_activity.backfill_metadata_bytes_batch(
            db, limit=batch_size, after=after
        )
        if last_id is None:
            db.rollback()
            result.exhausted = True
            _size_backfill_cursor["done"] = True
            break
        db.commit()
        after = last_id
        _size_backfill_cursor["after"] = after
        result.sized_rows += updated
        result.batches += 1
        logger.info("Gateway activity size backfill batch: %d rows sized", updated)
    return result


def run_gateway_activity_maintenance(
    db: Session,
    *,
    batch_size: Optional[int] = None,
    max_batches: Optional[int] = None,
    compaction: Optional[bool] = None,
    retention: Optional[bool] = None,
    flow_logs: Optional[bool] = None,
    size_backfill: Optional[bool] = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Run one bounded maintenance pass with settings as defaults.

    Returns:
        ``{"compaction": {...}, "flow_log_compaction": {...},
        "retention": {...}, "call_bodies": {...}, "size_backfill": {...},
        "elapsed_s": float}``; a disabled part reports ``None``.
    """
    size = batch_size or settings.gateway_activity_maintenance_batch_size
    batches = (
        settings.gateway_activity_maintenance_max_batches
        if max_batches is None
        else max_batches
    )
    do_compact = (
        settings.gateway_activity_compaction_enabled
        if compaction is None
        else compaction
    )
    do_retain = (
        settings.gateway_activity_body_retention_enabled
        if retention is None
        else retention
    )
    do_flow_logs = (
        settings.flow_log_gateway_compaction_enabled if flow_logs is None else flow_logs
    )
    do_size = (
        settings.gateway_activity_size_backfill_enabled
        if size_backfill is None
        else size_backfill
    )
    started = time.monotonic()
    summary: dict[str, Any] = {
        "compaction": None,
        "flow_log_compaction": None,
        "retention": None,
        "call_bodies": None,
        "size_backfill": None,
    }
    if do_compact:
        summary["compaction"] = compact_existing_rows(
            db, batch_size=size, max_batches=batches, dry_run=dry_run
        ).as_dict()
    if do_flow_logs:
        summary["flow_log_compaction"] = compact_flow_log_rows(
            db, batch_size=size, max_batches=batches, dry_run=dry_run
        ).as_dict()
    if do_retain:
        summary["retention"] = strip_expired_bodies(
            db, batch_size=size, max_batches=batches, dry_run=dry_run
        ).as_dict()
    summary["call_bodies"] = maintain_call_bodies(
        db, batch_size=size, retention=do_retain, dry_run=dry_run
    ).as_dict()
    if do_size:
        summary["size_backfill"] = backfill_metadata_sizes(
            db, batch_size=size, max_batches=batches, dry_run=dry_run
        ).as_dict()
    summary["elapsed_s"] = round(time.monotonic() - started, 3)
    logger.info("Gateway activity maintenance pass: %s", summary)
    return summary


def main(argv: Optional[list[str]] = None) -> int:
    """Command line entry point for operators."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--batch-size", type=int, default=None)
    parser.add_argument("--max-batches", type=int, default=None)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument(
        "--retention",
        action="store_true",
        help="Also strip bodies older than each account's plan window.",
    )
    parser.add_argument(
        "--no-compaction", action="store_true", help="Skip the compaction pass."
    )
    parser.add_argument(
        "--flow-logs",
        action="store_true",
        help="Also compact model call rows of flow execution logs.",
    )
    parser.add_argument(
        "--no-size-backfill",
        action="store_true",
        help="Skip filling metadata_bytes on older rows.",
    )
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO)
    from preloop.models.db.session import get_db_session

    db = next(get_db_session())
    try:
        summary = run_gateway_activity_maintenance(
            db,
            batch_size=args.batch_size,
            max_batches=args.max_batches,
            compaction=not args.no_compaction,
            retention=True if args.retention else None,
            flow_logs=True if args.flow_logs else None,
            size_backfill=False if args.no_size_backfill else None,
            dry_run=args.dry_run,
        )
    finally:
        db.close()
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
