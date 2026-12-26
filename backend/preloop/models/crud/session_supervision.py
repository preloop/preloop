"""Transactional access to supervised process runs."""

from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from secrets import token_urlsafe
from typing import Any, NamedTuple
from uuid import UUID

from sqlalchemy import String, and_, case, func, or_, select, tuple_
from sqlalchemy.dialects.postgresql import array
from sqlalchemy.orm import Session, aliased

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


def lock_spawns(db: Session, account_id: str, spawn_ids: Iterable[UUID]) -> None:
    """Lock several invocations in id order, so that two callers cannot deadlock."""
    ids = sorted(set(spawn_ids))
    if ids:
        db.execute(
            select(models.SessionSpawn.id)
            .where(
                models.SessionSpawn.account_id == account_id,
                models.SessionSpawn.id.in_(ids),
            )
            .order_by(models.SessionSpawn.id)
            .with_for_update()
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


def has_spawn(db: Session, account_id: str, session_id: UUID) -> bool:
    """Whether ``preloop spawn`` started this session as its own process.

    Args:
        db: Database session.
        account_id: Account of the session.
        session_id: Runtime session to look up.

    Returns:
        True when an invocation of this account claimed the session.
    """
    return bool(
        db.scalar(
            select(models.SessionSpawn.id)
            .where(
                models.SessionSpawn.account_id == account_id,
                models.SessionSpawn.runtime_session_id == session_id,
            )
            .limit(1)
        )
    )


#: How long a session started for a continued worker may take to register.
CONTINUED_START_WINDOW = timedelta(minutes=15)


def continue_spawn(
    db: Session,
    previous: models.SessionSpawn,
    *,
    runtime_session_id: UUID | None,
    commit: bool = False,
) -> tuple[models.SessionSpawn, str]:
    """Record a new invocation that continues ``previous`` after a decision.

    A finalized invocation takes no further result, so a worker that is
    resumed or started again reports on a record of its own. It has the same
    parent, task and alias, which also ends the wait of the earlier question
    (see :func:`attention_results`). No supervisor process stands behind it.
    Its ticket travels with the command that continues the worker, and is
    how the result of that command finds this record again.

    Args:
        db: Database session.
        previous: The invocation whose worker asked and ended.
        runtime_session_id: The session that continues, when it is the same
            one (a resume). None for a new session, which is bound later.
        commit: Commit instead of flushing.

    Returns:
        The new invocation and its ticket.
    """
    moment = now()
    ticket = token_urlsafe(32)
    spawn = models.SessionSpawn(
        account_id=previous.account_id,
        parent_session_id=previous.parent_session_id,
        runtime_session_id=runtime_session_id,
        supervisor_key_id=None,
        ticket_hash=sha256(ticket.encode()).hexdigest(),
        # How long a new session may take to register before the record
        # reads as never started. A resumed session is claimed already.
        ticket_expires_at=moment
        + (CONTINUED_START_WINDOW if runtime_session_id is None else timedelta(0)),
        alias=previous.alias,
        task=previous.task,
        harness=previous.harness,
        model=previous.model,
        host=previous.host,
        claimed_at=moment if runtime_session_id is not None else None,
        continued_from_id=previous.id,
    )
    db.add(spawn)
    if commit:
        db.commit()
    else:
        db.flush()
    return spawn, ticket


def continued_spawn(
    db: Session, account_id: Any, ticket: str
) -> models.SessionSpawn | None:
    """Lock the open continued invocation that a command's ticket names.

    Args:
        db: Database session.
        account_id: Account of the command.
        ticket: The ticket the command carried.

    Returns:
        The invocation, or None for any other ticket and once it has ended.
    """
    spawn = spawn_by_ticket(db, str(account_id), ticket)
    if spawn is None or spawn.continued_from_id is None or spawn.finalized_at:
        return None
    return spawn


def bind_continued(
    db: Session, account_id: Any, ticket: str, runtime_session_id: UUID
) -> models.SessionSpawn | None:
    """Give a continued invocation the new session that was started for it.

    Args:
        db: Database session.
        account_id: Account of the command.
        ticket: The ticket the command carried.
        runtime_session_id: The session the harness started.

    Returns:
        The invocation when this call bound it, else None.
    """
    spawn = continued_spawn(db, account_id, ticket)
    if spawn is None or spawn.runtime_session_id is not None:
        return None
    spawn.runtime_session_id = runtime_session_id
    spawn.claimed_at = now()
    db.flush()
    return spawn


def finish_continued(
    db: Session,
    account_id: Any,
    ticket: str,
    *,
    failed: bool,
    started: bool = True,
) -> models.SessionSpawn | None:
    """End a continued invocation when its turn ended; nothing supervises it.

    Args:
        db: Database session.
        account_id: Account of the command.
        ticket: The ticket the command carried.
        failed: The turn ended in an error.
        started: The harness started or resumed the session. When it did not,
            the worker never ran again: the record is removed, so that the
            earlier question is the newest word of this task once more.

    Returns:
        The invocation when this call ended it, else None.
    """
    spawn = continued_spawn(db, account_id, ticket)
    if spawn is None:
        return None
    if failed and not started:
        db.delete(spawn)
        db.flush()
        return None
    moment = now()
    spawn.exited_at = moment
    spawn.exit_code = 1 if failed else 0
    spawn.finalized_at = moment
    db.flush()
    return spawn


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


def _private_among(
    db: Session, account_id: str, session_ids: Collection[UUID]
) -> set[UUID]:
    """Which of these sessions the private filter of Worker results hides.

    Gives the answer of :func:`private_aliases` for a few sessions. That filter
    first resolves every private session of the account with all descendants;
    here only the given sessions and their ancestors are read.

    Args:
        db: Database session.
        account_id: Account the sessions belong to.
        session_ids: Sessions to check.

    Returns:
        The ids to hide.
    """
    from .agent_settings import history_owner, private_aliases
    from .flow_visibility import ordinary_flow, ordinary_session_id

    session = models.RuntimeSession
    if not session_ids:
        return set()
    if history_owner(db, account_id):
        # The owner of private history sees some of it: keep that rule whole.
        return {
            found
            for hidden in private_aliases(db, account_id)
            for found in db.scalars(
                select(session.id).where(
                    session.id.in_(session_ids), session.id.in_(hidden)
                )
            )
        }
    flow = models.Flow
    if not db.scalar(
        select(
            select(flow.id)
            .where(flow.account_id == account_id, ~ordinary_flow())
            .exists()
        )
    ):
        return set()
    # UNION removes common paths and ends cycles of malformed parents.
    tree = (
        select(session.id.label("origin"), session.id.label("id"))
        .where(session.account_id == account_id, session.id.in_(session_ids))
        .cte(recursive=True)
    )
    tree = tree.union(
        select(
            tree.c.origin,
            func.unnest(array([session.parent_session_id, session.root_session_id])),
        )
        .join(session, session.id == tree.c.id)
        .where(session.account_id == account_id)
    )
    nodes = select(tree.c.id).where(tree.c.id.is_not(None)).distinct().cte()
    private = select(session.id).where(
        session.account_id == account_id,
        session.id.in_(select(nodes.c.id)),
        ~ordinary_session_id(session.id, account_id, ancestor_ids=select(nodes.c.id)),
    )
    return set(
        db.scalars(select(tree.c.origin).where(tree.c.id.in_(private)).distinct())
    )


def without_private(
    db: Session,
    account_id: str,
    rows: list[tuple[models.SessionSpawn, Any]],
) -> list[tuple[models.SessionSpawn, Any]]:
    """Drop invocations with a private parent or worker, as Worker results does."""
    hidden = _private_among(
        db,
        account_id,
        {
            found
            for spawn, _ in rows
            for found in (spawn.parent_session_id, spawn.runtime_session_id)
            if found is not None
        },
    )
    return [
        row
        for row in rows
        if row[0].parent_session_id not in hidden
        and row[0].runtime_session_id not in hidden
    ]


def _worker_query(
    db: Session,
    account_id: str,
    *,
    owner_id: UUID | None,
    parent_id: UUID | None = None,
    search: str | None = None,
    hide_private: bool = True,
) -> tuple[Any, Any]:
    """Visible invocations with a result, and the derived result column.

    Args:
        account_id: Account whose invocations are read.
        owner_id: Restrict to sessions this person owns (own-work rule).
        parent_id: Only children of this parent session.
        search: Case-insensitive match on task or alias.
        hide_private: Leave out private sessions. When False the caller must
            pass the rows through :func:`without_private`.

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
            or_(finalized, outcome.id.is_not(None)),
            *(_visible_spawns(db, account_id) if hide_private else ()),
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
    since: datetime | None = None,
) -> dict[str, int]:
    """Count visible results per outcome with the same scope as the page.

    Args:
        db: Database session.
        account_id: Account whose invocations are counted.
        owner_id: Restrict to sessions this person owns.
        parent_id: Only children of this parent session.
        search: Case-insensitive match on task or alias.
        since: Only workers whose process ended at this naive UTC time or
            later. A worker that still runs has not ended.

    Returns:
        Counts by result, plus ``exceptions`` and ``all``.
    """
    query, status = _worker_query(
        db, account_id, owner_id=owner_id, parent_id=parent_id, search=search
    )
    if since is not None:
        query = query.where(models.SessionSpawn.exited_at >= since)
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


def _restarted(account_id: Any, parent_id: Any, task: Any, created_at: Any) -> Any:
    """Whether the supervisor started the same task again, as one SQL predicate.

    Takes the values of one invocation or its columns, so the owner alert and
    the Inbox apply the same rule.
    """
    child = aliased(models.SessionSpawn)
    return (
        select(child.id)
        .where(
            child.account_id == account_id,
            child.parent_session_id == parent_id,
            child.task == task,
            child.created_at > created_at,
        )
        .exists()
    )


def newer_task_spawn(db: Session, spawn: models.SessionSpawn) -> bool:
    """Check whether a supervisor has already restarted the same task."""
    if not spawn.task:
        return False
    return bool(
        db.scalar(
            select(
                _restarted(
                    spawn.account_id,
                    spawn.parent_session_id,
                    spawn.task,
                    spawn.created_at,
                )
            )
        )
    )


def attention_results(
    db: Session,
    account_id: str,
    *,
    questions_since: datetime,
    failures_since: datetime,
    spawn_ids: Sequence[UUID] | None = None,
    before: tuple[datetime, UUID] | None = None,
    limit: int,
) -> list[tuple[models.SessionSpawn, models.SessionOutcome | None]]:
    """Results that still need a person, newest first, before visibility.

    The rules are those of the owner alert: a deliberate stop, a newer
    declaration and a restart of the same task each end the need. A failure
    also ends once the parent agent has taken the news into a turn, unless the
    owner was alerted: whoever was called must find what they were called for.

    Who may see a row is not decided here. Pass the rows through
    :func:`without_private` and :func:`owned_sessions`; resolving both for every
    session in the account first would cost far more than for these few. The
    limit therefore counts rows the caller may drop: read on with ``before``.

    Args:
        db: Database session.
        account_id: Account whose invocations are read.
        questions_since: Oldest question to return, naive UTC.
        failures_since: Oldest exit to return, naive UTC.
        spawn_ids: Only these invocations.
        before: Creation time and id of the last row of the previous batch.
        limit: Largest number of rows.

    Returns:
        Invocations with their latest declaration.
    """
    spawn, outcome = models.SessionSpawn, models.SessionOutcome
    note = models.AgentControlCommand
    query, status = _worker_query(db, account_id, owner_id=None, hide_private=False)
    handled_by_parent = (
        select(note.id)
        .where(
            note.account_id == spawn.account_id,
            note.command_id == spawn.parent_note_id,
            note.kind == "note",
            note.acknowledged_turn_id.is_not(None),
        )
        .exists()
    )
    restarted = and_(
        func.coalesce(spawn.task, "") != "",
        or_(
            _restarted(
                spawn.account_id, spawn.parent_session_id, spawn.task, spawn.created_at
            ),
            and_(
                spawn.parent_session_id.is_(None),
                _restarted(spawn.account_id, None, spawn.task, spawn.created_at),
            ),
        ),
    )
    query = query.where(
        spawn.stop_requested_at.is_(None),
        or_(
            spawn.finalized_at.is_(None),
            spawn.finalized_at >= min(questions_since, failures_since),
        ),
        or_(
            and_(status == "needs_owner", outcome.created_at >= questions_since),
            # A worker that is still running can yet correct a failure.
            and_(
                status.in_(("failed", "ended_without_outcome")),
                spawn.finalized_at >= failures_since,
                or_(
                    status != "failed",
                    spawn.owner_alert_state == "failed",
                    ~handled_by_parent,
                ),
            ),
        ),
    )
    if spawn_ids is not None:
        query = query.where(spawn.id.in_(spawn_ids))
    if before is not None:
        query = query.where(tuple_(spawn.created_at, spawn.id) < before)
    # Few invocations need a person, so look for a restart only among those.
    # Without the fence it is looked up for every invocation of the window.
    found = (
        query.with_only_columns(spawn.id.label("spawn_id"), outcome.id.label("result"))
        .cte("found")
        .prefix_with("MATERIALIZED")
    )
    rows = db.execute(
        select(spawn, outcome)
        .join(found, found.c.spawn_id == spawn.id)
        .outerjoin(outcome, outcome.id == found.c.result)
        .where(~restarted)
        .order_by(spawn.created_at.desc(), spawn.id.desc())
        .limit(limit)
    )
    return [(run, declaration) for run, declaration in rows]


def closed_pull_requests(
    db: Session, account_id: str, keys: Collection[str]
) -> set[str]:
    """Which of these pull requests Preloop has recorded as merged or closed.

    Args:
        db: Database session.
        account_id: Account the pull requests are recorded in.
        keys: Normalized pull request URLs.

    Returns:
        The keys that need no more work. An unknown one is not among them.
    """
    if not keys:
        return set()
    pull = models.IssueCostPullRequest
    return set(
        db.scalars(
            select(pull.pr_key).where(
                pull.account_id == account_id,
                pull.pr_key.in_(keys),
                or_(
                    pull.state.in_(("merged", "closed")),
                    pull.merged_at.is_not(None),
                ),
            )
        )
    )


def picked_up_by_parent(
    db: Session, account_id: str, spawn_ids: Collection[UUID]
) -> set[UUID]:
    """Invocations whose news the parent handled with a person since.

    The parent session took the note about this worker into a turn, and a
    person has prompted that session after that. Reads one session from the
    moment of the note on, and stops at the first prompt.

    Args:
        db: Database session.
        account_id: Account of the invocations.
        spawn_ids: Invocations to check.

    Returns:
        The ids of those that were picked up.
    """
    if not spawn_ids:
        return set()
    from .runtime_session_activity import prompt_boundary

    spawn, note = models.SessionSpawn, models.AgentControlCommand
    activity = models.RuntimeSessionActivity
    prompted = (
        select(activity.id)
        .where(
            activity.account_id == spawn.account_id,
            activity.runtime_session_id == spawn.parent_session_id,
            activity.timestamp > note.acked_at,
            prompt_boundary(),
            # A subagent that starts writes a prompt row as well.
            func.coalesce(activity.metadata_["subagent"].astext, "false") != "true",
        )
        .correlate(spawn, note)
        .exists()
    )
    return set(
        db.scalars(
            select(spawn.id)
            .join(
                note,
                and_(
                    note.account_id == spawn.account_id,
                    note.command_id == spawn.parent_note_id,
                ),
            )
            .where(
                spawn.account_id == account_id,
                spawn.id.in_(spawn_ids),
                note.kind == "note",
                note.acknowledged_turn_id.is_not(None),
                prompted,
            )
        )
    )


def owned_sessions(
    db: Session, account_id: str, owner_id: UUID, session_ids: Sequence[UUID]
) -> set[UUID]:
    """The given sessions this person owns, by the rule of Worker results."""
    if not session_ids:
        return set()
    return set(
        db.scalars(
            _owned_sessions(account_id, owner_id).where(
                models.RuntimeSession.id.in_(session_ids)
            )
        )
    )


def declared_results(
    db: Session, account_id: str, outcome_ids: Sequence[UUID]
) -> list[tuple[models.SessionSpawn, models.SessionOutcome]]:
    """Exact declarations and their invocations, without private aliases."""
    if not outcome_ids:
        return []
    spawn, outcome = models.SessionSpawn, models.SessionOutcome
    rows = db.execute(
        select(spawn, outcome)
        .join(outcome, outcome.spawn_id == spawn.id)
        .where(
            spawn.account_id == account_id,
            outcome.id.in_(outcome_ids),
        )
    )
    return without_private(db, account_id, [(run, result) for run, result in rows])


class SessionLabel(NamedTuple):
    """What a list says about a session: its name, and whether it ended."""

    id: UUID
    alias: str | None
    title: str | None
    ended_at: datetime | None
    #: The managed agent the session runs as; None for any other principal.
    agent: str | None = None


def session_labels(
    db: Session, account_id: str, session_ids: Sequence[UUID]
) -> dict[UUID | None, SessionLabel]:
    """Name the workers and parents of a batch of invocations at once."""
    if not session_ids:
        return {}
    session = models.RuntimeSession
    rows = db.execute(
        select(
            session.id,
            session.alias,
            session.title,
            session.ended_at,
            case(
                (
                    session.runtime_principal_type == "managed_agent",
                    session.runtime_principal_name,
                )
            ),
        ).where(session.account_id == account_id, session.id.in_(session_ids))
    )
    return {row.id: SessionLabel(*row) for row in rows}


def sessions_by_id(
    db: Session, account_id: str, session_ids: Sequence[UUID]
) -> list[models.RuntimeSession]:
    """Read a few complete sessions of this account."""
    if not session_ids:
        return []
    session = models.RuntimeSession
    return list(
        db.scalars(
            select(session).where(
                session.account_id == account_id, session.id.in_(session_ids)
            )
        )
    )


#: Marks the dismissal row of a question that was answered from the Inbox:
#: ``answer:<outcome id>:<note or command id>``. The delivery state of the
#: answer stays on the note, so an answer that never arrived hides nothing.
ANSWER_PREFIX = "answer:"
#: Stands for the command id while an answer is on its way to the session.
ANSWER_SENDING = "sending"


@dataclass(frozen=True)
class WorkerAnswer:
    """One answer given from the Inbox and what became of its delivery."""

    outcome_id: UUID
    answered_at: datetime
    answered_by_id: UUID | None
    note: models.AgentControlCommand | None
    sending: bool = False
    #: The receipt row as stored; it carries what the answer did next.
    fingerprint: str = ""


def worker_answers(
    db: Session,
    account_id: str,
    *,
    item_ids: Collection[str] | None = None,
    since: datetime | None = None,
    limit: int | None = None,
) -> dict[str, WorkerAnswer]:
    """Read answers given to workers, newest first, by Inbox item id.

    Answers are kept for the life of an account, so bound the read: by the
    items it is for, or by time and number.

    Args:
        db: Database session.
        account_id: Account whose answers are read.
        item_ids: Only answers to these items.
        since: Oldest answer, naive UTC.
        limit: Largest number of answers.

    Returns:
        The answers by item id.
    """
    if item_ids is not None and not item_ids:
        return {}
    receipt, note = models.AttentionDismissal, models.AgentControlCommand
    query = (
        select(receipt, note)
        .outerjoin(
            note,
            and_(
                # A shared agent keeps its commands in its own account.
                or_(
                    note.account_id == receipt.account_id,
                    note.consuming_account_id == receipt.account_id,
                ),
                note.command_id == func.split_part(receipt.fingerprint, ":", 3),
            ),
        )
        .where(
            receipt.account_id == account_id,
            receipt.fingerprint.startswith(ANSWER_PREFIX),
        )
    )
    if item_ids is not None:
        query = query.where(receipt.item_id.in_(item_ids))
    if since is not None:
        query = query.where(receipt.created_at >= since)
    query = query.order_by(receipt.created_at.desc(), receipt.id.desc())
    rows = db.execute(query.limit(limit) if limit is not None else query)
    answers = {}
    for row, record in rows:
        try:
            outcome_id = UUID(row.fingerprint.split(":")[1])
        except (IndexError, ValueError):
            continue
        answers[row.item_id] = WorkerAnswer(
            outcome_id,
            row.created_at,
            row.dismissed_by_user_id,
            record,
            sending=row.fingerprint.endswith(f":{ANSWER_SENDING}"),
            fingerprint=row.fingerprint,
        )
    return answers
