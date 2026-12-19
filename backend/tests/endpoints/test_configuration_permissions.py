"""Permission consistency on approval, policy, tool and MCP configuration routes."""

import asyncio
import inspect
import threading
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any
from unittest.mock import MagicMock
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from pytest_mock import MockerFixture
from sqlalchemy.orm import Session

from preloop.api.auth import get_current_active_user
from preloop.api.auth.ci import get_current_actor
from preloop.api.common import get_account_for_user
from preloop.api.endpoints import (
    account as account_api,
    approval_requests,
    audit_chain,
    event_webhooks,
    mcp_servers,
    policies,
    retention,
    tools,
)
from preloop.api.permission_dependencies import permission_routes
from preloop.config import settings
from preloop.models import crud, models
from preloop.models.db.session import get_db_session
from preloop.models.schemas.mcp_server import ReviewedMCPServerUpdate
from preloop.models.schemas.tool_configuration import ToolConfigurationCreate
from preloop.plugins import account_hooks
from preloop.utils import permissions


@dataclass(frozen=True)
class RouteCase:
    """One mounted route and its first downstream operation."""

    module: Any
    handler: str
    method: str
    path: str
    permission: str
    downstream: str
    body: dict[str, Any] | None = None


ROUTES = [
    RouteCase(
        approval_requests,
        "get_approval_request_stats",
        "GET",
        "/api/v1/approval-requests/stats",
        "view_approvals",
        "crud_approval_request.expire_stale_pending",
        None,
    ),
    RouteCase(
        approval_requests,
        "list_approval_requests",
        "GET",
        "/api/v1/approval-requests",
        "view_approvals",
        "crud_approval_request.stale_pending_cutoff",
        None,
    ),
    RouteCase(
        approval_requests,
        "get_approval_original_args",
        "GET",
        "/api/v1/approval-requests/00000000-0000-0000-0000-000000000001/original-args",
        "decide_approvals",
        "crud_approval_request.get_visible",
        None,
    ),
    RouteCase(
        approval_requests,
        "approve_request",
        "POST",
        "/api/v1/approval-requests/00000000-0000-0000-0000-000000000001/approve",
        "decide_approvals",
        "get_async_db_session",
        {"approved": True},
    ),
    RouteCase(
        approval_requests,
        "decline_request",
        "POST",
        "/api/v1/approval-requests/00000000-0000-0000-0000-000000000001/decline",
        "decide_approvals",
        "get_async_db_session",
        {"approved": False},
    ),
    RouteCase(
        approval_requests,
        "decide_request",
        "POST",
        "/api/v1/approval-requests/00000000-0000-0000-0000-000000000001/decide",
        "decide_approvals",
        "get_async_db_session",
        {"approved": True},
    ),
    RouteCase(
        approval_requests,
        "decide_requests_batch",
        "POST",
        "/api/v1/approval-requests/decide-batch",
        "decide_approvals",
        "ApprovalService",
        {"ids": ["00000000-0000-0000-0000-000000000001"], "approved": True},
    ),
    RouteCase(
        audit_chain,
        "rotate_signing_key",
        "POST",
        "/api/v1/signing/keys/rotate",
        "manage_policies",
        "record_signing.rotate_key",
        None,
    ),
    RouteCase(
        event_webhooks,
        "create_webhook_endpoint",
        "POST",
        "/api/v1/event-webhooks/endpoints",
        "manage_policies",
        "_reject_blocked_target",
        {"url": "https://example.com/hook"},
    ),
    RouteCase(
        event_webhooks,
        "update_webhook_endpoint",
        "PATCH",
        "/api/v1/event-webhooks/endpoints/00000000-0000-0000-0000-000000000001",
        "manage_policies",
        "_get_owned",
        {"description": "Updated"},
    ),
    RouteCase(
        event_webhooks,
        "delete_webhook_endpoint",
        "DELETE",
        "/api/v1/event-webhooks/endpoints/00000000-0000-0000-0000-000000000001",
        "manage_policies",
        "_get_owned",
        None,
    ),
    RouteCase(
        event_webhooks,
        "rotate_webhook_endpoint_secret",
        "POST",
        "/api/v1/event-webhooks/endpoints/00000000-0000-0000-0000-000000000001/secret/rotate",
        "manage_policies",
        "crud.crud_ci_subscription.rotate_human_secret",
        None,
    ),
    RouteCase(
        event_webhooks,
        "test_webhook_endpoint",
        "POST",
        "/api/v1/event-webhooks/endpoints/00000000-0000-0000-0000-000000000001/test",
        "manage_policies",
        "_get_owned",
        None,
    ),
    RouteCase(
        event_webhooks,
        "replay_webhook_event",
        "POST",
        "/api/v1/event-webhooks/deliveries/00000000-0000-0000-0000-000000000001/replay",
        "manage_policies",
        "outbox.replay_event",
        None,
    ),
    RouteCase(
        mcp_servers,
        "create_mcp_server",
        "POST",
        "/api/v1/mcp-servers",
        "create_mcp_servers",
        "crud_mcp_server.get_by_name",
        {"name": "Example", "url": "https://example.com/mcp"},
    ),
    RouteCase(
        mcp_servers,
        "update_mcp_server",
        "PUT",
        "/api/v1/mcp-servers/00000000-0000-0000-0000-000000000001",
        "edit_mcp_servers",
        "crud_mcp_server.get",
        {"name": "Updated"},
    ),
    RouteCase(
        mcp_servers,
        "update_reviewed_mcp_server",
        "PUT",
        "/api/v1/mcp-servers/00000000-0000-0000-0000-000000000001/reviewed",
        "edit_mcp_servers",
        "crud_mcp_server.get",
        {"expected_grant_revision": "00000000-0000-0000-0000-000000000002"},
    ),
    RouteCase(
        mcp_servers,
        "delete_mcp_server",
        "DELETE",
        "/api/v1/mcp-servers/00000000-0000-0000-0000-000000000001",
        "delete_mcp_servers",
        "crud_mcp_server.get",
        None,
    ),
    RouteCase(
        mcp_servers,
        "scan_mcp_server",
        "POST",
        "/api/v1/mcp-servers/00000000-0000-0000-0000-000000000001/scan",
        "manage_mcp_servers",
        "crud_mcp_server.get",
        None,
    ),
    RouteCase(
        policies,
        "create_model_io_rule",
        "POST",
        "/api/v1/policies/model-io-rules",
        "manage_policies",
        "upsert_model_io_rule",
        {
            "id": "notice",
            "target": "model.request",
            "conditions": [
                {"expression": "true", "condition_type": "cel", "action": "notify"}
            ],
        },
    ),
    RouteCase(
        policies,
        "update_model_io_rule",
        "PUT",
        "/api/v1/policies/model-io-rules/00000000-0000-0000-0000-000000000001",
        "manage_policies",
        "load_model_io_rules",
        {
            "id": "notice",
            "target": "model.request",
            "conditions": [
                {"expression": "true", "condition_type": "cel", "action": "notify"}
            ],
        },
    ),
    RouteCase(
        policies,
        "patch_model_io_rule",
        "PATCH",
        "/api/v1/policies/model-io-rules/00000000-0000-0000-0000-000000000001",
        "manage_policies",
        "load_model_io_rules",
        {"enabled": False},
    ),
    RouteCase(
        policies,
        "remove_model_io_rule",
        "DELETE",
        "/api/v1/policies/model-io-rules/00000000-0000-0000-0000-000000000001",
        "manage_policies",
        "delete_model_io_rule",
        None,
    ),
    RouteCase(
        policies,
        "create_policy_version",
        "POST",
        "/api/v1/policies/versions",
        "manage_policies",
        "PolicyVersionService",
        {},
    ),
    RouteCase(
        policies,
        "update_version_tag",
        "PUT",
        "/api/v1/policies/versions/00000000-0000-0000-0000-000000000001/tag",
        "manage_policies",
        "PolicyVersionService",
        {"tag": "example"},
    ),
    RouteCase(
        policies,
        "remove_version_tag",
        "DELETE",
        "/api/v1/policies/versions/00000000-0000-0000-0000-000000000001/tag",
        "manage_policies",
        "PolicyVersionService",
        None,
    ),
    RouteCase(
        policies,
        "rollback_to_version",
        "POST",
        "/api/v1/policies/versions/00000000-0000-0000-0000-000000000001/rollback",
        "manage_policies",
        "PolicyVersionService",
        {},
    ),
    RouteCase(
        policies,
        "delete_policy_version",
        "DELETE",
        "/api/v1/policies/versions/00000000-0000-0000-0000-000000000001",
        "manage_policies",
        "PolicyVersionService",
        None,
    ),
    RouteCase(
        policies,
        "prune_policy_versions",
        "POST",
        "/api/v1/policies/versions/prune",
        "manage_policies",
        "PolicyVersionService",
        {},
    ),
    RouteCase(
        retention,
        "update_retention_settings",
        "PUT",
        "/api/v1/retention/settings",
        "manage_policies",
        "retention_policy.set_retention",
        {"classes": {"audit": 365}},
    ),
    RouteCase(
        retention,
        "create_legal_hold",
        "POST",
        "/api/v1/retention/holds",
        "manage_policies",
        "place_hold",
        {
            "resource_type": "runtime_session",
            "resource_id": "example-session",
            "reason": "Example retention reason",
        },
    ),
    RouteCase(
        retention,
        "release_legal_hold",
        "POST",
        "/api/v1/retention/holds/00000000-0000-0000-0000-000000000001/release",
        "manage_policies",
        "release_hold",
        {"reason": "Example release reason"},
    ),
    RouteCase(
        tools,
        "create_tool_configuration",
        "POST",
        "/api/v1/tool-configurations",
        "manage_tools",
        "crud_tool_configuration.get_for_scope",
        {
            "tool_name": "get_issue",
            "account_id": "00000000-0000-0000-0000-000000000002",
        },
    ),
    RouteCase(
        tools,
        "update_tool_configuration",
        "PUT",
        "/api/v1/tool-configurations/00000000-0000-0000-0000-000000000001",
        "manage_tools",
        "crud_tool_configuration.get",
        {"is_enabled": False},
    ),
    RouteCase(
        tools,
        "update_tool_approval_condition",
        "PUT",
        "/api/v1/tool-configurations/00000000-0000-0000-0000-000000000001/condition",
        "manage_tools",
        "crud_tool_configuration.get",
        {"approval_condition": "true"},
    ),
    RouteCase(
        tools,
        "delete_tool_configuration",
        "DELETE",
        "/api/v1/tool-configurations/00000000-0000-0000-0000-000000000001",
        "manage_tools",
        "crud_tool_configuration.get",
        None,
    ),
    RouteCase(
        tools,
        "create_or_update_tool_approval_condition",
        "PUT",
        "/api/v1/tool-configurations/00000000-0000-0000-0000-000000000001/approval-condition",
        "manage_tools",
        "crud_tool_configuration.get",
        {"tool_configuration_id": "00000000-0000-0000-0000-000000000001"},
    ),
    RouteCase(
        tools,
        "delete_tool_approval_condition",
        "DELETE",
        "/api/v1/tool-configurations/00000000-0000-0000-0000-000000000001/approval-condition",
        "manage_tools",
        "crud_tool_configuration.get",
        None,
    ),
    RouteCase(
        tools,
        "create_access_rule",
        "POST",
        "/api/v1/tool-configurations/00000000-0000-0000-0000-000000000001/access-rules",
        "manage_tools",
        "crud_tool_configuration.get",
        {"action": "deny"},
    ),
    RouteCase(
        tools,
        "reorder_access_rules",
        "PUT",
        "/api/v1/tool-configurations/00000000-0000-0000-0000-000000000001"
        "/access-rules/order",
        "manage_tools",
        "crud_tool_configuration.get",
        {"previous": [], "ordered": []},
    ),
    RouteCase(
        tools,
        "update_access_rule",
        "PUT",
        "/api/v1/access-rules/00000000-0000-0000-0000-000000000001",
        "manage_tools",
        "crud_tool_access_rule.get",
        {"action": "deny"},
    ),
    RouteCase(
        tools,
        "delete_access_rule",
        "DELETE",
        "/api/v1/access-rules/00000000-0000-0000-0000-000000000001",
        "manage_tools",
        "crud_tool_access_rule.get",
        None,
    ),
]


