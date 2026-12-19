"""Tests for the batched AI models overview endpoint.

The Models page used to ask the API for a usage summary and a session list
per model. With enough models that burst emptied the connection pool, which
is what took the API down on 2026-09-03. These tests hold the replacement to
its promise: the same numbers, in a fixed number of queries.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import List
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from preloop.models.models.ai_model import AIModel
from preloop.models.models.api_usage import ApiUsage
from preloop.models.models.model_price_override import ModelPriceOverride
from preloop.models.models.runtime_session import RuntimeSession
from preloop.models.models.user import User

WINDOW_START = datetime.now(UTC) - timedelta(days=7)


class _SelectCounter:
    """Count SELECT statements issued while it is attached."""

    def __init__(self) -> None:
        self.count = 0

    def __enter__(self) -> "_SelectCounter":
        event.listen(Engine, "before_cursor_execute", self._on_execute)
        return self

    def __exit__(self, *exc_info: object) -> None:
        event.remove(Engine, "before_cursor_execute", self._on_execute)

    def _on_execute(
        self,
        conn: object,
        cursor: object,
        statement: str,
        parameters: object,
        context: object,
        executemany: bool,
    ) -> None:
        if statement.lstrip().upper().startswith("SELECT"):
            self.count += 1


def _make_model(db_session: Session, user: User, name: str) -> AIModel:
    """Create one account-owned model configuration."""
    model = AIModel(
        name=name,
        provider_name="openai",
        model_identifier="gpt-4o",
        account_id=user.account_id,
        meta_data={"gateway": {"model_alias": name}},
    )
    db_session.add(model)
    db_session.flush()
    return model


def _make_session(
    db_session: Session, user: User, *, reference: str, ended: bool
) -> RuntimeSession:
    """Create one runtime session, open or already ended."""
    now = datetime.now(UTC)
    runtime_session = RuntimeSession(
        id=uuid4(),
        account_id=user.account_id,
        session_source_type="openclaw",
        session_source_id=reference,
        session_reference=reference,
        runtime_principal_type="openclaw",
        runtime_principal_id=reference,
        started_at=now - timedelta(hours=1),
        last_activity_at=now,
        ended_at=now if ended else None,
    )
    db_session.add(runtime_session)
    db_session.flush()
    return runtime_session


def _make_usage(
    db_session: Session,
    user: User,
    *,
    model: AIModel,
    alias: str,
    status_code: int = 200,
    minutes_ago: int = 10,
    runtime_session: RuntimeSession | None = None,
    total_tokens: int = 30,
    estimated_cost: float = 0.5,
) -> ApiUsage:
    """Record one gateway request against a model."""
    usage = ApiUsage(
        id=uuid4(),
        user_id=user.id,
        account_id=user.account_id,
        endpoint="/api/v1/gateway/chat/completions",
        method="POST",
        status_code=status_code,
        duration=0.2,
        action_type="model_gateway",
        ai_model_id=model.id,
        model_alias=alias,
        provider_name="openai",
        prompt_tokens=total_tokens // 3,
        completion_tokens=total_tokens - total_tokens // 3,
        total_tokens=total_tokens,
        estimated_cost=estimated_cost,
        runtime_session_id=runtime_session.id if runtime_session else None,
        timestamp=datetime.now(UTC) - timedelta(minutes=minutes_ago),
    )
    db_session.add(usage)
    db_session.flush()
    return usage


def _overview(client, models_expected: int, **params: object) -> List[dict]:
    """Call the endpoint and return its rows, newest window."""
    response = client.get(
        "/api/v1/ai-models/overview",
        params={"start_date": WINDOW_START.isoformat(), **params},
    )
    assert response.status_code == 200, response.text
    payload = response.json()
    assert len(payload["models"]) == models_expected
    return payload["models"]


def test_overview_reports_usage_sessions_and_pricing(
    client, db_session: Session, test_user: User
) -> None:
    """One call answers what the page used to ask per model."""
    busy = _make_model(db_session, test_user, "busy-model")
    quiet = _make_model(db_session, test_user, "quiet-model")

    open_session = _make_session(
        db_session, test_user, reference="open-session", ended=False
    )
    closed_session = _make_session(
        db_session, test_user, reference="closed-session", ended=True
    )

    _make_usage(
        db_session,
        test_user,
        model=busy,
        alias="busy-model",
        runtime_session=open_session,
        minutes_ago=30,
    )
    _make_usage(
        db_session,
        test_user,
        model=busy,
        alias="busy-model-renamed",
        runtime_session=open_session,
        minutes_ago=5,
    )
    _make_usage(
        db_session,
        test_user,
        model=busy,
        alias="busy-model",
        status_code=500,
        runtime_session=closed_session,
        minutes_ago=20,
    )
    db_session.commit()

    rows = {row["ai_model_id"]: row for row in _overview(client, 2)}

    busy_row = rows[str(busy.id)]
    assert busy_row["total_requests"] == 3
    assert busy_row["failed_requests"] == 1
    assert busy_row["successful_requests"] == 2
    # Aliases of the same model are summed into the one row the page shows.
    assert busy_row["token_usage"]["total_tokens"] == 90
    assert busy_row["estimated_cost"] == pytest.approx(1.5)
    # Only the session that is still open counts as active.
    assert busy_row["active_session_count"] == 1
    assert busy_row["last_request_at"] is not None
    assert busy_row["pricing_source"] in {"catalog", "model_config", "none"}
    assert busy_row["model_alias"] == "busy-model"

    quiet_row = rows[str(quiet.id)]
    assert quiet_row["total_requests"] == 0
    assert quiet_row["active_session_count"] == 0
    assert quiet_row["last_request_at"] is None


def test_model_list_can_skip_executor_eligibility(
    client, db_session: Session, test_user: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    from preloop.services import model_executor_eligibility

    model = _make_model(db_session, test_user, "catalogue-model")
    db_session.commit()

    def unexpected_eligibility(*args: object, **kwargs: object) -> None:
        pytest.fail("The catalogue request must skip executor eligibility")

    monkeypatch.setattr(
        model_executor_eligibility,
        "model_executor_eligibilities",
        unexpected_eligibility,
    )
    response = client.get("/api/v1/ai-models?include_executor_eligibility=false")
    assert response.status_code == 200, response.text
    assert any(row["id"] == str(model.id) for row in response.json())


def test_overview_reports_an_active_price_override(
    client, db_session: Session, test_user: User
) -> None:
    """A model priced by an override says so, without a per-model call."""
    model = _make_model(db_session, test_user, "priced-model")
    db_session.add(
        ModelPriceOverride(
            id=uuid4(),
            account_id=test_user.account_id,
            ai_model_id=model.id,
            model_alias="priced-model",
            provider_name="openai",
            input_price_per_1k=0.002,
            output_price_per_1k=0.004,
            currency="USD",
            is_active=True,
        )
    )
    db_session.commit()

    rows = _overview(client, 1)

    assert rows[0]["pricing_source"] == "override"


def test_overview_query_count_does_not_grow_with_model_count(
    client, db_session: Session, test_user: User
) -> None:
    """The point of the endpoint: N models must not mean N queries."""
    for index in range(2):
        _make_model(db_session, test_user, f"small-fleet-{index}")
    db_session.commit()

    with _SelectCounter() as small:
        _overview(client, 2)

    for index in range(8):
        _make_model(db_session, test_user, f"large-fleet-{index}")
    db_session.commit()

    with _SelectCounter() as large:
        _overview(client, 10)

    assert large.count == small.count
    # Ceiling as well as invariance: the page is worth a handful of queries
    # (models, usage aggregate, active sessions, price overrides), not a
    # handful per model.
    assert small.count <= 8


def test_usage_overview_matches_recorded_usage_and_skips_inventory_metadata(
    client: TestClient,
    db_session: Session,
    test_user: User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from preloop.api.endpoints import ai_models

    busy = _make_model(db_session, test_user, "busy-model")
    quiet = _make_model(db_session, test_user, "quiet-model")
    busy_id = str(busy.id)
    quiet_id = str(quiet.id)
    _make_usage(
        db_session, test_user, model=busy, alias="old-alias", estimated_cost=1.5
    )
    _make_usage(
        db_session,
        test_user,
        model=busy,
        alias="new-alias",
        estimated_cost=0,
        status_code=429,
    )
    overhead = _make_usage(
        db_session, test_user, model=busy, alias="new-alias", estimated_cost=20
    )
    overhead.meta_data = {"purpose": "governance_test"}
    _make_usage(
        db_session,
        test_user,
        model=busy,
        alias="old-alias",
        minutes_ago=8 * 24 * 60,
        estimated_cost=50,
    )
    db_session.commit()

    fields = (
        "ai_model_id",
        "total_requests",
        "token_usage",
        "estimated_cost",
        "cost_withheld",
    )
    full_rows = _overview(client, 2)

    def unexpected_query(*args: object, **kwargs: object) -> None:
        pytest.fail("Usage overview must not fetch session or pricing metadata")

    monkeypatch.setattr(
        ai_models.crud_runtime_session,
        "count_active_sessions_by_model",
        unexpected_query,
    )
    monkeypatch.setattr(ai_models, "get_effective_pricing_bulk", unexpected_query)

    response = client.get(
        "/api/v1/ai-models/overview/usage",
        params={"start_date": WINDOW_START.isoformat()},
    )
    assert response.status_code == 200, response.text
    rows = {row["ai_model_id"]: row for row in response.json()["models"]}
    assert rows == {
        row["ai_model_id"]: {field: row[field] for field in fields} for row in full_rows
    }
    assert rows[busy_id]["total_requests"] == 2
    assert rows[busy_id]["token_usage"]["total_tokens"] == 60
    assert rows[busy_id]["estimated_cost"] == 1.5
    assert rows[quiet_id]["total_requests"] == 0


def test_overview_excludes_other_accounts(
    client, db_session: Session, test_user: User
) -> None:
    """Another account's models never appear on this account's page."""
    from preloop.models.crud import crud_account

    _make_model(db_session, test_user, "own-model")
    other_account = crud_account.create(
        db_session,
        obj_in={"organization_name": "Other Organization", "is_active": True},
    )
    db_session.add(
        AIModel(
            name="other-account-model",
            provider_name="openai",
            model_identifier="gpt-4o",
            account_id=other_account.id,
        )
    )
    db_session.commit()

    rows = _overview(client, 1)

    assert rows[0]["model_name"] == "own-model"


def test_overview_reports_the_newest_failure_and_its_alias(
    client, db_session: Session, test_user: User
) -> None:
    """The console fingerprints a dismissal with the newest failure.

    Without this the Models page cannot tell a failure an operator has
    already acknowledged from one that arrived afterwards, so it flags both
    for the whole window.
    """
    model = _make_model(db_session, test_user, "failing-model")
    _make_usage(db_session, test_user, model=model, alias="failing-model")
    _make_usage(
        db_session,
        test_user,
        model=model,
        alias="failing-model",
        status_code=500,
        minutes_ago=90,
    )
    newest_failure = _make_usage(
        db_session,
        test_user,
        model=model,
        alias="failing-model-renamed",
        status_code=502,
        minutes_ago=15,
    )
    db_session.commit()

    row = _overview(client, 1)[0]

    assert row["failed_requests"] == 2
    assert row["last_failure_at"] is not None
    assert row["last_failure_at"].startswith(
        newest_failure.timestamp.replace(tzinfo=None).isoformat()[:19]
    )
    # The alias the failing call carried, not the alias configured today:
    # that is how the console groups gateway failures.
    assert row["last_failure_alias"] == "failing-model-renamed"
    # Nothing was asked for, so nothing is counted since.
    assert row["failed_requests_since"] is None
    aliases = {group["alias"]: group for group in row["alias_failures"]}
    assert set(aliases) == {"failing-model", "failing-model-renamed"}
    assert aliases["failing-model"]["failed_requests"] == 1
    assert aliases["failing-model-renamed"]["failed_requests"] == 1
    assert aliases["failing-model-renamed"]["failed_requests_since"] is None


def test_overview_counts_failures_after_the_moment_a_model_was_marked_fixed(
    client, db_session: Session, test_user: User
) -> None:
    """``failed_since`` splits the window's failures at one moment."""
    model = _make_model(db_session, test_user, "recovered-model")
    quiet = _make_model(db_session, test_user, "quiet-model")
    for minutes_ago in (240, 200):
        _make_usage(
            db_session,
            test_user,
            model=model,
            alias="recovered-model",
            status_code=500,
            minutes_ago=minutes_ago,
        )
    for minutes_ago in (30, 10):
        _make_usage(
            db_session,
            test_user,
            model=model,
            alias="recovered-model",
            status_code=503,
            minutes_ago=minutes_ago,
        )
    db_session.commit()

    marked_fixed_at = datetime.now(UTC) - timedelta(minutes=120)
    rows = {
        row["ai_model_id"]: row
        for row in _overview(
            client,
            2,
            failed_since=[f"{model.id}:{marked_fixed_at.isoformat()}"],
        )
    }

    row = rows[str(model.id)]
    assert row["failed_requests"] == 4
    assert row["failed_requests_since"] == 2
    # A model nobody asked about keeps the null, not a zero that would read
    # as "nothing has failed since".
    assert rows[str(quiet.id)]["failed_requests_since"] is None


