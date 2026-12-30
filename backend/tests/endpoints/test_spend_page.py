"""Spend page reads: grouped costs, the cumulative series, notices and traffic.

Each test seeds gateway usage rows directly and compares what the page reads
with the usage ids behind it, so a group, the chart and the total can be
checked against each other.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any, Optional

import pytest
from preloop.models import models
from preloop.models.crud import crud_api_usage
from preloop.services import work_cost

from tests.api.test_console_advisories import fail, flow

NOW = datetime.now(UTC)


def _log(
    db: Any,
    user: Any,
    *,
    when: datetime,
    cost: Optional[float],
    model: str = "example-model",
    user_id: Optional[str] = "owner",
    principal: Optional[str] = None,
    status: int = 200,
    tokens: int = 15,
    cost_source: Optional[str] = None,
    retry: bool = False,
) -> Any:
    usage = crud_api_usage.log_gateway_request(
        db,
        endpoint="/openai/v1/responses",
        method="POST",
        status_code=status,
        duration=0.1,
        account_id=str(user.account_id),
        user_id=str(user.id) if user_id == "owner" else user_id,
        model_alias=model,
        prompt_tokens=tokens,
        completion_tokens=0,
        total_tokens=tokens,
        estimated_cost=cost,
    )
    usage.timestamp = when.replace(tzinfo=None)
    usage.estimated_cost = cost
    usage.runtime_principal_id = principal
    usage.runtime_principal_name = f"Agent {principal}" if principal else None
    usage.cost_source = cost_source
    usage.is_retry = retry
    db.commit()
    return usage


def _budget(db: Any, user: Any, *, hard: float, soft: Optional[float]) -> Any:
    policy = models.BudgetPolicy(
        account_id=user.account_id,
        subject_type="account",
        subject_id=None,
        model_alias=None,
        period=models.BudgetPeriod.monthly,
        hard_limit_usd=hard,
        soft_limit_usd=soft,
    )
    db.add(policy)
    db.commit()
    return policy


def _groups(client: Any, **params: Any) -> dict[str, Any]:
    response = client.get("/api/v1/cost/spend/groups", params=params)
    assert response.status_code == 200, response.text
    return response.json()


def test_groups_add_up_to_the_series_and_keep_unassigned_work(
    client: Any, db_session: Any, test_user: Any
) -> None:
    """Every group, including unassigned work, sums to the chart total."""
    day = NOW - timedelta(hours=2)
    _log(db_session, test_user, when=day, cost=3.0, principal="a1")
    _log(db_session, test_user, when=day, cost=2.0, principal="a2")
    _log(db_session, test_user, when=day, cost=1.0, user_id=None, principal=None)

    for dimension in ("person", "agent", "flow", "model"):
        body = _groups(client, dimension=dimension, range="7d")
        total = sum(g["amount"] or 0 for g in body["groups"])
        assert total == pytest.approx(6.0), dimension
        assert body["total_usd"] == pytest.approx(6.0)

    agents = _groups(client, dimension="agent", range="7d")["groups"]
    unassigned = [g for g in agents if g["key"] is None]
    assert unassigned and unassigned[0]["label"] == "No agent"
    assert unassigned[0]["note"]

    series = client.get("/api/v1/cost/spend/series", params={"range": "7d"}).json()
    assert series["total"] == pytest.approx(6.0)
    observed = [p for p in series["points"] if p["cumulative"] is not None]
    assert observed[-1]["cumulative"] == pytest.approx(6.0)


def test_flow_runs_are_one_row_beside_the_agents(
    client: Any, db_session: Any, test_user: Any
) -> None:
    """Each run has its own principal, so every run was counted as an agent."""
    day = NOW - timedelta(hours=2)
    _log(db_session, test_user, when=day, cost=3.0, principal="a1")
    _log(db_session, test_user, when=day, cost=0.5, principal=None)
    review = flow(db_session, test_user, "Review flow")
    for _ in range(4):
        execution = fail(db_session, review, "timeout")
        run = _log(
            db_session, test_user, when=day, cost=1.0, principal=str(execution.id)
        )
        run.runtime_principal_type = "flow_execution"
        run.runtime_principal_name = "Review flow"
        run.flow_execution_id = execution.id
        run.flow_id = review.id
    db_session.commit()

    body = _groups(client, dimension="agent", range="7d")
    rows = {g["key"]: g for g in body["groups"]}
    assert set(rows) == {"a1", "flow_runs", None}
    assert rows["flow_runs"]["label"] == "Flow runs"
    assert rows["flow_runs"]["requests"] == 4
    assert rows["flow_runs"]["note"]
    assert sum(g["amount"] for g in body["groups"]) == pytest.approx(7.5)
    assert body["total_usd"] == pytest.approx(7.5)

    def count(**params: Any) -> dict[str, Any]:
        response = client.get(
            "/api/v1/cost/spend/groups/count",
            params={"dimension": "agent", "range": "7d", **params},
        )
        assert response.status_code == 200, response.text
        return response.json()

    assert (count()["count"], count()["named"]) == (3, 1)
    assert (count(search="flow")["count"], count(search="flow")["named"]) == (1, 0)
    work = client.get(
        "/api/v1/cost/spend/work",
        params={"dimension": "agent", "key": "flow_runs", "range": "7d"},
    ).json()
    assert sum(unit["amount"] for unit in work["units"]) == pytest.approx(4.0)


def test_each_usage_id_counts_once_across_retries(
    client: Any, db_session: Any, test_user: Any
) -> None:
    """A retry is its own usage id: counted once, never twice, never dropped."""
    day = NOW - timedelta(hours=1)
    _log(db_session, test_user, when=day, cost=1.0, principal="a1")
    _log(db_session, test_user, when=day, cost=1.0, principal="a1", retry=True)
    agents = _groups(client, dimension="agent", range="7d")["groups"]
    assert agents[0]["requests"] == 2
    assert agents[0]["amount"] == pytest.approx(2.0)


def test_states_separate_actual_free_partial_and_unpriced(
    client: Any, db_session: Any, test_user: Any
) -> None:
    """A missing rate is never ranked as free, and actuals are labelled."""
    day = NOW - timedelta(hours=1)
    _log(
        db_session,
        test_user,
        when=day,
        cost=5.0,
        model="m-actual",
        cost_source="provider",
    )
    _log(db_session, test_user, when=day, cost=0.0, model="m-free")
    _log(db_session, test_user, when=day, cost=1.0, model="m-partial")
    _log(db_session, test_user, when=day, cost=None, model="m-partial")
    _log(db_session, test_user, when=day, cost=None, model="m-unpriced")
    groups = _groups(client, dimension="model", range="7d")["groups"]
    by_key = {g["key"]: g for g in groups}
    assert by_key["m-actual"]["state"] == "Actual"
    assert by_key["m-free"]["state"] == "Free"
    assert by_key["m-free"]["amount"] == 0
    assert by_key["m-partial"]["state"] == "Partial"
    assert by_key["m-unpriced"]["state"] == "Unpriced"
    assert by_key["m-unpriced"]["amount"] is None
    assert by_key["m-unpriced"]["ranked"] is False
    # Unknown amounts sort after every known one, even after a free model.
    assert groups[-1]["key"] == "m-unpriced"


def test_covered_use_is_named_and_counted_apart(
    client: Any, db_session: Any, test_user: Any
) -> None:
    """A subscription's use is neither free nor hidden, and the volume adds up."""
    day = NOW - timedelta(hours=1)

    def log(model: str, cost: float | None, source: str | None = None) -> None:
        _log(
            db_session,
            test_user,
            when=day,
            cost=cost,
            model=model,
            tokens=100,
            cost_source=source,
        )

    log("covered", 0, "subscription")
    log("covered", None, "subscription")
    log("mixed", 0, "subscription")
    log("mixed", 2)
    log("free", 0)
    log("partly", 0, "subscription")
    log("partly", 0)
    groups = {
        g["key"]: g for g in _groups(client, dimension="model", range="7d")["groups"]
    }
    assert {k: g["state"] for k, g in groups.items()} == {
        "covered": "Covered",
        "mixed": "Estimated",
        "free": "Free",
        "partly": "Free",
    }
    # A request is covered or free, never both.
    assert [groups[k]["free"] for k in ("covered", "free", "partly")] == [0, 1, 1]
    assert groups["partly"]["note"] == "A subscription covers 1 of 2 requests."
    assert [groups[k]["covered"] for k in ("covered", "mixed", "free")] == [2, 1, 0]
    assert groups["mixed"]["note"] == "A subscription covers 1 of 2 requests."
    series = client.get("/api/v1/cost/spend/series", params={"range": "7d"}).json()
    assert series["total"] == 2 and series["unpriced_requests"] == 0
    assert series["volume"] == {
        "requests": 7,
        "tokens": 700,
        "subscription_requests": 4,
        "subscription_tokens": 400,
    }


