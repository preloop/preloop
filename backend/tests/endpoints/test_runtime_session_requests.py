"""Tests for the unified per-request runtime-session timeline endpoint."""

from datetime import UTC, datetime, timedelta
from unittest.mock import patch

from preloop.models.crud import (
    crud_ai_model,
    crud_api_key,
    crud_api_usage,
    crud_runtime_session,
)
from preloop.models.models.api_usage import ApiUsage
from preloop.services.model_gateway_auth import ModelGatewayAuthContext
from preloop.services.openai_gateway import OpenAIGatewayService
from preloop.services.session_summary_queue import get_session_summary_queue


def _make_session(db_session, account_id):
    """Create a runtime session for the given account."""
    session = crud_runtime_session.upsert_by_source(
        db_session,
        account_id=account_id,
        session_source_type="claude_code",
        session_source_id="workspace-requests",
        runtime_principal_type="managed_agents",
        runtime_principal_id="agent-xyz",
        runtime_principal_name="Requests Workspace",
        last_activity_at=datetime.now(UTC),
    )
    db_session.commit()
    return session


def _log_request(
    db_session,
    *,
    account_id,
    runtime_session_id,
    status_code,
    total_tokens,
    estimated_cost,
    when,
    meta_data=None,
):
    """Insert a single gateway ApiUsage row for a session."""
    return crud_api_usage.log_gateway_request(
        db_session,
        endpoint="/v1/chat/completions",
        method="POST",
        status_code=status_code,
        duration=0.5,
        account_id=str(account_id),
        runtime_session_id=str(runtime_session_id),
        model_alias="gpt-4o",
        provider_name="openai",
        prompt_tokens=total_tokens // 2,
        completion_tokens=total_tokens - total_tokens // 2,
        total_tokens=total_tokens,
        estimated_cost=estimated_cost,
        meta_data=meta_data,
    )


def test_runtime_session_requests_returns_per_request_rows(
    client, db_session, test_user
):
    """The endpoint should return per-request rows with tokens, cost and tools."""
    session = _make_session(db_session, test_user.account_id)
    now = datetime.now(UTC)

    _log_request(
        db_session,
        account_id=test_user.account_id,
        runtime_session_id=session.id,
        status_code=200,
        total_tokens=1000,
        estimated_cost=0.02,
        when=now,
        meta_data={
            "finish_reason": "stop",
            "tools_meta": [
                {
                    "name": "search_issues",
                    "source": "github",
                    "schema_tokens_estimate": 120,
                    "stripped": False,
                },
                {
                    "name": "create_pr",
                    "source": "github",
                    "schema_tokens_estimate": 80,
                    "stripped": True,
                },
            ],
        },
    )
    _log_request(
        db_session,
        account_id=test_user.account_id,
        runtime_session_id=session.id,
        status_code=500,
        total_tokens=200,
        estimated_cost=0.0,
        when=now + timedelta(seconds=5),
    )
    db_session.commit()

    response = client.get(f"/api/v1/runtime-sessions/{session.id}/requests")
    assert response.status_code == 200
    body = response.json()

    assert body["total"] == 2
    assert body["failed_count"] == 1
    assert len(body["items"]) == 2

    first = body["items"][0]
    assert first["total_tokens"] == 1000
    assert first["estimated_cost"] == 0.02
    assert first["status_code"] == 200
    assert first["is_error"] is False
    assert first["finish_reason"] == "stop"
    assert len(first["tools"]) == 2
    assert first["tools_total_schema_tokens"] == 200
    tool_names = {tool["name"] for tool in first["tools"]}
    assert tool_names == {"search_issues", "create_pr"}
    stripped = {tool["name"]: tool["stripped"] for tool in first["tools"]}
    assert stripped["create_pr"] is True

    second = body["items"][1]
    assert second["status_code"] == 500
    assert second["is_error"] is True


