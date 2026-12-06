"""Write and read bounded default-branch CI history."""

from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from sqlalchemy import delete, func, select, text
from sqlalchemy.orm import Session

from preloop.models import models

Transition = models.DefaultBranchCiTransition


@dataclass(frozen=True)
class Observation:
    """One read of the default branch and its required checks."""

    tracker_id: UUID
    repository: str
    branch: str
    head_sha: str | None
    state: str
    at: datetime


def record(db: Session, observation: Observation, *, keep: int) -> None:
    """Keep state and head changes, serialized against other readers of the repo.

    Args:
        db: Session whose caller commits the transaction.
        observation: Sample to add. An older sample may have finished late.
        keep: Maximum number of transitions to retain per repository.
    """
    tracker_id, repository = observation.tracker_id, observation.repository.casefold()
    db.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
        {"key": f"default_branch_ci:{tracker_id}:{repository}"},
    )
    scope = (
        Transition.tracker_id == tracker_id,
        Transition.repository == repository,
    )
    ranked = select(Transition).where(*scope).order_by(Transition.observed_at.desc())
    latest = db.scalar(ranked.limit(1))
    if latest and observation.at <= latest.confirmed_at:
        return
    if latest and (latest.branch, latest.head_sha, latest.state) == (
        observation.branch,
        observation.head_sha,
        observation.state,
    ):
        latest.confirmed_at = observation.at
        return
    db.add(
        Transition(
            tracker_id=tracker_id,
            repository=repository,
            branch=observation.branch,
            head_sha=observation.head_sha,
            state=observation.state,
            observed_at=observation.at,
            confirmed_at=observation.at,
        )
    )
    db.flush()
    cutoff = db.scalar(
        select(Transition.observed_at)
        .where(*scope)
        .order_by(Transition.observed_at.desc())
        .offset(keep - 1)
        .limit(1)
    )
    if cutoff is not None:
        db.execute(delete(Transition).where(*scope, Transition.observed_at < cutoff))


def window(
    db: Session, *, tracker_id: UUID, repository: str, start: datetime, end: datetime
) -> list[Transition]:
    """Read the state at the window start and every transition through its end."""
    scope = (
        Transition.tracker_id == tracker_id,
        Transition.repository == repository.casefold(),
    )
    baseline = (
        select(Transition.observed_at)
        .where(*scope, Transition.observed_at <= start)
        .order_by(Transition.observed_at.desc())
        .limit(1)
        .scalar_subquery()
    )
    return list(
        db.scalars(
            select(Transition)
            .where(
                *scope,
                Transition.observed_at >= func.coalesce(baseline, start),
                Transition.observed_at <= end,
            )
            .order_by(Transition.observed_at)
        )
    )
