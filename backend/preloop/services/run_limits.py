"""Say which limit really stopped a run or a model request.

``failure_category`` puts every ceiling into ``budget_exceeded`` or
``default_limit_reached``: turns, tokens, the run's own dollars and the
account's budgets. They are changed in different places, so a reader needs the
one that applied. Our own refusal sentence names it; nothing here guesses. A
stop whose sentence is gone is ``limit_unknown``.

The patterns are used by Python and by PostgreSQL (``~*``), so they keep to the
syntax both share. The grouped runs view and the Inbox use the same SQL key,
which is why a count in one equals the rows in the other.
"""

from __future__ import annotations

import re
from typing import Any, Mapping, Optional

from preloop.services.flow_failure_category import (
    ALLOWANCE_USED_PATTERN,
    FAILURE_CATEGORY_BUDGET_EXCEEDED,
    FAILURE_CATEGORY_DEFAULT_LIMIT_REACHED,
    FAILURE_CATEGORY_MODEL_TRANSIENT,
    FAILURE_CATEGORY_RUNNER_ERROR,
    FAILURE_CATEGORY_TIMEOUT,
    failure_category_label,
    is_out_of_memory,
)

LIMIT_TURNS = "limit_turns"
LIMIT_TOKENS = "limit_tokens"
LIMIT_SPEND = "limit_spend"
LIMIT_HOSTED = "limit_hosted"
LIMIT_UNPRICED = "limit_unpriced"
LIMIT_BUDGET = "limit_budget"
LIMIT_UNKNOWN = "limit_unknown"
PROVIDER_RATE_LIMIT = "provider_rate_limit"
#: Not a limit the flow holds, so ``describe_limit`` has nothing to offer.
OUT_OF_MEMORY = "out_of_memory"

#: Categories that say "a limit stopped it" without saying which.
LIMIT_CATEGORIES = (
    FAILURE_CATEGORY_BUDGET_EXCEEDED,
    FAILURE_CATEGORY_DEFAULT_LIMIT_REACHED,
)

#: First match wins. The run's own ceilings come first: their sentence starts
#: with "Execution budget exceeded", which says nothing about money.
LIMIT_PATTERNS: tuple[tuple[str, str], ...] = (
    (LIMIT_TURNS, r"execution turn ceiling reached"),
    (LIMIT_TOKENS, r"execution token ceiling reached"),
    (LIMIT_SPEND, r"execution usd ceiling reached"),
    (
        LIMIT_HOSTED,
        r"limit for hosted models? reached|hosted model limit reached"
        rf"|{ALLOWANCE_USED_PATTERN}",
    ),
    (
        LIMIT_UNPRICED,
        r"pricing unavailable for requested model"
        r"|budget enforcement requires pricing information",
    ),
    (
        LIMIT_BUDGET,
        r"model gateway budget exceeded|preloop budget exceeded"
        r"|budget hard limit exceeded|budget_limit_exceeded",
    ),
)
RATE_LIMIT_PATTERN = r"(^|[^0-9])429([^0-9]|$)|too many requests|rate.?limit"

LIMIT_LABELS = {
    LIMIT_TURNS: "Turn limit reached",
    LIMIT_TOKENS: "Token limit reached",
    LIMIT_SPEND: "Spending limit per run reached",
    LIMIT_HOSTED: "Built-in model allowance used",
    LIMIT_UNPRICED: "Budget needs a model price",
    LIMIT_BUDGET: "Budget reached",
    LIMIT_UNKNOWN: "A limit was reached, not recorded which",
    PROVIDER_RATE_LIMIT: "Provider rate limit",
}

#: The flow field that holds each limit of one run.
LIMIT_SETTINGS = {
    LIMIT_TURNS: "max_iterations",
    LIMIT_TOKENS: "max_total_tokens",
    LIMIT_SPEND: "max_budget",
    FAILURE_CATEGORY_TIMEOUT: "timeout_seconds",
}

