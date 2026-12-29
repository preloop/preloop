"""Inbox rows carry what a person needs to answer them in place."""

import re
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import console_inbox as crud
from preloop.models.crud import console_inbox_usage as usage_reads
from preloop.models.crud.attention_dismissal import crud_attention_dismissal
from preloop.services.model_gateway_errors import (
    CLAUDE_SUBSCRIPTION_RECONNECT_ERROR,
    SUBSCRIPTION_RECONNECT_ERROR,
    SUBSCRIPTION_RENEWING_ERROR,
)
from tests.api.test_console_advisories import fail, flow

EVERYTHING = crud.InboxAccess(
    view_agents=True,
    manage_agents=True,
    view_flows=True,
    view_cost=True,
    manage_budgets=True,
)
REFUSED_BY_LIST = (
    "Model 'example-large' is not in this agent's allowed models (example-small)."
)


def now() -> datetime:
    """Naive UTC, as usage timestamps are stored."""
    return datetime.now(UTC).replace(tzinfo=None)


def used(
    db: Session,
    user: models.User,
    model: str | None = "example-large",
    *,
    ago: timedelta = timedelta(minutes=5),
    **values: Any,
) -> models.ApiUsage:
    """Record one gateway request."""
    fields: dict[str, Any] = {
        "status_code": 200,
        "provider_name": "example-provider",
        "total_tokens": 100,
        "estimated_cost": 0,
        "cost_source": "catalog",
        "action_type": "model_gateway",
        **values,
    }
    row = models.ApiUsage(
        account_id=user.account_id,
        user_id=user.id,
        endpoint="/v1/chat/completions",
        method="POST",
        duration=0.2,
        model_alias=model,
        timestamp=now() - ago,
        **fields,
    )
    db.add(row)
    db.flush()
    return row


def failed(db: Session, user: models.User, **values: Any) -> models.ApiUsage:
    """Record one failed gateway request without tokens or cost."""
    return used(
        db,
        user,
        **{
            "status_code": 502,
            "total_tokens": 0,
            "estimated_cost": None,
            "cost_source": None,
            **values,
        },
    )


def agent(db: Session, user: models.User, name: str) -> models.ManagedAgent:
    """Add one active agent of the account."""
    row = models.ManagedAgent(
        account_id=user.account_id,
        owner_user_id=user.id,
        display_name=name,
        agent_kind="codex",
        session_source_type="client",
        session_source_id=uuid4().hex,
        lifecycle_updated_at=now(),
        last_seen_at=now(),
        lifecycle_state="active",
    )
    db.add(row)
    db.flush()
    return row


def rows(
    db: Session,
    user: models.User,
    prefix: str = "",
    access: crud.InboxAccess = EVERYTHING,
) -> list[dict[str, Any]]:
    """Read the waiting tab, optionally one id prefix."""
    items, _ = crud.read_page(db, user, access, limit=50)
    return [item for item in items if item["id"].startswith(prefix)]


def answer(
    db: Session, user: models.User, item: str, fingerprint: str, **values: Any
) -> None:
    """Dismiss one item for the account."""
    crud_attention_dismissal.upsert(
        db,
        account_id=user.account_id,
        item_id=item,
        fingerprint=fingerprint,
        reason=values.pop("reason", "expected"),
        dismissed_by_user_id=user.id,
        commit=False,
        **values,
    )


# -- $0 requests -----------------------------------------------------------


