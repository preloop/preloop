"""Access to approvals during a rolling upgrade."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from preloop.api.auth import get_current_active_user
from preloop.api.endpoints import approval_requests as routes
from preloop.models import crud, models
from preloop.models.crud import owner_consent
from preloop.models.db.session import SyncApprovalSession
from preloop.utils.permissions import members_have_full_access, user_holds_permission

QUEUE = "/api/v1/approval-requests"


@pytest.fixture
def peer(db_session: Session, test_user: models.User) -> models.User:
    """Create a resource owner distinct from the account's general approver."""
    return crud.crud_user.create(
        db_session,
        obj_in={
            "account_id": test_user.account_id,
            "email": "peer@example.com",
            "username": "peer",
            "is_active": True,
            "email_verified": True,
            "user_source": "local",
        },
    )


def _act_as(app: FastAPI, actor: models.User) -> None:
    """Supply the authenticated membership at the HTTP dependency boundary."""
    app.dependency_overrides[get_current_active_user] = lambda: actor


def _ordinary(
    db: Session, user: models.User, name: str = "ordinary"
) -> models.ApprovalRequest:
    """Store an ordinary request with a misleading requester-supplied hint."""
    workflow = crud.crud_approval_workflow.create(
        db,
        account_id=str(user.account_id),
        obj_in={"name": uuid4().hex, "approval_type": "standard"},
    )
    return crud.crud_approval_request.create(
        db,
        obj_in={
            "account_id": user.account_id,
            "approval_workflow_id": workflow.id,
            "tool_name": name,
            "tool_args": {"owner_consent": True, "owner_user_id": str(user.id)},
            "status": "pending",
            "requested_at": datetime.now(UTC).replace(tzinfo=None)
            - timedelta(minutes=5),
        },
    )


def _private(
    db: Session, owner: models.User, requester: models.User
) -> models.ApprovalRequest:
    """Give the requester only their existing status polling capability."""
    _, row, _ = owner_consent.get_or_create(
        db,
        account_id=owner.account_id,
        owner_user_id=owner.id,
        action="agent_session_start",
        subject_id=uuid4().hex,
        request_key=uuid4().hex,
        details={
            "requester_user_id": str(requester.id),
            "owner_user_id": str(requester.id),
            "workspace_label": "private-example",
            "_preloop_native_delivery_warning": "example",
        },
    )
    return row


def test_private_queue_and_stats(
    client: TestClient, db_session: Session, test_user: models.User, peer: models.User
) -> None:
    """Apply bindings before filters, paging, totals, facets and stale expiry."""
    ordinary = _ordinary(db_session, test_user)
    mine = _private(db_session, test_user, peer)
    hidden = _private(db_session, peer, test_user)
    crud.crud_approval_request.update(
        db_session, db_obj=hidden, obj_in={"tool_name": "other_label"}
    )
    for offset, row in enumerate((mine, ordinary)):
        page = client.get(
            QUEUE, params={"limit": 1, "skip": offset, "awaiting_me": True}
        )
        assert page.headers["X-Total-Count"] == "2"
        assert [item["id"] for item in page.json()] == [str(row.id)]
    assert client.get(QUEUE, params={"tool_name": "other_label"}).json() == []
    found = client.get(QUEUE, params={"q": "private-example"}).json()
    assert [item["id"] for item in found] == [str(mine.id)]

    past = datetime.now(UTC).replace(tzinfo=None) - timedelta(minutes=1)
    crud.crud_approval_request.update(
        db_session, db_obj=hidden, obj_in={"expires_at": past}
    )
    stats = client.get(f"{QUEUE}/stats").json()
    assert stats["total"] == stats["pending"] == 2
    assert stats["tools"] == ["ordinary", "owner_consent"]
    assert hidden.status == "pending"
    assert hidden.resolved_at is None


