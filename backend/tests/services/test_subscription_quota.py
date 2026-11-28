"""Subscription quota windows: header parsing, storage and the gateway hook."""

import json
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

import pytest

from preloop.models import models
from preloop.models.crud import crud_ai_model, crud_subscription_quota
from preloop.services import subscription_quota
from preloop.services.model_gateway_auth import ModelGatewayAuthContext
from preloop.services.openai_gateway import OpenAIGatewayService
from preloop.services.rate_limit_telemetry import parse_rate_limit_headers

# Recorded shape of a Claude subscription response (values are synthetic).
ANTHROPIC_HEADERS = {
    "anthropic-ratelimit-unified-status": "allowed_warning",
    "anthropic-ratelimit-unified-reset": "1795957200",
    "anthropic-ratelimit-unified-representative-claim": "seven_day",
    "anthropic-ratelimit-unified-overage-status": "rejected",
    "anthropic-ratelimit-unified-5h-utilization": "0.12",
    "anthropic-ratelimit-unified-5h-reset": "1795400000",
    "anthropic-ratelimit-unified-5h-status": "allowed",
    "anthropic-ratelimit-unified-7d-utilization": "0.83",
    "anthropic-ratelimit-unified-7d-reset": "1795957200",
    "anthropic-ratelimit-unified-7d-status": "allowed_warning",
    "anthropic-ratelimit-unified-7d-surpassed-threshold": "0.75",
    "anthropic-ratelimit-unified-7d_oi-utilization": "0.4",
    "anthropic-ratelimit-unified-7d_oi-reset": "1795957200",
    "content-type": "application/json",
}

CODEX_HEADERS = {
    "x-codex-primary-used-percent": "37.5",
    "x-codex-primary-window-minutes": "300",
    "x-codex-primary-reset-after-seconds": "600",
    "x-codex-secondary-used-percent": "64",
    "x-codex-secondary-window-minutes": "10080",
    "x-codex-secondary-reset-at": "1795957200",
    "x-codex-turn-state": "opaque",
}


@pytest.fixture(autouse=True)
def _reset_throttle():
    subscription_quota.reset_write_cache()
    yield
    subscription_quota.reset_write_cache()


def test_parses_anthropic_unified_windows():
    obs = subscription_quota.parse_quota_headers(ANTHROPIC_HEADERS)
    assert obs is not None
    assert obs.provider == "anthropic"
    assert obs.status == "allowed_warning"
    assert [w["key"] for w in obs.windows] == ["5h", "7d", "7d_oi"]
    five, week, other = obs.windows
    assert five["label"] == "5-hour" and five["used_percent"] == 12.0
    assert five["resets_at"] == "2026-11-23T02:13:20+00:00"
    assert week["label"] == "Weekly" and week["used_percent"] == 83.0
    assert week["status"] == "allowed_warning"
    # An unknown window keeps its key as the label instead of a guess.
    assert other["label"] == "7d_oi" and other["used_percent"] == 40.0
    assert obs.details["representative_claim"] == "seven_day"
    assert obs.details["overage_status"] == "rejected"


def test_parses_codex_primary_and_secondary_windows():
    now = datetime(2026, 11, 28, 12, 0, tzinfo=timezone.utc)
    obs = subscription_quota.parse_quota_headers(CODEX_HEADERS, now=now)
    assert obs is not None
    assert obs.provider == "openai-codex"
    primary, secondary = obs.windows
    assert primary["label"] == "5-hour" and primary["used_percent"] == 37.5
    assert primary["resets_at"] == (now + timedelta(seconds=600)).isoformat()
    assert secondary["label"] == "Weekly" and secondary["used_percent"] == 64.0
    assert secondary["resets_at"] == "2026-11-29T13:00:00+00:00"


@pytest.mark.parametrize(
    "headers",
    [
        None,
        {},
        {"anthropic-ratelimit-requests-remaining": "4"},
        {"x-codex-primary-used-percent": "not-a-number"},
    ],
)
def test_no_quota_headers_yields_nothing(headers):
    obs = subscription_quota.parse_quota_headers(headers)
    assert obs is None or obs.windows == []


def test_raw_capture_keeps_codex_window_headers_but_not_turn_state():
    snapshot = parse_rate_limit_headers(CODEX_HEADERS)
    assert snapshot is not None
    assert "x-codex-primary-used-percent" in snapshot.raw
    assert "x-codex-turn-state" not in snapshot.raw


