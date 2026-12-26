"""Decide whether a workspace may start before the person sends a message.

Pre-starting only moves a wait to a moment nobody is waiting. It must never take
capacity a real run needs, so every rule here is stricter than the rules for a
Send, which are unchanged.
"""

from uuid import UUID

from preloop.config import settings
from preloop.models.crud import crud_account, crud_flow_execution, flow_conversation
from preloop.services.execution_concurrency import account_running_cap
from preloop.services.flow_execution_dispatcher import claim_stale_after_seconds
from sqlalchemy.orm import Session

#: Slots of one worker that pre-started workspaces leave free for real runs.
FREE_WORKER_SLOTS = 2


def has_room(db: Session, account_id: UUID) -> bool:
    """Check that a pre-started workspace leaves room for real runs.

    Args:
        db: Database session.
        account_id: The account that would own the workspace.

    Returns:
        True when the account keeps a free slot after this one, one worker's
        worth of capacity keeps ``FREE_WORKER_SLOTS`` and fewer than the
        allowed number of unused workspaces wait on this deployment.
    """
    running = crud_flow_execution.count_admitted_by_account(
        db, stale_after_seconds=claim_stale_after_seconds(), hosted_only=True
    )
    cap = account_running_cap(crud_account.get(db, id=account_id))
    worker = settings.flow_execution_max_inflight - FREE_WORKER_SLOTS
    return (
        running.get(account_id, 0) + 1 < cap
        and sum(running.values()) < worker
        and flow_conversation.count_warm(db) < settings.agent_warm_workspaces_max
    )
