"""Look up an owner-authorized Ask destination for an authenticated caller."""

from uuid import UUID

from sqlalchemy import String, cast, func, select
from sqlalchemy.orm import Session

from preloop.models import models

SETTING = "decide_own_asks"


def enabled_member(
    db: Session, account_id: UUID, user_id: UUID | None, agent_id: UUID | None
) -> UUID | None:
    """Check only the caller's flag, falling back to an active agent's owner.

    Args:
        db: Current approval transaction.
        account_id: Account that owns the call.
        user_id: Authenticated user, if present.
        agent_id: Authenticated managed agent, if present.

    Returns:
        The membership UUID only for a JSON boolean true.
    """
    account = models.Account
    if not user_id and agent_id:
        agent = models.ManagedAgent
        user_id = db.scalar(
            select(agent.owner_user_id).where(
                agent.id == agent_id,
                agent.account_id == account_id,
                agent.lifecycle_state == "active",
            )
        )
    if not user_id:
        return None
    flag = func.json_extract_path(
        account.meta_data, "subject_governance", "members", str(user_id), SETTING
    )
    enabled = db.scalar(select(cast(flag, String)).where(account.id == account_id))
    return user_id if enabled == "true" else None