def test_failure_counts_only_include_requested_account_failures_in_window(
    client, db_session: Session, test_user: User
) -> None:
    """Count qualifying failures across aliases and omit invisible models."""
    from preloop.models.crud import crud_account

    model = _make_model(db_session, test_user, "failing-model")
    quiet = _make_model(db_session, test_user, "quiet-model")
    other_account = crud_account.create(
        db_session,
        obj_in={"organization_name": "Other Organization", "is_active": True},
    )
    other_model = AIModel(
        name="other-model",
        provider_name="openai",
        model_identifier="gpt-4o",
        account_id=other_account.id,
    )
    db_session.add(other_model)
    now = datetime.now(UTC)
    start = now - timedelta(hours=4)
    marker = now - timedelta(hours=3)
    end = now - timedelta(hours=1)
    for timestamp, status, alias in (
        (marker, 500, "boundary"),
        (marker + timedelta(minutes=1), 400, "first"),
        (marker + timedelta(minutes=2), 503, "second"),
        (marker + timedelta(minutes=3), 200, "success"),
        (end, 500, "after"),
    ):
        usage = _make_usage(
            db_session, test_user, model=model, alias=alias, status_code=status
        )
        usage.timestamp = timestamp
    before_window = _make_usage(
        db_session, test_user, model=quiet, alias="quiet-model", status_code=500
    )
    before_window.timestamp = start - timedelta(minutes=1)
    other_usage = _make_usage(
        db_session, test_user, model=model, alias="first", status_code=500
    )
    other_usage.timestamp = marker + timedelta(minutes=1)
    other_usage.account_id = other_account.id
    db_session.commit()

    response = client.get(
        "/api/v1/ai-models/overview/failure-counts",
        params={
            "start_date": start.isoformat(),
            "end_date": end.isoformat(),
            "failed_since": [
                f"{model.id}:{marker.isoformat()}",
                f"{quiet.id}:{(start - timedelta(hours=1)).isoformat()}",
                f"{other_model.id}:{marker.isoformat()}",
            ],
        },
    )

    assert response.status_code == 200, response.text
    assert response.json() == {str(model.id): 2, str(quiet.id): 0}


