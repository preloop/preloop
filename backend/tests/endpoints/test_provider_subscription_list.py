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
    assert (
        "email" not in response.text and "provider_subscriptions" not in response.text
    )
