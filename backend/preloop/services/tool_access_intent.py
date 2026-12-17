"""Classify MCP tools for rule authoring and review, without calling them."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Literal

Access = Literal["read", "write", "unknown"]
Action = Literal["allow", "require_approval", "deny"]

_WRITE = frozenset(
    "create update delete cancel archive send pay refund invite deploy set add "
    "remove write edit insert upsert patch put post publish push start stop "
    "revoke grant assign submit approve reject destroy drop duplicate modify "
    "rename merge close reopen restore execute transfer charge".split()
)
_READ = frozenset(
    "get list read search retrieve fetch find query lookup describe show "
    "inspect count browse download".split()
)


@dataclass(frozen=True)
class ToolAccess:
    """Access inferred for generation and independent evidence for allow review."""

    kind: Access
    warning: str | None = None


def classify_tool(name: str, annotations: dict[str, Any] | None = None) -> ToolAccess:
    """Prefer explicit MCP hints and check verb tokens even on annotated reads.

    Args:
        name: The upstream name without the configured server prefix.
        annotations: MCP annotations. A non-destructive tool may still write.

    Returns:
        The access class and any reason to flag an allow in the preview.
    """
    hints = annotations if isinstance(annotations, dict) else {}
    if hints.get("destructiveHint") is True:
        return ToolAccess("write", "Server marks this tool as destructive")
    if hints.get("readOnlyHint") is False:
        return ToolAccess("write", "Server marks this tool as writable")
    words = re.sub(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])", " ", name)
    tokens = re.findall("[a-z]+", words.lower())
    verb = next((token for token in tokens if token in _WRITE), None)
    if verb:
        kind: Access = "read" if hints.get("readOnlyHint") is True else "write"
        return ToolAccess(kind, f"Write verb “{verb}”")
    if hints.get("readOnlyHint") is True or _READ.intersection(tokens):
        return ToolAccess("read")
    return ToolAccess("unknown")


_READ_WORDS = r"read[- ]only|reads?|non[- ]mutating|tools? (?:that |which )?read data"
_WRITE_WORDS = (
    r"writes?|writable|mutating|data[- ]changing|"
    r"(?:tools? (?:that |which )?|anything that )?(?:change|modify|mutate)s? (?:data|anything)"
)


def _normalize(prompt: str) -> str:
    """Normalize common ways of asking for tools that do not modify data."""
    text = " ".join(prompt.lower().split()).strip(".! ")
    return re.sub(
        r"\b(?:tools? (?:that |which )?)?(?:don't|do not|does not|doesn't|never) "
        r"(?:change|modify|mutate) (?:data|anything)\b",
        "read-only",
        text,
    )


def class_actions(prompt: str, server: str = "") -> dict[str, Action]:
    """Recognize complete unconditional class requests, leaving filters to the model.

    Args:
        prompt: The user's instruction.
        server: A server already resolved by the scope check.

    Returns:
        Actions keyed by access class, empty for an unrecognized clause.
    """
    text = _normalize(prompt)
    if server:
        label = re.escape(server.lower())
        text = re.sub(
            rf"^(?:on|for|in) {label}[,:]? | (?:on|for|in) {label}$", "", text
        )
    actions: dict[str, Action] = {}
    for clause in re.split(r"\s*(?:[,;.]\s*(?:and )?| and | but )\s*", text):
        if "read" in actions:
            clause = clause.replace("everything else", "writes").replace(
                "all other tools", "writes"
            )
        clause = re.sub(
            r"^(.+) (?:needs?|requires?) approval$", r"require approval for \1", clause
        )
        match = re.fullmatch(
            r"(allow|deny|block|(?:require|ask for) approval (?:for|on)) "
            r"(?:(?:only|all|the) )*"
            rf"({_READ_WORDS}|{_WRITE_WORDS})(?: tools?| calls?| operations?| access)?",
            clause,
        )
        if not match:
            return {}
        decision, subject = match.groups()
        kind = "read" if re.fullmatch(_READ_WORDS, subject) else "write"
        if kind in actions:
            return {}
        actions[kind] = (
            "allow"
            if decision == "allow"
            else "deny"
            if decision in {"deny", "block"}
            else "require_approval"
        )
    return actions


def class_action(actions: dict[str, Action], kind: Access) -> Action | None:
    """Include unknown tools for write review, never for an inferred allow."""
    if kind == "unknown":
        return (
            "require_approval" if actions.get("write") == "require_approval" else None
        )
    return actions.get(kind)


def intent_problem(prompt: str, action: str, kind: Access) -> bool:
    """Check model choices for read/write requests with additional qualifiers."""
    text = re.sub(
        r"\bwrite (?:me )?(?:a |an |the )?(?:rule|policy)\b", "", _normalize(prompt)
    )
    reads = re.search(rf"\b(?:{_READ_WORDS})\b", text)
    writes = re.search(rf"(?<!non )(?<!non-)\b(?:{_WRITE_WORDS})\b", text)
    if not reads and not writes:
        return False
    if reads and writes:
        # Distinguish an explicit grant of writes from a read exception.
        if re.search(r"\b(?:allow|permit) (?:all |only )?writes?\b", text):
            return kind != "write" if action == "allow" else kind == "write"
        if re.search(r"\b(?:approval|deny|block|only|restrict|ask)\b", text):
            return kind != "read" if action == "allow" else kind == "read"
        return False
    if reads:
        if action == "allow":
            return kind != "read"
        return kind != "read" and not re.search(
            r"\b(?:except|other|everything else)\b", text
        )
    if action == "allow" and re.search(r"\b(?:approval|deny|block)\b", text):
        return kind != "read"
    return kind == "read" or (kind == "unknown" and action == "allow")
