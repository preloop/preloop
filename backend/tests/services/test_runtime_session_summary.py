"""Optional session summaries must not affect primary gateway calls."""

from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch
from uuid import uuid4

import httpx
import pytest
from openai import InternalServerError

from preloop.models import models
from preloop.services.gateway_execution import GatewayModelSnapshot

from preloop.services.model_gateway_auth import ModelGatewayAuthContext
from preloop.services.model_gateway_errors import ModelGatewayAPIError
from preloop.services.openai_gateway import OpenAIGatewayService
from preloop.services.session_summary_queue import get_session_summary_queue


def _service() -> OpenAIGatewayService:
    return OpenAIGatewayService(
        MagicMock(),
        ModelGatewayAuthContext(
            token="test", user=SimpleNamespace(id=uuid4(), account_id=uuid4())
        ),
        upstream_backend=MagicMock(),
    )


def _account_setting(**kwargs: Any) -> Any:
    """Patch the account's setting: on, no row, the given default model."""
    crud = MagicMock()
    crud.is_enabled.return_value = True
    crud.get_for_account.return_value = None
    crud.resolve_model.return_value = SimpleNamespace(
        model=kwargs.get("model", _model())
    )
    crud.record_failure.return_value = False
    return patch("preloop.services.openai_gateway.crud_session_summary_setting", crud)


def _usage(status: int = 200) -> SimpleNamespace:
    return SimpleNamespace(
        model_alias="primary",
        provider_name="openai",
        status_code=status,
        prompt_tokens=2,
        completion_tokens=1,
        total_tokens=3,
        estimated_cost=0.01,
    )


def _model() -> models.AIModel:
    return models.AIModel(
        id=uuid4(),
        name="summary",
        account_id=uuid4(),
        provider_name="openai-compatible",
        model_identifier="summary-model",
        api_endpoint="https://summary.example.com/v1",
        meta_data={},
    )


def _generate(service: OpenAIGatewayService) -> str | None:
    with patch("preloop.services.openai_gateway.get_secret_service") as secrets:
        secrets.return_value.resolve_ai_model_credentials.return_value = (
            SimpleNamespace(credential_type="api_key", value="test-key")
        )
        return service._generate_runtime_session_summary(
            summary_model=_model(),
            existing_summary=None,
            latest_request={"messages": "hello"},
            latest_response=None,
        )


def _failure() -> InternalServerError:
    return InternalServerError(
        "Origin unavailable",
        response=httpx.Response(
            502,
            headers={"x-ratelimit-remaining-requests": "0"},
            request=httpx.Request("POST", "https://summary.example.com/v1"),
        ),
        body=None,
    )


@pytest.mark.parametrize("recover", [False, True])
def test_optional_failure_never_alerts_or_overwrites_primary_state(
    recover: bool,
) -> None:
    service = _service()
    initial_state = {
        "_last_upstream_retry_count": 2,
        "_last_rate_limit_snapshot": object(),
        "_last_context_optimization": object(),
        "_last_tools_meta": [{"name": "primary-tool"}],
        "_last_upstream_credential_type": "oauth",
        "_last_alibaba_cache_mode": "explicit",
    }
    for field, value in initial_state.items():
        setattr(service, field, value)
    success = SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content="Reviewed changes"))]
    )
    service.upstream_backend.completion.side_effect = (
        [_failure(), success] if recover else _failure()
    )
    with (
        patch("preloop.services.openai_gateway._sleep_before_upstream_retry"),
        patch("preloop.services.openai_gateway.reserve_gateway_5xx_alert") as reserve,
        patch("preloop.services.openai_gateway.enqueue_gateway_5xx_alert") as alert,
        patch("preloop.services.openai_gateway.logger.info") as info,
        patch("preloop.services.openai_gateway.logger.warning") as warning,
    ):
        if recover:
            assert _generate(service) == "Reviewed changes"
        else:
            with pytest.raises(ModelGatewayAPIError):
                _generate(service)
    assert service.upstream_backend.completion.call_count == (2 if recover else 3)
    reserve.assert_not_called()
    alert.assert_not_called()
    assert info.call_count == (1 if recover else 2)
    assert all(
        "runtime_session_summary" in call.args[0] for call in info.call_args_list
    )
    warning.assert_not_called()
    for field, value in initial_state.items():
        assert getattr(service, field) is value


