"""Tests for gateway activity touch behavior."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
import pytest
from uuid import uuid4

from sqlalchemy.exc import OperationalError

from preloop.models import models
from preloop.models.crud.runtime_session import crud_runtime_session
from preloop.services.model_gateway_auth import ModelGatewayAuthContext
from preloop.services.model_pricing import CostEstimate
from preloop.services.openai_gateway import OpenAIGatewayService
from preloop.services.session_summary_queue import get_session_summary_queue


def test_runtime_session_touch_skips_recent_activity_without_flush():
    """Frequent activity touches should not rewrite the same hot row."""
    observed_at = datetime.now(timezone.utc)
    runtime_session = SimpleNamespace(
        id=uuid4(),
        account_id=uuid4(),
        last_activity_at=observed_at - timedelta(seconds=5),
    )
    db = MagicMock()
    db.query.return_value.filter.return_value.first.return_value = runtime_session

    result = crud_runtime_session.touch_activity(
        db,
        account_id=runtime_session.account_id,
        runtime_session_id=runtime_session.id,
        observed_at=observed_at,
        min_update_interval=timedelta(seconds=30),
    )

    assert result is runtime_session
    db.add.assert_not_called()
    db.flush.assert_not_called()


def test_runtime_session_summary_refreshes_when_missing():
    """First gateway request for a session should persist a model-generated summary."""
    observed_at = datetime.now(timezone.utc)
    runtime_session = SimpleNamespace(
        id=uuid4(),
        summary=None,
        summary_updated_at=None,
    )
    usage = SimpleNamespace(
        model_alias="openai/gpt-test",
        provider_name="openai",
        status_code=200,
        prompt_tokens=10,
        completion_tokens=5,
        total_tokens=15,
        estimated_cost=0.01,
    )
    service = OpenAIGatewayService(
        db=MagicMock(),
        auth_context=ModelGatewayAuthContext(
            token="token",
            user=SimpleNamespace(id=uuid4(), account_id=uuid4()),
        ),
    )

    setting = MagicMock()
    setting.is_enabled.return_value = True
    setting.get_for_account.return_value = None
    with (
        patch(
            "preloop.services.openai_gateway.crud_api_usage.count_successful_gateway_calls_for_session",
            return_value=1,
        ),
        patch("preloop.services.openai_gateway.crud_session_summary_setting", setting),
        patch(
            "preloop.services.openai_gateway.GatewayModelSnapshot.from_model",
        ),
        patch.object(
            OpenAIGatewayService,
            "_runtime_session_summary_columns_available",
            return_value=True,
        ),
        patch.object(
            OpenAIGatewayService,
            "_runtime_session_summary_state",
            return_value={"summary": None, "summary_updated_at": None},
        ),
        patch(
            "preloop.services.openai_gateway.crud_runtime_session_activity.list_recent_model_gateway_call_payloads_for_session",
            return_value=[],
        ),
        patch.object(
            OpenAIGatewayService,
            "_generate_runtime_session_summary",
            return_value="Agent reviewed pricing changes",
        ),
        patch(
            "preloop.services.openai_gateway.crud_runtime_session.record_summary_outcome",
            return_value=None,
        ) as record,
    ):
        service._maybe_refresh_runtime_session_summary(
            runtime_session=runtime_session,
            usage=usage,
            request_payload={"messages": [{"role": "user", "content": "hello"}]},
            response_payload={"choices": []},
            observed_at=observed_at,
        )
        # The request that made the summary due has not waited for it.
        record.assert_not_called()
        assert get_session_summary_queue().drain() == 1

    record.assert_called_once()
    assert record.call_args.kwargs["summary"] == "Agent reviewed pricing changes"
    assert record.call_args.kwargs["failure_reason"] is None
    assert record.call_args.kwargs["runtime_session_id"] == runtime_session.id
    assert record.call_args.kwargs["observed_at"] == observed_at


def test_runtime_session_summary_skips_recent_refresh():
    """Summary refresh should be occasional after the initial generated value."""
    observed_at = datetime.now(timezone.utc)
    runtime_session = SimpleNamespace(
        id=uuid4(),
        summary="Existing summary",
        summary_updated_at=observed_at - timedelta(minutes=10),
    )
    service = OpenAIGatewayService(
        db=MagicMock(),
        auth_context=ModelGatewayAuthContext(
            token="token",
            user=SimpleNamespace(id=uuid4(), account_id=uuid4()),
        ),
    )

    with (
        patch(
            "preloop.services.openai_gateway.crud_api_usage.count_successful_gateway_calls_for_session",
            return_value=2,
        ),
        patch(
            "preloop.services.openai_gateway.crud_session_summary_setting"
        ) as setting,
    ):
        service._maybe_refresh_runtime_session_summary(
            runtime_session=runtime_session,
            usage=SimpleNamespace(status_code=200),
            request_payload=None,
            response_payload=None,
            observed_at=observed_at,
        )

    setting.is_enabled.assert_not_called()
    assert get_session_summary_queue().pending == 0


@pytest.mark.parametrize(
    "degraded,hosted,status,detail,expected_type,private",
    [
        (False, False, 200, None, None, False),
        (True, False, 200, None, None, False),
        (True, True, 200, None, None, False),
        (False, False, 502, "private-marker", "upstream_error", False),
        (
            False,
            False,
            429,
            "budget exceeded: private-marker",
            "budget_limit_exceeded",
            False,
        ),
        (False, False, 200, None, None, True),
        (False, False, 502, "private-marker", "upstream_error", True),
        (
            False,
            False,
            403,
            "Model 'private-marker' is not in this agent's allowed models",
            "model_not_allowed",
            False,
        ),
    ],
)
@pytest.mark.parametrize("touch_times_out", [False, True])
def test_gateway_request_recording_survives_activity_touch_timeout(
    degraded: bool,
    hosted: bool,
    status: int,
    detail: str | None,
    expected_type: str | None,
    private: bool,
    touch_times_out: bool,
) -> None:
    """A best-effort runtime-session touch must not fail a logged gateway request."""
    account_id = uuid4()
    user_id = uuid4()
    api_key_id = uuid4()
    runtime_session_id = uuid4()
    usage_id = uuid4()
    observed_at = datetime.now(timezone.utc)
    user = SimpleNamespace(id=user_id, account_id=account_id)
    api_key = SimpleNamespace(
        id=api_key_id,
        account_id=account_id,
        name="Agent key",
        context_data={
            "runtime_session_id": str(runtime_session_id),
            "runtime_principal": {
                "type": "claude_code",
                "id": "workspace-123",
                "name": "Claude Workspace",
            },
        },
    )
    strict = detail is not None and not private
    if strict:
        api_key.context_data["zdr_route"] = "bound"
    usage_row = SimpleNamespace(
        id=usage_id,
        timestamp=observed_at,
        runtime_session_id=runtime_session_id,
        runtime_principal_type="claude_code",
        runtime_principal_id="workspace-123",
        runtime_principal_name="Claude Workspace",
        auth_subject_type="api_key",
        flow_id=None,
        flow_execution_id=None,
        upstream_request_id="upstream-123",
        estimated_cost=0.01,
    )
    service = OpenAIGatewayService(
        db=MagicMock(),
        auth_context=ModelGatewayAuthContext(
            token="token",
            user=user,
            api_key=api_key,
        ),
    )
    if private:
        service.private_review_pin = "a" * 64
        service._private_dispatches = 2
    ai_model = models.AIModel(
        id=uuid4(),
        account_id=account_id,
        name="Example gateway model",
        provider_name="openai",
        model_identifier="gpt-test",
        meta_data=None,
        model_parameters=None,
    )

    with (
        patch(
            "preloop.services.analytics_detail_policy.should_degrade_gateway_analytics",
            return_value=degraded,
        ) as detail_policy,
        patch(
            "preloop.services.openai_gateway.model_billing_is_hosted",
            return_value=hosted,
        ),
        patch(
            "preloop.services.openai_gateway.resolve_ai_model_runtime",
            return_value=SimpleNamespace(
                model_gateway_model_alias="preloop/openai/gpt-test",
                model_gateway_provider="openai",
            ),
        ),
        patch(
            "preloop.services.openai_gateway.estimate_ai_model_usage_cost_detailed",
            return_value=CostEstimate(cost=0.01, source="catalog"),
        ),
        patch(
            "preloop.services.openai_gateway.crud_api_usage.log_gateway_request",
            return_value=usage_row,
        ) as log_usage,
        patch("preloop.services.openai_gateway.log_model_gateway_request") as log_audit,
        patch("preloop.services.openai_gateway.ModelGatewayEventEmitter") as emitter,
        patch("preloop.services.openai_gateway.GatewayUsageSearchService") as search,
        patch(
            "preloop.services.openai_gateway.index_gateway_interaction"
        ) as index_corpus,
        patch(
            "preloop.services.openai_gateway.get_gateway_usage_index_queue"
        ) as index_queue,
        patch.object(
            service, "_maybe_refresh_runtime_session_summary"
        ) as refresh_summary,
        patch("preloop.services.openai_gateway.emit_account_event"),
        patch("preloop.services.openai_gateway.build_account_event"),
        patch(
            "preloop.services.openai_gateway.crud_managed_agent.touch_last_seen_for_principal",
            return_value=None,
        ),
        patch(
            "preloop.services.openai_gateway.crud_runtime_session.touch_activity",
            return_value=MagicMock(),
            side_effect=OperationalError(
                "UPDATE runtime_session",
                {},
                Exception("statement timeout"),
            )
            if touch_times_out
            else None,
        ),
    ):
        service._record_gateway_request(
            endpoint="/openai/v1/chat/completions",
            method="POST",
            status_code=status,
            error_detail=detail,
            duration=1.2,
            ai_model=ai_model,
            requested_model="gpt-test",
            response_payload={
                "usage": {
                    "prompt_tokens": 5,
                    "completion_tokens": 7,
                    "total_tokens": 12,
                }
            },
            upstream_response={
                "id": "upstream-123",
                "usage": {
                    "prompt_tokens": 5,
                    "completion_tokens": 7,
                    "total_tokens": 12,
                },
            },
            endpoint_kind="chat_completions",
            request_payload={"messages": [{"role": "user", "content": "hello"}]},
        )

    log_audit.assert_called_once()
    emitter.return_value.emit_for_usage.assert_called_once()
    if hosted:
        detail_policy.assert_not_called()
    degraded = degraded and not hosted
    recorded = log_usage.call_args.kwargs
    assert recorded["meta_data"]["ingest_degraded"] is degraded
    assert recorded["total_tokens"] == 12
    assert recorded["status_code"] == status
    denied = status in (403, 429)
    assert log_audit.call_args.kwargs["outcome"] == (
        "budget_denied" if denied else "failed" if detail else "success"
    )
    assert log_audit.call_args.kwargs["error_type"] == expected_type
    assert "private-marker" not in repr(recorded["meta_data"])
    assert recorded["meta_data"].get("budget_denied", False) is denied
    assert recorded["meta_data"]["route_snapshot"]["strict"] is strict
    if private:
        assert recorded["meta_data"]["transport_attempts"] == 2
    assert recorded["meta_data"]["error_detail"] is None
    assert log_audit.call_args.kwargs["error_detail"] is None
    assert emitter.return_value.emit_for_usage.call_args.kwargs[
        "suppress_previews"
    ] is (strict or private)
    assert (
        recorded["meta_data"]["route_snapshot"].get("private_review", False) is private
    )
    if degraded or strict or private:
        index_corpus.assert_not_called()
        search.assert_not_called()
        index_queue.assert_not_called()
        if degraded or private:
            event = emitter.return_value.emit_for_usage.call_args.kwargs
            assert event["request_payload"] is None
            assert event["response_payload"] is None
    else:
        index_corpus.assert_called_once()
        search.return_value.build_index_document.assert_called_once()
        index_queue.return_value.submit.assert_called_once()
    if touch_times_out:
        service.db.rollback.assert_called_once()
    else:
        service.db.rollback.assert_not_called()
    if degraded or touch_times_out or strict or private:
        refresh_summary.assert_not_called()
    else:
        refresh_summary.assert_called_once()


@pytest.mark.parametrize(
    ("lookup_name", "client_session_id"),
    [
        # Signal-less agents look up the latest idle generation...
        ("get_latest_idle_generation", None),
        # ...while a natively identified conversation looks up its exact key.
        ("get_by_source", "session-abc"),
    ],
)
def test_runtime_session_resolution_rolls_back_after_timeout(
    lookup_name, client_session_id
):
    """Startup session resolution should not leave the DB session poisoned.

    Both lookup paths must roll back: a poisoned session would otherwise fail
    every later write on the request, including the usage row.
    """
    account_id = uuid4()
    user = SimpleNamespace(id=uuid4(), account_id=account_id)
    api_key = SimpleNamespace(
        id=uuid4(),
        account_id=account_id,
        name="Agent key",
        context_data={
            "runtime_principal": {
                "type": "claude_code",
                "id": "workspace-timeout",
                "name": "Claude Workspace",
            },
        },
    )
    db = MagicMock()
    service = OpenAIGatewayService(
        db=db,
        auth_context=ModelGatewayAuthContext(
            token="token",
            user=user,
            api_key=api_key,
        ),
        client_session_id=client_session_id,
    )

    with patch(
        f"preloop.services.openai_gateway.crud_runtime_session.{lookup_name}",
        side_effect=OperationalError(
            "SELECT runtime_session",
            {},
            Exception("statement timeout"),
        ),
    ):
        runtime_session_id = service._resolve_runtime_session()

    assert runtime_session_id is None
    db.rollback.assert_called_once()
