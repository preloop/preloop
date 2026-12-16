"""Signed-in MCP clients are listed and revoked at membership scope."""

from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import oauth_mcp_connection
from preloop.models.crud.oauth_mcp_token import (
    crud_oauth_mcp_access_token,
    crud_oauth_mcp_refresh_token,
)


def test_connected_client_lifecycle(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Rotation shares counters; revoking one registration preserves its neighbor."""
    for name in ("record-client", "other-client"):
        common = dict(
            account_id=test_user.account_id,
            user_id=test_user.id,
            client_id=name,
            scopes=[],
        )
        crud_oauth_mcp_access_token.create(db_session, token=f"{name}-access", **common)
        crud_oauth_mcp_refresh_token.create(
            db_session, token=f"{name}-refresh", **common
        )
    observe = dict(
        account_id=test_user.account_id, user_id=test_user.id, client_id="record-client"
    )
    oauth_mcp_connection.observe(db_session, **observe)
    oauth_mcp_connection.observe(db_session, tool_calls=1, **observe)
    route = "/api/v1/connected-mcp-clients"
    result = client.get(route)
    assert result.status_code == 200
    rows = {r["client_id"]: r for r in result.json()}
    assert rows["record-client"]["user_name"] == test_user.full_name
    assert rows["record-client"]["tool_calls"] == 1
    assert rows["record-client"]["last_use"] >= rows["record-client"]["first_use"]
    assert rows["other-client"]["first_use"] is None
    assert client.delete(f"{route}/{uuid4()}/record-client").status_code == 404
    assert client.delete(f"{route}/{test_user.id}/record-client").status_code == 204
    assert [r["client_id"] for r in client.get(route).json()] == ["other-client"]
    for store, token in (
        (crud_oauth_mcp_access_token, "record-client-access"),
        (crud_oauth_mcp_refresh_token, "record-client-refresh"),
    ):
        assert store.get_by_token(db_session, token=token).is_revoked


def test_revoke_scopes_other_members_and_accounts(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    test_viewer_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A member can revoke their own sign-ins; administrators stay inside their tenant."""
    from preloop.api.endpoints import connected_mcp_clients
    from preloop.models.crud import crud_user

    member = crud_user.create(
        db_session,
        obj_in={
            "account_id": test_user.account_id,
            "email": "member@example.com",
            "username": "other-member",
            "full_name": "Other member",
            "is_active": True,
            "email_verified": True,
            "hashed_password": "fixture",
        },
    )
    for owner in (test_user, member, test_viewer_user):
        crud_oauth_mcp_access_token.create(
            db_session,
            token=str(owner.id),
            client_id="records",
            user_id=owner.id,
            account_id=owner.account_id,
            scopes=[],
        )
    route = "/api/v1/connected-mcp-clients"
    monkeypatch.setattr(
        connected_mcp_clients, "viewer_is_account_admin", lambda *_: False
    )
    assert {row["user_id"] for row in client.get(route).json()} == {str(test_user.id)}
    assert client.delete(f"{route}/{member.id}/records").status_code == 404
    monkeypatch.setattr(
        connected_mcp_clients, "viewer_is_account_admin", lambda *_: True
    )
    assert {row["user_id"] for row in client.get(route).json()} == {
        str(test_user.id),
        str(member.id),
    }
    inventory = "/api/v1/agents/connections"
    counts = client.get(inventory + "?count=true&kind=app").json()
    assert counts["matched"] == 2
    first = client.get(inventory + "?kind=app&limit=1").json()
    second = client.get(
        inventory, params={"kind": "app", "cursor": first["nextCursor"]}
    ).json()
    assert second["nextCursor"] is None
    assert {row["user_id"] for row in first["items"] + second["items"]} == {
        str(test_user.id),
        str(member.id),
    }
    assert client.get(inventory + "?cursor=bad").status_code == 400
    assert client.delete(f"{route}/{test_viewer_user.id}/records").status_code == 404
    assert client.delete(f"{route}/{member.id}/records").status_code == 204
    assert (
        client.get(inventory + "?count=true&kind=app&state=active").json()["matched"]
        == 1
    )
    assert crud_oauth_mcp_access_token.get_by_token(
        db_session, token=str(member.id)
    ).is_revoked
    assert not crud_oauth_mcp_access_token.get_by_token(
        db_session, token=str(test_viewer_user.id)
    ).is_revoked


@pytest.mark.parametrize("calls", [0, 1])
def test_counter_failure_is_best_effort(
    monkeypatch: pytest.MonkeyPatch, calls: int
) -> None:
    """Losing the counter connection cannot fail a sign-in or a tool call."""
    from sqlalchemy.exc import TimeoutError
    from preloop.services import mcp_client_usage

    def unavailable() -> None:
        raise TimeoutError("Fixture pool timeout")

    monkeypatch.setattr(mcp_client_usage, "get_session_factory", unavailable)
    mcp_client_usage.record_client_use(
        str(uuid4()), str(uuid4()), "records", tool_calls=calls
    )