def test_unchanged_observation_is_throttled_changed_is_not():
    obs = subscription_quota.parse_quota_headers(ANTHROPIC_HEADERS)
    assert subscription_quota.should_record("s1", obs)
    assert not subscription_quota.should_record("s1", obs)
    assert subscription_quota.should_record("s2", obs)
    changed = subscription_quota.parse_quota_headers(
        {**ANTHROPIC_HEADERS, "anthropic-ratelimit-unified-7d-utilization": "0.84"}
    )
    assert subscription_quota.should_record("s1", changed)


def _secret(db_session, account_id, credential_type="oauth_anthropic_claude_code"):
    secret = models.SecretReference(
        account_id=account_id,
        name="Subscription login",
        backend_type="local_encrypted",
        secret_kind="ai_model_credentials",
        encrypted_value="x",
        status="active",
        meta_data={"credential_type": credential_type},
    )
    db_session.add(secret)
    db_session.flush()
    return secret


def _model(db_session, account_id, secret, name="Claude Code Opus"):
    model = crud_ai_model.create_with_account(
        db=db_session,
        obj_in={
            "name": name,
            "provider_name": "anthropic",
            "model_identifier": "claude-sonnet-4-5",
            "meta_data": {
                "gateway": {
                    "enabled": True,
                    "model_alias": f"anthropic/{name}",
                    "provider_adapter": "preloop",
                }
            },
        },
        account_id=account_id,
    )
    model.credentials_secret_id = secret.id
    db_session.flush()
    return model


def test_record_keeps_newest_observation(db_session, test_user):
    secret = _secret(db_session, test_user.account_id)
    now = datetime.now(timezone.utc)
    common = {
        "account_id": test_user.account_id,
        "secret_reference_id": secret.id,
        "provider": "anthropic",
        "source": "gateway_headers",
        "status": None,
        "details": None,
    }
    crud_subscription_quota.record_observation(
        db_session,
        windows=[{"key": "7d", "label": "Weekly", "used_percent": 50.0}],
        observed_at=now,
        **common,
    )
    # A slower concurrent request that finished later with an older reading.
    crud_subscription_quota.record_observation(
        db_session,
        windows=[{"key": "7d", "label": "Weekly", "used_percent": 10.0}],
        observed_at=now - timedelta(seconds=5),
        **common,
    )
    db_session.expire_all()
    row = db_session.query(models.SubscriptionQuota).one()
    assert row.windows[0]["used_percent"] == 50.0


def test_gateway_records_quota_per_credential(db_session, test_user):
    secret = _secret(db_session, test_user.account_id)
    _model(db_session, test_user.account_id, secret)
    _model(db_session, test_user.account_id, secret, name="Claude Code Haiku")
    service = OpenAIGatewayService(
        db_session, ModelGatewayAuthContext(token="t", user=test_user)
    )
    upstream_response = MagicMock()
    upstream_response.status_code = 200
    upstream_response.headers = ANTHROPIC_HEADERS
    upstream_response.json.return_value = {
        "id": "msg_1",
        "type": "message",
        "role": "assistant",
        "model": "claude-sonnet-4-5",
        "content": [{"type": "text", "text": "Hello"}],
        "stop_reason": "end_turn",
        "usage": {"input_tokens": 3, "output_tokens": 2},
    }
    upstream_client = MagicMock()
    upstream_client.post.return_value = upstream_response
    credentials = MagicMock(
        credential_type="oauth_anthropic_claude_code", value="sk-ant-oat01-x"
    )
    with (
        patch("preloop.services.openai_gateway.get_secret_service") as secrets,
        patch(
            "preloop.services.openai_gateway._anthropic_passthrough_http_client",
            return_value=upstream_client,
        ),
    ):
        secrets.return_value.resolve_ai_model_credentials.return_value = credentials
        service.create_message(
            {
                "model": "anthropic/Claude Code Opus",
                "max_tokens": 16,
                "system": [
                    {
                        "type": "text",
                        "text": "You are Claude Code, Anthropic's official CLI "
                        "for Claude.",
                    }
                ],
                "messages": [{"role": "user", "content": "Hi"}],
            }
        )

    entries = crud_subscription_quota.list_subscriptions(
        db_session, account_id=test_user.account_id
    )
    assert len(entries) == 1
    entry = entries[0]
    assert {m.name for m in entry["models"]} == {
        "Claude Code Opus",
        "Claude Code Haiku",
    }
    quota = entry["quota"]
    assert quota is not None
    assert quota.provider == "anthropic"
    assert quota.status == "allowed_warning"
    assert [w["key"] for w in quota.windows] == ["5h", "7d", "7d_oi"]
    assert str(quota.last_user_id) == str(test_user.id)
    json.dumps(quota.windows)  # stored as plain JSON