def test_each_free_model_asks_its_own_question(
    db_session: Session, test_user: models.User
) -> None:
    """One row per model, in Limits and prices, with counts and dates."""
    used(db_session, test_user, ago=timedelta(days=2))
    used(db_session, test_user)
    used(db_session, test_user, "example-small")
    used(db_session, test_user, "cancelled", status_code=499)
    used(db_session, test_user, "plan", cost_source="subscription")
    used(db_session, test_user, "old", ago=timedelta(days=9))
    found = rows(db_session, test_user, "pricing:")
    assert {row["id"] for row in found} == {
        "pricing:zero-priced:example-large",
        "pricing:zero-priced:example-small",
    }
    row = next(r for r in found if r["id"].endswith("large"))
    assert row["kind"] == "limits"
    assert row["title"] == "example-large is recorded at $0"
    assert row["evidence"]["source"] == "zero_price"
    assert row["evidence"]["requests"] == 2
    assert row["evidence"]["providers"] == ["example-provider"]
    assert row["evidence"]["first_at"] < row["evidence"]["newest_at"]
    counts = crud.read_counts(db_session, test_user, EVERYTHING)
    assert counts["by_kind"]["limits"] == 2


def test_free_answer_holds_until_a_new_free_model(
    db_session: Session, test_user: models.User
) -> None:
    """More $0 requests of an accepted model stay quiet; a new model asks."""
    used(db_session, test_user)
    row = rows(db_session, test_user, "pricing:")[0]
    answer(db_session, test_user, row["id"], row["fingerprint"])
    used(db_session, test_user, ago=timedelta(0))
    assert rows(db_session, test_user, "pricing:") == []
    hidden = crud.read_dismissed(db_session, test_user, EVERYTHING)
    assert [item["id"] for item in hidden] == [row["id"]]
    used(db_session, test_user, "example-new")
    assert [
        r["evidence"]["model"] for r in rows(db_session, test_user, "pricing:")
    ] == ["example-new"]


def test_classic_answer_for_a_set_of_models_still_counts(
    db_session: Session, test_user: models.User
) -> None:
    """The older single answer names every model it accepted."""
    used(db_session, test_user)
    used(db_session, test_user, "example-small")
    used(db_session, test_user, "example-new")
    answer(
        db_session,
        test_user,
        "pricing:zero-priced",
        "zero:example-large,example-small",
    )
    assert [
        r["evidence"]["model"] for r in rows(db_session, test_user, "pricing:")
    ] == ["example-new"]
    hidden = crud.read_dismissed(db_session, test_user, EVERYTHING)
    assert [(item["id"], item["title"]) for item in hidden] == [
        ("pricing:zero-priced", "2 models accepted at $0")
    ]


def test_a_repaired_price_stays_quiet_until_the_next_zero(
    db_session: Session, test_user: models.User
) -> None:
    """Saving a price answers for past requests only."""
    used(db_session, test_user)
    row = rows(db_session, test_user, "pricing:")[0]
    answer(
        db_session,
        test_user,
        row["id"],
        f"last:{row['evidence']['newest_at']}",
        reason="fixed",
    )
    assert rows(db_session, test_user, "pricing:") == []
    used(db_session, test_user, ago=timedelta(0))
    assert [r["id"] for r in rows(db_session, test_user, "pricing:")] == [row["id"]]


@pytest.mark.parametrize(
    "access",
    [
        crud.InboxAccess(manage_agents=True, manage_budgets=True),
        crud.InboxAccess(view_cost=True),
    ],
)
def test_free_question_needs_cost_access_and_someone_who_can_answer(
    db_session: Session, test_user: models.User, access: crud.InboxAccess
) -> None:
    """Without cost access, or any way to answer, there is no question."""
    used(db_session, test_user)
    assert rows(db_session, test_user, "pricing:", access) == []


def test_free_question_never_names_another_accounts_model(
    db_session: Session, test_user: models.User, test_viewer_user: models.User
) -> None:
    """Requests of another account are not read."""
    if test_viewer_user.account_id == test_user.account_id:
        pytest.skip("the viewer shares the account")
    used(db_session, test_viewer_user)
    assert rows(db_session, test_user, "pricing:") == []


def test_long_model_names_fit_the_dismissal_id(
    db_session: Session, test_user: models.User
) -> None:
    """The item id is bounded by the column that stores the answer."""
    used(db_session, test_user, "m" * 250)
    row = rows(db_session, test_user, "pricing:")[0]
    assert len(row["id"]) <= 255
    answer(db_session, test_user, row["id"], row["fingerprint"])
    assert rows(db_session, test_user, "pricing:") == []


