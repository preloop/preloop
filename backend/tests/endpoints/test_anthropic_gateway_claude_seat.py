"""Claude seat tokens on the Anthropic gateway (org managed settings delivery).

A Claude organization pushes ``env.ANTHROPIC_BASE_URL`` and a signed
connection header to its seats; each seat then sends its own subscription
OAuth token. Anthropic's profile endpoint and the upstream messages call are
mocked; no network.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from typing import Any
from unittest.mock import MagicMock, patch

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import (
    crud_account,
    crud_ai_model,
    crud_api_key,
    crud_model_price_override,
    provider_seat_quota,
    crud_user,
)
from preloop.models.models.api_usage import ApiUsage
from preloop.models.models.audit_log import AuditLog
from preloop.models.models.claude_org_connection import ClaudeOrgConnection
from preloop.models.models.gateway_subject import GatewaySubject
from preloop.services import claude_profile, subscription_quota
from preloop.services import gateway_claude_seat_auth as seat
from preloop.services.gateway_claude_seat_auth import SeatProfile, SeatProfileCache
from preloop.services.secret_service import ANTHROPIC_CLAUDE_CODE_OAUTH_CREDENTIAL_TYPE
from preloop.services.subject_governance import set_subject_governance
from tests.endpoints.test_anthropic_gateway_trusted_upstream import (
    _LITELLM_MESSAGE,
    ANTHROPIC_VERSION,
    _body,
    _model,
)
from tests.services.test_model_gateway_authorization import (
    _bind_model_to_agent,
    _make_agent,
)

API = "/api/v1/account/claude-org-connections"
ORG = "11111111-2222-4333-8444-555555555555"
OTHER_ORG = "99999999-2222-4333-8444-555555555555"
SEAT_TOKEN = "sk-ant-oat01-test-seat-token"
NATIVE_MODEL = "claude-opus-5-5"
NATIVE_ALIAS = f"anthropic/{NATIVE_MODEL}"
UPSTREAM_MESSAGE = {
    "id": "msg_seat",
    "type": "message",
    "role": "assistant",
    "model": "claude-sonnet-4-5",
    "content": [{"type": "text", "text": "pong"}],
    "stop_reason": "end_turn",
    "usage": {"input_tokens": 3, "output_tokens": 1},
}


@pytest.fixture(autouse=True)
def account_admin(db_session, test_user):
    """The test user is the account's primary user, so an account admin."""
    account = crud_account.get(db_session, id=test_user.account_id)
    account.primary_user_id = test_user.id
    db_session.commit()


class StubProfiles:
    """Fake the profile endpoint at the HTTP boundary."""

    def __init__(self) -> None:
        self.profiles: dict[str, SeatProfile] = {}
        self.calls: list[str] = []

    def __call__(
        self, url: str, *, headers: dict[str, str], timeout: float
    ) -> httpx.Response:
        assert url == "https://api.anthropic.com/api/oauth/profile"
        assert headers["anthropic-beta"] == "oauth-2025-04-20"
        scheme, token = headers["authorization"].split(" ", 1)
        assert scheme == "Bearer"
        self.calls.append(token)
        value = self.profiles.get(token)
        if value is None:
            return httpx.Response(401)
        return httpx.Response(
            200,
            json={
                "account": {"uuid": value.account_uuid, "email": value.email},
                "organization": {"uuid": value.organization_uuid},
            },
        )


@pytest.fixture
def profiles(monkeypatch: pytest.MonkeyPatch) -> StubProfiles:
    stub = StubProfiles()
    monkeypatch.setattr(claude_profile.httpx, "get", stub)
    monkeypatch.setattr(seat, "default_profile_cache", SeatProfileCache())
    return stub


def _connect(
    client: TestClient,
    db_session: Session,
    user: models.User,
    *,
    with_model: bool = True,
    **extra: Any,
) -> dict[str, Any]:
    if with_model:
        _model(db_session, user.account_id)
    payload = {"name": "Example Team", "claude_organization_uuid": ORG, **extra}
    response = client.post(API, json=payload)
    assert response.status_code == 201, response.text
    return response.json()


def _header(connection):
    return seat.connection_header_value(uuid.UUID(connection["id"]))


def _upstream(*, count_tokens: bool = False) -> MagicMock:
    upstream = MagicMock()
    upstream.post.return_value = httpx.Response(
        200, json={"input_tokens": 3} if count_tokens else UPSTREAM_MESSAGE
    )
    return upstream