def test_subscriptions_endpoint_lists_rows_and_provider_notes(
    client, db_session, test_user
):
    secret = _secret(db_session, test_user.account_id)
    _model(db_session, test_user.account_id, secret)
    codex = _secret(db_session, test_user.account_id, "oauth_openai_codex")
    _model(db_session, test_user.account_id, codex, name="Codex CLI")
    crud_subscription_quota.record_observation(
        db_session,
        account_id=test_user.account_id,
        secret_reference_id=secret.id,
        provider="anthropic",
        source="gateway_headers",
        windows=subscription_quota.parse_quota_headers(ANTHROPIC_HEADERS).windows,
        status="allowed_warning",
        details=None,
        observed_at=datetime.now(timezone.utc),
        user_id=test_user.id,
    )
    db_session.flush()

    response = client.get("/api/v1/account/subscriptions")
    assert response.status_code == 200, response.text
    body = response.json()
    by_provider = {row["provider"]: row for row in body["subscriptions"]}
    claude = by_provider["anthropic"]
    assert claude["provider_label"] == "Claude"
    assert claude["quota"]["windows"][1]["used_percent"] == 83.0
    assert claude["quota"]["source"] == "gateway_headers"
    assert by_provider["openai-codex"]["quota"] is None
    notes = {note["provider"]: note for note in body["providers"]}
    assert notes["anthropic"]["subscriptions"] == 1
    assert notes["cursor"]["tracked"] is False
    assert "no API" in notes["cursor"]["note"]
    assert notes["github-copilot"]["tracked"] is False


def test_codex_relative_reset_does_not_defeat_throttle():
    headers = {
        "x-codex-primary-used-percent": "20",
        "x-codex-primary-window-minutes": "300",
        "x-codex-primary-reset-after-seconds": "600",
    }
    first = subscription_quota.parse_quota_headers(
        headers, now=datetime(2026, 11, 28, 12, 0, 0, 100, tzinfo=timezone.utc)
    )
    later = subscription_quota.parse_quota_headers(
        {**headers, "x-codex-primary-reset-after-seconds": "590"},
        now=datetime(2026, 11, 28, 12, 0, 10, 250, tzinfo=timezone.utc),
    )
    assert subscription_quota.should_record("codex", first)
    assert not subscription_quota.should_record("codex", later)


def test_snapshot_carries_header_arrival_time():
    before = datetime.now(timezone.utc)
    snapshot = parse_rate_limit_headers(ANTHROPIC_HEADERS)
    assert snapshot is not None
    assert before <= snapshot.observed_at <= datetime.now(timezone.utc)


def test_older_capture_written_later_does_not_overwrite(db_session, test_user):
    """A long stream's reading, written after a shorter request's, loses."""
    secret = _secret(db_session, test_user.account_id)
    model = _model(db_session, test_user.account_id, secret)
    service = OpenAIGatewayService(
        db_session, ModelGatewayAuthContext(token="t", user=test_user)
    )
    stream_opened = datetime.now(timezone.utc) - timedelta(minutes=3)
    short_request = datetime.now(timezone.utc)
    fresh = {**ANTHROPIC_HEADERS, "anthropic-ratelimit-unified-7d-utilization": "0.9"}
    service._record_subscription_quota(
        model, fresh, observed_at=short_request, agent_name=None
    )
    subscription_quota.reset_write_cache()
    service._record_subscription_quota(
        model, ANTHROPIC_HEADERS, observed_at=stream_opened, agent_name=None
    )
    db_session.expire_all()
    row = db_session.query(models.SubscriptionQuota).one()
    weekly = next(w for w in row.windows if w["key"] == "7d")
    assert weekly["used_percent"] == 90.0
