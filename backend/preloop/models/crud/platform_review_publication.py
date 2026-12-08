"""Claim and record what the control plane posted for a review execution."""

from __future__ import annotations

import secrets
from datetime import datetime, timedelta, timezone
from collections.abc import Collection
from typing import Any, Optional, Sequence
from uuid import UUID

from sqlalchemy import DateTime, and_, case, cast, exists, func, or_
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session, aliased

from preloop.models import models
from preloop.models.models.platform_review_publication import (
    STATE_FAILED,
    STATE_POSTED,
    STATE_PUBLISHING,
    STATE_SKIPPED,
    STATE_STATUS_ONLY,
)

from .review_publication_receipt import normalize_repository

#: A claim older than this is treated as abandoned by a crashed worker.
CLAIM_STALE_AFTER = timedelta(minutes=10)

_TERMINAL_STATUSES = (
    "SUCCEEDED",
    "FAILED",
    "STOPPED",
    "TIMEOUT",
    "TIMED_OUT",
    "ABORTED",
    "CANCELLED",
    "CANCELED",
)


def _now() -> datetime:
    """Naive UTC, the convention of the timestamp columns."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


class CRUDPlatformReviewPublication:
    """The only writer of ``platform_review_publication``."""

    def get_for_execution(
        self, db: Session, *, execution_id: UUID | str
    ) -> Optional[models.PlatformReviewPublication]:
        """Read the current row of one execution, bypassing cached state."""
        return (
            db.query(models.PlatformReviewPublication)
            .populate_existing()
            .filter(
                models.PlatformReviewPublication.execution_id == UUID(str(execution_id))
            )
            .first()
        )

    def claim(
        self,
        db: Session,
        *,
        account_id: UUID | str,
        execution_id: UUID | str,
        repository: str,
        pull_request: str | int,
        head_sha: str,
        reclaim_states: Sequence[str] = (STATE_FAILED,),
        retryable_only: bool = True,
    ) -> Optional[models.PlatformReviewPublication]:
        """Take the exclusive right to publish for one execution.

        The first caller inserts the row. A later caller takes it over only
        when the row is in one of ``reclaim_states`` or its claim is stale.
        Both paths are single statements, so two workers never both win.

        Args:
            db: Database session.
            account_id: Owning account of the execution.
            execution_id: Execution to publish for.
            repository: ``owner/repo`` of the execution's own binding.
            pull_request: Pull request number of that binding.
            head_sha: Reviewed commit of that binding.
            reclaim_states: Finished states this caller may retry.
            retryable_only: Retry a failed row only when it is marked
                retryable (automatic attempts); an explicit request retries
                any failed row.

        Returns:
            The claimed row, or None when another attempt holds or finished it.
        """
        model = models.PlatformReviewPublication
        execution = UUID(str(execution_id))
        now = _now()
        inserted = db.execute(
            insert(model)
            .values(
                id=model.generate_id(),
                account_id=UUID(str(account_id)),
                execution_id=execution,
                state=STATE_PUBLISHING,
                retryable=False,
                nonce=secrets.token_hex(16),
                attempts=1,
                claimed_at=now,
                repository=normalize_repository(repository),
                pull_request=str(pull_request),
                head_sha=str(head_sha).lower(),
            )
            .on_conflict_do_nothing(
                constraint="uq_platform_review_publication_execution"
            )
            .returning(model.id)
        ).first()
        if inserted is None:
            finished: Any = model.state.in_(list(reclaim_states))
            # A true read-back mismatch is not retried on its own: the
            # provider holds something different and a person has to look.
            # An explicit call may still take a row that already holds a
            # review id or a status id and finish it by reading those
            # objects; that pass does not create anything.
            not_mismatch = or_(
                model.reason.is_(None), model.reason != "readback_mismatch"
            )
            has_provider_id = or_(
                model.review_id.isnot(None), model.status_id.isnot(None)
            )
            if retryable_only:
                finished = finished & not_mismatch
            else:
                finished = finished & or_(not_mismatch, has_provider_id)
            if retryable_only:
                finished = finished & (
                    (model.state != STATE_FAILED) | model.retryable.is_(True)
                )
            else:
                # Evidence can land after a refusal that already set the
                # incomplete commit status. An explicit call may post then.
                # Automatic retries do not reopen it.
                finished = finished | and_(
                    model.state == STATE_STATUS_ONLY,
                    model.reason == "evidence_incomplete",
                )
            updated = (
                db.query(model)
                .filter(
                    model.execution_id == execution,
                    # The target of a row never changes after its first claim.
                    model.repository == normalize_repository(repository),
                    model.pull_request == str(pull_request),
                    model.head_sha == str(head_sha).lower(),
                    or_(
                        finished,
                        (model.state == STATE_PUBLISHING)
                        & (model.claimed_at < now - CLAIM_STALE_AFTER),
                    ),
                )
                .update(
                    {
                        model.state: STATE_PUBLISHING,
                        model.claimed_at: now,
                        model.attempts: model.attempts + 1,
                        # A read-back reason is the only record a row from
                        # before readback_check has that the attempt must
                        # re-read and must not mark the row posted. Any other
                        # reason is cleared for the attempt.
                        model.reason: case(
                            (
                                model.reason.in_(
                                    ("readback_mismatch", "readback_pending")
                                ),
                                model.reason,
                            ),
                            else_=None,
                        ),
                        model.retryable: False,
                        model.next_attempt_at: None,
                    },
                    synchronize_session=False,
                )
            )
            if not updated:
                db.commit()
                return None
        db.commit()
        return self.get_for_execution(db, execution_id=execution)

    def record(
        self, db: Session, *, row: models.PlatformReviewPublication, **values: Any
    ) -> models.PlatformReviewPublication:
        """Persist and commit progress or the outcome of the held claim."""
        for name, value in values.items():
            setattr(row, name, value)
        db.add(row)
        db.commit()
        db.refresh(row)
        return row

    def due_execution_ids(
        self, db: Session, *, limit: int = 20, max_attempts: int = 6
    ) -> list[tuple[UUID, UUID]]:
        """Rows an automatic attempt should take, oldest first.

        Two kinds: failed, retryable rows whose backoff elapsed, and rows
        left ``publishing`` by an attempt that was cancelled or whose worker
        died (claim older than :data:`CLAIM_STALE_AFTER`). Abandoned rows
        stop being returned once they used ``max_attempts``.

        Returns:
            ``(account_id, execution_id)`` pairs.
        """
        model = models.PlatformReviewPublication
        now = _now()
        rows = (
            db.query(model.account_id, model.execution_id)
            .filter(
                or_(
                    (model.state == STATE_FAILED)
                    & model.retryable.is_(True)
                    & model.next_attempt_at.isnot(None)
                    & (model.next_attempt_at <= now),
                    (model.state == STATE_PUBLISHING)
                    & (model.claimed_at < now - CLAIM_STALE_AFTER)
                    & (model.attempts < max_attempts),
                )
            )
            .order_by(func.coalesce(model.next_attempt_at, model.claimed_at).asc())
            .limit(max(1, min(limit, 100)))
            .all()
        )
        return [(row[0], row[1]) for row in rows]

    def unclaimed_execution_ids(
        self,
        db: Session,
        *,
        finished_within: timedelta,
        minimum_age: timedelta = timedelta(0),
        limit: int = 20,
    ) -> list[tuple[UUID, UUID]]:
        """Finished executions of automatic-mode flows no attempt has claimed.

        A restricted CI run is selected when its binding and its principal
        are both set. A native App run is selected when the version-2 binding
        records a tracker event or an operator recovery and has no principal.

        Covers a run that reached a terminal status outside the worker that
        would have published it (an operator stop, a crashed worker). Only
        executions that finished after posting was turned on are returned
        (the server-set ``platform_review.enabled_at``), so turning the
        opt-in on never reaches back to earlier runs and an unrelated flow
        save drops nothing. A run this bound leaves out can still be
        published with the explicit publish call. A run whose project is
        outside ``platform_review.project_ids`` is returned too: publishing
        it records a terminal skip and posts nothing, so the run is not
        published later should the list grow to include its project.

        Args:
            db: Database session.
            finished_within: Only consider runs finished within this lookback.
            minimum_age: Leave this long after finish before selecting a run.
                The publisher passes its evidence settle window.
            limit: Maximum number of executions returned.

        Returns:
            ``(account_id, execution_id)`` pairs, oldest first.
        """
        model = models.PlatformReviewPublication
        execution = models.FlowExecution
        flow = models.Flow
        enabled: Any = flow.git_clone_config[
            ("platform_review", "enabled")
        ].as_boolean()
        # When posting was turned on: the server stamp on the block, or the
        # flow's last save for a block stored without one.
        stamp: Any = flow.git_clone_config[
            ("platform_review", "enabled_at")
        ].as_string()
        since = func.coalesce(cast(stamp, DateTime), flow.updated_at)
        # Manual mode posts only on the explicit call, never from a sweep.
        mode: Any = flow.git_clone_config[("platform_review", "mode")].as_string()
        rows = (
            db.query(flow.account_id, execution.id)
            .join(flow, flow.id == execution.flow_id)
            .outerjoin(model, model.execution_id == execution.id)
            .filter(
                model.id.is_(None),
                or_(
                    and_(
                        execution.ci_review_binding.isnot(None),
                        execution.ci_principal_id.isnot(None),
                    ),
                    and_(
                        execution.ci_principal_id.is_(None),
                        execution.ci_review_binding["source"].astext.in_(
                            ("tracker_event", "operator_recovery")
                        ),
                        execution.ci_review_binding["version"].astext == "2",
                    ),
                ),
                execution.status.in_(_TERMINAL_STATUSES),
                execution.end_time.isnot(None),
                execution.end_time >= _now() - finished_within,
                # The publisher supplies its evidence settle window. Its
                # exclusive claim also protects a race with the finishing worker.
                execution.end_time <= _now() - minimum_age,
                enabled.is_(True),
                or_(mode.is_(None), mode != "manual"),
                execution.end_time >= since,
            )
            .order_by(execution.end_time.asc())
            .limit(max(1, min(limit, 100)))
            .all()
        )
        return [(row[0], row[1]) for row in rows]

    def unrecovered_runner_failures(
        self,
        db: Session,
        *,
        categories: Collection[str],
        finished_within: timedelta,
        limit: int = 20,
    ) -> list[tuple[UUID, UUID]]:
        """Runner-failed App reviews with a final publication and no rerun.

        The completion path starts a recovery right after the failed run's
        publication is final (its status posted, or nothing to post). This finds the runs where that did not happen (the
        provider was unreachable, the worker stopped in between), so a sweep
        can try again. A run stops being returned once a later recovery of
        the same original exists, or ``finished_within`` after its
        publication became final.

        Args:
            db: Database session.
            categories: Failure categories that mean the runner lost the run.
            finished_within: How long after the publication became final a
                run is still returned.
            limit: Maximum number of executions returned.

        Returns:
            ``(account_id, execution_id)`` pairs, oldest first.
        """
        model = models.PlatformReviewPublication
        execution = models.FlowExecution
        flow = models.Flow
        later = aliased(models.FlowExecution)
        mode: Any = flow.git_clone_config[("platform_review", "mode")].as_string()
        original = func.coalesce(execution.retry_of_execution_id, execution.id)
        rows = (
            db.query(flow.account_id, execution.id)
            .join(flow, flow.id == execution.flow_id)
            .join(model, model.execution_id == execution.id)
            .filter(
                model.state.in_((STATE_STATUS_ONLY, STATE_SKIPPED)),
                model.reason == "run_not_succeeded",
                model.retryable.is_(False),
                or_(model.next_attempt_at.is_(None), model.next_attempt_at <= _now()),
                execution.failure_category.in_(tuple(categories)),
                execution.ci_principal_id.is_(None),
                execution.ci_review_binding["source"].astext.in_(
                    ("tracker_event", "operator_recovery")
                ),
                execution.ci_review_binding["version"].astext == "2",
                execution.end_time.isnot(None),
                # Counted from when the publication became final, so a status
                # that was itself posted late still gets the whole window.
                func.coalesce(model.claimed_at, execution.end_time)
                >= _now() - finished_within,
                or_(mode.is_(None), mode != "manual"),
                ~exists().where(
                    later.retry_of_execution_id == original,
                    later.id != execution.id,
                    later.created_at > execution.created_at,
                ),
            )
            .order_by(execution.end_time.asc())
            .limit(max(1, min(limit, 100)))
            .all()
        )
        return [(row[0], row[1]) for row in rows]

    def claim_recovery_attempt(self, db: Session, *, execution_id: UUID) -> bool:
        """Atomically take the next automatic-recovery attempt for a failed run.

        A final publication (not retryable) has no use for
        ``next_attempt_at``, so it holds the earliest time of the next
        recovery attempt. The update succeeds for one caller only, across
        processes. The gap to the next attempt is the time since the
        publication became final (``claimed_at``, which no automatic attempt
        moves afterwards), one minute at least: attempts fall about 0, 1, 2,
        4, 8 and 16 minutes after that moment however late it came.

        Args:
            db: Database session. The caller commits.
            execution_id: The runner-failed execution.

        Returns:
            Whether this caller may attempt the recovery now.
        """
        model = models.PlatformReviewPublication
        now = _now()
        final_since = func.coalesce(model.claimed_at, now)
        gap = func.greatest(now - final_since, timedelta(minutes=1))
        updated = (
            db.query(model)
            .filter(
                model.execution_id == execution_id,
                model.retryable.is_(False),
                model.state.in_((STATE_STATUS_ONLY, STATE_SKIPPED)),
                or_(model.next_attempt_at.is_(None), model.next_attempt_at <= now),
            )
            .update({model.next_attempt_at: now + gap}, synchronize_session=False)
        )
        return updated == 1


crud_platform_review_publication = CRUDPlatformReviewPublication()

__all__ = [
    "CLAIM_STALE_AFTER",
    "STATE_FAILED",
    "STATE_POSTED",
    "STATE_PUBLISHING",
    "STATE_SKIPPED",
    "crud_platform_review_publication",
]
