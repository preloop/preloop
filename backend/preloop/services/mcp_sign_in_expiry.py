"""Record upstream MCP sign-ins that the provider never sent back.

An abandoned sign-in makes no further request, so without this pass its expiry
would only be recorded when somebody else signs in. Workers skip rows another
one holds, so every API replica can run it.
"""

from __future__ import annotations

import asyncio
import logging

from preloop.models.crud.upstream_mcp_oauth import crud_upstream_mcp_oauth
from preloop.models.db.session import get_db_session
from preloop.services.service_roles import background_passes_allowed

logger = logging.getLogger(__name__)

DEFAULT_INTERVAL_SECONDS = 60


def run_mcp_sign_in_expiry_once() -> int:
    """Audit and remove expired sign-ins in one session.

    Returns:
        How many sign-ins expired.
    """
    sessions = get_db_session()
    db = next(sessions)
    try:
        expired = int(crud_upstream_mcp_oauth.cleanup(db))
        db.commit()
        return expired
    finally:
        sessions.close()


class MCPSignInExpirySweeper:
    """Periodic asyncio task for API processes."""

    def __init__(self, check_interval_seconds: int = DEFAULT_INTERVAL_SECONDS) -> None:
        self.check_interval = check_interval_seconds
        self._task: asyncio.Task[None] | None = None

    async def start(self) -> None:
        """Start the background task, unless this role must not sweep."""
        if self._task is None and background_passes_allowed():
            self._task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        """Stop the background task."""
        if self._task is None:
            return
        self._task.cancel()
        await asyncio.gather(self._task, return_exceptions=True)
        self._task = None

    async def _loop(self) -> None:
        while True:
            await asyncio.sleep(self.check_interval)
            try:
                await asyncio.to_thread(run_mcp_sign_in_expiry_once)
            except Exception as error:
                logger.error("MCP sign-in expiry pass failed: %s", type(error).__name__)


_sweeper: MCPSignInExpirySweeper | None = None


def get_mcp_sign_in_expiry_sweeper() -> MCPSignInExpirySweeper:
    """Process-wide sweeper instance."""
    global _sweeper
    if _sweeper is None:
        _sweeper = MCPSignInExpirySweeper()
    return _sweeper
