"""Approval payloads remain permission gated even without topic subscriptions."""

from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest
from fastapi import HTTPException

from preloop.models import models
from preloop.api.endpoints.websockets import _set_approval_visibility
from preloop.services.websocket_manager import WebSocketManager


@pytest.mark.asyncio
@pytest.mark.parametrize("subscribed", [False, True])
async def test_approval_visibility_is_independent_of_subscription(
    subscribed: bool,
) -> None:
    manager = WebSocketManager()
    socket = MagicMock(send_text=AsyncMock())
    connection = await manager.connect_with_account(socket, "account-example")
    if subscribed:
        manager.subscribe(connection, "approvals")
    payload = {"type": "approval_created", "tool_args": {"path": "/workspace/example"}}
    await manager.broadcast_json(payload, account_id="account-example")
    socket.send_text.assert_not_awaited()
    manager.approval_visibility[connection] = True
    await manager.broadcast_json(payload, account_id="account-example")
    socket.send_text.assert_awaited_once()
    manager.disconnect(connection)
    assert connection not in manager.approval_visibility


def test_opening_a_page_records_no_refusal(monkeypatch: pytest.MonkeyPatch) -> None:
    """protects=a member who opens a page leaves no "Refused" event for rights
    they never used; fails_when=the live connection asks through the endpoint
    check, which audits every refusal; no_claim=real requests, still audited."""
    from preloop.api.endpoints import websockets
    from preloop.plugins import account_hooks
    from preloop.services import work_selection

    held = {"view_users"}
    monkeypatch.setattr(
        work_selection, "has_permission", lambda user, name, db: name in held
    )
    user = models.User(id=uuid4(), account_id=uuid4())
    assert websockets._presence_visibility(current_user=user, db=MagicMock())
    assert not websockets._approval_visibility(current_user=user, db=MagicMock())
    # The account settings can refuse what the role grants.
    monkeypatch.setattr(
        account_hooks, "_authorizer", lambda *_: account_hooks.Decision("deny")
    )
    assert not websockets._presence_visibility(current_user=user, db=MagicMock())
    for check in (websockets._presence_visibility, websockets._approval_visibility):
        assert not hasattr(check, "__wrapped__")


@pytest.mark.asyncio
async def test_reauthentication_revokes_old_approval_visibility() -> None:
    manager = WebSocketManager()
    manager.approval_visibility["connection-example"] = True
    with (
        patch("preloop.api.endpoints.websockets.manager", manager),
        patch(
            "preloop.api.endpoints.websockets.run_db_async",
            new=AsyncMock(side_effect=HTTPException(403, "Permission denied")),
        ),
    ):
        await _set_approval_visibility("connection-example", MagicMock())
    assert manager.approval_visibility["connection-example"] is False
