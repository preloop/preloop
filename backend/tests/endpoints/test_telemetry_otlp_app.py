"""OTLP routing, middleware, API key scope and gateway integration on the full app."""

from __future__ import annotations

import gzip

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from google.protobuf import json_format
from opentelemetry.proto.collector.logs.v1 import logs_service_pb2
from opentelemetry.proto.collector.trace.v1 import trace_service_pb2
from opentelemetry.proto.trace.v1 import trace_pb2
from sqlalchemy.orm import Session

from preloop.api.auth.key_scopes import TELEMETRY_INGEST_SCOPE
from preloop.api.endpoints import telemetry_otlp
from preloop.models import models
from preloop.services import otlp_telemetry as otlp
from preloop.services import rate_limit
from preloop.services.session_summary_queue import get_session_summary_queue
from tests.endpoints.test_telemetry_otlp import (
    JSON,
    LOGS,
    METRICS,
    PB,
    TRACES,
    _api_request,
    _ingest_key as _ingest_key,
    _key,
    _logs_request,
    _metrics_request,
    _otlp_rows,
    _post,
    _reset_rate_limits as _reset_rate_limits,
    _sum_metric,
)


@pytest.mark.parametrize("content_type", [PB, JSON])
def test_logs_export_both_encodings(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    ingest_key: tuple[models.ApiKey, str],
    content_type: str,
) -> None:
    _, token = ingest_key
    response = _post(client, LOGS, token, _logs_request(_api_request()), content_type)

    assert response.status_code == 200
    assert response.headers["content-type"].startswith(content_type)
    assert response.headers["Preloop-Server-Version"]
    if content_type == PB:
        parsed = logs_service_pb2.ExportLogsServiceResponse.FromString(response.content)
    else:
        parsed = json_format.Parse(
            response.content, logs_service_pb2.ExportLogsServiceResponse()
        )
    assert not parsed.HasField("partial_success")
    rows = _otlp_rows(db_session, test_user.account_id)
    assert len(rows) == 1


@pytest.mark.parametrize("content_type", [PB, JSON])
def test_metrics_and_traces_export_both_encodings(
    client: TestClient, ingest_key: tuple[models.ApiKey, str], content_type: str
) -> None:
    _, token = ingest_key
    metrics = _metrics_request(
        _sum_metric(otlp.METRIC_SESSIONS, [(1.0, {"session.id": "s-1"})])
    )
    assert _post(client, METRICS, token, metrics, content_type).status_code == 200

    traces = trace_service_pb2.ExportTraceServiceRequest(
        resource_spans=[
            trace_pb2.ResourceSpans(
                scope_spans=[
                    trace_pb2.ScopeSpans(
                        spans=[
                            trace_pb2.Span(
                                trace_id=b"\x01" * 16,
                                span_id=b"\x02" * 8,
                                name="claude_code.interaction",
                            )
                        ]
                    )
                ]
            )
        ]
    )
    response = _post(client, TRACES, token, traces, content_type)
    assert response.status_code == 200


def test_gzip_and_x_api_key(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    ingest_key: tuple[models.ApiKey, str],
) -> None:
    _, token = ingest_key
    response = _post(
        client,
        LOGS,
        token,
        _logs_request(_api_request()),
        gzip_body=True,
        header="x-api-key",
    )
    assert response.status_code == 200
    assert len(_otlp_rows(db_session, test_user.account_id)) == 1


def test_oversize_and_gzip_bomb_are_413(
    client: TestClient, ingest_key: tuple[models.ApiKey, str]
) -> None:
    _, token = ingest_key
    huge = b"\x00" * (otlp.MAX_BODY_BYTES + 1)
    response = client.post(
        LOGS, content=huge, headers={"Content-Type": PB, "x-api-key": token}
    )
    assert response.status_code == 413
    bomb = gzip.compress(b"\x00" * (otlp.MAX_BODY_BYTES * 4))
    assert len(bomb) < otlp.MAX_BODY_BYTES
    response = client.post(
        LOGS,
        content=bomb,
        headers={"Content-Type": PB, "Content-Encoding": "gzip", "x-api-key": token},
    )
    assert response.status_code == 413


