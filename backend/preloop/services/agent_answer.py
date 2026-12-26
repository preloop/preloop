"""The last check on what the Preloop agent says to a person.

The agent never sees the screen, so it cannot say what is open on it. Such a
claim is left out and the instruction after it stays. The card beside the
answer shows the real state of the form.

A person never reads the name of an internal operation or tool, or that
something is not "authorized". A sentence that says so is left out. When
nothing useful remains, the server answers instead: with the things the
person can choose from when they named none, or with the page where they can
do it themselves. No model is called.

A tool call that the model wrote out as text is no answer either. What stood
before it is kept when it answers. Otherwise the turn fails, and the person can
ask again.
"""

import re
from collections.abc import Callable
from typing import Any, NamedTuple

from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import (
    agent_guide,
    agent_settings,
    crud_user,
    flow_conversation,
)
from preloop.plugins.account_hooks import VISIBLE_FLOW, filter_viewable
from preloop.services import (
    agent_openers,
    agent_setup,
    agent_tool_text,
    capabilities,
)
from preloop.services.agent_reads import scan_text
from preloop.services.console_destinations import registry
from preloop.services.operation_classifier import CORE_ROUTES
from preloop.tools.builtin_defs import BRIDGE_SCHEMAS

_IDS = frozenset(operation for operation, _ in CORE_ROUTES.values())
_TOOLS = "|".join(sorted((re.escape(name) for name in BRIDGE_SCHEMAS), reverse=True))
_WORD = re.compile(r"[A-Za-z][A-Za-z0-9]*(?:_[A-Za-z0-9]+)+")
_INTERNAL = re.compile(
    # Generated operation ids, also of a route this release does not list.
    r"\b[a-z][a-z0-9_]*_api_v\d+_[a-z0-9_]+\b"
    rf"|(?:{_TOOLS})\b"
    r"|\b(?:un)?authori[sz]ed (?:\w+ ){0,2}(?:tools?|operations?)\b"
    r"|\b(?:mutations?|operation ids?|tool ?sets? available to me)\b"
    r"|\b(?:read-only|write|exposed|supported|unsupported|available) operations?\b"
    r"|\boperations? (?:\w+ ){0,3}(?:exposed|available|authori[sz]ed|supported)\b",
    re.I,
)
_FORM = r"(?:form|dialog|editor|wizard)"
_SCREEN = r"(?:form|dialog|editor|wizard|page|invite|invitation)"
_PUT = r"(?:is|has\sbeen|should\sbe|should\snow\sbe)\s(?:now\s|already\s)?"
# "The invite form is open." or "I've opened the budget editor for you" at the
# start of a sentence, up to where the instruction to the person begins.
_CLAIM = re.compile(
    r"(?:(?:okay|ok|done|great|sure|perfect|all set|now)\s?[,.!:]?\s+)?"
    r"(?:(?:the|an?|your|this)\s(?:[\w'’$.-]+\s){0,5}?"
    rf"(?:{_SCREEN}\s{_PUT}(?:open(?:ed)?(?!\sto\b)|on\s(?:the|your)\sscreen)"
    rf"|{_FORM}\s{_PUT}(?:up|ready|filled|prefilled|pre-filled))"
    r"|i(?:\shave|['’]ve)?\s(?:just\s|now\s|already\s)?"
    r"(?:opened|filled|prefilled|pre-filled|pulled\sup|brought\sup|selected|"
    r"preselected|pre-selected|loaded)\b"
    rf"(?=[^.!?;—\n]*(?:\b{_SCREEN}\b|\b(?:preset|repository|tracker|budget|"
    r"fields?|limit|warning)\b|\$\d)))"
    r"(?P<rest>(?:[^.!?:;—\n]|\.(?=\d))*)(?:[.!?:;—]+\s*|$)",
    re.I,
)
# Where the instruction starts inside the claim's own sentence.
_THEN = re.compile(r"(?:,\s*(?:so|and|then|just)|\s(?:so|and)(?:\sthen)?)\s+", re.I)
_ORDER = re.compile(
    r"(?:please\s+|you\s+(?:can|need\s+to|only\s+need\s+to|just\s+need\s+to)\s+)?"
    r"(?:enter|type|choose|pick|select|press|click|check|review|add|set|confirm|"
    r"save|send|fill|paste|name|give|decide)\b",
    re.I,
)
# An aside that only names internals. The sentence around it can stay.
_ASIDE = re.compile(r"\s{0,3}[(\[]\s?[`'\"]?([\w-]{1,200})[`'\"]?\s?[)\]]")
_SENTENCE = re.compile(r"(?<=[.!?;])\s+")
_MARKER = re.compile(r"^\s*(?:[-*•]|\d+[.)])?\s*")
# Fewer letters than this is no answer: "Sorry.", "I see."
_ENOUGH = 20
_LISTED = 10

