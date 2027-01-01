"""Exercise the person-only Settings actions through the API."""

from datetime import UTC, datetime, timedelta
from unittest.mock import Mock
from urllib.parse import parse_qs, urlparse
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from preloop.models import models
from preloop.models.crud import agent_hold
from sqlalchemy.orm import Session

STOP = "/api/v1/account/kill-switch"
KEYS = "/api/v1/auth/api-keys"
DRAFT = {"name": "Report reader", "access": "read", "days": 30}


@pytest.fixture
def person(test_user: models.User) -> models.User:
    """Simulate the JWT dependency's verified console session."""
    vars(test_user)["_auth_session_digest"] = "browser"
    return test_user


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("_auth_api_key", object()),
        ("_auth_cli_session", True),
        ("_auth_bound_channel_action", True),
        ("_auth_session_digest", None),
    ],
)
def test_non_person_cannot_resume_or_reveal(
    client: TestClient, person: models.User, field: str, value: object
) -> None:
    """Prior approval or access to the owner cannot restore agent authority."""
    assert client.post(f"{STOP}/activate", json={}).is_success
    review = client.post(f"{KEYS}/review", json=DRAFT).json()
    vars(person)[field] = value
    for scopes in (["tools"], ["gateway"], ["flows"], ["tools", "gateway", "flows"]):
        response = client.post(f"{STOP}/deactivate", json={"scopes": scopes})
        assert response.status_code == 403
    assert len(client.get(f"{STOP}/status").json()["scopes"]) == 3
    assert client.post(f"{KEYS}/reveal", json={**DRAFT, **review}).status_code == 403


def test_stop_receipts_and_holds(
    client: TestClient, person: models.User, db_session: Session
) -> None:
    """Stop requests remain pending until the runtime confirms termination."""
    hold = agent_hold.freeze(
        db_session,
        account_id=person.account_id,
        user_id=person.id,
        request_id=uuid4(),
        revision="1",
        digest="pending",
        expires_at=datetime.now(UTC) + timedelta(minutes=5),
        payload={},
        held=True,
    )
    flow = models.Flow(
        account_id=person.account_id,
        name="Review",
        agent_type="codex",
        prompt_template="task",
        trigger_event_source="manual",
        agent_config={},
    )
    db_session.add(flow)
    db_session.flush()
    run = models.FlowExecution(flow_id=flow.id, status="RUNNING")
    db_session.add(run)
    db_session.commit()
    status = client.post(f"{STOP}/activate", json={}).json()
    assert status["checked_at"]
    assert status["account_id"] == str(person.account_id)
    db_session.refresh(hold)
    assert hold.status == "cancelled"
    scope = next(item for item in status["scopes"] if item["scope"] == "flows")
    assert scope["stop_requested"] == 1
    assert scope["stop_confirmed"] == 0
    operation = scope["operation_id"]
    assert operation
    assert {item["operation_id"] for item in status["scopes"]} == {operation}
    assert all(item["checked_at"] == status["checked_at"] for item in status["scopes"])
    repeated = client.post(f"{STOP}/activate", json={}).json()
    assert {item["operation_id"] for item in repeated["scopes"]} == {operation}
    run.stop_confirmed_at = datetime.now(UTC)
    db_session.commit()
    refreshed = client.get(f"{STOP}/status").json()
    assert (
        next(item for item in refreshed["scopes"] if item["scope"] == "flows")[
            "stop_confirmed"
        ]
        == 1
    )
    assert client.post(f"{STOP}/deactivate", json={"scopes": ["gateway"]}).is_success
    assert hold.status == "cancelled"
    again = client.post(f"{STOP}/activate", json={}).json()
    for item in again["scopes"]:
        assert (item["operation_id"] == operation) == (item["scope"] != "gateway")


def test_reveal_exactly_once(client: TestClient, person: models.User) -> None:
    """Review is tied to scope, browser and expiry, with no reusable key material."""
    review = client.post(f"{KEYS}/review", json=DRAFT)
    assert review.is_success
    assert "key" not in review.json()
    grant = {**DRAFT, **review.json()}
    assert (
        client.post(f"{KEYS}/reveal", json={**grant, "access": "write"}).status_code
        == 409
    )
    vars(person)["_auth_session_digest"] = "different"
    assert client.post(f"{KEYS}/reveal", json=grant).status_code == 409
    vars(person)["_auth_session_digest"] = "browser"
    result = client.post(f"{KEYS}/reveal", json=grant)
    assert result.is_success
    assert result.headers["cache-control"] == "no-store"
    issued = result.json()
    assert issued["scopes"] == ["mcp:read"]
    assert issued["key"] not in client.get(KEYS).text
    assert client.post(f"{KEYS}/reveal", json=grant).status_code == 409
    assert client.delete(f"{KEYS}/{issued['id']}").is_success
    assert client.post(f"{KEYS}/reveal", json=grant).status_code == 409


