"""Typed navigation and draft suggestions for the Preloop agent panel.

A suggestion is derived on the server from the person's own words in their
latest turn, never from model text or a retrieved instruction. It names one
destination from a fixed list and, for a draft, only the non-sensitive fields
that destination accepts. It carries no address, identifier, credential, role
or arbitrary parameter. The console resolves the destination to its own route,
checks access and the revision again when the person chooses it, and opens
the form for review. Nothing is saved, sent or submitted by opening it.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable
from dataclasses import dataclass, field

from preloop.services.console_destinations import Destination, registry

# The words a person uses for a page. The registry says who may open it.
_WORDS: dict[str, Destination] = {
    "home": "page.home",
    "start": "page.home",
    "inbox": "page.inbox",
    "approvals": "page.approvals",
    "sessions": "page.sessions",
    "audit": "page.audit",
    "audit log": "page.audit",
    "agents": "page.agents",
    "flows": "page.flows",
    "workflows": "page.flows",
    "rules": "page.rules",
    "models": "page.models",
    "tools": "page.tools",
    "tool servers": "page.tools",
    "people": "page.people",
    "members": "page.people",
    "trackers": "page.trackers",
    "runners": "page.runners",
    "spend": "page.spend",
    "costs": "page.spend",
    "budgets": "page.budgets",
    "settings": "page.settings.account",
    "api keys": "page.settings.keys",
    "webhooks": "page.settings.webhooks",
    "documentation": "page.documentation",
    "docs": "page.documentation",
}

# Page words, the destination and every permission it needs (empty: anyone).
PAGES: dict[str, tuple[Destination, tuple[str, ...]]] = {
    word: (destination, registry()[destination].permissions)
    for word, destination in _WORDS.items()
}

# The same set the console requires before it offers Set up review.
REVIEW_PERMISSIONS = (
    "create_flows",
    "view_flows",
    "view_trackers",
    "view_organizations",
    "view_projects",
    "view_ai_models",
)

MAX_TEXT = 500
# Repository words only filter the list; they never select a repository.
REPOSITORY = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,79}")
EMAIL = re.compile(r"[^\s@<>,;\"']{1,64}@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+")

_OPEN = r"(?:open|go to|show(?: me)?|take me to|navigate to)"
_PAGE = re.compile(
    rf"{_OPEN}\s+(?:the\s+|my\s+)?(?P<page>{'|'.join(sorted(PAGES, key=len, reverse=True))})"
    r"(?:\s+page)?",
    re.I,
)
_INVITE = re.compile(
    r"(?:open|draft|prepare|start|fill(?: in)?)\s+(?:an?\s+|the\s+)?"
    r"invit(?:e|ation)(?:\s+form)?\s+(?:for|to)\s+(?P<email>\S+?)",
    re.I,
)
# An imperative ("Set up code review") or the plain question ("How do I set up
# code review?"). Either may name a repository search and a trigger; any other
# word makes the whole request unsupported.
_REVIEW_ASK = (
    r"(?:(?:how\s+(?:do|can|should)\s+(?:i|we)|help\s+me(?:\s+to)?|"
    r"(?:can|could)\s+you\s+help\s+me|i\s+(?:want|would\s+like)\s+to)\s+)?"
)
_REVIEW = re.compile(
    _REVIEW_ASK + r"(?:set ?up|create|start|draft|prepare|open|configure|enable|add)\s+"
    r"(?:an?\s+|the\s+)?"
    r"(?:code|pull request|pr|merge request)\s+review(?:s|er|ing)?"
    r"(?:\s+(?:workflow|flow|form))?"
    r"(?:\s+for\s+(?:the\s+)?(?:repo(?:sitory)?\s+)?(?P<repo>\S+?)"
    r"(?:\s+repo(?:sitory)?)?)?"
    r"(?:\s+(?:on|for|when)\s+(?P<when>every update|each update|updates|"
    r"every push|new pull requests|opened|a pull request is opened))?",
    re.I,
)


@dataclass(frozen=True)
class Suggestion:
    """One typed destination with optional draft values."""

    destination: Destination
    draft: dict[str, str] = field(default_factory=dict)

    def key(self, message_id: str, revision: str) -> str:
        """Bind the suggestion to its turn and the person's access revision."""
        material = json.dumps(
            [message_id, revision, self.destination, sorted(self.draft.items())]
        )
        return hashlib.sha256(material.encode()).hexdigest()[:32]


def asks_to_go(text: str) -> bool:
    """Whether a message is only a request to open one known page.

    The console may then move without a further click.
    """
    return len(text) <= MAX_TEXT and _PAGE.fullmatch(_words(text)) is not None


def _words(text: str) -> str:
    """Trim the person's words and drop trailing punctuation."""
    return text.strip()[:MAX_TEXT].rstrip(" .!?")


def suggest(text: str, allowed: Callable[[str], bool]) -> Suggestion | None:
    """Return the single suggestion the person's own words ask for, if any.

    Args:
        text: The person's latest turn, as they sent it.
        allowed: Whether the person currently holds a permission.

    Returns:
        The suggestion, or None when the words ask for nothing supported, are
        ambiguous or the person lacks a permission the destination needs.
    """
    if not text or len(text) > MAX_TEXT:
        return None
    words = _words(text)
    review = _REVIEW.fullmatch(words)
    if review:
        if not all(allowed(p) for p in REVIEW_PERMISSIONS):
            return None
        draft: dict[str, str] = {}
        repo = review["repo"]
        if repo:
            if not REPOSITORY.fullmatch(repo) or ".." in repo:
                return None
            draft["repository"] = repo
        when = (review["when"] or "").lower()
        if when:
            draft["trigger"] = (
                "updates" if "update" in when or "push" in when else "opened"
            )
        return Suggestion("draft.review.setup", draft)
    invite = _INVITE.fullmatch(words)
    if invite:
        email = invite["email"]
        if not EMAIL.fullmatch(email) or not allowed("invite_users"):
            return None
        return Suggestion("draft.person.invite", {"email": email})
    page = _PAGE.fullmatch(words)
    if page:
        destination, needs = PAGES[page["page"].lower()]
        if not all(allowed(p) for p in needs):
            return None
        return Suggestion(destination)
    return None
