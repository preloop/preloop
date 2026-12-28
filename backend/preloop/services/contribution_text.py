"""Check the text a person is about to make public, before and after review.

Some text is never let through: secrets, addresses, links to anywhere but the
Preloop repository and its documentation, identifiers, mentions, raw HTML and
images. Names from the account are shown to the person, who keeps or removes
each one. Everything runs on this server and nothing is rewritten.
"""

import re
import unicodedata
from collections.abc import Iterable, Mapping
from dataclasses import dataclass

from preloop.services.agent_reads import scan_text

# Where a link in public text may lead.
_ALLOWED_LINK = re.compile(
    r"https://(?:github\.com/preloop/preloop|docs\.preloop\.ai)"
    r"(?:/[A-Za-z0-9/_.\-]*)?(?:#[A-Za-z0-9_\-]*)?"
)
_LINK = re.compile(r"(?i)\b[a-z][a-z0-9+.-]*://[^\s)>\]\"'`]*|\bwww\.[^\s)>\]\"'`]*")
_MARKDOWN_TARGET = re.compile(r"\]\(\s*<?([^)\s>]*)|^\s*\[[^\]]+\]:\s*<?(\S+)", re.M)
_OTHER_REPOSITORY = re.compile(r"\b(?!preloop/preloop#)[\w.-]+/[\w.-]+#\d+")
_HOST = re.compile(
    r"(?i)(?<![\w.-])(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)+[a-z][a-z0-9-]+(?![\w-])"
    r"(?::\d+)?"
)
_ADDRESS = re.compile(
    r"\b\d{1,3}(?:\.\d{1,3}){3}\b|(?i:\blocalhost\b)"
    r"|(?<![\w:])(?:[0-9a-fA-F]{1,4}:){3,7}[0-9a-fA-F]{1,4}(?![\w:])"
)
# A dotted name that is a file or a module of the public repository.
_FILE = re.compile(
    r"(?i)[\w-]+(?:\.(?:test|spec|config|d))?"
    r"\.(?:py|ts|tsx|js|mjs|css|md|yaml|yml|json|toml|sh|sql|txt|html|go|lock)"
)
_MODULE = re.compile(r"preloop(?:\.[A-Za-z_][A-Za-z0-9_]*)+")
_PATH = re.compile(r"(?i)(?:/Users/|/home/|/root/|\b[a-z]:\\)")
_IDENTIFIER = re.compile(
    r"\b[0-9a-fA-F]{8}(?:-?[0-9a-fA-F]{4}){3}-?[0-9a-fA-F]{12}\b|\b\d{9,}\b"
)
_HTML = re.compile(r"<[A-Za-z/!?]|&#?\w+;")
_IMAGE = re.compile(r"!\[")
_ALLOWED_HOSTS = frozenset({"github.com", "docs.preloop.ai", "preloop.ai"})
_CREDENTIAL = re.compile(
    r"(?i)(?<![A-Za-z0-9])(?:gh[pousr]_|github_pat_|glpat-|sk-)[\w-]{8,}"
    r"|\b(?:password|passwd|secret|token|api[ _-]?key)\s*[:=]\s*\S"
    r"|\bbearer\s+\S{8,}"
)
# The same in source code, which names secrets all the time without holding
# one: a known token shape anywhere, or a written-out value after the name.
_CODE_CREDENTIAL = re.compile(
    r"(?i)(?<![A-Za-z0-9])(?:gh[pousr]_|github_pat_|glpat-|sk-)[\w-]{8,}"
    r"|\bbearer\s+[A-Za-z0-9._~+/-]{20,}"
)
_CODE_ASSIGNED = re.compile(
    r"(?i)(?:password|passwd|passphrase|secret|token|api[_-]?key|access[_-]?key"
    r"|private[_-]?key|credential)[\w-]{0,40}[\"']?\s{0,8}[=:]\s{0,8}"
    r"(?:[\"'](?P<quoted>[^\"'\s]{8,200})[\"']"
    r"|(?P<bare>[A-Za-z0-9+/_=-]{16,200})(?![\w.(\[]))"
)
_PRIVATE_NETWORK = re.compile(
    r"(?<![\d.])(?:10(?:\.\d{1,3}){3}|192\.168(?:\.\d{1,3}){2}"
    r"|172\.(?:1[6-9]|2\d|3[01])(?:\.\d{1,3}){2}|169\.254(?:\.\d{1,3}){2}"
    r"|100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7])(?:\.\d{1,3}){2})(?![\d.])"
    r"|(?i:(?<![\w:])(?:f[cd][0-9a-f]{2}|fe[89ab][0-9a-f])(?::[0-9a-f]{0,4}){2,7})"
)
# A name that only resolves inside somebody's network, written as an address.
_INTERNAL_HOST = re.compile(
    r"(?i)(?:(?<=://)|(?<=@)|(?<=[\"'`]))(?:[a-z0-9-]+\.)+"
    r"(?:internal|local|lan|corp|intranet|localdomain|home\.arpa|svc)"
    r"(?=[:/\"'`\s]|$)"
)
_MAIL = re.compile(r"(?<![\w.+-])[\w.+-]+@((?:[A-Za-z0-9-]+\.)+[A-Za-z]{2,})")
# Domains reserved for examples and tests, which name nobody.
_EXAMPLE_MAIL = re.compile(
    r"(?i)(?:.+\.)?(?:example\.(?:com|org|net)|[a-z0-9-]+\.(?:example|test|invalid))"
)
# Names too common in Preloop's own text to be worth a question.
_COMMON = frozenset({"preloop", "preloop agent", "github", "default", "main", "test"})


