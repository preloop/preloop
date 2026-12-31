"""Model, tool and limit evidence follows independent authorized windows."""

from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from preloop.api.endpoints import console_briefing, console_navigation
from preloop.models import models
from preloop.models.crud.briefing_traffic import forecast
from preloop.models.crud.budget import get_period_start
from preloop.models.crud.console_inbox import InboxAccess
from preloop.models.crud.console_inbox_usage import failure_groups
from tests.api.test_console_navigation import _seed
from tests.api.test_console_preferences import _save
from tests.models.crud.test_overview_pulse import _audit

ROOT = "/api/v1/console/briefing/"


def test_all_sections_and_switch(client: TestClient) -> None:
    """The saved switch gates every read, including the independent counts."""
    paths = [
        "usage",
        "gateway",
        "activity",
        "delivery",
        "compliance",
        "inventory",
        "inventory/page?tab=agents",
    ]
    for path in paths:
        assert client.get(ROOT + path).status_code == 403
    _save(client, new_console=True)
    for path in paths:
        response = client.get(ROOT + path)
        assert response.status_code == 200, response.text
        assert response.headers["cache-control"] == "private, no-store"
        assert "series" not in response.json()
    assert client.get(ROOT + "usage?range=all").status_code == 422
    assert client.get(ROOT + "usage?scope=" + "a" * 64).status_code == 409
    assert client.get(ROOT + "delivery?limit=51").status_code == 422
    _save(client, new_console=False)
    assert client.get(ROOT + "activity").status_code == 403