def test_sort_by_amount_pages_hundreds_with_a_stable_tie_breaker(
    client: Any, db_session: Any, test_user: Any
) -> None:
    """Hundreds of groups page without gaps or repeats; the count is separate."""
    day = NOW - timedelta(hours=1)
    for index in range(230):
        _log(
            db_session,
            test_user,
            when=day,
            cost=float(index % 7),
            principal=f"agent-{index:03d}",
        )
    seen: list[str] = []
    offset = 0
    while True:
        body = _groups(client, dimension="agent", range="7d", limit=100, offset=offset)
        seen.extend(g["key"] for g in body["groups"])
        if not body["has_more"]:
            break
        offset += 100
    assert len(seen) == 230 == len(set(seen))
    amounts = [
        g["amount"]
        for g in _groups(client, dimension="agent", range="7d", limit=200)["groups"]
    ]
    assert amounts == sorted(amounts, reverse=True)
    count = client.get(
        "/api/v1/cost/spend/groups/count", params={"dimension": "agent", "range": "7d"}
    ).json()
    assert count["count"] == 230
    searched = client.get(
        "/api/v1/cost/spend/groups/count",
        params={"dimension": "agent", "range": "7d", "search": "agent-00"},
    ).json()
    assert searched["count"] == 10


def test_trend_compares_the_equal_prior_window(
    client: Any, db_session: Any, test_user: Any
) -> None:
    """Trend is relative to the prior window; no prior data is explained."""
    _log(
        db_session, test_user, when=NOW - timedelta(hours=1), cost=3.0, principal="grew"
    )
    _log(
        db_session, test_user, when=NOW - timedelta(days=9), cost=2.0, principal="grew"
    )
    _log(
        db_session, test_user, when=NOW - timedelta(hours=1), cost=1.0, principal="new"
    )
    groups = {
        g["key"]: g for g in _groups(client, dimension="agent", range="7d")["groups"]
    }
    assert groups["grew"]["trend"] == pytest.approx(0.5)
    assert groups["new"]["trend"] is None
    assert groups["new"]["trend_note"] == "No usage in the prior period."