@pytest.fixture(autouse=True)
def oss_permissions(monkeypatch: pytest.MonkeyPatch) -> None:
    """Run the real fallback with checks enabled and no extension hooks."""
    monkeypatch.setenv("DISABLE_RBAC", "false")
    monkeypatch.setattr(settings, "disable_rbac", False)
    monkeypatch.setattr(permissions, "_plugin_require_permission", None)
    monkeypatch.setattr(account_hooks, "_authorizer", None)


def _identity_plugin(permission_name: str) -> Any:
    """Stand in for the RBAC plugin decorator without enforcing anything."""

    def decorate(func: Any) -> Any:
        return func

    return decorate


def _use_ee_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    """Install the RBAC plugin stand-in with its checks disabled.

    This is the only configuration in which the role-matrix fallback still
    runs; in the core edition (no plugin) every account member is admitted.
    """
    monkeypatch.setenv("DISABLE_RBAC", "true")
    monkeypatch.setattr(settings, "disable_rbac", True)
    monkeypatch.setattr(permissions, "_plugin_require_permission", _identity_plugin)


@pytest.fixture
def ee_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    """Run the role-matrix fallback behind an RBAC plugin stand-in."""
    _use_ee_fallback(monkeypatch)


@pytest.fixture
def permission_actor(db_session: Session, test_user: models.User) -> models.User:
    """A second authenticated user with no roles in the current account."""
    actor = models.User(
        id=uuid4(),
        account_id=test_user.account_id,
        email="member@example.com",
        username=f"member-{uuid4().hex}",
        hashed_password="unused",
        is_active=True,
        is_superuser=False,
    )
    db_session.add(actor)
    db_session.flush()
    return actor