def test_runtime_session_requests_failed_only_filter(client, db_session, test_user):
    """The failed_only filter should restrict to status_code >= 400 rows."""
    session = _make_session(db_session, test_user.account_id)
    now = datetime.now(UTC)
    _log_request(
        db_session,
        account_id=test_user.account_id,
        runtime_session_id=session.id,
        status_code=200,
        total_tokens=500,
        estimated_cost=0.01,
        when=now,
    )
    _log_request(
        db_session,
        account_id=test_user.account_id,
        runtime_session_id=session.id,
        status_code=429,
        total_tokens=10,
        estimated_cost=0.0,
        when=now + timedelta(seconds=1),
    )
    db_session.commit()

    response = client.get(
        f"/api/v1/runtime-sessions/{session.id}/requests?failed_only=true"
    )
    assert response.status_code == 200
    body = response.json()
    assert body["total"] == 1
    assert body["failed_count"] == 1
    assert len(body["items"]) == 1
    assert body["items"][0]["status_code"] == 429


def test_runtime_session_requests_event_ids_filter(client, db_session, test_user):
    """Passing event_ids should restrict the result to those ApiUsage rows."""
    session = _make_session(db_session, test_user.account_id)
    now = datetime.now(UTC)
    row_a = _log_request(
        db_session,
        account_id=test_user.account_id,
        runtime_session_id=session.id,
        status_code=200,
        total_tokens=500,
        estimated_cost=0.01,
        when=now,
    )
    _log_request(
        db_session,
        account_id=test_user.account_id,
        runtime_session_id=session.id,
        status_code=200,
        total_tokens=600,
        estimated_cost=0.02,
        when=now + timedelta(seconds=1),
    )
    db_session.commit()

    response = client.get(
        f"/api/v1/runtime-sessions/{session.id}/requests?event_ids={row_a.id}"
    )
    assert response.status_code == 200
    body = response.json()
    assert body["total"] == 1
    assert body["items"][0]["id"] == str(row_a.id)


def test_runtime_session_requests_unknown_session_returns_404(client):
    """Unknown session ids should return 404."""
    response = client.get(
        "/api/v1/runtime-sessions/00000000-0000-0000-0000-000000000000/requests"
    )
    assert response.status_code == 404


def test_runtime_session_requests_expose_error_class(client, db_session, test_user):
    """Failed rows must carry ``error_class`` so the console can explain them.

    ``ApiUsage.error_class`` is recorded for every gateway failure but was not
    serialized anywhere, so a request killed by a proxy read-timeout
    (``stream_abandoned``) was indistinguishable in the UI from a user who
    simply cancelled a stream (``client_cancelled``) — both are status 499.
    """
    session = _make_session(db_session, test_user.account_id)

    crud_api_usage.log_gateway_request(
        db_session,
        endpoint="/gemini/v1beta/models/test:streamGenerateContent",
        method="POST",
        status_code=499,
        duration=60.0,
        account_id=str(test_user.account_id),
        runtime_session_id=str(session.id),
        model_alias="test-model",
        provider_name="openai",
        error_class="stream_abandoned",
        meta_data={"error_detail": "client was gone before the first chunk"},
    )

    response = client.get(
        f"/api/v1/runtime-sessions/{session.id}/requests?failed_only=true"
    )

    assert response.status_code == 200
    items = response.json()["items"]
    assert len(items) == 1
    assert items[0]["status_code"] == 499
    assert items[0]["is_error"] is True
    assert items[0]["error_class"] == "stream_abandoned"


def _log_cache_request(
    db_session,
    *,
    account_id,
    runtime_session_id,
    prompt_tokens,
    cache_read_tokens=None,
    cache_creation_tokens=None,
    model_alias="anthropic/claude-sonnet-4",
    provider_name="anthropic",
    meta_data=None,
):
    """Insert a gateway row carrying an explicit prompt-cache split."""
    return crud_api_usage.log_gateway_request(
        db_session,
        endpoint="/v1/messages",
        method="POST",
        status_code=200,
        duration=0.5,
        account_id=str(account_id),
        runtime_session_id=str(runtime_session_id),
        model_alias=model_alias,
        provider_name=provider_name,
        prompt_tokens=prompt_tokens,
        completion_tokens=100,
        total_tokens=prompt_tokens + 100,
        cache_read_tokens=cache_read_tokens,
        cache_creation_tokens=cache_creation_tokens,
        estimated_cost=0.01,
        usage_source="provider",
        meta_data=meta_data,
    )