def test_series_matches_only_a_limit_over_the_same_period(
    client: Any, db_session: Any, test_user: Any
) -> None:
    """A monthly limit draws on the budget period and never on 30 days."""
    _budget(db_session, test_user, hard=100.0, soft=80.0)
    _log(db_session, test_user, when=NOW - timedelta(minutes=5), cost=10.0)
    period = client.get("/api/v1/cost/spend/series").json()
    assert period["window"]["range"] == "period"
    assert period["limit"]["limit_usd"] == 100.0
    assert period["limit"]["label"] == "Monthly limit"
    assert period["remaining_usd"] == pytest.approx(90.0)
    assert period["limit_note"] is None
    # Future days of the period carry no value.
    future = [p for p in period["points"] if p["date"] > NOW.date().isoformat()]
    assert all(p["cumulative"] is None for p in future)

    thirty = client.get("/api/v1/cost/spend/series", params={"range": "30d"}).json()
    assert thirty["limit"] is None
    assert thirty["limit_note"] == "No account limit covers this period."


def test_left_and_warning_follow_the_figure_that_enforces(
    client: Any, db_session: Any, test_user: Any
) -> None:
    """What is left and warned about is what the gateway counted."""
    _budget(db_session, test_user, hard=100.0, soft=5.0)
    row = _log(db_session, test_user, when=NOW - timedelta(minutes=5), cost=10.0)
    # A price corrected later changes the estimate, never the gateway's count.
    row.estimated_cost = 4.0
    db_session.commit()
    series = client.get("/api/v1/cost/spend/series").json()
    assert series["total"] == pytest.approx(4.0)
    assert series["remaining_usd"] == pytest.approx(90.0)
    assert series["limit_note"] == (
        "The limit has counted $10.00: it uses the price known when each request ran."
    )
    notice = client.get("/api/v1/cost/spend/attention").json()["budgets"][0]
    assert (notice["level"], notice["spent_usd"]) == ("warning", 10.0)


