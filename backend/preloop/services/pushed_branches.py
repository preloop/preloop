"""Link an interactive session to the pull request of the branch it pushed.

A native ``git push`` seen by the permission hook queues one row with the
repository remote and the branch.
"""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime

from sqlalchemy.orm import Session

from preloop.models.crud import pushed_branch
from preloop.services.fleet_work_refs import PushedRef

logger = logging.getLogger(__name__)


def record_push(
    db: Session,
    *,
    account_id: uuid.UUID,
    runtime_session_id: uuid.UUID,
    activity_id: uuid.UUID,
    push: PushedRef,
) -> None:
    """Queue one recorded push; a failure is logged and never raised."""
    try:
        pushed_branch.record(
            db,
            account_id=account_id,
            runtime_session_id=runtime_session_id,
            activity_id=activity_id,
            host=push.host,
            repo=push.repo,
            branch=push.branch,
            now=datetime.now(UTC),
        )
    except Exception as error:  # noqa: BLE001 - never fails the decided call
        db.rollback()
        logger.warning("Queueing a pushed branch failed: %s", type(error).__name__)
