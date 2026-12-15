"""Approval, admission and runtime boundaries for hosted private reviews."""

from typing import Any
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from preloop.agents.codex import CodexAgent
from preloop.models import models
from preloop.models.crud import (
    crud_ai_model,
    crud_api_key,
    crud_flow,
    crud_flow_execution,
)
from preloop.models.models.flow_execution import (
    MATRIX_OVERRIDES_KEY,
    ROUTING_RECORD_KEY,
)
from preloop.models.schemas.flow import FlowUpdate
from preloop.models.schemas.flow_execution import FlowExecutionCreate
from preloop.services.flow_orchestrator import FlowExecutionOrchestrator
from preloop.services.flow_review_privacy import (
    approve_review_route,
    check_review_route,
    execution_zdr_route,
    validate_gateway_context,
)
from preloop.services.flow_runtime_token import create_flow_runtime_token
from preloop.services.model_routing import ModelRoutingError, prepare_execution_routing
from preloop.services.model_runtime_resolver import default_model_gateway_url
from sqlalchemy.orm import Session


@pytest.fixture
def model(db_session: Session, test_user: models.User) -> models.AIModel:
    return crud_ai_model.create_with_account(
        db_session,
        account_id=str(test_user.account_id),
        obj_in={
            "name": f"Review {uuid4()}",
            "model_identifier": "vendor/model",
            "provider_name": "openrouter",
            "api_endpoint": "https://openrouter.ai/api/v1",
            "api_key": "synthetic",
            "meta_data": {"gateway": {"enabled": True}},
            "model_parameters": {
                "provider": {
                    "only": ["example"],
                    "zdr": True,
                    "data_collection": "deny",
                    "allow_fallbacks": False,
                }
            },
        },
    )


@pytest.fixture
def review(
    model: models.AIModel, client: TestClient, db_session: Session
) -> models.Flow:
    response = client.post(
        "/api/v1/flows",
        json={
            "name": f"Review {uuid4()}",
            "agent_type": "codex",
            "prompt_template": "Review the pull request",
            "agent_config": {
                "native_result": True,
                "require_zdr": True,
                "zdr_route": "forged",
            },
            "result_schema": {"type": "object"},
            "runner_pool": "server",
            "ai_model_id": str(model.id),
        },
    )
    assert response.status_code == 200, response.text
    flow = crud_flow.get(db_session, id=response.json()["id"])
    assert flow and len(flow.agent_config["zdr_route"]) == 64
    return flow


def test_runtime_snapshot(
    db_session: Session, review: models.Flow, model: models.AIModel
) -> None:
    route = review.agent_config["zdr_route"]
    details = prepare_execution_routing(
        db_session, review, {ROUTING_RECORD_KEY: {"zdr_route": "forged"}}
    )
    assert execution_zdr_route(details) == route
    assert check_review_route(review, details, model) == route
    execution = crud_flow_execution.create(
        db_session,
        obj_in=FlowExecutionCreate(
            flow_id=review.id, status="RUNNING", trigger_event_details=details
        ),
    )
    token, key_id = create_flow_runtime_token(
        db_session, flow=review, execution_id=execution.id, ai_model_id=model.id
    )
    assert token and key_id
    key = crud_api_key.get(db_session, id=key_id)
    assert key and key.context_data["zdr_route"] == route
    assert key.context_data["ai_model_id"] == str(model.id)
    for kind in ("retry", "continuation"):
        retry = prepare_execution_routing(
            db_session, review, {}, source_execution=execution, pin_kind=kind
        )
        assert check_review_route(review, retry, model) == route
    review.agent_config = {"native_result": True}
    with pytest.raises(ValueError, match="privacy"):
        check_review_route(review, details, model)
    with pytest.raises(ModelRoutingError, match="privacy"):
        prepare_execution_routing(
            db_session, review, {}, source_execution=execution, pin_kind="retry"
        )


def test_reapproval_after_rotation(
    db_session: Session, review: models.Flow, model: models.AIModel
) -> None:
    details = prepare_execution_routing(db_session, review, {})
    assert model.credentials_secret
    model.credentials_secret.version += 1
    with pytest.raises(ValueError, match="route changed"):
        check_review_route(review, details, model)
    with pytest.raises(ValueError, match="route changed"):
        approve_review_route(
            db_session, FlowUpdate(name="Edited"), review.account_id, review
        )
    update = FlowUpdate(agent_config={**review.agent_config, "approve_zdr_route": True})
    approve_review_route(db_session, update, review.account_id, review)
    assert update.agent_config
    assert "approve_zdr_route" not in update.agent_config
    assert update.agent_config["zdr_route"] != execution_zdr_route(details)
    review.agent_config = update.agent_config
    with pytest.raises(ValueError, match="route changed"):
        check_review_route(review, details, model)


