"""What an answer or a decision does next: one plan for the whole Inbox.

A decision is only worth making when something can use it. This module decides
what happens after a person approves, declines or answers, for MCP and native tool
approvals, ``ask_user`` questions and questions of supervised workers. The
Inbox shows the plan before the person decides (``if_decided``) and the
decision routes carry it out and return a receipt (``continuation``).

The first action that applies is the default; the others are alternatives:

1. ``reply``: the asker is waiting or running, and reads the decision itself.
2. ``prompt`` wakes an idle session to collect an MCP decision.
3. ``prompt_parent``: a worker asked, and the session that started it can
   start a turn now without anybody typing.
4. ``resume``: the asking session ended, has a harness id and a start
   directory of its own, and its agent's sidecar is on the same machine.
5. ``start``: it cannot be resumed, but its agent can start a session in the
   same directory. The first prompt holds the task, the question or call, and
   the decision.
6. ``hold``: nothing can start now. The decision is kept for whoever comes
   next. Chosen by a person it means "record only": nothing is queued.

Rules that are enforced here and nowhere weaker:

* Nothing crosses an account. The item, the asking session, the agent and the
  person all belong to one account, or the plan is ``hold``.
* A person resumes or starts a session only where they may already start one
  for that agent (``others_may_start_sessions``), hold the control
  permission, and may see the agent and the session.
* A worker is resumed or restarted only on the machine it ran on.
* Dismiss is not a decision. Nothing here runs for a request that ended as
  ``cancelled`` or ``expired``.
* Agent text in a prompt is quoted as agent text. The person's words are kept
  apart from it and are never invented.
"""

from __future__ import annotations

from preloop.models.crud.member_display import member_name
import logging
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, Callable, Iterator, Sequence
from uuid import UUID

from sqlalchemy.orm import Session


if TYPE_CHECKING:
    from preloop.models.crud.console_inbox import InboxEntry

logger = logging.getLogger(__name__)

REPLY = "reply"
PROMPT = "prompt"
PROMPT_PARENT = "prompt_parent"
RESUME = "resume"
START = "start"
HOLD = "hold"
ACTIONS = (REPLY, PROMPT, PROMPT_PARENT, RESUME, START, HOLD)

#: Receipt states: delivered, waiting for a turn or a machine, a session was
#: started or resumed, or nothing could be delivered.
SENT = "sent"
QUEUED = "queued"
STARTED = "started"
FAILED = "failed"

#: ``rule_context`` key of an approval request that holds the receipt.
RECEIPT_KEY = "continuation"
#: Longest piece of agent text quoted in a prompt.
QUOTE_LIMIT = 600
#: Longest rendering of tool arguments quoted in a prompt.
ARGUMENTS_LIMIT = 1200
#: How long a question stays answerable after its caller stopped waiting.
QUESTION_OPEN_WINDOW = timedelta(days=7)

#: Command metadata, written by the server only (see ``server_metadata``).
#: The ticket of the continued invocation a prompt resumes or starts.
TICKET_KEY = "continuation_ticket"
#: The approval request whose decision a prompt carries.
REQUEST_KEY = "continues_request_id"
#: The worker question (invocation id) whose answer a prompt carries.
QUESTION_KEY = "continues_worker_id"
#: Set on the one new session that replaces a resume that failed.
FALLBACK_KEY = "continuation_fallback"
#: Set on a failed prompt once its one follow-up is claimed.
FOLLOW_UP_KEY = "continuation_follow_up"

RECORD_ONLY = "Record only"
RECORD_ONLY_REASON = "Recorded. Nothing was started."


class ChoiceError(ValueError):
    """The person chose a continuation the plan does not offer."""


class DeliveryError(Exception):
    """One way of continuing could not be carried out."""

    def __init__(self, reason: str) -> None:
        """Keep the reason for the receipt.

        Args:
            reason: Why the delivery failed, in words for a person.
        """
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class Target:
    """One session, and what can be done with it for this person."""

    session_id: UUID
    name: str | None = None
    host: str | None = None
    ended: bool = False
    #: A prompt or a note reaches the open session.
    reachable: bool = False
    #: A prompt starts a turn without anybody typing.
    prompts_now: bool = False
    #: Its machine is offline: a prompt waits there and starts a turn later.
    prompts_later: bool = False
    agent_id: UUID | None = None
    agent_name: str | None = None
    directory: str | None = None
    #: Why the ended session cannot be resumed; None when it can.
    resume_blocked: str | None = None
    #: Why no session can be started for it; None when one can.
    start_blocked: str | None = None
    #: Why this person's decision is not sent to the open session.
    reach_blocked: str | None = None


@dataclass(frozen=True)
class Facts:
    """Everything the plan depends on, read once."""

    kind: str
    #: A caller is blocked on this decision right now.
    waiting: bool = False
    asker: Target | None = None
    parent: Target | None = None
    #: What a kept decision waits for, in words, and until when.
    hold_reason: str | None = None
    hold_until: datetime | None = None
    #: The session a kept decision waits for, when it is one session.
    hold_session: Target | None = None


@dataclass(frozen=True)
class Step:
    """One way to continue."""

    action: str
    session_id: UUID | None = None
    name: str | None = None
    host: str | None = None
    reason: str | None = None
    agent_id: UUID | None = None
    directory: str | None = None
    #: A person chose "record only": nothing is queued for anybody.
    record_only: bool = False

    def named(self) -> dict[str, Any]:
        """The part a menu of alternatives shows."""
        return {
            "action": self.action,
            "session_id": str(self.session_id) if self.session_id else None,
            "name": self.name,
        }


@dataclass(frozen=True)
class Plan:
    """The default continuation and the alternatives a person may choose."""

    default: Step
    alternatives: tuple[Step, ...] = ()
    until: datetime | None = None

    def to_dict(self) -> dict[str, Any]:
        """Serialize as the ``if_decided`` of an Inbox item."""
        return {
            **self.default.named(),
            "host": self.default.host,
            "reason": self.default.reason,
            "until": _iso(self.until) if self.default.action == HOLD else None,
            "alternatives": [step.named() for step in self.alternatives],
        }

    def choose(self, choice: dict[str, Any] | None) -> Step:
        """Return the step a person chose, or the default.

        Args:
            choice: ``continue_with`` as sent, or None.

        Returns:
            The step to carry out.

        Raises:
            ChoiceError: The choice is not one this plan offers.
        """
        if not choice:
            return self.default
        action = choice.get("action")
        wanted = str(choice.get("session_id") or "") or None
        if action == HOLD:
            # Asked for by a person, hold means "record only", whatever the
            # default would have kept for a later session.
            return RECORD_STEP
        for step in (self.default, *self.alternatives):
            offered = str(step.session_id) if step.session_id else None
            if step.action == action and (wanted is None or wanted == offered):
                return step
        raise ChoiceError("This item does not offer that way of continuing.")

    def after(self, step: Step) -> tuple[Step, ...]:
        """The fallbacks of a step that failed: start once, then hold."""
        if step.action != RESUME:
            return ()
        return tuple(
            option
            for option in (self.default, *self.alternatives)
            if option.action == START
        )


RECORD_STEP = Step(HOLD, name=RECORD_ONLY, reason=RECORD_ONLY_REASON, record_only=True)


@dataclass
class Receipt:
    """What a decision did next."""

    action: str
    state: str
    session_id: UUID | None = None
    name: str | None = None
    host: str | None = None
    reason: str | None = None
    fallback_from: list[str] = field(default_factory=list)
    until: datetime | None = None
    #: The stored prompt or note, when one was written.
    command_id: str | None = None

    def to_dict(self) -> dict[str, Any]:
        """Serialize as the ``continuation`` of a decision response."""
        return {
            "action": self.action,
            "session_id": str(self.session_id) if self.session_id else None,
            "name": self.name,
            "host": self.host,
            "state": self.state,
            "reason": self.reason,
            "fallback_from": list(self.fallback_from),
            "until": _iso(self.until),
            "command_id": self.command_id,
        }


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    return (value if value.tzinfo else value.replace(tzinfo=UTC)).isoformat()


def _hold(facts: Facts, reason: str | None) -> Step:
    """The step that keeps the decision, with what it waits for."""
    waits = facts.hold_reason or "It is kept with the item. Nothing is started."
    target = facts.hold_session
    return Step(
        HOLD,
        session_id=target.session_id if target else None,
        name=target.name if target else None,
        host=target.host if target else None,
        reason=f"{reason} {waits}" if reason else waits,
    )