def test_runtime_session_requests_expose_per_call_cache_split(
    client, db_session, test_user
):
    """Each request item should carry read/write/derived-miss cache tokens."""
    session = _make_session(db_session, test_user.account_id)
    _log_cache_request(
        db_session,
        account_id=test_user.account_id,
        runtime_session_id=session.id,
        prompt_tokens=10_000,
        cache_read_tokens=7_000,
        cache_creation_tokens=2_000,
    )
    db_session.commit()

    response = client.get(f"/api/v1/runtime-sessions/{session.id}/requests")
    assert response.status_code == 200
    cache = response.json()["items"][0]["cache"]
    assert cache["cache_read_tokens"] == 7_000
    assert cache["cache_creation_tokens"] == 2_000
    assert cache["cache_miss_tokens"] == 1_000
    assert cache["cache_miss_source"] == "derived"
    assert cache["has_cache_data"] is True
    assert cache["usage_source"] == "provider"


def test_runtime_session_requests_absent_cache_is_null_not_zero(
    client, db_session, test_user
):
    """A provider that reports no cache split must serialize to null, not 0."""
    session = _make_session(db_session, test_user.account_id)
    _log_request(
        db_session,
        account_id=test_user.account_id,
        runtime_session_id=session.id,
        status_code=200,
        total_tokens=1000,
        estimated_cost=0.02,
        when=datetime.now(UTC),
    )
    db_session.commit()

    response = client.get(f"/api/v1/runtime-sessions/{session.id}/requests")
    assert response.status_code == 200
    cache = response.json()["items"][0]["cache"]
    assert cache["cache_read_tokens"] is None
    assert cache["cache_creation_tokens"] is None
    assert cache["cache_miss_tokens"] is None
    assert cache["has_cache_data"] is False


def test_runtime_session_requests_promote_deepseek_reported_miss(
    client, db_session, test_user
):
    """DeepSeek's prompt_cache_miss_tokens should surface as a reported miss."""
    session = _make_session(db_session, test_user.account_id)
    _log_cache_request(
        db_session,
        account_id=test_user.account_id,
        runtime_session_id=session.id,
        prompt_tokens=1_500,
        cache_read_tokens=1_280,
        model_alias="deepseek/deepseek-chat",
        provider_name="deepseek",
        meta_data={
            "usage_details": {
                "prompt_cache_hit_tokens": 1_280,
                "prompt_cache_miss_tokens": 220,
            }
        },
    )
    db_session.commit()

    response = client.get(f"/api/v1/runtime-sessions/{session.id}/requests")
    assert response.status_code == 200
    cache = response.json()["items"][0]["cache"]
    assert cache["cache_miss_tokens"] == 220
    assert cache["cache_miss_source"] == "reported"


def test_runtime_session_requests_cache_summary_spans_whole_session(
    client, db_session, test_user
):
    """The rollup must cover all requests, not just the returned page."""
    session = _make_session(db_session, test_user.account_id)
    for _ in range(3):
        _log_cache_request(
            db_session,
            account_id=test_user.account_id,
            runtime_session_id=session.id,
            prompt_tokens=1_000,
            cache_read_tokens=800,
            cache_creation_tokens=100,
        )
    # One blind row: no provider cache split at all.
    _log_request(
        db_session,
        account_id=test_user.account_id,
        runtime_session_id=session.id,
        status_code=200,
        total_tokens=4_000,
        estimated_cost=0.02,
        when=datetime.now(UTC),
    )
    db_session.commit()

    response = client.get(f"/api/v1/runtime-sessions/{session.id}/requests?limit=1")
    assert response.status_code == 200
    body = response.json()
    assert len(body["items"]) == 1

    summary = body["cache_summary"]
    assert summary["requests_total"] == 4
    assert summary["requests_with_cache_data"] == 3
    assert summary["requests_without_cache_data"] == 1
    assert summary["cached_prompt_tokens"] == 2_400
    assert summary["uncached_prompt_tokens"] == 300
    assert summary["cache_write_tokens"] == 300
    assert summary["cache_hit_ratio"] == 0.8889
    assert summary["uncovered_prompt_tokens"] == 2_000