def test_consent_rechecks_callback_and_scopes(
    client: TestClient, person: models.User
) -> None:
    """A changed destination, challenge or scope must never receive a grant."""
    path = "/api/v1/auth/oauth-consent"
    body = {
        "client_id": "cli",
        "redirect_uri": "http://localhost:9000/callback",
        "scopes": "mcp:read",
        "code_challenge": "challenge",
    }
    review = client.post(path + "/review", json=body)
    assert review.is_success
    assert "code" not in review.json()
    for field in ("scopes", "redirect_uri", "code_challenge", "client_id", "state"):
        response = client.post(
            path + "/allow",
            json={**body, field: "changed"},
            headers={"X-Console-Review": review.json()["handle"]},
        )
        assert response.status_code == 409
    assert (
        client.post(
            path + "/review", json={**body, "redirect_uri": "https://example.com"}
        ).status_code
        == 400
    )


def test_windowed_inventory(
    client: TestClient, person: models.User, db_session: Session
) -> None:
    """The row and count requests agree across a page boundary and retirement."""
    from preloop.models.crud import crud_api_key

    for i in range(52):
        crud_api_key.issue(
            db_session,
            obj_in={
                "account_id": person.account_id,
                "user_id": person.id,
                "name": f"Reader {i:02}",
                "is_active": i != 51,
                "scopes": ["decide_approvals", {"device_token": "private-device"}]
                if i == 0
                else [],
            },
            commit=False,
        )
    db_session.commit()
    url = KEYS + "/inventory"
    first = client.get(url + "?sort=name")
    assert len(first.json()) == 50
    assert "private-device" not in first.text
    assert first.json()[0]["scopes"] == ["decide_approvals"]
    detail = client.get(f"{KEYS}/{first.json()[0]['id']}")
    assert detail.json()["scopes"] == ["decide_approvals"]
    assert "private-device" not in client.get(KEYS).text
    assert first.headers["x-next-cursor"] == "50"
    assert client.get(url + "?offset=50&sort=name").json()[0]["name"] == "Reader 50"
    for state, matched in (("active", 51), ("retired", 1), ("all", 52)):
        assert client.get(url + f"/count?state={state}").json() == {
            "matched": matched,
            "total": 52,
        }
    assert client.get(url + "?state=retired&q=50").json() == []
    assert client.get(url + "/count?state=retired&q=51").json()["matched"] == 1


def test_stale_recovery_and_different_account(
    client: TestClient, person: models.User
) -> None:
    """A second tab cannot re-enable a newer stop or stop a different account."""
    assert (
        client.post(
            f"{STOP}/activate", json={"expected_account_id": str(uuid4())}
        ).status_code
        == 409
    )
    stopped = client.post(f"{STOP}/activate", json={}).json()
    reviewed = {row["scope"]: row["activated_at"] for row in stopped["scopes"]}
    recovery = {"scopes": ["gateway"], "expected_activation": reviewed}
    assert client.post(f"{STOP}/deactivate", json=recovery).is_success
    assert client.post(f"{STOP}/activate", json={}).is_success
    assert client.post(f"{STOP}/deactivate", json=recovery).status_code == 409
    assert len(client.get(f"{STOP}/status").json()["scopes"]) == 3


def test_consumed_consent(client: TestClient, person: models.User) -> None:
    """A callback is issued at most once per approved review."""
    from unittest.mock import patch

    path = "/api/v1/auth/oauth-consent"
    body = {
        "client_id": "cli",
        "redirect_uri": "http://localhost:9000/callback",
        "scopes": "mcp:read",
        "code_challenge": "challenge",
    }
    headers = {
        "X-Console-Review": client.post(path + "/review", json=body).json()["handle"]
    }
    with (
        patch(
            "preloop.services.authentication_policy.request_authentication_context",
            return_value={},
        ),
        patch("preloop.api.endpoints.oauth_consent._get_oauth_provider") as provider,
    ):
        issue = provider.return_value.create_authorization_code_for_user
        issue.return_value = "synthetic"
        assert client.post(path + "/allow", json=body, headers=headers).is_success
        assert (
            client.post(path + "/allow", json=body, headers=headers).status_code == 409
        )
        issue.assert_called_once()


def test_expired_review_and_forbidden_scopes(
    client: TestClient, person: models.User
) -> None:
    """Unreviewed capabilities and expired handles cannot produce a key."""
    from unittest.mock import patch

    assert (
        client.post(KEYS + "/review", json={**DRAFT, "scopes": ["*"]}).status_code
        == 422
    )
    with patch("preloop.services.key_reveal.time.time", return_value=1):
        review = client.post(KEYS + "/review", json=DRAFT).json()
    assert client.post(KEYS + "/reveal", json={**DRAFT, **review}).status_code == 409
    draft = {**DRAFT, "access": "personal", "tool_set_id": str(uuid4())}
    assert client.post(KEYS + "/review", json=draft).status_code == 403


