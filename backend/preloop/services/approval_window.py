"""Resolve a person's decision deadline separately from the caller's wait."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Optional

from preloop.config import settings

logger = logging.getLogger(__name__)

# Keep the historical lower bound for existing account caps. New overrides
# are validated separately at five minutes.
ACCOUNT_CAP_FLOOR_SECONDS = 60
APPROVAL_WINDOW_MIN_SECONDS = 300
QUESTION_SECONDS = 7 * 86400
MAX_BLOCKING_SECONDS = 100

#: Account metadata key holding a per-account ceiling (seconds).
ACCOUNT_WINDOW_CAP_KEY = "approval_window_max_seconds"

PROTECTED_TIMEOUT_TOOLS = frozenset(
    {
        "ask_user",
        "desktop_control",
        "emergency_stop",
        "owner_consent",
        "pay",
        "stripe_api_write",
    }
)


#: Rule context flag for a question the asking program also puts to its own
#: user. Nobody answering here is not a refusal: the question goes back.
ASKED_LOCALLY_ON_EXPIRY = "asked_locally_on_expiry"

#: Rule context value beside it, for a held tool call whose agent asks only
#: after the approval expired: the adapter that will ask. Absent for a question
#: Claude Code raised itself, which is for a person from the start.
ASKED_LOCALLY_BY = "asked_locally_by"

#: Rule context flag beside it: a confident AI review may approve the request.
#: Any other AI result still goes to a person.
AI_REVIEW_MAY_APPROVE = "ai_review_may_approve"

#: Timeline and comment text for such a question once it expires.
HANDED_BACK_DETAIL = (
    "Nobody answered in Preloop. Claude Code may have asked in its terminal."
)

#: The same for a held tool call handed to its agent's own prompt.
HANDED_TO_AGENT_DETAIL = (
    "Nobody answered in Preloop in time, so the agent asked at its own "
    "permission prompt."
)


def asked_locally_on_expiry(rule_context: Any) -> bool:
    """Whether the request was stored as a question its program also asks.

    Args:
        rule_context: The request's rule context, if any.

    Returns:
        True only when the server set the flag on this request.
    """
    return (
        isinstance(rule_context, dict)
        and rule_context.get(ASKED_LOCALLY_ON_EXPIRY) is True
    )


def handed_to_agent_on_expiry(rule_context: Any) -> bool:
    """Whether an unanswered held call goes to its agent's own prompt.

    Args:
        rule_context: The request's rule context, if any.

    Returns:
        True only when the server named the agent that will ask.
    """
    return asked_locally_on_expiry(rule_context) and bool(
        rule_context.get(ASKED_LOCALLY_BY)
    )


def expiry_detail(rule_context: Any, default: str) -> str:
    """Text for an expired request: handed back, or the given default.

    Args:
        rule_context: The request's rule context, if any.
        default: Text for a request whose expiry denies the call.

    Returns:
        The text shown to operators.
    """
    if handed_to_agent_on_expiry(rule_context):
        return HANDED_TO_AGENT_DETAIL
    if asked_locally_on_expiry(rule_context):
        return HANDED_BACK_DETAIL
    return default


def is_timeout_protected_tool(tool_name: str) -> bool:
    """Identify operations that keep their human approval controls."""
    return tool_name.casefold().rsplit("__", 1)[-1] in PROTECTED_TIMEOUT_TOOLS


@dataclass(frozen=True)
class ApprovalWindow:
    """The resolved decision window for one approval request."""

    seconds: int
    #: ``tool_argument`` | ``flow`` | ``workflow`` | ``default``
    source: str
    #: True when the requested value was clamped to the account/deployment cap.
    capped: bool = False

    def describe(self) -> str:
        """Operator-facing sentence naming the setting that produced it."""
        names = {
            "tool_argument": "requested by the agent",
            "flow": "this flow's approval_window_seconds",
            "workflow": "the approval route timeout",
            "account": "account setting",
            "default": "built-in default",
        }
        label = names.get(self.source, self.source)
        text = f"{self.seconds}s ({label})"
        return f"{text}, capped" if self.capped else text


def _coerce(value: Any) -> Optional[int]:
    """Positive int or None; a garbage setting must not decide governance."""
    if not isinstance(value, (str, int)) or isinstance(value, bool):
        return None
    try:
        seconds = int(value)
    except (TypeError, ValueError):
        return None
    return seconds if seconds > 0 else None


def account_window_cap(account: Any) -> int:
    """Ceiling for one account: its own metadata override, else the setting."""
    deployment_cap = max(
        ACCOUNT_CAP_FLOOR_SECONDS, int(settings.approval_max_window_seconds)
    )
    meta = getattr(account, "meta_data", None)
    override = (
        _coerce(meta.get(ACCOUNT_WINDOW_CAP_KEY)) if isinstance(meta, dict) else None
    )
    if override is None:
        return deployment_cap
    # An account may only tighten. Letting a tenant raise the deployment
    # ceiling would make "expires_at" unbounded per tenant.
    return max(ACCOUNT_CAP_FLOOR_SECONDS, min(deployment_cap, override))


def resolve_approval_window(
    *,
    requested_seconds: Any = None,
    flow: Any = None,
    workflow: Any = None,
    account: Any = None,
    tool_name: str = "",
) -> ApprovalWindow:
    """Resolve the most specific human setting, then allow an extension."""
    from preloop.services.subject_governance import get_account_governance_defaults
    from preloop.utils.approval_origin import ASKING_TOOLS

    cap = account_window_cap(account)
    meta = getattr(account, "meta_data", None)
    defaults = get_account_governance_defaults(meta if isinstance(meta, dict) else {})
    question = tool_name in ASKING_TOOLS
    key = "question_window_seconds" if question else "approval_window_seconds"
    fallback = (
        QUESTION_SECONDS
        if question
        else max(3600, int(settings.approval_default_window_seconds))
    )
    for origin, value in (
        ("flow", getattr(flow, "approval_window_seconds", None)),
        ("workflow", getattr(workflow, "timeout_seconds", None)),
        ("account", defaults.get(key)),
        ("default", fallback),
    ):
        seconds = _coerce(value)
        if seconds is not None:
            source = origin
            break
    assert seconds is not None
    requested = _coerce(requested_seconds)
    if requested and requested > seconds:
        seconds, source = requested, "tool_argument"
    return ApprovalWindow(min(cap, seconds), source, seconds > cap)


def agent_wait(requested: Any, blocking_limit: Any = None) -> int:
    """Keep synchronous calls short even when a client asks for days."""
    return min(
        _coerce(requested) or MAX_BLOCKING_SECONDS,
        _coerce(blocking_limit) or MAX_BLOCKING_SECONDS,
        MAX_BLOCKING_SECONDS,
    )


def should_park(
    window_seconds: int, *, park_after_seconds: Optional[int] = None
) -> bool:
    """True when waiting in place would cost more than parking the run.

    A window at or under the short in-process wait is answered before the
    park would even be observed, so parking it would add a container restart
    for nothing.
    """
    threshold = (
        park_after_seconds
        if park_after_seconds is not None
        else int(settings.approval_park_after_seconds)
    )
    if threshold <= 0:
        return False
    return int(window_seconds) > threshold


def validate_timeout_decision(
    data: dict[str, Any],
    *,
    previous: Any = None,
    account: Any = None,
    sensitive_binding: bool = False,
) -> None:
    """Validate a workflow's effective settings after applying a partial edit."""

    def value(key: str) -> Any:
        return data.get(key, getattr(previous, key, None))

    if value("timeout_decision") != "approve":
        return
    if sensitive_binding:
        raise ValueError("This route is assigned to a sensitive tool")
    if (value("approvals_required") or 1) != 1 or value("workflow_type") not in (
        None,
        "simple",
        "standard",
    ):
        raise ValueError("Approval on timeout requires a single-approver route")
    config = value("approval_config") or {}
    if (
        value("approval_mode") not in (None, "standard")
        or value("approval_type") in ("ai_driven", "external")
        or any(
            config.get(key)
            for key in ("external_approval_link", "note_caller_user_id", "sensitive")
        )
    ):
        raise ValueError("Approval on timeout requires a standard approval route")
    floor = settings.approval_timeout_auto_approve_min_seconds
    configured = (
        value("timeout_seconds") or resolve_approval_window(account=account).seconds
    )
    if min(account_window_cap(account), configured) < floor:
        raise ValueError(f"Approval on timeout requires at least {floor} seconds")


