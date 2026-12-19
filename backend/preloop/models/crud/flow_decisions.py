"""Common visibility predicate for flow decisions and their execution evidence."""

from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session, load_only

from preloop.models import models
from preloop.plugins import account_hooks
from preloop.services import member_scope


def visible_ids(db: Session, user: models.User, *, governed: bool = False) -> Any:
    """Return a scoped SQL subquery, intersected with any resource authorizer.

    Args:
        db: Request session.
        user: Effective viewer.
        governed: Consider only participating flows.

    Returns:
        Flow ids for both the page and its independent count.
    """
    flow = models.Flow
    predicates = [flow.account_id == user.account_id, flow.builtin_agent.is_(False)]
    if governed:
        predicates.extend(
            [flow.is_preset.is_(False), flow.precheck["governor"].astext == "obey"]
        )
    if owner := member_scope.own_work_user_id(db, user):
        predicates.append(flow.created_by_user_id == owner)
    if account_hooks.get_authorizer() is not None:
        ids: list[UUID] = []
        fields: tuple[Any, ...] = (
            flow.id,
            flow.account_id,
            flow.created_by_user_id,
            flow.name,
        )
        resources = db.scalars(
            select(flow)
            .where(*predicates)
            .options(load_only(*fields))
            .execution_options(yield_per=250)
        )
        for batch in resources.partitions():
            ids.extend(
                f.id
                for f in account_hooks.filter_viewable(
                    db, user, account_hooks.VISIBLE_FLOW, batch
                )
            )
        predicates.append(flow.id.in_(ids))
    return select(flow.id).where(*predicates).correlate(None)


def require_current_permission(db: Session, user: models.User, permission: str) -> None:
    """Recheck the active account membership after waiting for a write lock."""
    from fastapi import HTTPException
    from preloop.utils.permissions import user_holds_permission

    # Do not reuse the identity map for privileges or account ownership.
    active = db.execute(
        select(models.User.is_superuser, models.Account.primary_user_id)
        .join(models.Account, models.Account.id == models.User.account_id)
        .where(
            models.User.id == user.id,
            models.User.account_id == user.account_id,
            models.User.is_active.is_(True),
        )
    ).first()
    context = account_hooks.AuthorizationContext(
        account_id=user.account_id, db=db, user=user
    )
    if (
        not active
        or not (
            active.is_superuser
            or active.primary_user_id == user.id
            or user_holds_permission(db, user, permission)
        )
        or not account_hooks.authorize(context, permission).allowed
    ):
        raise HTTPException(403, "Permission to change flows is required")
