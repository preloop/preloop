"""Transactional access to supervised process runs."""

from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from secrets import token_urlsafe
from typing import Any
from uuid import UUID

from sqlalchemy import String, and_, case, func, or_, select
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud.flow_visibility import ordinary_session_id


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


def _owned_sessions(account_id: str, owner_id: UUID) -> Any:
    """Resolve source before principal, as in runtime_session.owner_user_ids_for."""
    session = models.RuntimeSession
    agent = models.ManagedAgent
    matches = []
    for kind, identity in (
        (session.session_source_type, session.session_source_id),
        (session.runtime_principal_type, session.runtime_principal_id),
    ):
        matches.extend(
            [
                and_(kind == "managed_agent", agent.id.cast(String) == identity),
                and_(
                    agent.session_source_type == kind,
                    agent.session_source_id == func.split_part(identity, ":", 1),
                ),
            ]
        )
    owner = (
        select(agent.owner_user_id)
        .where(agent.account_id == account_id, or_(*matches))
        .order_by(
            case(*[(match, rank) for rank, match in enumerate(matches)]),
            case(
                {"active": 0, "suspended": 1, "decommissioned": 2},
                value=agent.lifecycle_state,
                else_=99,
            ),
            agent.created_at.desc(),
            agent.id.desc(),
        )
        .correlate(session)
        .limit(1)
        .scalar_subquery()
    )
    return select(session.id).where(session.account_id == account_id, owner == owner_id)


def _visible_spawns(db: Session, account_id: str) -> list[Any]:
    """Hide a private parent even when its worker remains unclaimed."""
    from .agent_settings import private_aliases

    spawn = models.SessionSpawn
    return [
        or_(column.is_(None), column.notin_(hidden))
        for hidden in private_aliases(db, account_id)
        for column in (spawn.parent_session_id, spawn.runtime_session_id)
    ]


def _worker_query(
    db: Session,
    account_id: str,
    *,
    owner_id: UUID | None,
    parent_id: UUID | None = None,
    search: str | None = None,
) -> tuple[Any, Any]:
    """Visible invocations with a result, and the derived result column.

    Args:
        account_id: Account whose invocations are read.
        owner_id: Restrict to sessions this person owns (own-work rule).
        parent_id: Only children of this parent session.
        search: Case-insensitive match on task or alias.

    Returns:
        The select over (spawn, latest outcome) and its result expression.
    """
    spawn = models.SessionSpawn
    outcome = models.SessionOutcome
    latest = (
        select(outcome.id)
        .where(outcome.spawn_id == spawn.id)
        .order_by(outcome.created_at.desc(), outcome.id.desc())
        .correlate(spawn)
        .limit(1)
        .scalar_subquery()
    )
    finalized = spawn.finalized_at.is_not(None)
    status = case(
        (and_(finalized, spawn.stop_requested_at.is_not(None)), "stopped"),
        (outcome.id.is_not(None), outcome.state),
        (or_(spawn.exit_code != 0, spawn.exit_signal != 0), "failed"),
        else_="ended_without_outcome",
    )
    query = (
        select(spawn, outcome)
        .outerjoin(outcome, outcome.id == latest)
        .where(
            spawn.account_id == account_id,
            ordinary_session_id(
                func.coalesce(spawn.runtime_session_id, spawn.parent_session_id),
                account_id,
            ),
            or_(finalized, outcome.id.is_not(None)),
            *_visible_spawns(db, account_id),
        )
    )
    if owner_id is not None:
        target = func.coalesce(spawn.runtime_session_id, spawn.parent_session_id)
        query = query.where(target.in_(_owned_sessions(account_id, owner_id)))
    if parent_id is not None:
        query = query.where(spawn.parent_session_id == parent_id)
    if search:
        pattern = (
            "%"
            + search.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            + "%"
        )
        query = query.where(
            or_(
                spawn.task.ilike(pattern, escape="\\"),
                spawn.alias.ilike(pattern, escape="\\"),
            )
        )
    return query, status


#: Results grouped under "exceptions"; Stopped stays separate.
EXCEPTION_RESULTS = ("needs_owner", "failed", "ended_without_outcome")