def _call(
    client: TestClient,
    bearer: str = SEAT_TOKEN,
    connection: dict[str, Any] | None = None,
    body: dict[str, Any] | None = None,
    *,
    path: str = "/anthropic/v1/messages",
    upstream_headers: dict[str, str] | None = None,
    **headers: str,
) -> tuple[httpx.Response, MagicMock, MagicMock]:
    upstream = _upstream(count_tokens=path.endswith("/count_tokens"))
    if upstream_headers:
        upstream.post.return_value.headers.update(upstream_headers)
    if connection is not None:
        headers[seat.CONNECTION_HEADER] = _header(connection)
    with (
        patch(
            "preloop.services.openai_gateway._anthropic_passthrough_http_client",
            return_value=upstream,
        ),
        patch(
            "preloop.services.openai_gateway.litellm.completion",
            return_value=_LITELLM_MESSAGE,
        ) as litellm_call,
    ):
        response = client.post(
            path,
            headers={
                "anthropic-version": ANTHROPIC_VERSION,
                "authorization": f"Bearer {bearer}",
                **headers,
            },
            json=body or _body(),
        )
    return response, upstream, litellm_call


def _usage_for(db_session, api_key_id):
    return (
        db_session.query(ApiUsage)
        .filter(ApiUsage.api_key_id == api_key_id)
        .order_by(ApiUsage.timestamp.desc())
        .first()
    )


# --- No valid connection header: no lookup at all ---------------------------


def test_seat_token_without_connection_header_is_401_and_never_looked_up(
    client, db_session, test_user, profiles
):
    _connect(client, db_session, test_user)

    response, upstream, _ = _call(client)

    assert response.status_code == 401
    assert response.json()["error"]["message"] == "Invalid authentication credentials"
    assert profiles.calls == []
    upstream.post.assert_not_called()


@pytest.mark.parametrize(
    "header", ["not-a-connection", "00000000-0000-4000-8000-000000000001.deadbeef"]
)
def test_forged_connection_header_is_401_and_never_looked_up(
    client, db_session, test_user, profiles, header
):
    _connect(client, db_session, test_user)

    response, upstream, _ = _call(client, **{seat.CONNECTION_HEADER: header})

    assert response.status_code == 401
    assert profiles.calls == []
    upstream.post.assert_not_called()


def test_header_of_deleted_connection_is_401_without_lookup(
    client, db_session, test_user, profiles
):
    connection = _connect(client, db_session, test_user)
    assert client.delete(f"{API}/{connection['id']}").status_code == 204

    response, _, _ = _call(client, connection=connection)

    assert response.status_code == 401
    assert profiles.calls == []


def test_disabled_connection_rejects_seats_without_lookup(
    client, db_session, test_user, profiles
):
    connection = _connect(client, db_session, test_user)
    patched = client.patch(f"{API}/{connection['id']}", json={"enabled": False})
    assert patched.status_code == 200

    response, _, _ = _call(client, connection=connection)

    assert response.status_code == 401
    assert "not connected" in response.json()["error"]["message"]
    assert profiles.calls == []


def test_preloop_key_still_works_with_a_connection(
    client, db_session, test_user, profiles
):
    _connect(client, db_session, test_user)
    api_key, token = crud_api_key.create_runtime_key(
        db_session,
        name="plain",
        account_id=test_user.account_id,
        user_id=test_user.id,
    )

    response, _, _ = _call(client, bearer=token)

    assert response.status_code == 200, response.text
    assert profiles.calls == []
    assert "auth_method" not in _usage_for(db_session, api_key.id).meta_data


# --- Connected organization -------------------------------------------------


def test_connected_seat_is_attributed_and_forwarded_with_its_own_token(
    client, db_session, test_user, profiles
):
    connection = _connect(client, db_session, test_user)
    profiles.profiles[SEAT_TOKEN] = SeatProfile(
        account_uuid="acct-1", email=test_user.email.lower(), organization_uuid=ORG
    )

    response, upstream, litellm_call = _call(
        client, connection=connection, **{"x-claude-code-session-id": "sess-seat-1"}
    )

    assert response.status_code == 200, response.text
    # The request itself never goes through litellm with the account's key
    # (the session summarizer may make its own small call).
    relayed = [{"role": "user", "content": "Hello"}]
    assert all(c.kwargs.get("messages") != relayed for c in litellm_call.call_args_list)
    call = upstream.post.call_args
    assert call.args[0] == "https://api.anthropic.com/v1/messages"
    assert call.kwargs["headers"]["authorization"] == f"Bearer {SEAT_TOKEN}"
    assert "x-api-key" not in call.kwargs["headers"]

    usage = _usage_for(db_session, connection["api_key_id"])
    assert usage is not None
    assert usage.meta_data["auth_method"] == "claude_seat"
    assert usage.meta_data["claude_org_connection_id"] == connection["id"]
    assert usage.meta_data["gateway_subject_email"] == test_user.email.lower()
    assert (usage.prompt_tokens, usage.completion_tokens, usage.total_tokens) == (
        3,
        1,
        4,
    )
    assert usage.cost_source == "subscription"
    subject = db_session.query(GatewaySubject).one()
    assert subject.external_subject == "claude:acct-1"
    assert str(subject.linked_user_id) == str(test_user.id)