def test_no_warning_before_the_limit_counts_anything(
    client: Any, db_session: Any, test_user: Any
) -> None:
    """Estimates alone never announce a threshold the gateway has not reached."""
    from sqlalchemy import delete

    _budget(db_session, test_user, hard=100.0, soft=5.0)
    _log(db_session, test_user, when=NOW - timedelta(minutes=5), cost=10.0)
    db_session.execute(
        delete(models.BudgetSpendActivity).where(
            models.BudgetSpendActivity.account_id == test_user.account_id
        )
    )
    db_session.commit()
    series = client.get("/api/v1/cost/spend/series").json()
    assert series["remaining_usd"] == pytest.approx(100.0)
    assert "$0.00" in series["limit_note"]
    assert client.get("/api/v1/cost/spend/attention").json()["message"] is None


def test_closed_month_window(client: Any, db_session: Any, test_user: Any) -> None:
    """A named month is a closed period with its own prior month."""
    response = client.get("/api/v1/cost/spend/series", params={"month": "2026-02"})
    assert response.status_code == 200, response.text
    window = response.json()["window"]
    assert window["start"].startswith("2026-02-01")
    assert window["end"].startswith("2026-03-01")
    assert window["prior_start"].startswith("2026-01-01")
    assert window["closed"] is True
    assert len(response.json()["points"]) == 28


def test_exact_dates_bound_every_read(
    client: Any, db_session: Any, test_user: Any
) -> None:
    """A linked week reads that week in the chart, groups, count and work."""
    start = datetime(2026, 3, 2, tzinfo=UTC)
    dates = {"start": "2026-03-02T00:00:00Z", "end": "2026-03-09T00:00:00Z"}
    for offset, cost in ((-1, 1.0), (0, 2.0), (6, 4.0), (7, 8.0)):
        _log(db_session, test_user, when=start + timedelta(days=offset), cost=cost)
    series = client.get("/api/v1/cost/spend/series", params=dates).json()
    assert series["total"] == pytest.approx(6.0)
    assert series["window"]["range"] == "custom"
    assert series["window"]["label"] == "2 Mar 2026 to 8 Mar 2026"
    assert series["window"]["closed"] is True
    assert len(series["points"]) == 7
    groups = _groups(client, **dates)
    assert groups["total_usd"] == pytest.approx(6.0)
    count = client.get("/api/v1/cost/spend/groups/count", params=dates).json()
    assert count["count"] == 1
    work = client.get(
        "/api/v1/cost/spend/work", params={**dates, "key": str(test_user.id)}
    ).json()
    assert sum(unit["requests"] for unit in work["units"]) == 2
    assert client.get("/api/v1/cost/spend/attention", params=dates).status_code == 200


