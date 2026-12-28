"""What a draft of the Preloop agent holds, and what it leaves to the person.

Everything here is read from the stored draft and the console's own list, never
from what the agent says about them. The card, the tool result the agent gets
and the last check of its answer share these words, so they cannot disagree.
"""

import re
from collections.abc import Iterable, Mapping
from typing import Any

from sqlalchemy.orm import Session

from preloop.models import models
from preloop.services.agent_choices import RULE, Choice
from preloop.services.agent_guard import EMAIL_KIND, MONEY_KIND
from preloop.services.console_destinations import (
    Condition,
    DestinationField,
    condition,
    registry,
)

# What a rule draft without a condition says about itself, on the form.
NO_CONDITION = "a condition"
# The most tools a request is matched to.
MOST_TOOLS = 6
_WORD = re.compile(r"[a-z0-9]+")
_SENTENCE = re.compile(r"(?<=[.!?;])\s+")

# A request to decide about calls before they run.
_HOLDS = re.compile(
    r"\b(?:approv\w*|permission|ask(?:s|ed)? me|check with me|hold|holds|block\w*|"
    r"refuse\w*|den(?:y|ies)|rules?|require\w*|without asking|confirm\w*|"
    r"prevent\w*|stop\w* (?:it|them|my|agents?|the))\b",
    re.I,
)
# How tools name what people say, by the start of the word. First the words a
# tool's name has, then those of its arguments.
_SAME: Mapping[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
    "clos": (("close", "update", "transition"), ("state", "status")),
    "reopen": (("reopen", "update", "transition"), ("state", "status")),
    "resolv": (("resolve", "update", "transition"), ("state", "status")),
    "assign": (("assign", "update"), ("assignee", "assignees")),
    "label": (("label", "update"), ("label", "labels")),
    "delet": (("delete", "remove", "destroy"), ()),
    "remov": (("delete", "remove", "destroy"), ()),
    "deploy": (("deploy", "release", "rollout"), ("environment",)),
    "pay": (("pay", "payment", "transfer", "charge"), ("amount",)),
    "refund": (("refund",), ("amount",)),
    "email": (("email", "mail", "send"), ()),
    "shell": (("bash", "shell", "exec", "terminal"), ()),
    "terminal": (("bash", "shell", "exec", "terminal"), ()),
    "bash": (("bash", "shell", "exec"), ()),
    "script": (("bash", "shell", "exec", "script"), ()),
}
_FILLER = frozenset(
    "a an and any are as ask at be before can case do each every for from get give "
    "have i in is it its me my never no not of on one only or our please rule "
    "rules run running so some start that the them then these they this to tool "
    "tools under want we when where which will with without you your agent agents "
    "approval approve approved call calls coding command commands show save keep "
    "just here require hold".split()
)

_SUBJECT = r"(?:as drafted|(?:the|this|your) (?:draft|rule)(?: rule)?|it)\b"
_EVERY = re.compile(r"\b(?:every|all|any)\s(?:\w+\s){0,2}calls?\b", re.I)
_ALL = re.compile(rf"(?:^|[—–:,(]\s?){_SUBJECT}[^.!?;\n]*?{_EVERY.pattern}", re.I)
_SOME = re.compile(rf"(?:^|[—–:,(]\s?){_SUBJECT}[^.!?;\n]*?\bonly\b", re.I)
# What may stand around the tool's name when only the tool is meant.
_TOOL_ONLY = re.compile(
    r"\b(?:to|for|on|in|the|this|that|your|tool|calls?|appl(?:y|ies)|covers?|holds?|"
    r"names?|affects?|concerns?|about|and|not|other|another|tools?|any)\b|\W+",
    re.I,
)
_LAST = r"(?:the\s)?(?:one|only|single|last)\s(?:\w+\s)?(?:thing|part|step|choice|field|decision)"
_ALONE = re.compile(
    rf"\b{_LAST}\b[^.!?;\n]{{0,40}}\b(?:left|remain\w*|missing|open|for you|you)\b"
    r"|\bonly\b[^.!?;\n]{1,60}\b(?:is|are|remains?)\b\s?(?:left|missing|open)?\s?(?:for you)?$"
    r"|\ball\s(?:that(?:['’]s| is)|you)\b[^.!?;\n]{0,30}\b(?:left|remains?|need)\b",
    re.I,
)
# The same claim as an aside of a sentence that says more.
_ASIDE = re.compile(
    rf"\s?(?:[—–(]|\s-\s|,)\s?{_LAST}\b[^.!?;,—–()\n]{{0,40}}(?:[—–)]|\s-\s|,|(?=[.!?;]|$))",
    re.I,
)
_TO_DO = re.compile(
    r"\b(?:choos\w+|pick\w*|select\w*|enter\w*|typ(?:e|ing)|set(?:ting)?|add\w*|"
    r"nam(?:e|ing)|fill\w*|giv(?:e|ing)|decid\w+|need\w*|left|missing|still|tak\w+)\b",
    re.I,
)
_NOT_IN = re.compile(
    r"^(?P<lead>\W*not in (?:the|this) draft\W+)(?P<rest>.+)$", re.I | re.M
)
_ELSEWHERE = re.compile(
    r"\b(?:another|other|different|also|anything else|besides)\b", re.I
)


