"""What a member reads after adding an internal address, while they are blocked."""

from __future__ import annotations

import socket
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from preloop.api.endpoints import mcp_servers
from preloop.config import settings
from preloop.models import models
from preloop.services.event_webhooks.targets import (
    INTERNAL_ADDRESS_MESSAGE,
    INTERNAL_TARGET_MESSAGE,
    RUNNER_GUIDE_URL,
)
from tests.permission_helpers import grant_permission

REFUSAL = {"code": "internal_address", "message": INTERNAL_ADDRESS_MESSAGE}


@pytest.fixture
def guarded(monkeypatch: pytest.MonkeyPatch) -> None:
    """Turn the setting on."""
    monkeypatch.setattr(settings, "outbound_block_private_targets", True)


@pytest.fixture(autouse=True)
def may_manage(db_session: Session, test_user: models.User) -> None:
    """Role checks can be active when this suite runs with plugins."""
    for permission in (
        "create_mcp_servers",
        "edit_mcp_servers",
        "view_mcp_servers",
        "manage_policies",
        "manage_approval_workflows",
        "manage_webhooks",
    ):
        grant_permission(db_session, test_user, permission)


@pytest.fixture(params=["open", "closed"])
def address(request: pytest.FixtureRequest) -> Iterator[str]:
    """A loopback address where something listens, and one where nothing does."""
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        if request.param == "open":
            sock.listen()
            sock.setblocking(False)
        yield f"http://127.0.0.1:{sock.getsockname()[1]}/mcp"
        if request.param == "open":
            with pytest.raises(BlockingIOError):
                sock.accept()


def _server(url: str, **fields: Any) -> dict[str, Any]:
    return {
        "name": "Local docs",
        "url": url,
        "transport": "http-streaming",
        "auth_type": "none",
        **fields,
    }


def test_the_sentence_names_the_runner_and_its_guide() -> None:
    """Plain words, a way forward and nothing about the network."""
    assert "internal address" in INTERNAL_ADDRESS_MESSAGE
    assert "runner" in INTERNAL_ADDRESS_MESSAGE
    assert INTERNAL_ADDRESS_MESSAGE.endswith(RUNNER_GUIDE_URL)


@pytest.mark.parametrize(
    ("path", "fields"),
    [
        ("/api/v1/mcp-servers/check", {}),
        ("/api/v1/mcp-servers?refuse_internal=true", {}),
        ("/api/v1/mcp-servers/reviewed/create", {"connection_mode": "shared"}),
    ],
)
def test_adding_an_internal_server_is_refused_and_not_saved(
    guarded: None,
    client: TestClient,
    db_session: Session,
    address: str,
    path: str,
    fields: dict[str, Any],
) -> None:
    """The same answer whether or not something listens, and no connection."""
    response = client.post(path, json=_server(address, **fields))
    assert response.status_code == 422, response.text
    assert response.json()["detail"] == REFUSAL
    assert db_session.query(models.MCPServer).filter_by(url=address).count() == 0


def test_a_plain_create_saves_the_server_with_the_sentence(
    guarded: None, client: TestClient, address: str
) -> None:
    """An import of several servers must be able to go on with the next one."""
    response = client.post("/api/v1/mcp-servers", json=_server(address))
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["status"] == "error"
    assert body["last_error"] == INTERNAL_ADDRESS_MESSAGE