def decide(facts: Facts) -> Plan:
    """Choose the default continuation and its alternatives.

    Pure: everything it needs is in ``facts``.

    Args:
        facts: Who asked, who is still there, and what this person may do.

    Returns:
        The plan. Its alternatives always end in "record only".
    """
    steps: list[Step] = []
    asker, parent = facts.asker, facts.parent
    if facts.kind == "mcp" and asker is None:
        return Plan(Step(HOLD, reason=facts.hold_reason), (RECORD_STEP,))
    if facts.waiting:
        steps.append(
            Step(
                REPLY,
                session_id=asker.session_id if asker else None,
                name=asker.name if asker else None,
                host=asker.host if asker else None,
                reason="The agent collects the decision by polling. No prompt is sent."
                if facts.kind == "mcp"
                else "The agent is waiting for this.",
            )
        )
    elif asker is not None and not asker.ended and asker.reachable:
        steps.append(
            Step(
                PROMPT if facts.kind == "mcp" else REPLY,
                session_id=asker.session_id,
                name=asker.name,
                host=asker.host,
                reason="Preloop prompts the idle session to collect the decision."
                if facts.kind == "mcp"
                else "The session is still running and reads this itself.",
            )
        )
    if (
        facts.kind == "worker"
        and parent is not None
        and not parent.ended
        and parent.prompts_now
    ):
        steps.append(
            Step(
                PROMPT_PARENT,
                session_id=parent.session_id,
                name=parent.name,
                host=parent.host,
                reason="The session that started the worker takes it as a prompt.",
            )
        )
    blocked: str | None = None
    if asker is None:
        blocked = "The session that asked is gone." if not facts.waiting else None
    elif asker.ended and not facts.waiting:
        if asker.resume_blocked is None:
            steps.append(
                Step(
                    RESUME,
                    session_id=asker.session_id,
                    name=asker.name,
                    host=asker.host,
                    agent_id=asker.agent_id,
                    directory=asker.directory,
                    reason="The session that asked has ended and is resumed.",
                )
            )
        if asker.start_blocked is None:
            steps.append(
                Step(
                    START,
                    name=asker.agent_name or asker.name,
                    host=asker.host,
                    agent_id=asker.agent_id,
                    directory=asker.directory,
                    reason=(
                        "The session that asked cannot be resumed. A new one "
                        "starts in the same directory."
                        if asker.resume_blocked is not None
                        else "A new session starts in the same directory."
                    ),
                )
            )
        # The last resort that was refused explains a held decision best.
        blocked = asker.start_blocked or asker.resume_blocked
    elif not asker.reachable and not facts.waiting:
        blocked = (
            asker.reach_blocked or "The session is open, but Preloop cannot reach it."
        )
    if (
        facts.kind == "worker"
        and parent is not None
        and parent.ended
        and parent.resume_blocked is None
    ):
        # Nobody runs above the worker any more. Its own session comes first;
        # the session that started it is resumed only when that cannot be.
        steps.append(
            Step(
                PROMPT_PARENT,
                session_id=parent.session_id,
                name=parent.name,
                host=parent.host,
                reason=(
                    "The session that started the worker has ended and is "
                    "resumed with the answer."
                ),
            )
        )
    if not steps:
        return Plan(_hold(facts, blocked), (RECORD_STEP,), facts.hold_until)
    return Plan(steps[0], (*steps[1:], RECORD_STEP), None)


# ---------------------------------------------------------------------------
# Facts from the database
# ---------------------------------------------------------------------------


def signed_in_person(user: Any) -> Any:
    """The person a route authenticated, when they could also open Talk.

    A channel token is bound to the decision route. Only a verified
    button can supply a person through a separate live link check.
    Agent, flow and session credentials never count as a person.

    Args:
        user: The principal a route authenticated, or None.

    Returns:
        The user, or None when no signed-in person stands behind the call.
    """
    from preloop.api.managed_credentials import is_runtime_key

    if user is None or not getattr(user, "is_active", False):
        return None
    flags = getattr(user, "__dict__", {})
    if flags.get("_auth_bound_channel_action"):
        return None
    if is_runtime_key(flags.get("_auth_api_key")):
        return None
    return user


def prompt_blocker(db: Session, user: Any) -> str | None:
    """Why this person's decision may not be sent to a session as a prompt.

    A decision that reaches a session that stopped waiting starts a turn
    there, with the person's words in it. That is sending a prompt, so it
    takes the permission and the kind of sign-in that Talk takes. Without
    them the decision is kept, as before.

    Args:
        db: Database session.
        user: The person who decides, or None for a decision without one.

    Returns:
        The reason, or None when they may.
    """
    from preloop.utils.permissions import user_holds_permission

    if signed_in_person(user) is None:
        return "Only a person signed in to Preloop can send it to the session."
    if not user_holds_permission(db, user, "control_managed_agent"):
        return "You may not send prompts to agents."
    return None


def start_blocker(db: Session, agent: Any, user: Any, session_id: Any) -> str | None:
    """Why this person may not start or resume a session of this agent.

    The same rule as a new session in Talk, without the owner's consent
    request: a decision cannot wait for a second person, so ``ask_me`` reads
    as "not now" for anybody but the owner.

    Args:
        db: Database session.
        agent: The managed agent.
        user: The person who decides, or None for a decision without one.
        session_id: The session that would continue, for the visibility rule.

    Returns:
        The reason, or None when they may.
    """
    from fastapi import HTTPException

    from preloop.api.managed_credentials import is_managed_execution_credential
    from preloop.plugins.account_hooks import VISIBLE_MANAGED_AGENT, filter_viewable
    from preloop.services.member_scope import ensure_session_visible
    from preloop.utils.permissions import user_holds_permission

    name = getattr(agent, "display_name", None) or "this agent"
    if user is None or not getattr(user, "is_active", False):
        return "Only a signed-in person can start a session."
    if is_managed_execution_credential(user):
        return "Only a person can start a session."
    if signed_in_person(user) is None:
        # A chat button, a chat command or a key of an agent or a session.
        return "Only a person signed in to Preloop can start a session."
    if str(agent.account_id) != str(user.account_id):
        return "The agent belongs to another account."
    if not user_holds_permission(db, user, "control_managed_agent"):
        return "You may not send prompts to agents."
    if not filter_viewable(db, user, VISIBLE_MANAGED_AGENT, [agent]):
        return "You may not use this agent."
    if session_id is not None:
        try:
            ensure_session_visible(db, user, session_id)
        except HTTPException:
            return "You may not open the session that asked."
    owner = agent.owner_user_id is not None and str(agent.owner_user_id) == str(user.id)
    if owner or agent.others_may_start_sessions == "allow":
        return None
    return f"Only the owner of {name} may start its sessions."


def host_blocker(spawn: Any, agent: Any) -> str | None:
    """Why a worker cannot continue on this agent's machine.

    A supervisor records the machine a worker ran on. The sidecar of the
    agent runs where the agent was enrolled. A worker continues only when
    both are known and equal: a start directory means nothing elsewhere.

    Args:
        spawn: The worker's invocation, or None for a session that no
            supervisor started (it is tied to its agent by its principal).
        agent: The managed agent whose sidecar would run the session.

    Returns:
        The reason, or None when the machines match.
    """
    from preloop.utils.agent_name import short_hostname

    if spawn is None:
        return None
    ran_on = short_hostname(getattr(spawn, "host", None))
    runs_on = short_hostname(getattr(agent, "enrollment_hostname", None))
    unknown = {None, "unknown-host"}
    if ran_on in unknown or runs_on in unknown:
        return "Preloop cannot confirm the machine this worker ran on."
    if ran_on != runs_on:
        return f"The worker ran on {ran_on}, and this agent runs on {runs_on}."
    return None


def _session_name(session: Any, agent: Any) -> str | None:
    """Alias, else agent, else the title a session has on the Sessions page.

    The title comes last and bounded: it is often the first prompt.
    """
    alias = (getattr(session, "alias", None) or "").strip()
    if alias:
        return alias
    name = getattr(agent, "display_name", None) or getattr(
        session, "runtime_principal_name", None
    )
    if (name or "").strip():
        return str(name).strip()
    title = " ".join(str(getattr(session, "title", None) or "").split())
    return title[:80] or None


