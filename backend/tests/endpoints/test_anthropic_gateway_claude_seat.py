"""Claude seat tokens on the Anthropic gateway (org managed settings delivery).

A Claude organization pushes ``env.ANTHROPIC_BASE_URL`` and a signed
connection header to its seats; each seat then sends its own subscription
OAuth token. Anthropic's profile endpoint and the upstream messages call are
mocked; no network.
"""

from __future__ import annotations

import uuid
from unittest.mock import MagicMock, patch

import httpx
import pytest

from preloop.models.crud import crud_account, crud_api_key, crud_user
from preloop.models.models.api_usage import ApiUsage
from preloop.models.models.audit_log import AuditLog
from preloop.models.models.claude_org_connection import ClaudeOrgConnection
from preloop.models.models.gateway_subject import GatewaySubject
from preloop.services import gateway_claude_seat_auth as seat
from preloop.services.gateway_claude_seat_auth import SeatProfile, SeatProfileCache
from preloop.services.subject_governance import set_subject_governance
from tests.endpoints.test_anthropic_gateway_trusted_upstream import (
    _LITELLM_MESSAGE,
    ANTHROPIC_VERSION,
    _body,
    _model,
)

API = "/api/v1/account/claude-org-connections"
ORG = "11111111-2222-4333-8444-555555555555"
OTHER_ORG = "99999999-2222-4333-8444-555555555555"
SEAT_TOKEN = "sk-ant-oat01-test-seat-token"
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
    """Profile fetcher keyed by token; records every lookup."""

    def __init__(self) -> None:
        self.profiles: dict[str, SeatProfile | Exception] = {}
        self.calls: list[str] = []

    def __call__(self, token: str) -> SeatProfile:
        self.calls.append(token)
        value = self.profiles.get(token)
        if value is None:
            raise seat.SeatTokenRejectedError("token_rejected_upstream")
        if isinstance(value, Exception):
            raise value
        return value


@pytest.fixture
def profiles(monkeypatch):
    stub = StubProfiles()
    monkeypatch.setattr(seat, "default_profile_cache", SeatProfileCache(fetcher=stub))
    return stub


def _connect(client, db_session, user, **extra):
    _model(db_session, user.account_id)
    payload = {"name": "Example Team", "claude_organization_uuid": ORG, **extra}
    response = client.post(API, json=payload)
    assert response.status_code == 201, response.text
    return response.json()


def _header(connection):
    return seat.connection_header_value(uuid.UUID(connection["id"]))


def _upstream():
    upstream = MagicMock()
    upstream.post.return_value = httpx.Response(200, json=UPSTREAM_MESSAGE)
    return upstream


def _call(client, bearer=SEAT_TOKEN, connection=None, body=None, **headers):
    upstream = _upstream()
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
            "/anthropic/v1/messages",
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
    subject = db_session.query(GatewaySubject).one()
    assert subject.external_subject == "claude:acct-1"
    assert str(subject.linked_user_id) == str(test_user.id)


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


def test_seat_from_another_org_is_refused(client, db_session, test_user, profiles):
    connection = _connect(client, db_session, test_user)
    profiles.profiles[SEAT_TOKEN] = SeatProfile("acct-2", "", OTHER_ORG)

    response, upstream, _ = _call(client, connection=connection)

    assert response.status_code == 401
    assert "different Claude organization" in response.json()["error"]["message"]
    upstream.post.assert_not_called()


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
    client, db_session, test_user, profiles
):
    connection = _connect(client, db_session, test_user)
    profiles.profiles[SEAT_TOKEN] = SeatProfile("acct-1", "", ORG)
    assert _call(client, connection=connection)[0].status_code == 200
    subject = db_session.query(GatewaySubject).one()
    account = crud_account.get(db_session, id=test_user.account_id)
    account.meta_data = set_subject_governance(
        account.meta_data,
        subject_type="gateway_subjects",
        subject_id=str(subject.id),
        config={"allowed_models": ["some-other-model"]},
    )
    db_session.commit()

    response, _, _ = _call(client, connection=connection)

    assert response.status_code == 400, response.text
    assert response.json()["error"]["type"] == "invalid_request_error"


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
        ModelGatewayAuthContext(token="", user=test_user, seat_oauth_token=SEAT_TOKEN),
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
    # Routing only: an MCP allowlist here would block every other server.
    assert set(body["managed_settings"]) == {"env"}
    name, _, value = env["ANTHROPIC_CUSTOM_HEADERS"].partition(": ")
    assert name.lower() == seat.CONNECTION_HEADER
    assert seat.parse_connection_header(value) == uuid.UUID(connection["id"])
    hooks = body["hooks_block"]["hooks"]
    assert set(hooks) == {"PreToolUse", "SessionStart", "UserPromptSubmit"}
    assert (
        "permission-hook --source claude-code"
        in (hooks["PreToolUse"][0]["hooks"][0]["command"])
    )
    assert any("allowedMcpServers" in note for note in body["notes"])
