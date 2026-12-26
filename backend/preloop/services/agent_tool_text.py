"""Tell a tool call that a model wrote out as text from an answer.

A model that has no tools in its request, or whose call is not parsed, writes
the call into its reply in the markers it was trained with. A person must never
read that as an answer. A person who asks about XML or tool calls must still
get theirs, so an example in code, or one inside a longer text, is left alone.
"""

import re

from preloop.tools.builtin_defs import BRIDGE_SCHEMAS

# DeepSeek writes a full-width bar. Some gateways fold it to the ASCII one.
_BAR = r"[\uff5c|]{1,2}"
# Control tokens of the models themselves. No prose contains them by chance.
_TOKENS = re.compile(
    rf"<\s?{_BAR}\s?DSML\s?{_BAR}"
    rf"|<\s?{_BAR}\s?tool[\u2581_ ]calls?[\u2581_ ](?:section[\u2581_ ])?begin\s?{_BAR}>"
    r"|<\|python_tag\|>"
    r"|<\|tool_calls?_(?:section_)?begin\|>"
    r"|<\|channel\|>\s?commentary to="
    r"|\[TOOL_CALLS\]\s?(?:\[|\w)"
    r"|<minimax:tool_call>",
)
# Ordinary tags that models use for a call. Only a whole block at the start of
# a line, naming a tool, counts.
_TAGS = re.compile(
    r"^[ \t]{0,8}(?:"
    r"<(?:antml:)?function_calls>\s{0,20}<(?:antml:)?invoke\s{1,4}name=[\"'](?P<a>[\w.-]{1,80})"
    r"|<(?:antml:)?invoke\s{1,4}name=[\"'](?P<b>[\w.-]{1,80})"
    r"|<tool_call>\s{0,20}\{\s{0,20}\"name\"\s{0,4}:\s{0,4}\"(?P<c>[\w.-]{1,80})"
    r"|<tool_call>\s{0,20}<function=(?P<d>[\w.-]{1,80})"
    r"|<tool_call>\s{0,20}(?P<e>[\w.-]{1,80})\s{0,20}<arg_key>"
    r"|<function=(?P<f>[\w.-]{1,80})>?)",
    re.M,
)
_CLOSING = re.compile(
    r"</(?:antml:)?(?:function_calls|invoke|tool_call|function)>\s*\Z", re.I
)
# An opening marker that is still being written at the end of a snapshot.
_BEGUN = re.compile(rf"\s*<\s?{_BAR}[^>\n]{{0,40}}\Z")
_CODE = re.compile(
    r"^[ \t]{0,3}(`{3,}|~{3,})[^\n]*\n.*?(?:^[ \t]{0,3}\1|\Z)", re.M | re.S
)
_INLINE = re.compile(r"(`{1,2})(?!`)[^`\n]{1,400}\1(?!`)")
# The person asks about the notation itself.
_ASKED = re.compile(
    r"\b(?:xml|dsml|markup|tags?|syntax|tool[ _-]?calls?|function[ _-]?call(?:s|ing)?|"
    r"python_tag|invoke)\b",
    re.I,
)
# "I'll look up the rules." promises an answer and is none.
_PROMISE = re.compile(
    r"(?:(?:okay|ok|sure|great|good|now|first|next|then|and|so|alright)\b[\s,.!:-]{1,3})*"
    r"(?:i['\u2019]?ll|i will|i(?:['\u2019]m| am) (?:going to|about to|now)|i(?:['\u2019]m| am) \w+ing\b|"
    r"let me|let['\u2019]s|i(?: also)? need to|i should|"
    r"(?:look|check|search|fetch|read|find|gather|load|open)ing\b|one moment|give me a moment)",
    re.I,
)
_SENTENCE = re.compile(r"(?<=[.!?:\u2026])\s+|\n+")
# Such a word only leads to an answer. Before a call, that answer never came.
_FILLERS = frozenset(
    ("okay", "ok", "sure", "great", "good", "alright", "right")
    + ("of course", "certainly", "absolutely")
)


def _indented(text: str) -> list[tuple[int, int]]:
    """Find the lines Markdown shows as code: indented after an empty line."""
    spans, position, open_block = [], 0, False
    previous_empty = False
    for line in text.splitlines(keepends=True):
        empty = not line.strip()
        open_block = line.startswith(("    ", "\t")) and (open_block or previous_empty)
        if open_block and not empty:
            spans.append((position, position + len(line)))
        # An empty line inside a block does not end it.
        previous_empty = empty
        position += len(line)
    return spans


def _leads_in(part: str) -> bool:
    """Whether this only announces an answer: "Sure.", "Here are the rules:"."""
    return part.endswith(":") or part.rstrip(" .!\u2026").lower() in _FILLERS


def _code_spans(text: str, asked: bool) -> list[tuple[int, int]]:
    """Find what the answer shows as code.

    Indented lines count only for a person who asked about the notation. In any
    other answer they are more likely a call that the model indented.
    """
    spans = [match.span() for match in _CODE.finditer(text)]
    if asked:
        spans += _indented(text)
    return spans + [
        match.span()
        for match in _INLINE.finditer(text)
        if not any(start <= match.start() < end for start, end in spans)
    ]


def _start(text: str, typed: str) -> int | None:
    """Find where a written-out call begins, or None when there is none."""
    asked = bool(_ASKED.search(typed))
    code = _code_spans(text, asked)

    def shown(position: int) -> bool:
        return any(start <= position < end for start, end in code)

    found = []
    for match in _TOKENS.finditer(text):
        if shown(match.start()):
            continue
        # A person who asks about the notation may be answered with it, but
        # never with a call of the agent's own tools.
        if not asked or _own(text[match.start() :]):
            found.append(match.start())
            break
    for match in _TAGS.finditer(text):
        if shown(match.start()):
            continue
        tail = text[match.start() :]
        name = next(filter(None, match.groups()), "")
        if _own(name) or (not asked and _CLOSING.search(tail)):
            found.append(match.start())
            break
    return min(found, default=None)


def _own(text: str) -> bool:
    """Whether this names one of the agent's own tools."""
    return any(name in text for name in BRIDGE_SCHEMAS)


def without_calls(answer: str, typed: str, *, finished: bool) -> tuple[str, bool]:
    """Leave out a tool call that was written as text, and all that follows it.

    Args:
        answer: What the model wrote.
        typed: The person's message.
        finished: Whether this is the whole answer. An unfinished one also
            loses a marker that is still being written.

    Returns:
        The text before the call, and whether there was a call.
    """
    start = _start(answer, typed)
    if start is None:
        if not finished and not _ASKED.search(typed):
            return _BEGUN.sub("", answer), False
        return answer, False
    return answer[:start].rstrip(), True


def usable(text: str) -> str:
    """Keep an answer that stands without the call that followed it.

    Args:
        text: What the model wrote before the call.

    Returns:
        The text without the promises and lead-ins at its end. A short answer
        stays; nothing is left when the model only promised one.
    """
    parts = [part.strip() for part in _SENTENCE.split(text) if part.strip()]
    for part in reversed(parts):
        if not (_PROMISE.match(part) or _leads_in(part)):
            break
        text = text[: text.rindex(part)].rstrip()
    return text if any(char.isalnum() for char in text) else ""
