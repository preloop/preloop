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


def test_split(db_session: Session, test_user: models.User) -> None:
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
            "preloop.services.work_item_cost.crud.work_ref_call_count",
            return_value=len(calls),
        ),
        patch(
            "preloop.services.work_item_cost.crud.work_ref_calls", return_value=calls
        ),
        patch(
            "preloop.services.work_item_cost.crud.contributor_usage",
            return_value=[
                dict(
                    runtime_session_id=sid,
                    estimated_cost=2,
                    request_count=3,
                    unpriced_requests=1,
                    subscription_requests=1,
                    api_equivalent_cost=2,
                    currency="USD",
                    partial=True,
                ),
                dict(
                    runtime_session_id=sid,
                    estimated_cost=2,
                    request_count=1,
                    partial=False,
                ),
            ],
        ),
    ):
        result = session_shares(
            Session(), uuid4(), datetime.now(UTC), datetime.now(UTC)
        )
        from preloop.schemas.pull_request_cost import Window

        now = datetime.now(UTC)
        args = (db_session, test_user.account_id, Window(now - timedelta(days=1), now))
        page = cost.rows(*args, period_total=4)
        summary = cost.summary(*args, basis="spend")
    assert result and [r["amount"] for r in result] == [2, 2]
    # Money is divided; a request is not.
    assert [r["requests"] for r in result] == [4, 4]
    assert page["total"] == 2
    for row in page["rows"]:
        assert row["unpriced_requests"] == 1
        assert row["covered"] == {"requests": 1, "api_equivalent": 1}
    assert summary["covered"] == {"requests": 1, "api_equivalent": 2}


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


def test_backfill_and_period_totals(
    db_session: Session, test_user: models.User
) -> None:
    """Reconcile across periods and preserve pending, partial and subscription states."""
    from preloop.models.crud import pull_request_cost as facts
    from preloop.schemas.pull_request_cost import Window

    now = datetime.now(UTC)
    window = Window(now - timedelta(days=1), now)
    uid = test_user.account_id
    key = "https://github.com/example/api/pull/42"
    flow = models.Flow(
        account_id=uid, name="Build", agent_config={}, prompt_template="Build"
    )
    db_session.add(flow)
    db_session.add(
        models.IssueCostPullRequest(
            account_id=uid,
            pr_key=key,
            title="Release",
            state="merged",
            merged_at=now - timedelta(hours=1),
        )
    )
    db_session.flush()
    for hours in [48, 2]:
        at = now - timedelta(hours=hours)
        run = models.FlowExecution(
            flow_id=flow.id, status="SUCCEEDED", start_time=at.replace(tzinfo=None)
        )
        db_session.add(run)
        db_session.flush()
        db_session.add(
            models.IssueCostExecution(
                account_id=uid,
                flow_id=flow.id,
                execution_id=run.id,
                pr_key=key,
                link="ambiguous",
                status=run.status,
                start_time=at,
                estimated_cost=2,
            )
        )
        for price, source in [(2, "catalog"), (0, "subscription"), (None, "unpriced")]:
            db_session.add(
                models.ApiUsage(
                    account_id=uid,
                    flow_execution_id=run.id,
                    action_type="model_gateway",
                    estimated_cost=price,
                    cost_source=source,
                    endpoint="/v1/responses",
                    method="POST",
                    status_code=200,
                    duration=0.1,
                    meta_data={"api_equivalent_cost": 3}
                    if source == "subscription"
                    else {},
                )
            )
    db_session.flush()
    args = (db_session, uid)
    pending = cost.rows(*args, window, period_total=7)
    assert pending["backfilling"] and pending["rows"][0]["status"] == "Partial"
    facts.backfill(db_session)
    page = cost.rows(*args, window, period_total=7, state="merged", search="release")
    assert page["total"] == 1 and not page["backfilling"]
    assert page["no_pull_request"]["amount"] == 5
    assert page["rows"][0]["covered"] == {"requests": 1, "api_equivalent": 3}
    assert page["rows"][0]["amount"] == 2
    assert not cost.rows(*args, window, period_total=7, state="open")["rows"]
    detail = cost.one(*args, run_id=run.id, window=window)
    assert detail and detail["amount"] == 4 and detail["amount_in_window"] == 2
    assert detail["unpriced_requests"] == 2 and detail["status"] == "Partial"
    metric = cost.summary(*args, window)["per_pull_request"]
    assert metric["subtotal"] == 4 and metric["counted"] == 0 and metric["of"] == 1
    assert cost.snapshot(*args, [key], now)["rows"][0]["amount"] == 4
