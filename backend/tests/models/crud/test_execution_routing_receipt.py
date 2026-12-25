"""Account-scoped routing receipts use immutable gateway metadata only."""

from datetime import UTC, datetime
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import crud_api_usage, crud_runtime_session
from tests.models.crud.test_execution_models_used import _create_execution, _create_flow


def test_routing_receipt(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    test_viewer_user: models.User,
) -> None:
    flow = _create_flow(db_session, test_user)
    run = _create_execution(db_session, flow)
    other = _create_execution(db_session, flow)
    foreign = _create_execution(db_session, _create_flow(db_session, test_viewer_user))
    path = f"/api/v1/flows/executions/{run.id}/routing-receipt"
    assert client.get(path.replace(str(run.id), str(foreign.id))).status_code == 404
    assert client.get(path + "?limit=51").status_code == 422
    assert client.get(path).json()["requests"] == []
    session = crud_runtime_session.upsert_by_source(
        db_session,
        account_id=test_user.account_id,
        session_source_type="flow_execution",
        session_source_id=str(run.id),
        session_reference="routing",
        last_activity_at=datetime.now(UTC),
    )

    def record(
        meta: dict[str, Any],
        *,
        direct: Any = None,
        viewer: bool = False,
        retry: bool = False,
    ) -> None:
        crud_api_usage.log_gateway_request(
            db_session,
            endpoint="/v1/chat/completions",
            method="POST",
            account_id=str(
                test_viewer_user.account_id if viewer else test_user.account_id
            ),
            runtime_session_id=str(session.id),
            flow_execution_id=str(direct) if direct else None,
            model_alias="org/model",
            provider_name="openrouter",
            duration=1,
            upstream_request_id="gen-001",
            status_code=503 if retry else 200,
            is_retry=retry,
            meta_data=meta,
        )

    record({"upstream_provider": "hidden"}, direct=other.id)
    record({"upstream_provider": "hidden"}, viewer=True)
    record({"purpose": "replay_validation"})
    record({"purpose": "governance_review"})
    record(
        {
            "route_snapshot": {
                "host": "openrouter.ai",
                "credential_ref": "cred-" + "a" * 20,
                "managed": False,
                "strict": True,
            },
            "upstream_provider": "Example Cloud",
            "requested_model": "example/model",
            "upstream_parameters": {
                "model": "model-2",
                "store": False,
                "provider": {
                    "zdr": True,
                    "order": ["example"],
                    "allow_fallbacks": False,
                },
                "messages": ["hidden"],
            },
            "error_detail": "hidden",
            "upstream_retries": 2,
            "gateway_attempt": 3,
            "gateway_request_id": "b" * 32,
            "transport_attempts": 3,
        },
        direct=run.id,
        retry=True,
    )
    record(
        {
            "purpose": "session_summary",
            "route_snapshot": {
                "managed": True,
                "host": "https://hidden",
                "credential_ref": "sk-hidden",
            },
            "upstream_parameters": {"provider": {"only": ["hidden"]}},
            "upstream_retries": "hidden",
        }
    )
    response = client.get(path + "?limit=1")
    assert response.status_code == 200
    assert "hidden" not in response.text
    result = response.json()
    assert result["total"] == 2 and result["next_skip"] == 1
    assert result["session_summaries"] == 1 and result["errors"] == 1
    assert result["client_retries"] == 1 and result["upstream_retries"] == 2
    (request,) = result["requests"]
    assert request["credential_reference"] == "cred-" + "a" * 20
    assert request["gateway_request_id"] == "b" * 32
    assert request["transport_attempts"] == 3
    assert request["store"] is False
    assert request["endpoint_host"] == "openrouter.ai"
    assert request["strict"] is True and request["managed"] is False
    assert (
        request["model"] == "model-2" and request["requested_model"] == "example/model"
    )
    assert request["upstream_provider"] == "Example Cloud"
    assert request["upstream_request_id"] == "gen-001"
    assert request["gateway_attempt"] == 3 and request["is_retry"]
    assert request["preferences"] == {
        "zdr": True,
        "order": ["example"],
        "allow_fallbacks": False,
    }
    page = client.get(path + "?limit=1&skip=1")
    assert "hidden" not in page.text
    assert page.json()["next_skip"] is None
    (summary,) = page.json()["requests"]
    assert summary["purpose"] == "session_summary"
    assert summary["credential_reference"] is None and summary["preferences"] is None
    assert summary["endpoint_host"] is None and summary["upstream_retries"] is None


