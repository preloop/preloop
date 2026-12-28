"""Close what an ended session was still asking.

The permission hook of a coding agent ends with its process. Nobody can use a
decision on its call any more, so the request expires with the reason "the
session ended" instead of waiting for a person until its deadline.
"""

import logging
from typing import Any

from preloop.config import settings
from preloop.models.crud.session_end_approvals import left_by_ended_session
from preloop.models.db.session import get_async_db_session
from preloop.services import continuation
from preloop.services.approval_service import ApprovalService
from preloop.utils.approval_closure import SESSION_ENDED, SESSION_ENDED_DETAIL

logger = logging.getLogger(__name__)


async def close_left_approvals(
    *, account_id: Any = None, runtime_session_id: Any = None
) -> int:
    """Expire the calls that ended sessions left behind.

    The end of a session never fails because of this. What one call misses,
    the regular expiry sweep closes.

    Args:
        account_id: Only this account.
        runtime_session_id: Only this session and its in-process subagents.

    Returns:
        How many requests were closed.
    """
    closed = 0
    try:
        async with get_async_db_session() as db:
            ids = await db.run_sync(
                lambda sync_db: left_by_ended_session(
                    sync_db,
                    account_id=account_id,
                    runtime_session_id=runtime_session_id,
                    # A decision that can resume the session, or start a new
                    # one in its place, is still worth taking.
                    usable_after_end=continuation.usable_after_end,
                )
            )
        for request_id in ids:
            async with get_async_db_session() as db:
                updated = await ApprovalService(
                    db, settings.preloop_url
                ).expire_request(
                    request_id,
                    reason=SESSION_ENDED,
                    detail=SESSION_ENDED_DETAIL,
                    closed_as=SESSION_ENDED,
                )
                closed += updated is not None and updated.status == "expired"
    except Exception as error:
        logger.warning(
            "Could not close the approvals of an ended session: %s",
            type(error).__name__,
        )
    return closed