def test_primary_failure_still_alerts() -> None:
    service = _service()
    with (
        patch("preloop.services.openai_gateway._sleep_before_upstream_retry"),
        patch(
            "preloop.services.openai_gateway.reserve_gateway_5xx_alert",
            return_value=(True, 0),
        ),
        patch("preloop.services.openai_gateway.enqueue_gateway_5xx_alert") as alert,
    ):
        with pytest.raises(ModelGatewayAPIError):
            service._run_with_upstream_retries(
                "openai", MagicMock(side_effect=_failure()), ai_model=_model()
            )
    alert.assert_called_once()


@pytest.mark.parametrize(
    "result", [None, "Updated summary", RuntimeError("unavailable")]
)
def test_summary_cadence_survives_new_service_instances(result: Any) -> None:
    session = SimpleNamespace(id=uuid4())
    attempted = []
    existing = None
    for successful_count in range(1, 21):
        service = _service()
        generate = (
            MagicMock(side_effect=result)
            if isinstance(result, Exception)
            else MagicMock(return_value=result)
        )
        with (
            patch.object(
                OpenAIGatewayService,
                "_runtime_session_summary_columns_available",
                return_value=True,
            ),
            patch.object(
                OpenAIGatewayService,
                "_runtime_session_summary_state",
                return_value={"summary": existing},
            ),
            patch(
                "preloop.services.openai_gateway.crud_api_usage.count_successful_gateway_calls_for_session",
                return_value=successful_count,
            ) as count,
            _account_setting(),
            patch(
                "preloop.services.openai_gateway.crud_runtime_session_activity.list_recent_model_gateway_call_payloads_for_session",
                return_value=[],
            ),
            patch.object(
                OpenAIGatewayService, "_generate_runtime_session_summary", generate
            ),
            patch(
                "preloop.services.openai_gateway.crud_runtime_session.record_summary_outcome",
                return_value=None,
            ),
        ):
            service._maybe_refresh_runtime_session_summary(
                runtime_session=session,
                usage=_usage(),
                request_payload={},
                response_payload={},
                observed_at=datetime.now(timezone.utc),
            )
            get_session_summary_queue().drain()
        count.assert_called_once_with(
            service.db,
            account_id=service.auth_context.user.account_id,
            runtime_session_id=session.id,
        )
        if generate.called:
            attempted.append(successful_count)
            if isinstance(result, str):
                existing = result
    assert attempted == [1, 10, 20]


@pytest.mark.parametrize("status", [400, 401, 429, 500, 502])
def test_failed_primary_requests_never_generate_summaries(status: int) -> None:
    service = _service()
    with (
        patch(
            "preloop.services.openai_gateway.crud_api_usage.count_successful_gateway_calls_for_session"
        ) as count,
    ):
        service._maybe_refresh_runtime_session_summary(
            runtime_session=SimpleNamespace(id=uuid4()),
            usage=_usage(status),
            request_payload={},
            response_payload=None,
            observed_at=datetime.now(timezone.utc),
        )
    count.assert_not_called()
    assert get_session_summary_queue().pending == 0