def test_moving_a_server_to_an_internal_address_is_refused(
    guarded: None, client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """A rename of a saved internal server still works."""
    server = models.MCPServer(
        account_id=test_user.account_id,
        name="Docs",
        url="http://10.0.0.5/mcp",
        transport="http-streaming",
        auth_type="none",
        status="error",
    )
    db_session.add(server)
    db_session.flush()
    path = f"/api/v1/mcp-servers/{server.id}"
    response = client.put(path, json={"url": "http://[::ffff:7f00:1]/mcp"})
    assert response.status_code == 422, response.text
    assert response.json()["detail"] == REFUSAL
    renamed = client.put(path, json={"name": "Old docs", "url": server.url})
    assert renamed.status_code == 200, renamed.text


def test_a_create_asks_for_the_address_once(
    guarded: None, client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two lookups could disagree, and save what should have been refused."""
    answers = iter([False, True])
    monkeypatch.setattr(mcp_servers, "is_internal_target", lambda url: next(answers))
    monkeypatch.setattr(
        mcp_servers, "_validate_server_connection", AsyncMock(return_value=None)
    )
    response = client.post(
        "/api/v1/mcp-servers?refuse_internal=true",
        json=_server("https://changing.example/mcp"),
    )
    assert response.status_code == 201, response.text
    assert response.json()["last_error"] != REFUSAL["message"]
    assert next(answers) is True, "the address was asked for twice"


def test_an_update_resolves_before_it_locks(
    guarded: None, client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A slow name must not hold the row for everyone else."""
    order: list[str] = []
    lock = mcp_servers._lock_server_for_edit

    def locked(*args: Any, **kwargs: Any) -> Any:
        order.append("lock")
        return lock(*args, **kwargs)

    def internal(url: str) -> bool:
        order.append("resolve")
        return False

    monkeypatch.setattr(mcp_servers, "_lock_server_for_edit", locked)
    monkeypatch.setattr(mcp_servers, "is_internal_target", internal)
    client.put(
        f"/api/v1/mcp-servers/{uuid4()}", json={"url": "https://slow.example/mcp"}
    )
    assert order == ["resolve", "lock"]


def test_an_approval_route_says_its_webhook_is_internal(
    guarded: None, client: TestClient, address: str
) -> None:
    """Create and update, and an unrelated edit is not in the way."""
    base = "/api/v1/approval-workflows"
    route = {
        "name": "Hook",
        "approval_type": "webhook",
        "approval_config": {"webhook_url": address},
    }
    response = client.post(base, json=route)
    assert response.status_code == 400, response.text
    assert response.json()["detail"] == INTERNAL_TARGET_MESSAGE

    route["approval_config"] = {"webhook_url": "https://93.184.216.34/hook"}
    created = client.post(base, json=route)
    assert created.status_code in {200, 201}, created.text
    path = f"{base}/{created.json()['id']}"
    moved = client.put(path, json={"approval_config": {"webhook_url": address}})
    assert moved.status_code == 400, moved.text
    assert client.put(path, json={"name": "Renamed"}).status_code == 200


def test_an_event_webhook_says_its_address_is_internal(
    guarded: None, client: TestClient, address: str
) -> None:
    """The shared setting covers webhooks without their own switch."""
    response = client.post(
        "/api/v1/event-webhooks/endpoints",
        json={"url": address, "event_types": ["approval.decided"]},
    )
    assert response.status_code == 400, response.text
    assert response.json()["detail"] == INTERNAL_TARGET_MESSAGE


def test_the_setting_is_off_by_default(client: TestClient) -> None:
    """A self-hosted install keeps its private servers."""
    response = client.post(
        "/api/v1/mcp-servers?refuse_internal=true",
        json=_server("http://127.0.0.1:9/mcp"),
    )
    assert response.status_code == 201, response.text
    assert response.json()["last_error"] != INTERNAL_ADDRESS_MESSAGE


def test_both_consoles_know_the_sentence() -> None:
    """The consoles recognise a saved error by its exact words."""
    source = (
        Path(__file__).parents[3] / "frontend/src/utils/internal-address.ts"
    ).read_text()
    sentence, _, _ = INTERNAL_ADDRESS_MESSAGE.partition(RUNNER_GUIDE_URL)
    first, second = sentence.split(". ", 1)
    assert f"'{first}. '" in source
    assert f"`{second}$" in source
    assert f"'{RUNNER_GUIDE_URL}'" in source