def target_for(
    db: Session,
    account_id: str,
    session: Any,
    *,
    user: Any,
    spawn: Any = None,
    ended: bool | None = None,
    for_anybody: bool = False,
) -> Target:
    """Read what can be done with one session for this person.

    Args:
        db: Database session.
        account_id: Account of the item. The session must belong to it.
        session: ``RuntimeSession`` row.
        user: The person who decides, or None.
        spawn: The invocation of a supervised worker, if it is one.
        ended: Override for a worker whose process exited before its session
            was marked ended.
        for_anybody: Leave out what depends on the person. Only for asking
            whether a decision of somebody could continue the work; never for
            a decision itself.

    Returns:
        The target. Every blocker is set when the session is of another
        account.
    """
    from preloop.services import worker_inbox
    from preloop.services.agent_control_dispatch import (
        CONTROL_NEW_SESSION_UNSUPPORTED_KINDS,
        SUPPORTED_CONTROL_AGENT_KINDS,
        agent_has_control_config,
        is_ended_subagent,
        native_control_session,
        native_session_id,
        resolve_session_control_mode,
        resumable_worker,
        session_managed_agent,
    )
    from preloop.utils.agent_name import short_hostname

    is_ended = session.ended_at is not None if ended is None else ended
    if str(session.account_id) != str(account_id):
        other = "The session belongs to another account."
        return Target(
            session.id, ended=is_ended, resume_blocked=other, start_blocked=other
        )
    agent = session_managed_agent(db, account_id=account_id, session=session)
    if agent is not None and str(agent.account_id) != str(account_id):
        agent = None
    directory = getattr(session, "start_directory", None) or None
    host = short_hostname(getattr(spawn, "host", None)) or (
        short_hostname(getattr(agent, "enrollment_hostname", None)) if agent else None
    )
    base = Target(
        session.id,
        name=_session_name(session, agent),
        host=host,
        ended=is_ended,
        agent_id=agent.id if agent is not None else None,
        agent_name=getattr(agent, "display_name", None),
        directory=directory,
    )
    if not is_ended:
        way = worker_inbox.answer_delivery(db, account_id, session)
        refused = None if for_anybody else prompt_blocker(db, user)
        prompts = way.mode == "prompt" and way.blocked is None and refused is None
        offline = way.reason_code == "control_offline"
        return replace(
            base,
            reachable=way.blocked is None and refused is None,
            prompts_now=prompts and not offline,
            prompts_later=prompts and offline,
            resume_blocked="The session has not ended.",
            start_blocked="The session has not ended.",
            reach_blocked=refused,
        )
    if agent is None:
        none = "No managed agent runs this session, so Preloop cannot start it."
        return replace(base, resume_blocked=none, start_blocked=none)
    if spawn is None:
        # A parent can be a worker itself: the machine rule is its own too.
        from preloop.models.crud import session_supervision

        spawn = session_supervision.latest_spawns(db, account_id, [session.id]).get(
            session.id
        )
        if spawn is not None:
            base = replace(base, host=short_hostname(spawn.host) or base.host)
    person = None if for_anybody else start_blocker(db, agent, user, session.id)
    shared = person or host_blocker(spawn, agent)
    kind = str(agent.agent_kind or agent.session_source_type or "").lower()
    label = agent.display_name or kind or "The agent"
    if shared is not None:
        common = shared
    elif agent.lifecycle_state != "active":
        common = f"{label} is {agent.lifecycle_state}."
    elif not agent_has_control_config(db, account_id=account_id, agent=agent):
        common = f"{label} has no Agent Control plugin on its machine."
    elif not directory:
        common = "The directory the session started in was not recorded."
    else:
        common = None
    resume = common
    if resume is None:
        if is_ended_subagent(session) and not resumable_worker(db, session):
            resume = "It ran inside its parent's process and has no session of its own."
        elif not native_control_session(agent, session) or not native_session_id(
            session, agent
        ):
            resume = "This harness cannot resume a session by its id."
        else:
            mode = resolve_session_control_mode(
                db, account_id=account_id, session=session
            )
            if mode.mode != "command":
                resume = mode.reason or "The session cannot be resumed."
    start = common
    if start is None and (
        kind not in SUPPORTED_CONTROL_AGENT_KINDS
        or kind in CONTROL_NEW_SESSION_UNSUPPORTED_KINDS
    ):
        start = f"{label} cannot start a session from Preloop."
    return replace(base, resume_blocked=resume, start_blocked=start)


# ---------------------------------------------------------------------------
# Words: what the agent reads
# ---------------------------------------------------------------------------


def quoted(text: Any, size: int = QUOTE_LIMIT) -> str:
    """Agent text on one line that cannot close the quotes around it.

    Args:
        text: Text an agent wrote.
        size: Longest quote.

    Returns:
        The bounded text, with an ellipsis when it was cut.
    """
    line = " ".join(str(text or "").split()).replace('"', "'")
    return line if len(line) <= size else line[: size - 1].rstrip() + "…"


#: Said instead of a comment that the approval route keeps from agents.
HIDDEN_COMMENT_WORDS = (
    "This approval route does not share comments with agents, so none is given here."
)


def person_line(
    comment: str | None,
    *,
    label: str = "comment",
    typed: bool = True,
    hidden: bool = False,
) -> str:
    """The person's words, or the plain statement that there were none.

    Args:
        comment: The text recorded with the decision, if any.
        label: What the words are: a comment or an answer.
        typed: The signed-in person typed exactly this text. False for text
            Preloop wrote (a form summary, "Done", a chat marker) and for a
            decision that came without a signed-in person.
        hidden: The approval route keeps comments from agents.

    Returns:
        One line that never invents words for the person, and never calls
        text their own words that they did not type.
    """
    if hidden:
        return HIDDEN_COMMENT_WORDS
    words = (comment or "").strip()
    if not words:
        return f"The person left no {label}."
    if not typed:
        return (
            f"The {label} as Preloop recorded it, not typed by the person as "
            f"free text: {words}"
        )
    if label == "answer":
        return ANSWER_MARK + words
    return f"The person's {label}, in their own words: {words}"


def decider_name(user: Any) -> str:
    """How a prompt names the person who decided."""
    if user is None:
        return "a person"
    return member_name(user, fallback="a person")


@dataclass(frozen=True)
class Words:
    """The text for each way of continuing."""

    #: What an asker that is still running reads.
    reply: str
    #: What a resumed session reads.
    resume: str
    #: The first prompt of a new session.
    start: str
    #: What the parent of a worker reads as a prompt.
    parent: str = ""


#: What a session reads when the approval allows its exact call once.
RECORDED_WORDS = "The decision is recorded. A repeated call asks again."
GRANT_WORDS = (
    "You may run exactly that call once within the next hour: the same tool "
    "with the same arguments is allowed once. Anything else asks again."
)
#: What a new session reads instead: the grant is the earlier session's.
NO_GRANT_WORDS = (
    "The approval was for the earlier session, so Preloop asks again when this "
    "session makes the call."
)


def _arguments_text(request: Any) -> str:
    """The call as it was shown, bounded, without server bookkeeping."""
    import json

    from preloop.utils.reserved_arguments import is_reserved_argument

    from preloop.services.approval_edit import is_edited, original_arguments

    # The agent repeats the call it made, also when a person corrected it.
    args = (
        original_arguments(request)
        if is_edited(request)
        else getattr(request, "tool_args", None)
    )
    clean = {
        key: value
        for key, value in (args.items() if isinstance(args, dict) else ())
        if not is_reserved_argument(key)
    }
    return quoted(json.dumps(clean, sort_keys=True, default=str), ARGUMENTS_LIMIT)


def approval_words(
    request: Any,
    *,
    user: Any,
    approved: bool,
    comment: str | None,
    granted: bool,
    task: str | None = None,
    typed: bool = True,
    hidden: bool = False,
) -> Words:
    """What an agent reads about a decided native call or question.

    Args:
        request: The decided approval request.
        user: The person who decided.
        approved: The decision.
        comment: The text recorded with the decision, if any.
        granted: The approval allows the exact call once in this session.
        task: The task of the worker that asked, when a supervisor named one.
        typed: The signed-in person typed exactly that text.
        hidden: The approval route keeps comments from agents.

    Returns:
        The text for each way of continuing.
    """
    who = decider_name(user)
    question = bool(getattr(request, "item_kind", None)) or getattr(
        request, "asks_question", False
    )
    if question:
        asked = quoted((getattr(request, "tool_args", None) or {}).get("question"))
        subject = (
            "Quoted from the session's own question, not written by the person: "
            f'"{asked}" (question {request.id}).'
        )
        if approved:
            # The answer is what was asked for: no route keeps it back.
            outcome = f"{who} answered. " + person_line(
                comment, label="answer", typed=typed
            )
        else:
            outcome = f"{who} declined to answer. " + person_line(
                comment, typed=typed, hidden=hidden
            )
        from preloop.services.question_defaults import overruled_words

        if already := overruled_words(request):
            outcome = f"{already}\n\n{outcome}"
        closing = "Continue the work with this."
    else:
        subject = (
            "Quoted from the session's own request, not written by the person: "
            f'tool "{quoted(request.tool_name, 120)}" with arguments '
            f'"{_arguments_text(request)}" (approval request {request.id}).'
        )
        outcome = (
            f"{who} approved it. " if approved else f"{who} declined it. "
        ) + person_line(comment, typed=typed, hidden=hidden)
        if not approved:
            closing = "The call did not run. Do not run it. Continue without it."
        elif is_poll_call(request):
            closing = (
                f"Collect the result with get_approval_status(request_id='{request.id}'). "
                "Polling runs the approved call. Do not resubmit it."
            )
        elif (getattr(request, "rule_context", None) or {}).get(
            "connection_note_review"
        ) is True and request.execution_notice:
            closing = request.execution_notice
        elif granted:
            from preloop.services.approval_edit import repeat_words

            closing = f"The call did not run. {GRANT_WORDS}"
            if changed := repeat_words(request):
                closing = f"{closing} {changed}"
        else:
            closing = (
                "The call did not run. The approval is on record, and Preloop "
                "asks again when the call is made."
            )
    body = f"{subject}\n\n{outcome}\n\n{closing}"
    work = (
        f'\n\nThe task, quoted from the supervisor\'s record: "{quoted(task, 255)}".'
        if task
        else ""
    )
    return Words(
        reply=f"[Preloop] A person decided a request of this session.\n\n{body}",
        resume=(
            "[Preloop] This session ended while a request waited for a person. "
            f"It is resumed with the decision.\n\n{body}"
        ),
        start=(
            "[Preloop] An earlier session in this directory ended while a request "
            "waited for a person. It could not be resumed, so this new session "
            f"continues its work.{work}\n\n" + body.replace(GRANT_WORDS, NO_GRANT_WORDS)
        ),
    )