def test_first_successful_flow_usage_after_failures_generates_initial_summary(
    db_session: Any, test_user: Any
) -> None:
    from preloop.models import models
    from preloop.models.crud import (
        crud_api_usage,
        crud_runtime_session,
        crud_runtime_session_activity,
    )

    account = SimpleNamespace(id=test_user.account_id)
    session = crud_runtime_session.upsert_by_source(
        db_session,
        account_id=account.id,
        session_source_type="flow",
        session_source_id=str(uuid4()),
        last_activity_at=datetime.now(timezone.utc),
    )
    # A real flow linkage ensures this path does not depend on activity mirrors.
    flow = models.Flow(
        account_id=account.id,
        name="Synthetic summary flow",
        trigger_event_source="manual",
        prompt_template="Review changes",
        agent_type="opencode",
        agent_config={},
    )
    db_session.add(flow)
    db_session.flush()
    execution = models.FlowExecution(flow_id=flow.id, status="RUNNING")
    db_session.add(execution)
    db_session.commit()
    service = OpenAIGatewayService(
        db_session,
        ModelGatewayAuthContext(
            token="test", user=SimpleNamespace(id=uuid4(), account_id=account.id)
        ),
    )
    with (
        _account_setting(),
        patch.object(
            OpenAIGatewayService,
            "_generate_runtime_session_summary",
            return_value="Reviewed changes",
        ) as generate,
    ):
        for status in (400, 502, 200):
            usage = crud_api_usage.log_gateway_request(
                db_session,
                endpoint="/openai/v1/responses",
                method="POST",
                status_code=status,
                duration=0.1,
                account_id=account.id,
                runtime_session_id=session.id,
                flow_id=flow.id,
                flow_execution_id=execution.id,
                model_alias="primary",
            )
            service._maybe_refresh_runtime_session_summary(
                runtime_session=session,
                usage=usage,
                request_payload={},
                response_payload={},
                observed_at=datetime.now(timezone.utc),
            )
            get_session_summary_queue().drain()
            assert generate.call_count == (1 if status == 200 else 0)
    db_session.add(
        models.ApiUsage(
            account_id=account.id,
            runtime_session_id=session.id,
            action_type="api",
            endpoint="/health",
            method="GET",
            status_code=200,
            duration=0.1,
        )
    )
    db_session.commit()
    assert (
        crud_runtime_session_activity.count_model_gateway_calls_for_session(
            db_session, account_id=account.id, runtime_session_id=session.id
        )
        == 0
    )
    assert (
        crud_api_usage.count_successful_gateway_calls_for_session(
            db_session, account_id=account.id, runtime_session_id=session.id
        )
        == 1
    )
    assert (
        crud_api_usage.count_successful_gateway_calls_for_session(
            db_session, account_id=uuid4(), runtime_session_id=session.id
        )
        == 0
    )
    assert (
        crud_api_usage.count_successful_gateway_calls_for_session(
            db_session, account_id=account.id, runtime_session_id=uuid4()
        )
        == 0
    )
    db_session.refresh(session)
    assert session.summary == "Reviewed changes"
    from preloop.models.crud import crud_session_search_document
    from preloop.models.models.session_search_document import (
        SOURCE_KIND_SESSION_SUMMARY,
    )

    chunks = crud_session_search_document.list_for_source(
        db_session,
        source_kind=SOURCE_KIND_SESSION_SUMMARY,
        source_id=str(session.id),
    )
    assert len(chunks) == 1
    assert "Reviewed changes" in chunks[0].content


def test_summary_wait_releases_db_and_preserves_primary_objects_and_identity() -> None:
    from sqlalchemy import create_engine, text
    from sqlalchemy.orm import Session
    from sqlalchemy.pool import QueuePool
    from preloop.models.db.gateway_session import release_gateway_session

    engine = create_engine(
        "sqlite://", poolclass=QueuePool, pool_size=1, max_overflow=0
    )
    db = Session(engine)
    service = OpenAIGatewayService(
        db,
        ModelGatewayAuthContext(
            token="test", user=SimpleNamespace(id=uuid4(), account_id=uuid4())
        ),
        upstream_backend=MagicMock(),
        owns_db_session=True,
    )
    service._client_identity_headers = {"user-agent": "opencode/test"}
    children = []

    def build(
        child: OpenAIGatewayService, *_args: Any, **kwargs: Any
    ) -> dict[str, Any]:
        children.append(child)
        assert child is not service
        assert child._owns_db_session
        assert child._resolved_runtime_session_attempted
        assert not getattr(child, "_client_identity_headers", None)
        assert isinstance(_args[0], GatewayModelSnapshot)
        assert child.db is not service.db
        child.db.execute(text("SELECT 1"))
        return {"model": "openai/test", "messages": kwargs["messages"]}

    def completion(**_kwargs: Any) -> Any:
        assert engine.pool.checkedout() == 0
        return SimpleNamespace(
            choices=[
                SimpleNamespace(message=SimpleNamespace(content="Reviewed changes"))
            ]
        )

    service.upstream_backend.completion.side_effect = completion
    try:
        service.db.execute(text("SELECT 1"))
        assert engine.pool.checkedout() == 1
        with (
            patch.object(
                OpenAIGatewayService,
                "_build_completion_kwargs",
                autospec=True,
                side_effect=build,
            ),
            patch.object(
                OpenAIGatewayService,
                "_optimize_request_context",
                autospec=True,
                side_effect=lambda _self, *, messages, payload: (messages, payload),
            ),
            patch(
                "preloop.services.openai_gateway.release_gateway_session",
                wraps=release_gateway_session,
            ) as release,
            # Admission and recording are covered by the usage tests below.
            patch.object(OpenAIGatewayService, "_check_budget", return_value=None),
            patch.object(OpenAIGatewayService, "_record_gateway_request"),
        ):
            assert _generate(service) == "Reviewed changes"
        assert engine.pool.checkedout() == 0
        assert children[0]._db is None
        assert all(call.args[0] is not db for call in release.call_args_list)
        service._close_owned_db()
        assert service._client_identity_headers == {"user-agent": "opencode/test"}
    finally:
        db.close()
        engine.dispose()


