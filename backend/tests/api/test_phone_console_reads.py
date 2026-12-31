"""A paired phone reads the Inbox and Home as its owner, and nothing else."""

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.dependencies.models import Dependant
from fastapi.routing import iter_route_contexts
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from preloop.api.auth import get_current_active_user
from preloop.api.auth.approval_credentials import is_pairing_key
from preloop.api.endpoints import (
    console_briefing,
    console_inbox,
    console_navigation,
    console_plan,
)
from preloop.models import models
from preloop.models.crud import access_request, server_request
from tests.api import test_console_inbox_workers as workers
from tests.api.access_request_support import member, refusal
from tests.api.console_inbox_support import request, workflow
from tests.api.test_console_navigation import _seed
from tests.api.test_console_preferences import _member, _save
from tests.models.crud.test_overview_pulse import _audit

add = workers.add
parent = workers.parent
Worker = workers.Worker

CONSOLE = "/api/v1/console"
BRIEFING = CONSOLE + "/briefing"
BRIEFINGS = [
    BRIEFING + "/usage",
    BRIEFING + "/activity",
    BRIEFING + "/delivery",
    BRIEFING + "/compliance",
    BRIEFING + "/gateway",
    BRIEFING + "/inventory",
    BRIEFING + "/inventory/page",
]
READS = [
    CONSOLE + "/inbox",
    CONSOLE + "/inbox/count",
    CONSOLE + "/inbox/dismissed",
    CONSOLE + "/plan",
    *BRIEFINGS,
]
#: The page needs a tab. The other reads ignore no parameter, so only it gets one.
PARAMS = {BRIEFING + "/inventory/page": {"tab": "agents"}}
#: Read from the clock on each request, and different on the next one.
CLOCK = {"as_of", "since", "until", "prior_since", "prior_until", "buckets"}

PAIRED = [{"device_token": "example-device"}]
DECIDING = ["decide_approvals", {"device_token": None}]


def api_key(scopes: list[Any], **context: Any) -> models.ApiKey:
    """An unsaved key as authentication attaches it."""
    return models.ApiKey(
        id=uuid4(),
        scopes=scopes,
        context_data=context or None,
        created_at=datetime.now(UTC),
    )


def get(client: TestClient, path: str) -> Any:
    """Call one read with the parameters it needs."""
    return client.get(path, params=PARAMS.get(path))


def steady(value: Any) -> Any:
    """Drop what follows the clock, at every depth."""
    if isinstance(value, dict):
        return {k: steady(v) for k, v in value.items() if k not in CLOCK}
    return [steady(v) for v in value] if isinstance(value, list) else value


@pytest.mark.parametrize(
    ("scopes", "context", "expected"),
    [
        (PAIRED, {}, True),
        (DECIDING, {}, True),
        ([], {}, False),
        (["decide_approvals"], {}, False),
        (["*", {"device_token": None}], {}, False),
        ([{"device_token": None, "other": 1}], {}, False),
        (PAIRED, {"managed_agent_id": "example"}, False),
        (PAIRED, {"flow_execution_id": "example"}, False),
    ],
)
def test_only_a_key_written_by_pairing_is_a_phone(
    scopes: list[Any], context: dict[str, Any], expected: bool
) -> None:
    """A personal, agent or wildcard key is not a phone."""
    assert is_pairing_key(api_key(scopes, **context)) is expected
    assert not is_pairing_key(None)


@pytest.fixture
def work(
    db_session: Session,
    client: TestClient,
    test_user: models.User,
    add: Callable[..., Worker],
) -> models.User:
    """Fill the Inbox and Home with this person's work and a colleague's."""
    peer = _member(db_session, test_user.account_id)
    request(db_session, test_user, workflow(db_session, test_user))
    add("failed")
    add("needs_owner")
    now = datetime.now(UTC)
    for person, name in ((test_user, "own_example"), (peer, "peer_example")):
        agent = _seed(db_session, person, "agent")
        agent.owner_user_id = person.id
        agent.display_name = name
        _audit(
            db_session,
            person.account_id,
            "tool_call",
            "executed",
            now - timedelta(minutes=5),
            {"managed_agent_id": str(agent.id)},
            name,
        )
    db_session.flush()
    return peer


