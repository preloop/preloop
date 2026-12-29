"""Decoded views of percent-encoded text for the detectors.

``anna.test%40example.com`` in a URL is an email address, but no detector
matches it as written. :func:`decoded_view` returns the text a reader of the
URL would see together with a map back to the original positions, so a match
found in the decoded text can be replaced in the original without touching
its neighbours. :func:`form_view` does the same for ``+`` as a space in the
values of a query string.

Only the parts of a text that hold an escape are decoded, with some context
on either side for detectors that look for a keyword. Text without escapes
costs one substring check. Everything here is linear in the text length.
"""

from __future__ import annotations

import re
from bisect import bisect_right
from typing import Callable, List, Optional, Sequence, Tuple

#: Times an encoded text is decoded: a URL inside a URL inside a URL.
MAX_DECODE_DEPTH = 3

#: Original characters kept on either side of an encoded token. More than the
#: distance any built-in detector looks from a value to its keyword.
_CONTEXT = 64
#: Between windows that are apart in the original. The control characters end
#: every built-in pattern and exceed the date-of-birth keyword distance.
_GAP = "\n" + "\x00" * 48 + "\n"

_ESCAPE_RE = re.compile(r"%[0-9A-Fa-f]{2}")
#: Runs of escapes whose characters all take the same number of bytes.
_ESCAPE_RUN_RE = re.compile(
    r"(?P<b1>(?:%[0-7][0-9A-Fa-f])+)"
    r"|(?P<b2>(?:%[CcDd][0-9A-Fa-f]%[89ABab][0-9A-Fa-f])+)"
    r"|(?P<b3>(?:%[Ee][0-9A-Fa-f](?:%[89ABab][0-9A-Fa-f]){2})+)"
    r"|(?P<b4>(?:%[Ff][0-7](?:%[89ABab][0-9A-Fa-f]){3})+)"
    r"|(?P<b0>%[0-9A-Fa-f]{2})"
)
_RUN_WIDTH = {"b0": 3, "b1": 3, "b2": 6, "b3": 9, "b4": 12}
#: Characters that end a URL in running text, HTML or JSON.
_DELIMITER_RE = re.compile(r"[\s\"'<>`]")
_FORM_VALUE_RE = re.compile(r"=([^\s\"'<>`&=]+)")
_FORM_KEY_RE = re.compile(r"[?&][^\s\"'<>`&=?]{1,64}\Z")

Span = Tuple[int, int]


class TextView:
    """Rewritten text and where each of its characters came from."""

    def __init__(self, cores: Sequence[Span]) -> None:
        self.text = ""
        self._cores = cores
        self._core_starts = [start for start, _end in cores]
        self._parts: List[str] = []
        self._length = 0
        # One entry per piece: its first position in this view, its first
        # position in the original, original characters per view character.
        self._starts: List[int] = []
        self._origins: List[int] = []
        self._widths: List[int] = []
        self._gaps: List[int] = []
        #: Original positions where a window cuts the text.
        self.cuts: set[int] = set()

    def add(self, text: str, origin: int, width: int = 1) -> None:
        """Append characters that each stand for ``width`` original ones."""
        if not text:
            return
        self._starts.append(self._length)
        self._origins.append(origin)
        self._widths.append(width)
        self._parts.append(text)
        self._length += len(text)

    def add_gap(self, origin: int) -> None:
        """Append the separator between two windows."""
        self._gaps.append(self._length)
        self.add(_GAP, origin, 0)

    def finish(self) -> "TextView":
        """Join the appended pieces into :attr:`text`."""
        self.text = "".join(self._parts)
        self._parts = []
        return self

    def to_original(self, start: int, end: int) -> Optional[Span]:
        """Map a span back, or ``None`` when it crosses unrelated windows.

        An escape is never split: a span that covers its decoded character
        covers all of it.
        """
        if self._gaps:
            index = bisect_right(self._gaps, end - 1) - 1
            if index >= 0 and self._gaps[index] + len(_GAP) > start:
                return None
        first = bisect_right(self._starts, start) - 1
        last = bisect_right(self._starts, end - 1) - 1
        return (
            self._origins[first] + (start - self._starts[first]) * self._widths[first],
            self._origins[last] + (end - self._starts[last]) * self._widths[last],
        )

    def is_whole(self, start: int, end: int) -> bool:
        """False for a value in the context that a window may have cut short.

        The scan of the complete text sees such a value in full.
        """
        if start not in self.cuts and end not in self.cuts:
            return True
        index = bisect_right(self._core_starts, end - 1) - 1
        return index >= 0 and self._cores[index][1] > start


