"""What an answer to a worker's question does next, and what follows a prompt.

A worker asks when it declares its result (``needs_owner``). The answer goes
by the plan of :mod:`preloop.services.continuation`: to the worker while it
runs, to its parent when that takes a prompt now, to the worker's own session
resumed, to a new session in its directory, or it is kept as a note.

This module also follows the prompts a decision sent: it gives a continued
worker's record its new session, ends that record when the turn ends, and
replaces a resume that failed with one new session.

The receipt of an answer is kept in the row that marks the question answered
(``attention_dismissal.fingerprint``), so a repeated answer returns the first
receipt and sends nothing.
"""

from __future__ import annotations

import base64
import json
import logging
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, Sequence
from uuid import UUID

from sqlalchemy.orm import Session

from preloop.services import continuation as plan_rules
from preloop.services.continuation import (
    FALLBACK_KEY,
    HOLD,
    PROMPT_PARENT,
    QUESTION_KEY,
    QUEUED,
    RECORD_ONLY_REASON,
    REPLY,
    REQUEST_KEY,
    RESUME,
    START,
    STARTED,
    TICKET_KEY,
    DeliveryError,
    Facts,
    Plan,
    Receipt,
    Step,
    Target,
)

if TYPE_CHECKING:
    from preloop.models.crud.console_inbox import InboxEntry

logger = logging.getLogger(__name__)

#: Stands for the command id in the receipt row of an answer that sent none.
NO_COMMAND = "none"


class NobodyLeftError(Exception):
    """No session of this worker is left that the person may see."""


# ---------------------------------------------------------------------------
# The receipt row
# ---------------------------------------------------------------------------


def answer_fingerprint(outcome_id: Any, receipt: dict[str, Any]) -> str:
    """The fingerprint that marks a question answered and keeps its receipt.

    ``answer:<outcome id>:<command id or none>:<receipt>``. The first three
    parts are what the Inbox has always read; the receipt is appended.

    Args:
        outcome_id: The declaration that was answered.
        receipt: The receipt of the answer.

    Returns:
        The fingerprint.
    """
    from preloop.models.crud.session_supervision import ANSWER_PREFIX

    packed = base64.urlsafe_b64encode(
        json.dumps(receipt, separators=(",", ":"), sort_keys=True).encode()
    ).decode()
    command = receipt.get("command_id") or NO_COMMAND
    return f"{ANSWER_PREFIX}{outcome_id}:{command}:{packed}"


def receipt_in(fingerprint: str | None, outcome_id: Any) -> dict[str, Any] | None:
    """Read the receipt of the first answer to a declaration.

    Args:
        fingerprint: The fingerprint of the item's receipt row, if any.
        outcome_id: The declaration being answered.

    Returns:
        The receipt, or None when that declaration has no finished answer.
        An answer recorded before receipts were kept reads as a prompt to
        the parent, which is what every such answer was.
    """
    from preloop.models.crud.session_supervision import ANSWER_PREFIX, ANSWER_SENDING

    parts = (fingerprint or "").split(":")
    if (
        len(parts) < 3
        or f"{parts[0]}:" != ANSWER_PREFIX
        or parts[1] != str(outcome_id)
        or parts[2] == ANSWER_SENDING
    ):
        return None
    if len(parts) >= 4:
        try:
            found = json.loads(base64.urlsafe_b64decode(parts[3].encode()))
        except ValueError:
            found = None
        if isinstance(found, dict) and found.get("action") in plan_rules.ACTIONS:
            return found
    return Receipt(PROMPT_PARENT, plan_rules.SENT, command_id=parts[2]).to_dict()


# ---------------------------------------------------------------------------
# The plan of a worker's question
# ---------------------------------------------------------------------------