def test_reasoning_model_gets_output_headroom_and_empty_reply_has_a_reason() -> None:
    """An 80-token budget let reasoning models return empty content silently."""
    from preloop.services import runtime_session_summary as summary_job

    service = _service()
    service.upstream_backend.completion.return_value = SimpleNamespace(
        choices=[
            SimpleNamespace(
                message=SimpleNamespace(content="", reasoning_content="thinking"),
                finish_reason="length",
            )
        ]
    )
    with pytest.raises(summary_job.SummaryUnavailableError) as raised:
        _generate(service)
    assert raised.value.reason == summary_job.REASON_OUTPUT_BUDGET_EXHAUSTED
    sent = service.upstream_backend.completion.call_args.kwargs
    assert sent["max_tokens"] == summary_job.SUMMARY_OUTPUT_TOKEN_BUDGET >= 1024
    assert sent["messages"][0]["content"] == summary_job.SUMMARY_SYSTEM_PROMPT


def test_empty_reply_without_length_stop_is_empty_output() -> None:
    from preloop.services import runtime_session_summary as summary_job

    with pytest.raises(summary_job.SummaryUnavailableError) as raised:
        summary_job.summary_text_from_response(
            SimpleNamespace(
                choices=[
                    SimpleNamespace(
                        message=SimpleNamespace(content=None), finish_reason="stop"
                    )
                ]
            )
        )
    assert raised.value.reason == summary_job.REASON_EMPTY_OUTPUT


def test_summary_context_is_capped_keeping_newest_interactions() -> None:
    import json

    from preloop.services import runtime_session_summary as summary_job

    interactions = [{"messages": [{"text": f"{i}:" + "x" * 2_000}]} for i in range(20)]
    text = summary_job.bounded_context_json(
        {
            "existing_summary": "Earlier work",
            "latest_request": {"text": "y" * 500},
            "latest_response": None,
            "recent_interactions": interactions,
        }
    )
    assert len(text) <= summary_job.SUMMARY_INPUT_CHAR_CAP
    kept = json.loads(text)["recent_interactions"]
    assert kept and kept[-1] == interactions[-1]
    assert json.loads(text)["existing_summary"] == "Earlier work"


def _refresh_with(service: OpenAIGatewayService, **patches: Any) -> MagicMock:
    with (
        patch.object(
            OpenAIGatewayService,
            "_runtime_session_summary_columns_available",
            return_value=True,
        ),
        patch.object(
            OpenAIGatewayService,
            "_runtime_session_summary_state",
            return_value={"summary": None},
        ),
        patch(
            "preloop.services.openai_gateway.crud_api_usage.count_successful_gateway_calls_for_session",
            return_value=1,
        ),
        _account_setting(**{k: v for k, v in patches.items() if k == "model"}),
        patch(
            "preloop.services.openai_gateway.crud_runtime_session_activity.list_recent_model_gateway_call_payloads_for_session",
            return_value=[],
        ),
        patch.object(
            OpenAIGatewayService,
            "_generate_runtime_session_summary",
            side_effect=patches.get("error"),
        ),
        patch(
            "preloop.services.openai_gateway.crud_runtime_session.record_summary_outcome"
        ) as record,
    ):
        service._maybe_refresh_runtime_session_summary(
            runtime_session=SimpleNamespace(id=uuid4()),
            usage=_usage(),
            request_payload={},
            response_payload={},
            observed_at=datetime.now(timezone.utc),
        )
        get_session_summary_queue().drain()
    return record


