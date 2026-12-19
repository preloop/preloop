"""The grouped account response is complete and bounded."""

from typing import Any

import pytest
from preloop.plugins import account_hooks
from fastapi.testclient import TestClient
from sqlalchemy import event
from sqlalchemy.orm import Session

from preloop.schemas.subscription_quota import ProviderSubscriptionRead
from preloop.models import models
from preloop.models.crud import provider_subscription as subscriptions


def test_each_login_once_with_bounded_queries(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """protects: 200 logins appear once / fails_when: per-row reads or omissions
    / no_claim: provider lookup or latency.
    """
    secrets = [
        models.SecretReference(
            account_id=test_user.account_id,
            name=f"Login {i}",
            secret_kind="ai_model_credentials",
            backend_type="local_encrypted",
            meta_data={"credential_type": "oauth_openai_codex"},
        )
        for i in range(200)
    ]
    db_session.add_all(secrets)
    db_session.flush()
    ids = {str(secret.id) for secret in secrets}
    identity = subscriptions.ProviderIdentity(
        "openai", "plan", "member", test_user.email, "token_claims"
    )
    for secret in secrets[:3]:
        subscriptions.attach_login(
            db_session, test_user.account_id, secret.id, identity
        )
    for i, secret in enumerate(secrets[3:23]):
        email = f"member{i}@example.com"
        db_session.add(
            models.User(
                account_id=test_user.account_id,
                email=email,
                username=f"member-{i}",
                hashed_password="synthetic",
                is_active=True,
            )
        )
        db_session.flush()
        subscriptions.attach_login(
            db_session,
            test_user.account_id,
            secret.id,
            subscriptions.ProviderIdentity(
                "openai", f"plan-{i}", f"member-{i}", email, "token_claims"
            ),
        )
    queries: list[str] = []

    def record(conn: Any, cursor: Any, statement: str, *args: Any) -> None:
        if statement.lstrip().upper().startswith("SELECT"):
            queries.append(statement)

    connection = db_session.connection()
    event.listen(connection, "before_cursor_execute", record)
    try:
        response = client.get("/api/v1/account/subscriptions")
    finally:
        event.remove(connection, "before_cursor_execute", record)
    assert response.status_code == 200
    data = response.json()
    groups = data["provider_subscriptions"]
    login_ids = [
        i for group in groups for seat in group["seats"] for i in seat["login_ids"]
    ]
    assert len(login_ids) == 200 and set(login_ids) == ids
    assert len(groups) == 198
    actual = next(g for g in groups if len(g["seats"][0]["login_ids"]) == 3)
    assert actual["provider"] == "openai"
    assert all(r["provider"] == "openai-codex" for r in data["subscriptions"])
    schema = ProviderSubscriptionRead.model_json_schema()
    assert "openai-codex" in schema["properties"]["provider"]["description"]
    assert actual["owner"]["id"] == str(test_user.id)
    assert actual["seats"][0]["assigned_user"] == actual["owner"]
    rows = {r["id"]: r for r in data["subscriptions"]}
    for key in actual["seats"][0]["login_ids"]:
        assert rows[key]["seat_id"] == actual["seats"][0]["id"]
        assert rows[key]["subscription_id"] == actual["id"]
        assert rows[key]["identity"] == {
            "email": test_user.email,
            "source": "token_claims",
            "status": "resolved",
        }
    assert 4 <= len(queries) <= 12

    path = "/api/v1/account/subscriptions/seats"
    assert client.get(path + "/count").json() == {"matched": 198, "total": 198}
    assert client.get(path + "/count", params={"q": test_user.email}).json() == {
        "matched": 1,
        "total": 198,
    }
    filtered = client.get(path, params={"q": test_user.email, "limit": 1}).json()
    assert len(filtered["subscriptions"]) == 3
    assert filtered["provider_subscriptions"][0]["seats"] == actual["seats"]
    paged = []
    for offset in range(0, 200, 50):
        page = client.get(path, params={"offset": offset, "limit": 50})
        assert page.is_success
        paged.extend(row["id"] for row in page.json()["subscriptions"])
    assert len(paged) == 200 and set(paged) == ids
    initial = client.get(path, params={"limit": 50}).json()
    last = initial["provider_subscriptions"][-1]["seats"][-1]["id"]
    following = client.get(path, params={"limit": 50, "cursor": last}).json()
    assert [
        r["id"] for r in initial["subscriptions"] + following["subscriptions"]
    ] == paged[: len(initial["subscriptions"]) + len(following["subscriptions"])]


def test_view_cost_denial_hides_identity(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """protects: permission on seat email / fails_when: denied callers receive it
    / no_claim: an installation's role configuration.
    """
    seen: list[str] = []

    def authorizer(
        ctx: account_hooks.AuthorizationContext, action: str, resource: Any
    ) -> account_hooks.Decision:
        seen.append(action)
        return (
            account_hooks.Decision("deny")
            if action == "view_cost"
            else account_hooks.ALLOW
        )

    monkeypatch.setattr(account_hooks, "_authorizer", authorizer)
    response = client.get("/api/v1/account/subscriptions")
    assert response.status_code == 403
    assert "view_cost" in seen
    for route in ("seats", "seats/count"):
        denied = client.get(f"/api/v1/account/subscriptions/{route}")
        assert denied.status_code == 403
        assert "email" not in denied.text
    assert (
        "email" not in response.text and "provider_subscriptions" not in response.text
    )


def _org_connection(db: Session, user: models.User) -> models.ClaudeOrgConnection:
    """A Claude organization connection whose block omits model routing."""
    from uuid import uuid4

    from preloop.models.crud import crud_api_key

    token = "pk_" + uuid4().hex + uuid4().hex[:8]
    key = models.ApiKey(
        name="binding",
        key=token,
        key_hash=crud_api_key.build_key_hash(token),
        key_prefix=crud_api_key.build_key_prefix(token),
        scopes=[],
        account_id=user.account_id,
        user_id=user.id,
    )
    db.add(key)
    db.flush()
    connection = models.ClaudeOrgConnection(
        account_id=user.account_id,
        name="Example Team",
        claude_organization_uuid=str(uuid4()),
        api_key_id=key.id,
        allowed_email_domains=[],
        block_sections=["tools", "discovery"],
    )
    db.add(connection)
    db.flush()
    return connection


def _org_device(
    db: Session,
    connection: models.ClaudeOrgConnection,
    ref: str,
    email: str,
    member: models.User | None = None,
) -> models.ClaudeOrgDevice:
    from datetime import datetime, timezone

    device = models.ClaudeOrgDevice(
        account_id=connection.account_id,
        connection_id=connection.id,
        plugin_device_ref=ref * 64,
        user_ref=ref * 64,
        seat_email=email,
        member_user_id=member.id if member else None,
        identity_state="claimed",
        first_seen_at=datetime.now(timezone.utc),
        last_seen_at=datetime.now(timezone.utc),
    )
    db.add(device)
    db.flush()
    return device


def _org_seats(data: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        seat
        for group in data["provider_subscriptions"]
        for seat in group["seats"]
        if seat["usage_status"] == "no_usage_routed"
    ]


def test_enrolled_org_seats_listed_without_gateway_traffic(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """protects: org-route seats / fails_when: only gateway-learned seats show
    / no_claim: the seat's plan or quota.
    """
    connection = _org_connection(db_session, test_user)
    _org_device(db_session, connection, "a", "Jane.Doe@example.com", test_user)
    _org_device(db_session, connection, "b", "john.doe@example.com")
    _org_device(db_session, connection, "c", "jane.doe@example.com")
    db_session.commit()

    response = client.get("/api/v1/account/subscriptions")

    assert response.status_code == 200
    data = response.json()
    seats = _org_seats(data)
    assert sorted(s["email"] for s in seats) == [
        "jane.doe@example.com",
        "john.doe@example.com",
    ]
    jane = next(s for s in seats if s["email"].startswith("jane"))
    assert jane["assigned_user"]["id"] == str(test_user.id)
    assert jane["device_count"] == 2 and jane["login_ids"] == []
    assert all(s["source"] == "claude_org" for s in seats)
    group = next(g for g in data["provider_subscriptions"] if g["seats"] == seats)
    assert group["provider"] == "anthropic" and group["origin"] == "claude_org"


def test_org_seat_with_gateway_traffic_is_not_duplicated(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """protects: one row per seat / fails_when: the org route repeats a
    gateway-learned seat / no_claim: which evidence wins for the plan.
    """
    secret = models.SecretReference(
        account_id=test_user.account_id,
        name="Claude login",
        secret_kind="ai_model_credentials",
        backend_type="local_encrypted",
        meta_data={"credential_type": "oauth_anthropic_claude_code"},
    )
    db_session.add(secret)
    db_session.flush()
    subscriptions.attach_login(
        db_session,
        test_user.account_id,
        secret.id,
        subscriptions.ProviderIdentity(
            "anthropic", "team", "member", "jane.doe@example.com", "provider_profile"
        ),
    )
    connection = _org_connection(db_session, test_user)
    _org_device(db_session, connection, "a", "JANE.DOE@example.com")
    _org_device(db_session, connection, "b", "john.doe@example.com")
    db_session.commit()

    data = client.get("/api/v1/account/subscriptions").json()

    emails = [
        seat["email"]
        for group in data["provider_subscriptions"]
        for seat in group["seats"]
    ]
    assert sorted(emails) == ["jane.doe@example.com", "john.doe@example.com"]
    assert [s["email"] for s in _org_seats(data)] == ["john.doe@example.com"]
    path = "/api/v1/account/subscriptions/seats"
    assert client.get(path + "/count").json() == {"matched": 2, "total": 2}
    assert len(_org_seats(client.get(path + "?offset=1").json())) == 1


def test_seat_page_does_not_enumerate_device_directory(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Preserve the device owner, verified evidence and literal search terms."""
    from preloop.models.crud import claude_org_seat

    connection = _org_connection(db_session, test_user)
    first = _org_device(db_session, connection, "a", "seat_1@example.com", test_user)
    first.identity_state = "verified"
    latest = _org_device(db_session, connection, "b", " SEAT_1@example.com ")
    _org_device(db_session, connection, "c", "seat21@example.com")
    excluded = _org_device(db_session, connection, "d", "excluded@example.com")
    excluded.identity_state = "rejected"
    db_session.flush()

    def fail_enumeration(*args: Any, **kwargs: Any) -> None:
        pytest.fail("A seat page loaded all enrolled devices")

    monkeypatch.setattr(claude_org_seat, "enrolled_seats", fail_enumeration)
    path = "/api/v1/account/subscriptions/seats"
    assert client.get(path + "/count?q=_1").json() == {"matched": 1, "total": 2}
    (seat,) = _org_seats(client.get(path + "?q=_1&limit=1").json())
    assert seat["id"] == f"claude-org-device:{latest.id}"
    assert seat["device_count"] == 2 and seat["identity_source"] == "verified"
    assert seat["assigned_user"]["id"] == str(test_user.id)
    assert client.get(path + "/count?q=%25").json()["matched"] == 0
