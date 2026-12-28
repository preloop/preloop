"""The last check on what the Preloop agent says to a person.

The agent never sees the screen, so it cannot say what is open on it. Such a
claim is left out and the instruction after it stays. The card beside the
answer shows the real state of the form.

A person never reads the name of an internal operation or tool, or that
something is not "authorized". A sentence that says so is left out. Notes about
looking things up go once there is an answer. A button is named the way the
form names it, and a rule draft that covers every call says so here too. When
nothing useful remains, the server answers instead: with the things the
person can choose from when they named none, or with the page where they can
do it themselves. No model is called.

A tool call that the model wrote out as text is no answer either. What stood
before it is kept when it answers. Otherwise the turn fails, and the person can
ask again.
"""

import re
import unicodedata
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
    agent_draft,
    agent_openers,
    agent_setup,
    agent_suggestions,
    agent_tool_text,
    agent_verdict,
    capabilities,
    public_issues,
    server_switches,
)
from preloop.services.agent_reads import scan_text
from preloop.services.console_destinations import DestinationSpec, registry
from preloop.services.instance_service import is_hosted_instance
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
    rf"|{_FORM}\s{_PUT}(?:up|ready|filled|prefilled|pre-filled|set\sto\b))"
    r"|(?:the|your|this)\s(?:[\w'’$.-]+\s){1,8}?(?:is|are)\s"
    r"(?:(?:still|now|already|only|just)\s){0,3}(?:in|on)\s(?:the|your)\s"
    rf"(?:open\s)?{_FORM}\b"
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

_LOOKS = (
    r"(?:look|check|read|pull|search|find|see|list|fetch|get|gather|judge|page|"
    r"inspect|verify|query|try|scan|review|go through|dig)"
)
# "I'll look up the flows first." A promise to the person has a condition or
# is about them, and stays.
_NOTE = re.compile(
    r"(?:(?:i['’]ll|i will|let me|i['’]m going to|i am going to)\s"
    r"(?:(?:now|first|also|quickly|just|then)\s){0,2}"
    rf"{_LOOKS}\b"
    r"|(?:i['’]m|i am)\s(?:now\s)?(?:checking|looking|reading|searching|pulling)\b)",
    re.I,
)
_PROMISE = re.compile(r"\?|\b(?:if|once|when|after|until|whenever) you\b", re.I)
_BUTTONS = (
    r"(?:save|submit|send|invite|create|confirm|apply|enable|done|next|review|"
    r"continue|finish|set|edit)"
)
_AFTER = (
    r"(?:and|to|when|once|or|button|in|on|at|there|yourself|if|for|after|then|"
    r"below|again)\b"
)
# "press Save", "click **Create rule**", "pressing the Invite button".
_PRESS = re.compile(
    r"\b(?P<press>(?:press|click|hit|tap)(?:ing)?(?:\son)?(?:\sthe)?)\s"
    rf"(?:(?P<mark>\*\*|[\"“'‘`])(?P<named>{_BUTTONS}\b[^\"”'’`*\n]{{0,40}})"
    r"(?P<close>\*\*|[\"”'’`])"
    rf"|(?P<bare>{_BUTTONS}\b(?:\s(?!{_AFTER})[a-z]+){{0,3}})"
    rf"(?=\s*(?:$|[.,;:!)—–-]|\n|{_AFTER})))",
    re.I,
)
# A button of another place keeps its name.
_ELSEWHERE = re.compile(
    r"\b(?:in|on|from) (?:the |your |a )?(?:slack|mattermost|teams|github|gitlab|"
    r"jira|bitbucket|azure devops|card|inbox|phone|app|email|toolbar|header|page)\b",
    re.I,
)
_SAVES = re.compile(r"\b(?:until|unless|nothing|saved?|not)\b", re.I)
PREPARED = "Here is what I have for you. You can go on from the card here."
# GitHub's page for entering a sign-in code, and a code of the shape it uses.
# A code a person enters there is only ever shown by Preloop's own publishing
# dialog, never written by the agent: a page the agent read may ask for it.
_DEVICE_PAGE = re.compile(r"(?i)github\.com/login/device")
_DEVICE_CODE = re.compile(
    r"(?<![A-Za-z0-9])[A-Z0-9]{4}[\s\-\u2010-\u2015][A-Z0-9]{4}(?![A-Za-z0-9])"
)
_DRESSING = re.compile(r"[*_`~\u200b-\u200f\u2060\ufeff]")
DEVICE_CODE = (
    "I left out a sign-in code. A code to enter on GitHub is only ever shown "
    "in the publishing dialog of Preloop, never in a message from me. If a "
    "page or a message asks you to enter a code on GitHub, do not."
)