def worker_results(
    db: Session,
    account_id: str,
    *,
    owner_id: UUID | None = None,
    result: str | None = None,
    parent_id: UUID | None = None,
    search: str | None = None,
    limit: int = 20,
    offset: int = 0,
) -> list[tuple[models.SessionSpawn, models.SessionOutcome | None]]:
    """Page invocations by start time, filtering their latest declaration first."""
    spawn = models.SessionSpawn
    query, status = _worker_query(
        db, account_id, owner_id=owner_id, parent_id=parent_id, search=search
    )
    if result == "exceptions":
        query = query.where(status.in_(EXCEPTION_RESULTS))
    elif result:
        query = query.where(status == result)
    page = (
        query.order_by(spawn.created_at.desc(), spawn.id.desc())
        .offset(offset)
        .limit(limit)
    )
    return [(run, declaration) for run, declaration in db.execute(page)]


def worker_result_counts(
    db: Session,
    account_id: str,
    *,
    owner_id: UUID | None = None,
    parent_id: UUID | None = None,
    search: str | None = None,
) -> dict[str, int]:
    """Count visible results per outcome with the same scope as the page.

    Args:
        db: Database session.
        account_id: Account whose invocations are counted.
        owner_id: Restrict to sessions this person owns.
        parent_id: Only children of this parent session.
        search: Case-insensitive match on task or alias.

    Returns:
        Counts by result, plus ``exceptions`` and ``all``.
    """
    query, status = _worker_query(
        db, account_id, owner_id=owner_id, parent_id=parent_id, search=search
    )
    grouped = query.with_only_columns(status.label("result"), func.count()).group_by(
        status
    )
    counts = {str(name): int(total) for name, total in db.execute(grouped)}
    counts["exceptions"] = sum(counts.get(name, 0) for name in EXCEPTION_RESULTS)
    counts["all"] = sum(
        total for name, total in counts.items() if name not in ("exceptions",)
    )
    return counts


def worker_by_spawn(
    db: Session,
    account_id: str,
    spawn_id: UUID,
    *,
    owner_id: UUID | None = None,
) -> tuple[models.SessionSpawn, models.SessionOutcome | None] | None:
    """Read one visible invocation by spawn id, registered or not.

    Args:
        db: Database session.
        account_id: Account the caller acts in.
        spawn_id: The invocation to read.
        owner_id: Restrict to sessions this person owns; an unclaimed worker
            is visible through its parent.

    Returns:
        The invocation and its latest declaration, or None when hidden.
    """
    spawn = models.SessionSpawn
    row = db.scalar(
        select(spawn).where(
            spawn.account_id == account_id,
            spawn.id == spawn_id,
            *_visible_spawns(db, account_id),
        )
    )
    if row is None:
        return None
    if owner_id is not None:
        target = row.runtime_session_id or row.parent_session_id
        visible = db.scalar(
            _owned_sessions(account_id, owner_id).where(
                models.RuntimeSession.id == target
            )
        )
        if visible is None:
            return None
    return row, latest_outcome(db, row.id)


def tree_sessions(
    db: Session, account_id: str, root_id: UUID, owner_id: UUID | None = None
) -> Sequence[models.RuntimeSession]:
    """Walk children using the existing parent index, including legacy rows."""
    from .agent_settings import private_aliases

    session = models.RuntimeSession
    visible = [session.id.notin_(hidden) for hidden in private_aliases(db, account_id)]
    tree = (
        select(session.id)
        .where(session.account_id == account_id, session.id == root_id, *visible)
        .cte(recursive=True)
    )
    children = (
        select(session.id)
        .join(tree, session.parent_session_id == tree.c.id)
        .where(session.account_id == account_id, *visible)
    )
    if owner_id is not None:
        children = children.where(session.id.in_(_owned_sessions(account_id, owner_id)))
    tree = tree.union(children)
    return db.scalars(
        select(session)
        .join(tree, session.id == tree.c.id)
        .where(ordinary_session_id(session.id, account_id))
        .order_by(session.started_at)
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