#: The exact setting comes first: "$0.00 allowed" is a rounded $0.004.
_ALLOWED = (
    re.compile(r"(?:agent_config\.limits\.|PRELOOP_DEFAULT_)\w+=([0-9.]+)"),
    re.compile(r"\bof \$?([0-9][0-9.,]*) allowed", re.IGNORECASE),
)
_SECONDS = re.compile(
    r"timed out after (\d+) seconds(?: \(budget (\d+) seconds)?", re.IGNORECASE
)
_INSTANCE_DEFAULT = re.compile(
    r"default execution [_a-z]+ ceiling reached|the default timeout budget",
    re.IGNORECASE,
)


def limit_of_message(message: Optional[str]) -> str:
    """Name the limit a refusal sentence states, or ``limit_unknown``."""
    for key, pattern in LIMIT_PATTERNS:
        if message and re.search(pattern, message, re.IGNORECASE):
            return key
    return LIMIT_UNKNOWN


def cause_key(category: Optional[str], message: Optional[str]) -> Optional[str]:
    """Refine a stored failure category by the limit its message states.

    Args:
        category: The stored ``failure_category``.
        message: The stored ``error_message``.

    Returns:
        A limit key, ``provider_rate_limit``, ``out_of_memory`` or the
        category unchanged.
    """
    if category in LIMIT_CATEGORIES:
        return limit_of_message(message)
    if (
        category == FAILURE_CATEGORY_MODEL_TRANSIENT
        and message
        and re.search(RATE_LIMIT_PATTERN, message, re.IGNORECASE)
    ):
        return PROVIDER_RATE_LIMIT
    if category == FAILURE_CATEGORY_RUNNER_ERROR and is_out_of_memory(message):
        return OUT_OF_MEMORY
    return category


def cause_label(key: Optional[str]) -> str:
    """Return the readable label of a refined cause key."""
    if key == OUT_OF_MEMORY:
        return "Out of memory"
    return LIMIT_LABELS.get(key or "") or failure_category_label(key)


def _number(text: str) -> int | float | None:
    try:
        value = float(text.rstrip(".,").replace(",", ""))
    except ValueError:
        return None
    return int(value) if value.is_integer() else value


def describe_limit(
    category: Optional[str], message: Optional[str]
) -> Optional[dict[str, Any]]:
    """Describe the limit behind a failed run, for the page that offers a fix.

    Args:
        category: The stored ``failure_category``.
        message: The stored ``error_message``.

    Returns:
        ``key``, ``label``, the ``setting`` on the flow that holds it (None
        when it is not a setting of the flow), the ``allowed`` value the run
        had (None when not recorded) and whether that value was the
        ``instance_default``. None when no limit was involved.
    """
    key = cause_key(category, message)
    if key not in LIMIT_LABELS and key != FAILURE_CATEGORY_TIMEOUT:
        return None
    text = message or ""
    allowed: int | float | None = None
    if key == FAILURE_CATEGORY_TIMEOUT:
        found = _SECONDS.search(text)
        allowed = int(found[2] or found[1]) if found else None
        # The rest of a parked run's budget is not the value to raise.
        if "the remainder of this flow" in text:
            allowed = None
    elif key in LIMIT_SETTINGS:
        found = _ALLOWED[0].search(text) or _ALLOWED[1].search(text)
        allowed = _number(found[1]) if found else None
    return {
        "key": key,
        "label": cause_label(key),
        "setting": LIMIT_SETTINGS.get(key or ""),
        "allowed": allowed,
        "instance_default": bool(_INSTANCE_DEFAULT.search(text)),
    }


def denied_by(details: Mapping[str, Any]) -> str:
    """Say why the gateway refused one model request.

    ``budget_denied`` is the only denial the audit log knows, so a model that
    is not on an agent's list carries it too.

    Args:
        details: ``error_type`` and ``error_detail`` of the audit record.

    Returns:
        ``model_not_allowed`` or a limit key.
    """
    from preloop.services.model_allowlist import (
        MODEL_NOT_ALLOWED_ERROR_CODE,
        is_model_not_allowed_detail,
    )

    detail = details.get("error_detail")
    if details.get(
        "error_type"
    ) == MODEL_NOT_ALLOWED_ERROR_CODE or is_model_not_allowed_detail(detail):
        return MODEL_NOT_ALLOWED_ERROR_CODE
    return limit_of_message(detail)