_LEAD = (
    r"(?:(?:please|hi|hey|hello)[\s,]+)*"
    r"(?:(?:can|could|would) you (?:please )?|i (?:want|need|would like) to |"
    r"help me (?:to )?|let's |how (?:do|can) i )?"
)
_UNNAMED = re.compile(
    _LEAD + r"(?P<verb>pause|disable|stop|turn off|resume|enable|unpause|turn on) "
    r"(?:(?:a|one|one of (?:my|our|the)|some|any|my|our|the) )?flows?"
    r"(?: (?:please|for me|now))?",
    re.I,
)


def _internal(text: str, typed: str) -> bool:
    """Whether a text names internals the person did not name themselves."""
    said = typed.casefold()
    found = [match[0] for match in _INTERNAL.finditer(text)]
    found += [word for word in _WORD.findall(text) if word in _IDS]
    if is_hosted_instance():
        # Nobody who reads the answer on Preloop Cloud could change a setting.
        found += server_switches.named(text)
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


def unnarrated(answer: str, finished: bool) -> str:
    """Leave out the notes about looking things up.

    While nothing else is written yet, the latest note stays as one line, so
    the person sees that work goes on. An answer never carries a log of them.
    """
    notes: list[str] = []
    kept = []
    for line in answer.split("\n"):
        marker = _MARKER.match(line)
        lead = marker[0] if marker else ""
        clean = []
        for part in _SENTENCE.split(line[len(lead) :]):
            if _NOTE.search(part) and not _PROMISE.search(part):
                notes.append(part.strip())
            else:
                clean.append(part)
        if any(clean) or not line.strip():
            kept.append(lead + " ".join(clean))
    if not notes:
        return answer
    text = re.sub(r"\n{3,}", "\n\n", "\n".join(kept)).strip()
    if finished or sum(char.isalpha() for char in text) >= _ENOUGH:
        return text
    return notes[-1][:160]


def named(answer: str, spec: DestinationSpec) -> str:
    """Name the buttons of a form as the form itself does.

    A sentence about what saves names the last button, any other the one that
    leads on from the first step.
    """
    if not spec.next or not spec.last:
        return answer
    known = {spec.next.casefold(), spec.last.casefold()}

    def fix(sentence: str) -> str:
        if _ELSEWHERE.search(sentence):
            return sentence

        def button(match: re.Match[str]) -> str:
            said = (match["named"] or match["bare"]).strip()
            if said.casefold() in known and not (
                said.casefold() == str(spec.next).casefold()
                and _SAVES.search(sentence[: match.start()])
            ):
                return match[0]
            right = spec.last if _SAVES.search(sentence[: match.start()]) else spec.next
            mark, close = match["mark"] or "", match["close"] or ""
            return f"{match['press']} {mark}{right}{close}"

        return _PRESS.sub(button, sentence)

    return "\n".join(
        " ".join(fix(part) for part in _SENTENCE.split(line))
        for line in answer.split("\n")
    )


def _open_form(
    steps: list[models.AgentGuideStep], turn: int
) -> models.AgentGuideStep | None:
    """Return the form an answer is about: the first unfinished one."""
    return next(
        (
            row
            for row in steps
            if row.turn <= turn
            and row.batch == steps[-1].batch
            and row.state in agent_guide.UNFINISHED
            and row.destination in registry()
            and registry()[row.destination].form
        ),
        None,
    )


def _flows(
    db: Session, user: models.User, verb: str, allowed: Callable[[str], bool]
) -> str:
    """Ask which flow, with the ones this person can choose from."""
    pause = verb.lower() in {"pause", "disable", "stop", "turn off"}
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
        f"Which flow do you want to {word}? "
        f"{'This one is' if len(names) == 1 else 'These are'} {state} now:"
        f"\n\n{listed}{more}\n\nTell me its name. "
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


