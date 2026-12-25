"""Session summaries under a model list, and whose failures internal calls are."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import (
    crud_ai_model,
    crud_api_usage,
    crud_audit_log,
    crud_runtime_session,
)
from preloop.services.model_gateway_auth import ModelGatewayAuthContext
from preloop.services.openai_gateway import OpenAIGatewayService
from preloop.services.subject_governance import SUBJECT_TYPE_MANAGED_AGENTS

NOW = datetime.now(UTC)


def _set_lists(db: Session, account_id: Any, **scopes: dict[str, list[str]]) -> None:
    account = db.get(models.Account, account_id)
    account.meta_data = {
        **(account.meta_data or {}),
        "subject_governance": {
            kind: {sid: {"allowed_models": allowed} for sid, allowed in by_id.items()}
            for kind, by_id in scopes.items()
        },
    }
    db.flush()


@pytest.fixture
def world(db_session: Session, test_user: models.User) -> SimpleNamespace:
    """One agent with its key and session, and a workspace default model."""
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
    model = crud_ai_model.create_with_account(
        db,
        obj_in={
            "name": "Example small",
            "provider_name": "openai",
            "model_identifier": "example-small",
            "api_key": "example-key",
            "is_default": True,
            "meta_data": {
                "gateway": {"enabled": True, "model_alias": "openai/example-small"}
            },
        },
        account_id=test_user.account_id,
    )
    db.add(agent)
    db.flush()
    key = SimpleNamespace(
        id=uuid4(),
        account_id=test_user.account_id,
        user_id=test_user.id,
        name="Example key",
        context_data={"managed_agent_id": str(agent.id)},
    )
    backend = MagicMock()
    backend.completion.return_value = SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content="Checked the form"))]
    )
    service = OpenAIGatewayService(
        db,
        ModelGatewayAuthContext(token="example", user=test_user, api_key=key),
        upstream_backend=backend,
    )
    return SimpleNamespace(
        db=db,
        user=test_user,
        agent=agent,
        session=session,
        key=key,
        backend=backend,
        service=service,
        source=source,
        model=model,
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


def _refresh(world: SimpleNamespace) -> None:
    world.service._maybe_refresh_runtime_session_summary(
        runtime_session=world.session,
        usage=_usage(world),
        request_payload={"messages": [{"role": "user", "content": "hello"}]},
        response_payload={},
        observed_at=NOW,
    )


def _summary_rows(world: SimpleNamespace) -> int:
    rows = world.db.scalars(
        select(models.ApiUsage).where(models.ApiUsage.endpoint == "session-summary")
    )
    return len(list(rows))


def test_a_list_without_the_model_sends_and_records_nothing(
    world: SimpleNamespace,
) -> None:
    _set_lists(
        world.db,
        world.user.account_id,
        managed_agents={str(world.agent.id): ["openai/example-large"]},
    )

    for _ in range(10):  # The attempts at the first and the tenth call.
        _refresh(world)

    world.backend.completion.assert_not_called()
    assert _summary_rows(world) == 0
    world.db.refresh(world.session)
    assert world.session.summary is None
    assert (
        world.session.summary_failure_reason == "model_not_allowed:openai/example-small"
    )
    assert not world.db.scalars(
        select(models.AuditLog).where(
            models.AuditLog.account_id == str(world.user.account_id),
            models.AuditLog.action == "model_gateway_request",
        )
    ).all()


def test_another_list_is_not_blamed_on_the_agent(world: SimpleNamespace) -> None:
    """The stored reason names the key; who may read that is decided later."""
    _set_lists(
        world.db,
        world.user.account_id,
        managed_agents={str(world.agent.id): ["openai/example-small"]},
        api_keys={str(world.key.id): ["openai/example-large"]},
    )
    _refresh(world)
    world.backend.completion.assert_not_called()
    world.db.refresh(world.session)
    assert (
        world.session.summary_failure_reason
        == "model_not_allowed_by_key:openai/example-small"
    )


@pytest.mark.parametrize("allowed", [[], ["openai/example-small"]])
def test_a_permitted_model_still_writes_the_summary(
    world: SimpleNamespace, allowed: list[str]
) -> None:
    _set_lists(
        world.db,
        world.user.account_id,
        **{SUBJECT_TYPE_MANAGED_AGENTS: {str(world.agent.id): allowed}},
    )
    _refresh(world)
    world.backend.completion.assert_called_once()
    world.db.refresh(world.session)
    assert world.session.summary == "Checked the form"
    assert world.session.summary_failure_reason is None


def test_a_list_changed_during_the_attempt_records_nothing(
    world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The budget check reads the lists again and may find a new one."""
    answers = iter([None, "model_not_allowed:openai/example-small"])
    monkeypatch.setattr(
        OpenAIGatewayService, "_summary_model_refusal", lambda *_: next(answers)
    )
    monkeypatch.setattr(
        OpenAIGatewayService,
        "_check_budget",
        lambda *_, **__: SimpleNamespace(
            hard_limit_exceeded=True, enforcement_reason="subject_model_not_allowed"
        ),
    )
    _refresh(world)
    world.backend.completion.assert_not_called()
    assert _summary_rows(world) == 0
    world.db.refresh(world.session)
    assert world.session.summary_failure_reason.startswith("model_not_allowed:")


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
