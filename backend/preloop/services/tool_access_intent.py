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
    "rename merge close reopen restore execute transfer charge purge clear "
    "reset truncate wipe overwrite upload rotate sync refresh import save "
    "replace move copy clone link unlink enable disable unassign "
    "install uninstall run trigger launch schedule apply accept "
    "commit rollback retry resend mark lock unlock activate deactivate".split()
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
    if hints.get("readOnlyHint") is True:
        return ToolAccess("read")
    # A compound operation needs evidence for the entire call. Don't infer
    # read-only access from just one side of "get_and_<operation>".
    if {"and", "then", "plus", "with"}.intersection(tokens):
        return ToolAccess("unknown")
    # Accept a leading read operation, optionally after a provider or API
    # namespace. A read noun buried in an arbitrary name is insufficient.
    if _READ.intersection(tokens[:2]) or (
        len(tokens) > 2 and tokens[1] == "api" and tokens[2] in _READ
    ):
        return ToolAccess("read")
    return ToolAccess("unknown")


_READ_WORDS = r"read[- ]only|reads?|non[- ]mutating|tools? (?:that |which )?read data"
_WRITE_WORDS = (
    r"writes?|writable|mutating|data[- ]changing|"
    r"(?:tools? (?:that |which )?|anything that )?(?:change|modify|mutate)s? (?:data|anything)"
)


_NOUN = r"(?: tools?| calls?| operations?| access)?"
# Keep the entire pair in one grant. A subsequent qualifier such as
# "with approval" must not be swallowed as part of the second subject.
_BOTH = (
    rf"(?:{_READ_WORDS}){_NOUN} (?:as well as|plus|and(?: also)?|&) "
    rf"(?:all )?(?:{_WRITE_WORDS}){_NOUN}"
)
_GRANT = (
    r"\b(?:allow|permit|grant) (?:both |all |only )?"
    rf"(?:{_BOTH}|(?:{_WRITE_WORDS}){_NOUN})\b"
)
_REVIEW = (
    r"\b(?:approv(?:als?|es?|ed|ing|er)|confirm(?:ations?|ed|s|ing)?|"
    r"ask(?:ing)?|review(?:ed)?|sign[- ]?off|consent|permission|authorization)\b"
)


def _requires_review(text: str) -> bool:
    """Check approval language while preserving separate requirements.

    Remove only an explicit waiver or a resource noun directly following
    the write target. A later qualifier still governs that same grant.
    """
    text = re.sub(
        r"(?<!not )(?<!never )(?<!cannot )\bwithout "
        r"(?:asking(?: for)? |needing |requiring |obtaining )?"
        r"(?:(?:any|prior|extra|further|human|manual|additional|explicit) )*"
        r"(?:pre[- ]?)?(?:approval|confirmation|review|asking|sign[- ]?off)\b",
        " ",
        text,
    )
    # In "writes to permission sets" the noun modifies the resource.
    # "Subject to approval" and "wait for approval" have a different
    # attachment. A standalone "for review" or "for review by ..." is
    # also a gate and must stay in the text.
    text = re.sub(
        rf"\b(?:{_WRITE_WORDS}){_NOUN} (?:to|for|in) (?:the |a |an )?"
        r"(?:permission|consent|authorization|approval|review|confirmation) "
        r"(?!(?:by|from|before|after|first|only|prior|if|when|once|is|has|"
        r"and|or|but|as|of|to|with|without|required|needed|granted|pending)\b)"
        r"(?=[a-z])",
        " ",
        text,
    )
    return bool(re.search(_REVIEW, text))


def _normalize(prompt: str) -> str:
    """Normalize common ways of asking for tools that do not modify data."""
    text = " ".join(prompt.lower().split()).strip(".! ")
    text = re.sub(
        r"^(?:please )?write (?:me )?(?:(?:a|an|the|some) )?"
        r"(?:rules?|polic(?:y|ies)) (?:to |that )?",
        "",
        text,
    )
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
            rf"^(?:on|for|in) {label}[,:]? |"
            rf" (?:on|for|in) {label}(?=$|[,;.]| and | but )",
            "",
            text,
        )
    if re.fullmatch(rf"(?:allow|permit|grant) (?:both |all )?{_BOTH}", text):
        return {"read": "allow", "write": "allow"}
    actions: dict[str, Action] = {}
    for clause in re.split(r"\s*(?:[,;.]\s*(?:and )?| and | but )\s*", text):
        if "read" in actions:
            clause = clause.replace("everything else", "writes").replace(
                "all other tools", "writes"
            )
        clause = re.sub(
            r"^(.+) (?:needs?|requires?) approval$", r"require approval for \1", clause
        )
        clause = re.sub(r"^(.+) (?:is |are )?allowed$", r"allow \1", clause)
        match = re.fullmatch(
            r"(allow|deny|block|(?:require|ask for) approval (?:for|on)) "
            r"(?:(?:only|all|the) )*"
            rf"({_READ_WORDS}|{_WRITE_WORDS}){_NOUN}",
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
    text = _normalize(prompt)
    reads = re.search(rf"\b(?:{_READ_WORDS})\b", text)
    writes = re.search(rf"(?<!non )(?<!non-)\b(?:{_WRITE_WORDS})\b", text)
    if not reads and not writes:
        return False

    # A request to allow reads can also ask to gate a particular write.
    # Only an allow grants access. Don't reject stricter decisions merely
    # because the prompt also mentions another class.
    if action != "allow":
        return bool(writes and not reads and kind == "read")
    if kind == "unknown":
        return True
    if not writes:
        return kind != "read"

    # Fully parsed instructions can qualify one class independently of
    # another, e.g. "allow writes and require approval for reads".
    actions = class_actions(text)
    if actions:
        return actions.get(kind) != "allow"

    if _requires_review(text):
        return kind != "read"
    if re.search(
        r"\b(?:not|no|never|except|without|exclude|excluding|don't|cannot|"
        r"deny|block|restrict|forbid|disallow)\b[^.,;]*?\b"
        rf"(?:{_WRITE_WORDS})\b",
        text,
    ):
        return kind != "read"
    grant = re.search(_GRANT, text)
    if kind == "write":
        return not grant
    return bool(grant and not reads)
