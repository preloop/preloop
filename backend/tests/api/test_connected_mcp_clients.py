"""Signed-in MCP clients are listed and revoked at membership scope."""

from uuid import uuid4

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
