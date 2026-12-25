"""A model call refused by a spending limit is recorded where people look."""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from preloop.api.app import create_app
from preloop.api.endpoints.anthropic_gateway import (
    get_anthropic_gateway_auth_context,
)
from preloop.api.endpoints.openai_gateway import get_model_gateway_auth_context
from preloop.config import settings
from preloop.models import models
from preloop.models.crud import crud_ai_model, crud_api_usage, crud_audit_log
from preloop.models.crud.budget import crud_budget_policy
from preloop.models.db.session import get_db_session
from preloop.plugins.base import PluginManager
from preloop.services.model_gateway_auth import ModelGatewayAuthContext

MESSAGES = [{"role": "user", "content": "hello"}]


@pytest.mark.parametrize(
    ("path", "body"),
    [
        ("/openai/v1/chat/completions", {"messages": MESSAGES}),
        ("/openai/v1/chat/completions", {"messages": MESSAGES, "stream": True}),
        ("/openai/v1/responses", {"input": "hello"}),
        ("/openai/v1/responses", {"input": "hello", "stream": True}),
        ("/openai/v1/embeddings", {"input": "hello"}),
        ("/anthropic/v1/messages", {"messages": MESSAGES, "max_tokens": 5}),
        (
            "/anthropic/v1/messages",
            {"messages": MESSAGES, "max_tokens": 5, "stream": True},
        ),
    ],
)
def test_refused_call_leaves_an_audit_event(
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
    path: str,
    body: dict[str, object],
) -> None:
    """The owner can find the refusal, its limit and its caller."""
    monkeypatch.setenv("PRELOOP_SERVICE_ROLE", "gateway")
    monkeypatch.delenv("STRIPE_SECRET_KEY", raising=False)
    monkeypatch.setattr(settings, "disable_rbac", True)
    monkeypatch.setattr("preloop.plugins.get_plugin_manager", PluginManager)
    monkeypatch.setattr("preloop.plugins.base._plugin_manager", None)
    crud_ai_model.create_with_account(
        db_session,
        account_id=test_user.account_id,
        obj_in={
            "name": "Synthetic",
            "provider_name": "openai",
            "model_identifier": "synthetic-model",
            "api_key": "unused-synthetic-key",
            "meta_data": {
                "gateway": {"enabled": True, "model_alias": "limited"},
                "pricing": {"input_price_per_1k": 1, "output_price_per_1k": 1},
            },
        },
    )
    crud_budget_policy.create(
        db_session,
        obj_in={
            "account_id": test_user.account_id,
            "subject_type": "account",
            "subject_id": None,
            "period": models.BudgetPeriod.monthly,
            "hard_limit_usd": 0.0,
        },
    )
    app = create_app()
    app.dependency_overrides[get_db_session] = lambda: db_session
    auth = ModelGatewayAuthContext(token="synthetic", user=test_user)
    for dependency in (
        get_model_gateway_auth_context,
        get_anthropic_gateway_auth_context,
    ):
        app.dependency_overrides[dependency] = lambda: auth
    with TestClient(app) as client:
        response = client.post(
            path,
            json={"model": "limited", **body},
            headers={"anthropic-version": "2023-06-01"},
        )
    assert response.status_code == 429, response.text

    events = crud_audit_log.get_by_account(
        db_session, account_id=test_user.account_id, action="model_gateway_request"
    )
    assert [event.status for event in events] == ["budget_denied"]
    details = events[0].details
    assert "monthly hard limit of $0.00 reached" in details["error_detail"]
    assert details["requested_model"] == "limited"
    usage = crud_api_usage.get(db_session, id=details["api_usage_id"])
    assert usage.status_code == 429
    assert usage.endpoint == path
    # Nothing was sent, so nothing was spent.
    assert not usage.estimated_cost and not usage.total_tokens
