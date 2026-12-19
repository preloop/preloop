"""Reviewed manual server creation and ordinary client compatibility."""

import asyncio
from collections.abc import Iterator
from datetime import UTC, datetime
from unittest.mock import AsyncMock, Mock, patch
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from preloop.api.endpoints import mcp_servers as endpoint
from preloop.models import crud, models
from preloop.plugins import account_hooks
from preloop.services import mcp_client_pool
from preloop.utils import permissions

ROOT = "/mcp-servers"
REVIEWED = ROOT + "/reviewed/create"
DRAFT = {"name": "Documents", "url": "https://example.com/mcp", "tool_prefix": "docs"}
CREATE = {
    **DRAFT,
    "transport": "http-streaming",
    "auth_type": "none",
    "auth_config": None,
    "connection_mode": "shared",
}


@pytest.fixture
def api(db_session: Session, test_user: models.User) -> Iterator[TestClient]:
    """Inject an active member and a transaction into the server router."""
    app = FastAPI()
    app.include_router(endpoint.router)
    app.dependency_overrides[endpoint.get_db_session] = lambda: db_session
    app.dependency_overrides[endpoint.get_current_active_user] = lambda: test_user
    with patch.object(endpoint, "_check_sign_in", AsyncMock(return_value={"sets": []})):
        yield TestClient(app, follow_redirects=False)


@pytest.fixture
def effects(test_user: models.User) -> Iterator[Mock]:
    """Observe boundaries without credentials, network, discovery or persistence."""
    calls = Mock()
    calls.validate.return_value.connect = AsyncMock()
    calls.validate.return_value.close = AsyncMock()
    calls.scan = AsyncMock(return_value=[])
    calls.config.return_value = None
    now = datetime.now(UTC)
    calls.create.return_value = models.MCPServer(
        **CREATE,
        id=uuid4(),
        account_id=test_user.account_id,
        owner_user_id=test_user.id,
        status="active",
        grant_revision=uuid4(),
        created_at=now,
        updated_at=now,
    )
    with (
        patch.object(endpoint, "merge_auth_config", calls.config),
        patch.object(mcp_client_pool, "MCPClient", calls.validate),
        patch.object(crud.crud_mcp_server, "create", calls.create),
        patch.object(endpoint, "log_config_change", calls.audit),
        patch.object(endpoint, "scan_mcp_server_tools", calls.scan),
    ):
        yield calls


@pytest.mark.parametrize(
    ("path", "manage", "scan"),
    [
        (REVIEWED, False, False),
        (REVIEWED, True, True),
        (ROOT + "?reviewed=true", False, False),
        (ROOT, False, True),
    ],
)
def test_create_and_discovery(
    api: TestClient,
    effects: Mock,
    test_user: models.User,
    db_session: Session,
    path: str,
    manage: bool,
    scan: bool,
) -> None:
    """Only reviewed creates require discovery permission for an automatic scan."""
    assert api.post(ROOT + "/check", json=DRAFT).status_code == 200
    with (
        patch.object(endpoint, "user_holds_permission", return_value=manage) as check,
        patch.object(
            crud.crud_account,
            "lock_for_update",
            wraps=crud.crud_account.lock_for_update,
        ) as lock,
    ):
        result = api.post(path, json=CREATE)
    assert result.status_code == 201
    saved = result.json()
    assert saved["id"] == str(effects.create.return_value.id)
    assert saved["owner_user_id"] == str(test_user.id)
    assert saved["tool_prefix"] == "docs"
    effects.validate.return_value.connect.assert_awaited_once()
    effects.create.assert_called_once()
    fields = effects.create.call_args.kwargs["obj_in"]
    assert fields["owner_user_id"] == test_user.id
    assert fields["account_id"] == test_user.account_id
    if path != ROOT:
        check.assert_called_once_with(db_session, test_user, "manage_mcp_servers")
        lock.assert_called_once_with(db_session, account_id=test_user.account_id)
    else:
        check.assert_not_called()
        lock.assert_not_called()
    if scan:
        effects.scan.assert_awaited_once()
        assert effects.scan.await_args.args[0] == effects.create.return_value.id
    else:
        effects.scan.assert_not_called()


@pytest.mark.parametrize("path", [REVIEWED, ROOT + "?reviewed=true"])
@pytest.mark.parametrize("conflict", [{"name": "Other"}, {"tool_prefix": "other"}])
def test_stale_namespace_before_validation(
    api: TestClient,
    db_session: Session,
    test_user: models.User,
    path: str,
    conflict: dict[str, str],
) -> None:
    """A competing server can take the name or prefix between preview and save."""
    assert api.post(ROOT + "/check", json=DRAFT).status_code == 200
    crud.crud_mcp_server.create(
        db_session,
        obj_in={**CREATE, "account_id": test_user.account_id, **conflict},
    )
    with (
        patch.object(endpoint, "merge_auth_config") as config,
        patch.object(mcp_client_pool, "MCPClient") as validate,
        patch.object(crud.crud_mcp_server, "create") as create,
        patch.object(endpoint, "scan_mcp_server_tools") as scan,
    ):
        result = api.post(path, json=CREATE)
        assert result.status_code == 409
        config.assert_not_called()
        validate.assert_not_called()
        create.assert_not_called()
        scan.assert_not_called()