def _sessions(db: Session, user: Any, spawn: Any) -> tuple[Any, Any]:
    """The worker's session and its parent, each only if this person sees it."""
    from fastapi import HTTPException

    from preloop.models.crud import session_supervision
    from preloop.services import worker_inbox
    from preloop.services.member_scope import ensure_session_visible

    account_id = str(user.account_id)
    _, labels = worker_inbox.visible_rows(db, user, [(spawn, None)])
    ids = [
        found
        for found in (spawn.runtime_session_id, spawn.parent_session_id)
        if found is not None and found in labels
    ]
    rows = {}
    for row in session_supervision.sessions_by_id(db, account_id, ids):
        try:
            ensure_session_visible(db, user, row.id)
        except HTTPException:
            continue
        rows[row.id] = row
    return rows.get(spawn.runtime_session_id), rows.get(spawn.parent_session_id)


def worker_facts(db: Session, user: Any, spawn: Any) -> Facts | None:
    """Read who can use an answer to this worker's question.

    Args:
        db: Database session.
        user: The person who answers or reads.
        spawn: The invocation that asked.

    Returns:
        The facts, or None when the person sees no session of this worker.
    """
    from preloop.services.operator_notes import DEFAULT_NOTE_TTL_SECONDS

    account_id = str(user.account_id)
    worker, parent = _sessions(db, user, spawn)
    if worker is None and parent is None:
        return None
    asker: Target | None = None
    if worker is not None:
        exited = worker.ended_at is not None or spawn.finalized_at is not None
        asker = plan_rules.target_for(
            db, account_id, worker, user=user, spawn=spawn, ended=exited
        )
        asker = replace(asker, name=spawn.alias or asker.name)
    above = (
        plan_rules.target_for(db, account_id, parent, user=user)
        if parent is not None
        else None
    )
    keeper = above if above is not None and not above.ended else (asker or above)
    assert keeper is not None
    name = keeper.name or "the session"
    if keeper.ended:
        reason = (
            f"The answer is kept as a note for {name}, which reads it if it is resumed."
        )
    elif keeper.prompts_later:
        reason = (
            f"The machine of {name} is offline. The answer waits there and "
            "starts a turn when it reconnects."
        )
    else:
        reason = (
            f"The answer is kept as a note for {name}, which reads it at its next step."
        )
    return Facts(
        "worker",
        asker=asker,
        parent=above,
        hold_reason=reason,
        hold_until=datetime.now(UTC) + timedelta(seconds=DEFAULT_NOTE_TTL_SECONDS),
        hold_session=keeper,
    )


def worker_plan(db: Session, user: Any, spawn: Any) -> Plan | None:
    """The plan of one worker question for one person.

    Args:
        db: Database session.
        user: The person who answers or reads.
        spawn: The invocation that asked.

    Returns:
        The plan, or None when the person sees no session of this worker.
    """
    facts = worker_facts(db, user, spawn)
    return plan_rules.decide(facts) if facts is not None else None


