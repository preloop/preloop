"""Fee projections alongside unchanged metered usage."""

import json
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event
from sqlalchemy.orm import Session

from preloop.models import models
from tests.endpoints.test_cost import _log_usage

SUBS = "/api/v1/account/subscriptions"
COST = "/api/v1/cost/"
PERIOD = {"start_date": "2026-11-01T00:00:00Z", "end_date": "2026-12-01T00:00:00Z"}


def test_summary(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """protects=separate current/prior fees / fails_when=usage or limits change / no_claim=latency."""
    params = {
        **PERIOD,
        "compare_start_date": "2026-10-01T00:00:00Z",
        "compare_end_date": PERIOD["start_date"],
    }
    url = COST + "summary"
    for values in (
        {"estimated_cost": 1.25},
        {
            "cost_source": "subscription",
            "estimated_cost": 0.0,
            "meta_data": {"api_equivalent_cost": 897.3},
        },
    ):
        row = _log_usage(
            db_session, account_id=test_user.account_id, user_id=test_user.id, **values
        )
        row.timestamp = datetime(2026, 11, 15, 12)
    db_session.commit()
    before = client.get(url, params=params).json()
    assert (
        before["estimated_cost"] == 1.25
        and before["subscription_usage"]["api_equivalent_cost"] == 897.3
    )
    response = client.post(
        SUBS,
        json={
            "provider": "openai",
            "plan_key": "chatgpt_business",
            "seats_purchased": 2,
        },
    )
    assert response.is_success
    key = response.json()["id"]
    assert client.post(
        f"{SUBS}/{key}/seats", json={"assigned_user_id": str(test_user.id)}
    ).is_success
    assert client.post(
        SUBS, json={"provider": "openai", "plan_key": "chatgpt_pro"}
    ).is_success
    queries = []

    def record(conn: Any, cursor: Any, statement: str, *args: Any) -> None:
        if (
            statement.lstrip().startswith("SELECT")
            and "provider_subscription" in statement
        ):
            queries.append(statement)

    connection = db_session.connection()
    event.listen(connection, "before_cursor_execute", record)
    try:
        after = client.get(url, params=params).json()
    finally:
        event.remove(connection, "before_cursor_execute", record)
    assert 1 <= len(queries) <= 2
    assert all("last_reading" not in statement for statement in queries)
    for field in ("estimated_cost", "budget", "subscription_usage", "token_usage"):
        assert json.dumps(before[field]) == json.dumps(after[field])
    fees = after["subscription_fees"]
    assert fees["unassigned"] == 25
    assert fees["by_user"][0]["amount"] == 25 and fees["by_user"][0]["user_id"] == str(
        test_user.id
    )
    assert fees["by_subscription"][0]["amount"] == 50
    assert fees["unpriced"][0]["reason"] == "needs_price"
    assert after["total_cost"] == after["estimated_cost"] + 50
    assert after["previous"]["subscription_fees"]["total"] == 50
    agent = client.get(
        url, params={**PERIOD, "runtime_principal_id": str(uuid4())}
    ).json()
    assert (
        agent["subscription_fees"] is None
        and agent["total_cost"] == agent["estimated_cost"]
    )


@pytest.mark.parametrize("granularity", ["day", "week", "month"])
def test_series(client: TestClient, granularity: str) -> None:
    """protects=opt-in reconciliation / fails_when=no-traffic days omitted / no_claim=chart labels."""
    assert client.post(
        SUBS, json={"provider": "cursor", "plan_key": "cursor_pro"}
    ).is_success
    url = COST + "timeseries"
    params = {**PERIOD, "granularity": granularity}
    assert client.get(url, params=params).json()["buckets"] == []
    series = client.get(
        url, params={**params, "include_subscription_fees": "true"}
    ).json()
    summary = client.get(COST + "summary", params=PERIOD).json()
    assert sum(row["subscription_fees"] for row in series["buckets"]) == pytest.approx(
        summary["subscription_fees"]["total"]
    )
    assert summary["total_cost"] == 20
    assert all(row["estimated_cost"] == 0 for row in series["buckets"])


@pytest.mark.parametrize("days", [1, 7, 30])
def test_rolling_days(client: TestClient, days: int) -> None:
    """protects=rolling fees / fails_when=two boundary days billed fully / no_claim=FX."""

    assert client.post(
        SUBS, json={"provider": "cursor", "plan_key": "cursor_pro", "price_amount": 31}
    ).is_success
    end = datetime(2026, 1, 31, 12, tzinfo=UTC)
    params = {
        "start_date": (end - timedelta(days=days)).isoformat(),
        "end_date": end.isoformat(),
    }
    summary = client.get(COST + "summary", params=params).json()
    assert summary["subscription_fees"]["total"] == days
    result = client.get(
        COST + "timeseries",
        params={**params, "granularity": "day", "include_subscription_fees": "true"},
    ).json()
    amounts = [b["subscription_fees"] for b in result["buckets"]]
    assert amounts[0] == amounts[-1] == 0.5
    assert sum(amounts) == days


def test_discovery_invalidates_closed_summary(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """protects=closed summaries / fails_when=automatic edits stay cached / no_claim=real identity."""
    from preloop.models.crud import provider_subscription as subscriptions
    from tests.models.crud.test_provider_subscription import login

    def total() -> float:
        return client.get(COST + "summary", params=PERIOD).json()["subscription_fees"][
            "total"
        ]

    assert total() == 0
    key = login(db_session, test_user.account_id, "oauth_anthropic_claude_code")
    for label, amount in (("pro", 20), ("ultra", 200)):
        subscriptions.attach_login(
            db_session,
            test_user.account_id,
            key,
            subscriptions.ProviderIdentity(
                "anthropic", "personal", "member", None, "provider_profile", label
            ),
        )
        db_session.commit()
        assert total() == amount
    subscriptions.attach_seat_identity(
        db_session,
        test_user.account_id,
        subscriptions.ProviderIdentity(
            "anthropic", "another", "member", None, "provider_profile", "pro"
        ),
    )
    db_session.commit()
    assert total() == 220


def test_device_hint_refreshes_cached_plan(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """protects=hint changes / fails_when=unresolved plans remain free / no_claim=provider."""
    from preloop.models.crud import provider_subscription as subscriptions
    from tests.models.crud.test_provider_subscription import login

    account = test_user.account_id
    key = login(db_session, account, "oauth_anthropic_claude_code")
    subscriptions.attach_unresolved(db_session, account, key, "anthropic")
    db_session.commit()
    assert (
        client.get(COST + "summary", params=PERIOD).json()["subscription_fees"]["total"]
        == 0
    )
    secret = db_session.get(models.SecretReference, key)
    assert secret is not None
    subscriptions.stage_device_hint(
        db_session, secret, {"source": "claude_local_config", "plan_label": "pro"}
    )
    subscriptions.attach_unresolved(db_session, account, key, "anthropic")
    db_session.commit()
    assert (
        client.get(COST + "summary", params=PERIOD).json()["subscription_fees"]["total"]
        == 20
    )