def test_overview_rejects_a_malformed_failed_since_pair(
    client, db_session: Session, test_user: User
) -> None:
    """A pair that is not '<model id>:<timestamp>' is a bad request."""
    _make_model(db_session, test_user, "any-model")
    db_session.commit()

    response = client.get(
        "/api/v1/ai-models/overview",
        params={
            "start_date": WINDOW_START.isoformat(),
            "failed_since": ["not-a-pair"],
        },
    )

    assert response.status_code == 422, response.text


def test_overview_rejects_too_many_failed_since_pairs(
    client, db_session: Session, test_user: User
) -> None:
    """The OR list on the aggregate cannot grow without bound."""
    from preloop.api.endpoints.ai_models import MAX_FAILED_SINCE_PAIRS

    _make_model(db_session, test_user, "any-model")
    db_session.commit()
    pairs = [
        f"{uuid4()}:{WINDOW_START.isoformat()}"
        for _ in range(MAX_FAILED_SINCE_PAIRS + 1)
    ]

    response = client.get(
        "/api/v1/ai-models/overview",
        params={
            "start_date": WINDOW_START.isoformat(),
            "failed_since": pairs,
        },
    )

    assert response.status_code == 422, response.text


def test_overview_ignores_failed_since_pairs_for_other_accounts(
    client, db_session: Session, test_user: User
) -> None:
    """A pair for a model this account does not own is dropped, not rejected."""
    from preloop.models.crud import crud_account

    _make_model(db_session, test_user, "own-model")
    other_account = crud_account.create(
        db_session,
        obj_in={"organization_name": "Other Organization", "is_active": True},
    )
    other_model = AIModel(
        name="other-account-model",
        provider_name="openai",
        model_identifier="gpt-4o",
        account_id=other_account.id,
    )
    db_session.add(other_model)
    db_session.commit()

    rows = _overview(
        client,
        1,
        failed_since=[f"{other_model.id}:{WINDOW_START.isoformat()}"],
    )

    assert all(row["failed_requests_since"] is None for row in rows)


