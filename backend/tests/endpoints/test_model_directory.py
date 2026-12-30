"""Model directory projections, counts and continuations."""

from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event
from sqlalchemy.orm import Session

from preloop.models import crud, models
from tests.endpoints.test_ai_models_overview import _SelectCounter

PATH = "/api/v1/ai-models/directory"


def register(
    db: Session, user: models.User, name: str, **fields: Any
) -> models.AIModel:
    """Register a synthetic model without contacting a provider."""
    return crud.crud_ai_model.create_with_account(
        db,
        account_id=user.account_id,
        obj_in=dict(
            name=name,
            provider_name="custom",
            model_identifier=name,
            meta_data={"gateway": {"enabled": True, "model_alias": name}},
            **fields,
        ),
    )


def test_independent_connections_and_counts(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Independent keys share one provider row, never one credential."""
    register(db_session, test_user, "alpha", api_key="synthetic-key-one")
    register(db_session, test_user, "beta", api_key="synthetic-key-two")
    register(db_session, test_user, "gamma", api_endpoint="https://example.com/v1")
    with _SelectCounter() as small:
        response = client.get(PATH, params={"group": True})
    assert response.status_code == 200
    groups = response.json()["items"]
    assert sorted(group["models"] for group in groups) == [1, 2]
    pair = next(group for group in groups if group["models"] == 2)
    assert pair["configured"] == 2
    assert pair["health"] == "Pending"
    assert "synthetic-key" not in response.text
    assert "secret" not in response.text
    assert "example.com" not in response.text
    register(db_session, test_user, "delta")
    with _SelectCounter() as large:
        count = client.get(PATH, params={"count_only": True, "q": "alp"}).json()
    assert large.count <= small.count + 1
    assert count["total"] == 4 and count["matched"] == 1
    assert count["unpriced"] == 1 and "items" not in count


def test_directory_cursor_and_scope(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Key ties, insertions and invalid scopes must not expose extra rows."""
    for name in ("bravo", "charlie", "delta"):
        register(db_session, test_user, name)
    page = client.get(PATH, params={"limit": 2}).json()
    cursor = page["next_cursor"]
    assert [row["name"] for row in page["items"]] == ["bravo", "charlie"]
    register(db_session, test_user, "alpha")
    last = client.get(PATH, params={"cursor": cursor}).json()
    assert [row["name"] for row in last["items"]] == ["delta"]
    assert last["next_cursor"] is None
    assert (
        client.get(PATH, params={"cursor": cursor, "sort": "-name"}).status_code == 409
    )
    assert client.get(PATH, params={"cursor": str(uuid4())}).status_code == 409


def test_connection_and_replacement_are_model_scoped(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Reusing a sign-in never makes later replacements provider-wide."""
    first = register(
        db_session,
        test_user,
        "one",
        api_key="synthetic-key-one",
        api_endpoint="https://example.com/v1",
    )
    root = "/api/v1/ai-models"
    payload = {
        "name": "two",
        "provider_name": "custom",
        "model_identifier": "two",
        "meta_data": {"gateway": {"enabled": True, "model_alias": "two"}},
    }
    connection = f"{root}?connection_id={first.id}"
    created = client.post(connection, json=payload)
    assert created.status_code in {200, 201}, created.text
    second = created.json()
    assert second["api_endpoint"] == "https://example.com/v1"
    assert "synthetic-key" not in created.text
    assert second["credentials_secret_id"] == str(first.credentials_secret_id)
    assert client.post(connection, json=payload).status_code == 400
    assert (
        client.post(connection, json={**payload, "api_key": "different"}).status_code
        == 409
    )
    updated = client.put(
        f"{root}/{second['id']}?model_only=true", json={"api_key": "synthetic-key-two"}
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["credentials_secret_id"] != second["credentials_secret_id"]
    assert (
        client.get(f"{root}/{first.id}").json()["credentials_secret_id"]
        == second["credentials_secret_id"]
    )
    assert (
        client.get(PATH, params={"group": True}).json()["items"][0]["configured"] == 2
    )


def test_catalog_draft_does_not_create_or_validate(client: TestClient) -> None:
    """An unsupported endpoint stays unpriced without attempting a live check."""
    response = client.post(
        "/api/v1/ai-models/catalog-price",
        json={
            "provider": "custom",
            "identifier": "local-model",
            "endpoint": "https://example.com/v1",
        },
    )
    assert response.status_code == 200, response.text
    assert response.json()["source"] == "none"
    assert not response.json()["fetch_supported"]
    assert not client.get(PATH).json()["items"]


def test_unpriced_counts_and_scoped_activity(
    client: TestClient, db_session: Session, test_user: models.User, monkeypatch: Any
) -> None:
    """Zero is priced. Restricted viewers get no captured text or review count."""
    from tests.endpoints.test_ai_models_overview import _make_usage

    model = register(db_session, test_user, "usage")
    _make_usage(db_session, test_user, model=model, alias="usage", estimated_cost=0)
    _make_usage(db_session, test_user, model=model, alias="usage", estimated_cost=None)
    row = client.get(PATH).json()["items"][0]
    assert row["unpriced"] == 1 and row["cost"] is None
    home = f"/api/v1/ai-models/{model.id}"
    summary = client.get(home + "/summary?include_reviews=true").json()
    assert summary["unpriced_requests"] == 1 and summary["review_runs"] == 0
    assert summary["cost_per_review"] is None
    for path in ["runtime-sessions", "interactions"]:
        count = client.get(home + "/" + path + "?limit=0")
        assert count.status_code == 200, count.text
        assert count.json()["total"] == 0 and not count.json()["items"]
    monkeypatch.setattr(
        "preloop.services.member_scope.own_work_user_id", lambda *_: test_user.id
    )
    assert client.get(home + "/interactions").status_code == 403
    assert (
        client.get(home + "/summary?include_reviews=true").json()["review_runs"] is None
    )


def test_budget_pages_and_thresholds(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Repeated reads see one event for the same threshold and period."""
    from datetime import UTC, datetime, timedelta
    from preloop.models.crud.budget import (
        budget_crossing,
        get_period_start,
        record_spend_for_request,
    )
    from tests.api.console_inbox_support import page

    path = "/api/v1/budget"
    for period in ("daily", "monthly"):
        response = client.post(
            path + "/policies",
            json={
                "period": period,
                "subject_type": "account",
                "soft_limit_usd": 8,
                "hard_limit_usd": None,
            },
        )
        assert response.status_code == 200, response.text
    directory = path + "/directory"
    assert client.get(directory + "?limit=0").json() == {"matched": 2, "total": 2}
    first = client.get(directory + "?limit=1").json()
    last = client.get(directory + "?cursor=" + first["next_cursor"]).json()
    assert last["items"][0]["id"] != first["items"][0]["id"]
    now = datetime.now(UTC)
    for cost in (4, 4, 1):
        record_spend_for_request(
            db_session, test_user.account_id, None, None, None, cost, now
        )
    for _ in range(2):
        warnings = [r for r in page(db_session, test_user) if r["kind"] == "limits"]
        assert len(warnings) == 2
        for warning in warnings:
            key = warning["evidence"]["policy_id"]
            found = client.get(directory + "?policy_id=" + key).json()["items"]
            assert len(found) == 1 and found[0]["id"] == key
            assert found[0]["crossing"].startswith("soft:")
    rule = models.BudgetPolicy(hard_limit_usd=0, soft_limit_usd=None)
    start = get_period_start(now, models.BudgetPeriod.daily)
    assert budget_crossing(rule, 0, start) is not None
    assert budget_crossing(rule, 1, start) != budget_crossing(
        rule, 1, start + timedelta(days=1)
    )
    rule.hard_limit_usd = None
    assert budget_crossing(rule, 100, start) is None


def test_estimated_cost_per_bound_review(
    client: TestClient, db_session: Session, test_user: models.User, monkeypatch: Any
) -> None:
    """Multiple calls in a review share a denominator and gaps stay unknown."""
    from preloop.models.schemas.flow import FlowCreate
    from preloop.models.schemas.flow_execution import FlowExecutionCreate

    model = register(db_session, test_user, "reviewer")
    flow = crud.crud_flow.create(
        db_session,
        flow_in=FlowCreate(
            name="Review",
            agent_config={},
            ai_model_id=model.id,
            prompt_template="Review changes.",
        ),
        account_id=test_user.account_id,
        created_by_user_id=test_user.id,
    )

    def execution(number: int) -> models.FlowExecution:
        return crud.crud_flow_execution.create(
            db_session,
            obj_in=FlowExecutionCreate(
                flow_id=flow.id, ci_review_binding={"pr_number": number}
            ),
        )

    first, second = execution(1), execution(2)

    def record(run: models.FlowExecution | None, cost: float | None) -> None:
        crud.crud_api_usage.log_gateway_request(
            db_session,
            endpoint="/openai/v1/chat/completions",
            method="POST",
            duration=0.1,
            account_id=str(test_user.account_id),
            user_id=str(test_user.id),
            ai_model_id=str(model.id),
            model_alias="reviewer",
            total_tokens=10,
            prompt_tokens=5,
            completion_tokens=5,
            estimated_cost=cost,
            status_code=200,
            flow_id=str(flow.id) if run else None,
            flow_execution_id=str(run.id) if run else None,
        )

    record(first, 0.5)
    record(first, 0.25)
    record(second, 0.25)
    record(None, 4)
    url = f"/api/v1/ai-models/{model.id}/summary?include_reviews=true"
    summary = client.get(url).json()
    assert summary["review_runs"] == 2
    assert summary["cost_per_review"] == 0.5
    assert summary["cost_withheld"] is False
    from preloop.plugins import account_hooks

    with monkeypatch.context() as scoped:
        scoped.setattr(
            account_hooks,
            "_authorizer",
            lambda context, action, resource: account_hooks.Decision(
                "deny" if action == "view_cost" else "allow"
            ),
        )
        denied = client.get(url).json()
        assert denied["cost_withheld"] and denied["cost_per_review"] is None
        assert denied["review_runs"] == 2
    with monkeypatch.context() as scoped:
        scoped.setattr(
            account_hooks,
            "_authorizer",
            lambda context, action, resource: account_hooks.Decision(
                "deny" if getattr(resource, "id", None) == flow.id else "allow"
            ),
        )
        assert client.get(url).json()["review_runs"] == 0
    from preloop.models.crud.base import CRUDBase

    CRUDBase(models.Flow).update(
        db_session, db_obj=flow, obj_in={"builtin_agent": True}
    )
    assert client.get(url).json()["review_runs"] == 0
    CRUDBase(models.Flow).update(
        db_session, db_obj=flow, obj_in={"builtin_agent": False}
    )
    record(second, None)
    assert client.get(url).json()["cost_per_review"] is None


def test_hidden_model_is_absent_from_choices_counts_and_writes(
    client: TestClient, db_session: Session, test_user: models.User, monkeypatch: Any
) -> None:
    """The projection and saved connection both recheck model visibility."""
    hidden = register(db_session, test_user, "hidden", api_key="test-key")
    register(db_session, test_user, "visible")
    monkeypatch.setattr(
        "preloop.plugins.account_hooks.filter_viewable",
        lambda _db, _user, _kind, items: [m for m in items if m.id != hidden.id],
    )
    assert [r["name"] for r in client.get(PATH).json()["items"]] == ["visible"]
    assert client.get(PATH + "?count_only=true").json()["total"] == 1
    assert not client.get(PATH + "?reusable=true").json()["items"]
    response = client.post(
        f"/api/v1/ai-models?connection_id={hidden.id}",
        json={"name": "new", "model_identifier": "demo", "provider_name": "custom"},
    )
    assert response.status_code == 404


def test_default_review_only_lists_unpinned_flows(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Changing the default leaves pinned flow registrations alone."""
    from preloop.models.schemas.flow import FlowCreate

    crud.crud_user.update(db_session, db_obj=test_user, obj_in={"is_superuser": True})
    model = register(db_session, test_user, "candidate")
    for name, model_id in (("Pinned", model.id), ("Unpinned", None)):
        crud.crud_flow.create(
            db_session,
            flow_in=FlowCreate(
                name=name,
                agent_config={},
                ai_model_id=model_id,
                prompt_template="Check changes.",
            ),
            account_id=test_user.account_id,
            created_by_user_id=test_user.id,
        )
    path = f"/api/v1/ai-models/{model.id}/used-by"
    following = client.get(path + "?following_default=true").json()
    assert [row["name"] for row in following["flows"]] == ["Unpinned"]
    assert [row["name"] for row in client.get(path).json()["flows"]] == ["Pinned"]


def test_duplicate_budget_check_matches_alias_and_period(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """An account budget and an alias budget can coexist in the same period."""
    model = register(db_session, test_user, "only-this-model")
    path = "/api/v1/budget"
    scope = {"subject_type": "account", "period": "daily"}
    policy = {**scope, "hard_limit_usd": 0}
    assert client.post(path + "/policies", json=policy).status_code == 200
    specific = {**policy, "model_alias": model.name}
    created = client.post(path + "/policies", json=specific)
    assert created.status_code == 200, created.text
    assert client.post(path + "/policies", json=specific).status_code == 400
    query = {"subject_type": "ai_model", "subject_id": str(model.id), "period": "daily"}
    matched = client.get(path + "/directory", params=query).json()["items"]
    assert [row["id"] for row in matched] == [created.json()["id"]]
    other = {**query, "period": "weekly"}
    assert not client.get(path + "/directory", params=other).json()["items"]
    general = client.get(path + "/directory", params=scope).json()["items"]
    assert len(general) == 1 and not general[0]["model_alias"]


def test_names_do_not_wait_for_usage(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """The quick page is the full one with its measured values left empty."""
    for name in ("bravo", "alpha"):
        model = register(db_session, test_user, name)
        crud.crud_api_usage.log_gateway_request(
            db_session,
            endpoint="/openai/v1/responses",
            method="POST",
            status_code=200,
            duration=0.1,
            user_id=test_user.id,
            account_id=test_user.account_id,
            ai_model_id=model.id,
            model_alias=name,
            provider_name="custom",
            prompt_tokens=10,
            completion_tokens=5,
            total_tokens=15,
            estimated_cost=0.25,
        )
    db_session.commit()
    full = client.get(PATH).json()
    statements: list[str] = []

    def record(_c: Any, _cur: Any, statement: str, *_: Any) -> None:
        statements.append(statement)

    engine = db_session.get_bind()
    event.listen(engine, "before_cursor_execute", record)
    try:
        response = client.get(PATH, params={"include_usage": False})
    finally:
        event.remove(engine, "before_cursor_execute", record)
    assert response.status_code == 200, response.text
    quick = response.json()
    assert not [sql for sql in statements if "FROM api_usage" in sql]
    assert quick["usage_available"] is False
    assert full["items"][0]["tokens"] == 15 and full["items"][0]["cost"] == 0.25
    measured = {
        "health",
        "requests",
        "tokens",
        "cost",
        "known_cost",
        "last_request",
        "verified",
        "sessions",
    }
    for early, late in zip(quick["items"], full["items"], strict=True):
        assert not any(early[key] for key in measured)
        assert {k: v for k, v in early.items() if k not in measured} == {
            k: v for k, v in late.items() if k not in measured
        }
    # Whatever needs the measured values cannot be answered without them.
    for needs in (
        {"sort": "-tokens"},
        {"health": "Failing"},
        {"unpriced": True},
        {"count_only": True},
        {"group": True},
    ):
        refused = client.get(PATH, params={"include_usage": False, **needs})
        assert refused.status_code == 422, needs


def test_quick_directory_keeps_the_cost_permission(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Leaving usage out never opens a directory or an order that was refused."""
    register(db_session, test_user, "alpha")
    monkeypatch.setattr(
        "preloop.services.model_directory.can_view_directory_cost", lambda *_: False
    )
    page = client.get(PATH, params={"include_usage": False}).json()
    assert page["cost_withheld"] is True
    assert page["items"][0]["cost"] is None and page["items"][0]["cost_withheld"]
    refused = client.get(PATH, params={"include_usage": False, "sort": "-cost"})
    assert refused.status_code in {403, 422}


def test_failing_means_the_models_own_traffic_fails_now(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """An old failure, or one of Preloop's own calls, does not make it Failing."""
    from datetime import UTC, datetime, timedelta

    from tests.endpoints.test_ai_models_overview import _make_usage

    now = datetime.now(UTC).replace(tzinfo=None)

    def request(name: str, status: int, hours: int, purpose: str | None = None) -> None:
        row = _make_usage(
            db_session, test_user, model=registered[name], alias=name, estimated_cost=0
        )
        row.status_code = status
        row.timestamp = now - timedelta(hours=hours)
        if purpose:
            row.meta_data = {**(row.meta_data or {}), "purpose": purpose}

    registered = {
        name: register(db_session, test_user, name)
        for name in ("recovered", "down", "refused", "never")
    }
    request("recovered", 500, 5)
    request("recovered", 200, 4)
    request("down", 200, 5)
    request("down", 500, 4)
    request("refused", 200, 5)
    request("refused", 402, 4, "session_summary")
    request("never", 500, 4)
    db_session.flush()

    rows = {row["name"]: row for row in client.get(PATH).json()["items"]}
    assert {name: row["health"] for name, row in rows.items()} == {
        "recovered": "Healthy",
        "down": "Failing",
        "refused": "Healthy",
        "never": "Failing",
    }
    # What failed in the window stays a figure of its own.
    assert rows["recovered"]["failures"] == 1
    assert rows["refused"]["failures"] == 0 and rows["refused"]["requests"] == 2


def test_a_failure_somebody_answered_is_no_open_work(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Rows, counts and filters read one status, and a new failure reopens it."""
    from datetime import UTC, datetime, timedelta

    from preloop.models.crud.attention_dismissal import crud_attention_dismissal
    from tests.endpoints.test_ai_models_overview import _make_usage

    now = datetime.now(UTC).replace(tzinfo=None)

    def fail(name: str, hours: int) -> None:
        row = _make_usage(
            db_session, test_user, model=registered[name], alias=name, estimated_cost=0
        )
        row.status_code = 500
        row.timestamp = now - timedelta(hours=hours)
        db_session.flush()

    def answer(name: str, fingerprint: str) -> None:
        crud_attention_dismissal.upsert(
            db_session,
            account_id=test_user.account_id,
            item_id=f"model:{name}",
            fingerprint=fingerprint,
            reason="fixed",
            dismissed_by_user_id=test_user.id,
        )

    registered = {
        name: register(db_session, test_user, name)
        for name in ("open", "answered", "expected", "again")
    }
    for name in registered:
        fail(name, 5)
    answer("answered", f"last:{(now - timedelta(hours=5)).isoformat()}+00:00")
    answer("expected", "*")
    answer("again", f"last:{(now - timedelta(hours=5)).isoformat()}")
    fail("again", 1)

    health = {row["name"]: row["health"] for row in client.get(PATH).json()["items"]}
    assert health == {
        "open": "Failing",
        "answered": "Acknowledged",
        "expected": "Acknowledged",
        "again": "Failing",
    }
    count = client.get(PATH, params={"count_only": True}).json()
    assert count["health"] == {"Failing": 2, "Acknowledged": 2}
    for state, names in (
        ("Failing", {"open", "again"}),
        ("Acknowledged", {"answered", "expected"}),
    ):
        rows = client.get(PATH, params={"health": state}).json()["items"]
        assert {row["name"] for row in rows} == names
    [group] = client.get(PATH, params={"group": True}).json()["items"]
    assert group["health"] == "Failing" and group["failures"] == 2