PREPARED = "Here is what I have for you. You can go on from the card here."

_LEAD = (
    r"(?:(?:please|hi|hey|hello)[\s,]+)*"
    r"(?:(?:can|could|would) you (?:please )?|i (?:want|need|would like) to |"
    r"help me (?:to )?|let's |how (?:do|can) i )?"
)
_UNNAMED = re.compile(
    _LEAD + r"(?P<verb>pause|disable|resume|enable|unpause) "
    r"(?:(?:a|one|one of (?:my|our|the)|some|any|my|our|the) )?flows?"
    r"(?: (?:please|for me|now))?",
    re.I,
)


def _internal(text: str, typed: str) -> bool:
    """Whether a text names internals the person did not name themselves."""
    said = typed.casefold()
    found = [match[0] for match in _INTERNAL.finditer(text)]
    found += [word for word in _WORD.findall(text) if word in _IDS]
    return any(term.casefold() not in said for term in found)


def _unclaimed(sentence: str) -> str:
    """Leave out a claim about the screen and keep the instruction after it."""
    claim = _CLAIM.match(sentence)
    if claim is None:
        return sentence
    rest = sentence[claim.end() :]
    for joint in _THEN.finditer(claim["rest"]):
        order = claim["rest"][joint.end() :]
        if _ORDER.match(order):
            end = sentence[claim.end("rest") : claim.end()]
            rest = order + end + rest
            break
    return rest[:1].upper() + rest[1:]


def grounded(answer: str) -> str:
    """Leave out what an answer says about forms being open or filled."""
    if not re.search(rf"\b{_SCREEN}\b|\bI\b", answer, re.I):
        return answer
    kept = []
    for line in answer.split("\n"):
        if not line.strip():
            kept.append(line)
            continue
        marker = _MARKER.match(line)
        lead = marker[0] if marker else ""
        parts = _SENTENCE.split(line[len(lead) :])
        clean = [text for part in parts if (text := _unclaimed(part))]
        if clean == parts:
            kept.append(line)
        elif clean:
            kept.append(lead + " ".join(clean))
    return re.sub(r"\n{3,}", "\n\n", "\n".join(kept)).strip()


def plain(answer: str, typed: str) -> tuple[str, int]:
    """Leave out every sentence that names internals.

    Args:
        answer: What the model wrote.
        typed: The person's message. A word they used themselves may be
            answered with.

    Returns:
        The rest of the answer, and how many sentences were left out.
    """
    if not _internal(answer, typed):
        return answer, 0
    dropped, kept = 0, []
    for line in answer.split("\n"):
        line = _ASIDE.sub(lambda m: "" if _internal(m[1], typed) else m[0], line)
        marker = _MARKER.match(line)
        lead = marker[0] if marker else ""
        sentences = _SENTENCE.split(line[len(lead) :])
        clean = [part for part in sentences if not _internal(part, typed)]
        dropped += len(sentences) - len(clean)
        if clean or not sentences:
            kept.append(lead + " ".join(clean))
    text = re.sub(r"\n{3,}", "\n\n", "\n".join(kept)).strip()
    # A clause that lost what followed it does not end in a semicolon.
    return re.sub(r";$", ".", text), dropped


