"""Transactional access to supervised process runs."""

from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from secrets import token_urlsafe
from typing import Any
from uuid import UUID

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from preloop.models import models


def now() -> datetime:
    """Return UTC in the timestamp convention used by the models."""
    return datetime.now(UTC).replace(tzinfo=None)


def create_spawn(
    db: Session,
    *,
    account_id: str,
    supervisor_key_id: UUID,
    remote: bool = False,
    **fields: Any,
) -> tuple[models.SessionSpawn, str]:
    """Record intent before launching the process and issue a claim secret."""
    ticket = token_urlsafe(32)
    spawn = models.SessionSpawn(
        account_id=account_id,
        supervisor_key_id=supervisor_key_id,
        ticket_hash=sha256(
            (token_urlsafe(32) if remote else ticket).encode()
        ).hexdigest(),
        supervisor_handoff_hash=sha256(ticket.encode()).hexdigest() if remote else None,
        ticket_expires_at=now() + timedelta(minutes=15),
        **fields,
    )
    db.add(spawn)
    db.commit()
    return spawn, ticket


def receive_supervisor_handoff(
    db: Session, *, account_id: str, key_id: UUID, handoff: str, host: str | None
) -> tuple[models.SessionSpawn, str] | None:
    """Assign the invocation to one enrolled supervisor in the same account."""
    spawn = db.scalar(
        select(models.SessionSpawn)
        .where(
            models.SessionSpawn.account_id == account_id,
            models.SessionSpawn.supervisor_handoff_hash
            == sha256(handoff.encode()).hexdigest(),
            models.SessionSpawn.ticket_expires_at > now(),
            models.SessionSpawn.exited_at.is_(None),
            models.SessionSpawn.runtime_session_id.is_(None),
        )
        .with_for_update()
    )
    if spawn is None:
        return None
    ticket = token_urlsafe(32)
    spawn.supervisor_key_id = key_id
    spawn.supervisor_handoff_hash = None
    spawn.ticket_hash = sha256(ticket.encode()).hexdigest()
    spawn.ticket_expires_at = now() + timedelta(minutes=15)
    spawn.host = host
    db.commit()
    return spawn, ticket


def pending_owner_alerts(db: Session) -> Sequence[tuple[str, UUID]]:
    """Read persisted notification intents when Enterprise delivery starts."""
    rows = db.execute(
        select(models.SessionSpawn.account_id, models.SessionSpawn.id).where(
            models.SessionSpawn.owner_alert_due_at.is_not(None)
        )
    )
    return [(str(account_id), spawn_id) for account_id, spawn_id in rows]