def mark_if_decided(db: Session, user: Any, entries: Sequence[InboxEntry]) -> None:
    """Say on each listed worker question what an answer does next.

    Only for the rows of one page: each plan resolves two sessions. The
    earlier marks of a row (``answer_to``, ``answer_delivery``) follow the
    plan, so a client that reads only those agrees with it.

    Args:
        db: Database session.
        user: The reader, who would answer.
        entries: The page, changed in place.
    """
    from preloop.models.crud import session_supervision
    from preloop.services import worker_inbox

    account_id = str(user.account_id)
    for entry in entries:
        evidence = entry.evidence
        if (
            evidence.get("source") != "worker"
            or evidence.get("worker_state") != "needs_owner"
            or entry.state != "waiting"
            or evidence.get("answer_to") is None
        ):
            continue
        found = session_supervision.worker_by_spawn(
            db, account_id, UUID(evidence["spawn_id"])
        )
        if found is None:
            continue
        spawn = found[0]
        facts = worker_facts(db, user, spawn)
        if facts is None:
            continue
        plan = plan_rules.decide(facts)
        entry.if_decided = plan.to_dict()
        step = plan.default
        shown = evidence["answer_to"]
        earlier = evidence.get("answer_delivery") or {}
        same = step.session_id is None or str(step.session_id) == shown.get(
            "session_id"
        )
        if not same:
            # The answer goes elsewhere than the earlier rule said: name that.
            label = (
                session_supervision.session_labels(
                    db, account_id, [step.session_id]
                ).get(step.session_id)
                if step.session_id is not None
                else None
            )
            parent = facts.parent
            to_parent = parent is not None and step.session_id == parent.session_id
            if label is not None:
                evidence["answer_to"] = worker_inbox._reader(
                    "parent" if to_parent else "worker", label
                )
        # An answer is always taken now: at the least it is kept as a note.
        evidence.pop("answer_blocked", None)
        evidence["can_answer"] = True
        if step.action == HOLD:
            # Kept for a session that is still there, the answer travels the
            # way the earlier rule found: a prompt that waits for an offline
            # machine, or a note.
            waits = same and earlier.get("mode") == "prompt"
            evidence["answer_delivery"] = {
                "mode": "prompt" if waits else "note",
                "queued": bool(waits and earlier.get("queued")),
                "reason": step.reason,
            }
        else:
            evidence["answer_delivery"] = {
                "mode": "prompt",
                "queued": bool(same and earlier.get("queued")),
                "reason": (earlier.get("reason") if same else None) or step.reason,
            }


# ---------------------------------------------------------------------------
# Answering
# ---------------------------------------------------------------------------


def answer_question(
    db: Session,
    *,
    user: Any,
    request: Any,
    spawn: Any,
    outcome: Any,
    answer: str,
    choice: dict[str, Any] | None,
) -> Receipt:
    """Send a person's answer the way the plan of the question says.

    The caller holds the claim on the question. Nothing is committed here
    beyond what the prompt route commits.

    Args:
        db: Database session of a worker thread.
        user: The person who answers.
        request: The HTTP request.
        spawn: The invocation that asked.
        outcome: Its declaration with the question.
        answer: The person's answer.
        choice: Their ``continue_with``, or None for the default.

    Returns:
        The receipt.

    Raises:
        NobodyLeftError: The person sees no session of this worker.
        continuation.ChoiceError: The plan does not offer that choice.
    """
    facts = worker_facts(db, user, spawn)
    if facts is None:
        raise NobodyLeftError()
    plan = plan_rules.decide(facts)
    step = plan.choose(choice)
    again = plan_rules.ContinuedWorker(db, spawn)

    def metadata(chosen: Step) -> dict[str, Any]:
        verb = "resumed" if chosen.action == RESUME else "started again"
        named = again.stage(
            chosen,
            summary=(
                f"It was {verb} after {plan_rules.decider_name(user)} answered "
                "its question."
            ),
        )
        return {QUESTION_KEY: str(spawn.id), **named}

    def compose(chosen: Step, text: str, extra: dict[str, Any]) -> str:
        words = plan_rules.worker_words(
            spawn, outcome, answer, report_as=again.report_as(extra)
        )
        return words.resume if chosen.action == RESUME else words.start

    delivery = plan_rules.control_delivery(
        db,
        user=user,
        request=request,
        hold=lambda kept: (None, None),
        metadata=metadata,
        compose=compose,
        continued=again,
    )
    words = plan_rules.worker_words(spawn, outcome, answer)
    kept: dict[str, str] = {}

    def hold(step_kept: Step) -> tuple[str | None, datetime | None]:
        keeper = facts.hold_session
        assert keeper is not None and delivery.keep is not None
        to_parent = (
            facts.parent is not None and keeper.session_id == facts.parent.session_id
        )
        text = words.parent if to_parent else words.reply
        if not keeper.ended and keeper.reachable:
            command, _, _ = delivery.to_session(keeper.session_id, text)
            until = facts.hold_until
        else:
            command, until = delivery.keep(keeper.session_id, text)
        kept["command"] = command
        # The words of the plan, so that the receipt says what the row said.
        return step_kept.reason or facts.hold_reason, until

    receipt = plan_rules.carry_out(
        plan,
        step,
        words,
        replace(delivery, hold=hold),
        hold_step=plan_rules._hold(facts, None),
    )
    if receipt.action == HOLD and receipt.command_id is None:
        receipt.command_id = kept.get("command")
    return receipt