@pytest.mark.parametrize(
    ("patches", "reason"),
    [
        ({"model": None}, "no_default_model"),
        ({"error": RuntimeError("down")}, "provider_error:RuntimeError"),
    ],
)
def test_failed_attempt_records_its_reason(patches: Any, reason: str) -> None:
    record = _refresh_with(_service(), **patches)
    record.assert_called_once()
    assert record.call_args.kwargs["summary"] is None
    assert record.call_args.kwargs["failure_reason"] == reason


def test_budget_exhausted_attempt_records_its_reason() -> None:
    from preloop.services import runtime_session_summary as summary_job

    record = _refresh_with(
        _service(),
        error=summary_job.SummaryUnavailableError(
            summary_job.REASON_OUTPUT_BUDGET_EXHAUSTED
        ),
    )
    assert record.call_args.kwargs["failure_reason"] == "output_budget_exhausted"


def test_outcome_store_failure_never_breaks_the_call() -> None:
    service = _service()
    with patch(
        "preloop.services.openai_gateway.crud_runtime_session.record_summary_outcome",
        side_effect=RuntimeError("db down"),
    ):
        service._record_runtime_session_summary_outcome(
            uuid4(),
            summary="x",
            failure_reason=None,
            observed_at=datetime.now(timezone.utc),
        )
    service.db.rollback.assert_called_once()


def _summary_reply() -> SimpleNamespace:
    return SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content="Reviewed changes"))]
    )


def _generate_for_session(
    service: OpenAIGatewayService, runtime_session_id: Any
) -> str | None:
    with patch("preloop.services.openai_gateway.get_secret_service") as secrets:
        secrets.return_value.resolve_ai_model_credentials.return_value = (
            SimpleNamespace(credential_type="api_key", value="test-key")
        )
        return service._generate_runtime_session_summary(
            summary_model=_model(),
            existing_summary=None,
            latest_request={"messages": "hello"},
            latest_response=None,
            runtime_session_id=runtime_session_id,
        )


def test_summary_call_is_admitted_and_recorded_as_session_summary_usage() -> None:
    """Every summary call is budget-checked and lands one tagged usage row."""
    service = _service()
    service.gateway_attribution = {"gateway_source": "direct"}
    service.upstream_backend.completion.return_value = _summary_reply()
    session_id = uuid4()
    children: list[OpenAIGatewayService] = []

    def record(child: OpenAIGatewayService, **kwargs: Any) -> None:
        children.append(child)

    with (
        patch.object(
            OpenAIGatewayService, "_check_budget", return_value=None
        ) as check_budget,
        patch.object(
            OpenAIGatewayService,
            "_record_gateway_request",
            autospec=True,
            side_effect=record,
        ) as recorded,
    ):
        assert _generate_for_session(service, session_id) == "Reviewed changes"

    check_budget.assert_called_once()
    recorded.assert_called_once()
    kwargs = recorded.call_args.kwargs
    assert kwargs["internal_purpose"] == "session_summary"
    assert kwargs["status_code"] == 200
    assert kwargs["endpoint"] == "session-summary"
    # The internal prompt is never handed over as a searchable response.
    assert kwargs["response_payload"] is None
    child = children[0]
    assert child is not service
    assert child._resolve_runtime_session() == str(session_id)
    assert child.gateway_attribution == {"gateway_source": "direct"}


def test_plan_refusal_is_recorded_once_and_never_calls_the_model() -> None:
    """A refused summary leaves a usage row and a failure reason, no retries."""
    from preloop.services import runtime_session_summary as summary_job

    service = _service()
    refusal = ModelGatewayAPIError(
        provider="openai", status_code=403, message="Plan does not include this"
    )
    with (
        patch.object(OpenAIGatewayService, "_check_budget", side_effect=refusal),
        patch.object(OpenAIGatewayService, "_record_gateway_request") as recorded,
    ):
        with pytest.raises(summary_job.SummaryUnavailableError) as raised:
            _generate_for_session(service, uuid4())

    assert raised.value.reason == "plan_refused:403"
    service.upstream_backend.completion.assert_not_called()
    recorded.assert_called_once()
    assert recorded.call_args.kwargs["status_code"] == 403
    assert recorded.call_args.kwargs["internal_purpose"] == "session_summary"


