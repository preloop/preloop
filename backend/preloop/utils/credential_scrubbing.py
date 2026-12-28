"""Remove credentials from an error report by what a value looks like.

Removing values by key name misses a credential that a framework, a cache or a
``repr`` keeps under another name. This pass looks at every string of a report:

* the shapes Preloop issues: signed tokens (JWT) and the random strings of
  ``secrets.token_urlsafe`` or of 40 letters and digits, with or without a
  prefix such as ``flow_`` or ``agt_``;
* the shapes Preloop accepts from others (``secret_scrubbing``);
* whatever stands in a credential header, in any of the forms a framework
  keeps headers in;
* and any value found in one of those places, wherever else it appears.

The walk is bounded in depth, items and characters. What lies past a bound is
withheld, never passed on unread.
"""

from __future__ import annotations

import re
from string import ascii_letters
from typing import Any

from sentry_sdk.utils import AnnotatedValue

from preloop.utils.secret_scrubbing import scrub_secrets

FILTERED = "[Filtered]"
WITHHELD = "[Withheld: report too large to check]"

MAX_DEPTH = 32
MAX_ITEMS = 100_000
MAX_CHARACTERS = 4_000_000
_MAX_KNOWN = 64

# Names in any case, with "-" or "_" between their words.
_CREDENTIAL_HEADER = (
    r"(?:proxy[-_])?authorization|(?:set[-_])?cookie|private[-_]token"
    r"|(?:x[-_](?:[a-z0-9]+[-_]){0,4})?api[-_]?key"
    r"|x[-_](?:[a-z0-9]+[-_]){0,4}(?:token|secret|key|auth|execution|review)"
)
_HEADER_NAME = re.compile(_CREDENTIAL_HEADER, re.IGNORECASE)
_CREDENTIAL_NAME = re.compile(
    r"(?:.{0,64}[-_])?(?:token|secret|api[-_]?key|password|passwd|bearer"
    r"|credentials?|ticket|jwt)",
    re.IGNORECASE,
)
# 'authorization': 'Bearer x', (b'cookie', b'a=b'), credentials='x'
_QUOTED_PAIR = re.compile(
    r"(?<![A-Za-z0-9_-])(?P<head>(?P<name>" + _CREDENTIAL_HEADER + r"|credentials"
    r"|(?:access[-_]|refresh[-_])?token)\\{0,3}['\"]?\s{0,4}[:=,]\s{0,4}b?)"
    r"(?P<quote>\\{0,3}['\"])(?P<value>(?:(?!(?P=quote))(?:\\.|.))+)",
    re.IGNORECASE | re.DOTALL,
)
# Authorization: Bearer x, one header on a line
_PLAIN_HEADER = re.compile(
    r"(?<![A-Za-z0-9_-])(?P<head>(?:" + _CREDENTIAL_HEADER + r"):[ \t]{0,4})"
    r"(?P<value>[^\s'\"][^\r\n'\"\\]*)",
    re.IGNORECASE,
)
_SCHEME = re.compile(
    r"\b(?P<head>(?:Bearer|Basic)\s{1,4})(?P<value>[^\s'\",;<>{}()\\]{6,})",
    re.IGNORECASE,
)
_QUERY = re.compile(
    r"(?P<head>(?:^|[?&'\"])(?:[a-z_]{0,32}_)?(?:token|ticket|secret|api_?key)=)"
    r"(?P<value>[^\s&'\"<>\\]+)",
    re.IGNORECASE,
)
_JWT = re.compile(r"eyJ[A-Za-z0-9_-]{5,}(?:\.[A-Za-z0-9_-]*){0,4}")
_RUN = re.compile(r"[A-Za-z0-9_-]{32,}")
# What a value the SDK cut at its length limit may end in and still be kept.
_PLAIN_REST = re.compile(r"[0-9a-f-]+|[a-z_-]+|[A-Z_-]+")
_CUT = re.compile(r"\.\.\.['\"]?\Z")
_RUN_CHARACTERS = "-_0123456789" + ascii_letters
_IDENTIFIER = re.compile(
    r"[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}|[0-9a-f]{16,}"
    r"|[0-9A-F]{16,}"
)
_ISSUED_PREFIX = re.compile(
    r"(?<![A-Za-z0-9])(?:agt|ci|cod|deploy|enro|flow|otel|preloop|whsec)_"
    r"[A-Za-z0-9_-]{16,}"
)
# Identifiers that model providers give an answer. They open nothing.
_PUBLIC_ID = re.compile(
    r"(?:call|chatcmpl|gen|msg|req|resp|toolu)[-_][A-Za-z0-9]{1,48}"
)
_WORDS = re.compile(r"[a-z]*(?:[A-Z][a-z]+)*")
_FOREIGN = re.compile(r"github_pat_|gh[pousr]_|gl[a-z]{2,5}-|AIza|sk-|://|[?&]key=")
_COOKIES = re.compile(r"(?:set[-_])?cookies?", re.IGNORECASE)
_LITERAL = re.compile(r"b?(['\"])(.*)\1", re.DOTALL)
# Lines of source code are not runtime values, so names mean nothing there.
_SOURCE_FIELDS = frozenset({"pre_context", "context_line", "post_context"})
_WINDOW = 32
_WINDOW_CHANGES = 10
# Scrubbed last, so that a large one costs its own rest and nothing else.
_LARGE_FIELDS = ("request", "breadcrumbs", "extra", "spans")