#: Starts the line that tells a continued worker how to report.
REPORT_MARK = "\n\nWhen the work is done, report it with: "
#: Starts the person's answer in the prompt of a continued worker.
ANSWER_MARK = "The person's answer, in their own words: "


def report_line(spawn_id: Any) -> str:
    """How a worker that runs again reports its result.

    Args:
        spawn_id: The new invocation recorded for it.

    Returns:
        The closing paragraph of its prompt.
    """
    return (
        f"{REPORT_MARK}preloop sessions complete --session {spawn_id} --state "
        'clean --summary "<what you did>" (or --state needs_owner --question '
        '"<what you need>", or --state failed --summary "<why>").'
    )


def answer_in(text: str) -> str | None:
    """Take the person's answer back out of the prompt of a continued worker.

    Args:
        text: The stored prompt.

    Returns:
        The answer, or None when the text is not such a prompt.
    """
    # Text an agent wrote is quoted on one line, so only the real answer can
    # follow a paragraph break. A question that spells the mark out is not it.
    _, mark, rest = text.partition("\n\n" + ANSWER_MARK)
    if not mark:
        return None
    return rest.partition(REPORT_MARK)[0].strip() or None


def restart_text(text: str, task: str | None) -> str:
    """The first prompt of the session that replaces a resume that failed.

    Args:
        text: What the resumed session would have read.
        task: The task of the worker, when a supervisor named one.

    Returns:
        The same quoted request and the same words of the person, under an
        opening that says a new session continues the work.
    """
    rest = text.partition("\n\n")[2] or text
    work = (
        f'\n\nThe task, quoted from the supervisor\'s record: "{quoted(task, 255)}".'
        if task
        else ""
    )
    return (
        "[Preloop] An earlier session in this directory ended while it waited "
        "for a person. It could not be resumed, so this new session continues "
        f"its work.{work}\n\n" + rest.replace(GRANT_WORDS, NO_GRANT_WORDS)
    )


def worker_words(
    spawn: Any,
    outcome: Any,
    answer: str,
    *,
    report_as: UUID | None = None,
) -> Words:
    """What a worker, or a session started in its place, reads with an answer.

    Args:
        spawn: The invocation that asked.
        outcome: Its declaration with the question.
        answer: The person's answer.
        report_as: The new invocation to report on, when one was recorded.

    Returns:
        The text for each way of continuing.
    """
    from preloop.services.worker_inbox import answer_text

    asked = quoted(outcome.question)
    body = (
        "Quoted from the worker's own report, not written by the person: "
        f'"{asked}"\n\n' + person_line(answer, label="answer")
    )
    report = report_line(report_as) if report_as else ""
    alias = quoted(spawn.alias, 80)
    task = (
        f'\n\nThe task, quoted from the supervisor\'s record: "{quoted(spawn.task, 255)}".'
        if spawn.task
        else ""
    )
    return Words(
        reply=answer,
        parent=answer_text(spawn, outcome, "parent", answer),
        resume=(
            f'[Preloop] You are worker "{alias}". You asked a question and ended. '
            f"A person answered, and you are resumed to continue.\n\n{body}{report}"
        ),
        start=(
            f'[Preloop] Worker "{alias}" asked a question and ended, and could not '
            "be resumed. This new session continues its task in the same "
            f"directory.{task}\n\n{body}{report}"
        ),
    )


# ---------------------------------------------------------------------------
# Carrying it out
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Delivery:
    """How the text of one step is sent. Replaced in tests."""

    #: ``(session_id, text) -> (command id, queued, reason)`` for an open session.
    to_session: Callable[[UUID, str], tuple[str, bool, str | None]]
    #: ``(step, text) -> (command id, queued, reason, session id)``.
    resume: Callable[[Step, str], tuple[str, bool, str | None, UUID | None]]
    start: Callable[[Step, str], tuple[str, bool, str | None, UUID | None]]
    #: Keep the decision for whoever comes next. Returns reason and deadline.
    hold: Callable[[Step], tuple[str | None, datetime | None]]
    #: ``(session_id, text) -> (note id, expiry)``: a note for a session that
    #: may have ended, which it reads when it runs again.
    keep: Callable[[UUID, str], tuple[str, datetime]] | None = None


def carry_out(
    plan: Plan,
    step: Step,
    words: Words,
    delivery: Delivery,
    *,
    waiting: bool = False,
    hold_step: Step | None = None,
) -> Receipt:
    """Do what the plan says, falling back once to start and then to hold.

    Args:
        plan: The plan the step was chosen from.
        step: The step to carry out.
        words: The text for each way of continuing.
        delivery: How text is sent.
        waiting: A caller is blocked on the decision and reads it itself.
        hold_step: The step that keeps the decision, when the plan's default
            is another one. It is the last fallback.

    Returns:
        The receipt, with every step that failed first in ``fallback_from``.
    """
    failed: list[str] = []
    reasons: list[str] = []
    queue = [step, *plan.after(step)]
    for option in queue:
        try:
            receipt = _attempt(option, words, delivery, waiting=waiting)
        except DeliveryError as error:
            failed.append(option.action)
            reasons.append(error.reason)
            continue
        receipt.fallback_from = failed
        if failed:
            receipt.reason = _after_failure(reasons, receipt.reason)
        return receipt
    last = hold_step or (plan.default if plan.default.action == HOLD else RECORD_STEP)
    if step.action == HOLD:
        # Keeping the decision failed too: there is nothing further to try.
        return Receipt(
            HOLD,
            FAILED,
            reason=_after_failure(reasons, None),
            fallback_from=failed[:-1],
        )
    try:
        receipt = _attempt(last, words, delivery, waiting=False)
    except DeliveryError as error:
        reasons.append(error.reason)
        return Receipt(
            HOLD, FAILED, reason=_after_failure(reasons, None), fallback_from=failed
        )
    receipt.fallback_from = failed
    receipt.reason = _after_failure(reasons, receipt.reason)
    return receipt


def _after_failure(reasons: Sequence[str], then: str | None) -> str:
    """Say what failed first, and what happened instead."""
    first = " ".join(reason.rstrip(".") + "." for reason in reasons if reason)
    return f"{first} {then}".strip() if then else first


def _attempt(step: Step, words: Words, delivery: Delivery, *, waiting: bool) -> Receipt:
    """Carry out one step, or raise :class:`DeliveryError`."""
    common: dict[str, Any] = {
        "session_id": step.session_id,
        "name": step.name,
        "host": step.host,
    }
    if step.action in (REPLY, PROMPT):
        if waiting or step.session_id is None:
            return Receipt(
                REPLY, SENT, reason=step.reason or "The agent has it.", **common
            )
        command, queued, reason = delivery.to_session(step.session_id, words.reply)
        return Receipt(
            step.action,
            QUEUED if queued else SENT,
            reason=reason
            or ("The session was told." if step.action == PROMPT else None),
            command_id=command,
            **common,
        )
    if step.action == PROMPT_PARENT:
        assert step.session_id is not None
        command, queued, reason = delivery.to_session(step.session_id, words.parent)
        return Receipt(
            PROMPT_PARENT,
            QUEUED if queued else SENT,
            reason=reason,
            command_id=command,
            **common,
        )
    if step.action in (RESUME, START):
        send = delivery.resume if step.action == RESUME else delivery.start
        text = words.resume if step.action == RESUME else words.start
        command, queued, reason, session_id = send(step, text)
        common["session_id"] = session_id or step.session_id
        return Receipt(
            step.action,
            QUEUED if queued else STARTED,
            reason=reason,
            command_id=command,
            **common,
        )
    if step.record_only:
        return Receipt(HOLD, QUEUED, reason=RECORD_ONLY_REASON)
    reason, until = delivery.hold(step)
    return Receipt(HOLD, QUEUED, reason=reason or step.reason, until=until, **common)


