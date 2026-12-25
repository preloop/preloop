"""Persistence for the per-tracker-issue cost rollup (#958).

All reads are scoped to one account. Writes are upserts keyed on the natural
identity of each row (issue, execution, pull request), so recording the same
execution or webhook twice converges on the same state.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, Iterable, Optional, Sequence

from sqlalchemy import ColumnElement, case, exists, func, insert, or_, select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session, aliased
from sqlalchemy.sql import Select, sqltypes

from preloop.models import models
from preloop.models.crud.flow_execution import CRUDFlowExecution
from preloop.models.crud.report_visibility import ordinary_flow_ids
from preloop.models.models.issue_cost import (
    PULL_REQUEST_ORIGINS,
    PULL_REQUEST_STATES,
)

#: Terminal statuses that count as a failed run. STOPPED and CANCELLED are
#: operator decisions, not failures, so they count as runs but not here.
FAILED_EXECUTION_STATUSES: frozenset[str] = frozenset(
    {"FAILED", "TIMEOUT", "TIMED_OUT", "ABORTED"}
)


@dataclass(frozen=True)
class FlowFactTotals:
    """Sums of the execution facts of one issue, optionally for one flow."""

    rollup_id: uuid.UUID
    total_tokens: int
    estimated_cost: Decimal
    run_count: int
    failed_run_count: int


def _naive_utc(value: datetime) -> datetime:
    """``value`` as naive UTC, for comparing with naive timestamp columns."""
    if value.tzinfo is None:
        return value
    return value.astimezone(UTC).replace(tzinfo=None)


def _cost_known_count(fact: type[models.IssueCostExecution]) -> ColumnElement[int]:
    """Count the facts whose ``estimated_cost`` is not null.

    An explicit zero is a known cost: it was priced and it priced to nothing.
    """
    return func.count(fact.id).filter(fact.estimated_cost.is_not(None))


def _cost_unknown_count(fact: type[models.IssueCostExecution]) -> ColumnElement[int]:
    """Count the facts that carry no ``estimated_cost`` at all.

    A subscription-backed run has no per-execution price, so its fact is
    null rather than zero.
    """
    return func.count(fact.id).filter(fact.estimated_cost.is_(None))


def _unrecorded_neighbours(run: type[models.FlowExecution]) -> list[Select[Any]]:
    """Statements for ``(run, neighbour)`` where the neighbour has no fact.

    A neighbour is the run directly before or after in a park chain.
    """
    other = aliased(models.FlowExecution)
    # Aliased: the caller joins the same table for the run's own fact.
    recorded = aliased(models.IssueCostExecution)
    unrecorded = ~select(recorded.id).where(recorded.execution_id == other.id).exists()
    return [
        select(run.id, other.id)
        .select_from(run)
        .join(other, link)
        .where(other.flow_id == run.flow_id, unrecorded)
        for link in (
            other.resume_execution_id == run.id,
            other.id == run.resume_execution_id,
        )
    ]


def _lacks_final_fact(execution_id: Any) -> ColumnElement[bool]:
    """Whether an ended execution has no fact, or one from while it was parked."""
    fact = models.IssueCostExecution
    return ~exists().where(
        fact.execution_id == execution_id,
        fact.status.not_in(sorted(CRUDFlowExecution.PARKED_EXECUTION_STATUSES)),
    )


class CRUDIssueCost:
    """Rollup rows, execution facts and pull request timestamps."""

    #: Tables :meth:`create_many` may write.
    BULK_MODELS: tuple[type[Any], ...] = (
        models.IssueCostRollup,
        models.IssueCostExecution,
        models.IssueCostPullRequest,
        models.IssueCostPullRequestIssue,
    )

    def create_many(
        self,
        db: Session,
        *,
        model: type[Any],
        rows: Sequence[dict[str, Any]],
        chunk_size: int = 5000,
    ) -> int:
        """Bulk insert issue cost rows without committing (seeding, backfills).

        Args:
            db: Database session.
            model: One of :attr:`BULK_MODELS`.
            rows: Column values keyed by mapped attribute name.
            chunk_size: Rows per statement.

        Returns:
            The number of rows inserted.

        Raises:
            ValueError: ``model`` is not an issue cost table.
        """
        if model not in self.BULK_MODELS:
            raise ValueError(f"{model.__name__} is not an issue cost table")
        for start in range(0, len(rows), chunk_size):
            chunk = list(rows[start : start + chunk_size])
            if chunk:
                db.execute(insert(model), chunk)
        return len(rows)

    # --- identity lookups -------------------------------------------------

    def lifecycle_issue_for_execution(
        self, db: Session, *, account_id: uuid.UUID, execution_id: uuid.UUID
    ) -> Optional[models.Issue]:
        """Issue a lifecycle operation (triage, pickup, audit) bound to a run.

        Args:
            db: Database session.
            account_id: Owning account.
            execution_id: The execution the lifecycle row points at.

        Returns:
            The bound issue, or None when no lifecycle row names the run.
        """
        return db.scalar(
            select(models.Issue)
            .join(
                models.IssueLifecycle,
                models.IssueLifecycle.issue_id == models.Issue.id,
            )
            .where(
                models.IssueLifecycle.account_id == account_id,
                models.IssueLifecycle.execution_id == execution_id,
            )
            .limit(1)
        )

    def find_issues_by_key(
        self,
        db: Session,
        *,
        account_id: uuid.UUID,
        issue_key: str,
        tracker_id: Optional[uuid.UUID] = None,
        limit: int = 2,
    ) -> list[models.Issue]:
        """Synced issues whose key matches, case-insensitively.

        Args:
            db: Database session.
            account_id: Owning account.
            issue_key: Canonical tracker key (``org/repo#12`` or ``PROJ-7``).
            tracker_id: Restrict to one tracker when known.
            limit: Row cap; callers ask for two to detect ambiguity.

        Returns:
            Up to ``limit`` matching issues.
        """
        query = (
            select(models.Issue)
            .join(models.Tracker, models.Issue.tracker_id == models.Tracker.id)
            .where(
                models.Tracker.account_id == account_id,
                func.lower(models.Issue.key) == issue_key.lower(),
            )
            .limit(limit)
        )
        if tracker_id is not None:
            query = query.where(models.Issue.tracker_id == tracker_id)
        return list(db.scalars(query))

    def tracker_belongs_to_account(
        self, db: Session, *, account_id: uuid.UUID, tracker_id: uuid.UUID
    ) -> bool:
        """Whether a tracker id named in a trigger payload is the account's own."""
        return (
            db.scalar(
                select(
                    exists().where(
                        models.Tracker.id == tracker_id,
                        models.Tracker.account_id == account_id,
                    )
                )
            )
            is True
        )

    def project_belongs_to_account(
        self, db: Session, *, account_id: uuid.UUID, project_id: uuid.UUID
    ) -> bool:
        """Whether a project id named in a trigger payload is the account's own."""
        return (
            db.scalar(
                select(
                    exists()
                    .where(models.Project.id == project_id)
                    .where(
                        models.Project.organization_id == models.Organization.id,
                        models.Organization.tracker_id == models.Tracker.id,
                        models.Tracker.account_id == account_id,
                    )
                )
            )
            is True
        )

    def get_execution(
        self, db: Session, *, account_id: uuid.UUID, execution_id: Any
    ) -> Optional[models.FlowExecution]:
        """Load one execution of the account."""
        try:
            execution_uuid = uuid.UUID(str(execution_id))
        except (TypeError, ValueError):
            return None
        return db.scalar(
            select(models.FlowExecution)
            .join(models.Flow, models.Flow.id == models.FlowExecution.flow_id)
            .where(
                models.FlowExecution.id == execution_uuid,
                models.Flow.account_id == account_id,
            )
        )

    def get_flow(self, db: Session, *, flow_id: uuid.UUID) -> Optional[models.Flow]:
        """Load the flow an execution belongs to."""
        return db.get(models.Flow, flow_id)

    # --- rollup rows -------------------------------------------------------

    def get_rollup(
        self, db: Session, *, account_id: uuid.UUID, rollup_id: uuid.UUID
    ) -> Optional[models.IssueCostRollup]:
        """Load one rollup row of the account."""
        return db.scalar(
            select(models.IssueCostRollup).where(
                models.IssueCostRollup.id == rollup_id,
                models.IssueCostRollup.account_id == account_id,
            )
        )

    def get_or_create_rollup(
        self,
        db: Session,
        *,
        account_id: uuid.UUID,
        tracker_id: uuid.UUID,
        issue_key: str,
    ) -> models.IssueCostRollup:
        """Return the issue's rollup row, inserting it race-free when missing.

        Args:
            db: Database session.
            account_id: Owning account.
            tracker_id: Tracker the issue lives in.
            issue_key: Canonical issue key.

        Returns:
            The persisted row.
        """
        db.execute(
            pg_insert(models.IssueCostRollup)
            .values(
                id=uuid.uuid4(),
                account_id=account_id,
                tracker_id=tracker_id,
                issue_key=issue_key,
            )
            .on_conflict_do_nothing(constraint="uq_issue_cost_rollup_issue")
        )
        row = db.scalar(
            select(models.IssueCostRollup).where(
                models.IssueCostRollup.account_id == account_id,
                models.IssueCostRollup.tracker_id == tracker_id,
                models.IssueCostRollup.issue_key == issue_key,
            )
        )
        assert row is not None  # inserted above or by a concurrent writer
        return row

    def find_rollup(
        self,
        db: Session,
        *,
        account_id: uuid.UUID,
        tracker_id: uuid.UUID,
        issue_key: str,
    ) -> Optional[models.IssueCostRollup]:
        """The issue's rollup row, without creating one."""
        return db.scalar(
            select(models.IssueCostRollup).where(
                models.IssueCostRollup.account_id == account_id,
                models.IssueCostRollup.tracker_id == tracker_id,
                models.IssueCostRollup.issue_key == issue_key,
            )
        )

    def describe_rollup(
        self,
        db: Session,
        *,
        rollup: models.IssueCostRollup,
        issue_id: Optional[uuid.UUID],
        project_id: Optional[uuid.UUID],
        title: Optional[str],
        issue_url: Optional[str],
    ) -> None:
        """Fill descriptive columns that are still empty; never overwrite."""
        if rollup.issue_id is None and issue_id is not None:
            rollup.issue_id = issue_id
        if rollup.project_id is None and project_id is not None:
            rollup.project_id = project_id
        if not rollup.title and title:
            rollup.title = title[:512]
        if not rollup.issue_url and issue_url:
            rollup.issue_url = issue_url[:1000]
        db.flush()

    def set_rollup_estimate(
        self,
        db: Session,
        *,
        rollup: models.IssueCostRollup,
        hours: Optional[Decimal],
        hours_source: Optional[str],
        points: Optional[Decimal],
        points_source: Optional[str],
    ) -> bool:
        """Store the parts of a tracker estimate that were observed.

        A part that is None was not observed and keeps its stored value: a
        payload that lacks the field says nothing about it.

        Args:
            db: Database session.
            rollup: The issue row.
            hours: Estimated hours, or None when not observed.
            hours_source: Where ``hours`` came from.
            points: Estimated points, or None when not observed.
            points_source: Where ``points`` came from.

        Returns:
            True when a stored value changed.
        """
        changed = False
        if hours is not None and (
            rollup.estimate_hours != hours
            or rollup.estimate_hours_source != hours_source
        ):
            rollup.estimate_hours = hours
            rollup.estimate_hours_source = (hours_source or "")[:128] or None
            changed = True
        if points is not None and (
            rollup.estimate_points != points
            or rollup.estimate_points_source != points_source
        ):
            rollup.estimate_points = points
            rollup.estimate_points_source = (points_source or "")[:128] or None
            changed = True
        if changed:
            db.flush()
        return changed

    def tracker_estimate_settings(
        self, db: Session, *, tracker_id: uuid.UUID
    ) -> tuple[str, dict[str, Any]]:
        """Tracker type and its ``meta_data.issue_estimate`` configuration.

        Args:
            db: Database session.
            tracker_id: The issue's tracker.

        Returns:
            ``(tracker_type, config)``; an empty config when none is set.
        """
        row = db.execute(
            select(models.Tracker.tracker_type, models.Tracker.meta_data).where(
                models.Tracker.id == tracker_id
            )
        ).first()
        if row is None:
            return "", {}
        meta = row[1] if isinstance(row[1], dict) else {}
        config = meta.get("issue_estimate")
        return str(row[0] or ""), config if isinstance(config, dict) else {}

    def get_issue(self, db: Session, *, issue_id: uuid.UUID) -> Optional[models.Issue]:
        """The synced issue row a rollup points at."""
        return db.get(models.Issue, issue_id)

    def recompute_rollup(
        self, db: Session, *, rollup_id: uuid.UUID
    ) -> Optional[models.IssueCostRollup]:
        """Recompute every maintained column from facts and pull requests.

        The row is locked first so two executions finishing together for one
        issue serialize: the second recompute starts after the first commits
        and so reads both facts.

        Args:
            db: Database session.
            rollup_id: Row to recompute.

        Returns:
            The recomputed row, or None when it no longer exists.
        """
        rollup = db.scalar(
            select(models.IssueCostRollup)
            .where(models.IssueCostRollup.id == rollup_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if rollup is None:
            return None
        fact = models.IssueCostExecution
        sums = db.execute(
            select(
                func.coalesce(func.sum(fact.total_tokens), 0),
                func.coalesce(func.sum(fact.estimated_cost), 0),
                func.count(fact.id),
                func.count(fact.id).filter(
                    fact.status.in_(tuple(FAILED_EXECUTION_STATUSES))
                ),
                func.min(fact.start_time),
            ).where(fact.rollup_id == rollup_id)
        ).one()
        rollup.total_tokens = int(sums[0])
        rollup.estimated_cost = Decimal(sums[1])
        rollup.run_count = int(sums[2])
        rollup.failed_run_count = int(sums[3])
        rollup.first_event_at = sums[4]

        pull = models.IssueCostPullRequest
        pulls = list(
            db.scalars(
                select(pull)
                .where(pull.rollup_id == rollup_id, pull.ambiguous.is_(False))
                .order_by(pull.opened_at.asc().nulls_last(), pull.created_at.asc())
            )
        )
        rollup.pr_url = pulls[0].pr_key if pulls else None
        rollup.pr_opened_at = _earliest(p.opened_at for p in pulls)
        # ``pulls`` is ordered by opened_at, so the first one with a time is
        # the one that set pr_opened_at.
        rollup.pr_opened_at_source = next(
            (p.opened_at_source for p in pulls if p.opened_at is not None), None
        )
        rollup.approved_at = _earliest(p.approved_at for p in pulls)
        rollup.merged_at = _earliest(p.merged_at for p in pulls)
        db.flush()
        return rollup

    # --- execution facts ---------------------------------------------------

    def get_fact(
        self, db: Session, *, execution_id: uuid.UUID
    ) -> Optional[models.IssueCostExecution]:
        """The fact recorded for one execution, if any."""
        return db.scalar(
            select(models.IssueCostExecution).where(
                models.IssueCostExecution.execution_id == execution_id
            )
        )

    def upsert_fact(
        self, db: Session, *, values: dict[str, Any]
    ) -> models.IssueCostExecution:
        """Insert or overwrite the fact of one execution (idempotent).

        Args:
            db: Database session.
            values: Column values; ``execution_id`` is the conflict key.

        Returns:
            The persisted fact.
        """
        from preloop.models.crud.pull_request_cost import measures

        execution_id = values["execution_id"]
        values.update(measures(db, [execution_id]).get(execution_id, {}))
        statement = pg_insert(models.IssueCostExecution).values(
            id=uuid.uuid4(), **values
        )
        updatable = {key: statement.excluded[key] for key in values if key != "id"}
        updatable["updated_at"] = func.now()
        updatable["is_review"] = func.coalesce(
            models.IssueCostExecution.is_review, statement.excluded.is_review
        )
        db.execute(
            statement.on_conflict_do_update(
                index_elements=[models.IssueCostExecution.execution_id],
                set_=updatable,
            )
        )
        fact = db.scalar(
            select(models.IssueCostExecution)
            .where(models.IssueCostExecution.execution_id == values["execution_id"])
            .execution_options(populate_existing=True)
        )
        assert fact is not None
        return fact

    def unassign_pull_request_facts(
        self, db: Session, *, account_id: uuid.UUID, pr_key: str
    ) -> set[uuid.UUID]:
        """Detach facts attributed only through a now-ambiguous pull request.

        Args:
            db: Database session.
            account_id: Owning account.
            pr_key: The pull request that turned out to be shared.

        Returns:
            Rollup ids that lost a fact and need a recompute.
        """
        facts = list(
            db.scalars(
                select(models.IssueCostExecution).where(
                    models.IssueCostExecution.account_id == account_id,
                    models.IssueCostExecution.pr_key == pr_key,
                    models.IssueCostExecution.link.in_(
                        ("pull_request", "closing_reference")
                    ),
                    models.IssueCostExecution.rollup_id.is_not(None),
                )
            )
        )
        touched: set[uuid.UUID] = set()
        for fact in facts:
            if fact.rollup_id is not None:
                touched.add(fact.rollup_id)
            fact.rollup_id = None
            fact.link = "ambiguous"
        db.flush()
        return touched

    def update_fact_cost(
        self, db: Session, *, execution_id: uuid.UUID, estimated_cost: Any
    ) -> Optional[uuid.UUID]:
        """Copy a repriced execution cost onto its fact.

        Returns:
            The rollup id to recompute, or None when there is no attributed fact.
        """
        fact = self.get_fact(db, execution_id=execution_id)
        if fact is None:
            return None
        from preloop.models.crud.pull_request_cost import measures

        fact.estimated_cost = estimated_cost
        for field, value in measures(db, [execution_id]).get(execution_id, {}).items():
            if field != "is_review" or fact.is_review is None:
                setattr(fact, field, value)
        db.flush()
        return fact.rollup_id

    # --- pull requests -----------------------------------------------------

    def get_pull_request(
        self, db: Session, *, account_id: uuid.UUID, pr_key: str
    ) -> Optional[models.IssueCostPullRequest]:
        """One pull request row of the account."""
        return db.scalar(
            select(models.IssueCostPullRequest)
            .where(
                models.IssueCostPullRequest.account_id == account_id,
                models.IssueCostPullRequest.pr_key == pr_key,
            )
            .execution_options(populate_existing=True)
        )

    def get_or_create_pull_request(
        self, db: Session, *, account_id: uuid.UUID, pr_key: str
    ) -> models.IssueCostPullRequest:
        """Return the pull request row, inserting it race-free when missing."""
        db.execute(
            pg_insert(models.IssueCostPullRequest)
            .values(id=uuid.uuid4(), account_id=account_id, pr_key=pr_key)
            .on_conflict_do_nothing(constraint="uq_issue_cost_pull_request")
        )
        row = db.scalar(
            select(models.IssueCostPullRequest)
            .where(
                models.IssueCostPullRequest.account_id == account_id,
                models.IssueCostPullRequest.pr_key == pr_key,
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        assert row is not None
        return row

    def record_pull_request_identity(
        self,
        db: Session,
        *,
        row: models.IssueCostPullRequest,
        origin: Optional[str] = None,
        author_id: Optional[str] = None,
        head_sha: Optional[str] = None,
        state: Optional[str] = None,
    ) -> models.IssueCostPullRequest:
        """Record who produced a pull request and what the forge last reported.

        ``None`` leaves a field unchanged. Merge time stays in ``merged_at``;
        ``state`` only mirrors the forge.

        Args:
            db: Database session.
            row: The pull request row.
            origin: One of ``PULL_REQUEST_ORIGINS``.
            author_id: Immutable forge user id of the author.
            head_sha: Current head commit.
            state: One of ``PULL_REQUEST_STATES``.

        Returns:
            The flushed row.

        Raises:
            ValueError: Unknown origin or state, or a different author id
                than the one already recorded.
        """
        if origin is not None and origin not in PULL_REQUEST_ORIGINS:
            raise ValueError(f"unknown pull request origin {origin!r}")
        if state is not None and state not in PULL_REQUEST_STATES:
            raise ValueError(f"unknown pull request state {state!r}")
        if author_id is not None:
            if row.author_id is not None and row.author_id != author_id:
                raise ValueError("pull request author id is immutable")
            row.author_id = author_id
        if origin is not None:
            row.origin = origin
        if head_sha is not None:
            row.head_sha = head_sha
        if state is not None:
            row.state = state
        db.flush()
        return row

    def link_pull_request_issue(
        self,
        db: Session,
        *,
        row: models.IssueCostPullRequest,
        issue_id: uuid.UUID,
    ) -> None:
        """Record that a pull request claims an issue; repeat calls are no-ops.

        This does not touch ``rollup_id`` or ``ambiguous``: cost attribution
        keeps its single-issue rule.

        Raises:
            ValueError: The issue belongs to another account.
        """
        if not issue_in_account(db, row.account_id, issue_id):
            raise ValueError("issue belongs to another account")
        db.execute(
            pg_insert(models.IssueCostPullRequestIssue)
            .values(
                id=uuid.uuid4(),
                account_id=row.account_id,
                pull_request_id=row.id,
                issue_id=issue_id,
            )
            .on_conflict_do_nothing(constraint="uq_issue_cost_pull_request_issue")
        )

    def issue_ids_for_pull_request(
        self, db: Session, *, account_id: uuid.UUID, pull_request_id: uuid.UUID
    ) -> list[uuid.UUID]:
        """Every issue the pull request claims; a set, ordered by id."""
        link = models.IssueCostPullRequestIssue
        return list(
            db.scalars(
                select(link.issue_id)
                .where(
                    link.account_id == account_id,
                    link.pull_request_id == pull_request_id,
                )
                .order_by(link.issue_id)
            )
        )

    def pull_requests_for_issue(
        self, db: Session, *, account_id: uuid.UUID, issue_id: uuid.UUID
    ) -> list[models.IssueCostPullRequest]:
        """Every pull request that claims the issue; a set, ordered by id."""
        link = models.IssueCostPullRequestIssue
        return list(
            db.scalars(
                select(models.IssueCostPullRequest)
                .join(link, link.pull_request_id == models.IssueCostPullRequest.id)
                .where(link.account_id == account_id, link.issue_id == issue_id)
                .order_by(models.IssueCostPullRequest.id)
            )
        )

    # --- reads for the report ----------------------------------------------

    def list_rollups(
        self,
        db: Session,
        *,
        account_id: uuid.UUID,
        start: Optional[datetime],
        end: Optional[datetime],
        project_id: Optional[uuid.UUID],
        flow_id: Optional[uuid.UUID],
        limit: int,
    ) -> list[models.IssueCostRollup]:
        """Issue rows whose first event falls in the period.

        Args:
            db: Database session.
            account_id: Owning account.
            start: Inclusive lower bound on ``first_event_at``.
            end: Exclusive upper bound on ``first_event_at``.
            project_id: Only issues of this project.
            flow_id: Only issues this flow contributed to.
            limit: Row cap.

        Returns:
            Matching rows, most expensive first.
        """
        rollup = models.IssueCostRollup
        query = select(rollup).where(
            rollup.account_id == account_id, rollup.run_count > 0
        )
        if start is not None:
            query = query.where(rollup.first_event_at >= start)
        if end is not None:
            query = query.where(rollup.first_event_at < end)
        if project_id is not None:
            query = query.where(rollup.project_id == project_id)
        if flow_id is not None:
            query = query.where(
                exists().where(
                    models.IssueCostExecution.rollup_id == rollup.id,
                    models.IssueCostExecution.flow_id == flow_id,
                )
            )
        query = query.order_by(
            rollup.estimated_cost.desc(), rollup.first_event_at.desc(), rollup.id
        ).limit(limit)
        return list(db.scalars(query))

    def billing_totals_by_rollup(
        self,
        db: Session,
        *,
        rollup_ids: Sequence[uuid.UUID],
        flow_id: Optional[uuid.UUID] = None,
    ) -> dict[uuid.UUID, tuple[int, Optional[float]]]:
        """Seat runs and reported premium requests per issue (#1481).

        A seat run is an execution whose ``billing_mode`` is ``seat`` (a
        Copilot or Cursor host run on the runner user's own seat). Premium
        requests are the ones the Copilot CLI reported for those runs
        (``host_exec_usage`` rows), summed; None when none were reported.

        Returns:
            ``{rollup_id: (seat_run_count, premium_requests)}`` for issues
            with at least one seat run.
        """
        if not rollup_ids:
            return {}
        fact = models.IssueCostExecution
        execution = models.FlowExecution
        query = (
            select(fact.rollup_id, func.count(fact.id))
            .join(execution, execution.id == fact.execution_id)
            .where(
                fact.rollup_id.in_(list(rollup_ids)),
                execution.billing_mode == "seat",
            )
            .group_by(fact.rollup_id)
        )
        if flow_id is not None:
            query = query.where(fact.flow_id == flow_id)
        seats = {row[0]: int(row[1]) for row in db.execute(query).all()}
        if not seats:
            return {}
        usage = models.ApiUsage
        premium_value = func.cast(
            usage.meta_data["premium_requests"].astext, sqltypes.Float
        )
        premium_query = (
            select(fact.rollup_id, func.sum(premium_value))
            .join(usage, usage.flow_execution_id == fact.execution_id)
            .where(
                fact.rollup_id.in_(list(seats)),
                usage.meta_data["premium_requests"].isnot(None),
                usage.meta_data["import_source"].astext == "copilot_cli",
                usage.meta_data["event_type"].astext == "host_exec_result",
            )
            .group_by(fact.rollup_id)
        )
        if flow_id is not None:
            premium_query = premium_query.where(fact.flow_id == flow_id)
        premium = {
            row[0]: (None if row[1] is None else float(row[1]))
            for row in db.execute(premium_query).all()
        }
        return {rid: (count, premium.get(rid)) for rid, count in seats.items()}

    def billing_modes_for_executions(
        self, db: Session, *, execution_ids: Sequence[uuid.UUID]
    ) -> dict[uuid.UUID, Optional[str]]:
        """``flow_execution.billing_mode`` for the given executions."""
        if not execution_ids:
            return {}
        execution = models.FlowExecution
        rows = db.execute(
            select(execution.id, execution.billing_mode).where(
                execution.id.in_(list(set(execution_ids)))
            )
        ).all()
        return {row[0]: row[1] for row in rows}

    def fact_totals_by_rollup_and_flow(
        self,
        db: Session,
        *,
        account_id: uuid.UUID,
        rollup_ids: Sequence[uuid.UUID],
        flow_id: uuid.UUID | None = None,
    ) -> list[tuple[uuid.UUID, uuid.UUID | None, int, Decimal, int, int, int, int]]:
        """Per (issue, flow) sums over the facts of the given issues.

        The last two columns count the facts whose ``estimated_cost`` is known
        and unknown, which is what separates a bucket that is entirely
        unpriced from one that really cost nothing. A known zero counts as
        known.

        Returns:
            ``(rollup_id, flow_id, tokens, cost, runs, failed_runs,
            known_cost_runs, unknown_cost_runs)`` tuples.
        """
        if not rollup_ids:
            return []
        fact, run = models.IssueCostExecution, models.FlowExecution
        # A non-identifying bucket preserves every cost and coverage count.
        named_flow = case(
            (
                (run.flow_id == fact.flow_id)
                & fact.flow_id.in_(ordinary_flow_ids(account_id)),
                fact.flow_id,
            )
        )
        filters = [fact.account_id == account_id, fact.rollup_id.in_(list(rollup_ids))]
        if flow_id is not None:
            filters.append(fact.flow_id == flow_id)
        rows = db.execute(
            select(
                fact.rollup_id,
                named_flow,
                func.coalesce(func.sum(fact.total_tokens), 0),
                func.coalesce(func.sum(fact.estimated_cost), 0),
                func.count(fact.id),
                func.count(fact.id).filter(
                    fact.status.in_(tuple(FAILED_EXECUTION_STATUSES))
                ),
                _cost_known_count(fact),
                _cost_unknown_count(fact),
            )
            .outerjoin(run, run.id == fact.execution_id)
            .where(*filters)
            .group_by(fact.rollup_id, named_flow)
        ).all()
        return [
            (
                row[0],
                row[1],
                int(row[2]),
                Decimal(row[3]),
                int(row[4]),
                int(row[5]),
                int(row[6]),
                int(row[7]),
            )
            for row in rows
            if row[0] is not None
        ]

    def chain_runs_without_fact(
        self,
        db: Session,
        *,
        account_id: uuid.UUID,
        rollup_ids: Optional[Sequence[uuid.UUID]] = None,
        flow_id: Optional[uuid.UUID] = None,
        start: Optional[datetime] = None,
        end: Optional[datetime] = None,
        project_id: Optional[uuid.UUID] = None,
    ) -> list[tuple[Optional[uuid.UUID], Optional[uuid.UUID]]]:
        """Runs of a counted park chain whose own cost was never recorded.

        A run that parks for an approval is continued by a new execution. When
        one of them has a fact and another does not, the total is missing
        part of the work and must not be reported as complete.

        Args:
            db: Database session.
            account_id: Owning account.
            rollup_ids: Chains counted for these issues; None reads the
                chains attributed to no issue.
            flow_id: Only facts of this flow.
            start: Inclusive lower bound on the counted run's start
                (unassigned only).
            end: Exclusive upper bound on the counted run's start
                (unassigned only).
            project_id: Only facts of this project (unassigned only).

        Returns:
            One ``(rollup_id, flow_id)`` per missing run. The flow is None
            when the report must not name it.
        """
        if rollup_ids is not None and not rollup_ids:
            return []
        fact, run = models.IssueCostExecution, models.FlowExecution
        named_flow = case(
            (fact.flow_id.in_(ordinary_flow_ids(account_id)), fact.flow_id)
        )
        filters = [fact.account_id == account_id]
        if flow_id is not None:
            filters.append(fact.flow_id == flow_id)
        if rollup_ids is not None:
            filters.append(fact.rollup_id.in_(list(rollup_ids)))
        else:
            filters.append(fact.rollup_id.is_(None))
            if start is not None:
                filters.append(fact.start_time >= start)
            if end is not None:
                filters.append(fact.start_time < end)
            if project_id is not None:
                filters.append(fact.project_id == project_id)
        missing: dict[uuid.UUID, tuple[Optional[uuid.UUID], Optional[uuid.UUID]]] = {}
        frontier: dict[uuid.UUID, tuple[Optional[uuid.UUID], Optional[uuid.UUID]]] = {}
        for statement in _unrecorded_neighbours(run):
            for row in db.execute(
                statement.add_columns(fact.rollup_id, named_flow)
                .join(fact, fact.execution_id == run.id)
                .where(*filters)
            ):
                frontier.setdefault(row[1], (row[2], row[3]))
        # Two missing runs can follow each other, so walk on from each one.
        while frontier:
            missing.update(frontier)
            found: dict[uuid.UUID, tuple[Optional[uuid.UUID], Optional[uuid.UUID]]] = {}
            for statement in _unrecorded_neighbours(run):
                for row in db.execute(statement.where(run.id.in_(list(frontier)))):
                    if row[1] not in missing:
                        found.setdefault(row[1], frontier[row[0]])
            frontier = found
        return list(missing.values())

    def unassigned_totals(
        self,
        db: Session,
        *,
        account_id: uuid.UUID,
        start: Optional[datetime] = None,
        end: Optional[datetime] = None,
        project_id: Optional[uuid.UUID] = None,
        flow_id: Optional[uuid.UUID] = None,
    ) -> tuple[int, Decimal, int, int, int, int]:
        """Sums over the facts attributed to no issue, uncapped.

        Includes costs of executions omitted from the identifying drill-down.

        Args:
            db: Database session.
            account_id: Owning account.
            start: Inclusive lower bound on execution start.
            end: Exclusive upper bound on execution start.
            project_id: Only facts of this project.
            flow_id: Only facts of this flow.

        Returns:
            ``(tokens, cost, runs, failed_runs, known_cost_runs,
            unknown_cost_runs)``.
        """
        fact = models.IssueCostExecution
        query = (
            select(
                func.coalesce(func.sum(fact.total_tokens), 0),
                func.coalesce(func.sum(fact.estimated_cost), 0),
                func.count(fact.id),
                func.count(fact.id).filter(
                    fact.status.in_(tuple(FAILED_EXECUTION_STATUSES))
                ),
                _cost_known_count(fact),
                _cost_unknown_count(fact),
            )
            .join(models.Flow, models.Flow.id == fact.flow_id)
            .where(fact.account_id == account_id, fact.rollup_id.is_(None))
        )
        if start is not None:
            query = query.where(fact.start_time >= start)
        if end is not None:
            query = query.where(fact.start_time < end)
        if project_id is not None:
            query = query.where(fact.project_id == project_id)
        if flow_id is not None:
            query = query.where(fact.flow_id == flow_id)
        row = db.execute(query).one()
        return (
            int(row[0]),
            Decimal(row[1]),
            int(row[2]),
            int(row[3]),
            int(row[4]),
            int(row[5]),
        )

    def failure_categories(
        self,
        db: Session,
        *,
        account_id: uuid.UUID,
        rollup_ids: Sequence[uuid.UUID],
        flow_id: uuid.UUID | None,
        limit: int,
    ) -> dict[uuid.UUID, dict[str, int]]:
        """Count export categories over the original bounded accounting window."""
        if not rollup_ids:
            return {}
        fact = models.IssueCostExecution
        query = select(fact.rollup_id, fact.status, fact.failure_category).where(
            fact.account_id == account_id, fact.rollup_id.in_(list(rollup_ids))
        )
        if flow_id is not None:
            query = query.where(fact.flow_id == flow_id)
        window = query.order_by(fact.start_time, fact.id).limit(limit).subquery()
        categories = db.execute(
            select(window.c.rollup_id, window.c.failure_category, func.count())
            .where(
                window.c.status.in_(FAILED_EXECUTION_STATUSES),
                window.c.failure_category.is_not(None),
            )
            .group_by(window.c.rollup_id, window.c.failure_category)
        )
        result: dict[uuid.UUID, dict[str, int]] = {}
        for rollup_id, category, count in categories:
            if category:
                result.setdefault(rollup_id, {})[category] = count
        return result

    def list_facts(
        self,
        db: Session,
        *,
        account_id: uuid.UUID,
        rollup_ids: Optional[Sequence[uuid.UUID]] = None,
        unassigned: bool = False,
        start: Optional[datetime] = None,
        end: Optional[datetime] = None,
        project_id: Optional[uuid.UUID] = None,
        flow_id: Optional[uuid.UUID] = None,
        limit: int = 5000,
    ) -> list[tuple[models.IssueCostExecution, str]]:
        """Facts with their flow name, for issue drill-down and unassigned.

        Args:
            db: Database session.
            account_id: Owning account.
            rollup_ids: Facts of these issues.
            unassigned: Facts attributed to no issue instead.
            start: Inclusive lower bound on execution start (unassigned only).
            end: Exclusive upper bound on execution start (unassigned only).
            project_id: Only facts of this project (unassigned only).
            flow_id: Only facts of this flow.
            limit: Row cap.

        Returns:
            ``(fact, flow_name)`` pairs, oldest first.
        """
        fact = models.IssueCostExecution
        query = (
            select(fact, models.Flow.name)
            .join(models.Flow, models.Flow.id == fact.flow_id)
            .join(models.FlowExecution, models.FlowExecution.id == fact.execution_id)
            .where(
                fact.account_id == account_id,
                models.FlowExecution.flow_id == fact.flow_id,
                fact.flow_id.in_(ordinary_flow_ids(account_id)),
            )
        )
        if unassigned:
            query = query.where(fact.rollup_id.is_(None))
            if start is not None:
                query = query.where(fact.start_time >= start)
            if end is not None:
                query = query.where(fact.start_time < end)
            if project_id is not None:
                query = query.where(fact.project_id == project_id)
        else:
            if not rollup_ids:
                return []
            query = query.where(fact.rollup_id.in_(list(rollup_ids)))
        if flow_id is not None:
            query = query.where(fact.flow_id == flow_id)
        query = query.order_by(fact.start_time.asc(), fact.id).limit(limit)
        return [(row[0], str(row[1] or "")) for row in db.execute(query).all()]

    def names(
        self,
        db: Session,
        *,
        tracker_ids: Iterable[uuid.UUID],
        account_id: uuid.UUID,
        project_ids: Iterable[uuid.UUID],
        flow_ids: Iterable[uuid.UUID],
    ) -> tuple[
        dict[uuid.UUID, tuple[str, str]], dict[uuid.UUID, str], dict[uuid.UUID, str]
    ]:
        """Display names for trackers (name, type), projects and flows."""
        tracker_list = [t for t in set(tracker_ids) if t]
        project_list = [p for p in set(project_ids) if p]
        flow_list = [f for f in set(flow_ids) if f]
        trackers = (
            {
                row[0]: (str(row[1] or ""), str(row[2] or ""))
                for row in db.execute(
                    select(
                        models.Tracker.id,
                        models.Tracker.name,
                        models.Tracker.tracker_type,
                    ).where(models.Tracker.id.in_(tracker_list))
                ).all()
            }
            if tracker_list
            else {}
        )
        projects = (
            {
                row[0]: str(row[1] or "")
                for row in db.execute(
                    select(models.Project.id, models.Project.name).where(
                        models.Project.id.in_(project_list)
                    )
                ).all()
            }
            if project_list
            else {}
        )
        flows = (
            {
                row[0]: str(row[1] or "")
                for row in db.execute(
                    select(models.Flow.id, models.Flow.name).where(
                        models.Flow.id.in_(flow_list),
                        models.Flow.id.in_(ordinary_flow_ids(account_id)),
                    )
                ).all()
            }
            if flow_list
            else {}
        )
        return trackers, projects, flows

    def terminal_executions_without_fact(
        self,
        db: Session,
        *,
        account_id: uuid.UUID,
        start: datetime,
        end: datetime,
        terminal_statuses: Iterable[str],
        limit: int,
    ) -> list[models.FlowExecution]:
        """Finished executions of the period that have no final fact yet.

        A fact written while the run was parked is not final.
        Used by the rebuild endpoint to pick up history and runs that ended
        on a path that does not reach the orchestrator's terminal hook.
        """
        execution = models.FlowExecution
        return list(
            db.scalars(
                select(execution)
                .join(models.Flow, models.Flow.id == execution.flow_id)
                .where(
                    models.Flow.account_id == account_id,
                    execution.status.in_(tuple(terminal_statuses)),
                    execution.start_time >= start.replace(tzinfo=None),
                    execution.start_time < end.replace(tzinfo=None),
                    _lacks_final_fact(execution.id),
                )
                .order_by(execution.start_time.asc())
                .limit(limit)
            )
        )

    def accounts_with_unrecorded_executions(
        self,
        db: Session,
        *,
        start: datetime,
        end: datetime,
        terminal_statuses: Iterable[str],
        limit: int,
    ) -> list[uuid.UUID]:
        """Accounts with a finished execution in the window and no final fact.

        Drives the scheduled rebuild, so a pass only visits accounts with
        work instead of every account on the instance.

        Args:
            db: Database session.
            start: Inclusive lower bound on execution start (aware or naive UTC).
            end: Exclusive upper bound on execution start.
            terminal_statuses: Statuses that mean the execution finished.
            limit: Maximum accounts returned.

        Returns:
            Account ids, in a stable order.
        """
        execution = models.FlowExecution
        rows = db.execute(
            select(models.Flow.account_id)
            .join(execution, execution.flow_id == models.Flow.id)
            .where(
                models.Flow.account_id.is_not(None),
                execution.status.in_(tuple(terminal_statuses)),
                execution.start_time >= _naive_utc(start),
                execution.start_time < _naive_utc(end),
                _lacks_final_fact(execution.id),
            )
            .group_by(models.Flow.account_id)
            .order_by(models.Flow.account_id)
            .limit(limit)
        ).all()
        return [row[0] for row in rows]

    def rollups_with_issue_since(
        self, db: Session, *, since: datetime, limit: int
    ) -> list[models.IssueCostRollup]:
        """Issue rows whose synced issue or own totals changed recently.

        Used to re-read estimates from the synced issue, which the tracker
        sync keeps current: an issue the sync touched may carry a new
        estimate, and a row with new work should show the current one.

        Args:
            db: Database session.
            since: Inclusive lower bound on either row's ``updated_at``.
            limit: Row cap.

        Returns:
            Rows, most recently synced issue first.
        """
        rollup = models.IssueCostRollup
        issue = models.Issue
        naive_since = _naive_utc(since)
        return list(
            db.scalars(
                select(rollup)
                .join(issue, issue.id == rollup.issue_id)
                .where(
                    or_(
                        issue.updated_at >= naive_since,
                        rollup.updated_at >= naive_since,
                    )
                )
                .order_by(issue.updated_at.desc(), rollup.id)
                .limit(limit)
            )
        )

    def try_account_lock(self, db: Session, *, key: str) -> bool:
        """Take a transaction-scoped advisory lock, without waiting.

        Released by the next commit or rollback. Non-Postgres dialects always
        win: there is no second replica to exclude.

        Args:
            db: Database session.
            key: Lock name.

        Returns:
            True when this transaction holds the lock.
        """
        bind = db.get_bind()
        if getattr(getattr(bind, "dialect", None), "name", None) != "postgresql":
            return True
        return bool(
            db.execute(
                text("SELECT pg_try_advisory_xact_lock(hashtextextended(:key, 0))"),
                {"key": key},
            ).scalar()
        )

    def commit(self, db: Session) -> None:
        """Commit the rollup write."""
        db.commit()

    def rollback(self, db: Session) -> None:
        """Discard a failed rollup write."""
        db.rollback()


def issue_in_account(db: Session, account_id: uuid.UUID, issue_id: uuid.UUID) -> bool:
    """Whether the issue's tracker belongs to the account."""
    return bool(
        db.scalar(
            select(
                exists().where(
                    models.Issue.id == issue_id,
                    models.Issue.tracker_id == models.Tracker.id,
                    models.Tracker.account_id == account_id,
                )
            )
        )
    )


def _earliest(values: Iterable[Optional[datetime]]) -> Optional[datetime]:
    present = [value for value in values if value is not None]
    return min(present) if present else None


crud_issue_cost = CRUDIssueCost()
