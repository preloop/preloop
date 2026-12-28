"""What this release of Preloop does, and a local search over it.

Three sources ship with the release: the capability list, the documentation
and the reviewed operations. Searching them never leaves the server, so an
answer always describes the version that is running.
"""

import json
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from functools import cache
from importlib.resources import files
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field

Source = Literal["capabilities", "documentation", "operations"]
SOURCES: tuple[Source, ...] = ("capabilities", "documentation", "operations")
# The hits of one source in one lookup.
TOP = 6
_WORD = re.compile(r"[a-z0-9]+")
_STOP = frozenset(
    "a an and any are as at be by can could do does for from get have how i if in "
    "into is it me my need of on or our please preloop should so some that the "
    "their them then there they this to up us use want we what when where which "
    "who will "
    "with would you your".split()
)


class Needs(BaseModel):
    """What a plan, an edition or a plugin has to turn on first."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    feature: str


class Feature(BaseModel):
    """Something a person can use, as the agent and the card name it."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    id: str = Field(pattern=r"^[a-z][a-z0-9-]*$")
    title: str = Field(max_length=80)
    summary: str = Field(max_length=200)
    # What it does and does not do, where the summary leaves two readings.
    exactly: str | None = Field(default=None, max_length=300)
    words: tuple[str, ...] = ()
    needs: Needs | None = None
    # The operator's switch that turns it on, by its id in ``server_switches``.
    switch: str | None = None
    setup: str | None = None
    start: str | None = None
    # The shipped preset the start form opens with, by its id.
    preset: str | None = None
    open: str | None = None
    docs: tuple[str, ...] = ()


class Capability(Feature):
    """One thing the product does, in plain words."""

    since: str = Field(pattern=r"^\d+\.\d+\.\d+$")
    actions: tuple[str, ...] = ()
    destinations: tuple[str, ...] = ()
    areas: tuple[str, ...] = ()
    # What people ask for by itself, though it lives inside this capability.
    parts: tuple[Feature, ...] = ()


class Boundary(BaseModel):
    """Something Preloop deliberately does not do."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    id: str = Field(pattern=r"^[a-z][a-z0-9-]*$")
    title: str = Field(max_length=80)
    summary: str = Field(max_length=200)
    words: tuple[str, ...]
    # Also returned when a search finds no capability at all.
    otherwise: bool = False
    nearest: tuple[str, ...] = Field(min_length=1)


class Internal(BaseModel):
    """Items without a capability, each with the reason."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    actions: dict[str, str] = Field(default_factory=dict)
    destinations: dict[str, str] = Field(default_factory=dict)
    docs: dict[str, str] = Field(default_factory=dict)
    areas: dict[str, str] = Field(default_factory=dict)