def test_legacy_or_untrusted_metadata_is_not_routing_evidence() -> None:
    """Never infer strict mode, a fallback, or credentials from old settings."""
    from preloop.services.execution_routing_receipt import public_request

    row = {
        "id": "request",
        "timestamp": datetime.now(UTC),
        "purpose": "private text",
        "model_alias": "example",
        "provider_name": "example",
        "status_code": 200,
        "is_retry": True,
        "upstream_retries": None,
        "gateway_attempt": True,
        "snapshot": None,
        "requested_model": "https://private.example.com",
        "model": ["private"],
        "upstream_provider": {"name": "private"},
        "upstream_request_id": "sk-private",
        "preferences": {"only": ["private"]},
    }
    legacy = public_request(row)
    assert legacy["transport_attempts"] is None and legacy["gateway_request_id"] is None
    assert legacy["store"] is None
    assert public_request({**row, "store": "false"})["store"] is None
    assert public_request({**row, "store": True})["store"] is True
    assert legacy["strict"] is None and legacy["managed"] is None
    assert legacy["gateway_attempt"] is None and legacy["preferences"] is None
    assert "private" not in str(legacy)
    strict = {**row, "snapshot": {"strict": True}}
    assert public_request(strict)["transport_attempts"] is None
    assert (
        public_request({**strict, "transport_attempts": 0})["transport_attempts"] == 0
    )
    for invalid in (False, True, -1, "0", 1.0, 10**9):
        assert (
            public_request({**strict, "transport_attempts": invalid})[
                "transport_attempts"
            ]
            is None
        )
    assert (
        public_request({**row, "transport_attempts": 1})["transport_attempts"] is None
    )
    assert (
        public_request({**row, "gateway_request_id": "invalid"})["gateway_request_id"]
        is None
    )
    account = public_request(
        {
            **row,
            "snapshot": {
                "managed": False,
                "strict": "true",
                "host": "private@host.com",
            },
            "preferences": {"order": ["sk-private"], "allow_fallbacks": True},
        }
    )
    assert account["strict"] is None and account["preferences"] is None
    assert "private" not in str(account)


def test_strict_dispatches_reach_receipt(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Exercise the gateway usage writer through to the public receipt."""
    from preloop.models.crud import crud_ai_model, crud_api_key
    from preloop.services.model_gateway_auth import ModelGatewayAuthContext
    from preloop.services.openai_gateway import OpenAIGatewayService
    from preloop.services.review_privacy import StrictDispatches

    run = _create_execution(db_session, _create_flow(db_session, test_user))
    model = crud_ai_model.create_with_account(
        db=db_session,
        obj_in={
            "name": "Dispatch test",
            "provider_name": "openrouter",
            "model_identifier": "example/model",
            "api_key": "synthetic",
        },
        account_id=test_user.account_id,
    )
    key, _ = crud_api_key.create_runtime_key(
        db_session,
        name="Dispatch test",
        account_id=test_user.account_id,
        user_id=test_user.id,
        context_data={"flow_execution_id": str(run.id), "zdr_route": "synthetic"},
    )
    service = OpenAIGatewayService(
        db_session, ModelGatewayAuthContext(token="test", user=test_user, api_key=key)
    )
    service._begin_request_accounting()
    service._strict_dispatches = StrictDispatches(run.id, service._gateway_request_id)
    service._strict_dispatches.record()
    service._strict_dispatches.record()
    service._record_gateway_request_inner(
        endpoint="/openai/v1/responses",
        method="POST",
        status_code=502,
        duration=0.5,
        ai_model=model,
        requested_model="example/model",
        response_payload=None,
        upstream_response=None,
        endpoint_kind="responses",
    )
    response = client.get(f"/api/v1/flows/executions/{run.id}/routing-receipt")
    assert response.status_code == 200
    (request,) = response.json()["requests"]
    assert request["gateway_request_id"] == service._gateway_request_id
    assert request["transport_attempts"] == 2


def test_gateway_export_correlates_private_review(
    db_session: Session, test_user: models.User
) -> None:
    """A local reviewer without a flow can use the existing account export."""
    import csv
    import io
    import json
    from datetime import timedelta

    from preloop.services.gateway_usage_export import gateway_usage_csv

    start = datetime.now(UTC) - timedelta(minutes=1)
    crud_api_usage.log_gateway_request(
        db_session,
        endpoint="/openai/v1/private-review/responses",
        method="POST",
        account_id=str(test_user.account_id),
        model_alias="example/model",
        provider_name="openai-codex",
        duration=1,
        status_code=200,
        meta_data={
            "route_snapshot": {
                "credential_ref": "cred-" + "a" * 20,
                "private_review": True,
            },
            "gateway_request_id": "b" * 32,
            "transport_attempts": 2,
            "upstream_parameters": {"store": False, "input": "hidden"},
        },
    )
    rows = crud_api_usage.export_gateway_rows(
        db_session,
        account_id=test_user.account_id,
        start=start,
        end=datetime.now(UTC) + timedelta(seconds=1),
        limit=10,
    )
    content = gateway_usage_csv(rows)
    assert "hidden" not in content
    (request,) = csv.DictReader(io.StringIO(content))
    assert request["private_review"] == "True"
    assert request["transport_attempts"] == "2"
    assert request["credential_reference"] == "cred-" + "a" * 20
    assert request["gateway_request_id"] == "b" * 32
    assert json.loads(request["upstream_parameters"])["store"] is False


def test_private_refusal_usage(db_session: Session, test_user: models.User) -> None:
    """An authenticated refusal has a receipt without an inferred destination."""
    from datetime import timedelta

    from preloop.services.model_gateway_auth import ModelGatewayAuthContext
    from preloop.services.openai_gateway import OpenAIGatewayService

    start = datetime.now(UTC) - timedelta(minutes=1)
    service = OpenAIGatewayService(
        db_session, ModelGatewayAuthContext(token="fixture", user=test_user)
    )
    request_id = service.record_private_review_refusal()
    (row,) = crud_api_usage.export_gateway_rows(
        db_session,
        account_id=test_user.account_id,
        start=start,
        end=datetime.now(UTC) + timedelta(seconds=1),
        limit=10,
    )
    assert row["gateway_request_id"] == request_id
    assert row["status_code"] == 403
    assert row["private_review"] is True
    assert row["transport_attempts"] == 0
    assert row["credential_reference"] is None
    assert row["upstream_parameters"] is None