def test_no_key_is_401_and_wrong_scope_is_403(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    response = _post(client, LOGS, None, _logs_request(_api_request()))
    assert response.status_code == 401
    assert _post(client, LOGS, "nope", _logs_request()).status_code == 401
    _, token = _key(db_session, test_user, ["mcp:read"], name="mcp only")
    response = _post(client, LOGS, token, _logs_request(_api_request()))
    assert response.status_code == 403


def test_ingest_only_key_is_refused_on_a_real_rest_route(
    app: FastAPI, client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """The real REST dependency refuses the key (no user override)."""
    from preloop.api.auth import get_current_active_user

    _, token = _key(db_session, test_user, [TELEMETRY_INGEST_SCOPE], name="rest probe")
    app.dependency_overrides.pop(get_current_active_user, None)
    response = client.get(
        "/api/v1/auth/api-keys", headers={"Authorization": f"Bearer {token}"}
    )
    assert response.status_code == 403, response.text
    assert response.json()["detail"]["code"] == "api_key_scope_denied"


def test_creating_an_ingest_key_requires_admin(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from preloop.api.auth import router as auth_router

    monkeypatch.setattr(auth_router, "_is_account_admin", lambda db, user: True)
    response = client.post(
        "/api/v1/auth/api-keys",
        json={"name": "otlp-admin", "scopes": [TELEMETRY_INGEST_SCOPE]},
    )
    assert response.status_code == 201
    assert response.json()["scopes"] == [TELEMETRY_INGEST_SCOPE]

    monkeypatch.setattr(auth_router, "_is_account_admin", lambda db, user: False)
    response = client.post(
        "/api/v1/auth/api-keys",
        json={"name": "otlp-member", "scopes": [TELEMETRY_INGEST_SCOPE]},
    )
    assert response.status_code == 403


def test_gateway_request_records_client_request_id_and_supersedes_otlp_row(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    ingest_key: tuple[models.ApiKey, str],
) -> None:
    """Telemetry first, gateway second: one row, carrying the telemetry."""
    from tests.endpoints.test_anthropic_gateway_trusted_upstream import (
        _identity,
        _model,
        _post as gateway_post,
        _usage,
    )
    from tests.endpoints.test_anthropic_gateway_trusted_upstream import _key as gw_key

    _, token = ingest_key
    _post(
        client,
        LOGS,
        token,
        _logs_request(_api_request("req_e2e", client_request_id="cr-e2e")),
    )
    assert len(_otlp_rows(db_session, test_user.account_id)) == 1

    _model(db_session, test_user.account_id)
    api_key, gateway_token = gw_key(db_session, test_user)
    response = gateway_post(
        client, gateway_token, {**_identity(), "x-client-request-id": "cr-e2e"}
    )
    assert response.status_code == 200

    usage = _usage(db_session, api_key)
    assert usage.meta_data["client_request_id"] == "cr-e2e"
    assert usage.meta_data["telemetry"]["request_id"] == "req_e2e"
    assert _otlp_rows(db_session, test_user.account_id) == []
    # The session summary the gateway records afterwards is its own row.
    assert (
        db_session.query(models.ApiUsage)
        .filter(
            models.ApiUsage.account_id == test_user.account_id,
            models.ApiUsage.endpoint != "session-summary",
        )
        .count()
        == 1
    )


def test_late_telemetry_enriches_the_client_row_not_the_session_summary(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    ingest_key: tuple[models.ApiKey, str],
) -> None:
    """Gateway first, telemetry later: the event lands on the client's row."""
    from tests.endpoints.test_anthropic_gateway_trusted_upstream import (
        _identity,
        _model,
        _post as gateway_post,
        _usage,
    )
    from tests.endpoints.test_anthropic_gateway_trusted_upstream import _key as gw_key

    _, token = ingest_key
    _model(db_session, test_user.account_id)
    api_key, gateway_token = gw_key(db_session, test_user)
    response = gateway_post(
        client, gateway_token, {**_identity(), "x-client-request-id": "cr-late-e2e"}
    )
    assert response.status_code == 200
    get_session_summary_queue().drain()
    summary_row = (
        db_session.query(models.ApiUsage)
        .filter(
            models.ApiUsage.account_id == test_user.account_id,
            models.ApiUsage.endpoint == "session-summary",
        )
        .one()
    )
    assert "client_request_id" not in summary_row.meta_data

    _post(
        client,
        LOGS,
        token,
        _logs_request(_api_request("req_late_e2e", client_request_id="cr-late-e2e")),
    )
    usage = _usage(db_session, api_key)
    db_session.refresh(usage)
    db_session.refresh(summary_row)
    assert usage.meta_data["client_request_id"] == "cr-late-e2e"
    assert usage.meta_data["telemetry"]["request_id"] == "req_late_e2e"
    assert "telemetry" not in summary_row.meta_data


def test_ingest_limit_keeps_the_otlp_envelope(
    client: TestClient,
    ingest_key: tuple[models.ApiKey, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # OTLP exporters parse a google.rpc.Status body, so the refusal keeps that
    # envelope and the Retry-After header rather than the generic 429 body.
    _, token = ingest_key
    # Halfway through a minute the shared limiter returns a 31-second delay.
    monkeypatch.setattr(rate_limit, "_clock", lambda: 1_800_000_030.0)
    monkeypatch.setattr(telemetry_otlp, "RATE_LIMIT_PER_MINUTE", 1)
    assert _post(client, LOGS, token, _logs_request()).status_code == 200
    response = _post(client, LOGS, token, _logs_request())
    assert response.status_code == 429
    assert response.json() == {"code": 429, "message": "Rate limit exceeded"}
    assert response.headers["Retry-After"] == "31"