def delivered_to(receipt: dict[str, Any], spawn: Any) -> dict[str, Any] | None:
    """Name the session of a receipt in the earlier form of the answer route.

    Args:
        receipt: The receipt of an answer.
        spawn: The invocation that asked.

    Returns:
        ``kind``, ``session_id`` and ``name``, or None when nothing was sent
        to a session (record only).
    """
    session_id = receipt.get("session_id")
    if receipt.get("action") == START:
        # The new session registers later; the worker it continues is known.
        session_id = session_id or (
            str(spawn.runtime_session_id) if spawn.runtime_session_id else None
        )
    if session_id is None:
        return None
    worker = str(spawn.runtime_session_id) == str(session_id) or receipt.get(
        "action"
    ) in (RESUME, START, REPLY)
    return {
        "kind": "worker" if worker else "parent",
        "session_id": session_id,
        "name": receipt.get("name"),
        "alias": spawn.alias if worker else None,
        "agent": None,
    }


# ---------------------------------------------------------------------------
# What follows a prompt that a decision sent
# ---------------------------------------------------------------------------


def _metadata(command: Any) -> dict[str, Any]:
    """The server's metadata of a stored command."""
    envelope = command.envelope if isinstance(command.envelope, dict) else {}
    payload = envelope.get("payload")
    metadata = payload.get("metadata") if isinstance(payload, dict) else None
    return metadata if isinstance(metadata, dict) else {}


def session_bound(db: Session, command: Any, runtime_session_id: UUID) -> None:
    """Give a continued worker's record the session that was started for it.

    Called when the harness names the new session of a command. From then on
    the worker can report on that record.

    Args:
        db: Database session.
        command: The command that started the session.
        runtime_session_id: The new session.
    """
    from preloop.models.crud import session_supervision

    ticket = _metadata(command).get(TICKET_KEY)
    if isinstance(ticket, str) and ticket:
        session_supervision.bind_continued(
            db,
            command.consuming_account_id or command.account_id,
            ticket,
            runtime_session_id,
        )


def command_finished(db: Session, command: Any, *, failed: bool, started: bool) -> None:
    """End the record of a continued worker when its turn ends.

    Nothing supervises a worker that a decision resumed or restarted, so the
    end of its turn is the end of that invocation. A worker that did not
    report by then shows as ended without a report, as any worker would.

    Args:
        db: Database session.
        command: The command whose result arrived.
        failed: The result is an error.
        started: The harness started or resumed the session.
    """
    from preloop.models.crud import session_supervision

    ticket = _metadata(command).get(TICKET_KEY)
    if isinstance(ticket, str) and ticket:
        session_supervision.finish_continued(
            db,
            command.consuming_account_id or command.account_id,
            ticket,
            failed=failed,
            started=started,
        )


def is_failed_start(name: str | None, payload: dict[str, Any]) -> bool:
    """Whether a control frame says a session could not be started or resumed.

    A plugin names the native session once the harness has started it. An
    error without that name came before the session ran.

    Args:
        name: The frame name.
        payload: The frame payload.

    Returns:
        True for a ``command_error`` that names no native session.
    """
    return name == "command_error" and not payload.get("native_session_id")


