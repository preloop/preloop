"""Defaults of ``ask_user`` questions: "no answer means go ahead".

An agent may name the option it takes when nobody answers in time. Whether
that is allowed is a person's setting, on the approval route or on the
account, and it is off until somebody switches it on. A question with an
allowed default is stored with ``timeout_decision="approve"``, so the sweep
that settles other timeouts settles it as well: after a restart of the API,
for a polling caller, and when the caller has gone.

The answer itself is written by ``ApprovalService.apply_item_default``, the
same step that applies the default of a human item at its due date.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from typing import Any, Optional

from preloop.config import settings
from preloop.utils.approval_origin import is_own_tool

logger = logging.getLogger(__name__)

#: Name of the setting, on a route and in the account governance defaults.
SETTING = "question_defaults_on_timeout"
#: ``rule_context`` key, written by the server when ``ask_user`` was called
#: with a default for the end of its window.
WANTED_KEY = "default_on_timeout"
#: ``rule_context`` key that holds why the default will not be applied.
REFUSED_KEY = "default_refused"

DEFAULT_APPLIED = "No answer, default applied"

#: Longest default shown in a notice.
_SHOWN = 200


def account_allows(meta_data: Any) -> bool:
    """Whether a person switched question defaults on for the account.

    Args:
        meta_data: ``Account.meta_data``.

    Returns:
        False unless the stored setting is exactly true.
    """
    from preloop.services.subject_governance import get_account_governance_defaults

    meta = meta_data if isinstance(meta_data, dict) else {}
    return get_account_governance_defaults(meta).get(SETTING) is True


def route_allows(workflow: Any, meta_data: Any) -> bool:
    """Whether questions on a route may end with their default.

    The route's own choice wins. Without one, a route that already approves
    on timeout allows it, and any other route follows the account.

    Args:
        workflow: The approval route.
        meta_data: ``Account.meta_data``.

    Returns:
        True when a person allowed it.
    """
    own = getattr(workflow, SETTING, None)
    if isinstance(own, bool):
        return own
    if getattr(workflow, "timeout_decision", None) == "approve":
        return True
    return account_allows(meta_data)


def refusal(
    workflow: Any,
    *,
    account: Any,
    seconds: float,
    source: Optional[str] = None,
) -> Optional[str]:
    """Why a default may not answer a question on this route.

    Args:
        workflow: The approval route of the question.
        account: The account that owns it.
        seconds: Length of the decision window.
        source: What put a rule in front of the question, if anything did.

    Returns:
        A code from :data:`REFUSALS`, or None when the default may apply.
    """
    from preloop.services.approval_window import validate_timeout_decision

    if workflow is None or not route_allows(
        workflow, getattr(account, "meta_data", None)
    ):
        return "off"
    if seconds < settings.approval_timeout_auto_approve_min_seconds:
        return "window"
    if source in {"upstream_scope_refusal", "sensitive_data_rule"}:
        return "route"
    try:
        validate_timeout_decision(
            {"timeout_decision": "approve", "timeout_seconds": int(seconds)},
            previous=workflow,
        )
    except ValueError:
        return "route"
    return None


def refusal_text(code: Optional[str]) -> str:
    """Tell the agent that its default will not be applied, and why."""
    reasons = {
        "off": (
            "defaults on timeout are switched off for this route. Only a "
            "person can switch them on in Preloop"
        ),
        "window": (
            "the window is shorter than "
            f"{settings.approval_timeout_auto_approve_min_seconds} seconds"
        ),
        "route": (
            "this route needs a person's own answer (several approvers, an "
            "external or AI review, or a sensitive-data rule)"
        ),
        "redacted": "the option contains text that Preloop redacts",
    }
    return (
        "default_option will not be applied: "
        f"{reasons.get(str(code), reasons['off'])}. "
        "If nobody answers, there is no answer."
    )


def refused(row: Any) -> Optional[str]:
    """The stored reason why the default of a question is not applied."""
    context = getattr(row, "rule_context", None)
    code = context.get(REFUSED_KEY) if isinstance(context, dict) else None
    return code if isinstance(code, str) else None


def has_timeout_default(row: Any) -> bool:
    """Whether this question ends with its default when nobody answers.

    True as well after it did: the marks stay on the row.

    Args:
        row: The approval request.

    Returns:
        True only for Preloop's own ``ask_user`` with an allowed default.
    """
    context = getattr(row, "rule_context", None)
    args = getattr(row, "tool_args", None)
    return (
        getattr(row, "tool_name", None) == "ask_user"
        and getattr(row, "timeout_decision", None) == "approve"
        and isinstance(context, dict)
        and context.get(WANTED_KEY) is True
        and isinstance(args, dict)
        and bool(args.get("default_option"))
        and is_own_tool(args, context)
    )


def shown_default(row: Any) -> str:
    """The default as every surface shows it: redacted, one bounded line."""
    from preloop.utils.redaction import redact_dict

    args = getattr(row, "tool_args", None) or {}
    value = redact_dict({"option": args.get("default_option")}).get("option")
    line = " ".join(str(value or "").split())
    return line if len(line) <= _SHOWN else line[: _SHOWN - 1].rstrip() + "…"


def deadline_text(value: datetime, *, now: Optional[datetime] = None) -> str:
    """A deadline in UTC, with the date only when it is not today."""
    today = (now or datetime.now(UTC)).date()
    return (
        f"{value:%H:%M} UTC" if value.date() == today else f"{value:%Y-%m-%d %H:%M} UTC"
    )


def _wait_deadline(row: Any) -> datetime:
    """Return the earliest time the caller may proceed provisionally."""
    wait = (getattr(row, "rule_context", None) or {}).get("default_wait_seconds")
    if isinstance(wait, int) and wait > 0 and isinstance(row.requested_at, datetime):
        return min(
            row.expires_at, row.requested_at + timedelta(seconds=min(wait, 2592000))
        )
    return row.expires_at


def person_notice(row: Any) -> str:
    """Explain that the choice stays open after the agent continues."""
    if _wait_deadline(row) == row.expires_at:
        return (
            f"If you do not answer by {deadline_text(row.expires_at)}, "
            f"the agent goes ahead with: {shown_default(row)}"
        )
    return (
        f"If you do not answer by {deadline_text(_wait_deadline(row))}, "
        f"the agent may go ahead with: {shown_default(row)}. "
        f"You can still answer until {deadline_text(row.expires_at)}."
    )


def agent_notice(row: Any) -> str:
    """Give the caller a provisional choice without recording a human vote."""
    return (
        f"If nobody answers by {deadline_text(_wait_deadline(row))}, you may "
        f"continue with your default_option: {shown_default(row)}. "
        f"This is not permission to run an action. A person can still answer "
        f"until {deadline_text(row.expires_at)}."
    )


def overrulable_until(defaulted_at: datetime) -> str:
    """Until when a person can replace an applied default, as ISO 8601."""
    from preloop.services.human_items import DEFAULT_OVERRULE_WINDOW

    until: datetime = defaulted_at + DEFAULT_OVERRULE_WINDOW
    return until.replace(tzinfo=None).isoformat(timespec="seconds") + "Z"


def default_state(row: Any) -> dict[str, Any]:
    """What ``get_approval_status`` adds about an applied default.

    Args:
        row: The approval request.

    Returns:
        Fields for the response; empty when no default was applied.
    """
    defaulted_at = getattr(row, "defaulted_at", None)
    if not isinstance(defaulted_at, datetime) or not has_timeout_default(row):
        return {}
    applied = {
        "defaulted_at": defaulted_at.isoformat(timespec="seconds") + "Z",
        "default_option": (row.tool_args or {}).get("default_option"),
    }
    if getattr(row, "answered_via", None) == "default":
        return {
            **applied,
            "default_applied": True,
            "message": (
                "Nobody answered in time, so your default_option was applied. "
                "No person approved it. A person can overrule it until "
                f"{overrulable_until(defaulted_at)}."
            ),
        }
    verdict = "answered" if row.status == "approved" else "declined"
    return {
        **applied,
        "default_overruled": True,
        "message": (
            f"A person {verdict} after your default_option had been applied. "
            "What you did with the default stays done: check it against this "
            "decision, then continue with the decision."
        ),
    }


def overruled_words(row: Any) -> Optional[str]:
    """How a prompt introduces an answer that replaces an applied default."""
    defaulted_at = getattr(row, "defaulted_at", None)
    if not isinstance(defaulted_at, datetime) or row.answered_via == "default":
        return None
    return (
        "Nobody had answered in time, so your default option "
        f'"{shown_default(row)}" was applied on {defaulted_at:%Y-%m-%d %H:%M} '
        "UTC. This decision overrules it. Work that already used the default "
        "stays done until you change it."
    )


#: How long the note about an applied default waits for its session.
_NOTE_WINDOW = timedelta(days=1)


def tell_session(db: Any, row: Any) -> bool:
    """Leave a note for a session that stopped waiting for its question.

    Nothing is started for it: nobody decided. An ended session finds the
    result with ``get_approval_status``.

    Args:
        db: Database session. The caller commits.
        row: The question whose default was applied.

    Returns:
        True when a note was written.
    """
    from preloop.models.crud import crud_agent_control_command, crud_runtime_session
    from preloop.services import operator_notes

    context = row.rule_context or {}
    gone = context.get("wait_ended_at") or context.get("caller_stopped_at")
    if not gone or row.item_kind is not None or row.runtime_session_id is None:
        return False
    session = crud_runtime_session.get_account_session(
        db,
        account_id=str(row.account_id),
        runtime_session_id=str(row.runtime_session_id),
    )
    if session is None or session.ended_at is not None:
        return False
    now = datetime.now(UTC)
    note_id = operator_notes.new_note_id()
    author = "Preloop"
    body = (
        f"[preloop] Nobody answered your question {row.id} in time, so your "
        f"default option was applied: {shown_default(row)}. No person approved "
        "it, and a person can still overrule it."
    )[: operator_notes.MAX_NOTE_BODY_CHARS]
    crud_agent_control_command.create_note(
        db,
        account_id=row.account_id,
        managed_agent_id=None,
        runtime_session_id=session.id,
        note_id=note_id,
        body=body,
        envelope=operator_notes.build_note_envelope(
            note_id=note_id,
            body=body,
            runtime_session_id=str(session.id),
            managed_agent_id=None,
            author_user_id=None,
            author_display=author,
            author_auth_method=operator_notes.AUTH_METHOD_AGENT,
            created_at=now,
            expires_at=now + _NOTE_WINDOW,
        ),
        author_display=author,
        author_auth_method=operator_notes.AUTH_METHOD_AGENT,
        created_by_user_id=None,
        expires_at=now + _NOTE_WINDOW,
        source="question_default",
        commit=False,
    )
    return True