@dataclass(frozen=True)
class Finding:
    """A passage and why it stands out, in the words of the review."""

    kind: str
    text: str


def _plain(text: str) -> str:
    """Bring look-alike letters to the plain ones before any pattern runs."""
    return unicodedata.normalize("NFKC", text)


def _allowed_link(link: str) -> bool:
    """Whether a link stays in the Preloop repository or its documentation."""
    # A browser resolves "/.." and leaves the repository the link starts with.
    return "/.." not in link and bool(_ALLOWED_LINK.fullmatch(link.rstrip(".,;:")))


def _open_anchor(match: re.Match[str]) -> str:
    """Set a heading's name apart from an allowed link, to scan it as text."""
    return match[0].replace("#", " ") if _allowed_link(match[0]) else match[0]


def _hosts(text: str) -> Iterable[str]:
    """Find host names that are not files, modules or Preloop's own."""
    for match in _HOST.finditer(_LINK.sub(" ", text)):
        found = match[0]
        if (
            found.lower() in _ALLOWED_HOSTS
            or _FILE.fullmatch(found)
            or _MODULE.fullmatch(found)
        ):
            continue
        yield found


def blocked(text: str) -> list[Finding]:
    """Name every passage that may never be public.

    Args:
        text: The title or the description, exactly as it would be sent.

    Returns:
        The findings, empty when nothing is blocked.
    """
    plain = _plain(text)
    found: list[Finding] = []

    def note(kind: str, passage: str) -> None:
        item = Finding(kind, passage.strip()[:80])
        if item not in found:
            found.append(item)

    # The scan hides whatever follows "#" in a link, a documentation heading too.
    scanned = _LINK.sub(_open_anchor, plain)
    if scan_text(scanned) != scanned or _CREDENTIAL.search(plain):
        # The passage itself is not repeated anywhere.
        note("A key, token or password", "")
    for match in _LINK.finditer(plain):
        if not _allowed_link(match[0]):
            note("A link outside the Preloop repository and docs", match[0])
    for match in _MARKDOWN_TARGET.finditer(plain):
        target = match[1] or match[2] or ""
        if not _allowed_link(target):
            note("A link outside the Preloop repository and docs", target)
    for match in _OTHER_REPOSITORY.finditer(plain):
        note("A link outside the Preloop repository and docs", match[0])
    for passage in _hosts(plain):
        note("A host name", passage)
    for match in _ADDRESS.finditer(plain):
        note("A network address", match[0])
    for match in _PATH.finditer(plain):
        note("A path on a private machine", match[0])
    for match in _IDENTIFIER.finditer(plain):
        note("An identifier", match[0])
    if "@" in plain:
        for word in plain.split():
            if "@" in word:
                note("A mention or an email address", word)
    for match in _HTML.finditer(plain):
        note("HTML", plain[match.start() : match.start() + 20])
    if _IMAGE.search(plain):
        note("An image", "![")
    if any(
        unicodedata.category(char).startswith("C") and char not in "\n\t"
        for char in text
    ):
        note("A hidden character", "")
    return found


def leaks(text: str) -> bool:
    """Whether lines a change adds to a file carry a secret or a private place.

    The scan of public text runs here too, in the form it has for code:
    naming a secret is not enough, a value has to be written out after the
    name, and a link with parameters, a commit id or a labelled checksum is
    not a secret. A private network address, a host name that only resolves
    inside a network and an email address outside the example domains count
    as well.

    Args:
        text: The path and the added lines, look-alike letters made plain.
    """
    if scan_text(text, code=True) != text or _CODE_CREDENTIAL.search(text):
        return True
    for match in _CODE_ASSIGNED.finditer(text):
        value = match["quoted"] or match["bare"]
        if re.search(r"[0-9]", value) and re.search(r"[A-Za-z]", value):
            return True
    return bool(
        _PRIVATE_NETWORK.search(text)
        or _INTERNAL_HOST.search(text)
        or any(
            not _EXAMPLE_MAIL.fullmatch(m[1])
            # ``git@host`` is how a repository is addressed, not a person.
            and not m[0].startswith("git@")
            for m in _MAIL.finditer(text)
        )
    )


def flagged(text: str, names: Mapping[str, str]) -> list[Finding]:
    """Name every word that also names something in the person's account.

    Args:
        text: The title and the description.
        names: What each name is, by the name. Built and used locally.

    Returns:
        One finding per name, in order of the name.
    """
    plain = _plain(text)
    lowered = plain.lower()
    found: dict[str, Finding] = {}
    for name, kind in names.items():
        wanted = _plain(name).strip()
        if len(wanted) < 3 or wanted.lower() in _COMMON:
            continue
        # A plain search first keeps a long list of names fast.
        if wanted.isascii() and wanted.lower() not in lowered:
            continue
        if re.search(rf"(?<!\w){re.escape(wanted)}(?!\w)", plain, re.I):
            found.setdefault(wanted.lower(), Finding(kind, wanted))
    return [found[key] for key in sorted(found)]
