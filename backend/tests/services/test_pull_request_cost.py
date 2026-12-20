"""One definition for agent work, regardless of issue assignment."""

from datetime import UTC, datetime, timedelta
from unittest.mock import patch
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.services import pull_request_cost as cost


def test_priced_coverage() -> None:
    """Five priced units and 80% coverage are independent floors."""
    priced = cost.Part(amount=2, count=1, requests=1)
    partial = cost.Part(amount=1, count=1, requests=2, missing=1)
    covered = cost.Part(amount=0, count=1, requests=1, subscriptions=1, equivalent=3)
    assert cost.average([priced] * 4)["reason"] == "too_few"
    assert cost.average([priced] * 7 + [partial] * 3)["reason"] == "low_coverage"
    result = cost.average([priced] * 8 + [partial, covered])
    assert (result["mean"], result["counted"], result["of"]) == (2, 8, 10)
    assert result["subtotal"] == 17
    assert covered.status == "Covered by subscription"
    assert partial.status == "Partial"


def test_retries_and_snapshot(db_session: Session, test_user: models.User) -> None:
    """An unassigned failure and retry count once each, a skip never does."""
    now = datetime.now(UTC)
    key = "https://github.com/example/api/pull/42"
    flow = models.Flow(
        account_id=test_user.account_id,
        name="Reviewer",
        agent_config={},
        prompt_template="Review",
    )
    db_session.add(flow)
    db_session.flush()
    for state, link in [
        ("FAILED", "unassigned"),
        ("SUCCEEDED", "retry"),
        ("SKIPPED", "ambiguous"),
    ]:
        run = models.FlowExecution(
            flow_id=flow.id, status=state, start_time=now.replace(tzinfo=None)
        )
        db_session.add(run)
        db_session.flush()
        db_session.add(
            models.IssueCostExecution(
                account_id=test_user.account_id,
                execution_id=run.id,
                flow_id=flow.id,
                link=link,
                pr_key=key,
                status=state,
                start_time=now,
                request_count=1,
                unpriced_requests=0,
                subscription_requests=0,
                estimated_cost=2,
                is_review=True,
            )
        )
    db_session.flush()
    args = (db_session, test_user.account_id)
    row = cost.one(*args, key=key, as_of=now + timedelta(seconds=1))
    assert row and row["amount"] == 4 and row["parts"]["review"]["count"] == 2
    assert cost.one(*args, run_id=run.id) is None
    snap = cost.snapshot(*args, [key], now + timedelta(seconds=1))
    assert snap["rows"][0]["amount"] == row["amount"]


@pytest.mark.parametrize(
    "route", ["pull-requests", "pull-request?key=unknown", "pull-requests/summary"]
)
@pytest.mark.parametrize("right", ["view_cost", "view_projects"])
def test_permissions(client: TestClient, route: str, right: str) -> None:
    """Only anonymous aggregates survive loss of repository access."""
    with patch(
        "preloop.services.work_selection.holds_permission",
        side_effect=lambda db, user, permission: permission != right,
    ):
        response = client.get("/api/v1/cost/" + route)
    if right == "view_projects" and route.endswith("summary"):
        assert response.status_code == 200 and "repository" not in response.text
    else:
        assert response.status_code == 403


def test_split() -> None:
    """Two distinct targets divide the session even with repeated calls."""
    from types import SimpleNamespace
    from preloop.services.work_item_cost import session_shares

    sid = uuid4()
    calls = [
        SimpleNamespace(
            flow_execution_id=None,
            runtime_session_id=sid,
            work_ref={
                "kind": "pull_request",
                "host": "github.com",
                "repo": "example/api",
                "ref": f"#{n}",
            },
        )
        for n in (1, 1, 2)
    ]
    with (
        patch(
            "preloop.services.work_item_cost.crud.work_ref_calls", return_value=calls
        ),
        patch(
            "preloop.services.work_item_cost.crud.contributor_usage",
            return_value=[
                dict(
                    runtime_session_id=sid,
                    estimated_cost=4,
                    request_count=1,
                    currency="USD",
                    partial=False,
                )
            ],
        ),
    ):
        result = session_shares(
            Session(), uuid4(), datetime.now(UTC), datetime.now(UTC)
        )
    assert result and [r["amount"] for r in result] == [2, 2]


def test_delivery_window(client: TestClient) -> None:
    """The live card and list share an explicit report window."""
    params = {"start": "2026-01-01T00:00:00Z", "end": "2026-01-08T00:00:00Z"}
    for suffix in ("", "/summary"):
        path = "/api/v1/cost/pull-requests" + suffix
        response = client.get(path, params=params)
        assert response.json()["window"]["start"].startswith("2026-01-01")
        assert client.get(path, params={**params, "range": "30d"}).status_code == 422


def test_freeze_at_week_end(db_session: Session, test_user: models.User) -> None:
    """A missing cost source never invalidates the report or leaves stale prices."""
    from preloop.services.delivery_report import freeze_cost

    report = {"window": {"to": "2026-01-08T00:00:00Z"}, "shipped": []}
    freeze_cost(db_session, test_user.account_id, report)
    assert report["pull_request_cost"]["per_pull_request"]["reason"] == "none"
    with patch.object(cost, "snapshot", side_effect=TimeoutError):
        freeze_cost(db_session, test_user.account_id, report)
    assert "pull_request_cost" not in report
