"""Parse provider model ids into comparable releases of one model family.

Only the id schemes listed here are regular enough to compare. Every other id
does not parse, and callers treat it as an exact name. The Go copy is
``cli/internal/cmd/model_release.go``; both read the vectors in
``backend/tests/fixtures/model_release_vectors.json``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional

# ``provider_name`` values that share one id scheme and one catalog.
PROVIDER_GROUPS = {
    "anthropic": "anthropic",
    "openai": "openai",
    "openai-codex": "openai",
    "google": "google",
    "gemini": "google",
}

# A preview can differ in price, limits and data terms from the release.
# Clients choose the id, so this only finds the marker and never backtracks
# over the text around it.
_PRERELEASE_RE = re.compile(
    r"-(?:preview|experimental|exp|beta|alpha|rc)(?=[-.0-9]|\Z)"
)

# ``latest`` moves upstream, so an id that carries it has no fixed version.
_WORD = r"(?!latest\b)[a-z]+"

# Snapshot dates, ``[1m]`` and Google's ``-NNN`` name a build of a release.
_GRAMMARS: dict[str, tuple[re.Pattern[str], ...]] = {
    "anthropic": (
        re.compile(
            rf"claude-(?P<word>{_WORD})-(?P<version>[0-9]{{1,6}}(?:-[0-9]{{1,6}})*)"
            r"(?:-[0-9]{8})?(?:\[1m\])?"
        ),
    ),
    "openai": (
        re.compile(
            r"(?P<stem>gpt)-(?P<version>[0-9]{1,6}(?:\.[0-9]{1,6})?)"
            rf"(?:-(?P<word>{_WORD}))?(?:-[0-9]{{4}}-[0-9]{{2}}-[0-9]{{2}})?"
        ),
        re.compile(
            r"(?P<stem>o)(?P<version>[0-9]{1,6})"
            rf"(?:-(?P<word>{_WORD}))?(?:-[0-9]{{4}}-[0-9]{{2}}-[0-9]{{2}})?"
        ),
    ),
    "google": (
        re.compile(
            r"(?P<stem>gemini)-(?P<version>[0-9]{1,6}(?:\.[0-9]{1,6})?)"
            rf"-(?P<word>{_WORD}(?:-lite)?)(?:-[0-9]{{3}})?"
        ),
    ),
}


@dataclass(frozen=True)
class ModelRelease:
    """One release of a model family.

    Attributes:
        group: Provider group, a value of ``PROVIDER_GROUPS``.
        family: Family within the group, such as ``opus`` or ``gpt-sol``.
        version: Numeric version with trailing zeros removed.
        prerelease: Whether the id names a preview.
    """

    group: str
    family: str
    version: tuple[int, ...]
    prerelease: bool = False

    def same_family(self, other: ModelRelease) -> bool:
        """Whether both releases belong to one family of one provider."""
        return (self.group, self.family) == (other.group, other.family)

    @property
    def family_label(self) -> str:
        """The family as people write it, for example ``GPT Sol``."""
        if self.family == "o" or self.family.startswith("o-"):
            return " ".join(["o-series", *self.family.split("-")[1:]])
        words = self.family.split("-")
        return " ".join("GPT" if w == "gpt" else w.capitalize() for w in words)


def _parse(group: str, identifier: str) -> Optional[ModelRelease]:
    prerelease = False
    marker = _PRERELEASE_RE.search(identifier)
    if marker is not None:
        identifier, prerelease = identifier[: marker.start()], True
    for pattern in _GRAMMARS[group]:
        found = pattern.fullmatch(identifier)
        if found is None:
            continue
        parts = [int(part) for part in re.split(r"[-.]", found.group("version"))]
        while parts and parts[-1] == 0:
            parts.pop()
        names = found.groupdict()
        family = "-".join(n for n in (names.get("stem"), names.get("word")) if n)
        return ModelRelease(group, family, tuple(parts), prerelease)
    return None


def parse_release(
    provider_name: Optional[str], model_identifier: Optional[str]
) -> Optional[ModelRelease]:
    """Parse the identifier of a model row.

    Args:
        provider_name: The row's provider. It decides which grammar applies.
        model_identifier: The provider's id, optionally with its own prefix.

    Returns:
        The release, or ``None`` when the id is only an exact name.
    """
    group = PROVIDER_GROUPS.get((provider_name or "").strip().lower())
    if group is None:
        return None
    prefix, separator, tail = (model_identifier or "").strip().partition("/")
    if separator and PROVIDER_GROUPS.get(prefix) != group:
        return None
    return _parse(group, tail if separator else prefix)


def parse_release_entry(entry: str) -> Optional[ModelRelease]:
    """Parse an allowlist entry, whose provider prefix is optional.

    Args:
        entry: A stored ``allowed_models`` or ``denied_models`` value.

    Returns:
        The release, or ``None`` for an entry that only matches exactly.
    """
    prefix, separator, _tail = entry.strip().partition("/")
    if separator:
        return parse_release(prefix, entry)
    for group in _GRAMMARS:
        release = _parse(group, prefix)
        if release is not None:
            return release
    return None