def test_runtime_session_cache_summary_omits_savings_without_exact_prices(
    client, db_session, test_user
):
    """No catalog cache price means no dollar figure, with a stated reason."""
    session = _make_session(db_session, test_user.account_id)
    _log_cache_request(
        db_session,
        account_id=test_user.account_id,
        runtime_session_id=session.id,
        prompt_tokens=1_000,
        cache_read_tokens=900,
        model_alias="totally-unknown-model-xyz",
        provider_name="custom",
    )
    db_session.commit()

    response = client.get(f"/api/v1/runtime-sessions/{session.id}/requests")
    assert response.status_code == 200
    summary = response.json()["cache_summary"]
    assert summary["estimated_cache_savings_usd"] is None
    assert summary["savings_omitted_reason"] == "no_catalog_cache_price"


def test_runtime_session_cache_summary_excludes_replay_validation_rows(
    client, db_session, test_user
):
    """Replay-validation traffic must not inflate the cache rollup."""
    session = _make_session(db_session, test_user.account_id)
    _log_cache_request(
        db_session,
        account_id=test_user.account_id,
        runtime_session_id=session.id,
        prompt_tokens=1_000,
        cache_read_tokens=800,
    )
    # A Preloop-driven replay-validation re-execution of the same call.
    _log_cache_request(
        db_session,
        account_id=test_user.account_id,
        runtime_session_id=session.id,
        prompt_tokens=1_000,
        cache_read_tokens=800,
        meta_data={"purpose": "replay_validation"},
    )
    db_session.commit()

    response = client.get(f"/api/v1/runtime-sessions/{session.id}/requests")
    assert response.status_code == 200
    summary = response.json()["cache_summary"]
    assert summary["requests_total"] == 1
    assert summary["cached_prompt_tokens"] == 800


def test_runtime_session_cache_summary_exposes_per_model_groups(
    client, db_session, test_user
):
    """The per-model breakdown must reach the API response."""
    session = _make_session(db_session, test_user.account_id)
    _log_cache_request(
        db_session,
        account_id=test_user.account_id,
        runtime_session_id=session.id,
        prompt_tokens=1_000,
        cache_read_tokens=800,
        cache_creation_tokens=100,
    )
    _log_cache_request(
        db_session,
        account_id=test_user.account_id,
        runtime_session_id=session.id,
        prompt_tokens=2_000,
        cache_read_tokens=1_500,
        model_alias="gpt-4o",
        provider_name="openai",
    )
    db_session.commit()

    response = client.get(f"/api/v1/runtime-sessions/{session.id}/requests")
    assert response.status_code == 200
    summary = response.json()["cache_summary"]
    models = {entry["model_alias"]: entry for entry in summary["models"]}
    assert set(models) == {"anthropic/claude-sonnet-4", "gpt-4o"}
    assert models["anthropic/claude-sonnet-4"]["cache_read_tokens"] == 800
    assert models["anthropic/claude-sonnet-4"]["write_reported"] is True
    assert models["gpt-4o"]["cache_read_tokens"] == 1_500
    assert models["gpt-4o"]["write_reported"] is False