def _kind(character: str) -> int:
    """Name the class of an ASCII letter or digit."""
    if character.isdigit():
        return 0
    return 1 if character.isupper() else 2


def _is_random(run: str) -> bool:
    """Tell a random string from words, identifiers and hashes.

    Random letters and digits change between upper case, lower case and digit
    at almost two of three steps; names made of words change twice a word.
    """
    if _PUBLIC_ID.fullmatch(run) or _WORDS.fullmatch(re.sub(r"[-_]", "", run)):
        return False
    for part in _IDENTIFIER.split(run):
        kinds = [_kind(c) for c in part if c not in "-_"]
        size = min(_WINDOW, len(kinds))
        if size < 20:
            continue
        needed = -(-_WINDOW_CHANGES * size // _WINDOW)
        changes = [int(a != b) for a, b in zip(kinds, kinds[1:], strict=False)]
        counts = [kinds[:size].count(kind) for kind in range(3)]
        moved = sum(changes[: size - 1])
        for start in range(len(kinds) - size + 1):
            if start:
                counts[kinds[start - 1]] -= 1
                counts[kinds[start + size - 1]] += 1
                moved += changes[start + size - 2] - changes[start - 1]
            if moved >= needed and min(counts[1:]) >= 3:
                return True
    return False


def _is_opaque(value: str) -> bool:
    """Tell a credential from an ordinary word after ``Bearer`` or a name."""
    return len(value) >= 6 and (
        any(c.isdigit() for c in value) or any(c.isupper() for c in value[1:])
    )


def _literal(value: str) -> str:
    """Return what a quoted ``repr`` of text or bytes holds."""
    match = _LITERAL.fullmatch(value)
    return match.group(2) if match else value


class _Pass:
    """One walk over one report, and the credential values it came across."""

    def __init__(self) -> None:
        self.items = 0
        self.characters = 0
        self.known: set[str] = set()
        self.ordered: list[str] = []

    # -- finding values under a known name ---------------------------------

    def learn(self, value: str) -> None:
        """Remember the credentials in a header or parameter value."""
        for part in re.split(r"[\s;,]+", _literal(value)[:8192]):
            candidates = [part]
            if "=" in part.rstrip("="):
                candidates.append(part.split("=", 1)[1])
            for text in candidates:
                text = text.strip("'\"")
                if (
                    len(text) >= 12
                    and any(c.isdigit() for c in text)
                    and len(self.known) < _MAX_KNOWN
                    and not text.startswith(("[", "<", "{"))
                ):
                    self.known.add(text)

    def collect(self, node: Any, depth: int = 0) -> None:
        """Gather credential values from the names that announce them."""
        self.items += 1
        if depth > MAX_DEPTH or self.items > MAX_ITEMS:
            return
        if isinstance(node, AnnotatedValue):
            self.collect(node.value, depth + 1)
        elif isinstance(node, dict):
            for key, value in node.items():
                if isinstance(value, str):
                    name = _literal(key) if isinstance(key, str) else ""
                    if _names_credential(name, value):
                        self.learn(value)
                else:
                    self.collect(value, depth + 1)
        elif isinstance(node, (list, tuple)):
            pair = _header_pair(node)
            if pair is not None:
                self.learn(pair)
                return
            for value in node:
                if not isinstance(value, str):
                    self.collect(value, depth + 1)

    # -- removing them -----------------------------------------------------

    def text(self, value: str, *, source: bool = False) -> str:
        """Return ``value`` without the credentials it holds."""
        if len(value) < 6:
            return value
        self.characters += len(value)
        if self.characters > MAX_CHARACTERS:
            return WITHHELD
        for known in self.ordered:
            if known in value:
                value = value.replace(known, FILTERED)
        if "eyJ" in value:
            value = _JWT.sub(FILTERED, value)
        value = _ISSUED_PREFIX.sub(_issued_sub, value)
        value = _RUN.sub(_random_sub, value)
        value = _without_cut_rest(value)
        if source:
            return value
        value = _QUOTED_PAIR.sub(_pair_sub, value)
        value = _PLAIN_HEADER.sub(r"\g<head>" + FILTERED, value)
        value = _SCHEME.sub(_opaque_sub, value)
        if "=" in value:
            value = _QUERY.sub(r"\g<head>" + FILTERED, value)
        return (scrub_secrets(value) or "") if _FOREIGN.search(value) else value

    def scrub(self, node: Any, depth: int = 0, *, source: bool = False) -> Any:
        """Return a copy of ``node`` without credentials."""
        self.items += 1
        if self.items > MAX_ITEMS:
            return WITHHELD
        if isinstance(node, str):
            return self.text(node, source=source)
        if isinstance(node, AnnotatedValue):
            return AnnotatedValue(
                self.scrub(node.value, depth + 1, source=source), node.metadata
            )
        if not isinstance(node, (dict, list, tuple)):
            return node
        if depth > MAX_DEPTH:
            return WITHHELD
        if isinstance(node, dict):
            return self._mapping(node, depth)
        if _header_pair(node) is not None:
            return [node[0], FILTERED]
        result = []
        for value in node:
            result.append(self.scrub(value, depth + 1, source=source))
            if self.items > MAX_ITEMS:
                break
        return result

    def _mapping(self, node: dict[Any, Any], depth: int) -> dict[Any, Any]:
        """Scrub the keys and the values of one mapping."""
        result: dict[Any, Any] = {}
        for key, value in node.items():
            name = key
            if isinstance(key, str):
                name = self.text(key)
                if name in result:
                    name = f"{name} {len(result)}"
            bare = _literal(key) if isinstance(key, str) else ""
            if isinstance(value, str) and _names_credential(bare, value):
                result[name] = FILTERED
            elif isinstance(value, dict) and _COOKIES.fullmatch(bare):
                result[name] = dict.fromkeys(value, FILTERED)
            else:
                result[name] = self.scrub(
                    value, depth + 1, source=key in _SOURCE_FIELDS
                )
            if self.items > MAX_ITEMS:
                break
        return result

    def run(self, event: dict[str, Any]) -> dict[str, Any]:
        """Collect first, then remove, with a fresh allowance for each."""
        self.collect(event)
        self.items = 0
        # The longest first, so no value leaves its rest behind.
        self.ordered = sorted(self.known, key=len, reverse=True)
        for key in sorted(event, key=lambda name: name in _LARGE_FIELDS):
            event[key] = self.scrub(event[key], 1)
        return event


def _header_pair(node: list[Any] | tuple[Any, ...]) -> str | None:
    """Return the value of a ``(name, value)`` pair of a credential header."""
    if len(node) != 2:
        return None
    name, value = (
        part.decode("latin-1") if isinstance(part, bytes) else part for part in node
    )
    if not isinstance(name, str) or not isinstance(value, str) or len(name) > 80:
        return None
    return value if _HEADER_NAME.fullmatch(_literal(name)) else None


def _names_credential(name: str, value: str) -> bool:
    """Tell whether ``name`` says that the text under it is a credential."""
    if len(name) > 80:
        return False
    return bool(
        _HEADER_NAME.fullmatch(name)
        or (_CREDENTIAL_NAME.fullmatch(name) and _is_secret_text(value))
    )


def _is_secret_text(value: str) -> bool:
    """Tell a credential from the ``repr`` of an object, a number or nothing."""
    text = _literal(value)
    return len(text) >= 12 and not re.search(r"\s", text) and _is_opaque(text)


def _random_sub(match: re.Match[str]) -> str:
    return FILTERED if _is_random(match.group(0)) else match.group(0)


def _issued_sub(match: re.Match[str]) -> str:
    # Checked here: a lookahead would read the rest of the text at each prefix.
    run = match.group(0)
    return FILTERED if any(c.isupper() for c in run) else run


def _opaque_sub(match: re.Match[str]) -> str:
    if _is_opaque(match.group("value")) and match.group("value") != FILTERED:
        return match.group("head") + FILTERED
    return match.group(0)


def _without_cut_rest(value: str) -> str:
    """Remove the start of a credential from the end of a cut text.

    Too little of it may be left to tell it from other text, so anything but
    plain words and hashes goes.
    """
    cut = _CUT.search(value, max(0, len(value) - 4))
    if cut is None:
        return value
    before = value[: cut.start()].rstrip(_RUN_CHARACTERS)
    rest = value[len(before) : cut.start()]
    if len(rest) < 12 or _PLAIN_REST.fullmatch(rest):
        return value
    return before + FILTERED + cut.group(0)


def _pair_sub(match: re.Match[str]) -> str:
    name = match.group("name")
    if not _HEADER_NAME.fullmatch(name) and not _is_secret_text(match.group("value")):
        return match.group(0)
    return match.group("head") + match.group("quote") + FILTERED


def scrub_credentials(event: dict[str, Any]) -> dict[str, Any]:
    """Remove every credential from an error report or a trace.

    Args:
        event: The report. Its top level is updated in place; everything
            below is copied, because a report can refer to live objects of
            the application.

    Returns:
        The same event.
    """
    return _Pass().run(event)
