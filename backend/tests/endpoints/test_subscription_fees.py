"""Fee projections alongside unchanged metered usage."""

import json
from datetime import datetime
from tests.endpoints.test_cost import _log_usage
from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event
from sqlalchemy.orm import Session

from preloop.models import models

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