def control_delivery(
    db: Session,
    *,
    user: Any,
    request: Any,
    hold: Callable[[Step], tuple[str | None, datetime | None]],
    metadata: Callable[[Step], dict[str, Any]] | None = None,
    compose: Callable[[Step, str, dict[str, Any]], str] | None = None,
    continued: ContinuedWorker | None = None,
    wake_agent_id: UUID | None = None,
) -> Delivery:
    """Send through Agent Control, as a person at the console would.

    Every prompt takes the server path behind the Agent Control prompt
    endpoint, so the consent, visibility and capability checks of that
    endpoint apply here as well.

    Args:
        db: Database session of a worker thread.
        user: The person who decided. Required for anything but ``hold``.
        request: The HTTP request, for the credential of a note's author.
        hold: Keeps the decision for whoever comes next.
        metadata: Extra command metadata for a resumed or started session.
        compose: Rewrites the text of a resumed or started session once that
            metadata is known (a continued worker is told how to report).
        wake_agent_id: Require a live prompt on this agent for an idle MCP turn.
        continued: The records ``metadata`` wrote for a worker that runs
            again. Each is taken back when its prompt is refused, and its
            parent is told once the prompt was accepted.

    Returns:
        The delivery.
    """
    from functools import partial

    import anyio
    from fastapi import HTTPException

    from preloop.schemas.agent_control import AgentControlSendMessageRequest

    account_id = str(user.account_id) if user is not None else ""

    def refused(error: HTTPException) -> DeliveryError:
        detail = error.detail
        if isinstance(detail, dict):
            detail = detail.get("message") or detail.get("code")
        return DeliveryError(str(detail or "The prompt was refused."))

    def prompt(agent_id: Any, message: AgentControlSendMessageRequest) -> Any:
        from preloop.api.endpoints.agent_control import _route_managed_agent_prompt

        if user is None:
            raise DeliveryError("Only a signed-in person can send a prompt.")
        try:
            # This runs on a worker thread; the prompt route is asynchronous.
            return anyio.from_thread.run(
                partial(
                    _route_managed_agent_prompt,
                    agent_id=str(agent_id),
                    request=message,
                    current_user=user,
                    db=db,
                )
            )
        except HTTPException as error:
            db.rollback()
            raise refused(error) from error

    def note(session_id: UUID, text: str) -> Any:
        from preloop.api.endpoints.operator_notes import _create_note
        from preloop.schemas.operator_notes import OperatorNoteCreate

        if user is None:
            raise DeliveryError("Only a signed-in person can leave a note.")
        try:
            return _create_note(
                db,
                request=request,
                current_user=user,
                payload=OperatorNoteCreate(text=text, runtime_session_id=session_id),
                route_session=False,
                commit=False,
            )
        except HTTPException as error:
            db.rollback()
            raise refused(error) from error

    def keep(session_id: UUID, text: str) -> tuple[str, datetime]:
        kept = note(session_id, text)
        return str(kept.command_id), kept.expires_at

    def to_session(session_id: UUID, text: str) -> tuple[str, bool, str | None]:
        from preloop.models.crud import session_supervision
        from preloop.services import worker_inbox

        # Checked again here: the plan is advice, this is the send.
        refused = prompt_blocker(db, user)
        if refused is not None:
            raise DeliveryError(refused)
        rows = session_supervision.sessions_by_id(db, account_id, [session_id])
        if not rows:
            raise DeliveryError("The session is gone.")
        way = worker_inbox.answer_delivery(db, account_id, rows[0])
        if way.blocked is not None:
            raise DeliveryError(way.blocked.get("message") or "Nothing reaches it.")
        if wake_agent_id is not None and (
            way.mode != "prompt"
            or way.queued
            or way.agent_id != wake_agent_id
            or rows[0].ended_at is not None
            or rows[0].turn_ended_at is None
        ):
            raise DeliveryError("The session is no longer idle and reachable.")
        if way.mode == "note":
            return str(note(session_id, text).command_id), True, way.reason
        sent = prompt(
            way.agent_id,
            AgentControlSendMessageRequest(
                message=text,
                target_session_id=session_id,
                metadata={"source": "console"},
            ),
        )
        queued = sent.delivery == "queued"
        reason = sent.delivery_message or sent.control_offline_reason or way.reason
        return str(sent.command_id), queued, reason if queued else None

    def started(
        step: Step, text: str, *, new: bool
    ) -> tuple[str, bool, str | None, UUID | None]:
        if step.agent_id is None:
            raise DeliveryError("No managed agent runs this session.")
        extra = metadata(step) if metadata else {}
        if compose is not None:
            text = compose(step, text, extra)
        message = (
            AgentControlSendMessageRequest(
                message=text,
                start_new_session=True,
                working_directory=step.directory,
                metadata={"source": "console"},
            )
            if new
            else AgentControlSendMessageRequest(
                message=text,
                target_session_id=step.session_id,
                metadata={"source": "console"},
            )
        )
        message._server_metadata = extra
        try:
            sent = prompt(step.agent_id, message)
        except Exception:
            if continued is not None:
                # The prompt route can commit on its way to a refusal: the
                # audit of an owner's consent does. A rollback alone would
                # then leave the record of a worker that got no command.
                db.rollback()
                continued.refused(extra)
            raise
        if continued is not None:
            continued.accepted(extra)
        queued = sent.delivery == "queued"
        reason = sent.delivery_message or sent.control_offline_reason
        session_id = sent.target_session_id or sent.runtime_session_id
        return (
            str(sent.command_id),
            queued,
            reason if queued else None,
            None if new else session_id,
        )

    return Delivery(
        to_session=to_session,
        resume=lambda step, text: started(step, text, new=False),
        start=lambda step, text: started(step, text, new=True),
        hold=hold,
        keep=keep,
    )


# ---------------------------------------------------------------------------
# Decisions on approval requests
# ---------------------------------------------------------------------------


@dataclass
class DecisionContext:
    """Who decides, and what they chose, for the request being handled."""

    user: Any = None
    user_id: Any = None
    choice: dict[str, Any] | None = None
    request: Any = None
    #: The comment or answer exactly as the person typed it, if they did.
    typed: str | None = None
    #: Depth of the person's decision being handled; 0 outside one.
    deciding: int = 0
    #: The receipt of the continuation this decision carried out.
    receipt: dict[str, Any] | None = None


#: Set by a decision route before it calls the approval service.
decision_context: ContextVar[DecisionContext | None] = ContextVar(
    "continuation_decision", default=None
)


def usable_after_end(db: Session, request: Any, session: Any) -> bool:
    """Whether a decision on a call can still continue its ended session.

    The end of a session closes the calls its permission hook left behind,
    because nobody can use a decision on them. This keeps a call open when
    an approval would be worth something: the call is one that a late
    approval allows once, and its session can be resumed or a new one can
    start in its place. Who may do that is decided when a person decides;
    here it is enough that somebody could.

    Args:
        db: Database session.
        request: The pending approval request of a native call.
        session: The session that made the call.

    Returns:
        True when the request should stay open.
    """
    from preloop.models.crud import session_supervision
    from preloop.services import session_grant

    if not session_grant.is_session_call(request):
        # Nothing would allow the repeated call: it would only ask again.
        return False
    if not getattr(session, "start_directory", None):
        return False
    account_id = str(request.account_id)
    spawn = session_supervision.latest_spawns(db, account_id, [session.id]).get(
        session.id
    )
    target = target_for(
        db, account_id, session, user=None, spawn=spawn, ended=True, for_anybody=True
    )
    return target.resume_blocked is None or target.start_blocked is None


def is_flow_run(request: Any) -> bool:
    """Whether a request belongs to a flow run, which keeps its own rules."""
    return bool(getattr(request, "execution_id", None))


def only_recorded(request: Any) -> bool:
    """Whether the asking agent said that the answer is only to be recorded.

    A human item declares how its work goes on (``continuation.mode``). With
    ``record`` the agent does not wait for the answer and no later session is
    owed it, so a person's answer must not prompt, resume or start anything.

    Args:
        request: The approval request.

    Returns:
        True for a human item in ``record`` mode.
    """
    if getattr(request, "item_kind", None) is None:
        return False
    from preloop.services import human_items

    return (human_items.continuation_of(request).get("mode") or "waiting") == "record"


REMOTE_CONTROL = (
    "This MCP client cannot be woken. Keep polling. To enable remote control, "
    "run preloop agents onboard codex-cli --level native --agent-control or "
    "preloop agents onboard claude-code --level native --agent-control and restart the client."
)


def is_poll_call(request: Any) -> bool:
    """Only handed-off MCP calls can be collected by a prompted session."""
    context = getattr(request, "rule_context", None) or {}
    return (
        isinstance(context, dict)
        and context.get("mcp_execution") == "poll"
        and not context.get("original_call_only")
        and not context.get("poll_resource")
        and not getattr(request, "item_kind", None)
        and not getattr(request, "asks_question", False)
        and not is_flow_run(request)
    )


def wake_blocker(db: Session, request: Any) -> str | None:
    """An account veto applies to every route, including previously filed calls."""
    from preloop.models.crud import crud_account
    from preloop.services.subject_governance import get_account_governance_defaults

    route = getattr(request, "approval_workflow", None)
    if getattr(route, "wake_after_approval", True) is False:
        return "Session wake is off for this route."
    account = crud_account.get(db, id=request.account_id)
    if (
        not account
        or get_account_governance_defaults(account.meta_data).get("wake_after_approval")
        is False
    ):
        return "Session wake is off for this account."
    return None