def test_budget_hard_limit_is_recorded_as_budget_denied() -> None:
    from preloop.services import runtime_session_summary as summary_job

    service = _service()
    budget_result = SimpleNamespace(hard_limit_exceeded=True)
    denial = ModelGatewayAPIError(
        provider="openai", status_code=429, message="Model gateway budget exceeded"
    )
    with (
        patch.object(OpenAIGatewayService, "_check_budget", return_value=budget_result),
        patch.object(
            OpenAIGatewayService, "_budget_denial_detail", return_value="exceeded"
        ),
        patch.object(
            OpenAIGatewayService, "_preflight_denial_error", return_value=denial
        ),
        patch.object(OpenAIGatewayService, "_record_gateway_request") as recorded,
    ):
        with pytest.raises(summary_job.SummaryUnavailableError) as raised:
            _generate_for_session(service, uuid4())

    assert raised.value.reason == summary_job.REASON_BUDGET_DENIED
    service.upstream_backend.completion.assert_not_called()
    recorded.assert_called_once()
    assert recorded.call_args.kwargs["status_code"] == 429
    assert recorded.call_args.kwargs["budget_result"] is budget_result


def test_failed_summary_call_is_recorded_with_its_status() -> None:
    service = _service()
    service.upstream_backend.completion.side_effect = _failure()
    with (
        patch("preloop.services.openai_gateway._sleep_before_upstream_retry"),
        patch.object(OpenAIGatewayService, "_check_budget", return_value=None),
        patch.object(OpenAIGatewayService, "_record_gateway_request") as recorded,
    ):
        with pytest.raises(ModelGatewayAPIError):
            _generate_for_session(service, uuid4())

    recorded.assert_called_once()
    assert recorded.call_args.kwargs["status_code"] >= 500
    assert recorded.call_args.kwargs["error_class"] is not None


def test_refusal_reason_names_budget_or_plan() -> None:
    from preloop.services import runtime_session_summary as summary_job

    assert summary_job.refusal_reason(429, budget=False) == "budget_denied"
    assert summary_job.refusal_reason(403, budget=True) == "budget_denied"
    assert summary_job.refusal_reason(402, budget=False) == "plan_refused:402"


def test_summary_usage_is_counted_as_spend_but_not_as_session_traffic(
    db_session: Any, test_user: Any
) -> None:
    """Summary rows show in spend, stay out of the summary cadence count."""
    from preloop.models.crud import crud_api_usage, crud_runtime_session
    from preloop.models.gateway_usage import (
        AGENT_GATEWAY_INDEX_PREDICATE,
        AGENT_GATEWAY_PREDICATE,
        CUSTOMER_GATEWAY_PREDICATE,
    )

    session = crud_runtime_session.upsert_by_source(
        db_session,
        account_id=test_user.account_id,
        session_source_type="agent",
        session_source_id=str(uuid4()),
        last_activity_at=datetime.now(timezone.utc),
    )
    for purpose, cost in ((None, 0.5), ("session_summary", 0.25)):
        crud_api_usage.log_gateway_request(
            db_session,
            endpoint="/openai/v1/chat/completions",
            method="POST",
            status_code=200,
            duration=0.1,
            account_id=test_user.account_id,
            runtime_session_id=session.id,
            model_alias="primary",
            estimated_cost=cost,
            meta_data={"purpose": purpose} if purpose else None,
        )

    assert (
        crud_api_usage.count_successful_gateway_calls_for_session(
            db_session, account_id=test_user.account_id, runtime_session_id=session.id
        )
        == 1
    )
    start = datetime(2000, 1, 1, tzinfo=timezone.utc)
    assert crud_api_usage.get_gateway_spend(
        db_session, account_id=str(test_user.account_id), start=start
    ) == pytest.approx(0.75)
    assert crud_api_usage.get_gateway_spend(
        db_session,
        account_id=str(test_user.account_id),
        start=start,
        purpose="session_summary",
    ) == pytest.approx(0.25)
    assert "'session_summary'" in AGENT_GATEWAY_PREDICATE
    assert "'session_summary'" not in CUSTOMER_GATEWAY_PREDICATE
    # The published partial index predicate is frozen.
    assert "'session_summary'" not in AGENT_GATEWAY_INDEX_PREDICATE