class Catalogue(BaseModel):
    """The capability list as a whole."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    version: Literal[1]
    purpose: str
    capabilities: tuple[Capability, ...]
    not_for: tuple[Boundary, ...]
    internal: Internal


@dataclass(frozen=True)
class Page:
    """One documentation page with the start of its text."""

    id: str
    title: str
    section: str
    headings: tuple[str, ...]
    text: str


@cache
def catalogue() -> Catalogue:
    """Load the capability list shipped with this release, once."""
    source = files("preloop.catalog").joinpath("capabilities.yaml")
    return Catalogue.model_validate(yaml.safe_load(source.read_text()))


@cache
def capabilities() -> Mapping[str, Feature]:
    """Index the capabilities and their parts by id, each part after its whole.

    A part opens where its capability does and needs the same plan, unless it
    says otherwise.
    """
    found: dict[str, Feature] = {}
    for item in catalogue().capabilities:
        found[item.id] = item
        for part in item.parts:
            found[part.id] = part.model_copy(
                update={
                    "needs": part.needs or item.needs,
                    "open": part.open or item.open,
                }
            )
    return found


@cache
def settled() -> tuple[str, ...]:
    """List what the product does exactly, once for each capability."""
    return tuple(
        f"{item.title}: {item.exactly}"
        for item in catalogue().capabilities
        if item.exactly
    )


@cache
def boundaries() -> Mapping[str, Boundary]:
    """Index the deliberate limits by id."""
    return {item.id: item for item in catalogue().not_for}


@cache
def pages() -> Mapping[str, Page]:
    """Load the documentation index shipped with this release, once."""
    source = files("preloop.catalog").joinpath("docs_index.json")
    return {
        row["id"]: Page(
            row["id"],
            row["title"],
            row["section"],
            tuple(row["headings"]),
            row["text"],
        )
        for row in json.loads(source.read_text())
    }


def area(path: str) -> str:
    """Name the API area of a route: its first segment after the version."""
    parts = path.removeprefix("/api/v1/").strip("/").split("/")
    return parts[0]


def _tokens(text: str) -> list[str]:
    """Split into comparable words: lower case, no filler, plain plurals."""
    found = []
    for word in _WORD.findall(text.lower()):
        if word in _STOP:
            continue
        if len(word) > 4 and word.endswith("ies"):
            word = word[:-3] + "y"
        elif len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
            word = word[:-1]
        if word not in found:
            found.append(word)
    return found


def _score(query: list[str], fields: Iterable[tuple[int, str]]) -> int:
    """Weigh how many query words a record has, and where. Zero is no match.

    A word counts once, for its best field. At least half of the words must
    match, so a long question does not match every page through one word.
    """
    weighed = [(weight, set(_tokens(text))) for weight, text in fields]
    best = [
        max((weight for weight, words in weighed if word in words), default=0)
        for word in query
    ]
    if sum(1 for value in best if value) * 2 < len(query):
        return 0
    return sum(best)


def _top(scored: Iterable[tuple[int, str]]) -> list[str]:
    """Keep the best ids, in a stable order."""
    ranked = sorted((-score, key) for score, key in scored if score)
    return [key for _, key in ranked[:TOP]]


def find_capabilities(query: str) -> list[str]:
    """Rank capabilities and their parts by name, search words and summary."""
    words = _tokens(query)
    if not words:
        return []
    return _top(
        (
            _score(
                words,
                [
                    (4, item.title),
                    (4, " ".join(item.words)),
                    (2, item.summary),
                    (1, item.id.replace("-", " ")),
                ],
            ),
            item.id,
        )
        for item in capabilities().values()
    )


def suggested(text: str) -> list[str]:
    """Name up to three features a whole message is most likely about.

    A sentence has many words no feature has, so it needs three in common, or
    to be found by the ordinary search as well. Best first.
    """
    words = _tokens(text)
    known = find_capabilities(text)
    scored = []
    for item in capabilities().values():
        named = set(_tokens(" ".join([item.title, *item.words])))
        told = set(_tokens(item.summary)) - named
        shared = [2 if word in named else 1 for word in words if word in named | told]
        if len(shared) >= 3 or item.id in known[:2]:
            scored.append((-sum(shared), item.id))
    return [key for _, key in sorted(scored)][:3]


# What a sentence that sets a limit is written with.
_LIMIT = re.compile(r"\b(?:no|not|never|cannot|only|without)\b", re.I)


def _excluded(item: Feature, words: set[str]) -> bool:
    """Whether the feature's own text says that it does not do this."""
    for sentence in (item.exactly or "").split(". "):
        shared = len(words & set(_tokens(sentence)))
        if shared >= 2 and shared * 2 >= len(words) and _LIMIT.search(sentence):
            return True
    return False


def certain(text: str) -> list[str]:
    """Name the features that a few words describe almost completely.

    Used where a mistake would be read as a fact. At least two words and three
    quarters of them must be in the name, the search words or the summary, and
    the feature must not exclude the same thing itself. Best first.
    """
    words = set(_tokens(text))
    if len(words) < 2:
        return []
    found = []
    for item in capabilities().values():
        known = set(_tokens(" ".join([item.title, *item.words, item.summary])))
        shared = len(words & known)
        if shared >= 2 and shared * 4 >= len(words) * 3 and not _excluded(item, words):
            found.append((-shared, item.id))
    return [key for _, key in sorted(found)]


