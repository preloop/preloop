"""Scoped secondary Settings reads on a disposable account."""

from datetime import datetime
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from preloop.models import crud, models
from preloop.plugins import account_hooks


def test_chat_pages_and_personal_receipts(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Check page boundaries, stable ties and identical receipt visibility."""
    account_id = test_user.account_id
    connections = [
        models.ChatConnection(
            account_id=account_id,
            name=f"Workspace {i}",
            workspace_id=f"workspace-{i}",
            provider="discord",
            credentials_encrypted="",
        )
        for i in range(103)
    ]
    db_session.add_all(connections)
    db_session.flush()
    path = "/api/v1/chat/connections"
    params = {"q": "Workspace 10", "count_only": True}
    assert client.get(path, params=params).json() == {"matched": 4, "total": 103}
    assert len(client.get(path).json()["connections"]) == 100
    ids: list[str] = []
    for _ in range(3):
        page = client.get(
            path, params={"limit": 50, **({"cursor": ids[-1]} if ids else {})}
        )
        assert page.is_success
        ids.extend(row["id"] for row in page.json()["connections"])
    assert len(ids) == len(set(ids)) == 103

    for i in range(54):
        db_session.add(
            models.ChatWork(
                connection_id=connections[0].id,
                account_id=account_id,
                user_id=test_user.id if i < 53 else None,
                event_id=f"item-{i}",
                external_user_id="inbox",
                payload={},
            )
        )
    db_session.flush()
    connections[0].enabled = False
    connections[1].enabled = False
    db_session.add(
        models.ChatIdentity(
            account_id=account_id,
            user_id=test_user.id,
            connection_id=connections[0].id,
            external_user_id="inbox",
        )
    )
    db_session.flush()
    assert client.get(path + "?count_only=true&visibility=linked").json()["total"] == 1
    assert (
        client.get(path + "?count_only=true&visibility=notifications").json()["total"]
        == 102
    )
    history = f"{path}/{connections[0].id}/deliveries"
    assert client.get(history, params={"count_only": True}).json() == {
        "matched": 53,
        "total": 53,
    }
    first = client.get(history, params={"limit": 50}).json()["deliveries"]
    second = client.get(history, params={"cursor": first[-1]["id"]}).json()[
        "deliveries"
    ]
    assert len(first) == 50 and len(second) == 3
    assert len({row["id"] for row in first + second}) == 53
    assert client.get(f"{path}/{uuid4()}/deliveries?count_only=true").status_code == 404


def test_webhook_pages_filter_before_limiting(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """An older failure remains reachable behind more than one page of traffic."""
    endpoints = [
        models.WebhookEndpoint(
            account_id=test_user.account_id,
            url=f"https://example.com/hidden-{i}",
            description=f"Receiver {i}",
            secret_encrypted="",
            active=bool(i),
        )
        for i in range(2)
    ]
    db_session.add_all(endpoints)
    db_session.flush()
    path = "/api/v1/event-webhooks/endpoints"
    assert client.get(path + "?count_only=true&q=Paused").json() == {
        "matched": 1,
        "total": 2,
    }
    assert client.get(path + "?q=hidden").json() == []
    first = client.get(path + "?limit=1").json()
    assert len(first) == 1
    assert len(client.get(path, params={"cursor": first[0]["id"]}).json()) == 1
    for i in range(56):
        db_session.add(
            models.WebhookDelivery(
                account_id=test_user.account_id,
                endpoint_id=endpoints[int(i > 53)].id,
                event_id=uuid4(),
                event_type="test",
                status="dead" if i < 2 else "pending",
                next_attempt_at=datetime.utcnow(),
                occurred_at=datetime.utcnow(),
                payload={"private_field": True},
            )
        )
    db_session.flush()
    deliveries = "/api/v1/event-webhooks/deliveries"
    params = {"endpoint_id": str(endpoints[0].id)}
    assert client.get(
        deliveries, params={**params, "count_only": True, "delivery_status": "dead"}
    ).json() == {"matched": 2, "total": 54}
    page = client.get(deliveries, params=params).json()
    tail = client.get(deliveries, params={**params, "cursor": page[-1]["id"]}).json()
    assert len(page) == 50 and len(tail) == 4
    assert len({row["id"] for row in page + tail}) == 54
    assert all("payload" not in row for row in page + tail)


def test_account_boundaries_for_counts_and_cursors(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Reject foreign continuation ids and exclude their rows from counts."""
    other = crud.crud_account.create(
        db_session, obj_in={"organization_name": "Separate account", "is_active": True}
    )
    chat = "/api/v1/chat/connections"
    webhooks = "/api/v1/event-webhooks/endpoints"
    for account_id in (test_user.account_id, other.id):
        connection = models.ChatConnection(
            account_id=account_id,
            name="Workspace",
            workspace_id=str(account_id),
            provider="discord",
            credentials_encrypted="",
        )
        endpoint = models.WebhookEndpoint(
            account_id=account_id,
            url="https://example.com/receiver",
            secret_encrypted="",
        )
        db_session.add_all([connection, endpoint])
    db_session.flush()
    for path in (chat, webhooks):
        assert client.get(path + "?count_only=true").json() == {
            "matched": 1,
            "total": 1,
        }
        assert client.get(path + "?limit=0").status_code == 422
    assert (
        client.get(chat, params={"cursor": str(connection.id)}).json()["connections"]
        == []
    )
    assert client.get(webhooks, params={"cursor": str(endpoint.id)}).json() == []
    assert (
        client.get(f"{chat}/{connection.id}/deliveries?count_only=true").status_code
        == 404
    )


def test_webhook_counts_require_the_same_view_permission(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A count must never disclose whether a denied endpoint exists."""

    def deny(
        ctx: account_hooks.AuthorizationContext, action: str, resource: object
    ) -> account_hooks.Decision:
        """Simulate loss of policy access."""
        return (
            account_hooks.Decision("deny")
            if action == "view_policies"
            else account_hooks.ALLOW
        )

    monkeypatch.setattr(account_hooks, "_authorizer", deny)
    for path in ("endpoints", "deliveries"):
        for query in ("count_only=true", "limit=1"):
            response = client.get(f"/api/v1/event-webhooks/{path}?{query}")
            assert response.status_code == 403
            assert "matched" not in response.json()