@pytest.mark.parametrize("name", ["example-large", "m" * 250])
def test_usage_rows_carry_the_id_of_the_free_answer(
    db_session: Session, test_user: models.User, name: str
) -> None:
    """Pricing stores its answer under the same id as the Inbox."""
    from preloop.services.model_gateway_usage import ModelGatewayUsageService

    used(db_session, test_user, name)
    item = rows(db_session, test_user, "pricing:")[0]["id"]
    row = {
        "ai_model_id": None,
        "model_alias": name,
        "provider_name": "example-provider",
        "request_count": 1,
        "estimated_cost": 0,
        "zero_priced_request_count": 1,
    }
    read = ModelGatewayUsageService._account_model_row_to_schema
    assert read(row).zero_price_item_id == item
    row["zero_priced_request_count"] = 0
    assert read(row).zero_price_item_id is None


def test_only_account_usage_carries_the_free_answer_id(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Session, flow and key usage have no such question, so no id."""
    from preloop.schemas import gateway_usage as schemas

    used(db_session, test_user, "example-free")
    summary = client.get("/api/v1/account/gateway-usage/summary").json()
    assert [row["zero_price_item_id"] for row in summary["usage_by_model"]] == [
        "pricing:zero-priced:example-free"
    ]
    # A later priced request does not move the time of the newest $0 one.
    newest = rows(db_session, test_user, "pricing:")[0]["evidence"]["newest_at"]
    used(db_session, test_user, "example-free", ago=timedelta(0), estimated_cost=2)
    (row,) = client.get("/api/v1/account/gateway-usage/summary").json()[
        "usage_by_model"
    ]
    assert datetime.fromisoformat(row["zero_priced_last_at"]) == (
        datetime.fromisoformat(newest)
    )
    for other in (
        schemas.RuntimeSessionUsageByModel,
        schemas.GatewayUsageByModel,
        schemas.ManagedAgentUsageByModel,
    ):
        assert "zero_price_item_id" not in other.model_fields


def test_a_set_answer_lists_each_model_and_its_own_id(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """The older answer for a set says which models it covers."""
    long = "m" * 250
    answer(db_session, test_user, "pricing:zero-priced", f"zero:example-small,{long}")
    answer(db_session, test_user, "agent:one", "zero:example-small")
    items = {
        item["item_id"]: item["zero_price_models"]
        for item in client.get("/api/v1/attention/dismissals").json()["items"]
    }
    assert items == {
        "agent:one": [],
        "pricing:zero-priced": [
            {"model": "example-small", "item_id": "pricing:zero-priced:example-small"},
            {"model": long, "item_id": usage_reads.zero_price_item_id(long)},
        ],
    }


# -- Dismissal choices -----------------------------------------------------


def test_expected_means_do_not_tell_me_again(
    db_session: Session, test_user: models.User
) -> None:
    """The wildcard answer hides later failures of the same item."""
    failed(db_session, test_user)
    row = rows(db_session, test_user, "model:")[0]
    answer(db_session, test_user, row["id"], "*")
    failed(db_session, test_user, ago=timedelta(0))
    assert rows(db_session, test_user, "model:") == []
    hidden = crud.read_dismissed(db_session, test_user, EVERYTHING)
    assert [item["id"] for item in hidden] == [row["id"]]


def test_fixed_returns_on_a_newer_failure_only(
    db_session: Session, test_user: models.User
) -> None:
    """A cancelled request is not a failure and never brings a row back."""
    failed(db_session, test_user)
    row = rows(db_session, test_user, "model:")[0]
    answer(db_session, test_user, row["id"], row["fingerprint"], reason="fixed")
    failed(
        db_session,
        test_user,
        ago=timedelta(minutes=1),
        status_code=499,
        error_class="client_cancelled",
    )
    assert rows(db_session, test_user, "model:") == []
    failed(db_session, test_user, ago=timedelta(0))
    assert len(rows(db_session, test_user, "model:")) == 1


# -- Failed requests -------------------------------------------------------


def test_identical_errors_are_one_group_with_the_caller(
    db_session: Session, test_user: models.User
) -> None:
    """The same error five times is one line that names who called."""
    caller = agent(db_session, test_user, "Build agent")
    for minutes in (50, 40, 30, 20, 10):
        failed(
            db_session,
            test_user,
            ago=timedelta(minutes=minutes),
            status_code=403,
            runtime_principal_type="managed_agent",
            runtime_principal_id=str(caller.id),
        )
    row = rows(db_session, test_user, "model:")[0]
    assert row["detail"].startswith("5 failed requests, error 403, from ")
    evidence = row["evidence"]
    assert evidence["count"] == 5
    assert len(evidence["failures"]) == 1
    group = evidence["failures"][0]
    assert (group["status_code"], group["count"]) == (403, 5)
    assert group["first_at"] < group["at"]
    assert group["cause"] == "refused"
    assert group["callers"] == [
        {"type": "agent", "id": str(caller.id), "name": "Build agent", "count": 5}
    ]
    assert group["sampled"] == 5


def test_callers_by_session_source_and_flow(
    db_session: Session, test_user: models.User
) -> None:
    """Older receipts name the agent by its session source; flows by id."""
    caller = agent(db_session, test_user, "Laptop agent")
    target = flow(db_session, test_user)
    failed(
        db_session,
        test_user,
        runtime_principal_type="client",
        runtime_principal_id=caller.session_source_id,
    )
    failed(db_session, test_user, flow_id=target.id)
    failed(db_session, test_user)
    row = rows(db_session, test_user, "model:")[0]
    assert ", from " not in row["detail"]
    group = row["evidence"]["failures"][0]
    assert {(c["type"], c["name"]) for c in group["callers"]} == {
        ("agent", "Laptop agent"),
        ("flow", target.name),
    }
    assert group["sampled"] == 3


def test_hidden_callers_are_not_named(
    db_session: Session, test_user: models.User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An agent or flow this person may not open never appears by name."""
    from preloop.plugins import account_hooks

    caller = agent(db_session, test_user, "Secret agent")
    target = flow(db_session, test_user, "Secret flow")
    failed(
        db_session,
        test_user,
        runtime_principal_type="managed_agent",
        runtime_principal_id=str(caller.id),
    )
    failed(db_session, test_user, flow_id=target.id)

    def deny(ctx: Any, action: str, resource: Any) -> account_hooks.Decision:
        if action == account_hooks.ACTION_RESOURCE_VIEW:
            return account_hooks.Decision("deny")
        return account_hooks.ALLOW

    monkeypatch.setattr(account_hooks, "_authorizer", deny)
    found = rows(db_session, test_user, "model:")
    assert found[0]["evidence"]["failures"][0]["callers"] == []
    assert "Secret" not in str(found)
    monkeypatch.setattr(account_hooks, "_authorizer", None)
    blind = crud.InboxAccess(view_cost=True)
    found = rows(db_session, test_user, "model:", blind)
    assert found[0]["evidence"]["failures"][0]["callers"] == []


@pytest.mark.parametrize(
    ("values", "cause"),
    [
        (
            {"status_code": 403, "meta_data": {"error_detail": REFUSED_BY_LIST}},
            "model_not_allowed",
        ),
        # One class covers budgets and a run's own limits; the detail says which.
        (
            {
                "status_code": 429,
                "error_class": "budget_exceeded",
                "meta_data": {"error_detail": "Model gateway budget exceeded: x"},
            },
            "budget",
        ),
        (
            {
                "status_code": 429,
                "error_class": "budget_exceeded",
                "meta_data": {"error_detail": "execution turn ceiling reached: 4"},
            },
            "limit_turns",
        ),
        ({"status_code": 429, "error_class": "budget_exceeded"}, "limit_unknown"),
        (
            {"status_code": 403, "meta_data": {"budget_denied": True}},
            "limit_unknown",
        ),
        ({"status_code": 401, "error_class": "upstream_auth"}, "credential"),
        (
            {"status_code": 401, "error_class": SUBSCRIPTION_RECONNECT_ERROR},
            "sign_in",
        ),
        (
            {"status_code": 401, "error_class": CLAUDE_SUBSCRIPTION_RECONNECT_ERROR},
            "sign_in",
        ),
        (
            {"status_code": 503, "error_class": SUBSCRIPTION_RENEWING_ERROR},
            "sign_in_renewing",
        ),
        ({"status_code": 429, "error_class": "upstream_quota_exhausted"}, "quota"),
        ({"status_code": 429, "error_class": "upstream_rate_limited"}, "rate_limited"),
        ({"status_code": 503, "error_class": "upstream_overloaded"}, "provider_down"),
        ({"status_code": 502, "error_class": "network"}, "provider_down"),
        ({"status_code": 502, "error_class": "upstream_error"}, "provider_down"),
        ({"status_code": 400, "error_class": "upstream_error"}, "refused"),
        ({"status_code": 400, "error_class": "upstream_policy_refusal"}, "content"),
        ({"status_code": 403, "error_class": "kill_switch"}, "stopped"),
        ({"status_code": 403, "meta_data": {"error_detail": "Forbidden"}}, "refused"),
        ({"status_code": 401}, "refused"),
    ],
)
def test_cause_needs_recorded_evidence(
    db_session: Session, test_user: models.User, values: dict[str, Any], cause: str
) -> None:
    """A cause is stated only when the receipt records it."""
    failed(db_session, test_user, **values)
    group = rows(db_session, test_user, "model:")[0]["evidence"]["failures"][0]
    assert group["cause"] == cause
    assert "error_detail" not in str(group)


def test_mixed_refusals_do_not_share_a_cause(
    db_session: Session, test_user: models.User
) -> None:
    """One allowlist refusal does not explain the provider's own 403s."""
    failed(db_session, test_user, status_code=403)
    failed(
        db_session,
        test_user,
        status_code=403,
        meta_data={"error_detail": REFUSED_BY_LIST},
    )
    group = rows(db_session, test_user, "model:")[0]["evidence"]["failures"][0]
    assert (group["count"], group["cause"]) == (2, "refused")


def test_an_outage_that_ended_is_not_an_item(
    db_session: Session, test_user: models.User
) -> None:
    """Nothing is left to do about yesterday's outage; a refusal still waits."""
    old = timedelta(days=2)
    failed(db_session, test_user, ago=old, error_class="upstream_overloaded")
    assert rows(db_session, test_user, "model:") == []
    failed(db_session, test_user, ago=old, status_code=403)
    assert len(rows(db_session, test_user, "model:")) == 1


def test_large_groups_read_a_bounded_sample(
    db_session: Session, test_user: models.User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The count is complete; the callers come from the newest requests."""
    monkeypatch.setattr(usage_reads, "GROUP_SAMPLE", 2)
    old, new = (agent(db_session, test_user, name) for name in ("Old", "New"))
    for minutes, caller in ((5, new), (6, new), (7, old), (8, old)):
        failed(
            db_session,
            test_user,
            ago=timedelta(minutes=minutes),
            runtime_principal_type="managed_agent",
            runtime_principal_id=str(caller.id),
        )
    group = rows(db_session, test_user, "model:")[0]["evidence"]["failures"][0]
    assert (group["count"], group["sampled"]) == (4, 2)
    assert [(c["name"], c["count"]) for c in group["callers"]] == [("New", 2)]
    assert group["first_at"] < group["at"]


def test_failures_never_collect_every_id_of_a_group(
    db_session: Session, test_user: models.User
) -> None:
    """Each group is cut to its sample before its ids are put in an array."""
    failed(db_session, test_user)
    fail(db_session, flow(db_session, test_user), "timeout")
    seen: list[str] = []
    bind = db_session.get_bind()

    def record(conn: Any, cursor: Any, statement: str, *_: Any) -> None:
        if "array_agg" in statement:
            seen.append(statement)

    event.listen(bind, "before_cursor_execute", record)
    try:
        assert len(rows(db_session, test_user, "failure:")) == 1
        assert len(rows(db_session, test_user, "model:")) == 1
    finally:
        event.remove(bind, "before_cursor_execute", record)
    collected = [s for s in seen if re.search(r"array_agg\(\w+\.id\b", s)]
    assert collected
    for statement in collected:
        assert "row_number()" in statement and "FILTER (WHERE" in statement


# -- Flows and order -------------------------------------------------------


def test_flow_failure_names_the_newest_run(
    db_session: Session, test_user: models.User
) -> None:
    """The repair dialog opens on the newest failed run of the cause."""
    target = flow(db_session, test_user)
    fail(db_session, target, "budget_exceeded", ago=timedelta(hours=2))
    newest = fail(db_session, target, "budget_exceeded")
    fail(db_session, target, "timeout", ago=timedelta(minutes=1))
    row = rows(db_session, test_user, f"failure:{target.id}:limit_unknown")[0]
    once = rows(db_session, test_user, f"failure:{target.id}:timeout")[0]
    assert once["title"].endswith("failed once")
    assert row["evidence"]["execution_id"] == str(newest.id)
    assert row["evidence"]["can_edit_limits"] is True
    assert row["evidence"]["first_at"] < row["evidence"]["newest_at"]


def test_what_keeps_happening_comes_before_what_stopped(
    db_session: Session, test_user: models.User
) -> None:
    """An old failure with two runs led a new one with hundreds."""
    quiet = flow(db_session, test_user, "Quiet")
    fail(db_session, quiet, "timeout", ago=timedelta(days=6))
    fail(db_session, quiet, "timeout", ago=timedelta(days=5))
    growing = flow(db_session, test_user, "Growing")
    fail(db_session, growing, "timeout", ago=timedelta(days=6, hours=20))
    fail(db_session, growing, "timeout", ago=timedelta(0))
    found = rows(db_session, test_user, "failure:")
    assert [row["evidence"]["flow_id"] for row in found] == [
        str(growing.id),
        str(quiet.id),
    ]
    for row in found:
        assert row["latest_at"] == row["evidence"]["newest_at"]
        assert row["requested_at"] == row["evidence"]["first_at"]


def test_within_an_hour_the_most_frequent_leads() -> None:
    """The order holds while events arrive, and the cursor follows it."""
    at = datetime(2026, 3, 4, 10, 5, tzinfo=UTC)

    def entry(name: str, count: int, minutes: int) -> crud.InboxEntry:
        return crud.InboxEntry(
            id=name,
            kind="failures",
            priority=4,
            deadline=None,
            requested=at - timedelta(days=3),
            revision="",
            eligible=True,
            title=name,
            detail="",
            latest=at + timedelta(minutes=minutes),
            count=count,
        )

    entries = [entry("few", 2, 50), entry("many", 900, 0), entry("old", 5000, -90)]
    entries.sort(key=lambda item: item.key(crud.WAITING))
    assert [item.id for item in entries] == ["many", "few", "old"]
    for item in entries:
        key = item.key(crud.WAITING)
        assert crud.decode_cursor(crud.encode_cursor(key), crud.WAITING) == key


def test_order_limits_failures_setup(
    db_session: Session, test_user: models.User
) -> None:
    """Limits, then failures, then unfinished setup."""
    agent(db_session, test_user, "Waiting for setup")
    fail(db_session, flow(db_session, test_user), "timeout")
    used(db_session, test_user)
    found = [
        row["id"].partition(":")[0]
        for row in rows(db_session, test_user)
        if row["id"].partition(":")[0] in ("pricing", "failure", "agent")
    ]
    assert found == ["pricing", "failure", "agent"]
    setup = rows(db_session, test_user, "agent:")[0]
    assert setup["evidence"]["setup"] is True
