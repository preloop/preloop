"""Scope checks for realtime delivery, independent of persistence."""

import logging
from uuid import UUID

from preloop.models.crud import realtime_visibility as visibility
from preloop.services import db_executor

logger = logging.getLogger(__name__)


async def execution_scope(execution_id: str) -> tuple[str, str] | None:
    """Resolve the current account and flow off the event loop, failing closed."""
    try:
        run_id = UUID(execution_id)
        return await db_executor.run_db_async(
            lambda db: visibility.execution_scope(db, run_id)
        )
    except Exception as exc:
        logger.warning("Cannot scope execution event: %s", type(exc).__name__)
        return None