def test_internal_purpose_row_is_priced_and_skips_session_side_effects(
    db_session: Any, test_user: Any
) -> None:
    """A summary row is real, priced usage on the session, not agent traffic."""
    from preloop.models.crud import (
        crud_ai_model,
        crud_api_usage,
        crud_runtime_session,
    )

    model = crud_ai_model.create_with_account(
        db_session,
        obj_in={
            "name": "Example summary model",
            "model_identifier": "example-summary",
            "provider_name": "openai-compatible",
            "api_endpoint": "https://models.example.com/v1",
            "api_key": "synthetic-test-key",
            "model_parameters": {},
            "meta_data": {
                "gateway": {"enabled": True, "model_alias": "example-summary"},
                "pricing": {"input_price_per_1k": 0.01, "output_price_per_1k": 0.02},
            },
        },
        account_id=test_user.account_id,
    )
    session = crud_runtime_session.upsert_by_source(
        db_session,
        account_id=test_user.account_id,
        session_source_type="agent",
        session_source_id=str(uuid4()),
        last_activity_at=datetime.now(timezone.utc),
    )
    service = OpenAIGatewayService(
        db_session,
        ModelGatewayAuthContext(token="test", user=test_user),
        skip_runtime_session_resolution=True,
    )
    service._begin_request_accounting()
    service._resolved_runtime_session_attempted = True
    service._resolved_runtime_session_id = str(session.id)
    with (
        patch.object(service, "_maybe_refresh_runtime_session_summary") as refresh,
        patch(
            "preloop.services.openai_gateway.crud_runtime_session.touch_activity"
        ) as touch,
        patch("preloop.services.openai_gateway.ModelGatewayEventEmitter") as emitter,
        patch("preloop.services.openai_gateway.index_gateway_interaction") as index,
    ):
        service._record_gateway_request(
            endpoint="session-summary",
            method="POST",
            status_code=200,
            duration=0.2,
            ai_model=model,
            requested_model="example-summary",
            response_payload=None,
            upstream_response={
                "usage": {"prompt_tokens": 1000, "completion_tokens": 100}
            },
            endpoint_kind="chat_completions",
            request_payload={"messages": [{"role": "user", "content": "context"}]},
            internal_purpose="session_summary",
        )
    refresh.assert_not_called()
    touch.assert_not_called()
    emitter.assert_not_called()
    index.assert_not_called()

    row = (
        db_session.query(models.ApiUsage)
        .filter(models.ApiUsage.runtime_session_id == session.id)
        .one()
    )
    assert row.account_id == test_user.account_id
    assert row.action_type == "model_gateway"
    assert row.meta_data["purpose"] == "session_summary"
    assert row.prompt_tokens == 1000
    assert float(row.estimated_cost) == pytest.approx(0.012)
    assert (
        crud_api_usage.count_successful_gateway_calls_for_session(
            db_session, account_id=test_user.account_id, runtime_session_id=session.id
        )
        == 0
    )