@pytest.mark.parametrize("rights", [None, ["view_agents", "view_approvals"], []])
def test_a_phone_reads_what_its_owner_reads(
    client: TestClient,
    test_user: models.User,
    work: models.User,
    monkeypatch: pytest.MonkeyPatch,
    rights: list[str] | None,
) -> None:
    """Every read is the same as in the console, with any permissions.

    Without permissions one read is a refusal, and that is the same too.
    """
    _save(client, new_console=True)
    if rights is not None:
        for module in (
            console_inbox,
            console_briefing,
            console_navigation,
            console_plan,
        ):
            monkeypatch.setattr(module, "members_have_full_access", lambda: False)
            monkeypatch.setattr(module, "get_user_permissions", lambda *_: rights)
    for path in READS:
        console = get(client, path)
        assert console.status_code == 200 or rights == [], (path, console.text)
        with monkeypatch.context() as patch:
            patch.setitem(vars(test_user), "_auth_api_key", api_key(DECIDING))
            phone = get(client, path)
        assert phone.status_code == console.status_code, (path, phone.text)
        if phone.status_code == 200:
            assert phone.headers["cache-control"] == "private, no-store"
        body, expected = steady(phone.json()), steady(console.json())
        if path == CONSOLE + "/inbox/count":
            # The one addition, because these three stay in the console.
            assert expected.pop("web_only") is None
            assert set(body.pop("web_only").values()) == {0}
        assert body == expected, path