def _grant_permission(
    db: Session, user: models.User, permission_name: str, *, foreign: bool = False
) -> None:
    """Grant exactly the requested permission through an account role."""
    account_id = user.account_id
    if foreign:
        account = models.Account(organization_name="Example organization")
        db.add(account)
        db.flush()
        account_id = account.id
    permission = crud.crud_permission.get_by_name(db, name=permission_name)
    assert permission is not None
    role = models.Role(
        name=f"example-role-{uuid4().hex}",
        account_id=account_id,
        is_system_role=False,
    )
    db.add(role)
    db.flush()
    db.add_all(
        [
            models.RolePermission(role_id=role.id, permission_id=permission.id),
            models.UserRole(user_id=user.id, role_id=role.id),
        ]
    )
    db.flush()


@pytest.fixture
def route_client(
    db_session: Session, permission_actor: models.User
) -> Iterator[TestClient]:
    """Serve the real routers with authenticated user and session dependencies."""
    app = FastAPI()
    for module in (
        account_api,
        approval_requests,
        audit_chain,
        event_webhooks,
        mcp_servers,
        policies,
        retention,
        tools,
    ):
        app.include_router(module.router, prefix="/api/v1")
    app.include_router(audit_chain.signing_router, prefix="/api/v1")
    app.dependency_overrides[get_current_active_user] = lambda: permission_actor
    app.dependency_overrides[get_current_actor] = lambda: permission_actor
    app.dependency_overrides[get_db_session] = lambda: db_session
    account = crud.crud_account.get(db_session, id=permission_actor.account_id)
    app.dependency_overrides[get_account_for_user] = lambda: account
    app.dependency_overrides[event_webhooks._account_for_actor] = lambda: account
    app.dependency_overrides[approval_requests._async_db_session] = lambda: MagicMock()
    with TestClient(app) as client:
        yield client