@pytest.mark.parametrize("fail_write", [False, True])
def test_forwarded_quota_on_authenticated_request(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    profiles: StubProfiles,
    monkeypatch: pytest.MonkeyPatch,
    fail_write: bool,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """protects: profile-to-window path / fails_when: quota changes proxy result
    or loses the verified seat / no_claim: live provider or worker scheduling.
    """
    connection = _connect(client, db_session, test_user)
    profiles.profiles[SEAT_TOKEN] = SeatProfile("member", "", ORG)

    pending: list[subscription_quota.GatewayQuotaReading] = []

    def submit(bind: Engine, reading: subscription_quota.GatewayQuotaReading) -> None:
        pending.append(reading)

    monkeypatch.setattr(subscription_quota, "submit", submit)
    if fail_write:

        def fail(*args: Any, **kwargs: Any) -> None:
            raise ValueError("fixture failure")

        monkeypatch.setattr(provider_seat_quota, "record", fail)
    response, upstream, _ = _call(
        client,
        connection=connection,
        upstream_headers={
            "anthropic-ratelimit-unified-7d-utilization": "0.61",
        },
    )
    assert (
        response.status_code == 200
        and response.json()["content"] == UPSTREAM_MESSAGE["content"]
    )
    assert (
        upstream.post.call_args.kwargs["headers"]["authorization"]
        == f"Bearer {SEAT_TOKEN}"
    )
    # Run the captured job after the response, using the fixture transaction.
    (reading,) = pending
    assert reading.user_id is None  # The binding key owner is not this member.
    reading.persist(db_session)
    data = client.get("/api/v1/account/subscriptions").json()
    if fail_write:
        assert data["provider_subscriptions"] == []
        assert "Could not record subscription quota" in caplog.text
    else:
        (group,) = data["provider_subscriptions"]
        (seat,) = group["seats"]
        assert group["provider"] == "anthropic" and seat["login_ids"] == []
        assert seat["identity_source"] == "provider_profile"
        assert seat["windows"][0]["used_percent"] == 61


def test_native_seat_model_never_uses_another_agents_binding(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    profiles: StubProfiles,
) -> None:
    connection = _connect(client, db_session, test_user, with_model=False)
    bound = crud_ai_model.create_with_account(
        db=db_session,
        account_id=test_user.account_id,
        obj_in={
            "name": "Agent subscription",
            "provider_name": "anthropic",
            "model_identifier": NATIVE_MODEL,
            "api_endpoint": "https://proxy.example.com",
            "credential_type": ANTHROPIC_CLAUDE_CODE_OAUTH_CREDENTIAL_TYPE,
            "credential_payload": {"access": "synthetic-agent-access"},
            "meta_data": {"gateway": {"enabled": True, "model_alias": NATIVE_ALIAS}},
        },
    )
    agent = _make_agent(db_session, test_user, source_id="example-agent")
    _bind_model_to_agent(db_session, test_user, agent, bound, alias=NATIVE_ALIAS)
    # Even a price override on this agent's row must stay with that row.
    crud_model_price_override.create_for_account(
        db_session,
        account_id=test_user.account_id,
        obj_in={
            "model_alias": NATIVE_ALIAS,
            "ai_model_id": bound.id,
            "request_price": 1.0,
        },
    )
    profiles.profiles[SEAT_TOKEN] = SeatProfile("acct-1", test_user.email, ORG)

    with patch("preloop.services.openai_gateway.get_secret_service") as secrets:
        response, upstream, litellm_call = _call(
            client, connection=connection, body={**_body(), "model": NATIVE_MODEL}
        )
        assert response.status_code == 200, response.text
        url = upstream.post.call_args.args[0]
        request = upstream.post.call_args.kwargs
        assert url == "https://api.anthropic.com/v1/messages"
        assert request["json"]["model"] == NATIVE_MODEL
        assert request["headers"]["authorization"] == f"Bearer {SEAT_TOKEN}"
        assert seat.CONNECTION_HEADER not in request["headers"]
        litellm_call.assert_not_called()
        secrets.return_value.resolve_ai_model_credentials.assert_not_called()

    usage = _usage_for(db_session, connection["api_key_id"])
    assert usage.ai_model_id is None
    assert usage.model_alias == NATIVE_ALIAS
    assert usage.cost_source == "subscription"
    assert usage.estimated_cost == 0
    assert usage.meta_data["gateway_subject_email"] == test_user.email
    assert usage.total_tokens == 4

    denied, upstream, _ = _call(
        client, connection=connection, body={**_body(), "model": str(bound.id)}
    )
    assert denied.status_code == 403
    upstream.post.assert_not_called()

    _, non_seat = crud_api_key.create_runtime_key(
        db_session,
        name="Ordinary key",
        account_id=test_user.account_id,
        user_id=test_user.id,
    )
    for model, expected in ((NATIVE_MODEL, 400), ("claude-unregistered-1", 404)):
        denied, upstream, litellm_call = _call(
            client,
            bearer=non_seat,
            connection=connection,
            body={**_body(), "model": model},
        )
        assert denied.status_code == expected
        upstream.post.assert_not_called()
        litellm_call.assert_not_called()
    assert profiles.calls == [SEAT_TOKEN]


def test_native_seat_model_ignores_non_anthropic_alias_collision(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    profiles: StubProfiles,
) -> None:
    """A different provider's suffix match cannot intercept a native model ID."""
    connection = _connect(client, db_session, test_user, with_model=False)
    bedrock_alias = f"bedrock/{NATIVE_MODEL}"
    crud_ai_model.create_with_account(
        db=db_session,
        account_id=test_user.account_id,
        obj_in={
            "name": "Bedrock Claude",
            "provider_name": "bedrock",
            "model_identifier": f"us.anthropic.{NATIVE_MODEL}",
            "api_key": "synthetic-provider-key",
            "meta_data": {"gateway": {"enabled": True, "model_alias": bedrock_alias}},
        },
    )
    profiles.profiles[SEAT_TOKEN] = SeatProfile("acct-1", test_user.email, ORG)

    for model in (NATIVE_MODEL, NATIVE_ALIAS):
        response, upstream, litellm_call = _call(
            client, connection=connection, body={**_body(), "model": model}
        )
        assert response.status_code == 200, response.text
        assert (
            upstream.post.call_args.args[0] == "https://api.anthropic.com/v1/messages"
        )
        request = upstream.post.call_args.kwargs
        assert request["json"]["model"] == NATIVE_MODEL
        assert request["headers"]["authorization"] == f"Bearer {SEAT_TOKEN}"
        litellm_call.assert_not_called()

    refused, upstream, litellm_call = _call(
        client, connection=connection, body={**_body(), "model": bedrock_alias}
    )
    assert refused.status_code == 400
    upstream.post.assert_not_called()
    litellm_call.assert_not_called()


def test_unregistered_seat_model_meters_and_enforces_subject_budget(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    profiles: StubProfiles,
) -> None:
    connection = _connect(client, db_session, test_user, with_model=False)
    crud_model_price_override.create_for_account(
        db_session,
        account_id=test_user.account_id,
        obj_in={"model_alias": NATIVE_ALIAS, "request_price": 0.01},
    )
    db_session.add(
        models.BudgetPolicy(
            account_id=test_user.account_id,
            subject_type="ai_model",
            model_alias="anthropic/claude-other-1",
            period=models.BudgetPeriod.monthly,
            hard_limit_usd=0.001,
        )
    )
    db_session.commit()
    profiles.profiles[SEAT_TOKEN] = SeatProfile("acct-1", test_user.email, ORG)
    body = {**_body(), "model": f"{NATIVE_MODEL}[1m]"}

    counted, upstream, _ = _call(
        client,
        connection=connection,
        body=body,
        path="/anthropic/v1/messages/count_tokens",
    )
    assert counted.status_code == 200, counted.text
    assert counted.json() == {"input_tokens": 3}
    assert (
        upstream.post.call_args.args[0]
        == "https://api.anthropic.com/v1/messages/count_tokens"
    )
    assert (
        upstream.post.call_args.kwargs["headers"]["authorization"]
        == f"Bearer {SEAT_TOKEN}"
    )
    assert _usage_for(db_session, connection["api_key_id"]) is None

    response, upstream, _ = _call(client, connection=connection, body=body)
    assert response.status_code == 200, response.text
    assert upstream.post.call_args.kwargs["json"]["model"] == body["model"]
    usage = _usage_for(db_session, connection["api_key_id"])
    assert usage.estimated_cost == pytest.approx(0.01)
    assert (usage.prompt_tokens, usage.completion_tokens) == (3, 1)
    subject = db_session.query(GatewaySubject).one()
    db_session.add(
        models.BudgetPolicy(
            account_id=test_user.account_id,
            subject_type="gateway_subject",
            subject_id=subject.id,
            period=models.BudgetPeriod.monthly,
            hard_limit_usd=0.015,
        )
    )
    db_session.commit()

    # Each call costs 0.01 under the override. Only accumulated seat spend
    # puts the second call over the limit.
    denied, upstream, _ = _call(client, connection=connection, body=body)
    assert denied.status_code == 429, denied.text
    assert "gateway_subject monthly hard limit" in denied.json()["error"]["message"]
    assert "current spend $0.01" in denied.json()["error"]["message"]
    upstream.post.assert_not_called()
    row = client.get(API).json()[0]
    assert row["failure_count"] == 1
    assert "budget exceeded" in row["last_error"].lower()


def test_seat_token_is_never_sent_to_a_custom_model_endpoint(
    client, db_session, test_user, profiles
):
    connection = _connect(client, db_session, test_user)
    model = _model(db_session, test_user.account_id, alias="anthropic/custom-1")
    model.api_endpoint = "https://llm-proxy.example.com"
    db_session.commit()
    profiles.profiles[SEAT_TOKEN] = SeatProfile("acct-1", "", ORG)

    response, upstream, _ = _call(
        client, connection=connection, body={**_body(), "model": "anthropic/custom-1"}
    )

    assert response.status_code == 200, response.text
    assert upstream.post.call_args.args[0] == "https://api.anthropic.com/v1/messages"


def test_profile_is_cached_per_token(client, db_session, test_user, profiles):
    connection = _connect(client, db_session, test_user)
    profiles.profiles[SEAT_TOKEN] = SeatProfile("acct-1", "", ORG)

    for _ in range(3):
        response, _, _ = _call(client, connection=connection)
        assert response.status_code == 200, response.text

    assert profiles.calls == [SEAT_TOKEN]


def test_seat_from_another_org_is_refused(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    profiles: StubProfiles,
) -> None:
    connection = _connect(client, db_session, test_user)
    profiles.profiles[SEAT_TOKEN] = SeatProfile(
        "acct-2", "member@example.org", OTHER_ORG
    )

    response, upstream, _ = _call(client, connection=connection)

    assert response.status_code == 401
    assert "different Claude organization" in response.json()["error"]["message"]
    upstream.post.assert_not_called()
    assert _usage_for(db_session, connection["api_key_id"]) is None
    assert db_session.query(GatewaySubject).count() == 0

    timeline = client.get(
        "/api/v1/audit-logs/grouped", params={"event_type": "model_gateway_request"}
    )
    assert timeline.status_code == 200, timeline.text
    [group] = timeline.json()["groups"]
    details = group["primary_event"]["details"]
    assert details["status_code"] == 401
    assert details["error_type"] == "org_mismatch"
    assert details["api_key_id"] == connection["api_key_id"]
    assert details.get("gateway_subject") is None
    assert SEAT_TOKEN not in timeline.text
    assert "member@example.org" not in timeline.text

    assert _call(client, connection=connection)[0].status_code == 401
    row = client.get(API).json()[0]
    assert row["failure_count"] == 2
    assert row["last_error"] == details["error_detail"]
    assert row["last_error_at"].endswith("Z")


def test_claiming_another_tenants_org_uuid_gains_nothing(
    client, db_session, test_user, profiles
):
    """Another account may register the same org UUID; seats follow the header."""
    victim = _connect(client, db_session, test_user)
    other_account = crud_account.create(
        db_session, obj_in={"organization_name": "Other Inc"}
    )
    other_user = crud_user.create(
        db_session,
        obj_in={
            "username": "other-admin",
            "email": "admin@other.example.com",
            "full_name": "Jane Doe",
            "account_id": other_account.id,
            "is_active": True,
            "hashed_password": "x",
        },
    )
    squatter_key, _ = crud_api_key.create_runtime_key(
        db_session,
        name="squatter",
        account_id=other_account.id,
        user_id=other_user.id,
    )
    db_session.add(
        ClaudeOrgConnection(
            account_id=other_account.id,
            name="Squatted",
            claude_organization_uuid=ORG,
            api_key_id=squatter_key.id,
            allowed_email_domains=[],
            enabled=True,
        )
    )
    db_session.commit()
    profiles.profiles[SEAT_TOKEN] = SeatProfile("acct-1", "", ORG)

    response, _, _ = _call(client, connection=victim)

    assert response.status_code == 200, response.text
    usage = _usage_for(db_session, victim["api_key_id"])
    assert usage.meta_data["claude_org_connection_id"] == victim["id"]
    assert _usage_for(db_session, squatter_key.id) is None


def test_token_anthropic_rejects_is_401(client, db_session, test_user, profiles):
    connection = _connect(client, db_session, test_user)

    response, upstream, _ = _call(
        client, bearer="sk-ant-oat01-revoked", connection=connection
    )

    assert response.status_code == 401
    upstream.post.assert_not_called()


def test_email_domain_allowlist(client, db_session, test_user, profiles):
    connection = _connect(
        client, db_session, test_user, allowed_email_domains=["example.com"]
    )
    profiles.profiles[SEAT_TOKEN] = SeatProfile("acct-1", "jane@other.example", ORG)

    response, _, _ = _call(client, connection=connection)

    assert response.status_code == 401
    assert "email domain" in response.json()["error"]["message"]


def test_deactivated_member_is_refused(client, db_session, test_user, profiles):
    connection = _connect(client, db_session, test_user)
    member = crud_user.create(
        db_session,
        obj_in={
            "username": "jane-doe",
            "email": "jane.doe@example.com",
            "full_name": "Jane Doe",
            "account_id": test_user.account_id,
            "is_active": False,
            "hashed_password": "x",
        },
    )
    profiles.profiles[SEAT_TOKEN] = SeatProfile("acct-3", member.email, ORG)

    response, upstream, _ = _call(client, connection=connection)

    assert response.status_code == 401
    assert "deactivated" in response.json()["error"]["message"]
    upstream.post.assert_not_called()


def test_seat_cannot_spend_a_non_anthropic_model(
    client, db_session, test_user, profiles
):
    connection = _connect(client, db_session, test_user)
    from preloop.models.crud import crud_ai_model

    crud_ai_model.create_with_account(
        db=db_session,
        obj_in={
            "name": "OpenAI via gateway",
            "provider_name": "openai",
            "model_identifier": "gpt-test",
            "api_key": "provider-secret",
            "meta_data": {
                "gateway": {
                    "enabled": True,
                    "model_alias": "openai/gpt-test",
                    "provider_adapter": "preloop",
                }
            },
        },
        account_id=test_user.account_id,
    )
    profiles.profiles[SEAT_TOKEN] = SeatProfile("acct-1", "", ORG)

    response, _, litellm_call = _call(
        client, connection=connection, body={**_body(), "model": "openai/gpt-test"}
    )

    assert response.status_code == 400, response.text
    assert "only use Anthropic models" in response.json()["error"]["message"]
    relayed = [{"role": "user", "content": "Hello"}]
    assert all(c.kwargs.get("messages") != relayed for c in litellm_call.call_args_list)


def test_seat_allowlist_denial_is_400_not_trusted_upstream_429(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    profiles: StubProfiles,
) -> None:
    connection = _connect(client, db_session, test_user, with_model=False)
    body = {**_body(), "model": NATIVE_MODEL}
    profiles.profiles[SEAT_TOKEN] = SeatProfile("acct-1", "", ORG)
    assert _call(client, connection=connection, body=body)[0].status_code == 200
    subject = db_session.query(GatewaySubject).one()
    account = crud_account.get(db_session, id=test_user.account_id)
    account.meta_data = set_subject_governance(
        account.meta_data,
        subject_type="gateway_subjects",
        subject_id=str(subject.id),
        config={"allowed_models": ["some-other-model"]},
    )
    db_session.commit()

    for path in ("/anthropic/v1/messages", "/anthropic/v1/messages/count_tokens"):
        response, upstream, _ = _call(
            client, connection=connection, body=body, path=path
        )
        assert response.status_code == 400, response.text
        assert response.json()["error"]["type"] == "invalid_request_error"
        upstream.post.assert_not_called()
    row = client.get(API).json()[0]
    assert row["failure_count"] == 2
    assert NATIVE_MODEL in row["last_error"]


def test_lookups_are_capped_per_process(monkeypatch):
    monkeypatch.setattr(seat, "_lookup_slots", seat.threading.BoundedSemaphore(1))
    held = seat._lookup_slots
    held.acquire()
    cache = SeatProfileCache(fetcher=lambda token: SeatProfile("a", "", ORG))
    try:
        with pytest.raises(seat.ModelGatewayAPIError) as exc:
            cache.resolve("sk-ant-oat01-busy")
    finally:
        held.release()
    assert exc.value.status_code == 503
    assert cache.resolve("sk-ant-oat01-busy").account_uuid == "a"


def test_streaming_seat_request_uses_seat_token_upstream(db_session, test_user):
    from preloop.services.model_gateway_auth import ModelGatewayAuthContext
    from preloop.services.openai_gateway import OpenAIGatewayService

    model = _model(db_session, test_user.account_id)
    model.api_endpoint = "https://llm-proxy.example.com"
    db_session.commit()
    service = OpenAIGatewayService(
        db_session,
        ModelGatewayAuthContext(
            token="",
            user=test_user,
            auth_method=seat.AUTH_METHOD_CLAUDE_SEAT,
            seat_oauth_token=SEAT_TOKEN,
        ),
    )
    chunks = ['event: message_stop\ndata: {"type":"message_stop"}\n\n']
    upstream_response = MagicMock()
    upstream_response.status_code = 200
    upstream_response.headers = {}
    upstream_response.iter_text.return_value = iter(chunks)
    upstream = MagicMock()
    upstream.send.return_value = upstream_response

    with (
        patch(
            "preloop.services.openai_gateway._anthropic_passthrough_http_client",
            return_value=upstream,
        ),
        patch("preloop.services.openai_gateway.get_secret_service") as secrets,
    ):
        emitted = list(service.stream_message({**_body(), "stream": True}))

    assert emitted == chunks
    secrets.return_value.resolve_ai_model_credentials.assert_not_called()
    request = upstream.build_request.call_args
    assert request.args[1] == "https://api.anthropic.com/v1/messages"
    assert request.kwargs["headers"]["authorization"] == f"Bearer {SEAT_TOKEN}"


# --- Admin API ----------------------------------------------------------------


def test_create_mints_binding_key_and_audits(client, db_session, test_user):
    connection = _connect(client, db_session, test_user)

    assert connection["claude_organization_uuid"] == ORG
    key = crud_api_key.get(db_session, id=connection["api_key_id"])
    assert key is not None and key.is_active
    assert str(key.account_id) == str(test_user.account_id)
    actions = {row.action for row in db_session.query(AuditLog).all()}
    assert "claude_org_connection_created" in actions


def test_binding_key_belongs_to_the_account_owner(client, db_session, test_user):
    from preloop.api.auth import get_current_active_user

    admin = crud_user.create(
        db_session,
        obj_in={
            "username": "admin-two",
            "email": "admin.two@example.com",
            "full_name": "Jane Doe",
            "account_id": test_user.account_id,
            "is_active": True,
            "hashed_password": "x",
        },
    )
    previous = client.app.dependency_overrides.get(get_current_active_user)
    client.app.dependency_overrides[get_current_active_user] = lambda: admin
    try:
        with patch("preloop.api.auth.router._is_account_admin", return_value=True):
            connection = _connect(client, db_session, test_user)
    finally:
        client.app.dependency_overrides[get_current_active_user] = previous

    key = crud_api_key.get(db_session, id=connection["api_key_id"])
    assert str(key.user_id) == str(test_user.id)


def test_org_can_only_be_connected_once_per_account(client, db_session, test_user):
    _connect(client, db_session, test_user)
    response = client.post(
        API, json={"name": "Again", "claude_organization_uuid": ORG.upper()}
    )
    assert response.status_code == 409


def test_invalid_org_uuid_is_422(client):
    response = client.post(API, json={"name": "x", "claude_organization_uuid": "abc"})
    assert response.status_code == 422


def test_delete_deactivates_key(client, db_session, test_user):
    connection = _connect(client, db_session, test_user)

    assert client.delete(f"{API}/{connection['id']}").status_code == 204

    db_session.expire_all()
    assert db_session.query(ClaudeOrgConnection).count() == 0
    assert not crud_api_key.get(db_session, id=connection["api_key_id"]).is_active


def test_unknown_connection_is_404(client, db_session, test_user):
    _connect(client, db_session, test_user)
    response = client.get(f"{API}/{uuid.uuid4()}/managed-settings")
    assert response.status_code == 404


def test_non_admin_is_403(client, db_session, test_user):
    account = crud_account.get(db_session, id=test_user.account_id)
    account.primary_user_id = None
    db_session.commit()
    with patch("preloop.api.auth.router._is_account_admin", return_value=False):
        response = client.get(API)
    assert response.status_code == 403


def test_managed_settings_json(client, db_session, test_user):
    connection = _connect(client, db_session, test_user)

    response = client.get(f"{API}/{connection['id']}/managed-settings")

    assert response.status_code == 200, response.text
    body = response.json()
    env = body["managed_settings"]["env"]
    assert env["ANTHROPIC_BASE_URL"].endswith("/anthropic")
    tool_settings = body["tool_governance_settings"]
    assert tool_settings == {
        "managedMcpServers": {
            "preloop": {
                "type": "http",
                "url": env["ANTHROPIC_BASE_URL"].removesuffix("/anthropic") + "/mcp/v1",
            }
        }
    }
    assert body["managed_settings"] == {**tool_settings, "env": env}
    name, _, value = env["ANTHROPIC_CUSTOM_HEADERS"].partition(": ")
    assert name.lower() == seat.CONNECTION_HEADER
    assert seat.parse_connection_header(value) == uuid.UUID(connection["id"])
    hooks = body["hooks_block"]["hooks"]
    assert set(hooks) == {"PreToolUse", "SessionStart", "UserPromptSubmit"}
    assert (
        "permission-hook --source claude-code"
        in (hooks["PreToolUse"][0]["hooks"][0]["command"])
    )
    assert all("allowedMcpServers" not in note for note in body["notes"])


def _subject(account_id, connection, *, sub: str, email: str, minutes_ago: int):
    seen = datetime.now(timezone.utc) - timedelta(minutes=minutes_ago)
    return GatewaySubject(
        account_id=account_id,
        api_key_id=uuid.UUID(connection["api_key_id"]),
        external_subject=sub,
        email=email,
        first_seen_at=seen,
        last_seen_at=seen,
    )


def test_list_reports_no_seats_before_any_seat_routes(client, db_session, test_user):
    _connect(client, db_session, test_user)

    row = client.get(API).json()[0]

    assert row["seat_count"] == 0
    assert row["last_seat_at"] is None


def test_seats_are_counted_and_listed_newest_first(client, db_session, test_user):
    connection = _connect(client, db_session, test_user)
    for sub, email, minutes in (
        ("claude:a", "jane.doe@example.com", 30),
        ("claude:b", test_user.email.lower(), 2),
    ):
        row = _subject(
            test_user.account_id, connection, sub=sub, email=email, minutes_ago=minutes
        )
        if email == test_user.email.lower():
            row.linked_user_id = test_user.id
        db_session.add(row)
    # A subject of another key in the same account is not this org's seat.
    other = crud_api_key.create_runtime_key(
        db_session,
        name="other",
        account_id=test_user.account_id,
        user_id=test_user.id,
        scopes=[],
    )[0]
    stranger = _subject(
        test_user.account_id,
        {"api_key_id": str(other.id)},
        sub="sso:x",
        email="other@example.com",
        minutes_ago=1,
    )
    db_session.add(stranger)
    db_session.commit()

    row = client.get(API).json()[0]
    assert row["seat_count"] == 2
    assert row["last_seat_at"] is not None

    seats = client.get(f"{API}/{connection['id']}/seats")
    assert seats.status_code == 200, seats.text
    body = seats.json()
    assert [s["email"] for s in body] == [
        test_user.email.lower(),
        "jane.doe@example.com",
    ]
    assert body[0]["linked_user_id"] == str(test_user.id)
    assert body[1]["linked_user_id"] is None
    assert body[0]["last_seen_at"].endswith(("Z", "+00:00"))


def test_seats_of_unknown_connection_is_404(client, db_session, test_user):
    _connect(client, db_session, test_user)
    assert client.get(f"{API}/{uuid.uuid4()}/seats").status_code == 404


def test_routing_failure_reports_status_type_and_whether_it_was_transient(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """A bare upstream "Error" still tells the admin what happened.

    An upstream 429 whose message is only "Error" reads as an unexplained
    failure; the status code, the error type and the transient flag are what
    let an admin tell a passing overload from a broken setup.
    """
    from preloop.services.model_gateway_errors import ModelGatewayAPIError

    connection = _connect(client, db_session, test_user)
    seat.audit_seat_rejection(
        db_session,
        account_id=test_user.account_id,
        api_key_id=uuid.UUID(connection["api_key_id"]),
        endpoint="/anthropic/v1/messages",
        error=ModelGatewayAPIError(
            provider="anthropic",
            status_code=429,
            message="Error",
            code="rate_limit_error",
        ),
    )

    row = client.get(API).json()[0]
    assert row["failure_count"] == 1
    assert row["last_error"] == "Error"
    assert row["last_error_status_code"] == 429
    assert row["last_error_type"] == "rate_limit_error"
    assert row["last_error_transient"] is True


def test_refused_seat_failure_is_not_transient(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    profiles: StubProfiles,
) -> None:
    """A refusal the admin must fix is never presented as passing."""
    connection = _connect(client, db_session, test_user)
    profiles.profiles[SEAT_TOKEN] = SeatProfile(
        "acct-2", "member@example.org", OTHER_ORG
    )
    assert _call(client, connection=connection)[0].status_code == 401

    row = client.get(API).json()[0]
    assert row["last_error_status_code"] == 401
    assert row["last_error_type"] == "org_mismatch"
    assert row["last_error_transient"] is False


def test_seat_session_names_the_seat_subscription(
    client, db_session, test_user, profiles
) -> None:
    """A routed seat's session row says whose subscription paid for it.

    The connection's binding key is an API key, so without this the session
    reads as "Api Key <id>" at $0.00, which looks like unpriced key traffic.
    """
    from preloop.models.crud import crud_api_usage
    from preloop.services.model_gateway_usage import ModelGatewayUsageService

    connection = _connect(client, db_session, test_user)
    profiles.profiles[SEAT_TOKEN] = SeatProfile(
        account_uuid="acct-1", email="jane.doe@example.com", organization_uuid=ORG
    )
    response, _, _ = _call(
        client, connection=connection, **{"x-claude-code-session-id": "sess-seat-2"}
    )
    assert response.status_code == 200, response.text

    now = datetime.now(timezone.utc)
    rows = crud_api_usage.get_gateway_usage_by_session(
        db_session,
        account_id=str(test_user.account_id),
        start_date=now - timedelta(hours=1),
        end_date=now + timedelta(minutes=1),
    )
    [row] = [r for r in rows if r["runtime_session_id"]]
    assert row["claude_seat_email"] == "jane.doe@example.com"
    schema = ModelGatewayUsageService._session_row_to_schema(row)
    assert schema.claude_seat_email == "jane.doe@example.com"


def test_verified_routed_seat_can_receive_one_invitation(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    profiles: StubProfiles,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A routed seat qualifies without a plugin claim or a matching session."""
    connection = _connect(client, db_session, test_user)
    path = f"{API}/{connection['id']}"
    assert client.patch(
        path, json={"auto_invite": True, "seat_invitation_domains": ["example.com"]}
    ).is_success
    profiles.profiles[SEAT_TOKEN] = SeatProfile(
        account_uuid="example-seat", email="seat@example.com", organization_uuid=ORG
    )
    sent: list[str] = []
    monkeypatch.setattr(
        "preloop.api.endpoints.invitations.send_invitation_email",
        lambda **kw: sent.append(kw["user_email"]) or True,
    )
    for _ in range(2):
        response, _, _ = _call(client, connection=connection)
        assert response.status_code == 200
    assert sent == ["seat@example.com"]
    seats = client.get(path + "/seats").json()
    assert len(seats) == 1 and seats[0]["identity_state"] == "verified"