def test_home_does_not_ask_a_phone_for_the_new_console(
    client: TestClient, test_user: models.User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The switch is about the browser. A session still needs it."""
    for path in BRIEFINGS:
        assert get(client, path).status_code == 403
        with monkeypatch.context() as patch:
            patch.setitem(vars(test_user), "_auth_api_key", api_key(PAIRED))
            assert get(client, path).status_code == 200, path


@pytest.mark.parametrize(
    "key",
    [
        api_key([]),
        api_key(["decide_approvals"]),
        api_key(["*"]),
        api_key(["mcp:read", "mcp:write"]),
        api_key(PAIRED, managed_agent_id="example"),
        api_key(PAIRED, flow_execution_id="example"),
        api_key([], managed_agent_id="example"),
    ],
    ids=["personal", "deciding", "all", "mcp", "agent-paired", "flow-paired", "agent"],
)
def test_every_other_key_is_refused(
    client: TestClient,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
    key: models.ApiKey,
) -> None:
    """Ordinary keys and managed execution credentials stay out."""
    _save(client, new_console=True)
    monkeypatch.setitem(vars(test_user), "_auth_api_key", key)
    for path in READS:
        response = get(client, path)
        assert response.status_code == 403, path
        assert response.json()["detail"] == "Sign in to use the console."


def test_a_member_kept_to_own_work_reads_only_that(
    client: TestClient,
    test_user: models.User,
    work: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A colleague's work does not come through the key."""
    monkeypatch.setitem(vars(test_user), "_auth_api_key", api_key(DECIDING))
    path = BRIEFING + "/activity"
    everyone = get(client, path)
    assert "own_example" in everyone.text and "peer_example" in everyone.text
    assert get(client, CONSOLE + "/inbox/count").json()["by_kind"]["questions"] == 1

    from preloop.services import member_scope

    # Whoever manages agents sees every agent. This member does not.
    rights = ["view_agents", "view_approvals", "view_runtime_sessions"]
    for module in (console_inbox, console_briefing, console_navigation, console_plan):
        monkeypatch.setattr(module, "members_have_full_access", lambda: False)
        monkeypatch.setattr(module, "get_user_permissions", lambda *_: rights)
    for module in (console_inbox, console_briefing, member_scope):
        monkeypatch.setattr(module, "own_work_user_id", lambda *_: test_user.id)
    assert "own_example" in get(client, path).text
    for read in READS:
        response = get(client, read)
        assert response.status_code == 200, read
        assert "peer_example" not in response.text, read
    # The two workers belong to a session that nobody claims.
    assert get(client, CONSOLE + "/inbox/count").json()["by_kind"]["questions"] == 0


def test_requests_for_access_stay_in_the_console(
    db_session: Session,
    client: TestClient,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The key gets no access request or server request from any read."""
    account = db_session.get(models.Account, test_user.account_id)
    assert account is not None
    account.primary_user_id = test_user.id
    person = member(db_session, test_user)
    refused = access_request.refusal(db_session, person, refusal(db_session, person).id)
    access_request.submit(db_session, person, refused, "Private access reason")
    server_request.submit(
        db_session,
        person,
        server_key="Example Wiki",
        name="Example Wiki",
        reason="Private server reason",
    )
    db_session.commit()
    kinds = {row["kind"] for row in get(client, READS[0]).json()["items"]}
    assert kinds == {"access"}
    monkeypatch.setitem(vars(test_user), "_auth_api_key", api_key(DECIDING))
    assert get(client, READS[0]).json()["items"] == []
    assert get(client, READS[1]).json()["by_kind"]["access"] == 0
    for path in READS:
        text = get(client, path).text
        assert "Example Wiki" not in text and "Private" not in text, path


def _uses(dependant: Dependant, target: Callable[..., Any]) -> bool:
    """Whether a route asks for this dependency, directly or through another."""
    return dependant.call is target or any(
        _uses(child, target) for child in dependant.dependencies
    )


def _depending(app: FastAPI, target: Callable[..., Any]) -> set[tuple[str, str]]:
    """Every method and path whose route asks for this dependency."""
    return {
        (method, str(route.path))
        for route in iter_route_contexts(app.routes)
        if isinstance(getattr(route, "dependant", None), Dependant)
        and _uses(route.dependant, target)
        for method in route.methods or ()
    }


def test_no_other_route_opens(
    app: FastAPI,
    client: TestClient,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Only these reads and Inbox dismissal admit a paired phone."""
    opened = _depending(app, console_navigation.reader_id)
    assert opened == {("GET", path) for path in READS} | {
        ("POST", CONSOLE + "/inbox/dismiss"),
    }

    _save(client, new_console=True)
    monkeypatch.setitem(vars(test_user), "_auth_api_key", api_key(DECIDING))
    closed = _depending(app, console_navigation.operator_id)
    assert ("PUT", BRIEFING + "/delivery/definition") in closed
    assert ("PATCH", CONSOLE + "/plan/steps/{key}") in closed
    for method, path in sorted(closed):
        for name in ("{key}", "{choice}"):
            path = path.replace(name, "approve")
        response = client.request(method, path)
        assert response.status_code == 403, (method, path, response.text)


def test_a_phone_paired_for_real(
    app: FastAPI,
    client: TestClient,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The key from the QR code signs in through the usual authentication."""
    monkeypatch.setattr(
        "preloop.services.websocket_manager.manager.broadcast_json", AsyncMock()
    )
    code = client.get("/api/v1/notification-preferences/me/qr-code").json()["token"]
    paired = client.post(
        "/api/v1/notification-preferences/register-via-token",
        params={"token": code},
        json={"platform": "ios"},
    )
    assert paired.status_code == 200, paired.text
    app.dependency_overrides.pop(get_current_active_user)
    try:
        client.headers["Authorization"] = f"Bearer {paired.json()['api_key']}"
        for path in READS:
            response = get(client, path)
            assert response.status_code == 200, (path, response.text)
        assert client.get(CONSOLE + "/navigation").status_code == 403
        assert client.put(BRIEFING + "/delivery/definition").status_code == 403
        client.headers["Authorization"] = "Bearer " + "a" * 40
        assert get(client, READS[0]).status_code == 401
    finally:
        vars(test_user).pop("_auth_api_key", None)