def _words(text: str) -> list[str]:
    """Split a text or an identifier like ``updateIssue`` into plain words."""
    parted = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", text).lower()
    found = []
    for word in _WORD.findall(parted):
        if len(word) > 3 and word.endswith("s") and not word.endswith(("ss", "us")):
            word = word[:-1]
        found.append(word)
    return found


def _same(word: str) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """What tools call this word, in their names and in their arguments."""
    return next(
        (names for start, names in _SAME.items() if word.startswith(start)), ((), ())
    )


def about_calls(text: str) -> bool:
    """Whether a message asks to hold, allow or refuse what agents do."""
    return _HOLDS.search(text) is not None


def _score(words: Iterable[str], row: Mapping[str, Any]) -> int:
    """Weigh how well a tool's name and arguments fit a request."""
    name = set(_words(str(row["name"])))
    arguments = {part for key in row["fields"] for part in _words(key)}
    total = 0
    for word in words:
        names, fields = _same(word)
        if word in name:
            total += 3
        elif name & set(names):
            total += 3 if arguments & set(fields) or not fields else 2
        elif word in arguments:
            total += 1
    return total


def rule_tools(db: Session, user: models.User, text: str) -> list[Choice]:
    """Find the tools of the rule editor that a request may be about.

    Args:
        db: Session to read with.
        user: The person. Only tools they may set rules for are searched.
        text: Their words.

    Returns:
        The best matches with their arguments. The ``id`` is what a draft
        names: the tool's name, or its full id where two sources share it.
    """
    from preloop.api.endpoints.console_rules import inventory

    words = list(dict.fromkeys(w for w in _words(text) if w not in _FILLER))
    rows = [row for row in inventory(db, user) if not row["unavailable"]]
    scored = [(_score(words, row), row) for row in rows]
    best = max((score for score, _ in scored), default=0)
    if best < 3:
        return []
    shared = [row["name"] for row in rows]
    ranked = sorted(
        ((score, row) for score, row in scored if score * 3 >= best * 2),
        key=lambda item: (-item[0], item[1]["name"], item[1]["id"]),
    )
    return [
        Choice(
            row["name"] if shared.count(row["name"]) == 1 else row["id"],
            row["name"],
            arguments=row["fields"],
        )
        for _, row in ranked[:MOST_TOOLS]
    ]


def listed(tools: Iterable[Choice]) -> str:
    """Write tools with their arguments, as the agent has to name them."""
    return "; ".join(
        f"{tool.id} ({', '.join(sorted(tool.arguments or {})[:12]) or 'no arguments'})"
        for tool in tools
    )


def narrows(text: str, arguments: Mapping[str, str]) -> list[str]:
    """Name the arguments that hold what the request limits the calls to.

    "Closing" is a value of a status, so a rule on the whole tool is wider than
    the request. A request for every call has no limit.
    """
    if _EVERY.search(text):
        return []
    wanted = {field for word in _words(text) for field in _same(word)[1]}
    return sorted(key for key in arguments if wanted & set(_words(key)))


def typed_kind(field: DestinationField) -> str:
    """The kind of value a typed-only field takes, as the card says it."""
    return MONEY_KIND if field.type == "amount" else EMAIL_KIND


def empty(row: models.AgentGuideStep) -> list[str]:
    """Name the fields the form needs and the draft does not fill."""
    fields = registry()[row.destination].fields
    return [
        field.left
        for name, field in fields.items()
        if field.left and name not in row.fields
    ]


def left(row: models.AgentGuideStep) -> list[str]:
    """Name everything the person still enters or decides on the form.

    Args:
        row: The stored step.

    Returns:
        The empty fields the form needs, what the agent never fills and the
        kinds of values it had to leave out, each once.
    """
    spec = registry()[row.destination]
    named = {
        typed_kind(field)
        for name, field in spec.fields.items()
        if field.left and field.typed and name not in row.fields
    }
    kinds = [kind for kind in row.withheld if kind not in named]
    never = re.split(r",\s|\sand\s", spec.never) if spec.never else []
    return [*empty(row), *never, *kinds]


