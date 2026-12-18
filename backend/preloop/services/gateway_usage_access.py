"""Reader checks shared by account gateway usage and cost summaries."""

from fastapi import HTTPException
from sqlalchemy.orm import Session

from preloop.models import crud, models
from preloop.models.crud.api_usage import ModelSessionScope
from preloop.services.agent_visibility import agent_fact_allowed
from preloop.services.member_scope import own_work_user_id
from preloop.utils.permissions import ensure_permission_in_oss


def gateway_usage_scope(
    db: Session,
    account: models.Account,
    user: models.User,
    *,
    include_sessions: bool,
) -> ModelSessionScope | None:
    """Check spend access and resolve the independent boundary for linked work.

    Args:
        db: Request database session.
        account: Account selected for the report.
        user: Authenticated reader on a view_cost route.
        include_sessions: Whether the result can identify session-linked work.

    Returns:
        The linked receipt scope, or None for aggregate-only reads.

    Raises:
        HTTPException: If membership or spend access is missing.
    """
    if (
        user.account_id != account.id
        or not user.is_active
        or not crud.crud_managed_agent.active_reader(db, user=user)
    ):
        raise HTTPException(403, "Active membership required")
    ensure_permission_in_oss(db, user, "view_cost")
    if not include_sessions:
        return None
    allowed = agent_fact_allowed(db, user, "view_runtime_sessions")
    return ModelSessionScope(
        allowed=allowed, owner_user_id=own_work_user_id(db, user) if allowed else None
    )
