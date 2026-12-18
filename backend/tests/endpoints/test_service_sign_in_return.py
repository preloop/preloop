"""Check the destination of a verified dedicated sign-in without a provider."""

from html import unescape
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from sqlalchemy.orm import Session
from starlette.requests import Request

from preloop.api.endpoints import mcp_servers
from preloop.models.crud.upstream_mcp_oauth import OAuthSnapshot


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["agent", "key"])
@pytest.mark.parametrize("denied", [True, False])
async def test_service_sign_in_return(
    monkeypatch: pytest.MonkeyPatch, db_session: Session, kind: str, denied: bool
) -> None:
    """Return to the same server and principal after denial or exchange."""
    server, target = uuid4(), uuid4()
    snapshot = OAuthSnapshot(
        server,
        uuid4(),
        1,
        "https://example.com/mcp",
        "http-streaming",
        {},
        connection_id=uuid4(),
        agent_id=target if kind == "agent" else None,
        api_key_id=target if kind == "key" else None,
    )
    store = Mock()
    store.consume.return_value = snapshot
    store.complete.return_value = True
    exchange = AsyncMock(return_value={})
    monkeypatch.setattr(mcp_servers, "crud_upstream_mcp_oauth", store)
    monkeypatch.setattr(mcp_servers, "request_tokens", exchange)
    monkeypatch.setattr(mcp_servers, "_evict_mcp_client", AsyncMock())
    monkeypatch.setenv("PRELOOP_URL", "https://example.com")

    response = await mcp_servers.mcp_server_oauth_callback(
        Request({"type": "http", "headers": [], "query_string": b"state=fixture"}),
        state="fixture",
        code=None if denied else "synthetic",
        error="access_denied" if denied else None,
        error_description=None,
        iss=None,
        db=db_session,
    )
    path = (
        f"/console/agents/{target}?tab=credentials&assign={server}"
        if kind == "agent"
        else f"/console/settings/api-keys/{target}?assign={server}"
    )
    if denied:
        exchange.assert_not_awaited()
        store.complete.assert_not_called()
        assert response.status_code == 400
        label = "Back to agent" if kind == "agent" else "Back to API key"
        assert f'href="{path}">{label}</a>' in unescape(bytes(response.body).decode())
    else:
        exchange.assert_awaited_once()
        store.complete.assert_called_once_with(db_session, snapshot, {})
        assert response.status_code == 302
        assert response.headers["location"] == "https://example.com" + path
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["referrer-policy"] == "no-referrer"