def shares(key: str, text: str) -> bool:
    """Whether a feature's name, search words or summary has a word of a text."""
    item = capabilities()[key]
    known = _tokens(" ".join([item.title, *item.words, item.summary]))
    return bool(set(known) & set(_tokens(text)))


def documented_parts(keys: Iterable[str]) -> list[str]:
    """Name the parts whose own documentation is among these pages."""
    wanted = set(keys)
    return [
        part.id
        for item in catalogue().capabilities
        for part in item.parts
        if wanted.intersection(part.docs)
    ]


def named_pages(text: str) -> list[str]:
    """List the pages whose title or headings hold every word of a request."""
    words = set(_tokens(text))
    if len(words) < 2:
        return []
    return [
        page.id
        for page in pages().values()
        if any(words <= set(_tokens(name)) for name in (page.title, *page.headings))
    ][:TOP]


def named_operations(text: str, titles: Mapping[str, str]) -> list[str]:
    """List the operations whose title holds every word of a request."""
    words = set(_tokens(text))
    if len(words) < 2:
        return []
    return [key for key, title in titles.items() if words <= set(_tokens(title))][:TOP]


def related(text: str, names: Iterable[tuple[str, str]]) -> list[str]:
    """Keep the findings whose name holds at least half of a request's words.

    Wider than ``named_pages``: a finding like this may be what was asked for,
    so somebody has to look. A single shared word says nothing.

    Args:
        text: The words of the request.
        names: Ids with their title, and headings if there are any, best first.

    Returns:
        At most three ids, in the given order.
    """
    words = set(_tokens(text))
    return [
        key
        for key, name in names
        if (shared := len(words & set(_tokens(name)))) >= 2 and shared * 2 >= len(words)
    ][:3]


@cache
def _titled() -> tuple[tuple[str, tuple[tuple[int, str], ...]], ...]:
    """Prepare the weighed fields of every documentation page."""
    return tuple(
        (page.id, ((5, page.title), (3, " ".join(page.headings)), (1, page.text)))
        for page in pages().values()
    )


def find_pages(query: str) -> list[str]:
    """Rank documentation pages by title, headings and text."""
    words = _tokens(query)
    if not words:
        return []
    return _top((_score(words, fields), key) for key, fields in _titled())


def find_operations(query: str, titles: Mapping[str, str]) -> list[str]:
    """Rank operations this person can reach by their reviewed titles."""
    words = _tokens(query)
    if not words:
        return []
    return _top((_score(words, [(2, title)]), key) for key, title in titles.items())


def find_boundaries(query: str, *, nothing: bool = False) -> list[str]:
    """Name the deliberate limits a request runs into, by whole phrases.

    Args:
        query: The words of the request.
        nothing: Whether no capability matched them. When no phrase matches
            either, the limits that describe any such request are named.
    """
    text = " " + " ".join(_WORD.findall(query.lower())) + " "
    found = [
        item.id
        for item in catalogue().not_for
        if any(
            f" {' '.join(_WORD.findall(phrase.lower()))} " in text
            for phrase in item.words
        )
    ]
    if found or not nothing:
        return found
    return [item.id for item in catalogue().not_for if item.otherwise]


@cache
def by_area() -> Mapping[str, str]:
    """Map every API area to the capability it belongs to."""
    return {name: item.id for item in catalogue().capabilities for name in item.areas}


def find_titles(
    queries: Iterable[str], issues: Iterable[Mapping[str, object]]
) -> list[dict[str, object]]:
    """Match searches against public issue titles, best first, at most three.

    At least two words must match, so one common word is not a match.
    """
    wanted = [words for query in queries if (words := _tokens(query))]
    scored = []
    for issue in issues:
        title = set(_tokens(str(issue["title"])))
        best = max(
            (
                len(shared)
                for words in wanted
                if len(shared := title & set(words)) >= 2
                and len(shared) * 2 >= len(words)
            ),
            default=0,
        )
        if best:
            scored.append((-best, issue["number"], issue["title"]))
    return [{"number": number, "title": title} for _, number, title in sorted(scored)][
        :3
    ]
