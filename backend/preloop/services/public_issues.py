"""A local copy of the open issue titles of the public Preloop repository.

Searching the copy tells a person that something was already asked for,
without sending their words anywhere. The copy is one bulk read of public
data on a timer. The request carries no account, person or search term.
"""

import logging
import os
from datetime import UTC, datetime
from typing import Any

import httpx
from sqlalchemy.orm import Session

from preloop.models.crud import agent_guide
from preloop.services import builtin_conversation, instance_service
from preloop.services.contribution_publisher import REPOSITORY
from preloop.services.db_executor import run_db_async

logger = logging.getLogger(__name__)

URL = f"https://api.github.com/repos/{REPOSITORY}/issues"
MAX_PAGES = 10
PER_PAGE = 100
SWITCH = "PRELOOP_AGENT_PUBLIC_ISSUES"


def enabled() -> bool:
    """Whether this installation keeps a copy.

    Only where the agent is on. The operator's switch decides. Without it, an
    installation that turned telemetry off makes no such request either.
    """
    if not builtin_conversation.instance_enabled():
        return False
    chosen = os.getenv(SWITCH, "").strip().lower()
    if chosen:
        return chosen in {"true", "1", "on", "yes"}
    return not instance_service.is_telemetry_disabled()


def _off_reason() -> str | None:
    """Say why this process keeps no copy, or nothing when it does."""
    if enabled():
        return None
    if not builtin_conversation.instance_enabled():
        return "the Preloop agent is switched off in this process"
    if os.getenv(SWITCH, "").strip():
        return f"{SWITCH} switches it off"
    return "telemetry is switched off"


_reported: set[str] = set()


def _report(reason: str) -> None:
    """Write one fault to the operator's log, once per process and reason."""
    if reason in _reported:
        return
    _reported.add(reason)
    logger.error(
        "The Preloop agent has no list of public issues, so it cannot say what "
        "was already asked for. Reason: %s",
        reason,
    )


def report_missing() -> None:
    """Report that a person was just told the list is not there.

    An operator who switched the list off, or telemetry with it, chose that:
    it is no fault. Everything else is.
    """
    if enabled():
        _report(
            "no copy was stored yet. The scheduler or the worker did not run the "
            "refresh. Check that both have the same settings as the API and that "
            "they reach api.github.com"
        )


def report_unscheduled(db: Session) -> None:
    """Report from a scheduler that leaves the refresh out by mistake.

    The API can have the agent on while the scheduler was started without the
    setting. An account that has the agent shows that.

    Args:
        db: A session to look for such an account with.
    """
    reason = _off_reason()
    if (
        reason
        and not builtin_conversation.instance_enabled()
        and agent_guide.agent_in_use(db)
    ):
        _report(reason + ", but accounts use the agent")


async def refresh(client: httpx.AsyncClient | None = None) -> int | None:
    """Replace the copy with the current open issue titles.

    A failed or incomplete read keeps the earlier copy.

    Args:
        client: An HTTP client, for tests.

    Returns:
        The number of titles stored, or None when nothing was replaced.
    """
    if not enabled():
        await run_db_async(report_unscheduled)
        return None
    issues: list[dict[str, Any]] = []
    own = client or httpx.AsyncClient(timeout=20.0)
    try:
        for page in range(1, MAX_PAGES + 1):
            response = await own.get(
                URL,
                params={"state": "open", "per_page": PER_PAGE, "page": page},
                headers={
                    "Accept": "application/vnd.github+json",
                    "User-Agent": "preloop-public-issues",
                },
            )
            response.raise_for_status()
            rows = response.json()
            issues.extend(
                {"number": int(row["number"]), "title": str(row["title"])[:300]}
                for row in rows
                if "pull_request" not in row
            )
            if len(rows) < PER_PAGE:
                break
    except (httpx.HTTPError, KeyError, TypeError, ValueError) as exc:
        kept = await run_db_async(lambda db: agent_guide.public_issues(db, REPOSITORY))
        if kept is None or not kept.issues:
            _report(f"reading them from GitHub failed with {type(exc).__name__}")
        else:
            logger.info("Public issue titles not refreshed: %s", type(exc).__name__)
        return None
    finally:
        if client is None:
            await own.aclose()
    fetched = datetime.now(UTC)
    await run_db_async(
        lambda db: agent_guide.store_public_issues(db, REPOSITORY, issues, fetched)
    )
    return len(issues)
