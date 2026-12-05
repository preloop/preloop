"""Human items ("Needs you"): questions with a kind, urgency and due date.

An ``ask_user`` question filed by an account with
``meta_data.human_items_enabled`` becomes a human item: it carries a kind
(``decide``, ``act`` or ``provide``), a declared urgency, an optional due
date, the repository it came from and a declared continuation. It is still an
``ApprovalRequest`` row and still follows its approval workflow exactly; the
item columns only add what the "Needs you" list, the CLI bridge and answer
delivery need. An account without the flag sees today's behaviour unchanged.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Optional

#: Per-account switch, read from ``Account.meta_data``.
FLAG_KEY = "human_items_enabled"
#: Set to False by a person to stop defaults being applied at the due date.
AUTO_DEFAULTS_KEY = "human_items_auto_defaults"
#: Set to False by a person to refuse every terminal (CLI dialog) answer.
TERMINAL_ANSWERS_KEY = "human_items_terminal_answers"

ITEM_KINDS = ("decide", "act", "provide")
URGENCIES = ("now", "today", "whenever")
CONTINUATION_MODES = ("waiting", "resume", "record")
ANSWERED_VIA = ("console", "mobile", "slack", "email", "cli", "terminal", "default")

#: A waiter that read the item this recently is still at the terminal.
WAITING_SIGNAL_SECONDS = 45


def _utcnow() -> datetime:
    """Naive UTC now, the convention of the ``approval_request`` table."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _naive(value: datetime) -> datetime:
    if value.tzinfo is not None:
        return value.astimezone(timezone.utc).replace(tzinfo=None)
    return value


def account_flag(meta_data: Any, key: str = FLAG_KEY, default: bool = False) -> bool:
    """Read one boolean human-items switch from ``Account.meta_data``."""
    if not isinstance(meta_data, dict):
        return default
    value = meta_data.get(key, default)
    return value if isinstance(value, bool) else default


def effective_urgency(
    item_kind: Optional[str],
    last_polled_at: Optional[datetime],
    declared: Optional[str] = None,
    *,
    now: Optional[datetime] = None,
) -> Optional[str]:
    """The urgency the console should draw for an item.

    ``now`` is never taken on the agent's word: it holds only while a waiter
    (the CLI bridge or the server-side wait loop) read the item in the last
    45 seconds. Otherwise the item is ``today``, or ``whenever`` when the
    agent declared that.

    Args:
        item_kind: The row's kind; None for approvals and legacy rows.
        last_polled_at: Last token-bearing read, naive UTC.
        declared: The urgency the agent declared.
        now: Reference time, for tests.

    Returns:
        ``now``, ``today`` or ``whenever``; None when the row is not an item.
    """
    if item_kind is None:
        return None
    reference = now or _utcnow()
    if last_polled_at is not None and reference - _naive(last_polled_at) < timedelta(
        seconds=WAITING_SIGNAL_SECONDS
    ):
        return "now"
    return "whenever" if declared == "whenever" else "today"
