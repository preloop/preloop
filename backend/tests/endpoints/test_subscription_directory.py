"""Subscription cards share totals and per-login activity across both frames."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from preloop.models import models
from tests.models.crud.test_provider_subscription import login

URL = "/api/v1/account/subscriptions"


def test_overview(client: TestClient, test_user: models.User) -> None:
    """protects=complete totals / fails_when=filter or page affects sums / no_claim=FX."""
    for plan in (
        {"provider": "openai", "plan_key": "chatgpt_business", "seats_purchased": 2},
        {"provider": "openai", "plan_key": "chatgpt_pro"},
        {
            "provider": "cursor",
            "plan_key": "cursor_pro",
            "price_amount": 14,
            "currency": "EUR",
        },
        {"provider": "cursor", "plan_key": "cursor_pro", "ended_on": "2025-01-01"},
        {"provider": "cursor", "plan_key": "cursor_pro", "started_on": "2099-01-01"},
    ):
        assert client.post(URL, json=plan).is_success
    for route in ("", "/seats?limit=1", "/seats?q=cursor"):
        result = client.get(URL + route).json()
        summary = result["overview"]
        assert summary["active"] == 3 and summary["seats"] == 2
        assert summary["unpriced"] == 1
        assert {k: Decimal(v) for k, v in summary["monthly"].items()} == {
            "EUR": 14,
            "USD": 50,
        }
        if "cursor" not in route:
            assert any(not item["seats"] for item in result["provider_subscriptions"])
    members = client.get(URL + "/members").json()
    assert any(item["id"] == str(test_user.id) for item in members)
    assert all(set(item) == {"id", "name"} for item in members)


def test_refresh_is_per_login(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """protects=30 day badge / fails_when=failed refresh clears it / no_claim=provider."""
    ids = [login(db_session, test_user.account_id) for _ in range(2)]
    for key, status in zip(ids, ("success", "failure"), strict=True):
        secret = db_session.get(models.SecretReference, key)
        assert secret is not None
        secret.created_at = datetime.now(timezone.utc) - timedelta(days=31)
        db_session.add(
            models.AuditLog(
                account_id=test_user.account_id,
                action="subscription.refreshed",
                resource_type="secret_reference",
                resource_id=str(key),
                status=status,
            )
        )
    db_session.commit()
    rows = {r["id"]: r for r in client.get(URL).json()["subscriptions"]}
    assert not rows[str(ids[0])]["stale"]
    assert rows[str(ids[1])]["stale"]
    assert rows[str(ids[0])]["last_used_at"] is None


def test_parent_hint(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """protects=account privacy / fails_when=parent rows leak / no_claim=SSO."""
    from preloop.models.models.hierarchy import place_under

    parent = models.Account(organization_name="Example")
    db_session.add(parent)
    db_session.flush()
    place_under(test_user.account, parent)
    db_session.add(
        models.ProviderSubscription(
            account_id=parent.id, provider="cursor", note="hidden"
        )
    )
    db_session.flush()
    assert client.get(URL).json()["overview"]["parent"] is None
    member = models.User(
        account_id=parent.id,
        person_id=test_user.person_id,
        username="member",
        email="member@example.com",
        is_active=True,
    )
    db_session.add(member)
    db_session.flush()
    response = client.get(URL + "/seats")
    assert response.json()["overview"]["parent"] == {"name": "Example", "count": 1}
    assert response.json()["provider_subscriptions"] == []
    assert "hidden" not in response.text
    member.is_active = False
    db_session.flush()
    assert client.get(URL).json()["overview"]["parent"] is None


def test_last_usage_by_login(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """protects=individual activity / fails_when=seat siblings inherit use / no_claim=external traffic."""
    from tests.endpoints.test_subscription_login_merge import grouped
    from tests.endpoints.test_cost import _log_usage

    _, bound = grouped(db_session, test_user.account_id)
    _log_usage(
        db_session,
        account_id=test_user.account_id,
        user_id=test_user.id,
        ai_model_id=bound[0].id,
    )
    db_session.commit()
    rows = {r["id"]: r["last_used_at"] for r in client.get(URL).json()["subscriptions"]}
    assert rows[str(bound[0].credentials_secret_id)]
    assert rows[str(bound[1].credentials_secret_id)] is None


def test_period_order(client: TestClient) -> None:
    """protects=active first / fails_when=cursor cuts off ended plans / no_claim=filters."""
    for plan in (
        {"provider": "anthropic", "plan_key": "claude_pro", "ended_on": "2025-01-01"},
        {"provider": "cursor", "plan_key": "cursor_pro", "started_on": "2099-01-01"},
        {"provider": "openai", "plan_key": "chatgpt_plus"},
    ):
        assert client.post(URL, json=plan).is_success
    query: dict[str, str | int] = {"limit": 1}
    for provider in ("openai", "cursor", "anthropic"):
        (group,) = client.get(URL + "/seats", params=query).json()[
            "provider_subscriptions"
        ]
        assert group["provider"] == provider
        query["cursor"] = group["seats"][0]["id"]