def test_plain_key_session_lists_requests_as_api_key(client, db_session, test_user):
    """A plain-key opt-in session lists its gateway rows as api_key traffic."""
    crud_ai_model.create_with_account(
        db=db_session,
        obj_in={
            "name": "Gateway Model",
            "provider_name": "openai",
            "model_identifier": "gpt-5",
            "api_key": "provider-secret",
            "meta_data": {
                "gateway": {
                    "enabled": True,
                    "model_alias": "openai/gpt-5",
                    "provider_adapter": "preloop",
                }
            },
            "is_default": True,
        },
        account_id=test_user.account_id,
    )
    api_key, _token = crud_api_key.create_runtime_key(
        db_session,
        name="Console key",
        account_id=test_user.account_id,
        user_id=test_user.id,
        context_data={},
    )
    service = OpenAIGatewayService(
        db_session,
        ModelGatewayAuthContext(token="t", user=test_user, api_key=api_key),
        client_session_id="listed-conv",
    )
    with patch(
        "preloop.services.openai_gateway.litellm.completion",
        return_value={
            "id": "chatcmpl_listed",
            "created": 1710000000,
            "choices": [
                {
                    "message": {"role": "assistant", "content": "ok"},
                    "finish_reason": "stop",
                }
            ],
            "usage": {"prompt_tokens": 4, "completion_tokens": 2, "total_tokens": 6},
        },
    ):
        service.create_chat_completion(
            {
                "model": "openai/gpt-5",
                "messages": [{"role": "user", "content": "Hello"}],
            }
        )
        get_session_summary_queue().drain()
    db_session.commit()

    usage = (
        db_session.query(ApiUsage)
        .filter(
            ApiUsage.api_key_id == api_key.id, ApiUsage.endpoint != "session-summary"
        )
        .one()
    )
    assert usage.auth_subject_type == "api_key"
    assert usage.runtime_session_id is not None

    response = client.get(
        f"/api/v1/runtime-sessions/{usage.runtime_session_id}/requests"
    )
    assert response.status_code == 200
    body = response.json()
    # The first call's session summary is its own row on the same session.
    assert body["total"] == 2
    items = {item["id"]: item for item in body["items"]}
    assert items[str(usage.id)]["total_tokens"] == 6

    detail = client.get(f"/api/v1/runtime-sessions/{usage.runtime_session_id}")
    assert detail.status_code == 200
    session = detail.json()["session"]
    assert session["runtime_principal_type"] == "api_key"
    assert session["runtime_principal_id"] == str(api_key.id)
    assert session["session_source_type"] == "api_key"


def test_runtime_session_requests_carry_the_api_equivalent_estimate(
    client, db_session, test_user
):
    """Subscription rows show $0 spend and keep their estimate apart (#2592)."""
    session = _make_session(db_session, test_user.account_id)
    now = datetime.now(UTC)
    for equivalent in (0.25, 0.5, None):
        meta = {"api_equivalent_cost": equivalent} if equivalent is not None else {}
        crud_api_usage.log_gateway_request(
            db_session,
            endpoint="/anthropic/v1/messages",
            method="POST",
            status_code=200,
            duration=0.5,
            account_id=str(test_user.account_id),
            runtime_session_id=str(session.id),
            model_alias="anthropic/example-model",
            provider_name="anthropic",
            prompt_tokens=100,
            completion_tokens=10,
            total_tokens=110,
            estimated_cost=0.0,
            cost_source="subscription",
            meta_data=meta,
        )
    _log_request(
        db_session,
        account_id=test_user.account_id,
        runtime_session_id=session.id,
        status_code=200,
        total_tokens=100,
        estimated_cost=0.02,
        when=now,
        meta_data={"api_equivalent_cost": 9.0},
    )
    db_session.commit()

    body = client.get(f"/api/v1/runtime-sessions/{session.id}/requests").json()

    equivalents = sorted(
        (item["api_equivalent_cost"] for item in body["items"]),
        key=lambda value: (value is None, value),
    )
    # The metered row's stray field is ignored: only subscription rows carry it.
    assert equivalents == [0.25, 0.5, None, None]
    assert all(
        item["estimated_cost"] == 0.0
        for item in body["items"]
        if item["api_equivalent_cost"] is not None
    )
    usage = body["subscription_usage"]
    assert usage["request_count"] == 3
    assert usage["covered_requests"] == 2
    assert usage["api_equivalent_cost"] == 0.75
    assert usage["api_equivalent_cost_is_estimate"] is True


def test_runtime_session_requests_without_subscription_traffic_have_no_estimate(
    client, db_session, test_user
):
    """A metered-only session reports no subscription block."""
    session = _make_session(db_session, test_user.account_id)
    _log_request(
        db_session,
        account_id=test_user.account_id,
        runtime_session_id=session.id,
        status_code=200,
        total_tokens=100,
        estimated_cost=0.02,
        when=datetime.now(UTC),
    )
    db_session.commit()

    body = client.get(f"/api/v1/runtime-sessions/{session.id}/requests").json()

    assert body["subscription_usage"] is None
    assert body["items"][0]["api_equivalent_cost"] is None