def _flows(
    db: Session, user: models.User, verb: str, allowed: Callable[[str], bool]
) -> str:
    """Ask which flow, with the ones this person can choose from."""
    pause = verb.lower() in {"pause", "disable"}
    word = "pause" if pause else "resume"
    if not allowed("view_flows") or not allowed("edit_flows"):
        return (
            f"Your role does not let you {word} flows. An account administrator "
            "can do it or give you access."
        )
    rows = agent_settings.flow_choices(
        db, user.account_id, enabled=pause, limit=_LISTED + 1
    )
    names = [
        " ".join(scan_text(flow.name).split())[:100]
        for flow in filter_viewable(db, user, VISIBLE_FLOW, rows)
    ]
    state = "running" if pause else "paused"
    if not names:
        return f"No flow is {state} right now, so there is nothing to {word}."
    more = "\n\nThere are more on the Flows page." if len(names) > _LISTED else ""
    listed = "\n".join(f"- {name}" for name in names[:_LISTED])
    return (
        f"Which flow do you want to {word}?\n\n{listed}{more}\n\nTell me its name. "
        "I then prepare the change, and nothing changes until you confirm it."
    )


def instead(
    db: Session, user: models.User, text: str, usage: dict[str, Any], guided: bool
) -> str:
    """Answer in the product's words when the model's answer had none left.

    It never says that something was or was not changed: only the server's
    own cards and receipts, drawn beside it, do.
    """
    if agent_openers.shown(usage) or _prepared(usage, guided):
        return PREPARED
    words = " ".join(text.split()).strip(" .!?")
    allowed = agent_setup.permission_check(db, user)
    if unnamed := _UNNAMED.fullmatch(words):
        return _flows(db, user, unnamed["verb"], allowed)
    ways = agent_setup.access(db, user)
    for key in capabilities.find_capabilities(text):
        item = capabilities.capabilities()[key]
        for name in (item.open, item.start):
            if name and ways.opens(name):
                label = registry()[name].label
                return (
                    "I do not have a good answer for that yet. You can do it "
                    f"yourself under {label}, or tell me what you want to get "
                    "done and I will take you through it."
                )
    return (
        "I do not have a good answer for that yet. Tell me what you want to get "
        "done, and I will show you what Preloop can do for it and where to start."
    )


class Checked(NamedTuple):
    """What the person reads of one answer snapshot."""

    text: str
    #: The server wrote it in place of the model.
    replaced: bool = False
    #: The model only wrote out a tool call, so the turn has no answer.
    unanswered: bool = False


def _prepared(usage: dict[str, Any], guided: bool) -> bool:
    """Whether the turn left a card or a change that stands beside the answer."""
    return guided or any(
        usage.get(key) for key in ("cards", "direct", "forms", "verdicts")
    )


def checked(
    db: Session, row: models.FlowConversation, *, turn: int, answer: str, finished: bool
) -> Checked:
    """Check one answer snapshot of the agent before it is stored.

    Args:
        db: The session that stores the answer. Nothing is written here.
        row: The conversation.
        turn: The turn the answer belongs to.
        answer: What the model wrote so far.
        finished: Whether this is the whole answer.

    Returns:
        What the person reads, whether the server wrote it instead, and
        whether the turn ended without any answer.
    """
    found = flow_conversation.messages(db, row.id, after=turn - 1, limit=1)
    if not answer.strip() or not found or found[0].turn != turn:
        return Checked(answer)
    message = found[0]
    # Before the filters below: they would take the call apart line by line.
    answer, called = agent_tool_text.without_calls(
        answer, message.text, finished=finished
    )
    if called and finished:
        answer = agent_tool_text.usable(answer)
        if not answer:
            usage = message.agent_usage or {}
            if not _prepared(usage, _guided(db, row, turn)):
                return Checked("", unanswered=True)
            return Checked(PREPARED, replaced=True)
    shown = grounded(answer)
    text, dropped = plain(shown, message.text)
    # What only claimed that a form is open leaves the card to say it.
    dropped += shown != answer
    if not dropped:
        return Checked(text)
    if not finished or sum(char.isalpha() for char in text) >= _ENOUGH:
        return Checked(text)
    user = crud_user.get(db, id=row.owner_user_id)
    if user is None:
        return Checked(text)
    guided = _guided(db, row, turn)
    usage = message.agent_usage or {}
    return Checked(instead(db, user, message.text, usage, guided), replaced=True)


def _guided(db: Session, row: models.FlowConversation, turn: int) -> bool:
    """Whether this turn stored steps for the person."""
    return any(step.turn == turn for step in agent_guide.conversation_steps(db, row.id))