def poll_facts(
    db: Session, request: Any, user: Any, session: Any, now: datetime
) -> Facts:
    """A poll, a prompt and a resume are mutually exclusive."""
    from preloop.models.crud.console_inbox import POLLING_WINDOW
    from preloop.services.agent_control_dispatch import session_managed_agent

    account_id = str(request.account_id)
    agent = (
        session_managed_agent(db, account_id=account_id, session=session)
        if session
        else None
    )
    if (
        not agent
        or agent.id != request.managed_agent_id
        or agent.lifecycle_state != "active"
    ):
        return Facts("mcp", hold_reason=REMOTE_CONTROL)
    ended = session.ended_at is not None
    stopped = session.turn_ended_at
    polled = request.last_polled_at
    # Stop supersedes the last check of the turn. Only a check made
    # after Stop is evidence the caller is still collecting the decision.
    polling = (
        polled is not None
        and now - polled <= POLLING_WINDOW
        and (stopped is None or polled >= stopped)
    )
    working = stopped is None or session.turn_state == "working"
    if request.tool_result is not None or (not ended and (working or polling)):
        return Facts("mcp", waiting=True, asker=Target(session.id))
    refused = wake_blocker(db, request) or start_blocker(db, agent, user, session.id)
    if refused:
        return Facts("mcp", hold_reason=refused)
    target = target_for(db, account_id, session, user=user)
    if not ended:
        from preloop.services.agent_control_dispatch import resolve_session_control_mode

        control = resolve_session_control_mode(
            db, account_id=account_id, session=session
        )
        if control.mode != "command" or control.queued:
            return Facts("mcp", hold_reason=REMOTE_CONTROL)
    if not ended and not target.prompts_now:
        return Facts("mcp", hold_reason=REMOTE_CONTROL)
    # A replacement session would not own the original call.
    return Facts(
        "mcp",
        asker=replace(
            target,
            start_blocked=target.resume_blocked
            or "Only the asking session can collect this call.",
        ),
        hold_reason="The agent can still poll for the decision.",
    )


def continues(request: Any) -> bool:
    """Whether a decision on this request can continue anything at all.

    Args:
        request: The approval request.

    Returns:
        False for a flow run (a parked run resumes as before, a finished run
        is not restarted), for an unlinked non-MCP request, for an agent
        with a registered webhook, or for a record-only human item.
    """
    return (
        not getattr(request, "wake_state", None)
        and not is_flow_run(request)
        and (
            getattr(request, "runtime_session_id", None) is not None
            or is_poll_call(request)
        )
        and not only_recorded(request)
    )


def decided_automatically(request: Any) -> bool:
    """Whether nobody decided this request: a timeout, a bypass or a model.

    Such a decision can be recorded while a person's click is being handled
    (the click came after the deadline). It is not theirs, so it continues
    nothing and no prompt names them.

    Args:
        request: The decided approval request.

    Returns:
        True for an automatic approval and for a decision by an AI review.
    """
    return bool(
        getattr(request, "auto_approved_reason", None)
        or getattr(request, "decided_by_ai", False)
        or getattr(request, "answered_via", None) == "default"
    )


def caller_waits(request: Any, session_ended: bool, now: datetime) -> bool:
    """Whether a caller is blocked on this request, by the rule of the Inbox.

    The same rule as ``console_inbox._caller_waits``, for one row.

    Args:
        request: The approval request, pending or just decided.
        session_ended: Its session has ended.
        now: Current time, naive UTC.

    Returns:
        True when the decision reaches a waiting call by itself.
    """
    from preloop.models.crud.console_inbox import POLLING_WINDOW

    if isinstance(getattr(request, "defaulted_at", None), datetime):
        # The caller took the default. What a person decides now is a
        # correction, and nothing waits for it.
        return False
    context = getattr(request, "rule_context", None) or {}
    if (
        context.get("caller_stopped_at")
        or context.get("caller_left_at")
        or context.get("wait_ended_at")
    ):
        return False
    if is_flow_run(request):
        return True
    if context.get("mcp_execution") == "poll":
        return False
    if getattr(request, "runtime_session_id", None) is not None and session_ended:
        return False
    if getattr(request, "item_kind", None) is not None:
        polled = getattr(request, "last_polled_at", None)
        return polled is not None and now - polled <= POLLING_WINDOW
    return True


def collect_poll(request: Any) -> None:
    """Claim delivery under the same row lock as replay, including declines.

    The conditional continuation UPDATE sees this receipt after the poll
    commits. A poll following a wake preserves the prompt's own receipt.
    """
    context = request.rule_context or {}
    if RECEIPT_KEY not in context:
        receipt = Receipt(
            REPLY,
            SENT,
            session_id=request.runtime_session_id,
            reason="The session collected the decision by polling.",
        )
        request.rule_context = {**context, RECEIPT_KEY: receipt.to_dict()}


def stored_receipt(request: Any) -> dict[str, Any] | None:
    """The receipt of the first decision on a request, if it continued."""
    context = getattr(request, "rule_context", None)
    receipt = context.get(RECEIPT_KEY) if isinstance(context, dict) else None
    if isinstance(receipt, dict) and receipt.get("action") in ACTIONS:
        return receipt
    return None


def facts_for_request(
    db: Session, request: Any, user: Any, *, decided: bool = False
) -> Facts | None:
    """Read who asked for an approval or an answer, and what can continue.

    Args:
        db: Database session.
        request: The approval request.
        user: The person who decides or reads, or None.
        decided: The request was decided a moment ago; judge the caller as
            it was when the decision came.

    Returns:
        The facts, or None when a decision continues nothing (a flow run, a
        request without a session).
    """
    from preloop.models.crud.approval_request import RETRY_WINDOW, joined_by_retry

    from preloop.models.crud import crud_runtime_session, session_supervision
    from preloop.services import session_grant

    if not continues(request):
        return None
    account_id = str(request.account_id)
    if request.runtime_session_id is None:
        return Facts("mcp", hold_reason=REMOTE_CONTROL)
    session = crud_runtime_session.get_account_session(
        db, account_id=account_id, runtime_session_id=str(request.runtime_session_id)
    )
    question = bool(getattr(request, "item_kind", None)) or bool(
        getattr(request, "asks_question", False)
    )
    context = request.rule_context or {}
    if not question and context.get("mcp_execution") and not is_poll_call(request):
        # Inline and restricted calls are owned by their original caller.
        return Facts("approval", waiting=True)
    if is_poll_call(request):
        return poll_facts(
            db, request, user, session, datetime.now(UTC).replace(tzinfo=None)
        )
    kind = "question" if question else "approval"
    if session is None:
        return Facts(kind)
    spawn = session_supervision.latest_spawns(db, account_id, [session.id]).get(
        session.id
    )
    now = datetime.now(UTC).replace(tzinfo=None)
    target = target_for(db, account_id, session, user=user, spawn=spawn)
    waiting = (
        decided or getattr(request, "status", None) == "pending"
    ) and caller_waits(request, target.ended, now)
    hold_session = None
    if not waiting and not question and (disabled := wake_blocker(db, request)):
        target = replace(
            target,
            reachable=False,
            reach_blocked=disabled,
            resume_blocked=disabled,
            start_blocked=disabled,
        )
    if question and getattr(request, "item_kind", None):
        from preloop.services.human_items import ANSWER_DELIVERY_WINDOW

        hold_reason = (
            "The answer is kept for the next session of this agent in the same "
            "repository."
        )
        hold_until = datetime.now(UTC) + ANSWER_DELIVERY_WINDOW
    elif question:
        hold_reason = (
            "The answer is kept with the question. The agent reads it with "
            "get_approval_status when it comes back."
        )
        hold_until = None
    elif session_grant.is_session_call(request):
        hold_reason = (
            "If this session comes back and makes the same call within an hour, "
            "it is allowed once."
        )
        hold_until = datetime.now(UTC) + timedelta(seconds=session_grant.GRANT_SECONDS)
        hold_session = target
    elif joined_by_retry(request):
        hold_reason = (
            "If this session comes back and makes the same call within an hour, "
            "it is allowed once."
        )
        hold_until = datetime.now(UTC) + RETRY_WINDOW
        hold_session = target
    else:
        hold_reason = RECORDED_WORDS
        hold_until = None
    return Facts(
        kind,
        waiting=waiting,
        asker=target,
        hold_reason=hold_reason,
        hold_until=hold_until,
        hold_session=hold_session,
    )


def plan_for_request(
    db: Session, request: Any, user: Any, *, decided: bool = False
) -> Plan | None:
    """The plan of one approval request for one person.

    Args:
        db: Database session.
        request: The approval request.
        user: The person who decides or reads, or None.
        decided: The request was decided a moment ago.

    Returns:
        The plan, or None when a decision continues nothing.
    """
    facts = facts_for_request(db, request, user, decided=decided)
    return decide(facts) if facts is not None else None


class PersonDecides:
    """Mark the code inside as a decision a person made.

    Automatic decisions (a timeout, a standing approval, an AI review) go
    through the same service and must never start a session: nobody is there
    to hold the consent, and nobody wrote the words a prompt would quote.
    """

    def __init__(self, user_id: Any) -> None:
        """Remember who decides.

        Args:
            user_id: The person, or None for a decision by a one-time link.
        """
        self.user_id = user_id
        self.token: Any = None

    def __enter__(self) -> DecisionContext:
        """Keep the context a route set, or start one for this decision."""
        current = decision_context.get()
        if current is None:
            current = DecisionContext(user_id=self.user_id)
            self.token = decision_context.set(current)
        elif current.user_id is None and current.user is None:
            current.user_id = self.user_id
        current.deciding += 1
        return current

    def __exit__(self, *error: object) -> None:
        """Leave the decision."""
        current = decision_context.get()
        if current is not None:
            current.deciding -= 1
        if self.token is not None:
            decision_context.reset(self.token)