@pytest.mark.parametrize(
    ("client_purpose", "stored"),
    [
        (["x"], None),
        ({"nested": "object"}, None),
        ("session_summary", None),
        ("session_title", None),
        ("replay_validation", None),
        ("governance_review", None),
        ("governance_anything_new", None),
        ("session_optimization", None),
        ("client-defined-tag", "client-defined-tag"),
    ],
)
def test_client_supplied_purpose_never_drops_or_disguises_usage(
    db_session: Any, test_user: Any, client_purpose: Any, stored: str | None
) -> None:
    """A request body's ``metadata.purpose`` cannot unbill or relabel a call."""
    from preloop.models.crud import crud_ai_model, crud_api_usage

    model = crud_ai_model.create_with_account(
        db_session,
        obj_in={
            "name": "Example client model",
            "model_identifier": "example-client",
            "provider_name": "openai-compatible",
            "api_endpoint": "https://models.example.com/v1",
            "api_key": "synthetic-test-key",
            "model_parameters": {},
            "meta_data": {
                "gateway": {"enabled": True, "model_alias": "example-client"},
                "pricing": {"input_price_per_1k": 0.01, "output_price_per_1k": 0.02},
            },
        },
        account_id=test_user.account_id,
    )
    service = OpenAIGatewayService(
        db_session, ModelGatewayAuthContext(token="test", user=test_user)
    )
    service._begin_request_accounting()
    with patch(
        "preloop.models.crud.telemetry_ingest.CRUDTelemetryIngest.supersede_for_gateway_row"
    ) as supersede:
        service._record_gateway_request(
            endpoint="/openai/v1/chat/completions",
            method="POST",
            status_code=200,
            duration=0.2,
            ai_model=model,
            requested_model="example-client",
            response_payload=None,
            upstream_response={
                "usage": {"prompt_tokens": 1000, "completion_tokens": 0}
            },
            endpoint_kind="chat_completions",
            request_payload={
                "messages": [{"role": "user", "content": "hi"}],
                "metadata": {"purpose": client_purpose},
            },
        )
    # Client traffic always offers its row to client telemetry.
    supersede.assert_called_once()
    row = (
        db_session.query(models.ApiUsage)
        .filter(models.ApiUsage.account_id == test_user.account_id)
        .one()
    )
    assert row.meta_data["purpose"] == stored
    assert float(row.estimated_cost) == pytest.approx(0.01)
    # Billed like any client call: get_gateway_spend is also the spend source
    # of gateway budget enforcement.
    start = datetime(2000, 1, 1, tzinfo=timezone.utc)
    assert crud_api_usage.get_gateway_spend(
        db_session, account_id=str(test_user.account_id), start=start
    ) == pytest.approx(0.01)


def test_internal_rows_never_claim_client_telemetry(
    db_session: Any, test_user: Any
) -> None:
    from preloop.models.crud import crud_api_usage

    with patch(
        "preloop.models.crud.telemetry_ingest.CRUDTelemetryIngest.supersede_for_gateway_row"
    ) as supersede:
        crud_api_usage.log_gateway_request(
            db_session,
            endpoint="session-summary",
            method="POST",
            status_code=200,
            duration=0.1,
            account_id=str(test_user.account_id),
            meta_data={"purpose": "session_summary"},
            internal=True,
        )
    supersede.assert_not_called()


def test_trusted_in_process_purpose_still_tags_the_row(
    db_session: Any, test_user: Any
) -> None:
    """Replay validation tags its rows through the service, not the body."""
    from preloop.models.crud import crud_ai_model, crud_api_usage

    model = crud_ai_model.create_with_account(
        db_session,
        obj_in={
            "name": "Example replay model",
            "model_identifier": "example-replay",
            "provider_name": "openai-compatible",
            "api_endpoint": "https://models.example.com/v1",
            "api_key": "synthetic-test-key",
            "model_parameters": {},
            "meta_data": {
                "gateway": {"enabled": True, "model_alias": "example-replay"},
                "pricing": {"input_price_per_1k": 0.01, "output_price_per_1k": 0.02},
            },
        },
        account_id=test_user.account_id,
    )
    service = OpenAIGatewayService(
        db_session, ModelGatewayAuthContext(token="test", user=test_user)
    )
    service.trusted_usage_purpose = "replay_validation"
    service._begin_request_accounting()
    service._record_gateway_request(
        endpoint="/openai/v1/chat/completions",
        method="POST",
        status_code=200,
        duration=0.2,
        ai_model=model,
        requested_model="example-replay",
        response_payload=None,
        upstream_response={"usage": {"prompt_tokens": 1000, "completion_tokens": 0}},
        endpoint_kind="chat_completions",
        request_payload={"messages": [{"role": "user", "content": "hi"}]},
    )
    row = (
        db_session.query(models.ApiUsage)
        .filter(models.ApiUsage.account_id == test_user.account_id)
        .one()
    )
    assert row.meta_data["purpose"] == "replay_validation"
    # Replay keeps its existing exclusion from customer spend.
    start = datetime(2000, 1, 1, tzinfo=timezone.utc)
    assert crud_api_usage.get_gateway_spend(
        db_session, account_id=str(test_user.account_id), start=start
    ) == pytest.approx(0.0)
