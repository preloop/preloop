"""What an account refuses stays refused in the new console, whatever a role grants."""

from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from preloop.api.auth import get_current_active_user
from preloop.api.endpoints import flow_conversations, retention
from preloop.models import models
from preloop.models.crud import (
    console_preference,
    crud_account,
    crud_flow,
    crud_role,
    crud_runtime_session,
    crud_user,
    crud_user_role,
    tool_sets,
)
from preloop.plugins import account_hooks
from preloop.services import builtin_conversation, harness_inventory, member_scope
from preloop.services.console_rules import Routing
from preloop.utils import permissions


@pytest.fixture
def denied(db_session: Session, test_user: models.User) -> Iterator[set[str]]:
    """Refuse named permissions for the account, whatever a role grants."""
    names: set[str] = set()

    def authorize(
        ctx: account_hooks.AuthorizationContext, action: str, resource: Any
    ) -> account_hooks.Decision:
        if action not in names:
            return account_hooks.ALLOW
        assert ctx.account_id == test_user.account_id
        return account_hooks.Decision("deny")

    previous = account_hooks.get_authorizer()
    account_hooks.register_authorizer(authorize)
    try:
        yield names
    finally:
        account_hooks.register_authorizer(previous)


@pytest.fixture
def member(
    app: FastAPI,
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> models.User:
    """Someone in the new console whose role grants every permission."""
    for module in (permissions, member_scope):
        monkeypatch.setattr(module, "members_have_full_access", lambda: False)
    user = crud_user.create(
        db_session,
        obj_in={
            "account_id": test_user.account_id,
            "username": "holds-everything",
            "email": "holds-everything@example.com",
        },
    )
    role = crud_role.create(
        db_session, obj_in={"name": "Everything", "account_id": user.account_id}
    )
    for grant in db_session.scalars(
        select(models.Permission).where(models.Permission.is_active)
    ):
        crud_role.assign_permission(db_session, role_id=role.id, permission_id=grant.id)
    crud_user_role.assign_role(db_session, user_id=user.id, role_id=role.id)
    console_preference.update(
        db_session,
        user,
        revision=console_preference.get(db_session, user).revision,
        changes={"new_console": True},
    )
    app.dependency_overrides[get_current_active_user] = lambda: user
    return user


PERIOD = {"start": "2026-12-01T00:00:00Z", "end": "2026-12-02T00:00:00Z"}


@pytest.mark.parametrize(
    "method,path,body,permission",
    [
        ("GET", "/audit-logs/grouped", None, "view_audit_logs"),
        ("POST", "/audit-logs/events/page", PERIOD, "view_audit_logs"),
        ("POST", "/audit-logs/events/count", PERIOD, "view_audit_logs"),
        ("GET", "/audit-logs/events/group?reference=x", None, "view_audit_logs"),
        ("POST", "/artifacts/records/page", {}, "view_runtime_sessions"),
        ("GET", "/retention/holds/count", None, retention.VIEW_PERMISSION),
        (
            "POST",
            "/retention/purge-preview",
            {"classes": {}},
            retention.VIEW_PERMISSION,
        ),
        ("GET", "/agents/discovery-rule", None, "manage_agents"),
        ("GET", "/agents/discovery-summary", None, "view_agents"),
        ("GET", "/compliance-checks", None, "view_agents"),
        ("GET", "/compliance-checks", None, "view_policies"),
        ("GET", "/console/rules/index", None, "view_policies"),
        ("GET", "/console/rules/directory?kind=workflows", None, "view_approvals"),
        ("GET", "/console/rules/directory?kind=members", None, "view_users"),
        ("GET", "/console/rules/directory?kind=members", None, "manage_account"),
    ],
)
def test_account_refusal_beats_the_role_on_new_console_pages(
    client: TestClient,
    member: models.User,
    denied: set[str],
    method: str,
    path: str,
    body: dict[str, Any] | None,
    permission: str,
) -> None:
    """The role grants the page, then the account refuses it."""
    url = "/api/v1" + path
    before = client.request(method, url, json=body)
    assert before.status_code in (200, 404), before.text
    denied.add(permission)
    assert client.request(method, url, json=body).status_code == 403


def test_rule_routing_hides_what_the_account_refuses(
    db_session: Session, member: models.User, denied: set[str]
) -> None:
    """Reviewer names and rule labels need more than the role grant."""
    account = crud_account.get(db_session, id=member.account_id)
    routing = Routing(db_session, member, account)
    assert routing.named and routing.show_rules
    for permission in ("view_users", "view_policies", "view_tools"):
        denied.clear()
        denied.add(permission)
        routing = Routing(db_session, member, account)
        assert routing.named is (permission != "view_users"), permission
        assert routing.show_rules is (permission == "view_users"), permission


@pytest.mark.parametrize(
    "check,permission",
    [
        (tool_sets.can_manage, "manage_account"),
        (member_scope.can_manage_any_agent, "manage_agents"),
        (member_scope.can_view_others_work, "view_others_work"),
    ],
)
def test_shared_rights_follow_the_account_refusal(
    db_session: Session,
    member: models.User,
    denied: set[str],
    check: Callable[[Session, models.User], bool],
    permission: str,
) -> None:
    """Rights over other people's agents and work are refused for everybody."""
    account = crud_account.get(db_session, id=member.account_id)
    account.members_view_others_work = False
    db_session.flush()
    assert check(db_session, member) is True
    denied.add(permission)
    assert check(db_session, member) is False


@pytest.fixture(params=["primary", "superuser", "full_access"])
def unrestricted(
    request: pytest.FixtureRequest,
    db_session: Session,
    member: models.User,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> models.User:
    """Each caller whom member rules never restrict, holding no role."""
    if request.param == "primary":
        account = crud_account.get(db_session, id=member.account_id)
        account.primary_user_id = test_user.id
        test_user.is_superuser = False
        db_session.flush()
        return test_user
    user = crud_user.create(
        db_session,
        obj_in={
            "account_id": member.account_id,
            "username": "no-role",
            "email": "no-role@example.com",
            "is_superuser": request.param == "superuser",
        },
    )
    if request.param == "full_access":
        for module in (permissions, member_scope):
            monkeypatch.setattr(module, "members_have_full_access", lambda: True)
    return user


@pytest.mark.parametrize(
    "check,permission",
    [
        (member_scope.can_manage_any_agent, "manage_agents"),
        (member_scope.can_view_others_work, "view_others_work"),
        (harness_inventory.viewer_is_account_admin, "manage_account"),
    ],
)
def test_account_refusal_beats_the_unrestricted_callers(
    db_session: Session,
    unrestricted: models.User,
    denied: set[str],
    check: Callable[[Session, models.User], bool],
    permission: str,
) -> None:
    """A primary user, a superuser and full access are no way around it."""
    assert check(db_session, unrestricted) is True
    denied.add(permission)
    assert check(db_session, unrestricted) is False
    account_hooks.register_authorizer(None)
    assert check(db_session, unrestricted) is True


def test_account_refusal_hides_other_peoples_sessions_from_everybody(
    db_session: Session, unrestricted: models.User, member: models.User
) -> None:
    """Both the guard and the route wrapper ask, and only with an authorizer."""
    asked: list[str] = []

    def refuse(
        ctx: account_hooks.AuthorizationContext, action: str, resource: Any
    ) -> account_hooks.Decision:
        asked.append(action)
        return account_hooks.Decision("deny")

    session = crud_runtime_session.upsert_by_source(
        db_session,
        account_id=member.account_id,
        session_source_type="claude_code",
        session_source_id="example",
        last_activity_at=datetime.now(UTC),
    )
    request = {
        "current_user": unrestricted,
        "db": db_session,
        "runtime_session_id": session.id,
    }
    permissions._check_member_scope(request)
    previous = account_hooks.get_authorizer()
    account_hooks.register_authorizer(refuse)
    try:
        for check in (
            lambda: permissions._check_member_scope(request),
            lambda: member_scope.ensure_session_visible(
                db_session, unrestricted, session.id
            ),
        ):
            with pytest.raises(HTTPException) as hidden:
                check()
            assert hidden.value.status_code == 404
    finally:
        account_hooks.register_authorizer(previous)
    assert set(asked) == {"view_others_work"}


def test_many_agents_are_checked_with_one_question(
    db_session: Session,
    unrestricted: models.User,
    denied: set[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A bulk action asks the account once, not once for each agent."""
    asked: list[str] = []
    inner = member_scope.authorize

    def count(ctx: Any, action: str, resource: Any = None) -> account_hooks.Decision:
        asked.append(action)
        return inner(ctx, action, resource)

    monkeypatch.setattr(member_scope, "authorize", count)
    member_scope.ensure_can_manage_agents(
        db_session, unrestricted, [uuid4() for _ in range(5)]
    )
    assert asked == ["manage_agents"]


def test_built_in_agent_follows_the_account_refusal(
    db_session: Session,
    member: models.User,
    denied: set[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Neither its model nor its threads appear once the account refuses them."""
    monkeypatch.setattr(builtin_conversation, "instance_enabled", lambda: True)
    monkeypatch.setattr(builtin_conversation, "rollout", lambda *_: True)
    monkeypatch.setattr(builtin_conversation, "personal", lambda *_: True)
    flow = models.Flow(account_id=member.account_id, builtin_agent=True, name="Agent")
    monkeypatch.setattr(crud_flow, "get", lambda *_, **__: flow)
    assert flow_conversations.visible_flow(db_session, member, uuid4()) is flow
    assert builtin_conversation.default_model(db_session, member)[1] != "inaccessible"
    denied.update(("view_runtime_sessions", "view_ai_models"))
    with pytest.raises(HTTPException) as refused:
        flow_conversations.visible_flow(db_session, member, uuid4())
    assert refused.value.status_code == 404
    assert builtin_conversation.default_model(db_session, member) == (
        None,
        "inaccessible",
    )