def test_conflict_during_validation(api: TestClient, effects: Mock) -> None:
    """The unlocked preflight cannot replace the final locked namespace check."""
    with patch.object(
        endpoint.tool_inventory,
        "server_impact",
        side_effect=[{}, ValueError("Conflict")],
    ) as impact:
        result = api.post(REVIEWED, json=CREATE)
    assert result.status_code == 409
    assert [call.kwargs["lock"] for call in impact.call_args_list] == [False, True]
    effects.validate.return_value.connect.assert_awaited_once()
    effects.create.assert_not_called()
    effects.scan.assert_not_called()


@pytest.mark.parametrize("path", [REVIEWED, ROOT])
def test_failed_validation_keeps_one_repairable_server(
    api: TestClient, effects: Mock, path: str
) -> None:
    """Keep the saved ID for repair and never scan a failed connection."""
    effects.validate.return_value.connect.side_effect = ConnectionRefusedError()
    effects.create.return_value.status = "error"
    response = api.post(path, json=CREATE if path == REVIEWED else DRAFT)
    assert response.status_code == 201
    effects.create.assert_called_once()
    fields = effects.create.call_args.kwargs["obj_in"]
    assert fields["status"] == "error" and fields["last_error"]
    assert response.json()["id"] == str(effects.create.return_value.id)
    effects.scan.assert_not_called()


@pytest.mark.parametrize("path", [REVIEWED, ROOT])
def test_create_permission_checked_off_loop(
    api: TestClient,
    effects: Mock,
    test_user: models.User,
    db_session: Session,
    path: str,
) -> None:
    """Keep synchronous role checks off the loop for both creation addresses."""

    def deny(db: Session, user: models.User, permission: str) -> bool:
        with pytest.raises(RuntimeError, match="no running event loop"):
            asyncio.get_running_loop()
        return False

    with (
        patch.object(permissions, "members_have_full_access", return_value=False),
        patch.object(permissions, "user_holds_permission", side_effect=deny) as check,
    ):
        assert api.post(path, json=CREATE).status_code == 403
        check.assert_called_once_with(db_session, test_user, "create_mcp_servers")
    assert not effects.mock_calls


def test_reviewed_create_requires_human_and_permission(
    api: TestClient, effects: Mock, test_user: models.User
) -> None:
    """Refuse machine, account veto and unauthorized individual mode."""
    with patch.object(test_user, "_auth_api_key", object(), create=True):
        assert api.post(REVIEWED, json=CREATE).status_code == 403
        assert not effects.mock_calls
        assert api.post(ROOT, json=CREATE).status_code == 201
    effects.reset_mock()
    with patch.object(
        account_hooks, "_authorizer", return_value=account_hooks.Decision("deny")
    ) as veto:
        assert api.post(REVIEWED, json=CREATE).status_code == 403
        assert veto.call_args.args[1] == "create_mcp_servers"
    with patch.object(endpoint.tool_sets, "can_manage", return_value=False):
        individual = {**CREATE, "auth_type": "oauth", "connection_mode": "per_member"}
        assert api.post(REVIEWED, json=individual).status_code == 403
    assert not effects.mock_calls


def test_reviewed_oauth_waits_for_sign_in(api: TestClient, effects: Mock) -> None:
    """An individual OAuth connection never validates or scans during creation."""
    individual = {**CREATE, "auth_type": "oauth", "connection_mode": "per_member"}
    row = effects.create.return_value
    row.auth_type = "oauth"
    row.connection_mode = "per_member"
    with patch.object(
        endpoint.crud_upstream_mcp_oauth, "config_for_edit", return_value={}
    ):
        response = api.post(REVIEWED, json=individual)
    assert response.status_code == 201
    assert response.json()["connection_mode"] == "per_member"
    effects.validate.assert_not_called()
    effects.scan.assert_not_called()


def test_reviewed_create_requires_explicit_choices(
    api: TestClient, effects: Mock
) -> None:
    """The preview, unknown fields and an invalid member method cannot create."""
    for invalid in (
        DRAFT,
        {**CREATE, "reviewed": False},
        {**CREATE, "connection_mode": "per_member"},
    ):
        assert api.post(REVIEWED, json=invalid).status_code == 422
    assert not effects.mock_calls