def lock_spawn(
    db: Session, account_id: str, spawn_id: UUID
) -> models.SessionSpawn | None:
    """Serialize exit, stop and outcome updates for one invocation."""
    return db.scalar(
        select(models.SessionSpawn)
        .where(
            models.SessionSpawn.account_id == account_id,
            models.SessionSpawn.id == spawn_id,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )


def claimable_spawn(
    db: Session, account_id: str, ticket: str
) -> models.SessionSpawn | None:
    """Lock a valid initial claim or a previously bound session's retry."""
    return db.scalar(
        select(models.SessionSpawn)
        .where(
            models.SessionSpawn.account_id == account_id,
            models.SessionSpawn.ticket_hash == sha256(ticket.encode()).hexdigest(),
            models.SessionSpawn.exited_at.is_(None),
            or_(
                models.SessionSpawn.ticket_expires_at > now(),
                models.SessionSpawn.runtime_session_id.is_not(None),
            ),
        )
        .with_for_update()
    )


def claim_spawn(
    db: Session, spawn: models.SessionSpawn, session: models.RuntimeSession
) -> bool:
    """Bind the ticket once, checking the session's immutable parent."""
    if spawn.runtime_session_id == session.id:
        return True
    if (
        spawn.runtime_session_id is not None
        or spawn.exited_at is not None
        or spawn.parent_session_id != session.parent_session_id
    ):
        return False
    spawn.runtime_session_id = session.id
    spawn.claimed_at = now()
    parent_id = session.parent_session_id
    visited = {session.id}
    root = session.id
    while parent_id is not None and parent_id not in visited:
        parent = db.scalar(
            select(models.RuntimeSession).where(
                models.RuntimeSession.account_id == spawn.account_id,
                models.RuntimeSession.id == parent_id,
            )
        )
        if parent is None:
            break
        root = parent.id
        visited.add(root)
        parent_id = parent.parent_session_id
    session.root_session_id = root
    db.flush()
    return True


def append_outcome(
    db: Session, spawn_id: UUID, *, commit: bool = True, **fields: Any
) -> models.SessionOutcome:
    """Append a declaration to the locked invocation."""
    result = models.SessionOutcome(
        spawn_id=spawn_id, created_at=func.clock_timestamp(), **fields
    )
    db.add(result)
    if commit:
        db.commit()
    else:
        db.flush()
    return result


def latest_outcome(db: Session, spawn_id: UUID) -> models.SessionOutcome | None:
    """Return the newest declaration for one invocation."""
    return db.scalar(
        select(models.SessionOutcome)
        .where(models.SessionOutcome.spawn_id == spawn_id)
        .order_by(
            models.SessionOutcome.created_at.desc(), models.SessionOutcome.id.desc()
        )
        .limit(1)
    )


def state(
    spawn: models.SessionSpawn, outcome: models.SessionOutcome | None = None
) -> str:
    """Derive the process state from recorded facts."""
    if spawn.finalized_at is None:
        if (
            spawn.claimed_at is None
            and spawn.last_heartbeat_at is None
            and spawn.exited_at is None
            and spawn.ticket_expires_at <= now()
        ):
            return "never_started"
        if outcome is not None and outcome.state == "needs_owner":
            return "needs_owner"
        return "expected" if spawn.claimed_at is None else "running"
    if spawn.stop_requested_at is not None:
        return "stopped"
    if outcome is not None:
        return "completed" if outcome.state == "clean" else outcome.state
    if spawn.exit_code or spawn.exit_signal:
        return "failed"
    return "ended_without_outcome"


def latest_spawns(
    db: Session, account_id: str, session_ids: Sequence[UUID]
) -> dict[UUID, models.SessionSpawn]:
    """Read the latest process invocation for each requested session."""
    if not session_ids:
        return {}
    spawn = models.SessionSpawn
    rows = db.scalars(
        select(spawn)
        .where(
            spawn.account_id == account_id, spawn.runtime_session_id.in_(session_ids)
        )
        .distinct(spawn.runtime_session_id)
        .order_by(spawn.runtime_session_id, spawn.created_at.desc(), spawn.id.desc())
    )
    return {row.runtime_session_id: row for row in rows if row.runtime_session_id}


def tree_sessions(
    db: Session, account_id: str, root_id: UUID
) -> Sequence[models.RuntimeSession]:
    """Walk children using the existing parent index, including legacy rows."""
    session = models.RuntimeSession
    tree = (
        select(session.id)
        .where(session.account_id == account_id, session.id == root_id)
        .cte(recursive=True)
    )
    tree = tree.union(
        select(session.id)
        .join(tree, session.parent_session_id == tree.c.id)
        .where(session.account_id == account_id)
    )
    return db.scalars(
        select(session).join(tree, session.id == tree.c.id).order_by(session.started_at)
    ).all()


def unclaimed_spawns(
    db: Session, account_id: str, parent_ids: Sequence[UUID]
) -> Sequence[models.SessionSpawn]:
    """Include process runs even when their harness never registered."""
    spawn = models.SessionSpawn
    return db.scalars(
        select(spawn)
        .where(
            spawn.account_id == account_id,
            spawn.parent_session_id.in_(parent_ids),
            spawn.runtime_session_id.is_(None),
        )
        .order_by(spawn.created_at)
    ).all()


def spawn_by_ticket(
    db: Session, account_id: str, ticket: str
) -> models.SessionSpawn | None:
    """Lock a spawn by secret after the session has already claimed it."""
    return db.scalar(
        select(models.SessionSpawn)
        .where(
            models.SessionSpawn.account_id == account_id,
            models.SessionSpawn.ticket_hash == sha256(ticket.encode()).hexdigest(),
        )
        .with_for_update()
    )


def latest_outcomes(
    db: Session, spawn_ids: Sequence[UUID]
) -> dict[UUID, models.SessionOutcome]:
    """Batch outcome lookup for a page of session rows."""
    if not spawn_ids:
        return {}
    outcome = models.SessionOutcome
    rows = db.scalars(
        select(outcome)
        .where(outcome.spawn_id.in_(spawn_ids))
        .distinct(outcome.spawn_id)
        .order_by(outcome.spawn_id, outcome.created_at.desc(), outcome.id.desc())
    )
    return {row.spawn_id: row for row in rows}


def newer_task_spawn(db: Session, spawn: models.SessionSpawn) -> bool:
    """Check whether a supervisor has already restarted the same task."""
    child = models.SessionSpawn
    if not spawn.task:
        return False
    return (
        db.scalar(
            select(child.id)
            .where(
                child.account_id == spawn.account_id,
                child.parent_session_id == spawn.parent_session_id,
                child.task == spawn.task,
                child.created_at > spawn.created_at,
            )
            .limit(1)
        )
        is not None
    )
