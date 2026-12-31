"""Shared membership, tool selection and declined access request setup."""

from uuid import uuid4

from sqlalchemy.orm import Session

from preloop.models import crud, models
from preloop.models.crud import CRUDBase, tool_sets
from tests.api.console_inbox_support import request, workflow
from tests.api.test_tool_sets import server

# Keep the access request paths exercised through HTTP visible to the
# two-hop CI selector for suites that share this setup.
HTTP_DEPENDENCIES = (
    "preloop.api.endpoints.access_requests",
    "preloop.models.crud.access_directory",
    "preloop.models.crud.access_request",
    "preloop.models.crud.console_preference",
)


def selection(db: Session, user: models.User, name: str) -> models.ToolSet:
    """Save an editable selection with built-ins off."""
    return tool_sets.save(
        db,
        user.account_id,
        user.id,
        None,
        name=name,
        slug=name,
        description="",
        enabled=True,
        include_builtins=False,
        members=set(),
    )


def member(db: Session, owner: models.User) -> models.User:
    """An active independent membership in this account."""
    name = f"member-{uuid4().hex[:8]}"
    return crud.crud_user.create(
        db,
        obj_in=dict(
            username=name,
            email=f"{name}@example.com",
            account_id=owner.account_id,
            is_active=True,
            user_source="local",
            email_verified=True,
        ),
    )


def refusal(db: Session, owner: models.User) -> models.ApprovalRequest:
    """Use a real prefixed upstream tool and a server-stamped requester."""
    route = server(db, owner)
    config = CRUDBase(models.ToolConfiguration).create(
        db,
        obj_in={
            "account_id": owner.account_id,
            "tool_name": "desk_read",
            "tool_source": "mcp",
            "upstream_name": "read",
            "mcp_server_id": route.id,
            "is_enabled": True,
        },
        commit=False,
    )
    return request(
        db,
        owner,
        workflow(db, owner),
        status="declined",
        tool_name="desk_read",
        tool_configuration_id=config.id,
        rule_context={"requester_user_id": str(owner.id)},
    )
