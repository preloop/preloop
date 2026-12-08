"""The grouped account response is complete and bounded."""

from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import event
from sqlalchemy.orm import Session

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
    actual = next(
        g for g in groups if g["seats"][0]["identity_source"] == "token_claims"
    )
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