def retry_failed_resume(
    account_id: Any, managed_agent_id: Any, command_id: str
) -> None:
    """Replace a resume that failed with one new session, else keep the decision.

    Runs on a worker thread after the failure is recorded. The person who
    decided is checked again, exactly as when they decided: they must still
    be allowed to start a session of this agent.

    Args:
        account_id: Account of the agent's control connection.
        managed_agent_id: The agent that reported the failure.
        command_id: The failed command.
    """
    from preloop.models.crud import crud_agent_control_command, crud_user
    from preloop.models.db.session import get_session_factory

    with get_session_factory()() as db:
        command = crud_agent_control_command.get_by_command_id(
            db,
            account_id=account_id,
            managed_agent_id=managed_agent_id,
            command_id=command_id,
        )
        if command is None or command.status != "failed":
            return
        metadata = _metadata(command)
        request_id = metadata.get(REQUEST_KEY)
        spawn_id = metadata.get(QUESTION_KEY)
        if not (request_id or spawn_id) or command.created_by_user_id is None:
            return
        # Claimed before anything is sent: a failure reported twice, or by
        # two connections, starts one new session.
        if not crud_agent_control_command.claim_follow_up(
            db, record_id=command.id, key=plan_rules.FOLLOW_UP_KEY
        ):
            return
        db.refresh(command)
        owner_account = command.consuming_account_id or command.account_id
        user = crud_user.get(
            db, id=command.created_by_user_id, account_id=str(owner_account)
        )
        payload = command.envelope.get("payload") or {}
        was_resume = not (
            payload.get("start_new_session") or payload.get("session_mode") == "new"
        )
        error = plan_rules.quoted(command.last_error or "The harness refused.", 200)
        try:
            if request_id:
                _retry_request(
                    db,
                    command,
                    user,
                    UUID(str(request_id)),
                    was_resume=was_resume and not metadata.get(FALLBACK_KEY),
                    error=error,
                )
            else:
                _retry_question(
                    db,
                    command,
                    user,
                    UUID(str(spawn_id)),
                    was_resume=was_resume and not metadata.get(FALLBACK_KEY),
                )
            db.commit()
        except Exception as failure:  # noqa: BLE001 - the failure is on record
            db.rollback()
            logger.error(
                "Could not follow up on failed command %s: %s",
                command_id,
                type(failure).__name__,
            )


def _start_again(
    db: Session,
    command: Any,
    user: Any,
    facts: Facts | None,
    spawn: Any,
    extra: dict[str, Any],
) -> Receipt | None:
    """Start the one new session that replaces a failed resume.

    Returns:
        The receipt, or None when no session may or can be started.
    """
    if facts is None or user is None or not user.is_active:
        return None
    start = next(
        (
            step
            for step in (
                plan_rules.decide(facts).default,
                *plan_rules.decide(facts).alternatives,
            )
            if step.action == START
        ),
        None,
    )
    if start is None:
        return None
    text = str((command.envelope.get("payload") or {}).get("text") or "")
    again = (
        plan_rules.ContinuedWorker(db, spawn)
        if spawn is not None and spawn.finalized_at is not None
        else None
    )

    def metadata(chosen: Step) -> dict[str, Any]:
        named: dict[str, Any] = {FALLBACK_KEY: RESUME, **extra}
        if again is not None:
            named.update(
                again.stage(
                    chosen,
                    summary="It could not be resumed, so a new session continues it.",
                )
            )
        return named

    def compose(chosen: Step, body: str, named: dict[str, Any]) -> str:
        report_as = again.report_as(named) if again is not None else None
        body = body.partition(plan_rules.REPORT_MARK)[0]
        return body + (plan_rules.report_line(report_as) if report_as else "")

    delivery = plan_rules.control_delivery(
        db,
        user=user,
        request=plan_rules._NoRequest(),
        hold=lambda kept: (None, None),
        metadata=metadata,
        compose=compose,
        continued=again,
    )
    try:
        sent, queued, reason, _ = delivery.start(
            start, plan_rules.restart_text(text, getattr(spawn, "task", None))
        )
    except DeliveryError:
        return None
    return Receipt(
        START,
        QUEUED if queued else STARTED,
        name=start.name,
        host=start.host,
        reason=reason,
        command_id=sent,
        fallback_from=[RESUME],
    )