def joined(parts: list[str]) -> str:
    """Write a list in a sentence."""
    if len(parts) < 2:
        return "".join(parts)
    return f"{', '.join(parts[:-1])} and {parts[-1]}"


def _stem(word: str) -> str:
    """Keep the start of a word, so "closes", "closing" and "closed" are one."""
    return word[: max(4, len(word) - 3)]


def _restates(sentence: str, tool: str, held: Condition) -> bool:
    """Whether a sentence only repeats what the condition already covers."""
    if _ELSEWHERE.search(sentence):
        return False
    said = _words(sentence)
    value = [_stem(word) for word in _words(held.value)]
    names = set(_words(held.argument)) & set(said)
    has = bool(value) and all(any(w.startswith(v) for w in said) for v in value)
    subject = (
        names
        or set(_words(tool)) <= set(said)
        or any(word.startswith(("only", "limit", "restrict")) for word in said)
    )
    return has and bool(subject)


def uncovered(text: str, fields: Mapping[str, Any]) -> str:
    """Keep what a rule draft really leaves out, of what the agent says it does.

    Args:
        text: The agent's words for it.
        fields: The values the draft holds.

    Returns:
        The text without what the draft's condition covers. It may be empty.
    """
    spec = registry()[RULE].fields["condition"]
    held = condition(spec, str(fields.get("condition") or ""))
    if held is None:
        return text
    if text.strip(" .").casefold() in {NO_CONDITION, "the condition", "condition"}:
        return ""
    kept = [
        part
        for part in _SENTENCE.split(text)
        if not _restates(part, str(fields.get("tool") or ""), held)
    ]
    return " ".join(kept)


# Other words an answer may name a part with, beside the last one of its own.
_CALLED: Mapping[str, tuple[str, ...]] = {
    "when it applies": ("condition",),
    "the limit": ("limit", "amount"),
    "the email address": ("address", "email"),
    "the repositories": ("repo",),
}


def _mentions(sentences: list[str], part: str) -> bool:
    """Whether the answer tells the person to enter this part."""
    names = _CALLED.get(part) or (_words(part)[-1],)
    return any(
        _TO_DO.search(sentence)
        and any(word.startswith(names) for word in _words(sentence))
        for sentence in sentences
    )


def _each(answer: str, keep: Any) -> str:
    """Rewrite an answer sentence by sentence. An emptied line goes."""
    lines = []
    for line in answer.split("\n"):
        parts = _SENTENCE.split(line)
        kept = [text for part in parts if (text := keep(part))]
        if kept or not line.strip():
            lines.append(" ".join(kept))
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def _names_tool(sentence: str, tool: object) -> bool:
    """Whether "only" in a sentence limits a rule to its tool, not its calls."""
    said = re.split(r"\bonly\b", sentence, maxsplit=1, flags=re.I)[-1]
    name = str(tool or "")
    if not name or name.casefold() not in said.casefold():
        return False
    rest = re.sub(re.escape(name), " ", said, flags=re.I)
    return not _TOOL_ONLY.sub("", rest)


def true_to(answer: str, row: models.AgentGuideStep) -> str:
    """Make what an answer says about a draft agree with the draft as built.

    Args:
        answer: The finished answer.
        row: The form this answer is about.

    Returns:
        The answer without claims the draft contradicts, and with what is
        still empty and what the rule covers where it did not say so.
    """
    rule = row.destination == RULE
    fields, missing = row.fields, empty(row)
    held, tool = "condition" in fields, "tool" in fields
    wrong = (_ALL if held or not tool else _SOME) if rule else None
    everything = left(row)
    alone = False

    def keep(sentence: str) -> str:
        """Drop one sentence that is not true of the draft."""
        nonlocal alone
        if wrong and wrong.search(sentence):
            # "Every call, not only some" is true of a rule without a condition.
            if wrong is _ALL or not (
                _EVERY.search(sentence) or _names_tool(sentence, fields.get("tool"))
            ):
                return ""
        if missing and len(everything) > 1:
            aside = _ASIDE.sub(lambda m: _seam(m[0]), sentence)
            if aside == sentence and _ALONE.search(sentence.rstrip(" .!?;")):
                alone = True
                return ""
            sentence = aside
        return sentence

    answer = _each(answer, keep)
    if rule and held:
        answer = _NOT_IN.sub(
            lambda m: (
                m["lead"] + rest if (rest := uncovered(m["rest"], fields)) else ""
            ),
            answer,
        )
        answer = re.sub(r"\n{3,}", "\n\n", answer).strip()
    said = []
    if rule and tool and not held and not _EVERY.search(answer):
        said.append("As drafted, this rule covers every call to the tool.")
    if tool and not held:
        # Said just now or before: the person knows when it applies.
        missing = [part for part in missing if part != "when it applies"]
    outside = fields.get("not_covered")
    if (
        rule
        and isinstance(outside, str)
        and outside != NO_CONDITION
        and outside.casefold() not in answer.casefold()
    ):
        said.append(f"Not in the draft: {outside.rstrip('.')}.")
    if missing or alone:
        sentences = [
            part for line in answer.split("\n") for part in _SENTENCE.split(line)
        ]
        if alone or not all(_mentions(sentences, part) for part in missing):
            said.append(f"Left for you: {joined(everything)}.")
    return "\n\n".join(filter(None, [answer, " ".join(said)]))


