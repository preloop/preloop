"""Queue of pushed branches waiting for their pull request."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import delete, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from preloop.models import models


def record(
    db: Session,
    *,
    account_id: uuid.UUID,
    runtime_session_id: uuid.UUID,
    activity_id: uuid.UUID,
    host: str,
    repo: str,
    branch: str,
    now: datetime,
) -> None:
    """Queue one push and commit; a repeated push replaces the earlier one.

    Args:
        db: Database session.
        account_id: Tenant of the session.
        runtime_session_id: Session that pushed.
        activity_id: Recorded tool call that will carry the link.
        host: Forge host of the repository remote.
        repo: Repository path on that host.
        branch: Pushed branch.
        now: Time of the push.
    """
    p = models.PushedBranch
    values = dict(activity_id=activity_id, pushed_at=now, due_at=now)
    db.execute(
        insert(p)
        .values(
            id=uuid.uuid4(),
            account_id=account_id,
            runtime_session_id=runtime_session_id,
            host=host,
            repo=repo,
            branch=branch,
            **values,
        )
        .on_conflict_do_update(constraint="uq_pushed_branch", set_=values)
    )
    db.commit()


def claim_due(
    db: Session, *, now: datetime, until: datetime, limit: int
) -> list[models.PushedBranch]:
    """Claim the longest-waiting pushes by moving them to ``until``; commits.

    Concurrent ticks skip locked rows, and a worker that dies only delays
    its rows. Served by ``ix_pushed_branch_due``.
    """
    p = models.PushedBranch
    rows = list(
        db.scalars(
            select(p)
            .where(p.due_at <= now)
            .order_by(p.due_at, p.id)
            .limit(limit)
            .with_for_update(skip_locked=True)
        )
    )
    for row in rows:
        row.due_at = until
    db.commit()
    return rows


def defer(
    db: Session, *, push_id: uuid.UUID, claimed: datetime, until: datetime
) -> None:
    """Move a claimed push to ``until`` unless a webhook or push re-armed it."""
    p = models.PushedBranch
    db.execute(
        update(p).where(p.id == push_id, p.due_at == claimed).values(due_at=until)
    )
    db.commit()


def _linked(stored: Any, confirmed: dict[str, Any]) -> dict[str, Any]:
    """Add a confirmed pull request without losing what the call was read as.

    ``git push && gh pr create`` is one call, already stored as ``opened`` with
    its closing references but no number. It keeps all of that and gains the
    number. A call that names its own object keeps it.
    """
    if not isinstance(stored, dict):
        return confirmed
    if (
        stored.get("kind") != "pull_request"
        or stored.get("ref")
        or stored.get("repo") not in (None, confirmed["repo"])
    ):
        return stored
    return {**stored, **{key: confirmed[key] for key in ("ref", "repo", "host")}}


def finish(
    db: Session,
    *,
    push_id: uuid.UUID,
    pushed_at: datetime,
    activity_id: uuid.UUID,
    account_id: uuid.UUID,
    work_ref: dict[str, Any] | None,
) -> None:
    """Store the confirmed link on the tool call and leave the queue; commits.

    Args:
        db: Database session.
        push_id: The queued push.
        pushed_at: Push time read at the claim. A later push of the same
            branch keeps its own place in the queue.
        activity_id: Tool call that made the push.
        account_id: Tenant of the push.
        work_ref: Confirmed pull request reference, None to give up.
    """
    if work_ref is not None:
        activity = db.get(models.RuntimeSessionActivity, activity_id)
        if activity is not None and activity.account_id == account_id:
            metadata = activity.metadata_ or {}
            activity.metadata_ = {
                **metadata,
                "work_ref": _linked(metadata.get("work_ref"), work_ref),
            }
    p = models.PushedBranch
    db.execute(delete(p).where(p.id == push_id, p.pushed_at == pushed_at))
    db.commit()


def request(
    db: Session,
    *,
    account_id: uuid.UUID,
    host: str,
    repo: str,
    branch: str,
    now: datetime,
) -> None:
    """Make the waiting pushes of one branch due now; commits."""
    p = models.PushedBranch
    db.execute(
        update(p)
        .where(
            p.account_id == account_id,
            p.host == host,
            p.repo == repo,
            p.branch == branch,
        )
        .values(due_at=now)
    )
    db.commit()
