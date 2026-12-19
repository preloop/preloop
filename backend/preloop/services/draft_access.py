"""Read-only projections for a verified sign-in or a staged recovery."""

from dataclasses import dataclass, replace
from typing import Any, Literal
from uuid import UUID

from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import crud_account_halt
from preloop.services import kill_switch
from preloop.services.effective_access import (
    MAX_SAMPLES,
    Outcome,
    Preview,
    Stage,
    preview_access,
    preview_samples,
)


@dataclass(frozen=True)
class Example:
    """One new request, optionally compared with the same request today."""

    label: str
    reason: str
    preview: Preview
    before: Outcome | None = None


def _check(
    key: str, label: str, detail: str, outcome: Literal["pass", "block", "unknown"]
) -> Preview:
    """Explain a single check without implying any later check passed."""
    stage = Stage(key, label, outcome, detail)
    return Preview(
        outcome="allowed"
        if outcome == "pass"
        else "blocked"
        if outcome == "block"
        else "indeterminate",
        scope="proposed",
        controlling=stage,
        stages=[stage],
    )


def _stopped() -> Preview:
    """A local or inherited stop wins before any other authorization."""
    return _check("halt", "Emergency stop", "Emergency stop still applies", "block")


def _tool_calls(
    db: Session,
    user: models.User,
    *,
    client_id: str | None,
    custom: tuple[str, dict[str, Any]] | None,
    limit: int,
    include_client_history: bool,
) -> list[Example]:
    """Resolve only this membership, with the exact app binding for consent."""
    kind: Literal["member", "consent"] = "member" if client_id is None else "consent"
    subject = str(user.id) if client_id is None else f"{user.id}:{client_id}"
    if custom:
        tool_id, arguments = custom
        result = preview_access(
            db,
            account_id=user.account_id,
            subject_kind=kind,
            subject_id=subject,
            draft_scope="recovery" if client_id is None else None,
            tool_id=tool_id,
            arguments=arguments,
        )
        return [Example("Custom call", "custom", result)]
    rows = preview_samples(
        db,
        account_id=user.account_id,
        subject_kind=kind,
        subject_id=subject,
        draft_scope="recovery" if client_id is None else None,
        limit=limit,
        include_client_history=include_client_history,
    )
    return [
        Example(
            f"{row.tool_name} · {row.server_name}",
            row.reason,
            row.preview,
        )
        for row in rows
    ]


def _inherited(db: Session, account_id: UUID) -> set[str]:
    """Read the runtime's other stops separately from the local draft."""
    ancestry = kill_switch.get_halt_ancestry()
    return (
        set(ancestry.extra_halted_scopes(db, account_id) or ()) if ancestry else set()
    )


def consent_examples(
    db: Session,
    user: models.User,
    *,
    client_id: str,
    scopes: set[str],
    can_test_tools: bool,
    include_client_history: bool,
    custom: tuple[str, dict[str, Any]] | None,
) -> list[Example]:
    """Intersect the displayed request with current client and membership rules.

    The requested scope is a preview boundary. OAuth itself does not apply the
    API key scope check, so do not claim a scope label enforces a runtime limit.
    """
    examples: list[Example] = []
    if not custom:
        read = "mcp:read" in scopes
        examples.append(
            Example(
                "List available tools",
                "scope",
                _check(
                    "requested_scope",
                    "Requested scope",
                    "Discovery within your access"
                    if read
                    else "Outside the requested scope"
                    if scopes
                    else "No scope specified",
                    "pass" if read else "block" if scopes else "unknown",
                ),
            )
        )
    # Reserve one sign-in example when no invocation is in the request.
    requested_calls = "mcp:write" in scopes
    tools = (
        _tool_calls(
            db,
            user,
            client_id=client_id,
            custom=custom,
            limit=MAX_SAMPLES - len(examples) - int(not requested_calls),
            include_client_history=include_client_history,
        )
        if can_test_tools
        else []
    )
    if not tools:
        tools = [
            Example(
                "Call a tool",
                "scope",
                _check(
                    "tool",
                    "Tool rules",
                    "A specific tool and its rules are needed",
                    "unknown",
                ),
            )
        ]
    halted = "tools" in (
        crud_account_halt.active_scopes(db, account_id=user.account_id)
        | _inherited(db, user.account_id)
    )
    for sample in tools:
        if scopes and not requested_calls:
            sample = replace(
                sample,
                preview=_check(
                    "requested_scope",
                    "Requested scope",
                    "Outside the requested scope",
                    "block",
                ),
            )
        elif halted:
            sample = replace(sample, preview=_stopped())
        elif not scopes and sample.preview.outcome != "blocked":
            sample = replace(
                sample,
                preview=_check(
                    "requested_scope",
                    "Requested scope",
                    "No scope specified",
                    "unknown",
                ),
            )
        examples.append(sample)
    if (
        not custom
        and len(examples) < MAX_SAMPLES
        and not any(s.preview.signin for s in examples)
    ):
        examples.append(
            Example(
                "Use a connected provider",
                "provider",
                _check(
                    "credential",
                    "Sign-in",
                    "The provider checks its own permissions",
                    "unknown",
                ),
            )
        )
    return examples


def recovery_examples(
    db: Session,
    user: models.User,
    *,
    active: set[str],
    can_start_flow: bool,
    selected: set[str],
    can_test_tools: bool,
    custom: tuple[str, dict[str, Any]] | None,
) -> list[Example]:
    """Compare new requests under identical rules, releasing local stops only."""
    inherited = _inherited(db, user.account_id)
    now = active | inherited
    after = (active - selected) | inherited

    def compare(area: str, sample: Example) -> Example:
        """A missing runtime identity or provider is never a successful dispatch."""
        return replace(
            sample,
            before="blocked" if area in now else sample.preview.outcome,
            preview=_stopped() if area in after else sample.preview,
        )

    tools = (
        _tool_calls(
            db,
            user,
            client_id=None,
            custom=custom,
            limit=MAX_SAMPLES - 2,
            include_client_history=False,
        )
        if can_test_tools
        else []
    )
    if not tools:
        tools = [
            Example(
                "Tool call",
                "tools",
                _check(
                    "tool",
                    "Tool rules",
                    "A specific tool and its rules are needed",
                    "unknown",
                ),
            )
        ]
    calls = [compare("tools", tool) for tool in tools]
    if custom:
        return calls
    return [
        compare(
            "gateway",
            Example(
                "Model request",
                "gateway",
                _check(
                    "gateway",
                    "Model gateway",
                    "Model access, budget and provider sign-in still need checking",
                    "unknown",
                ),
            ),
        ),
        *calls,
        compare(
            "flows",
            Example(
                "Start a flow",
                "flows",
                _check(
                    "flows",
                    "Flow starts",
                    "The flow and runner still need checking"
                    if can_start_flow
                    else "You do not have permission to start flows",
                    "unknown" if can_start_flow else "block",
                ),
            ),
        ),
    ]