def can_approve_on_timeout(workflow: Any, tool_name: str, seconds: float) -> bool:
    """Check that the request has enough time and allows a system decision."""
    if (
        getattr(workflow, "timeout_decision", None) != "approve"
        or is_timeout_protected_tool(tool_name)
        or seconds < settings.approval_timeout_auto_approve_min_seconds
    ):
        return False
    try:
        validate_timeout_decision({}, previous=workflow)
    except ValueError:
        return False
    return True


def timeout_approval_notice(request: Any) -> str:
    """Human-readable deadline for a request with timeout approval enabled."""
    context = getattr(request, "rule_context", None) or {}
    if (
        getattr(request, "timeout_decision", None) != "approve"
        or not request.expires_at
        or context.get("caller_stopped_at")
        or context.get("caller_left_at")
    ):
        return ""
    from preloop.services.question_defaults import has_timeout_default, person_notice

    if has_timeout_default(request):
        return person_notice(request)
    deadline = f"{request.expires_at:%Y-%m-%d %H:%M:%S} UTC"
    if context.get("wait_ended_at"):
        return (
            f"Will be approved automatically at {deadline} unless declined. "
            "Approval alone does not run the call."
        )
    if context.get("mcp_execution") == "poll":
        return f"Will be approved automatically at {deadline} unless declined. The call then runs when the agent asks again."
    return f"Will run automatically at {deadline} unless declined."