def person_deciding() -> DecisionContext | None:
    """The context of the person's decision being handled, if there is one."""
    current = decision_context.get()
    return current if current is not None and current.deciding > 0 else None


@contextmanager
def decided_by(
    user: Any,
    *,
    choice: dict[str, Any] | None = None,
    request: Any = None,
    typed: str | None = None,
) -> Iterator[DecisionContext]:
    """Name the person behind the decision a route is about to record.

    Args:
        user: The signed-in person, as the route authenticated them.
        choice: Their ``continue_with``, or None for the default.
        request: The HTTP request.
        typed: The comment or answer text as they typed it, if they did.

    Yields:
        The context; ``receipt`` is set once the decision continued the work.
    """
    context = DecisionContext(
        user=user,
        user_id=getattr(user, "id", None),
        choice=choice,
        request=request,
        typed=typed,
    )
    token = decision_context.set(context)
    try:
        yield context
    finally:
        decision_context.reset(token)


def check_choice(db: Session, request: Any, user: Any, choice: dict[str, Any]) -> None:
    """Refuse a ``continue_with`` that the plan of this request does not offer.

    Args:
        db: Database session.
        request: The approval request, still open.
        user: The person who decides.
        choice: Their ``continue_with``.

    Raises:
        ChoiceError: When it is not the default, an alternative or "hold".
    """
    plan = plan_for_request(db, request, user)
    if plan is None:
        if choice.get("action") == HOLD:
            return
        raise ChoiceError("A decision on this request continues nothing by itself.")
    plan.choose(choice)


#: How long a claim without a receipt counts as still being carried out.
CLAIM_WINDOW = timedelta(minutes=2)


def in_flight(request: Any, now: datetime | None = None) -> bool:
    """Whether the first decision is still carrying its continuation out.

    A claim that a crash left behind stays on the request, and nothing is
    sent for it again: the decision stands and continues nothing. It stops
    counting as in flight after a short while, so a repeat does not wait
    for a receipt that will never be written.

    Args:
        request: The decided approval request.
        now: The current time, for tests.

    Returns:
        True while a claim younger than ``CLAIM_WINDOW`` has no receipt.
    """
    context = getattr(request, "rule_context", None)
    claim = context.get(RECEIPT_KEY) if isinstance(context, dict) else None
    if not isinstance(claim, dict) or claim.get("state") != "sending":
        return False
    try:
        since = datetime.fromisoformat(str(claim.get("at")))
    except ValueError:
        return False
    if since.tzinfo is None:
        since = since.replace(tzinfo=UTC)
    return (now or datetime.now(UTC)) - since < CLAIM_WINDOW


class _NoRequest:
    """Stands for the HTTP request of a decision that came without one."""

    headers: dict[str, str] = {}
    client = None


def client_metadata(metadata: dict[str, Any]) -> dict[str, Any]:
    """Drop the metadata only the server may set from a client's prompt.

    Args:
        metadata: The metadata a client sent with a prompt.

    Returns:
        It without the keys that tie a prompt to a decision.
    """
    server_only = (
        TICKET_KEY,
        REQUEST_KEY,
        QUESTION_KEY,
        FALLBACK_KEY,
        FOLLOW_UP_KEY,
    )
    return {key: value for key, value in metadata.items() if key not in server_only}


class ContinuedWorker:
    """The new records of a worker that a decision resumes or starts again.

    A finalized invocation takes no further result. The worker therefore
    reports on a record of its own, under the same parent and task, which
    also closes its earlier question. That record is written before the
    prompt is sent, because the prompt names it and the command carries its
    ticket. Two things follow from the order:

    * A prompt that is refused takes its record back. The prompt route can
      commit before it refuses, so a rollback is not enough.
    * The parent is told that the worker runs again only once the prompt was
      accepted, so that it is never told about a run that did not start.
    """

    def __init__(self, db: Session, spawn: Any) -> None:
        """Remember whose records these are.

        Args:
            db: Database session of the delivery.
            spawn: The invocation that asked and ended.
        """
        self._db = db
        self._spawn = spawn
        self._account_id = spawn.account_id
        self._parent_session_id = spawn.parent_session_id
        self._alias = spawn.alias
        #: Ticket -> the new record's id, and what the parent reads about it.
        self._staged: dict[str, tuple[Any, str]] = {}

    def stage(self, step: Step, *, summary: str) -> dict[str, Any]:
        """Write the record for one resume or start, before its prompt.

        Args:
            step: The resume or start that continues the worker.
            summary: What the parent reads about why the worker runs again.

        Returns:
            The command metadata that names the record.
        """
        from preloop.models.crud import session_supervision

        fresh, ticket = session_supervision.continue_spawn(
            self._db,
            self._spawn,
            runtime_session_id=(
                self._spawn.runtime_session_id if step.action == RESUME else None
            ),
        )
        self._staged[ticket] = (fresh.id, summary)
        return {TICKET_KEY: ticket}

    def report_as(self, extra: dict[str, Any]) -> Any:
        """The id the worker reports on, for the command with ``extra``."""
        staged = self._staged.get(str(extra.get(TICKET_KEY)))
        return staged[0] if staged else None

    def accepted(self, extra: dict[str, Any]) -> None:
        """Tell the parent about the run whose prompt was accepted."""
        staged = self._staged.get(str(extra.get(TICKET_KEY)))
        if staged is None or self._parent_session_id is None:
            return
        _tell_parent(
            self._db,
            account_id=self._account_id,
            parent_session_id=self._parent_session_id,
            alias=self._alias,
            fresh_id=staged[0],
            summary=staged[1],
        )

    def refused(self, extra: dict[str, Any]) -> None:
        """Take back the record of a prompt that was refused. Never raises.

        The session has been rolled back. The record is still there when the
        prompt route committed before it refused, and is removed for good.
        """
        from preloop.models.crud import session_supervision

        ticket = str(extra.get(TICKET_KEY) or "")
        if self._staged.pop(ticket, None) is None:
            return
        try:
            session_supervision.finish_continued(
                self._db, self._account_id, ticket, failed=True, started=False
            )
            self._db.commit()
        except Exception:  # noqa: BLE001 - the refusal is what the caller reads
            self._db.rollback()
            logger.error("Could not remove the record of a refused worker prompt")


def _tell_parent(
    db: Session,
    *,
    account_id: Any,
    parent_session_id: Any,
    alias: Any,
    fresh_id: Any,
    summary: str,
) -> None:
    """Leave a note for the parent of a worker that runs again. Never raises."""
    from preloop.models.crud import crud_agent_control_command, crud_runtime_session
    from preloop.services import operator_notes

    try:
        parent = crud_runtime_session.get_account_session(
            db,
            account_id=str(account_id),
            runtime_session_id=str(parent_session_id),
        )
        if parent is None or parent.ended_at is not None:
            return
        now = datetime.now(UTC)
        expires = now + timedelta(seconds=operator_notes.DEFAULT_NOTE_TTL_SECONDS)
        note_id = operator_notes.new_note_id()
        body = (
            f"[preloop] Subsession {alias} runs again ({fresh_id}). {summary} "
            "Do not start this task a second time; its result will be reported "
            "here."
        )[: operator_notes.MAX_NOTE_BODY_CHARS]
        author = "Preloop session supervision"
        crud_agent_control_command.create_note(
            db,
            account_id=account_id,
            managed_agent_id=None,
            runtime_session_id=parent.id,
            note_id=note_id,
            body=body,
            envelope=operator_notes.build_note_envelope(
                note_id=note_id,
                body=body,
                runtime_session_id=str(parent.id),
                managed_agent_id=None,
                author_user_id=None,
                author_display=author,
                author_auth_method=operator_notes.AUTH_METHOD_AGENT,
                created_at=now,
                expires_at=expires,
            ),
            author_display=author,
            author_auth_method=operator_notes.AUTH_METHOD_AGENT,
            created_by_user_id=None,
            expires_at=expires,
            source="session_supervision",
            commit=False,
        )
    except Exception:  # noqa: BLE001 - the worker continues either way
        logger.error("Could not tell the parent that worker %s runs again", fresh_id)


def button_actor(db: Session, context: DecisionContext, request: Any) -> Any:
    """Re-read the signed button's connection, link and active membership."""
    from preloop.models.crud import crud_chat

    state = getattr(context.request, "state", None)
    button = getattr(state, "approval_button", None)
    provider = getattr(state, "channel_provider", None)
    if (
        not isinstance(button, dict)
        or button.get("request") != str(request.id)
        or provider not in ("slack", "mattermost")
        or getattr(state, "paired_channel_action", False) is not True
        or getattr(context.user, "_auth_bound_channel_action", False) is not True
        or str(context.user.account_id) != str(request.account_id)
    ):
        return None
    connection = crud_chat.connections.get(db, UUID(button["connection"]))
    if (
        not connection
        or connection.provider != provider
        or connection.account_id != request.account_id
    ):
        return None
    actor = crud_chat.principal(db, connection, button["external"])
    if (
        actor is None
        or actor.id != context.user_id
        or actor.account_id != request.account_id
    ):
        return None
    return actor