def test_paged_seats(client: TestClient, person: models.User) -> None:
    """Empty seat pages do not invent provider logins."""
    path = "/api/v1/account/subscriptions/seats"
    assert client.get(path + "/count").json() == {"matched": 0, "total": 0}
    assert client.get(path).json()["provider_subscriptions"] == []
    assert client.get(path + "?limit=51").status_code == 422


def test_reviewed_agent_key(
    client: TestClient, person: models.User, db_session: Session
) -> None:
    """Issue a discovery-only key to an active agent and remove its binding."""
    from preloop.models.crud import crud_managed_agent_credential, tool_sets

    agent = client.post("/api/v1/agents", json={"display_name": "Report agent"})
    assert agent.status_code == 201
    agent_id = agent.json()["id"]
    selected = tool_sets.save(
        db_session,
        person.account_id,
        person.id,
        None,
        name="Reports",
        slug="reports",
        description="",
        enabled=True,
        include_builtins=True,
        members=set(),
        read_only=True,
    )
    draft = {**DRAFT, "agent_id": agent_id, "tool_set_id": str(selected.id)}
    review = client.post(KEYS + "/review", json=draft)
    assert review.is_success
    selected.include_builtins = False
    db_session.commit()
    assert (
        client.post(KEYS + "/reveal", json={**draft, **review.json()}).status_code
        == 409
    )
    review = client.post(KEYS + "/review", json=draft)
    result = client.post(KEYS + "/reveal", json={**draft, **review.json()})
    assert result.is_success
    key = result.json()
    assert key["scopes"] == ["mcp:read"]
    assert key["key"].startswith("agt_")
    inventory = client.get(KEYS + "/inventory").json()
    assert inventory[0]["tool_set_id"] == str(selected.id)
    assert inventory[0]["managed_agent_id"] == agent_id
    assert client.delete(f"{KEYS}/{key['id']}").is_success
    assert not crud_managed_agent_credential.list_for_agent(
        db_session, account_id=str(person.account_id), agent_id=agent_id
    )


def test_decline_callback(client: TestClient, person: models.User) -> None:
    """Deny only at the registered destination and consume the review."""
    from urllib.parse import parse_qs, urlparse

    body = {
        "client_id": "cli",
        "redirect_uri": "http://localhost:9000/callback",
        "state": "example",
    }
    path = "/api/v1/auth/oauth-consent"
    review = client.post(path + "/review", json=body).json()
    headers = {"X-Console-Review": review["handle"], "X-Console-Decision": "decline"}
    response = client.post(path + "/allow", json=body, headers=headers)
    assert response.is_success
    callback = urlparse(response.json()["redirect_url"])
    assert callback.hostname == "localhost"
    assert parse_qs(callback.query) == {
        "error": ["access_denied"],
        "state": ["example"],
    }
    assert client.post(path + "/allow", json=body, headers=headers).status_code == 409


def test_registered_native_consent_return(
    client: TestClient, person: models.User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Bind the native return to the exact registration at review and decision."""
    from preloop.api.auth.jwt import create_access_token
    from preloop.models.crud.oauth_mcp_client import crud_oauth_mcp_client

    native = "com.example.app:/oauth/return"
    app = models.OAuthMCPClient(client_id="sample", redirect_uris=[native])
    monkeypatch.setattr(crud_oauth_mcp_client, "get_by_client_id", lambda *a, **k: app)
    path = "/api/v1/auth/oauth-consent"
    body = {
        "client_id": "sample",
        "redirect_uri": native,
        "state": "example",
        "code_challenge": "a" * 43,
    }
    for change in (
        {"redirect_uri": native + "x"},
        {"code_challenge": ""},
        {"state": ""},
    ):
        assert client.post(path + "/review", json={**body, **change}).status_code == 400
    review = client.post(path + "/review", json=body)
    assert review.status_code == 200
    headers = {
        "X-Console-Review": review.json()["handle"],
        "X-Console-Decision": "decline",
    }
    app.redirect_uris = []
    assert client.post(path + "/allow", json=body, headers=headers).status_code == 400
    app.redirect_uris = [native]
    result = client.post(path + "/allow", json=body, headers=headers)
    assert result.status_code == 200
    assert result.json()["redirect_url"].split("?")[0] == native

    provider = Mock()
    provider.create_authorization_code_for_user.return_value = "synthetic"
    monkeypatch.setattr(
        "preloop.api.endpoints.oauth_consent._get_oauth_provider", lambda: provider
    )
    headers = {
        "X-Console-Review": client.post(path + "/review", json=body).json()["handle"]
    }
    headers["Authorization"] = "Bearer " + create_access_token({"sub": str(person.id)})
    allowed = client.post(path + "/allow", json=body, headers=headers)
    assert allowed.status_code == 200
    callback = urlparse(allowed.json()["redirect_url"])
    assert callback.geturl().split("?")[0] == native
    assert parse_qs(callback.query) == {"code": ["synthetic"], "state": ["example"]}
    assert client.post(path + "/allow", json=body, headers=headers).status_code == 409
    provider.create_authorization_code_for_user.assert_called_once()
