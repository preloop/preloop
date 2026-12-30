"""Shared fixtures and page readers for routed Inbox tests."""

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import CRUDBase
from preloop.models.crud import console_inbox as crud

# Keep the Inbox integration dependencies visible to CI for suites that
# exercise these paths through HTTP or shared fixtures.
HTTP_DEPENDENCIES = (
    "preloop.api.endpoints.console_inbox",
    "preloop.services.sensitive_data.reference",
    "preloop.plugins.account_hooks",
    "preloop.models.schemas",
    "preloop.services.member_scope",
)

INBOX = "/api/v1/console/inbox"
COUNT = "/api/v1/console/inbox/count"
EVERYTHING = crud.InboxAccess(
    view_approvals=True,
    decide_approvals=True,
    manage_agents=True,
    view_flows=True,
    view_cost=True,
    manage_budgets=True,
)


def workflow(
    db: Session,
    user: models.User,
    *,
    users: list[Any] | None = None,
    teams: list[Any] | None = None,
) -> models.ApprovalWorkflow:
    """Add an approval workflow routed to the given people or teams."""
    return CRUDBase(models.ApprovalWorkflow).create(
        db,
        obj_in={
            "account_id": user.account_id,
            "name": f"Refunds {uuid4().hex[:6]}",
            "approval_type": "standard",
            "approver_user_ids": users,
            "approver_team_ids": teams,
        },
        commit=False,
    )


def request(
    db: Session,
    user: models.User,
    flow: models.ApprovalWorkflow,
    *,
    expires_in: timedelta | None = timedelta(minutes=10),
    requested_ago: timedelta = timedelta(minutes=1),
    **values: Any,
) -> models.ApprovalRequest:
    """Add one held call with complete arguments."""
    now = utcnow()
    fields: dict[str, Any] = {
        "tool_name": "stripe_create_refund",
        "tool_args": {"amount": 24000, "currency": "gbp", "customer": "cus_example"},
        "managed_agent_name": "Example agent",
        "requested_at": now - requested_ago,
        "expires_at": None if expires_in is None else now + expires_in,
        "approval_token": uuid4().hex,
        **values,
    }
    return CRUDBase(models.ApprovalRequest).create(
        db,
        obj_in={
            "account_id": user.account_id,
            "approval_workflow_id": flow.id,
            "execution_id": uuid4().hex,
            **fields,
        },
        commit=False,
    )


def utcnow() -> datetime:
    """Naive UTC, as approval timestamps are stored."""
    return datetime.now(UTC).replace(tzinfo=None)


def page(db: Session, user: models.User, **kwargs: Any) -> list[dict[str, Any]]:
    """Read one page with full access unless told otherwise."""
    access = kwargs.pop("access", EVERYTHING)
    items, _ = crud.read_page(db, user, access, **kwargs)
    return items


def ids(items: list[dict[str, Any]]) -> list[str]:
    """The request ids of approval rows, in order."""
    return [i["evidence"]["request_id"] for i in items if "request_id" in i["evidence"]]


def person(db: Session, user: models.User, name: str) -> models.User:
    """Add another member of the same account with a display name."""
    handle = uuid4().hex[:8]
    return CRUDBase(models.User).create(
        db,
        obj_in={
            "account_id": user.account_id,
            "username": f"member-{handle}",
            "email": f"member-{handle}@example.com",
            "full_name": name,
        },
        commit=False,
    )