def _seam(aside: str) -> str:
    """What joins a sentence where an aside was taken out."""
    return ", " if aside.rstrip()[-1:] in {"—", "–", ")", "-", ","} else ""


# "Here is the form for a new budget", with no form anywhere.
_PROMISED = re.compile(
    r"\b(?:here(?:['’]s| is)|below is|i(?:['’]ve| have)? (?:prepared|drafted|set up))\b"
    r"[^.!?;\n]{0,80}\b(?:form|editor|draft|card)\b"
    r"|\b(?:in|on|from|use|with|open) the (?:form|editor|card|button)\b"
    r"[^.!?;\n]{0,30}\b(?:below|beside|here|above|next to)\b",
    re.I,
)
_OPENS = "I have not opened a form for this yet. Say “open the form” and I will."


def unpromised(answer: str) -> str:
    """Take back a form that does not exist, and offer to open it instead.

    Args:
        answer: A finished answer of a turn that left no form and no card.

    Returns:
        The same answer, or one that says how to get to the form.
    """
    kept = _each(answer, lambda part: "" if _PROMISED.search(part) else part)
    if kept == _each(answer, lambda part: part):
        return answer
    return f"{kept}\n\n{_OPENS}".strip()


# The answer already offers to propose the missing part. It has to be an offer:
# "The draft holds update_issue when the issue is closed" is none.
_OFFERED = re.compile(
    r"\b(?:I can|I could|I will|I['’]ll|let me|(?:want|like) me to|shall I|should I)\s"
    r"(?:\w+\s){0,2}?"
    r"(?:propose|(?:draft|open|write|file|create|suggest|prepare)\s"
    r"(?:one\b|(?:[\w-]+\s){0,5}?(?:public issue|proposal|feature request|suggestion)\b"
    r"|an?\s(?:[\w-]+\s){0,3}?issue\b))"
    r"|\bpropos\w+\b[^.!?\n]*\?",
    re.I,
)
# Left out of a draft, but a choice of the same form and no missing feature.
_ON_FORM = re.compile(
    r"\b(?:only|when|if|unless|except)\b|"
    r"\b(?:approver|condition|argument|repositor|branch|amount|limit|person|people|"
    r"team|role|agent|caller|tool)\w*\b",
    re.I,
)


def asked_beyond(row: models.AgentGuideStep, typed: str) -> str | None:
    """The part of a rule request that no form of Preloop covers, if any.

    Only what the person asked for in their own words, and only when nothing
    in this release does it or rules it out on purpose.
    """
    from preloop.services import capabilities

    outside = row.fields.get("not_covered")
    if row.destination != RULE or not isinstance(outside, str):
        return None
    words = set(_words(outside)) - _FILLER
    if (
        outside == NO_CONDITION
        or not words
        or len(words & set(_words(typed))) * 3 < len(words) * 2
        or _ON_FORM.search(outside)
        or capabilities.find_boundaries(outside)
        or capabilities.certain(outside)
    ):
        return None
    return outside.rstrip(".")


def offering(answer: str, part: str | None) -> str:
    """Add the question whether to propose a missing part, when it is absent.

    It stays a question in the conversation. The person answers it there.

    Args:
        answer: The finished answer.
        part: The person's words for the part, when they are known.
    """
    if _OFFERED.search(answer):
        return answer
    what = f"“{part}”" if part else "this"
    return (
        f"{answer}\n\nPreloop does not cover {what} yet. Do you want me to draft a "
        "public issue that proposes it?"
    )
