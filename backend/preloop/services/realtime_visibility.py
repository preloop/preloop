"""Resolve realtime recipients independently of event payloads."""

import logging
from uuid import UUID

from preloop.models.crud import realtime_visibility
from preloop.services.db_executor import run_db_async

logger = logging.getLogger(__name__)


async def execution_scope(execution_id: UUID) -> tuple[UUID, UUID] | None:
    """Resolve a live delivery scope without holding up durable log storage."""
    try:
        return await run_db_async(
            lambda db: realtime_visibility.execution_scope(db, execution_id)
        )
    except Exception:
        logger.warning("Execution event scope unavailable")
        return None


async def log_visible(data: dict, account_id: str | None) -> bool:
    """Verify one log against its execution before any account fan-out."""
    if not account_id or data.get("account_id") != account_id:
        return False
    try:
        execution_id = UUID(str(data.get("execution_id")))
    except ValueError:
        return False
    scope = await execution_scope(execution_id)
    return bool(
        scope and str(scope[0]) == account_id and str(scope[1]) == data.get("flow_id")
    )