def test_reorder_access_rules(
    route_client: TestClient,
    db_session: Session,
    permission_actor: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Only a successful reorder writes a new order and its audit entry."""
    from preloop.services.audit import get_audit_service

    # A previous full app can shut down the singleton. This router-only app
    # has no startup hook to enable it again.
    monkeypatch.setattr(get_audit_service(), "enabled", True)
    account_id = permission_actor.account_id
    other = crud.crud_account.create(
        db_session, obj_in={"organization_name": "Example organization"}
    )

    def configure(owner: UUID) -> models.ToolConfiguration:
        return crud.crud_tool_configuration.create(
            db_session,
            config_in=ToolConfigurationCreate(
                account_id=str(owner), tool_name="update_record"
            ),
        )

    config = configure(account_id)
    foreign = configure(other.id)
    previous = [
        str(
            crud.crud_tool_access_rule.create(
                db_session,
                obj_in={
                    "account_id": account_id,
                    "tool_configuration_id": config.id,
                    "action": action,
                    "priority": priority,
                    "condition_type": "cel",
                },
            ).id
        )
        for priority, action in enumerate(("allow", "deny"))
    ]
    ordered = previous[::-1]
    body = {"previous": previous, "ordered": ordered}
    path = "/api/v1/tool-configurations/{}/access-rules/order"
    assert route_client.put(path.format(foreign.id), json=body).status_code == 404
    assert route_client.put(path.format(config.id), json=body).status_code == 204
    assert route_client.put(path.format(config.id), json=body).status_code == 409
    rules = crud.crud_tool_access_rule.get_multi_by_config(
        db_session, config_id=str(config.id), account_id=str(account_id)
    )
    assert [str(rule.id) for rule in rules] == ordered
    entries = crud.crud_audit_log.get_by_account(
        db_session,
        account_id=account_id,
        action="configuration_change",
        resource_id="tool_rule",
    )
    assert len(entries) == 1
    assert entries[0].user_id == permission_actor.id
    assert entries[0].details["new_value"] == {
        "tool": "update_record",
        "ordered_rule_ids": ordered,
    }


def test_account_email_content_opt_in_requires_account_management(
    route_client: TestClient,
    db_session: Session,
    permission_actor: models.User,
    ee_fallback: None,
) -> None:
    """Require manage_account and persist the opt-in across independent reads."""
    path = "/api/v1/account/details"
    field = "approval_email_held_content"
    assert route_client.get(path).json()[field] is False

    denied = route_client.patch(path, json={field: True})
    assert denied.status_code == 403
    assert "manage_account" in denied.json()["detail"]
    assert route_client.get(path).json()[field] is False

    account = crud.crud_account.get(db_session, id=permission_actor.account_id)
    account.primary_user_id = permission_actor.id
    db_session.flush()
    for value in (True, False):
        updated = route_client.patch(path, json={field: value})
        assert updated.status_code == 200
        assert updated.json()[field] is value
        db_session.expire_all()
        saved = crud.crud_account.get(db_session, id=permission_actor.account_id)
        assert saved.meta_data[field] is value
        assert route_client.get(path).json()[field] is value


@pytest.mark.parametrize("case", ROUTES, ids=lambda case: case.handler)
@pytest.mark.parametrize("grant", ["none", "foreign", "holder", "primary", "superuser"])
@pytest.mark.parametrize("edition", ["core", "ee_fallback"])
def test_route_permission_boundary(
    case: RouteCase,
    grant: str,
    edition: str,
    permission_actor: models.User,
    db_session: Session,
    route_client: TestClient,
    mocker: MockerFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Core admits every member; the EE fallback denies non-holders before work.

    Downstream work stops at a marker response so this test isolates the
    permission boundary from each service's existing behavior tests.
    """
    if edition == "ee_fallback":
        _use_ee_fallback(monkeypatch)
    if grant in {"holder", "foreign"}:
        _grant_permission(
            db_session, permission_actor, case.permission, foreign=grant == "foreign"
        )
        if case.permission == "manage_tools" and case.method != "GET":
            _grant_permission(
                db_session,
                permission_actor,
                "manage_policies",
                foreign=grant == "foreign",
            )
    elif grant == "primary":
        account = crud.crud_account.get(db_session, id=permission_actor.account_id)
        account.primary_user_id = permission_actor.id
        db_session.flush()
    elif grant == "superuser":
        permission_actor.is_superuser = True
        db_session.flush()

    target: Any = case.module
    parts = case.downstream.split(".")
    for part in parts[:-1]:
        target = getattr(target, part)
    downstream = mocker.patch.object(
        target, parts[-1], side_effect=HTTPException(409, "Handler operation reached")
    )
    writes = [mocker.spy(db_session, name) for name in ("add", "delete", "commit")]
    response = route_client.request(case.method, case.path, json=case.body)

    if edition == "ee_fallback" and grant in {"none", "foreign"}:
        assert response.status_code == 403, response.text
        assert case.permission in response.json()["detail"]
        downstream.assert_not_called()
        for write in writes:
            write.assert_not_called()
    else:
        downstream.assert_called_once()
        # Some handlers translate downstream service exceptions to 500.
        assert response.status_code in {409, 500}, response.text


def test_reviewed_edit_uses_server_update_permission_boundary(
    route_client: TestClient,
    permission_actor: models.User,
    db_session: Session,
    mocker: MockerFixture,
) -> None:
    """Keep distinct input validation and pass the typed edit to the protected PUT."""
    path = "/api/v1/mcp-servers/{server_id}"
    routes = {(p, f) for p, f, _ in permission_routes(route_client.app)}
    assert (path, mcp_servers.update_mcp_server) in routes
    assert (path + "/reviewed", mcp_servers.update_reviewed_mcp_server) in routes
    assert not inspect.iscoroutinefunction(mcp_servers.update_mcp_server)
    assert not inspect.iscoroutinefunction(mcp_servers.update_reviewed_mcp_server)
    server_id, revision = uuid4(), uuid4()
    url = path.format(server_id=server_id) + "/reviewed"
    update = mocker.spy(mcp_servers, "update_mcp_server")
    write = mocker.patch.object(crud.crud_mcp_server, "update")
    policy = mocker.Mock(return_value=account_hooks.Decision("deny"))
    account_hooks.register_authorizer(policy)

    for invalid in (
        {},
        {"expected_grant_revision": None},
        {"expected_grant_revision": "invalid"},
    ):
        assert route_client.put(url, json=invalid).status_code == 422
    update.assert_not_called()
    body = {"expected_grant_revision": str(revision), "name": "Example"}
    response = route_client.put(url, params={"impact_revision": "inventory"}, json=body)
    assert response.status_code == 403
    update.assert_called_once_with(
        server_id=server_id,
        server_update=ReviewedMCPServerUpdate.model_validate(body),
        impact_revision="inventory",
        current_user=permission_actor,
        db=db_session,
    )
    policy.assert_called_once_with(mocker.ANY, "edit_mcp_servers", None)
    write.assert_not_called()


@pytest.mark.parametrize("reviewed", [False, True])
def test_server_edit_keeps_session_on_worker(
    reviewed: bool,
    route_client: TestClient,
    permission_actor: models.User,
    db_session: Session,
    mocker: MockerFixture,
) -> None:
    """Keep synchronous edits on one worker and pooled clients on the request loop."""
    assert route_client.portal is not None
    loop = route_client.portal.call(asyncio.get_running_loop)
    loop_thread = route_client.portal.call(threading.get_ident)
    now = datetime.now(timezone.utc)
    server = models.MCPServer(
        id=uuid4(),
        account_id=permission_actor.account_id,
        grant_revision=uuid4(),
        name="Example",
        url="https://example.com/mcp",
        tool_prefix="old",
        tools=[models.MCPTool(name="read")],
        created_at=now,
        updated_at=now,
    )
    steps: list[tuple[str, int]] = []
    loops: list[asyncio.AbstractEventLoop] = []

    def observe(step: str, result: Any = None) -> Callable[..., Any]:
        def record(db: Session, *args: Any, **kwargs: Any) -> Any:
            assert db is db_session
            steps.append((step, threading.get_ident()))
            return result

        return record

    def update(db: Session, **kwargs: Any) -> models.MCPServer:
        assert db is db_session
        steps.append(("update", threading.get_ident()))
        server.tool_prefix = kwargs["obj_in"]["tool_prefix"]
        return server

    async def evict(server_id: UUID) -> None:
        assert server_id == server.id
        loops.append(asyncio.get_running_loop())

    def unregister(account_id: str, server_id: UUID, names: list[str]) -> None:
        assert (account_id, server_id, names) == (
            str(server.account_id),
            server.id,
            ["old_read"],
        )
        loops.append(asyncio.get_running_loop())

    servers = crud.crud_mcp_server
    mocker.patch.object(servers, "get", side_effect=observe("lock", server))
    write = mocker.patch.object(servers, "update", side_effect=update)
    mocker.patch.object(mcp_servers, "_evict_mcp_client", evict)
    mocker.patch.object(mcp_servers, "_unregister_proxied_tools", unregister)
    mocker.patch.object(mcp_servers, "log_config_change", side_effect=observe("audit"))
    mocker.patch.object(
        mcp_servers, "recompute_and_audit", side_effect=observe("tools")
    )
    mocker.patch.object(
        mcp_servers, "server_warnings", side_effect=observe("response", [])
    )

    url = f"/api/v1/mcp-servers/{server.id}"
    body = {"tool_prefix": "new"}
    if reviewed:
        url += "/reviewed"
        body["expected_grant_revision"] = str(server.grant_revision)
    response = route_client.put(url, json=body)

    assert response.status_code == 200, response.text
    assert response.json()["id"] == str(server.id)
    assert response.json()["tool_prefix"] == "new"
    write.assert_called_once_with(
        db_session,
        db_obj=server,
        obj_in={"tool_prefix": "new"},
        allow_connection_reset=not reviewed,
    )
    worker = steps[0][1]
    assert worker != loop_thread
    assert steps == [
        ("lock", worker),
        ("update", worker),
        ("audit", worker),
        ("tools", worker),
        ("response", worker),
    ]
    assert loops == [loop, loop]


@pytest.mark.parametrize("reviewed", [False, True])
@pytest.mark.parametrize("owner", ["current", "other", "lost", "inactive"])
def test_edit_own_server_requires_current_ownership(
    reviewed: bool,
    owner: str,
    route_client: TestClient,
    permission_actor: models.User,
    test_user: models.User,
    db_session: Session,
    ee_fallback: None,
    mocker: MockerFixture,
) -> None:
    """An earlier ownership read cannot authorize a different locked owner."""
    _grant_permission(db_session, permission_actor, "manage_own_mcp_servers")
    if owner == "inactive":
        crud.crud_user.update(
            db_session, db_obj=permission_actor, obj_in={"is_active": False}
        )
    current_owner = test_user if owner in {"other", "lost"} else permission_actor
    servers = crud.crud_mcp_server
    server = servers.create(
        db_session,
        obj_in={
            "account_id": permission_actor.account_id,
            "owner_user_id": current_owner.id,
            "name": "Example",
            "url": "https://example.com/mcp",
        },
    )
    if owner == "lost":
        # The unlocked read saw the actor before a concurrent reassignment.
        earlier = models.MCPServer(id=server.id, owner_user_id=permission_actor.id)
        lookup = mocker.patch.object(servers, "get", side_effect=[earlier, server])
    write = mocker.patch.object(
        servers, "update", side_effect=HTTPException(409, "Update reached")
    )
    url = f"/api/v1/mcp-servers/{server.id}"
    body = {"name": "Updated"}
    if reviewed:
        url += "/reviewed"
        body["expected_grant_revision"] = str(server.grant_revision)
    response = route_client.put(url, json=body)
    if owner == "current":
        assert response.status_code == 409
        write.assert_called_once_with(
            db_session,
            db_obj=server,
            obj_in={"name": "Updated"},
            allow_connection_reset=not reviewed,
        )
    else:
        assert response.status_code == 403
        write.assert_not_called()
        if owner == "lost":
            lookup.assert_called_with(
                db_session,
                id=server.id,
                account_id=str(permission_actor.account_id),
                for_update=True,
            )


@pytest.mark.parametrize("reviewed", [False, True])
def test_edit_locks_inventory_before_server(
    reviewed: bool,
    route_client: TestClient,
    permission_actor: models.User,
    db_session: Session,
    mocker: MockerFixture,
) -> None:
    """A stale inventory must stop either edit under both locks."""
    server = crud.crud_mcp_server.create(
        db_session,
        obj_in={
            "account_id": permission_actor.account_id,
            "owner_user_id": permission_actor.id,
            "name": "Example",
            "url": "https://example.com/mcp",
        },
    )
    locks = mocker.Mock()
    locks.attach_mock(mocker.spy(crud.crud_account, "lock_for_update"), "account")
    locks.attach_mock(mocker.spy(crud.crud_mcp_server, "get"), "server")
    write = mocker.patch.object(crud.crud_mcp_server, "update")
    url = f"/api/v1/mcp-servers/{server.id}" + ("/reviewed" if reviewed else "")
    result = route_client.put(
        url,
        params={"impact_revision": "stale"},
        json={"expected_grant_revision": str(server.grant_revision)},
    )
    assert result.status_code == 409
    assert locks.mock_calls == [
        mocker.call.account(db_session, account_id=permission_actor.account_id),
        mocker.call.server(
            db_session,
            id=server.id,
            account_id=str(permission_actor.account_id),
            for_update=True,
        ),
    ]
    write.assert_not_called()


@pytest.mark.parametrize("bound_owner", [False, True])
def test_single_decision_admits_any_member_in_core(
    bound_owner: bool,
    permission_actor: models.User,
    db_session: Session,
    mocker: MockerFixture,
) -> None:
    """Core admits every member without consulting the private-consent rule."""
    belongs = mocker.patch(
        "preloop.models.crud.owner_consent.belongs_to_owner", return_value=bound_owner
    )
    approval_requests._check_approval_permission(
        "decide_approvals",
        request_id=uuid4(),
        current_user=permission_actor,
        db=db_session,
    )
    belongs.assert_not_called()


@pytest.mark.parametrize("bound_owner", [False, True])
def test_single_decision_preserves_private_owner_consent(
    bound_owner: bool,
    permission_actor: models.User,
    db_session: Session,
    mocker: MockerFixture,
    ee_fallback: None,
) -> None:
    """With RBAC, only a bound human owner may use the private-consent exception."""
    request_id = uuid4()
    belongs = mocker.patch(
        "preloop.models.crud.owner_consent.belongs_to_owner", return_value=bound_owner
    )
    kwargs = dict(request_id=request_id, current_user=permission_actor, db=db_session)
    if bound_owner:
        approval_requests._check_approval_permission("decide_approvals", **kwargs)
    else:
        with pytest.raises(HTTPException) as denied:
            approval_requests._check_approval_permission("decide_approvals", **kwargs)
        assert denied.value.status_code == 403
    belongs.assert_called_once_with(
        db_session,
        approval_id=request_id,
        account_id=permission_actor.account_id,
        owner_user_id=permission_actor.id,
    )


def test_batch_admits_any_member_in_core(
    route_client: TestClient,
    mocker: MockerFixture,
) -> None:
    """Core admits a roleless member to the batch decision endpoint."""
    service = mocker.patch.object(
        approval_requests,
        "ApprovalService",
        side_effect=HTTPException(409, "Handler operation reached"),
    )
    response = route_client.post(
        "/api/v1/approval-requests/decide-batch",
        json={"ids": [str(UUID(int=1))], "approved": True},
    )
    assert response.status_code in {409, 500}, response.text
    service.assert_called_once()


def test_batch_requires_global_permission_even_for_private_owner(
    permission_actor: models.User,
    db_session: Session,
    route_client: TestClient,
    mocker: MockerFixture,
    ee_fallback: None,
) -> None:
    """The batch dependency never uses the single-resource owner exception."""
    belongs = mocker.patch(
        "preloop.models.crud.owner_consent.belongs_to_owner", return_value=True
    )
    service = mocker.patch.object(approval_requests, "ApprovalService")
    response = route_client.post(
        "/api/v1/approval-requests/decide-batch",
        json={"ids": [str(UUID(int=1))], "approved": True},
    )
    assert response.status_code == 403
    belongs.assert_not_called()
    service.assert_not_called()


@pytest.mark.parametrize(
    "case",
    [
        case
        for case in ROUTES
        if inspect.iscoroutinefunction(getattr(case.module, case.handler))
        # Keep both edit paths covered after moving them to sync dispatch.
        or case.handler in {"update_mcp_server", "update_reviewed_mcp_server"}
    ],
    ids=lambda case: case.handler,
)
def test_async_route_permission_check_runs_off_event_loop(
    case: RouteCase,
    route_client: TestClient,
    mocker: MockerFixture,
    ee_fallback: None,
) -> None:
    """Synchronous permission queries must not block the request event loop."""
    real_holds_permission = permissions.user_holds_permission
    query_on_loop: list[bool] = []

    def holds_permission(
        db: Session, current_user: models.User, permission_name: str
    ) -> bool:
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            query_on_loop.append(False)
        else:
            query_on_loop.append(True)
        return real_holds_permission(db, current_user, permission_name)

    checked = mocker.patch.object(
        permissions, "user_holds_permission", side_effect=holds_permission
    )
    response = route_client.request(case.method, case.path, json=case.body)

    assert response.status_code == 403, response.text
    expected = [case.permission]
    if case.permission in {
        "edit_mcp_servers",
        "delete_mcp_servers",
        "manage_mcp_servers",
    }:
        expected.append("manage_own_mcp_servers")
    assert [call.args[2] for call in checked.call_args_list] == expected
    assert query_on_loop == [False] * len(expected)


def test_approval_read_checks_admit_any_member_in_core(
    db_session: Session, permission_actor: models.User
) -> None:
    """Core admits a roleless member to approval reads."""
    approval_requests._check_approval_permission(
        "view_approvals",
        request_id=uuid4(),
        current_user=permission_actor,
        db=db_session,
    )


def test_approval_read_checks_enforce_view_permission_in_ee_fallback(
    db_session: Session, permission_actor: models.User, ee_fallback: None
) -> None:
    """Approval reads use the same role fallback as decisions."""
    with pytest.raises(HTTPException) as denied:
        approval_requests._check_approval_permission(
            "view_approvals",
            request_id=uuid4(),
            current_user=permission_actor,
            db=db_session,
        )
    assert denied.value.status_code == 403
    _grant_permission(db_session, permission_actor, "view_approvals")
    approval_requests._check_approval_permission(
        "view_approvals",
        request_id=uuid4(),
        current_user=permission_actor,
        db=db_session,
    )