@pytest.mark.parametrize(
    "params",
    [
        {"start": "2026-03-02T00:00:00Z"},
        {"start": "2026-03-02T00:00:00", "end": "2026-03-09T00:00:00"},
        {"start": "2026-03-09T00:00:00Z", "end": "2026-03-02T00:00:00Z"},
        {"start": "2024-01-01T00:00:00Z", "end": "2026-03-02T00:00:00Z"},
        {
            "start": "2026-03-02T00:00:00Z",
            "end": "2026-03-09T00:00:00Z",
            "range": "7d",
        },
    ],
)
def test_exact_dates_are_refused_when_unclear(
    client: Any, params: dict[str, str]
) -> None:
    """Half a window, no zone, reversed, unbounded or two periods answer 422."""
    response = client.get("/api/v1/cost/spend/series", params=params)
    assert response.status_code == 422


def test_one_combined_notice_names_budget_and_price_gap(
    client: Any, db_session: Any, test_user: Any
) -> None:
    """A crossed threshold and a missing rate read as one sentence."""
    _budget(db_session, test_user, hard=100.0, soft=5.0)
    _log(db_session, test_user, when=NOW - timedelta(minutes=5), cost=10.0)
    _log(
        db_session,
        test_user,
        when=NOW - timedelta(minutes=5),
        cost=None,
        model="needs-rate",
    )
    body = client.get("/api/v1/cost/spend/attention").json()
    assert body["message"] == "Budget warning at $5.00. One model needs a price."
    assert body["budgets"][0]["level"] == "warning"
    assert body["budgets"][0]["href"].startswith("/console/spend/budgets")
    gap = body["price_gaps"][0]
    assert gap["model_alias"] == "needs-rate"
    assert gap["fix_href"].startswith("/console/models")


def test_no_notice_when_nothing_needs_attention(
    client: Any, db_session: Any, test_user: Any
) -> None:
    """Without crossed limits or gaps there is no strip."""
    _log(db_session, test_user, when=NOW - timedelta(minutes=5), cost=1.0)
    body = client.get("/api/v1/cost/spend/attention").json()
    assert body["message"] is None


