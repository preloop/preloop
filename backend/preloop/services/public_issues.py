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


async def refresh(client: httpx.AsyncClient | None = None) -> int | None:
    """Replace the copy with the current open issue titles.

    A failed or incomplete read keeps the earlier copy.

    Args:
        client: An HTTP client, for tests.

    Returns:
        The number of titles stored, or None when nothing was replaced.
    """
    if not enabled():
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