def test_pricing_and_budget(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    test_viewer_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A missing price, a measured zero, a prior and a calendar rollup differ."""
    _save(client, new_console=True)
    now = datetime.now(UTC)
    for days, amount in ((1, 0), (2, None), (8, 4), (15, 5)):
        row = _seed(db_session, test_user, "paid")
        row.timestamp = (now - timedelta(days=days)).replace(tzinfo=None)
        row.total_tokens = 10
        row.estimated_cost = amount
    _seed(db_session, test_viewer_user, "paid")
    policy = _seed(db_session, test_user, "budget")
    policy.subject_type = "global"
    db_session.add(
        models.BudgetSpendActivity(
            account_id=test_user.account_id,
            subject_type="account",
            period="monthly",
            period_start=get_period_start(now, models.BudgetPeriod.monthly),
            spend_usd=2,
        )
    )
    db_session.flush()
    url = ROOT + "usage?range=7d"
    spend = client.get(url).json()
    assert (
        spend["unit"] == "dollars" and spend["headline"] == 0 and spend["prior"] is None
    )
    assert spend["details"]["current"]["zero_priced"] == 1
    assert spend["coverage"]["unpriced"] == 1
    assert spend["details"]["budgets"][0]["spend"] == 2
    assert not spend["details"]["budgets"][0]["matches_range"]
    _save(client, usage_unit="tokens")
    usage = client.get(url).json()
    assert (
        usage["unit"] == "tokens" and usage["headline"] == 20 and usage["prior"] == 10
    )
    assert [v for v in usage["series"] if v is not None] == [10, 10]
    assert client.get(url + "&unit=dollars").json()["unit"] == "dollars"
    monkeypatch.setattr(console_navigation, "members_have_full_access", lambda: False)
    monkeypatch.setattr(
        console_navigation, "get_user_permissions", lambda *_: ["view_audit_logs"]
    )
    assert not client.get(url).json()["visible"]
    assert "model" not in client.get(ROOT + "gateway").json()["details"]["planes"]


@pytest.mark.parametrize("lost", [None, "edit_ai_models", "feature"])
def test_setting_prices_is_offered_only_where_it_works(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
    lost: str | None,
) -> None:
    """A role that may edit models is not enough: the account must agree too."""
    from preloop.plugins import account_hooks
    from preloop.services import price_gap_access

    _save(client, new_console=True)
    row = _seed(db_session, test_user, "paid")
    row.total_tokens, row.estimated_cost = 10, None
    db_session.flush()
    monkeypatch.setattr(
        price_gap_access, "price_overrides_available", lambda *_: lost != "feature"
    )

    def authorize(
        ctx: account_hooks.AuthorizationContext, action: str, resource: object
    ) -> account_hooks.Decision:
        assert ctx.user.id == test_user.id
        return account_hooks.Decision("deny") if action == lost else account_hooks.ALLOW

    previous = account_hooks.get_authorizer()
    account_hooks.register_authorizer(authorize)
    try:
        home = client.get(ROOT + "usage?range=7d").json()
        notice = client.get("/api/v1/cost/spend/attention?range=7d").json()
    finally:
        account_hooks.register_authorizer(previous)
    assert home["coverage"]["unpriced"] == 1 and notice["price_gaps"]
    assert home["details"]["can_set_prices"] is (lost is None)
    assert notice["can_set_prices"] is (lost is None)


def test_gateway(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Read counts and numeric headers without any credential or request text."""
    _save(client, new_console=True)
    token = _seed(db_session, test_user, "client")
    key = models.ApiKey(
        account_id=test_user.account_id,
        user_id=test_user.id,
        name="private-value",
        key_hash="private-value",
        key_prefix="sensitive",
    )
    db_session.add(key)
    db_session.flush()
    endpoint = ROOT + "gateway"
    idle = client.get(endpoint)
    assert idle.json()["unit"] == "requests"
    assert idle.json()["visible"] and idle.json()["details"]["active_keys"] == 1
    assert all(not p["served"] for p in idle.json()["details"]["planes"].values())
    assert all(
        text not in idle.text
        for text in ("private-value", "sensitive", token.token_hash)
    )
    _audit(db_session, test_user.account_id, "tool_call", "failed", datetime.now(UTC))
    db_session.flush()
    assert client.get(endpoint).json()["unit"] == "calls"
    usage = _seed(db_session, test_user, "paid")
    old = _seed(db_session, test_user, "paid")
    old.model_alias = "out-of-range"
    old.timestamp = datetime.now(UTC).replace(tzinfo=None) - timedelta(days=31)
    old.meta_data = {"rate_limit": {"requests_limit": 67}}
    usage.status_code = 429
    usage.meta_data = {
        "rate_limit": {"requests_limit": 10, "headers": {"key": "private-value"}}
    }
    db_session.flush()
    gateway = client.get(endpoint)
    model = gateway.json()["details"]["planes"]["model"]
    assert model["endpoints"] == ["/openai/v1", "/anthropic/v1", "/google/v1"]
    assert sum(n or 0 for n in model["failed_series"]) == 1
    assert model["failed"] == model["rate_limited"] == 1
    assert model["limits"][0]["requests_limit"] == 10
    assert "out-of-range" not in gateway.text and "private-value" not in gateway.text


def test_gateway_failures_say_what_and_who(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The largest group leads, with a caller only for someone who may see it."""
    _save(client, new_console=True)
    agent = _seed(db_session, test_user, "agent")
    now = datetime.now(UTC).replace(tzinfo=None)
    detail = "This agent is not allowed to use this model. secret-text"
    for index, status in enumerate((403, 403, 403, 502, 200)):
        usage = _seed(db_session, test_user, "paid")
        usage.status_code = status
        usage.model_alias = "large-model"
        usage.timestamp = now - timedelta(minutes=index + 1)
        usage.runtime_principal_type = "managed_agent"
        usage.runtime_principal_id = str(agent.id)
        usage.meta_data = {"error_detail": detail}
    db_session.flush()
    response = client.get(ROOT + "gateway")
    groups = response.json()["details"]["planes"]["model"]["failures"]
    assert [(g["status_code"], g["count"]) for g in groups] == [(403, 3), (502, 1)]
    assert groups[0]["model"] == "large-model" and groups[0]["sampled"] == 3
    assert groups[0]["cause"] in ("refused", "model_not_allowed")
    assert [(c["name"], c["count"]) for c in groups[0]["callers"]] == [
        (agent.display_name, 3)
    ]
    assert "secret-text" not in response.text
    # Someone who may read spend but no agents gets the numbers, not a name.
    monkeypatch.setattr(console_navigation, "members_have_full_access", lambda: False)
    monkeypatch.setattr(
        console_navigation, "get_user_permissions", lambda *_: ["view_cost"]
    )
    monkeypatch.setattr(
        console_briefing, "inbox_access", lambda *_: InboxAccess(view_cost=True)
    )
    response = client.get(ROOT + "gateway")
    groups = response.json()["details"]["planes"]["model"]["failures"]
    assert groups[0]["count"] == 3 and groups[0]["callers"] == []
    assert agent.display_name not in response.text


def test_requests_the_caller_cancelled_are_not_failures(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Home and the Inbox share one meaning of a failed request."""
    _save(client, new_console=True)
    now = datetime.now(UTC).replace(tzinfo=None)

    def send(status: int) -> None:
        usage = _seed(db_session, test_user, "paid")
        usage.status_code = status
        usage.model_alias = "large-model"
        usage.timestamp = now - timedelta(minutes=1)
        db_session.flush()

    def read() -> tuple[int, list[int], list[int]]:
        plane = client.get(ROOT + "gateway").json()["details"]["planes"]["model"]
        groups = failure_groups(
            db_session, test_user, InboxAccess(view_cost=True), datetime.now(UTC)
        )
        return (
            plane["failed"],
            [g["status_code"] for g in plane.get("failures", [])],
            [g["status_code"] for g in groups.get("large-model", [])],
        )

    send(499)
    assert read() == (0, [], [])
    send(502)
    assert read() == (1, [502], [502])


@pytest.mark.parametrize(
    ("status", "hours", "over"), [(503, 48, True), (503, 1, False), (403, 48, False)]
)
def test_an_outage_that_ended_is_over_on_home_and_in_the_inbox(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    status: int,
    hours: int,
    over: bool,
) -> None:
    """Home sends nobody to the Inbox for a failure the Inbox dropped."""
    _save(client, new_console=True)
    usage = _seed(db_session, test_user, "paid")
    usage.status_code = status
    usage.error_class = "upstream_overloaded" if status == 503 else None
    usage.model_alias = "large-model"
    usage.timestamp = (datetime.now(UTC) - timedelta(hours=hours)).replace(tzinfo=None)
    db_session.flush()
    plane = client.get(ROOT + "gateway?range=7d").json()["details"]["planes"]["model"]
    assert [group["over"] for group in plane["failures"]] == [over]
    items = client.get("/api/v1/console/inbox?kind=failures").json()["items"]
    assert any(item["id"] == "model:large-model" for item in items) is not over


def test_threshold() -> None:
    """Projection starts at one tenth of a finite period with positive spend."""
    start = datetime.now(UTC)
    end = start + timedelta(days=10)
    tenth = start + timedelta(days=1)
    assert forecast(1, start, end, tenth) == 10
    assert forecast(1, start, end, tenth - timedelta(microseconds=1)) is None
    assert forecast(0, start, end, tenth) is None
    assert forecast(1, None, None, tenth) is None
    assert forecast(1, start, end, end) is None


def test_period_edges(db_session: Session, test_user: models.User) -> None:
    """A sample on a shared edge belongs only to the newer interval."""
    from preloop.models.crud.briefing_traffic import usage
    from preloop.models.crud.console_briefing import Read
    from preloop.models.crud.console_inbox import InboxAccess

    now = datetime(2026, 12, 1, tzinfo=UTC)
    for days, cost in ((2, 1), (1, 2), (0, 4)):
        row = _seed(db_session, test_user, "paid")
        row.timestamp = (now - timedelta(days=days)).replace(tzinfo=None)
        row.estimated_cost = cost
    db_session.flush()
    read = Read(
        db_session, test_user, "scope", None, {"cost"}, InboxAccess(), "24h", now
    )
    data = usage(read, "dollars")
    assert data.prior == 1 and data.headline == 2
    assert data.series == [2] + [None] * 23
    assert data.details["budgets"] == []


def test_resolved_tool_and_labels(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Use a refusal once and never send untrusted endpoint or provider text."""
    _save(client, new_console=True)
    now = datetime.now(UTC)
    for action, status, seconds in (
        ("tool_call", "pending_approval", 2),
        ("approval_created", "success", 1),
        ("approval_denied", "success", 0),
    ):
        _audit(
            db_session,
            test_user.account_id,
            action,
            status,
            now - timedelta(seconds=seconds),
            {
                **({"correlation_id": "sample"} if action != "approval_denied" else {}),
                **({"approval_id": "event"} if action != "tool_call" else {}),
            },
            "https://example.com/hidden",
        )
    usage = _seed(db_session, test_user, "paid")
    usage.model_alias = "https://example.com/hidden"
    usage.provider_name = "private@example.com"
    usage.meta_data = {"rate_limit": {"requests_remaining": 0}}
    db_session.flush()
    response = client.get(ROOT + "gateway")
    assert "example.com" not in response.text
    planes = response.json()["details"]["planes"]
    assert planes["tool"]["requests"] == planes["tool"]["failed"] == 1
    assert planes["model"]["limits"][0]["requests_remaining"] == 0
    activity = client.get(ROOT + "activity?kind=tool&filter=errors")
    assert activity.json()["headline"] == 1
    assert "example.com" not in activity.text


def test_rate_snapshot_failure(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Optional header failure does not turn a served plane into an idle plane."""
    from sqlalchemy.exc import SQLAlchemyError

    from preloop.models.crud.api_usage import crud_api_usage

    def unavailable(*args: object, **kwargs: object) -> None:
        raise SQLAlchemyError("rate limits unavailable")

    _save(client, new_console=True)
    _seed(db_session, test_user, "paid")
    monkeypatch.setattr(crud_api_usage, "get_latest_rate_limit_snapshots", unavailable)
    result = client.get(ROOT + "gateway").json()
    assert result["coverage"]["limits"] == "unavailable"
    assert result["details"]["planes"]["model"]["served"]
    assert result["headline"] == 1


def test_requests_that_cost_nothing_do_not_ask_for_a_price(
    db_session: Session, test_user: models.User
) -> None:
    """Home asks for the same prices as the Pricing page."""
    from preloop.models.crud.briefing_traffic import _models
    from preloop.models.crud.console_briefing import Read
    from preloop.models.crud.console_inbox import InboxAccess

    now = datetime(2026, 12, 14, 11, 23, 45, tzinfo=UTC)
    read = Read(
        db_session, test_user, "scope", None, {"cost"}, InboxAccess(), "24h", now
    )
    for status, total, source in (
        (200, 40, None),
        (500, 40, None),
        (403, 0, None),
        (401, None, None),
        (200, 40, "subscription"),
    ):
        row = _seed(db_session, test_user, "paid")
        row.timestamp = now - timedelta(hours=1)
        row.status_code, row.total_tokens = status, total
        row.estimated_cost, row.cost_source = None, source
    db_session.flush()
    facts = _models(read, read.window)
    assert (facts["requests"], facts["unpriced"]) == (5, 2)


@pytest.mark.parametrize("period", ["24h", "30d", "1y"])
def test_model_buckets_cover_only_the_requested_interval(
    db_session: Session,
    test_user: models.User,
    test_viewer_user: models.User,
    period: str,
) -> None:
    """One bounded aggregate per bucket, including both partial UTC edges.

    The failed rows are a read of their own: whose call failed is only in the
    metadata, which the covering index of the totals does not carry.
    """
    from unittest.mock import patch

    from preloop.models.crud.briefing_traffic import _models
    from preloop.models.crud.console_briefing import Read
    from preloop.models.crud.console_inbox import InboxAccess

    now = datetime(2026, 12, 14, 11, 23, 45, 600, tzinfo=UTC)
    read = Read(
        db_session, test_user, "scope", None, {"cost"}, InboxAccess(), period, now
    )
    window = read.window
    tick = timedelta(microseconds=1)
    first = _seed(db_session, test_user, "free")
    first.timestamp = window.since
    first.prompt_tokens, first.completion_tokens, first.total_tokens = 8, 3, 5
    first.cache_read_tokens, first.cache_creation_tokens, first.reasoning_tokens = (
        4,
        2,
        1,
    )
    edge = _seed(db_session, test_user, "paid")
    edge.timestamp = window.starts[1]
    edge.status_code = 429
    edge.currency = "EUR"
    last = _seed(db_session, test_user, "paid")
    last.timestamp = window.until - tick
    last.total_tokens = 7
    last.estimated_cost = 2.5
    for at in (window.since - tick, window.until):
        _seed(db_session, test_user, "paid").timestamp = at
    for purpose in ("replay_validation", "governance_analysis"):
        internal = _seed(db_session, test_user, "paid")
        internal.timestamp = window.since
        internal.meta_data = {"purpose": purpose}
    ordinary = _seed(db_session, test_user, "paid")
    ordinary.timestamp = window.since
    ordinary.action_type = "other"
    _seed(db_session, test_viewer_user, "paid").timestamp = window.since
    db_session.flush()

    with patch.object(db_session, "execute", wraps=db_session.execute) as execute:
        facts = _models(read, window)
    dialect = db_session.get_bind().dialect
    totals, failures = (
        str(call.args[0].compile(dialect=dialect)) for call in execute.call_args_list
    )
    assert "LATERAL" in totals and "GROUP BY" not in totals
    assert "'purpose'" in failures and "status_code >= 400" in failures
    empty = [None] * (len(window.starts) - 3)
    assert facts == {
        "requests": 3,
        "failed": 1,
        "rate_limited": 1,
        "unpriced": 1,
        "zero_priced": 1,
        "missing_tokens": 1,
        "input": 8,
        "output": 3,
        "cache_read": 4,
        "cache_creation": 2,
        "reasoning": 1,
        "tokens": 18,
        "dollars": 2.5,
        "requests_series": [1, 1, *empty, 1],
        "failed_series": [0, 1, *empty, 0],
        "dollars_series": [0, None, *empty, 2.5],
        "tokens_series": [11, None, *empty, 7],
    }

    # Keep partial prices separate from complete buckets, even at zero.
    mixed = _seed(db_session, test_user, "paid")
    mixed.timestamp = edge.timestamp
    mixed.estimated_cost = 1.25
    unknown = _seed(db_session, test_user, "paid")
    unknown.timestamp = first.timestamp
    unknown.estimated_cost = None
    db_session.flush()
    partial = _models(read, window)
    assert partial["dollars"] == 3.75
    assert partial["dollars_series"] == [None, None, *empty, 2.5]
    assert partial["partial_dollars_series"] == [0, 1.25, *empty, None]


@pytest.mark.parametrize(
    ("period", "since", "prior_since", "prior_until", "buckets"),
    [
        ("today", (12, 14), (12, 13), (12, 13, 11, 23, 45), 12),
        ("this-month", (12, 1), (11, 1), (11, 14, 11, 23, 45), 14),
    ],
)
def test_calendar_periods_start_where_budgets_do(
    db_session: Session,
    test_user: models.User,
    period: str,
    since: tuple[int, ...],
    prior_since: tuple[int, ...],
    prior_until: tuple[int, ...],
    buckets: int,
) -> None:
    """Today and This month are UTC periods to date, like the budget counters."""
    from preloop.models.crud.console_briefing import Read
    from preloop.models.crud.console_inbox import InboxAccess

    now = datetime(2026, 12, 14, 11, 23, 45, tzinfo=UTC)
    read = Read(
        db_session, test_user, "scope", None, {"cost"}, InboxAccess(), period, now
    )
    assert read.window.since_utc == datetime(2026, *since, tzinfo=UTC)
    assert read.window.until_utc == now
    assert len(read.window.starts) == buckets
    # The same elapsed part of the previous period, not all of it.
    assert read.previous.since_utc == datetime(2026, *prior_since, tzinfo=UTC)
    assert read.previous.until_utc == datetime(2026, *prior_until, tzinfo=UTC)


def test_a_calendar_period_is_never_empty_or_past_its_predecessor(
    db_session: Session, test_user: models.User
) -> None:
    """Midnight on the first, and a month longer than the one before it."""
    from preloop.models.crud.console_briefing import Read
    from preloop.models.crud.console_inbox import InboxAccess

    def read(period: str, now: datetime) -> Read:
        return Read(
            db_session, test_user, "scope", None, {"cost"}, InboxAccess(), period, now
        )

    midnight = read("this-month", datetime(2027, 1, 1, tzinfo=UTC))
    assert midnight.window.since_utc == datetime(2026, 12, 1, tzinfo=UTC)
    long = read("this-month", datetime(2027, 3, 31, 12, tzinfo=UTC))
    assert long.previous.since_utc == datetime(2027, 2, 1, tzinfo=UTC)
    assert long.previous.until_utc == datetime(2027, 3, 1, tzinfo=UTC)


def test_this_month_is_measured_against_the_monthly_budget(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """The month to date and its monthly limit share a start; 30 days do not."""
    _save(client, new_console=True)
    policy = _seed(db_session, test_user, "budget")
    policy.subject_type = "global"
    policy.period = models.BudgetPeriod.monthly
    db_session.flush()

    def matches(period: str) -> bool:
        data = client.get(ROOT + "usage?range=" + period).json()
        assert data["range"] == period
        return bool(data["details"]["budgets"][0]["matches_range"])

    assert matches("this-month")
    assert not matches("30d")


@pytest.mark.parametrize(
    ("period", "now", "expected"),
    [
        # Every calendar period starts on this day, so starts prove nothing.
        ("this-month", datetime(2027, 1, 1, 9, tzinfo=UTC), {"monthly"}),
        ("today", datetime(2027, 1, 1, 9, tzinfo=UTC), {"daily"}),
        # A Monday: the week starts today as well.
        ("today", datetime(2026, 12, 14, 9, tzinfo=UTC), {"daily"}),
        ("30d", datetime(2027, 1, 1, 9, tzinfo=UTC), set()),
    ],
)
def test_only_a_budget_of_the_same_period_matches_the_range(
    db_session: Session,
    test_user: models.User,
    period: str,
    now: datetime,
    expected: set[str],
) -> None:
    """Another period's limit is never shown as the one for this range."""
    from preloop.models.crud.briefing_traffic import balances
    from preloop.models.crud.console_briefing import Read
    from preloop.models.crud.console_inbox import InboxAccess

    for kind in models.BudgetPeriod:
        db_session.add(
            models.BudgetPolicy(
                account_id=test_user.account_id,
                subject_type="global",
                period=kind,
                hard_limit_usd=10,
            )
        )
    db_session.flush()
    read = Read(
        db_session, test_user, "scope", None, {"cost"}, InboxAccess(), period, now
    )
    facts = balances(read)
    assert len(facts) == len(models.BudgetPeriod)
    assert {fact["period"] for fact in facts if fact["matches_range"]} == expected