def test_update_cannot_weaken_review(client: TestClient, review: models.Flow) -> None:
    url = f"/api/v1/flows/{review.id}"
    for change in (
        {"runner_pool": "private"},
        {"runner_pool": None},
        {"agent_type": "opencode"},
        {"agent_config": {"require_zdr": "false"}},
        {"agent_config": {"native_result": True, "execution_path": "persistent"}},
        {"agent_config": {"native_result": True, "harness": "codex"}},
    ):
        response = client.put(url, json=change)
        assert response.status_code in {400, 422}, response.text
    response = client.put(
        url, json={"agent_config": {"native_result": True, "zdr_route": "client-data"}}
    )
    assert response.status_code == 200, response.text
    assert (
        response.json()["agent_config"]["zdr_route"] == review.agent_config["zdr_route"]
    )


def test_overrides_denied(
    db_session: Session, review: models.Flow, model: models.AIModel
) -> None:
    details = prepare_execution_routing(db_session, review, {})
    for override in (
        {"_runner": "private"},
        {"payload": {"_runner": "private"}},
        {MATRIX_OVERRIDES_KEY: {"agent_type": "codex"}},
    ):
        with pytest.raises(ValueError):
            check_review_route(review, {**details, **override}, model)
    model.meta_data = {"gateway": {"enabled": False}}
    with pytest.raises(ModelRoutingError):
        prepare_execution_routing(db_session, review, {})


def test_context_requires_only_gateway_credentials() -> None:
    context: dict[str, Any] = {
        "agent_type": "codex",
        "agent_config": {"native_result": True},
        "model_gateway_enabled": True,
        "model_gateway_url": default_model_gateway_url(),
        "model_gateway_provider": "preloop",
        "model_transport_mode": "preloop_gateway",
        "model_gateway_model_alias": "openrouter/vendor/model",
        "model_gateway_token": "runtime",
        "account_api_token": "runtime",
    }
    validate_gateway_context(context)
    for override in (
        {"model_gateway_token": None},
        {"model_gateway_provider": "openai"},
        {"model_transport_mode": "direct"},
        {"model_gateway_model_alias": None},
        {"model_gateway_enabled": False},
        {"model_gateway_url": "https://other.invalid"},
        {"model_api_key": "direct"},
        {"model_auth_payload": {"access_token": "direct"}},
    ):
        with pytest.raises(ValueError):
            validate_gateway_context({**context, **override})


@pytest.mark.asyncio
async def test_real_hosted_launch(db_session: Session, review: models.Flow) -> None:
    details = prepare_execution_routing(db_session, review, {})
    orchestrator = FlowExecutionOrchestrator(
        db=db_session,
        flow_id=review.id,
        trigger_event_data=details,
        nats_client=AsyncMock(),
    )
    orchestrator._get_flow_details()
    orchestrator._create_execution_log()
    assert orchestrator._resolve_native_result()
    context = await orchestrator._prepare_execution_context(
        resolved_prompt="Review this change"
    )
    assert context["model_gateway_token"]
    assert not context.get("authorized_gateway_models")
    key = crud_api_key.get(db_session, id=orchestrator.temporary_api_key_id)
    assert key and key.context_data["zdr_route"] == execution_zdr_route(details)
    with patch(
        "preloop.services.flow_orchestrator.create_executor_for_execution"
    ) as create:
        with pytest.raises(ValueError, match="hosted executor"):
            await orchestrator._start_agent_session(context)
        create.return_value.start.assert_not_called()
    with patch.object(
        CodexAgent, "start", new=AsyncMock(return_value="test-session")
    ) as start:
        ref, agent = await orchestrator._start_agent_session(context)
        start.assert_awaited_once()
        assert isinstance(agent, CodexAgent)
        assert ref == "test-session"


def test_summary_opt_out_is_independent_and_survives_retry(
    db_session: Session, client: TestClient, review: models.Flow, model: models.AIModel
) -> None:
    url = f"/api/v1/flows/{review.id}"

    def save(**fields: Any) -> Any:
        return client.put(url, json={"agent_config": {"native_result": True, **fields}})

    assert save(disable_session_summaries="false").status_code == 422
    assert save(require_zdr=False, disable_session_summaries=True).status_code == 200
    assert save().json()["agent_config"]["disable_session_summaries"] is True
    db_session.refresh(review)
    details = prepare_execution_routing(db_session, review, {})
    execution = crud_flow_execution.create(
        db_session,
        obj_in=FlowExecutionCreate(
            flow_id=review.id, status="RUNNING", trigger_event_details=details
        ),
    )
    assert save(disable_session_summaries=False).status_code == 200
    db_session.refresh(review)
    token, key_id = create_flow_runtime_token(
        db_session, flow=review, execution_id=execution.id, ai_model_id=model.id
    )
    key = crud_api_key.get(db_session, id=key_id)
    assert token and key and key.context_data["disable_session_summaries"] is True
    assert "zdr_route" not in key.context_data
    for kind in ("retry", "continuation"):
        retry = prepare_execution_routing(
            db_session, review, {}, source_execution=execution, pin_kind=kind
        )
        assert retry["_disable_session_summaries"] is True
    assert "_disable_session_summaries" not in prepare_execution_routing(
        db_session, review, {"_disable_session_summaries": True}
    )