def _retry_request(
    db: Session,
    command: Any,
    user: Any,
    request_id: UUID,
    *,
    was_resume: bool,
    error: str,
) -> None:
    """Follow up on the failed prompt of a decided approval request."""
    from preloop.models.crud import crud_approval_request, session_supervision
    from preloop.services import human_items, session_grant

    account_id = command.consuming_account_id or command.account_id
    rows = crud_approval_request.by_ids(
        db, account_id=account_id, request_ids=[request_id]
    )
    stored = plan_rules.stored_receipt(rows[0]) if rows else None
    if stored is None or stored.get("command_id") != command.command_id:
        return
    request = rows[0]
    receipt: Receipt | None = None
    failed = [*stored.get("fallback_from", []), stored["action"]]
    if (
        was_resume
        and not stored.get("asking_session_only")
        and not plan_rules.is_poll_call(request)
    ):
        facts = plan_rules.facts_for_request(db, request, user)
        spawn = (
            session_supervision.latest_spawns(
                db, str(account_id), [request.runtime_session_id]
            ).get(request.runtime_session_id)
            if facts is not None
            else None
        )
        receipt = _start_again(
            db, command, user, facts, spawn, {REQUEST_KEY: str(request.id)}
        )
        if receipt is not None:
            receipt.reason = (
                f"The session could not be resumed ({error}). A new session "
                "continues the work."
            )
        else:
            failed.append(START)
    if receipt is None:
        until = session_grant.granted_until(request)
        if getattr(request, "item_kind", None):
            human_items.deliver_answer(db, request, force=True)
        kept = (
            "If the session comes back and makes the same call within the hour, "
            "it is allowed once."
            if until is not None
            else "The decision is kept with the request."
        )
        receipt = Receipt(
            HOLD,
            QUEUED,
            session_id=request.runtime_session_id,
            name=stored.get("name"),
            host=stored.get("host"),
            reason=f"No session could continue the work ({error}). {kept}",
            until=until,
            fallback_from=failed,
        )
    crud_approval_request.store_continuation(
        db,
        request_id=request.id,
        account_id=request.account_id,
        key=plan_rules.RECEIPT_KEY,
        receipt=receipt.to_dict(),
        commit=False,
    )


def _retry_question(
    db: Session, command: Any, user: Any, spawn_id: UUID, *, was_resume: bool
) -> None:
    """Follow up on the failed prompt that carried an answer to a worker.

    When no new session starts, nothing is changed: the failed prompt is what
    returns the question to the Inbox, with the answer that did not arrive.
    """
    from preloop.models.crud import crud_attention_dismissal, session_supervision
    from preloop.services import worker_inbox

    if not was_resume or user is None:
        return
    account_id = str(command.consuming_account_id or command.account_id)
    found = session_supervision.worker_by_spawn(db, account_id, spawn_id)
    if found is None or found[1] is None:
        return
    spawn, outcome = found
    assert outcome is not None
    item = worker_inbox.item_id(spawn.id)
    row = crud_attention_dismissal.get_by_item(db, account_id=account_id, item_id=item)
    stored = receipt_in(row.fingerprint if row else None, outcome.id)
    if stored is None or stored.get("command_id") != command.command_id:
        return
    receipt = _start_again(
        db,
        command,
        user,
        worker_facts(db, user, spawn),
        spawn,
        {QUESTION_KEY: str(spawn.id)},
    )
    if receipt is None:
        return
    receipt.reason = "The worker could not be resumed. A new session continues it."
    crud_attention_dismissal.upsert(
        db,
        account_id=account_id,
        item_id=item,
        fingerprint=answer_fingerprint(outcome.id, receipt.to_dict()),
        reason="fixed",
        dismissed_by_user_id=user.id,
    )


__all__ = [
    "NO_COMMAND",
    "RECORD_ONLY_REASON",
    "NobodyLeftError",
    "answer_fingerprint",
    "answer_question",
    "command_finished",
    "delivered_to",
    "is_failed_start",
    "mark_if_decided",
    "receipt_in",
    "retry_failed_resume",
    "session_bound",
    "worker_facts",
    "worker_plan",
]