def test_name_becomes_reserved_only_after_upgrade(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Recheck the catalog in one session, without changing the test schema."""
    row = _ordinary(db_session, test_user, name="owner_consent")
    path = f"{QUEUE}/{row.id}"
    with patch.object(routes, "_record_viewed_event") as viewed:
        monkeypatch.setattr(owner_consent, "_CONSOLE_TABLE", "absent_example_table")
        assert client.get(path).status_code == 200
        assert client.get(f"{QUEUE}/stats").json()["tools"] == ["owner_consent"]
        viewed.assert_called_once()

        monkeypatch.setattr(owner_consent, "_CONSOLE_TABLE", "approval_request")
        assert client.get(path).status_code == 404
        assert client.get(QUEUE).json() == []
        assert client.get(f"{QUEUE}/stats").json()["total"] == 0
        viewed.assert_called_once()
        assert not crud.crud_approval_request.visible_ids(
            db_session,
            account_id=test_user.account_id,
            viewer_id=test_user.id,
            ids=[row.id],
        )


def test_inconsistent_binding_never_grants_access(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    test_viewer_user: models.User,
) -> None:
    """A matching owner id cannot make a foreign binding valid or ordinary."""
    row = _ordinary(db_session, test_user)
    crud.CRUDBase(models.OwnerConsent).create(
        db_session,
        obj_in={
            "account_id": test_viewer_user.account_id,
            "owner_user_id": test_user.id,
            "approval_request_id": row.id,
            "action": "agent_session_start",
            "subject_id": uuid4().hex,
            "request_key": uuid4().hex,
        },
    )
    with patch.object(routes, "_record_viewed_event") as viewed:
        assert client.get(f"{QUEUE}/{row.id}").status_code == 404
        viewed.assert_not_called()
    assert client.get(QUEUE).json() == []
    assert client.get(f"{QUEUE}/stats").json()["total"] == 0


def _assert_approval_permissions_required(client: TestClient, path: str) -> None:
    """Check the account gates before testing private consent visibility."""
    for url, permission in (
        (path, "view_approvals"),
        (f"{path}/history", "view_approvals"),
        (f"{path}/original-args", "decide_approvals"),
        (QUEUE, "view_approvals"),
        (f"{QUEUE}/stats", "view_approvals"),
    ):
        response = client.get(url)
        assert response.status_code == 403
        assert response.json()["detail"] == (
            f"Insufficient permissions. Required: {permission}"
        )


def _approval_reader_role(db: Session, actor: models.User) -> models.Role:
    """Give one reader the two general permissions in their own account."""
    permissions = []
    for name in ("view_approvals", "decide_approvals"):
        permission = crud.crud_permission.get_by_name(db, name=name)
        assert permission is not None and permission.is_active
        permissions.append(models.RolePermission(permission_id=permission.id))
    return crud.crud_role.create(
        db,
        obj_in={
            "account_id": actor.account_id,
            "name": "Approval reader",
            "role_permissions": permissions,
            "user_roles": [models.UserRole(user_id=actor.id)],
        },
        commit=False,
    )


@pytest.mark.parametrize("renamed", [False, True])
def test_private_details(
    client: TestClient,
    app: FastAPI,
    db_session: Session,
    test_user: models.User,
    test_viewer_user: models.User,
    peer: models.User,
    renamed: bool,
) -> None:
    """A general approver, foreign member and managed caller cannot open a consent."""
    row = _private(db_session, peer, test_user)
    crud.crud_approval_request.update(
        db_session,
        db_obj=row,
        obj_in={
            "tool_name": "other_label" if renamed else "owner_consent",
            "approval_token": "example-link",
        },
    )
    path = f"{QUEUE}/{row.id}"
    status = client.get(f"{path}/consent-status")
    assert status.status_code == 200 and set(status.json()) == {"status", "expires_at"}
    with patch.object(routes, "_record_viewed_event") as viewed:
        for actor in (test_user, test_viewer_user, peer):
            if actor is peer:
                actor.__dict__["_auth_api_key"] = SimpleNamespace(
                    id=uuid4(), context_data={"managed_agent_id": str(uuid4())}
                )
            _act_as(app, actor)
            reader_role = None
            if actor in (test_viewer_user, peer) and not members_have_full_access():
                _assert_approval_permissions_required(client, path)
                reader_role = _approval_reader_role(db_session, actor)
            for suffix in ("", "/history", "/readiness", "/original-args"):
                assert client.get(path + suffix).status_code == 404
            assert client.get(QUEUE).json() == []
            stats = client.get(f"{QUEUE}/stats").json()
            assert stats["total"] == 0 and not stats["has_native_delivery_warning"]
            if reader_role is not None:
                crud.crud_role.delete(db_session, id=reader_role.id)
                assert not user_holds_permission(db_session, actor, "view_approvals")
                assert not user_holds_permission(db_session, actor, "decide_approvals")
        viewed.assert_not_called()
        peer.__dict__.pop("_auth_api_key")
        assert client.get(path).status_code == 200
        viewed.assert_called_once()
        assert crud.crud_approval_request.visible_ids(
            db_session, account_id=peer.account_id, viewer_id=peer.id, ids=[row.id]
        ) == {row.id}
    assert (
        crud.crud_approval_request.get_by_id_and_token(
            db_session, request_id=str(row.id), token="example-link"
        )
        is None
    )
    assert (
        crud.crud_approval_request.get_by_token(db_session, token="example-link")
        is None
    )


@pytest.mark.parametrize("bound", [False, True])
def test_decisions_filter_private_requests_before_processing(
    app: FastAPI,
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    peer: models.User,
    bound: bool,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Never process hidden ids, even in a mixed batch with a credential match."""
    ordinary = _ordinary(db_session, test_user)
    if bound:
        row = _private(db_session, peer, test_user)
    else:
        monkeypatch.setattr(owner_consent, "_CONSOLE_TABLE", "approval_request")
        row = _ordinary(db_session, test_user, name="owner_consent")
    test_user.__dict__["_auth_session_digest"] = "example"
    crud.crud_approval_request.update(
        db_session,
        db_obj=row,
        obj_in={
            "tool_name": "other_label" if bound else "owner_consent",
            "requester_session_digest": "example",
        },
    )
    service = AsyncMock()
    service.get_approval_request.side_effect = {ordinary.id: ordinary, row.id: row}.get
    service.approve_request.return_value = SimpleNamespace(status="approved")
    fake_db = SyncApprovalSession(db_session)
    app.dependency_overrides[routes._async_db_session] = lambda: fake_db
    with (
        patch.object(routes, "get_async_db_session") as session,
        patch.object(routes, "ApprovalService", return_value=service),
        patch.object(routes, "require_decision_credential") as check,
        patch.object(routes, "attributed_async", new=AsyncMock(return_value=row)),
        patch.object(routes, "_advance_security_maintenance", new=AsyncMock()),
        patch.object(routes, "_remember_scope") as remember,
    ):
        session.return_value.__aenter__.return_value = fake_db
        for action in ("approve", "decline", "decide"):
            response = client.post(
                f"{QUEUE}/{row.id}/{action}", json={"approved": action != "decline"}
            )
            assert response.status_code == 404
        service.get_approval_request.assert_not_awaited()
        service.approve_request.assert_not_awaited()
        service.decline_request.assert_not_awaited()
        remember.assert_not_called()
        response = client.post(
            f"{QUEUE}/decide-batch",
            json={"ids": [str(row.id), str(ordinary.id)], "approved": True},
        )
        hidden, visible = response.json()["results"]
        assert not hidden["ok"] and hidden["error"] == "Approval request not found"
        assert hidden["status"] is None and visible["ok"]
        check.assert_not_called()
        service.get_approval_request.assert_awaited_once_with(ordinary.id)
        service.approve_request.assert_awaited_once()
        assert service.approve_request.await_args.args[0] == ordinary.id
        if bound:
            _act_as(app, peer)
            response = client.post(f"{QUEUE}/{row.id}/approve", json={})
            assert response.status_code == 200
            assert service.approve_request.await_args.args[0] == row.id
            assert service.approve_request.await_args.kwargs["user_id"] == peer.id
    assert row.status == ordinary.status == "pending"


@pytest.mark.asyncio
async def test_unbound_name_follows_reader_scope_on_the_relay(
    db_session: Session,
    test_user: models.User,
    peer: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An unbound legacy workflow remains ordinary until the name is reserved."""
    from preloop.services import db_executor
    from preloop.services.realtime_visibility import can_share_event

    lookup = AsyncMock(side_effect=lambda fn: fn(db_session))
    monkeypatch.setattr(db_executor, "run_db_async", lookup)
    ordinary = _ordinary(db_session, test_user, name="owner_consent")
    bound = _private(db_session, peer, test_user)
    account = str(test_user.account_id)
    notice = {"type": "approval_created", "tool_name": "owner_consent"}
    for table, allowed in (("absent_example_table", True), ("approval_request", False)):
        monkeypatch.setattr(owner_consent, "_CONSOLE_TABLE", table)
        for row in (ordinary, bound):
            event = {**notice, "approval_request_id": str(row.id)}
            assert await can_share_event(event, account) is (
                allowed and row is ordinary
            )
        assert not await can_share_event(notice, account)


def test_inbox_consent_scope(
    client: TestClient, db_session: Session, test_user: models.User, peer: models.User
) -> None:
    """The intermediate console reserves the name and counts only owned consents."""
    ordinary = _ordinary(db_session, test_user)
    unbound = _ordinary(db_session, test_user, "owner_consent")
    mine = _private(db_session, test_user, peer)
    _private(db_session, peer, test_user)
    with patch.object(routes, "_record_viewed_event", side_effect=AssertionError):
        assert client.get(f"{QUEUE}/{unbound.id}").status_code == 404
    page = client.get(QUEUE, params={"inbox": True, "limit": 1})
    assert page.headers["X-Total-Count"] == "2"
    assert [item["id"] for item in page.json()] == [str(mine.id)]
    count = client.get("/api/v1/console/inbox/count").json()
    assert count["count"] == 2
    assert count["next_expiry"] is not None
    rest = client.get(QUEUE, params={"inbox": True, "skip": 1})
    assert [item["id"] for item in rest.json()] == [str(ordinary.id)]