def _build(
    text: str, cores: Sequence[Span], write: Callable[[TextView, str, int, int], None]
) -> TextView:
    """Assemble windows around ``cores``, rewriting each core with ``write``."""
    view = TextView(cores)
    cursor = 0
    for index, (start, end) in enumerate(cores):
        begin = max(cursor, start - _CONTEXT)
        if begin > cursor:
            view.cuts.update((cursor, begin))
            if index:
                view.add_gap(cursor)
        view.add(text[begin:start], begin)
        write(view, text, start, end)
        limit = cores[index + 1][0] if index + 1 < len(cores) else len(text)
        cursor = min(limit, end + _CONTEXT)
        view.add(text[end:cursor], end)
    if cursor < len(text):
        view.cuts.add(cursor)
    return view.finish()


def _write_decoded(view: TextView, text: str, start: int, end: int) -> None:
    """Append ``text[start:end]`` with its escapes decoded."""
    cursor = start
    for run in _ESCAPE_RUN_RE.finditer(text, start, end):
        view.add(text[cursor : run.start()], cursor)
        width = _RUN_WIDTH[str(run.lastgroup)]
        size = (run.end() - run.start()) // width
        decoded = bytes.fromhex(run.group().replace("%", "")).decode("utf-8", "replace")
        if len(decoded) != size:
            # Not UTF-8 (overlong or a surrogate): keep one mark per group.
            decoded = "\ufffd" * size
        view.add(decoded, run.start(), width)
        cursor = run.end()
    view.add(text[cursor:end], cursor)


def _write_spaces(view: TextView, text: str, start: int, end: int) -> None:
    """Append ``text[start:end]`` with every plus sign read as a space."""
    view.add(text[start:end].replace("+", " "), start)


def decoded_view(text: str) -> Optional[TextView]:
    """Decode one layer of percent-encoding.

    Args:
        text: Any text.

    Returns:
        The view, or ``None`` when the text holds no escape.
    """
    cores: List[Span] = []
    position = 0
    while True:
        found = text.find("%", position)
        escape = _ESCAPE_RE.search(text, found) if found >= 0 else None
        if escape is None:
            break
        # Tokens do not overlap, so these backward searches never read the
        # same characters twice.
        before = _DELIMITER_RE.search(text[position : escape.start()][::-1])
        start = escape.start() - before.start() if before else position
        after = _DELIMITER_RE.search(text, escape.end())
        end = after.start() if after else len(text)
        cores.append((start, end))
        position = end
    return _build(text, cores, _write_decoded) if cores else None


def form_view(text: str) -> Optional[TextView]:
    """Read ``+`` as a space in the values of a query string or form body.

    A value counts when another pair stands next to it (``?a=1+2``,
    ``a=1+2&b=3``), so sums in ordinary text and code are left alone.

    Args:
        text: Any text.

    Returns:
        The view, or ``None`` when no such value holds a plus sign.
    """
    if "+" not in text or "=" not in text:
        return None
    cores = [
        found.span(1)
        for found in _FORM_VALUE_RE.finditer(text)
        if "+" in found.group(1)
        and (
            text.startswith("&", found.end())
            or _FORM_KEY_RE.search(text[max(0, found.start() - 65) : found.start()])
        )
    ]
    return _build(text, cores, _write_spaces) if cores else None


def escape_across(text: str, position: int) -> Optional[str]:
    """The character of the escape that ``position`` splits, if any.

    Args:
        text: The text as written.
        position: A boundary between two characters.

    Returns:
        The escaped character, or ``None`` when no escape is split.
    """
    for start in (position - 1, position - 2):
        if start >= 0 and _ESCAPE_RE.match(text, start):
            return chr(int(text[start + 1 : start + 3], 16))
    return None


def has_escape(text: str, start: int, end: int) -> bool:
    """True when ``text[start:end]`` holds a complete escape."""
    return _ESCAPE_RE.search(text, start, end) is not None


def widen_to_escapes(text: str, start: int, end: int) -> Span:
    """Extend a span so that it does not split an escape at either end."""
    for candidate in (start - 1, start - 2):
        if candidate >= 0 and _ESCAPE_RE.match(text, candidate):
            start = candidate
            break
    for candidate in (end - 1, end - 2):
        if candidate >= 0 and _ESCAPE_RE.match(text, candidate):
            end = candidate + 3
            break
    return start, end
