"""Manual subscriptions exercise the authenticated API and durable identity path."""

import json
from decimal import Decimal
from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import provider_subscription as subscriptions
from preloop.plugins import account_hooks
from preloop.services import provider_plans as plans
from tests.models.crud.test_provider_subscription import login

URL = "/api/v1/account/subscriptions"


def first(client: TestClient) -> dict[str, Any]:
    """Read the only subscription through the same endpoint as the console."""
    response = client.get(URL)
    assert response.status_code == 200
    (group,) = response.json()["provider_subscriptions"]
    return group


def test_cursor(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """protects=manual fee and audit / fails_when=lost seat or leaked note / no_claim=provider."""
    response = client.post(
        URL,
        json={
            "provider": "cursor",
            "plan_key": "cursor_pro",
            "price_amount": 20,
            "owner_user_id": str(test_user.id),
            "note": "synthetic-private",
        },
    )
    assert response.is_success
    sub = first(client)
    assert sub["seats_seen"] == 1 and sub["price"]["source"] == "manual"
    assert Decimal(sub["monthly_cost"]) == 20
    assert sub["seats"][0]["assigned_user"] == sub["owner"]
    path = URL + "/" + sub["id"]
    assert client.patch(
        path, json={"billing_period": "annual", "price_amount": 240}
    ).is_success
    assert Decimal(first(client)["monthly_cost"]) == 20
    assert client.patch(path, json={"ended_on": "2026-11-30"}).is_success
    assert first(client)["ended_on"] == "2026-11-30"
    assert client.delete(path).is_success
    events = db_session.scalars(
        select(models.AuditLog).where(models.AuditLog.resource_id == sub["id"])
    ).all()
    assert {e.action for e in events} == {
        "subscription." + a for a in ("created", "updated", "ended", "deleted")
    }
    event = next(e for e in events if e.action == "subscription.updated")
    assert Decimal(event.details["old"]["price_amount"]) == 20
    assert Decimal(event.details["new"]["price_amount"]) == 240
    assert "synthetic-private" not in json.dumps([e.details for e in events])


def test_team(client: TestClient, db_session: Session, test_user: models.User) -> None:
    """protects=seat billing and adoption / fails_when=duplicate or reset assignment / no_claim=live identity."""
    assert client.post(
        URL,
        json={"provider": "anthropic", "plan_key": "claude_team", "seats_purchased": 2},
    ).is_success
    sub = first(client)
    path = URL + "/" + sub["id"] + "/seats"
    seat = {
        "seat_tier": "standard",
        "email": "jane.doe@example.com",
        "assigned_user_id": str(test_user.id),
    }
    added = client.post(path, json=seat)
    assert added.is_success
    assert Decimal(first(client)["monthly_cost"]) == 50
    assert client.post(path, json={"email": "JANE.DOE@example.com"}).status_code == 409
    second = client.post(path, json={"seat_tier": "premium"}).json()["id"]
    assert Decimal(first(client)["monthly_cost"]) == 150
    assert client.patch(path + "/" + second, json={"price_amount": 17}).is_success
    assert Decimal(first(client)["monthly_cost"]) == 42
    assert client.delete(path + "/" + second).is_success
    account = test_user.account_id
    key = login(db_session, account, "oauth_anthropic_claude_code")
    found = subscriptions.attach_login(
        db_session,
        account,
        key,
        subscriptions.ProviderIdentity(
            "anthropic", "team", "member", "Jane.Doe@example.com", "provider_profile"
        ),
    )
    assert str(found.id) == added.json()["id"]
    assert found.assigned_user_id == test_user.id and found.seat_tier == "standard"
    assert first(client)["seats_seen"] == 1
    assert client.delete(path + "/" + str(found.id)).status_code == 409
    assert client.delete(URL + "/" + sub["id"]).status_code == 409
    assert (
        client.patch(
            path + "/" + str(found.id), json={"email": "other@example.com"}
        ).status_code
        == 409
    )
    events = db_session.scalars(
        select(models.AuditLog).where(models.AuditLog.resource_id == str(found.id))
    ).all()
    assert any(
        e.action == "subscription.seat_assigned"
        and e.details["new"]["assigned_user_id"] == str(test_user.id)
        for e in events
    )


def test_detected(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """protects=manual precedence / fails_when=rotation or new list overwrites it / no_claim=tax."""
    account = test_user.account_id
    key = login(db_session, account, "oauth_anthropic_claude_code")
    identity = subscriptions.ProviderIdentity(
        "anthropic", "personal", "member", None, "provider_profile", "ultra"
    )
    subscriptions.attach_login(db_session, account, key, identity)
    sub = first(client)
    assert sub["price"]["source"] == "list" and Decimal(sub["price"]["amount"]) == 200
    path = URL + "/" + sub["id"]
    assert client.patch(path, json={"price_amount": 42}).is_success
    monkeypatch.setitem(plans.PLANS["claude_ultra"].prices, "monthly", Decimal(250))
    subscriptions.attach_login(db_session, account, key, identity)
    assert Decimal(first(client)["monthly_cost"]) == 42
    assert client.patch(path, json={"price_amount": None}).is_success
    assert Decimal(first(client)["monthly_cost"]) == 250
    assert client.delete(path).status_code == 409
    assert client.patch(path, json={"ended_on": "2026-11-30"}).is_success
    assert first(client)["ended_on"] == "2026-11-30"


@pytest.mark.parametrize(
    "extra",
    [
        {"price_amount": -1},
        {"price_amount": "1.001"},
        {"currency": "ZZZ"},
        {"seats_purchased": 0},
        {"ended_on": "2025-01-01", "started_on": "2026-01-01"},
        {"owner_user_id": str(uuid4())},
        {"plan_key": "claude_max"},
    ],
)
def test_bad_entry(client: TestClient, extra: dict[str, Any]) -> None:
    """protects=validated billing inputs / fails_when=bad fee persisted / no_claim=exchange rates."""
    assert (
        client.post(
            URL, json={"provider": "openai", "plan_key": "chatgpt_pro", **extra}
        ).status_code
        == 422
    )


def test_viewer(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """protects=read-only access / fails_when=a write bypasses permission / no_claim=custom role setup."""
    assert client.post(
        URL, json={"provider": "openai", "plan_key": "chatgpt_pro"}
    ).is_success

    def authorize(
        ctx: account_hooks.AuthorizationContext, action: str, resource: Any
    ) -> account_hooks.Decision:
        return (
            account_hooks.Decision("deny")
            if action == "manage_budgets"
            else account_hooks.ALLOW
        )

    monkeypatch.setattr(account_hooks, "_authorizer", authorize)
    sub = first(client)
    assert sub["price"]["reason"] == "needs_price"
    assert client.get(URL + "/plans").status_code == 200
    path = URL + "/" + sub["id"]
    seat = path + "/seats/" + sub["seats"][0]["id"]
    for method, route in [
        ("POST", URL),
        ("PATCH", path),
        ("DELETE", path),
        ("POST", path + "/seats"),
        ("PATCH", seat),
        ("DELETE", seat),
    ]:
        assert (
            client.request(
                method,
                route,
                json={"provider": "cursor", "plan_key": "cursor_pro"}
                if route == URL
                else {},
            ).status_code
            == 403
        )


def test_per_seat_without_quantity(client: TestClient) -> None:
    """protects=missing quantity / fails_when=free subscription / no_claim=FX."""
    assert client.post(
        URL,
        json={"provider": "anthropic", "plan_key": "claude_team", "price_amount": 19},
    ).is_success
    sub = first(client)
    assert sub["seats_seen"] == 0 and sub["seats_purchased"] is None
    assert Decimal(sub["price"]["amount"]) == 19
    assert sub["monthly_cost"] is None
    assert sub["monthly_cost_reason"] == "needs_price"
    assert client.patch(URL + "/" + sub["id"], json={"seats_purchased": 2}).is_success
    assert Decimal(first(client)["monthly_cost"]) == 38
