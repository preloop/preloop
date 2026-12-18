"""Per-reader visibility of the work and spend shown with an agent."""

from dataclasses import dataclass
from typing import Any
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy.orm import Session

from preloop.models import crud, models
from preloop.plugins.account_hooks import (
    VISIBLE_MANAGED_AGENT,
    AuthorizationContext,
    authorize,
    filter_viewable,
)
from preloop.schemas.gateway_usage import ManagedAgentSummary
from preloop.schemas.resource_share import SharedResourceRead
from preloop.services.member_scope import own_work_user_id
from preloop.utils import permissions


def agent_fact_allowed(db: Session, user: models.User, permission: str) -> bool:
    """Apply both the active role union and the account's endpoint restrictions."""
    context = AuthorizationContext(account_id=user.account_id, db=db, user=user)
    return (
        user.is_active
        and permissions.user_holds_permission(db, user, permission)
        and authorize(context, permission).allowed
    )


def require_agent_reader(db: Session, user: models.User, account_id: UUID) -> None:
    """Check current membership and the agent grant in addition to the route gate."""
    if (
        not isinstance(user, models.User)
        or user.account_id != account_id
        or not user.is_active
        or not crud.crud_managed_agent.active_reader(db, user=user)
        or not permissions.user_holds_permission(db, user, "view_agents")
    ):
        raise HTTPException(403, "Agent access unavailable")


@dataclass(frozen=True)
class AgentAccess:
    """Permissions common to one request, scoped again for each agent owner."""

    own: UUID | None
    cost: bool
    sessions: bool

    @classmethod
    def for_reader(
        cls, db: Session, user: models.User, *, include_sessions: bool = False
    ) -> "AgentAccess":
        """Resolve grants once per response, including inherited team grants."""
        return cls(
            own=own_work_user_id(db, user),
            cost=agent_fact_allowed(db, user, "view_cost"),
            sessions=include_sessions
            and agent_fact_allowed(db, user, "view_runtime_sessions"),
        )

    def in_scope(self, owner_id: object) -> bool:
        """Only a matching owner can satisfy an own-work restriction."""
        return self.own is None or str(self.own) == str(owner_id)

    def list_item(
        self, row: dict[str, Any]
    ) -> SharedResourceRead | ManagedAgentSummary:
        """Shared agents have a closed public shape and no model tariff."""
        if row.get("is_shared") is True:
            return SharedResourceRead.model_validate({**row, "price": None})
        return ManagedAgentSummary.model_validate(self.summary(row))

    def summary(self, row: dict[str, Any]) -> dict[str, Any]:
        """Retain ordinary counts, distinguishing withheld spend from unknown cost."""
        if (
            self.cost
            and self.in_scope(row.get("owner_user_id"))
            and not row.get("cost_withheld")
        ):
            return row
        return {
            **row,
            "estimated_cost": None,
            "cost_unpriced_requests": None,
            "subscription_usage": None,
            "subscription_usage_computed": False,
            "cost_withheld": True,
        }


def agent_write_summary(
    db: Session, user: models.User, row: dict[str, Any]
) -> dict[str, Any]:
    """Project a write receipt without treating management as a read grant.

    Args:
        db: Session for the response read.
        user: Actor who completed the operation.
        row: Account-scoped summary after the operation.

    Returns:
        Agent metadata with spend limited to authorized readers.
    """
    if (
        crud.crud_managed_agent.active_reader(db, user=user)
        and agent_fact_allowed(db, user, "view_agents")
        and filter_viewable(db, user, VISIBLE_MANAGED_AGENT, [row])
    ):
        return AgentAccess.for_reader(db, user).summary(row)
    return AgentAccess(own=None, cost=False, sessions=False).summary(row)