def test_overview_returns_the_prior_window_spend_in_the_same_call(
    client, db_session: Session, test_user: User
) -> None:
    """#1694: the Models page asks once per range, prior window included."""
    model = _make_model(db_session, test_user, "spend-model")
    # Inside the 7 day window.
    _make_usage(
        db_session, test_user, model=model, alias="spend-model", estimated_cost=1.0
    )
    # Inside the 7 days before it.
    _make_usage(
        db_session,
        test_user,
        model=model,
        alias="spend-model",
        minutes_ago=60 * 24 * 10,
        estimated_cost=2.5,
    )
    # Older than both windows.
    _make_usage(
        db_session,
        test_user,
        model=model,
        alias="spend-model",
        minutes_ago=60 * 24 * 20,
        estimated_cost=100.0,
    )
    db_session.commit()

    response = client.get(
        "/api/v1/ai-models/overview",
        params={"start_date": WINDOW_START.isoformat(), "include_prior_period": True},
    )
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["models"][0]["estimated_cost"] == pytest.approx(1.0)
    assert payload["prior_period_estimated_cost"] == pytest.approx(2.5)

    plain = client.get(
        "/api/v1/ai-models/overview",
        params={"start_date": WINDOW_START.isoformat()},
    ).json()
    assert plain["prior_period_estimated_cost"] is None