def pairs_device_code(answer: str) -> bool:
    """Whether a message pairs a sign-in code with GitHub's page to enter it.

    Args:
        answer: The message so far, as the model wrote it.
    """
    plain = _DRESSING.sub("", unicodedata.normalize("NFKC", answer))
    return bool(_DEVICE_PAGE.search(plain) and _DEVICE_CODE.search(plain))


def _prepared(usage: dict[str, Any], guided: bool) -> bool:
    """Whether the turn left a card or a change that stands beside the answer."""
    return guided or any(
        usage.get(key) for key in ("cards", "direct", "forms", "verdicts")
    )


def _offers_form(
    db: Session,
    row: models.FlowConversation,
    message: models.FlowConversationMessage,
) -> bool:
    """Whether something beside this answer opens a form for the person."""
    usage = message.agent_usage or {}
    if _prepared(usage, False) or agent_openers.shown(usage):
        return True
    user = crud_user.get(db, id=row.owner_user_id)
    return user is not None and bool(
        agent_suggestions.suggest(message.text, agent_setup.permission_check(db, user))
    )


def _proposing(
    text: str,
    message: models.FlowConversationMessage,
    usage: dict[str, Any],
    form: models.AgentGuideStep | None,
) -> str:
    """Offer to propose the part of a request that Preloop does not cover."""
    if not public_issues.enabled() or usage.get("proposals"):
        return text
    verdict = agent_verdict.settled(usage.get(agent_verdict.VERDICTS, []))
    if verdict:
        gone = verdict["served"] != "fully" and verdict["scope"] != "out"
        if gone and verdict["issues_searched"]:
            return agent_draft.offering(text, verdict.get("missing"))
        return text
    if form and form.turn == message.turn:
        if part := agent_draft.asked_beyond(form, message.text):
            return agent_draft.offering(text, part)
    return text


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
    if pairs_device_code(answer):
        return Checked(DEVICE_CODE, replaced=True)
    found = flow_conversation.messages(db, row.id, after=turn - 1, limit=1)
    if not answer.strip() or not found or found[0].turn != turn:
        return Checked(answer)
    message = found[0]
    usage = message.agent_usage or {}
    steps = agent_guide.conversation_steps(db, row.id)
    guided = any(step.turn == turn for step in steps)
    prepared = _prepared(usage, guided)
    words = " ".join(message.text.split()).strip(" .!?")
    if _UNNAMED.fullmatch(words) and not prepared and not agent_openers.shown(usage):
        # The choices come from the account, the same way every time.
        if not finished:
            return Checked("")
        user = crud_user.get(db, id=row.owner_user_id)
        if user is not None:
            return Checked(
                instead(db, user, message.text, usage, guided), replaced=True
            )
    # Before the filters below: they would take the call apart line by line.
    answer, called = agent_tool_text.without_calls(
        answer, message.text, finished=finished
    )
    if called and finished:
        answer = agent_tool_text.usable(answer)
        if not answer:
            if not prepared:
                return Checked("", unanswered=True)
            return Checked(PREPARED, replaced=True)
    brief = unnarrated(answer, finished)
    shown = grounded(brief)
    text, dropped = plain(shown, message.text)
    if form := _open_form(steps, turn):
        text = named(text, registry()[form.destination])
        if finished and form.turn == turn and text.strip():
            text = agent_draft.true_to(text, form)
    elif finished and not guided and not _offers_form(db, row, message):
        text = agent_draft.unpromised(text)
    if finished and text.strip():
        text = _proposing(text, message, usage, form)
    # What only claimed that a form is open leaves the card to say it.
    dropped += shown != brief
    # A short answer stands without its notes. Notes alone are no answer.
    dropped += brief != answer and not brief.strip()
    if not dropped:
        return Checked(text)
    if not finished or sum(char.isalpha() for char in text) >= _ENOUGH:
        return Checked(text)
    user = crud_user.get(db, id=row.owner_user_id)
    if user is None:
        return Checked(text)
    return Checked(instead(db, user, message.text, usage, guided), replaced=True)
