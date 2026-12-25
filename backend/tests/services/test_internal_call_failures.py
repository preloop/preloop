"""Whose failures Preloop's own calls are, and how a refusal is named."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import (
    crud_api_usage,
    crud_audit_log,
    crud_runtime_session,
)
from tests.api.test_console_preferences import _save

NOW = datetime.now(UTC)


@pytest.fixture
def world(db_session: Session, test_user: models.User) -> SimpleNamespace:
    """One agent with its session."""
    db = db_session
    source = f"claude-code-{uuid4().hex[:12]}"
    session = crud_runtime_session.upsert_by_source(
        db,
        account_id=test_user.account_id,
        session_source_type="claude_code",
        session_source_id=source,
        last_activity_at=NOW,
    )
    agent = models.ManagedAgent(
        account_id=test_user.account_id,
        owner_user_id=test_user.id,
        runtime_session_id=session.id,
        agent_kind="claude_code",
        session_source_type="claude_code",
        session_source_id=source,
        display_name="Example agent",
        enrolled_via="runtime_session_token",
        lifecycle_state="active",
        lifecycle_updated_at=NOW,
        last_seen_at=NOW,
    )
    db.add(agent)
    db.flush()
    return SimpleNamespace(
        db=db, user=test_user, agent=agent, session=session, source=source
    )


def _usage(
    world: SimpleNamespace, status: int = 200, purpose: str | None = None, **extra: Any
) -> models.ApiUsage:
    return crud_api_usage.log_gateway_request(
        world.db,
        endpoint="session-summary" if purpose else "/openai/v1/chat/completions",
        method="POST",
        status_code=status,
        duration=0.1,
        account_id=str(world.user.account_id),
        runtime_session_id=str(world.session.id),
        runtime_principal_type="claude_code",
        runtime_principal_id=world.source,
        model_alias="openai/example-small" if purpose else "openai/example-large",
        provider_name="openai",
        meta_data={"purpose": purpose} if purpose else None,
        **extra,
    )


def test_internal_failures_cost_the_agent_but_are_not_its_failures(
    world: SimpleNamespace, client: TestClient
) -> None:
    """Rows stored before the fix are told apart by their purpose."""
    db, account = world.db, str(world.user.account_id)
    _usage(world, estimated_cost=0.5, total_tokens=10)
    _usage(world, 500, estimated_cost=0.0)
    for _ in range(3):
        _usage(world, 403, "session_summary", estimated_cost=0.1, total_tokens=5)
    _usage(world, 429, "session_title")
    start, end = NOW - timedelta(days=1), datetime.now(UTC) + timedelta(days=1)

    total = crud_api_usage.get_gateway_usage_summary(
        db, account_id=account, start_date=start, end_date=end
    )
    assert total["error_count"] == 1
    assert total["request_count"] == 6

    db.expire_all()
    row = next(
        item
        for item in client.get("/api/v1/agents").json()["items"]
        if item["id"] == str(world.agent.id)
    )
    assert row["failed_requests"] == 1
    assert row["total_requests"] == 6
    assert row["estimated_cost"] == pytest.approx(0.8)


def test_an_internal_success_does_not_make_a_failing_model_healthy(
    world: SimpleNamespace, client: TestClient
) -> None:
    """Only the model's own requests say whether it works."""
    model = models.AIModel(
        account_id=world.user.account_id,
        name="Example large",
        provider_name="openai",
        model_identifier="example-large",
    )
    world.db.add(model)
    world.db.flush()

    def call(minutes: int, status: int, purpose: str | None = None) -> None:
        row = _usage(world, status, purpose, ai_model_id=str(model.id))
        row.timestamp = (NOW - timedelta(minutes=minutes)).replace(tzinfo=None)
        world.db.flush()

    def health() -> tuple[str, Any]:
        rows = client.get("/api/v1/ai-models/directory").json()["items"]
        row = next(item for item in rows if item["id"] == str(model.id))
        return row["health"], row["verified"]

    call(60, 200, "session_title")
    assert health() == ("Pending", None)
    call(50, 200)
    healthy, verified = health()
    assert healthy == "Healthy" and verified
    call(40, 500)
    call(30, 200, "session_summary")
    assert health() == ("Failing", verified)
    call(20, 200)
    assert health()[0] == "Healthy"


@pytest.mark.parametrize("purpose", ["session_optimization", "session_summary"])
def test_the_home_errors_leave_out_every_internal_call(
    world: SimpleNamespace, client: TestClient, purpose: str
) -> None:
    """An internal call can use the same endpoint as an agent's request."""
    _save(client, new_console=True)
    listed = []
    for kind in (None, purpose):
        usage = _usage(world, 500, kind)
        row = crud_audit_log.log_action(
            world.db,
            account_id=world.user.account_id,
            user_id=world.user.id,
            action="model_gateway_request",
            resource_type="model_gateway",
            resource_id="example",
            status="error",
            details={
                "api_usage_id": str(usage.id),
                "endpoint": "/openai/v1/chat/completions",
            },
        )
        listed.append(str(row.id))
    # An event without a readable usage row is still somebody's failure.
    for details in ({}, {"api_usage_id": "gone"}, {"api_usage_id": str(uuid4())}):
        row = crud_audit_log.log_action(
            world.db,
            account_id=world.user.account_id,
            user_id=world.user.id,
            action="model_gateway_request",
            resource_type="model_gateway",
            resource_id="example",
            status="error",
            details=details,
        )
        listed.append(str(row.id))
    body = client.get("/api/v1/console/briefing/activity?filter=errors").json()
    assert body["details"]["counts"]["total"] == 4
    shown = {uid for item in body["items"] for uid in item["ids"]}
    assert shown == {listed[0], *listed[2:]}


def test_both_refusals_have_their_own_name_in_the_audit_log(
    world: SimpleNamespace, client: TestClient
) -> None:
    """Old events carry ``budget_denied`` for a model that is not allowed."""

    def log(**details: Any) -> str:
        row = crud_audit_log.log_action(
            world.db,
            account_id=world.user.account_id,
            user_id=world.user.id,
            action="model_gateway_request",
            resource_type="model_gateway",
            resource_id=str(uuid4()),
            status="budget_denied",
            details=details,
        )
        return str(row.id)

    by_type = log(error_type="model_not_allowed")
    by_text = log(
        error_type="error",
        error_detail=(
            "Model 'example' is not in this agent's allowed models (other). "
            "Pick an allowed model"
        ),
    )
    budget = log(error_type="budget_limit_exceeded", error_detail="budget exceeded")

    def found(outcome: str) -> dict[str, str]:
        body = client.get(
            "/api/v1/audit-logs/grouped",
            params={"outcome": outcome, "event_type": "model_gateway_request"},
        ).json()
        return {g["primary_event"]["id"]: g["outcome"] for g in body["groups"]}

    assert found("budget_denied") == {budget: "budget_denied"}
    assert found("model_not_allowed") == {
        by_type: "model_not_allowed",
        by_text: "model_not_allowed",
    }
    overview = client.get("/api/v1/audit-logs/overview").json()
    outcomes = {g["outcome"] for g in overview["exceptions"]["groups"]}
    assert outcomes == {"budget_denied", "model_not_allowed"}
