"""Supervised workers in the console Inbox: questions and failures.

A worker that needs its owner is a question, a worker that failed or ended
without a report is a failure. Rows follow the rules of the owner alert (see
``session_supervision.attention_results``) and the visibility of Worker
results, so the Inbox shows what the alert announced and nothing more.

An answer is text for an agent. A worker that is still running reads it
itself. A worker that has exited cannot be resumed: its parent was told about
the question and decides what runs next, so the answer goes to the parent.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any
from uuid import UUID

from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import crud_user, session_supervision
from preloop.models.crud.session_supervision import SessionLabel

if TYPE_CHECKING:
    from preloop.models.crud.console_inbox import InboxAccess, InboxEntry
    from preloop.models.crud.console_inbox_notices import InboxCoverage

#: After a week a question or a failure is no longer news. It is settled.
OLD_AFTER = timedelta(days=7)
#: How long settled rows stay in the Earlier group of the Inbox.
HISTORY_WINDOW = timedelta(days=30)
#: Bounds a runaway account; the count is then reported as partial.
ROW_LIMIT = 2000
#: Reads of ``ROW_LIMIT`` rows made to get past those the person may not see.
MAX_BATCHES = 5
ITEM_PREFIX = "worker:"
#: Longest answer: with the question, it fits one operator note.
ANSWER_LIMIT = 2000
#: How long a claim hides a question while its answer is being sent.
SENDING_WINDOW = timedelta(minutes=1)
#: Longest part of a question quoted to a parent.
QUOTE_LIMIT = 300
#: Note states that say an answer will never be read.
LOST = frozenset({"expired", "undeliverable", "failed", "cancelled"})


def item_id(spawn_id: UUID) -> str:
    """The Inbox id of one supervised invocation."""
    return f"{ITEM_PREFIX}{spawn_id}"


def _line(text: str | None, size: int = 160) -> str:
    """Collapse worker text to one bounded line for a row."""
    line = " ".join((text or "").split())
    return line if len(line) <= size else line[: size - 1].rstrip() + "…"


def _iso(value: datetime | None) -> str | None:
    return value.replace(tzinfo=UTC).isoformat() if value else None


def session_name(session: SessionLabel | None) -> str | None:
    """The name a session has on the Sessions page, if any."""
    if session is None:
        return None
    return (session.alias or "").strip() or _line(session.title, 80) or None


def _reader(kind: str, session: SessionLabel) -> dict[str, Any]:
    """Name the reader of an answer.

    ``name`` may be the title, which is often the first prompt. ``alias`` and
    ``agent`` say who it is, so a reader need not take a prompt for a name.
    """
    return {
        "kind": kind,
        "session_id": str(session.id),
        "name": session_name(session),
        "alias": (session.alias or "").strip() or None,
        "agent": (session.agent or "").strip() or None,
    }


@dataclass(frozen=True)
class AnswerTarget:
    """The session an answer goes to, and what it is to the worker."""

    kind: str
    session: SessionLabel

    def to_dict(self) -> dict[str, Any]:
        """Name the target for the row that says where the answer goes."""
        return _reader(self.kind, self.session)


def answer_target(
    spawn: models.SessionSpawn,
    worker: SessionLabel | None,
    parent: SessionLabel | None,
) -> AnswerTarget | None:
    """Find who can use an answer: the running worker, else its parent.

    Args:
        spawn: The invocation that asked.
        worker: Its own session, when it registered.
        parent: The session that started it, when it still exists.

    Returns:
        The session to write to, or None when nobody is left to read it.
    """
    running = spawn.finalized_at is None
    if worker is not None and running and worker.ended_at is None:
        return AnswerTarget("worker", worker)
    if parent is not None:
        return AnswerTarget("parent", parent)
    return AnswerTarget("worker", worker) if worker is not None else None


@dataclass(frozen=True)
class AnswerDelivery:
    """How text reaches a session: as a prompt, or as a note its hooks read."""

    mode: str
    queued: bool = False
    reason: str | None = None
    agent_id: UUID | None = None
    #: Set when nothing can reach the session: why, and how to resume it.
    blocked: dict[str, str | None] | None = None
    #: The control mode's reason code, for a caller that plans by it.
    reason_code: str | None = None

    def to_dict(self) -> dict[str, Any]:
        """The part a reader needs before and after sending."""
        return {"mode": self.mode, "queued": self.queued, "reason": self.reason}


def answer_delivery(
    db: Session, account_id: str, session: models.RuntimeSession
) -> AnswerDelivery:
    """Decide how an answer reaches a session.

    An answer is a follow-up, so it is a prompt wherever the session has a
    managed agent that takes prompts, also in the middle of a turn. The checks
    are those of the Agent Control prompt route. A note is left only when no
    managed agent can take a prompt.
    """
    from preloop.api.endpoints.agent_control import HOOK_QUEUED_REASON_CODES
    from preloop.services.agent_control_dispatch import (
        BUSY_TURN_STATES,
        agent_has_control_config,
        native_control_session,
        resolve_session_control_mode,
        resume_command,
        session_reachable_by_control,
    )

    decision = resolve_session_control_mode(db, account_id=account_id, session=session)
    agent = decision.agent
    native = native_control_session(agent, session)
    command = decision.mode == "command"
    if agent is not None and agent.lifecycle_state == "active":
        pane = (session.terminal_location or {}).get("multiplexer") == "herdr"
        takes_prompt = (
            command or decision.reason_code in HOOK_QUEUED_REASON_CODES
            if native
            else command and session_reachable_by_control(agent, session)
        )
        if takes_prompt and (
            (native and pane)
            or agent_has_control_config(
                db, account_id=str(agent.account_id), agent=agent
            )
        ):
            busy = session.ended_at is None and session.turn_state in BUSY_TURN_STATES
            return AnswerDelivery(
                "prompt",
                queued=not command or decision.queued or busy,
                reason=decision.reason,
                agent_id=agent.id,
                reason_code=decision.reason_code,
            )
    ended = session.ended_at is not None and not command
    # The codes for which a note still finds a hook of an open native session.
    waits = decision.reason_code in HOOK_QUEUED_REASON_CODES | {"session_owner_unknown"}
    if ended or (native and not command and not waits):
        return AnswerDelivery(
            "note",
            blocked={
                "code": decision.reason_code or "session_ended",
                "message": decision.reason or "The session has ended.",
                "resume_command": resume_command(session, agent),
            },
        )
    return AnswerDelivery("note", reason=decision.reason)


def _quoted(text: str | None, size: int) -> str:
    """Agent text on one line that cannot close the quotes around it."""
    return " ".join((text or "").split()).replace('"', "'")[:size]


def _parent_preface(spawn: models.SessionSpawn, outcome: models.SessionOutcome) -> str:
    """What a parent reads before an answer meant for its worker.

    The mobile apps send this same text themselves, so a parent sees one form
    whichever client was used. Change it only together with them. The question
    is an agent's text: it is marked as a quote so that it does not read as an
    instruction from the person who answers.
    """
    alias = _quoted(spawn.alias, 80)
    worker = f'worker "{alias}"' if alias else "a worker"
    question = _quoted(outcome.question, QUOTE_LIMIT)
    if len(" ".join((outcome.question or "").split())) > QUOTE_LIMIT:
        question += "…"
    return (
        f"Answer for {worker} ({spawn.id}).\n\n"
        "Quoted from the worker's report, not written by me: "
        f'"{question}"\n\nMy answer: '
    )


def answer_text(
    spawn: models.SessionSpawn, outcome: models.SessionOutcome, kind: str, answer: str
) -> str:
    """The complete text the agent reads; a worker gets the answer alone."""
    return answer if kind == "worker" else _parent_preface(spawn, outcome) + answer


def _given_answer(
    spawn: models.SessionSpawn,
    outcome: models.SessionOutcome,
    note: models.AgentControlCommand | None,
) -> str | None:
    """What the person typed, taken back out of the stored text."""
    if note is None:
        return None
    from preloop.services.continuation import answer_in

    text = note.body or ((note.envelope or {}).get("payload") or {}).get("text") or ""
    # A resumed or restarted worker reads more than the answer.
    return answer_in(text) or text.removeprefix(_parent_preface(spawn, outcome)) or None


def _lost(note: models.AgentControlCommand | None, now: datetime) -> str | None:
    """How an answer failed to arrive, or None while it may still be read."""
    if note is None:
        return None
    if note.status in LOST:
        return note.status
    waiting = note.status in ("pending", "claimed")
    return "expired" if waiting and note.expires_at and note.expires_at < now else None


def failure_words(
    spawn: models.SessionSpawn, outcome: models.SessionOutcome | None, state: str
) -> str:
    """The failure in one line: the worker's words, else the process facts.

    Public because an enterprise plugin depends on it: the worker push uses
    these words, so that a push and the Inbox cannot disagree. Keep the name
    and the signature.

    Args:
        spawn: The invocation that failed.
        outcome: Its newest declaration, if any.
        state: The attention state, for example ``ended_without_outcome``.

    Returns:
        One bounded line.
    """
    if outcome is not None and (outcome.summary or "").strip():
        return _line(outcome.summary)
    if state == "ended_without_outcome":
        return "Exited normally without recording a result"
    if spawn.exit_signal:
        return f"Ended by signal {spawn.exit_signal} without recording a result"
    if spawn.exit_code:
        return f"Exit code {spawn.exit_code}, no result recorded"
    return "No reason was given"


#: The earlier name, which an enterprise plugin may still import.
_failure_words = failure_words


def _evidence(
    spawn: models.SessionSpawn,
    outcome: models.SessionOutcome | None,
    state: str,
    parent: SessionLabel | None,
) -> dict[str, Any]:
    """The recorded facts, without supervisor ids or credentials."""
    return {
        "source": "worker",
        "worker_state": state,
        "spawn_id": str(spawn.id),
        "worker": spawn.alias,
        "task": spawn.task,
        "session_id": str(spawn.runtime_session_id)
        if spawn.runtime_session_id
        else None,
        "parent_session_id": str(parent.id) if parent else None,
        "parent": session_name(parent),
        "running": spawn.finalized_at is None,
        "outcome_id": str(outcome.id) if outcome else None,
        "question": outcome.question if outcome and state == "needs_owner" else None,
        "summary": outcome.summary if outcome else None,
        "links": list(outcome.pull_requests or []) if outcome else [],
        "exit_code": spawn.exit_code,
        "exit_signal": spawn.exit_signal,
        "exited_at": _iso(spawn.exited_at),
    }


def _where(
    spawn: models.SessionSpawn, parent: SessionLabel | None, *, worker: bool = False
) -> str:
    """Task and parent, the part of a row that says which work this is.

    A parent is named by its alias or its agent. Its title is often the first
    prompt of a person, which says nothing about this worker.
    """
    name = ((parent.alias or "").strip() or parent.agent or "") if parent else ""
    parts = [
        _line(spawn.alias, 80) if worker else "",
        _line(spawn.task, 80),
        f"under {name}" if name else "",
    ]
    return " · ".join(part for part in parts if part)


def _settled(
    db: Session,
    account_id: str,
    rows: Sequence[tuple[models.SessionSpawn, models.SessionOutcome | None]],
    moment: datetime,
) -> dict[UUID, dict[str, str]]:
    """Why each of these results needs nobody any more, by invocation.

    Args:
        db: Active session.
        account_id: Account of the invocations.
        rows: Invocations with their newest declaration.
        moment: Current time, naive UTC.

    Returns:
        The reason and its text. A result that still needs a person is absent.
    """
    from preloop.services.flow_pr_binding import normalize_pr_url

    pulls = {
        spawn.id: {normalize_pr_url(str(url)) for url in outcome.pull_requests or []}
        for spawn, outcome in rows
        if outcome is not None
    }
    closed = session_supervision.closed_pull_requests(
        db, account_id, {key for keys in pulls.values() for key in keys if key}
    )
    picked_up = session_supervision.picked_up_by_parent(
        db,
        account_id,
        [
            spawn.id
            for spawn, outcome in rows
            if outcome and outcome.state == "needs_owner" and spawn.parent_note_id
        ],
    )
    settled: dict[UUID, tuple[str, str]] = {}
    for spawn, outcome in rows:
        keys = pulls.get(spawn.id)
        asked = outcome is not None and outcome.state == "needs_owner"
        at = outcome.created_at if asked and outcome else spawn.finalized_at
        if keys and keys <= closed:
            one = len(keys) == 1
            settled[spawn.id] = (
                "work_closed",
                "Its pull request is merged or closed"
                if one
                else "Its pull requests are merged or closed",
            )
        elif spawn.id in picked_up:
            settled[spawn.id] = (
                "picked_up",
                "The session that started it picked this up",
            )
        elif outcome is None and spawn.exit_code == 0 and not spawn.exit_signal:
            settled[spawn.id] = ("exited_normally", "Exited normally without a report")
        elif at is not None and moment - at > OLD_AFTER:
            settled[spawn.id] = ("old", "Older than 7 days")
    return {
        key: {"reason": reason, "text": text} for key, (reason, text) in settled.items()
    }


def _asker(spawn: models.SessionSpawn, worker: SessionLabel | None) -> dict[str, Any]:
    """Whether the worker of a row still runs."""
    ended = spawn.finalized_at or (worker.ended_at if worker else None)
    return {
        "state": "ended" if ended else "running",
        "session_id": str(spawn.runtime_session_id)
        if spawn.runtime_session_id
        else None,
        "since": _iso(ended or spawn.claimed_at),
    }


def visible_rows(
    db: Session,
    user: models.User,
    rows: Sequence[tuple[models.SessionSpawn, Any]],
) -> tuple[
    list[tuple[models.SessionSpawn, Any]],
    dict[UUID | None, SessionLabel],
]:
    """Apply the visibility rules, and read the sessions this person may see.

    A member kept to their own work sees a worker through its own session, or
    through its parent while it never registered, exactly as in Worker
    results. A parent that belongs to somebody else is not named.

    Public because an enterprise plugin depends on it: the worker push applies
    the same rules before it names a worker or its parent, so that a push and
    the Inbox cannot disagree. Keep the name and the signature.

    Args:
        db: Active session.
        user: The person who reads the rows.
        rows: Invocations, each with any value that belongs to it.

    Returns:
        The rows this person may see, and the sessions they may see by id.
    """
    from preloop.services.member_scope import own_work_user_id

    account_id = str(user.account_id)
    rows = session_supervision.without_private(db, account_id, list(rows))
    ids = {
        found
        for spawn, _ in rows
        for found in (spawn.runtime_session_id, spawn.parent_session_id)
        if found is not None
    }
    owner = own_work_user_id(db, user) if rows else None
    if owner is not None:
        ids = session_supervision.owned_sessions(db, account_id, owner, list(ids))
        rows = [
            row
            for row in rows
            if (row[0].runtime_session_id or row[0].parent_session_id) in ids
        ]
    return list(rows), session_supervision.session_labels(db, account_id, list(ids))


#: The earlier name, which an enterprise plugin may still import.
_visible_rows = visible_rows


def visible_target(
    db: Session, user: models.User, spawn: models.SessionSpawn
) -> AnswerTarget | None:
    """Find the reader of an answer among the sessions this person may see."""
    _, sessions = visible_rows(db, user, [(spawn, None)])
    return answer_target(
        spawn,
        sessions.get(spawn.runtime_session_id),
        sessions.get(spawn.parent_session_id),
    )


def waiting_entries(
    db: Session,
    user: models.User,
    access: InboxAccess,
    now: datetime,
    *,
    kind: str | None = None,
    spawn_ids: Sequence[UUID] | None = None,
    coverage: InboxCoverage | None = None,
) -> list[InboxEntry]:
    """Worker questions and failures this person may see, before dismissals.

    Args:
        db: Active session.
        user: The caller.
        access: The caller's rights per source.
        now: Current time.
        kind: ``questions`` or ``failures``; both when None.
        spawn_ids: Only these invocations.
        coverage: Marked partial when the read was cut off.

    Returns:
        One entry per worker, with ``settled`` on those that need nobody any
        more. An answered question is left out for as long as its answer can
        still arrive.
    """
    if not access.view_sessions or not user.is_active:
        return []
    from preloop.models.crud.console_inbox import PRIORITY, InboxEntry
    from preloop.models.crud.console_inbox_notices import bounded

    account_id = str(user.account_id)
    moment = now.astimezone(UTC).replace(tzinfo=None)
    rows: list[tuple[models.SessionSpawn, models.SessionOutcome | None]] = []
    sessions: dict[UUID | None, SessionLabel] = {}
    before = None
    for _ in range(MAX_BATCHES):
        found = session_supervision.attention_results(
            db,
            account_id,
            questions_since=moment - HISTORY_WINDOW,
            failures_since=moment - HISTORY_WINDOW,
            spawn_ids=spawn_ids,
            before=before,
            limit=ROW_LIMIT + 1,
        )
        # Hidden rows count towards the limit of one read, not of the result.
        seen, named = visible_rows(db, user, found)
        rows += seen
        sessions |= named
        if len(found) <= ROW_LIMIT or len(rows) > ROW_LIMIT:
            break
        before = (found[-1][0].created_at, found[-1][0].id)
    else:
        if coverage is not None:
            coverage.partial = True
    rows = list(bounded(rows, ROW_LIMIT, coverage))
    answers: dict[str, session_supervision.WorkerAnswer] = {}
    asked = [
        item_id(spawn.id)
        for spawn, outcome in rows
        if outcome and outcome.state == "needs_owner"
    ]
    if asked:
        answers = session_supervision.worker_answers(db, account_id, item_ids=asked)
    settled = _settled(db, account_id, rows, moment)
    entries = []
    for spawn, outcome in rows:
        state = session_supervision.state(spawn, outcome)
        if state not in session_supervision.EXCEPTION_RESULTS:
            continue
        question = state == "needs_owner"
        if kind is not None and (kind == "questions") != question:
            continue
        parent = sessions.get(spawn.parent_session_id)
        evidence = _evidence(spawn, outcome, state, parent)
        key = item_id(spawn.id)
        at = outcome.created_at if question and outcome else spawn.finalized_at
        revision = f"{state}:{outcome.id if outcome else 'exit'}"
        if question:
            given = answers.get(key)
            if given and outcome and given.outcome_id == outcome.id:
                lost = _lost(given.note, now)
                # A claim left by a crash must not hide the question for long.
                stale = given.sending and moment - given.answered_at > SENDING_WINDOW
                if lost is None and not stale:
                    continue
                if lost is not None:
                    evidence["undelivered_answer"] = {
                        "state": lost,
                        "at": _iso(given.answered_at),
                        "text": _given_answer(spawn, outcome, given.note),
                    }
                    revision += f":{lost}"
            target = answer_target(
                spawn, sessions.get(spawn.runtime_session_id), parent
            )
            evidence["answer_to"] = target.to_dict() if target else None
            evidence["can_answer"] = access.answer_workers and target is not None
        words = (
            _line(outcome.question, 300)
            if question and outcome
            else failure_words(spawn, outcome, state)
        )
        ending = {
            "needs_owner": "",
            "failed": "failed",
            "ended_without_outcome": "ended without a report",
        }[state]
        where = _where(spawn, parent, worker=question)
        stamp = (at or spawn.created_at).replace(tzinfo=UTC)
        entries.append(
            InboxEntry(
                id=key,
                kind="questions" if question else "failures",
                priority=PRIORITY["questions" if question else "failures"],
                deadline=None,
                requested=stamp,
                latest=stamp,
                count=1,
                revision=revision,
                eligible=True,
                title=words if question else f"Worker {spawn.alias} {ending}",
                detail=where if question else f"{words} · {where}" if where else words,
                evidence=evidence,
                # A newer declaration is a new item, also after a dismissal.
                fingerprint=revision,
                asker=_asker(spawn, sessions.get(spawn.runtime_session_id)),
                settled=settled.get(spawn.id),
                # Whoever may answer a question may close it.
                can_dismiss=access.manage_agents
                or (question and access.answer_workers),
            )
        )
    return entries


def mark_delivery(
    db: Session, user: models.User, entries: Sequence[InboxEntry]
) -> None:
    """Say on a listed question how an answer reaches its session, if it can.

    Asked only for the rows of one page and once per session, because Agent
    Control resolves each session on its own.
    """
    account_id = str(user.account_id)
    open_rows = [
        entry
        for entry in entries
        if entry.evidence.get("source") == "worker" and entry.evidence.get("can_answer")
    ]
    ids = {UUID(entry.evidence["answer_to"]["session_id"]) for entry in open_rows}
    sessions = session_supervision.sessions_by_id(db, account_id, list(ids))
    ways = {
        str(session.id): answer_delivery(db, account_id, session)
        for session in sessions
    }
    for entry in open_rows:
        way = ways.get(entry.evidence["answer_to"]["session_id"])
        if way is None:
            continue
        if way.blocked is not None:
            entry.evidence["can_answer"] = False
            entry.evidence["answer_blocked"] = way.blocked
        else:
            entry.evidence["answer_delivery"] = way.to_dict()


def add_last_step(
    db: Session, user: models.User, entries: Sequence[InboxEntry], search: str | None
) -> None:
    """Say what a worker did last, when the read names that one worker.

    A list leaves ``last_step`` out: each one takes several reads of a session.

    Args:
        db: Active session.
        user: The reader.
        entries: The page, changed in place.
        search: The search of the read, an Inbox id for a single item.
    """
    from preloop.services.last_step import read_last_step

    for entry in entries:
        if entry.id == (search or "").strip() and entry.id.startswith(ITEM_PREFIX):
            session_id = entry.evidence["session_id"]
            step = read_last_step(db, user, UUID(session_id) if session_id else None)
            entry.evidence["last_step"] = step.model_dump() if step else None


def answered_entries(
    db: Session,
    user: models.User,
    access: InboxAccess,
    since: datetime | None,
    now: datetime,
    coverage: InboxCoverage | None = None,
) -> list[InboxEntry]:
    """Answered worker questions for Decided, with the answer and its reader."""
    if not access.view_sessions or not user.is_active:
        return []
    from preloop.models.crud.console_inbox import DECIDED, PRIORITY, InboxEntry
    from preloop.models.crud.console_inbox_notices import bounded

    account_id = str(user.account_id)
    earliest = since.astimezone(UTC).replace(tzinfo=None) if since else None
    given = session_supervision.worker_answers(
        db, account_id, since=earliest, limit=ROW_LIMIT + 1
    )
    answers = {
        answer.outcome_id: answer
        for answer in bounded(list(given.values()), ROW_LIMIT, coverage)
        if not answer.sending and _lost(answer.note, now) is None
    }
    if not answers:
        return []
    declared = session_supervision.declared_results(db, account_id, list(answers))
    rows, sessions = visible_rows(db, user, declared)
    people: dict[UUID | None, str] = {
        person.id: person.full_name or person.username
        for person in crud_user.get_by_ids(
            db,
            account_id=account_id,
            # Under the own-work rule nobody else is named.
            user_ids={
                a.answered_by_id
                for a in answers.values()
                if a.answered_by_id
                and (access.name_people or a.answered_by_id == user.id)
            },
        )
    }
    entries = []
    for spawn, outcome in rows:
        answer = answers[outcome.id]
        parent = sessions.get(spawn.parent_session_id)
        evidence = _evidence(spawn, outcome, "needs_owner", parent)
        reader = sessions.get(answer.note.runtime_session_id) if answer.note else None
        from preloop.services.continuation_workers import receipt_in

        receipt = receipt_in(answer.fingerprint, outcome.id) or {}
        evidence.update(
            status="approved",
            comment=_given_answer(spawn, outcome, answer.note) or receipt.get("answer"),
            # What the answer did next, as the answer route returned it.
            continuation={k: v for k, v in receipt.items() if k != "answer"} or None,
            answered_by=people.get(answer.answered_by_id),
            answer_to=_reader(
                "worker" if reader.id == spawn.runtime_session_id else "parent",
                reader,
            )
            if reader
            else None,
            answer_state=answer.note.status if answer.note else None,
        )
        stamp = answer.answered_at.replace(tzinfo=UTC)
        entries.append(
            InboxEntry(
                id=item_id(spawn.id),
                kind="questions",
                priority=PRIORITY["questions"],
                deadline=None,
                requested=outcome.created_at.replace(tzinfo=UTC),
                revision=f"answered:{outcome.id}",
                eligible=False,
                title=_line(outcome.question, 300),
                detail=_where(spawn, parent, worker=True),
                evidence=evidence,
                decided_at=stamp,
                state=DECIDED,
            )
        )
    return entries