def chat_facts(db: Session, request: Any, user: Any, facts: Facts) -> Facts:
    """Limit a button decision to the asking session, including on failure."""
    from preloop.models.crud import crud_managed_agent

    target = facts.asker
    if not target or facts.waiting or facts.kind == "mcp":
        # Poll calls already require owner consent and rule out replacements.
        return facts
    reason: str | None
    if not target.agent_id or target.agent_id != request.managed_agent_id:
        reason = "The asking agent is unavailable."
    else:
        agent = crud_managed_agent.get_for_account(
            db, account_id=str(request.account_id), agent_id=str(target.agent_id)
        )
        if agent is None or agent.lifecycle_state != "active":
            reason = "The asking agent is unavailable."
        else:
            reason = wake_blocker(db, request) or start_blocker(
                db, agent, user, target.session_id
            )
            if not target.ended and not target.prompts_now:
                reason = reason or "The session cannot take a prompt now."
    return replace(
        facts,
        asker=replace(
            target,
            reachable=target.reachable and not reason,
            reach_blocked=reason or target.reach_blocked,
            resume_blocked=reason or target.resume_blocked,
            start_blocked=reason
            or target.resume_blocked
            or "Chat can only resume the asking session.",
        ),
    )


def chat_result(request: Any) -> str:
    """Describe delivery without exposing names, hostnames or private comments."""
    receipt = stored_receipt(request)
    if not receipt:
        return ""
    if receipt["action"] == HOLD or receipt.get("state") == FAILED:
        reason = receipt.get("reason") or ""
        if reason.startswith("Session wake is off"):
            return "Session wake is off for this account or route."
        if reason == REMOTE_CONTROL:
            return "No reachable session. The client must poll."
        if reason.startswith(("Only a ", "Only the owner", "You may not")):
            return "The decision was saved. Prompt permission was not confirmed."
        return "The decision was saved. The asking session could not be reached."
    if receipt.get("state") == QUEUED:
        return "The decision was queued for the asking session."
    if receipt["action"] == REPLY and not receipt.get("command_id"):
        return "The caller reads the decision directly. No prompt was sent."
    return "The session was told."


def continue_request(request_id: UUID, account_id: Any) -> dict[str, Any] | None:
    """Carry out what a person's decision on an approval request does next.

    Runs on a worker thread, in a session of its own, after the decision is
    committed. The continuation is claimed first, so a repeat, a retry and a
    second person all get the first receipt and nothing is sent twice.

    Args:
        request_id: The decided approval request.
        account_id: Its account.

    Returns:
        The receipt, or None when the decision continues nothing.
    """
    from preloop.models.crud import crud_approval_request
    from preloop.models.db.session import get_session_factory

    context = person_deciding()
    if context is None:
        return None
    with get_session_factory()() as db:
        [request] = crud_approval_request.by_ids(
            db, account_id=account_id, request_ids=[request_id]
        ) or [None]
        if (
            request is None
            or request.status not in ("approved", "declined")
            or not continues(request)
            or decided_automatically(request)
        ):
            return None
        if not crud_approval_request.claim_continuation(
            db,
            request_id=request.id,
            account_id=request.account_id,
            key=RECEIPT_KEY,
            claim={"state": "sending", "at": _iso(datetime.now(UTC))},
        ):
            db.refresh(request)
            return stored_receipt(request)
        chat = getattr(context.user, "_auth_bound_channel_action", False) is True
        try:
            # Even a valid button can have lost its link while the decision
            # was in the queue or waiting for the claim.
            user = (
                button_actor(db, context, request)
                if chat
                else signed_in_person(context.user)
            )
            if user is not None and str(user.account_id) != str(request.account_id):
                user = None
            receipt = _continue_claimed(db, request, user, context)
        except Exception as error:  # noqa: BLE001 - the decision itself stands
            db.rollback()
            logger.error(
                "Continuation of approval %s failed: %s",
                request.id,
                type(error).__name__,
            )
            receipt = Receipt(
                HOLD, FAILED, reason="Preloop could not continue the work."
            )
        stored = receipt.to_dict()
        if chat:
            stored["asking_session_only"] = True
        crud_approval_request.store_continuation(
            db,
            request_id=request.id,
            account_id=request.account_id,
            key=RECEIPT_KEY,
            receipt=stored,
        )
        return stored


def _continue_claimed(
    db: Session, request: Any, user: Any, context: DecisionContext
) -> Receipt:
    """Plan and carry out the continuation of a claimed request."""
    from preloop.models.crud.approval_request import RETRY_WINDOW, joined_by_retry
    from preloop.models.crud import session_supervision
    from preloop.services import human_items, session_grant

    facts = facts_for_request(db, request, user, decided=True)
    assert facts is not None
    if getattr(context.user, "_auth_bound_channel_action", False) is True:
        facts = chat_facts(db, request, user, facts)
    plan = decide(facts)
    try:
        step = plan.choose(context.choice)
    except ChoiceError:
        # What was offered changed between the page and the decision.
        step = plan.default
    approved = request.status == "approved"
    waiting = facts.waiting and step.action == REPLY
    granted_until = None
    if approved and not waiting and not step.record_only and facts.kind != "mcp":
        granted_until = session_grant.mint(db, request)
        if granted_until is None and joined_by_retry(request):
            # The same call takes the approval, without a separate grant.
            granted_until = datetime.now(UTC) + RETRY_WINDOW
    spawn = None
    if facts.asker is not None and step.action in (RESUME, START):
        spawn = session_supervision.latest_spawns(
            db, str(request.account_id), [facts.asker.session_id]
        ).get(facts.asker.session_id)
    from preloop.services.external_approval import hide_agent_comment

    recorded = (request.approver_comment or "").strip()
    typed = (context.typed or "").strip() if user is not None else ""
    words = approval_words(
        request,
        user=user,
        approved=approved,
        comment=recorded,
        granted=granted_until is not None,
        task=getattr(spawn, "task", None),
        typed=bool(typed) and typed == recorded,
        hidden=hide_agent_comment(request),
    )

    def hold(kept: Step) -> tuple[str | None, datetime | None]:
        # The step's reason says first why nothing was started, when
        # something stood in the way, and then what the decision waits for.
        said = kept.reason or facts.hold_reason
        if facts.kind == "mcp":
            return said, None
        if facts.kind == "question" and getattr(request, "item_kind", None):
            human_items.deliver_answer(db, request, force=True)
            return said, facts.hold_until
        if granted_until is not None:
            return said, granted_until
        if facts.kind == "question":
            return said, None
        # Declined, or not a call this session can repeat: no grant waits.
        waits = facts.hold_reason
        if said and waits and said.endswith(waits):
            return said[: -len(waits)] + RECORDED_WORDS, None
        return RECORDED_WORDS, None

    again = (
        ContinuedWorker(db, spawn)
        if spawn is not None and spawn.finalized_at is not None
        else None
    )

    def metadata(chosen: Step) -> dict[str, Any]:
        extra: dict[str, Any] = {REQUEST_KEY: str(request.id)}
        if again is not None:
            verb = "resumed" if chosen.action == RESUME else "started again"
            extra.update(
                again.stage(
                    chosen,
                    summary=(
                        f"It was {verb} after {decider_name(user)} "
                        f"{'approved' if approved else 'declined'} a request "
                        "it made."
                    ),
                )
            )
        return extra

    def compose(chosen: Step, text: str, extra: dict[str, Any]) -> str:
        report_as = again.report_as(extra) if again is not None else None
        return text + report_line(report_as) if report_as else text

    delivery = control_delivery(
        db,
        user=user,
        request=context.request or _NoRequest(),
        hold=hold,
        metadata=metadata,
        compose=compose,
        continued=again,
        wake_agent_id=request.managed_agent_id if step.action == PROMPT else None,
    )
    hold_step = _hold(facts, None)
    receipt = carry_out(
        plan, step, words, delivery, waiting=waiting, hold_step=hold_step
    )
    db.commit()
    return receipt


def mark_if_decided(db: Session, user: Any, entries: Sequence[InboxEntry]) -> None:
    """Say on each listed approval or question what a decision does next.

    Only for the rows of one page: each plan resolves a session.

    Args:
        db: Database session.
        user: The reader, who would decide.
        entries: The page, changed in place.
    """
    from preloop.models.crud import crud_approval_request

    wanted: dict[UUID, InboxEntry] = {}
    for entry in entries:
        if (
            entry.id.startswith("approval:")
            and entry.state == "waiting"
            and entry.eligible
            and entry.kind in ("approvals", "questions")
        ):
            try:
                wanted[UUID(entry.id.partition(":")[2])] = entry
            except ValueError:
                continue
    if not wanted:
        return
    account_id = str(user.account_id)
    for request in crud_approval_request.by_ids(
        db, account_id=account_id, request_ids=list(wanted)
    ):
        plan = plan_for_request(db, request, user)
        if plan is not None:
            wanted[request.id].if_decided = plan.to_dict()