def test_work_lists_each_run_and_session_once(
    client: Any, db_session: Any, test_user: Any
) -> None:
    """Opening a group lists its sessions with links, largest first."""
    day = NOW - timedelta(hours=1)
    for cost in (1.0, 2.0, 0.5):
        _log(db_session, test_user, when=day, cost=cost, principal="a1")
    response = client.get(
        "/api/v1/cost/spend/work",
        params={"dimension": "agent", "key": "a1", "range": "7d"},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["total"] == 3
    amounts = [u["amount"] for u in body["units"]]
    assert amounts == sorted(amounts, reverse=True)
    assert sum(amounts) == pytest.approx(3.5)
    assert {u["kind"] for u in body["units"]} == {"request"}


def test_gateway_coverage_counts_rate_limits_and_missing_rates(
    client: Any, db_session: Any, test_user: Any
) -> None:
    """A rate-limited request can have no billed cost and is not a gap."""
    day = NOW - timedelta(hours=1)
    _log(db_session, test_user, when=day, cost=1.0)
    _log(db_session, test_user, when=day, cost=None, status=429, tokens=0)
    _log(db_session, test_user, when=day, cost=None, model="needs-rate")
    response = client.get("/api/v1/account/gateway-usage/coverage")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["requests"] == 3
    assert body["rate_limited"] == 1
    assert body["failed"] == 1
    assert body["unpriced"] == 1
    assert body["unpriced_models"] == 1
    assert body["headline"] == "Traffic includes one model with no price."
    assert body["price_gaps"][0]["model_alias"] == "needs-rate"


def test_reprice_apply_refuses_a_stale_preview(db_session: Any, test_user: Any) -> None:
    """The preview token moves when a rate changes, so apply asks again."""
    start = NOW - timedelta(days=3)
    args = {
        "account_id": str(test_user.account_id),
        "start": start,
        "end": NOW,
        "only_unpriced": True,
    }
    before = work_cost.reprice_preview_token(db_session, **args)
    assert before == work_cost.reprice_preview_token(db_session, **args)
    db_session.add(
        models.ModelPriceOverride(
            account_id=test_user.account_id,
            model_alias="needs-rate",
            currency="USD",
            input_price_per_1k=0.001,
            output_price_per_1k=0.002,
            is_active=True,
        )
    )
    db_session.commit()
    assert before != work_cost.reprice_preview_token(db_session, **args)
    other_dates = {**args, "start": start - timedelta(days=1)}
    assert before != work_cost.reprice_preview_token(db_session, **other_dates)


def test_reprice_endpoint_returns_and_checks_the_token(
    client: Any, db_session: Any, test_user: Any, monkeypatch: Any
) -> None:
    """Dry run returns a token; a wrong token is refused before any write."""
    from preloop.api.endpoints import cost as cost_endpoints

    calls: list[bool] = []

    class _Result:
        rows_examined = 2
        rows_updated = 1
        rows_skipped = 1
        cost_before = 0.0
        cost_after = 1.0
        dry_run = True
        provider_lookup = None

    def fake_reprice(*_: Any, dry_run: bool, **__: Any) -> _Result:
        calls.append(dry_run)
        return _Result()

    monkeypatch.setattr(cost_endpoints, "reprice_gateway_usage", fake_reprice)
    body = {
        "start_date": (NOW - timedelta(days=2)).isoformat(),
        "end_date": NOW.isoformat(),
        "only_unpriced": True,
    }
    preview = client.post("/api/v1/cost/reprice", json={**body, "dry_run": True})
    assert preview.status_code == 200, preview.text
    token = preview.json()["preview_token"]
    assert token
    stale = client.post("/api/v1/cost/reprice", json={**body, "preview_token": "stale"})
    assert stale.status_code == 409
    assert stale.json()["detail"] == "Review the change again."
    assert calls == [True]
    ok = client.post("/api/v1/cost/reprice", json={**body, "preview_token": token})
    assert ok.status_code == 200, ok.text
    assert calls == [True, False]


def test_gateway_search_filters_by_result_and_names_the_rate_source(
    client: Any, db_session: Any, test_user: Any
) -> None:
    """Rate limited, failed, no price and allowed each select their own rows."""
    from preloop.models.crud import crud_gateway_usage_search_document

    day = NOW - timedelta(hours=1)
    rows = {
        "allowed": _log(
            db_session, test_user, when=day, cost=1.0, cost_source="catalog"
        ),
        "rate_limited": _log(
            db_session, test_user, when=day, cost=None, status=429, tokens=0
        ),
        "failed": _log(
            db_session, test_user, when=day, cost=None, status=500, tokens=0
        ),
        "unpriced": _log(db_session, test_user, when=day, cost=None),
    }
    for usage in rows.values():
        crud_gateway_usage_search_document.upsert_for_api_usage(
            db_session, api_usage=usage, searchable_text="request"
        )
    db_session.commit()
    for result, usage in rows.items():
        response = client.get(
            "/api/v1/account/gateway-usage/search",
            params={"result": result, "include_total": "true"},
        )
        assert response.status_code == 200, response.text
        body = response.json()
        ids = {item["api_usage_id"] for item in body["items"]}
        if result == "allowed":
            assert ids == {str(rows["allowed"].id), str(rows["unpriced"].id)}
        else:
            assert ids == {str(usage.id)}, result
    every = client.get("/api/v1/account/gateway-usage/search").json()["items"]
    by_id = {item["api_usage_id"]: item for item in every}
    assert by_id[str(rows["allowed"].id)]["rate_source"] == "catalog"
    assert by_id[str(rows["unpriced"].id)]["unpriced"] is True
    assert by_id[str(rows["rate_limited"].id)]["unpriced"] is False


def test_gateway_requests_list_every_request_with_its_own_count(
    client: Any, db_session: Any, test_user: Any
) -> None:
    """Requests without captured content are listed; filters and count agree."""
    day = NOW - timedelta(hours=1)
    allowed = _log(db_session, test_user, when=day, cost=1.0, cost_source="catalog")
    limited = _log(db_session, test_user, when=day, cost=None, status=429, tokens=0)
    failed = _log(db_session, test_user, when=day, cost=None, status=500, tokens=0)
    unpriced = _log(db_session, test_user, when=day, cost=None, model="needs-rate")
    expected = {
        None: {allowed, limited, failed, unpriced},
        "allowed": {allowed, unpriced},
        "rate_limited": {limited},
        "failed": {failed},
        "unpriced": {unpriced},
    }
    for result, rows in expected.items():
        params = {"result": result} if result else {}
        page = client.get("/api/v1/account/gateway-usage/requests", params=params)
        assert page.status_code == 200, page.text
        ids = {item["api_usage_id"] for item in page.json()["items"]}
        assert ids == {str(row.id) for row in rows}, result
        count = client.get(
            "/api/v1/account/gateway-usage/requests/count", params=params
        ).json()["count"]
        assert count == len(rows), result
    items = client.get("/api/v1/account/gateway-usage/requests").json()["items"]
    by_id = {item["api_usage_id"]: item for item in items}
    assert by_id[str(allowed.id)]["rate_source"] == "catalog"
    assert by_id[str(unpriced.id)]["unpriced"] is True
    # A rate-limited request has no billed cost and is not a price gap.
    assert by_id[str(limited.id)]["unpriced"] is False
    searched = client.get(
        "/api/v1/account/gateway-usage/requests", params={"search": "NEEDS-RA"}
    ).json()["items"]
    assert [item["api_usage_id"] for item in searched] == [str(unpriced.id)]
    literal = client.get(
        "/api/v1/account/gateway-usage/requests", params={"search": "%"}
    ).json()["items"]
    assert literal == []


def test_gateway_requests_open_the_same_agent_and_flow_as_breakdowns(
    client: Any, db_session: Any, test_user: Any
) -> None:
    """A Breakdowns count links here, so both must select the same requests."""
    when = NOW - timedelta(hours=1)
    reviewer = flow(db_session, test_user)
    mine = _log(db_session, test_user, when=when, cost=1.0, principal="writer")
    _log(db_session, test_user, when=when, cost=1.0, principal="other")
    execution = models.FlowExecution(flow_id=reviewer.id, status="SUCCEEDED")
    db_session.add(execution)
    db_session.flush()
    run = _log(db_session, test_user, when=when, cost=1.0, principal=str(execution.id))
    run.runtime_principal_type = "flow_execution"
    run.flow_id, run.flow_execution_id = reviewer.id, execution.id
    db_session.flush()
    path = "/api/v1/account/gateway-usage/requests"
    for params, row in (
        ({"agent_id": "writer"}, mine),
        ({"agent_id": "flow_runs"}, run),
        ({"flow_id": str(reviewer.id)}, run),
    ):
        items = client.get(path, params=params).json()["items"]
        assert [item["api_usage_id"] for item in items] == [str(row.id)], params
        assert client.get(path + "/count", params=params).json()["count"] == 1


def test_gateway_requests_page_newest_first_without_repeats(
    client: Any, db_session: Any, test_user: Any
) -> None:
    """Paging walks every request once in time order."""
    for minute in range(7):
        _log(db_session, test_user, when=NOW - timedelta(minutes=minute + 1), cost=1.0)
    seen: list[str] = []
    stamps: list[str] = []
    offset = 0
    while True:
        body = client.get(
            "/api/v1/account/gateway-usage/requests",
            params={"limit": 3, "offset": offset},
        ).json()
        seen += [item["api_usage_id"] for item in body["items"]]
        stamps += [item["timestamp"] for item in body["items"]]
        if not body["has_more"]:
            break
        offset += 3
    assert len(seen) == 7 == len(set(seen))
    assert stamps == sorted(stamps, reverse=True)


def test_unpriced_inbox_keeps_all_unresolved_models(
    db_session: Any, test_user: models.User
) -> None:
    """A missing price survives the selected period until the last gap closes."""
    from preloop.models.crud.console_inbox import InboxAccess, read_counts

    from tests.api.console_inbox_support import page

    when = NOW - timedelta(days=95)
    rows = [
        _log(db_session, test_user, when=when, cost=None, model=f"missing-{i}")
        for i in range(21)
    ]
    _log(db_session, test_user, when=when, cost=0, model="free")
    gaps = page(db_session, test_user, kind="limits")
    assert len(gaps) == 21
    assert all(row["fingerprint"] is None for row in gaps)
    assert not page(db_session, test_user, kind="limits", access=InboxAccess())
    access = InboxAccess(view_cost=True)
    assert read_counts(db_session, test_user, access)["waiting"] == 21
    rows[0].estimated_cost = 0
    db_session.flush()
    assert read_counts(db_session, test_user, access)["waiting"] == 20
    assert "price:missing-0" not in {
        row["id"] for row in page(db_session, test_user, kind="limits")
    }


def test_run_cost_links_only_verified_review_in_account(
    client: Any, db_session: Any, test_user: models.User
) -> None:
    """Keep cost once and drop unsafe, foreign or ambiguous attribution."""
    from tests.endpoints.test_work_cases import _flow, _run

    flow = _flow(db_session, test_user)
    run = _run(db_session, flow)
    usage = _log(db_session, test_user, when=NOW - timedelta(hours=1), cost=5.0)
    usage.flow_execution_id, usage.flow_id = run.id, flow.id
    url = "https://github.com/example/project/pull/42"
    record = models.IssueCostExecution(
        account_id=test_user.account_id,
        execution_id=run.id,
        flow_id=flow.id,
        status="FAILED",
        start_time=NOW,
        link="pull_request",
        pr_key=url,
    )
    db_session.add(record)

    def unit() -> dict[str, Any]:
        db_session.flush()
        body = client.get(
            "/api/v1/cost/spend/work",
            params={"dimension": "flow", "key": str(flow.id), "range": "7d"},
        ).json()
        assert body["total"] == 1 and body["units"][0]["amount"] == 5.0
        return body["units"][0]

    assert unit()["pull_request"] == "example/project#42"
    assert unit()["pull_request_url"] == url
    record.link = "ambiguous"
    assert unit()["pull_request_url"] is None
    record.link = "pull_request"
    record.pr_key = url.replace("https://", "https://person@")
    assert unit()["pull_request_url"] is None
    record.pr_key = url
    other = models.Account(organization_name="Other account")
    db_session.add(other)
    db_session.flush()
    record.account_id = other.id
    assert unit()["pull_request_url"] is None


def test_warning_uses_enforced_counter(
    client: Any, db_session: Any, test_user: Any
) -> None:
    """A later estimate correction cannot move an existing gateway counter."""
    from preloop.models.crud.budget import crud_budget_spend, get_period_start

    _budget(db_session, test_user, hard=100.0, soft=8.0)
    period = models.BudgetPeriod.monthly
    crud_budget_spend.upsert_spend(
        db_session,
        test_user.account_id,
        "account",
        None,
        None,
        period,
        get_period_start(NOW, period),
        8,
    )
    body = client.get("/api/v1/cost/spend/attention").json()
    assert body["budgets"][0]["spent_usd"] == 8
    assert body["budgets"][0]["level"] == "warning"


def test_agent_count_search_matches_renamed_group(
    client: Any, db_session: Any, test_user: Any
) -> None:
    """The displayed name can come from the prior period for the same key."""
    old = _log(
        db_session, test_user, when=NOW - timedelta(days=9), cost=2, principal="a1"
    )
    old.runtime_principal_name = "Previous label"
    db_session.commit()
    _log(db_session, test_user, when=NOW - timedelta(hours=2), cost=1, principal="a1")
    _log(
        db_session,
        test_user,
        when=NOW - timedelta(days=9),
        cost=3,
        principal="prior-only",
    )
    for search, expected in (("previous", 1), ("Agent a1", 0), ("", 1)):
        params = dict(dimension="agent", range="7d", search=search)
        groups = _groups(client, **params)["groups"]
        assert len(groups) == expected
        count = client.get("/api/v1/cost/spend/groups/count", params=params)
        assert count.json()["count"] == len(groups)
