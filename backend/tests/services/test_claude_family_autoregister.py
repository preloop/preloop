"""Lazy auto-registration of unknown Claude models for subscription OAuth.

Claude Code updates ship new dated ``claude-*`` identifiers, and family env
pins may reference a family the onboarding import missed. A registry
snapshotted at onboard time would 404 those requests until the user
re-onboards, even though Anthropic itself authorizes whatever the
subscription may use. ``_maybe_autoregister_claude_family_model`` closes the
gap: when the requesting principal already holds an authorized Anthropic
subscription-OAuth model, an unknown ``claude-*`` request creates a sibling
``AIModel`` sharing the SAME credential secret (one live OAuth token lineage)
plus a managed-agent binding, then serves the request.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from unittest.mock import MagicMock, patch
from uuid import uuid4

import litellm
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from preloop.config import settings
from preloop.models import models
from preloop.models.crud import (
    crud_ai_model,
    crud_api_key,
    crud_api_usage,
    crud_managed_agent_ai_model_binding,
)
from preloop.services import openai_gateway as gateway_module
from preloop.services.model_gateway_auth import ModelGatewayAuthContext
from preloop.services.model_gateway_errors import ModelGatewayAPIError
from preloop.services.openai_gateway import OpenAIGatewayService
from preloop.services.secret_service import (
    ANTHROPIC_CLAUDE_CODE_OAUTH_CREDENTIAL_TYPE,
    ResolvedModelCredentials,
)

PINNED_ALIAS = "anthropic/claude-fable-5"


@pytest.fixture(autouse=True)
def _claude_family_verification_is_opt_in(monkeypatch):
    """Keep the suite on the pre-verification contract by default.

    The existing tests were written against registration without an upstream
    probe. This leaves them on that path (and out of the network), while the
    verification tests below turn the flag on explicitly. The process-level
    verification cache is cleared around every test so one test's answer never
    leaks into the next.
    """
    monkeypatch.setattr(
        settings, "model_gateway_claude_family_autoregister_verify_upstream", False
    )
    with gateway_module._CLAUDE_FAMILY_VERIFY_CACHE_LOCK:
        gateway_module._CLAUDE_FAMILY_VERIFY_CACHE.clear()
    yield
    with gateway_module._CLAUDE_FAMILY_VERIFY_CACHE_LOCK:
        gateway_module._CLAUDE_FAMILY_VERIFY_CACHE.clear()


def _enable_verification(monkeypatch, *, outcome: str) -> list[str]:
    """Turn on verification and stub the upstream probe, recording its calls."""
    calls: list[str] = []

    def _probe(*, identifier: str, access_token: str) -> str:
        # Record only the identifier: the token must never reach a test
        # failure message or a log assertion.
        calls.append(identifier)
        return outcome

    monkeypatch.setattr(
        settings, "model_gateway_claude_family_autoregister_verify_upstream", True
    )
    monkeypatch.setattr(gateway_module, "_probe_anthropic_model_identifier", _probe)
    return calls


def _make_agent(db_session, test_user) -> models.ManagedAgent:
    now = datetime.now(UTC).replace(tzinfo=None)
    agent = models.ManagedAgent(
        id=uuid4(),
        account_id=test_user.account_id,
        runtime_session_id=None,
        agent_kind="claude_code",
        session_source_type="claude_code",
        session_source_id=f"claude-code-{uuid4().hex[:8]}",
        display_name="Claude Code",
        enrolled_via="runtime_session_token",
        lifecycle_state="active",
        lifecycle_updated_at=now,
        last_seen_at=now,
    )
    db_session.add(agent)
    db_session.commit()
    return agent


def _make_subscription_model(db_session, test_user, *, alias: str = PINNED_ALIAS):
    identifier = alias.partition("/")[2]
    return crud_ai_model.create_with_account(
        db=db_session,
        obj_in={
            "name": f"Claude Code {alias} {uuid4()}",
            "provider_name": "anthropic",
            "model_identifier": identifier,
            "credential_type": ANTHROPIC_CLAUDE_CODE_OAUTH_CREDENTIAL_TYPE,
            "credential_payload": {"access": "oauth-access-token"},
            "meta_data": {
                "gateway": {
                    "enabled": True,
                    "model_alias": alias,
                    "provider_adapter": "preloop",
                }
            },
        },
        account_id=test_user.account_id,
    )


def _bind(db_session, test_user, agent, ai_model, *, alias: str):
    crud_managed_agent_ai_model_binding.replace_for_agent(
        db_session,
        account_id=str(test_user.account_id),
        agent_id=str(agent.id),
        bindings=[
            {
                "config_key": "primary",
                "gateway_alias": alias,
                "ai_model_id": str(ai_model.id),
            }
        ],
    )


def _agent_context(db_session, test_user, agent) -> ModelGatewayAuthContext:
    api_key, token = crud_api_key.create_runtime_key(
        db_session,
        name=f"Managed Agent Credential {uuid4()}",
        account_id=test_user.account_id,
        user_id=test_user.id,
        context_data={
            "managed_agent_id": str(agent.id),
            "runtime_principal": {
                "type": agent.session_source_type,
                "id": agent.session_source_id,
                "name": agent.display_name,
            },
        },
    )
    return ModelGatewayAuthContext(token=token, user=test_user, api_key=api_key)


def _enrolled_service(db_session, test_user):
    agent = _make_agent(db_session, test_user)
    pinned = _make_subscription_model(db_session, test_user)
    _bind(db_session, test_user, agent, pinned, alias=PINNED_ALIAS)
    service = OpenAIGatewayService(
        db_session, _agent_context(db_session, test_user, agent)
    )
    return agent, pinned, service


def test_unknown_claude_model_autoregisters(db_session, test_user):
    """A new dated claude-* id resolves by lazily creating a sibling model."""
    agent, pinned, service = _enrolled_service(db_session, test_user)

    resolved = service._resolve_requested_model(
        "anthropic/claude-sonnet-4-9", provider="anthropic"
    )

    assert resolved.model_identifier == "claude-sonnet-4-9"
    # One live OAuth token lineage: the sibling must SHARE the secret row,
    # never copy token material.
    assert resolved.credentials_secret_id == pinned.credentials_secret_id
    # The binding admits the new row on the next request's authorized set.
    bindings = crud_managed_agent_ai_model_binding.list_for_agent(
        db_session,
        account_id=str(test_user.account_id),
        agent_id=str(agent.id),
    )
    aliases = {binding.gateway_alias for binding in bindings}
    assert "anthropic/claude-sonnet-4-9" in aliases


def test_autoregistered_model_resolves_again_without_new_rows(db_session, test_user):
    """Second request finds the registered row; no duplicate is created."""
    _agent, _pinned, service = _enrolled_service(db_session, test_user)

    first = service._resolve_requested_model("claude-haiku-4-9", provider="anthropic")
    fresh_service = OpenAIGatewayService(db_session, service.auth_context)
    second = fresh_service._resolve_requested_model(
        "claude-haiku-4-9", provider="anthropic"
    )

    assert first.id == second.id
    count = sum(
        1
        for model in crud_ai_model.get_by_account(
            db_session, account_id=test_user.account_id
        )
        if model.model_identifier == "claude-haiku-4-9"
    )
    assert count == 1


def test_variant_marker_resolves_to_base_model(db_session, test_user):
    """claude-fable-5[1m] addresses the registered claude-fable-5 row."""
    _agent, pinned, service = _enrolled_service(db_session, test_user)

    resolved = service._resolve_requested_model(
        "claude-fable-5[1m]", provider="anthropic"
    )

    assert resolved.id == pinned.id


def test_variant_marker_preserved_on_passthrough_upstream_ref(db_session, test_user):
    """The 1M selector is forwarded verbatim upstream, not silently dropped."""
    _agent, pinned, service = _enrolled_service(db_session, test_user)

    assert (
        service._passthrough_upstream_model_ref(pinned, "claude-fable-5[1m]")
        == "claude-fable-5[1m]"
    )
    # Exact/base requests keep the canonical identifier.
    assert (
        service._passthrough_upstream_model_ref(pinned, "claude-fable-5")
        == "claude-fable-5"
    )
    assert (
        service._passthrough_upstream_model_ref(pinned, PINNED_ALIAS)
        == "claude-fable-5"
    )
    # A DIFFERENT model's variant must not leak through.
    assert (
        service._passthrough_upstream_model_ref(pinned, "claude-opus-4-6[1m]")
        == "claude-fable-5"
    )


def test_non_claude_model_still_404s(db_session, test_user):
    """Auto-registration is scoped to claude-* identifiers only."""
    _agent, _pinned, service = _enrolled_service(db_session, test_user)

    with pytest.raises(ModelGatewayAPIError) as err:
        service._resolve_requested_model("gpt-nonexistent", provider="anthropic")
    assert err.value.status_code == 404


def test_openai_protocol_never_autoregisters(db_session, test_user):
    """Only the Anthropic protocol path may relax the registry check."""
    _agent, _pinned, service = _enrolled_service(db_session, test_user)

    with pytest.raises(ModelGatewayAPIError) as err:
        service._resolve_requested_model(
            "anthropic/claude-sonnet-4-9", provider="openai"
        )
    assert err.value.status_code == 404


def test_other_provider_prefix_never_autoregisters(db_session, test_user):
    """bedrock/... identifiers are unreachable via the Anthropic OAuth key."""
    _agent, _pinned, service = _enrolled_service(db_session, test_user)

    with pytest.raises(ModelGatewayAPIError) as err:
        service._resolve_requested_model(
            "bedrock/claude-sonnet-4-9", provider="anthropic"
        )
    assert err.value.status_code == 404


def test_native_api_key_never_autoregisters_other_families(db_session, test_user):
    """A bound API key cannot register a different family."""
    agent = _make_agent(db_session, test_user)
    byok = crud_ai_model.create_with_account(
        db=db_session,
        obj_in={
            "name": f"BYOK {uuid4()}",
            "provider_name": "anthropic",
            "model_identifier": "claude-fable-5",
            "api_key": "sk-ant-byok",
            "meta_data": {
                "gateway": {
                    "enabled": True,
                    "model_alias": PINNED_ALIAS,
                    "provider_adapter": "preloop",
                }
            },
        },
        account_id=test_user.account_id,
    )
    _bind(db_session, test_user, agent, byok, alias=PINNED_ALIAS)
    service = OpenAIGatewayService(
        db_session, _agent_context(db_session, test_user, agent)
    )

    with pytest.raises(ModelGatewayAPIError) as err:
        service._resolve_requested_model("claude-sonnet-4-9", provider="anthropic")
    assert err.value.status_code == 404


def test_disabled_flag_never_autoregisters(db_session, test_user, monkeypatch):
    """The feature flag hard-disables the relaxation."""
    _agent, _pinned, service = _enrolled_service(db_session, test_user)
    monkeypatch.setattr(
        settings, "model_gateway_claude_family_autoregister_enabled", False
    )

    with pytest.raises(ModelGatewayAPIError) as err:
        service._resolve_requested_model("claude-sonnet-4-9", provider="anthropic")
    assert err.value.status_code == 404


def test_failed_autoregistration_preserves_unrelated_pending_state(
    db_session, test_user, monkeypatch
):
    """A registration failure rolls back ONLY the savepoint, not the session.

    The gateway request pipeline may hold unrelated pending writes when the
    lazy registration runs; a session-level rollback would silently discard
    them. The registration writes live under ``begin_nested`` so a failure
    releases just the savepoint.
    """
    agent, _pinned, service = _enrolled_service(db_session, test_user)

    # Unrelated pending (uncommitted) state from "earlier in the pipeline".
    agent.display_name = "Renamed Before Autoregister"
    db_session.flush()

    def _boom(*args, **kwargs):
        raise ValueError("simulated registration failure")

    monkeypatch.setattr(
        "preloop.services.openai_gateway.crud_managed_agent_ai_model_binding.create",
        _boom,
    )

    with pytest.raises(ModelGatewayAPIError) as err:
        service._resolve_requested_model("claude-sonnet-4-9", provider="anthropic")
    assert err.value.status_code == 404

    # The unrelated pending write survived the failed registration.
    assert agent.display_name == "Renamed Before Autoregister"
    db_session.commit()
    db_session.refresh(agent)
    assert agent.display_name == "Renamed Before Autoregister"
    # And no half-registered model row leaked.
    leaked = [
        model
        for model in crud_ai_model.get_by_account(
            db_session, account_id=test_user.account_id
        )
        if model.model_identifier == "claude-sonnet-4-9"
    ]
    assert leaked == []


def test_user_token_never_autoregisters(db_session, test_user):
    """Without a managed agent to bind, no row is created (fail closed)."""
    _make_subscription_model(db_session, test_user)
    service = OpenAIGatewayService(
        db_session, ModelGatewayAuthContext(token="user-jwt", user=test_user)
    )

    with pytest.raises(ModelGatewayAPIError) as err:
        service._resolve_requested_model("claude-sonnet-4-9", provider="anthropic")
    assert err.value.status_code == 404


def test_upstream_rejection_blocks_autoregistration(db_session, test_user, monkeypatch):
    """An identifier Anthropic 404s never becomes a catalog row."""
    _agent, _pinned, service = _enrolled_service(db_session, test_user)
    calls = _enable_verification(monkeypatch, outcome="rejected")

    with pytest.raises(ModelGatewayAPIError) as err:
        service._resolve_requested_model(
            "anthropic/claude-made-up-9", provider="anthropic"
        )
    assert err.value.status_code == 404
    assert calls == ["claude-made-up-9"]

    leaked = [
        model
        for model in crud_ai_model.get_by_account(
            db_session, account_id=test_user.account_id
        )
        if model.model_identifier == "claude-made-up-9"
    ]
    assert leaked == []


def test_upstream_rejection_is_negative_cached(db_session, test_user, monkeypatch):
    """A rejected id is not re-probed within the negative-cache window."""
    _agent, _pinned, service = _enrolled_service(db_session, test_user)
    calls = _enable_verification(monkeypatch, outcome="rejected")

    for _ in range(2):
        with pytest.raises(ModelGatewayAPIError):
            service._resolve_requested_model(
                "anthropic/claude-made-up-9", provider="anthropic"
            )
    assert calls == ["claude-made-up-9"]


def test_negative_cache_expires(db_session, test_user, monkeypatch):
    """After the negative TTL the identifier is probed again."""
    _agent, _pinned, service = _enrolled_service(db_session, test_user)
    calls = _enable_verification(monkeypatch, outcome="rejected")
    monkeypatch.setattr(gateway_module, "_CLAUDE_FAMILY_VERIFY_NEGATIVE_TTL_SECONDS", 0)

    for _ in range(2):
        with pytest.raises(ModelGatewayAPIError):
            service._resolve_requested_model(
                "anthropic/claude-made-up-9", provider="anthropic"
            )
    assert calls == ["claude-made-up-9", "claude-made-up-9"]


def test_upstream_acceptance_registers_marked_verified(
    db_session, test_user, monkeypatch
):
    """A 200 still creates exactly today's row, now marked verified."""
    agent, pinned, service = _enrolled_service(db_session, test_user)
    _enable_verification(monkeypatch, outcome="verified")

    resolved = service._resolve_requested_model(
        "anthropic/claude-sonnet-4-9", provider="anthropic"
    )

    assert resolved.model_identifier == "claude-sonnet-4-9"
    assert resolved.credentials_secret_id == pinned.credentials_secret_id
    assert resolved.meta_data["managed_by"] == (
        "model-gateway claude-family autoregister"
    )
    assert resolved.meta_data["upstream_verification"] == "verified"
    bindings = crud_managed_agent_ai_model_binding.list_for_agent(
        db_session,
        account_id=str(test_user.account_id),
        agent_id=str(agent.id),
    )
    assert "anthropic/claude-sonnet-4-9" in {
        binding.gateway_alias for binding in bindings
    }


def test_inconclusive_probe_falls_back_marked_unverified(
    db_session, test_user, monkeypatch, caplog
):
    """A 5xx/transport answer registers as before and is marked unverified."""
    _agent, _pinned, service = _enrolled_service(db_session, test_user)
    _enable_verification(monkeypatch, outcome="unknown")

    with caplog.at_level("WARNING", logger="preloop.services.openai_gateway"):
        resolved = service._resolve_requested_model(
            "anthropic/claude-sonnet-4-9", provider="anthropic"
        )

    assert resolved.meta_data["upstream_verification"] == "unverified"
    inconclusive = [
        record
        for record in caplog.records
        if record.levelno == logging.WARNING and "inconclusive" in record.getMessage()
    ]
    assert len(inconclusive) == 1
    # The access token is never part of a log line.
    assert "oauth-access-token" not in caplog.text


def test_verify_disabled_skips_probe_and_metadata(db_session, test_user, monkeypatch):
    """Flag off: no probe, and no new metadata beyond today's row."""
    _agent, _pinned, service = _enrolled_service(db_session, test_user)
    # The autouse fixture disabled verification; a probe would be a bug.
    monkeypatch.setattr(
        gateway_module,
        "_probe_anthropic_model_identifier",
        lambda **kwargs: pytest.fail("probe must not run when verification is off"),
    )

    resolved = service._resolve_requested_model(
        "anthropic/claude-sonnet-4-9", provider="anthropic"
    )

    assert resolved.meta_data["managed_by"] == (
        "model-gateway claude-family autoregister"
    )
    assert "upstream_verification" not in resolved.meta_data


@pytest.mark.parametrize(
    ("status", "expected"),
    [(200, "verified"), (404, "rejected"), (500, "unknown"), (401, "unknown")],
)
def test_probe_anthropic_model_identifier_classifies(monkeypatch, status, expected):
    """The probe is a body-less OAuth GET whose status maps to one outcome."""
    import httpx

    seen = {}

    def _get(url, *, headers, timeout):
        # A GET with no body argument: the client's request body can never
        # reach the verification call.
        seen["url"] = url
        seen["headers"] = headers
        seen["timeout"] = timeout
        return httpx.Response(status)

    monkeypatch.setattr(gateway_module.httpx, "get", _get)

    outcome = gateway_module._probe_anthropic_model_identifier(
        identifier="claude-made-up-9", access_token="secret-token"
    )

    assert outcome == expected
    assert seen["url"] == "https://api.anthropic.com/v1/models/claude-made-up-9"
    assert seen["headers"]["Authorization"] == "Bearer secret-token"
    assert seen["headers"]["anthropic-beta"] == "oauth-2025-04-20"
    assert seen["headers"]["anthropic-version"] == "2023-06-01"
    assert seen["timeout"] == gateway_module._ANTHROPIC_MODEL_VERIFY_TIMEOUT_SECONDS


def test_probe_transport_error_is_unknown(monkeypatch):
    """A connection failure degrades to the register-anyway fallback."""
    import httpx

    def _get(url, *, headers, timeout):
        raise httpx.ConnectError("offline")

    monkeypatch.setattr(gateway_module.httpx, "get", _get)

    outcome = gateway_module._probe_anthropic_model_identifier(
        identifier="claude-made-up-9", access_token="secret-token"
    )

    assert outcome == "unknown"


class _StaticSecrets:
    """Stand-in secret service for credential-degradation branches."""

    def __init__(self, resolved, *, raises: bool = False) -> None:
        self._resolved = resolved
        self._raises = raises

    def resolve_ai_model_credentials(self, *_args, **_kwargs):
        if self._raises:
            raise RuntimeError("secret backend unavailable")
        return self._resolved


def _assert_unverified_registration(resolved) -> None:
    assert resolved.model_identifier == "claude-sonnet-4-9"
    assert resolved.meta_data["upstream_verification"] == "unverified"


@pytest.mark.parametrize(
    "secrets",
    [
        _StaticSecrets(None, raises=True),
        _StaticSecrets(None),
        _StaticSecrets(
            ResolvedModelCredentials(
                credential_type="api_key",
                backend_type="test",
                value="sk-test",
            )
        ),
        _StaticSecrets(
            ResolvedModelCredentials(
                credential_type=ANTHROPIC_CLAUDE_CODE_OAUTH_CREDENTIAL_TYPE,
                backend_type="test",
                value="",
            )
        ),
    ],
    ids=[
        "resolve raises",
        "resolve returns none",
        "non-oauth credential",
        "empty oauth value",
    ],
)
def test_unusable_credentials_register_unverified(
    db_session, test_user, monkeypatch, secrets: _StaticSecrets
):
    """A credential fault must not block registration of a healthy model."""
    _agent, _pinned, service = _enrolled_service(db_session, test_user)
    calls = _enable_verification(monkeypatch, outcome="verified")
    monkeypatch.setattr(gateway_module, "get_secret_service", lambda: secrets)

    resolved = service._resolve_requested_model(
        "anthropic/claude-sonnet-4-9", provider="anthropic"
    )

    _assert_unverified_registration(resolved)
    assert calls == []


def test_verified_outcome_is_positive_cached(db_session, test_user, monkeypatch):
    """A verified probe is reused for a day, so a repeat ask does not re-probe."""
    _agent, pinned, service = _enrolled_service(db_session, test_user)
    calls = _enable_verification(monkeypatch, outcome="verified")

    first = service._verify_claude_family_model_upstream(
        identifier="claude-sonnet-4-9", template=pinned
    )
    second = service._verify_claude_family_model_upstream(
        identifier="claude-sonnet-4-9", template=pinned
    )

    assert first == "verified"
    assert second == "verified"
    assert calls == ["claude-sonnet-4-9"]


def _set_agent_allowlist(db_session, test_user, agent, allowed: list[str]) -> None:
    from preloop.models.crud import crud_account
    from preloop.services.subject_governance import (
        SUBJECT_TYPE_MANAGED_AGENTS,
        set_subject_governance,
    )

    account = crud_account.get(db_session, id=test_user.account_id)
    meta = set_subject_governance(
        account.meta_data or {},
        subject_type=SUBJECT_TYPE_MANAGED_AGENTS,
        subject_id=str(agent.id),
        config={"allowed_models": allowed},
    )
    crud_account.update(db_session, db_obj=account, obj_in={"meta_data": meta})


def _agent_allowlist(db_session, test_user, agent) -> list[str]:
    from preloop.models.crud import crud_account
    from preloop.services.subject_governance import (
        SUBJECT_TYPE_MANAGED_AGENTS,
        get_subject_governance,
    )

    account = crud_account.get(db_session, id=test_user.account_id)
    db_session.refresh(account)
    config = get_subject_governance(
        account.meta_data or {},
        subject_type=SUBJECT_TYPE_MANAGED_AGENTS,
        subject_id=str(agent.id),
    )
    return list(config.get("allowed_models") or [])


@pytest.mark.parametrize("suffix", ["", "[1m]"])
def test_newer_opus_release_through_gateway(
    suffix: str,
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Route and meter the newly registered release without rewriting policy."""
    old = "anthropic/claude-opus-5-5"
    new = "claude-opus-5-6"
    agent = _make_agent(db_session, test_user)
    pinned = _make_subscription_model(db_session, test_user, alias=old)
    _bind(db_session, test_user, agent, pinned, alias=old)
    context = _agent_context(db_session, test_user, agent)
    _set_agent_allowlist(db_session, test_user, agent, [old])
    probes = _enable_verification(monkeypatch, outcome="verified")
    monkeypatch.setitem(
        litellm.model_cost,
        new,
        {
            "litellm_provider": "anthropic",
            "mode": "chat",
            "input_cost_per_token": 0.001,
            "output_cost_per_token": 0.002,
        },
    )
    message_id = f"msg_{uuid4().hex}"
    upstream = MagicMock()
    upstream.post.return_value.status_code = 200
    upstream.post.return_value.json.return_value = {
        "id": message_id,
        "type": "message",
        "role": "assistant",
        "model": new,
        "content": [{"type": "text", "text": "OK"}],
        "usage": {"input_tokens": 2, "output_tokens": 3},
    }
    with patch.object(
        gateway_module, "_anthropic_passthrough_http_client", return_value=upstream
    ):
        response = client.post(
            "/anthropic/v1/messages",
            headers={"x-api-key": context.token, "anthropic-version": "2023-06-01"},
            json={
                "model": new + suffix,
                "messages": [{"role": "user", "content": "Hello"}],
                "max_tokens": 16,
            },
        )
    assert response.status_code == 200, response.text
    assert upstream.post.call_args.kwargs["json"]["model"] == new + suffix
    assert response.json()["model"] == new
    assert probes == [new]
    assert _agent_allowlist(db_session, test_user, agent) == [old]
    rows = crud_api_usage.list_gateway_rows_in_window(
        db_session,
        account_id=test_user.account_id,
        start=datetime.min,
        end=datetime.max,
    )
    (usage,) = [row for row in rows if row.upstream_request_id == message_id]
    assert usage.api_key_id == context.api_key.id
    assert usage.model_alias == "anthropic/" + new
    from preloop.services.model_gateway_events import ModelGatewayEventEmitter

    audit = ModelGatewayEventEmitter(db_session)._build_event(
        usage=usage, request_payload=None, response_payload=None
    )["payload"]
    assert audit["model_alias"] == "anthropic/" + new
    assert audit["requested_model"] == new + suffix
    bindings = crud_managed_agent_ai_model_binding.list_for_agent(
        db_session, account_id=str(test_user.account_id), agent_id=str(agent.id)
    )
    assert any(
        b.gateway_alias == usage.model_alias and b.ai_model_id == usage.ai_model_id
        for b in bindings
    )
    assert usage.ai_model_id != pinned.id
    assert usage.cost_source == "subscription"
    assert usage.estimated_cost == 0
    assert usage.meta_data["api_equivalent_cost"] == pytest.approx(0.008)


def test_autoregistered_model_outside_allowed_family_gets_generic_denial(
    db_session, test_user
):
    """An allowlist that does not name the family keeps the generic denial."""
    agent, _pinned, service = _enrolled_service(db_session, test_user)
    _set_agent_allowlist(
        db_session, test_user, agent, [PINNED_ALIAS, "anthropic/claude-opus-5-5"]
    )
    service = OpenAIGatewayService(db_session, service.auth_context)

    resolved = service._resolve_requested_model(
        "anthropic/claude-haiku-5-5", provider="anthropic"
    )
    with pytest.raises(ModelGatewayAPIError) as err:
        service._raise_if_model_not_allowed(
            resolved, {"model": "anthropic/claude-haiku-5-5"}
        )
    detail = str(err.value.message)
    assert "newer release" not in detail
    assert "refresh" not in detail


@pytest.mark.parametrize("mixed", [False, True])
@pytest.mark.parametrize("outcome", ["verified", "unknown", "rejected"])
def test_bound_native_api_key_advances_only_verified_releases(
    db_session: Session, test_user: models.User, outcome: str, mixed: bool
) -> None:
    """Only reuse the bound native credential for a confirmed family release."""
    agent = _make_agent(db_session, test_user)
    model = crud_ai_model.create_with_account(
        db=db_session,
        account_id=test_user.account_id,
        obj_in={
            "name": "Native Claude",
            "provider_name": "anthropic",
            "model_identifier": "claude-fable-5",
            "api_key": "synthetic-key",
            "meta_data": {"gateway": {"enabled": True, "model_alias": PINNED_ALIAS}},
        },
    )
    _bind(db_session, test_user, agent, model, alias=PINNED_ALIAS)
    if mixed:
        alias = "anthropic/claude-opus-5-5"
        oauth = _make_subscription_model(db_session, test_user, alias=alias)
        crud_managed_agent_ai_model_binding.ensure_active_binding(
            db_session,
            account_id=str(test_user.account_id),
            agent_id=str(agent.id),
            ai_model_id=str(oauth.id),
            gateway_alias=alias,
            config_key="opus",
        )
    _set_agent_allowlist(db_session, test_user, agent, [PINNED_ALIAS])
    service = OpenAIGatewayService(
        db_session, _agent_context(db_session, test_user, agent)
    )
    with patch.object(
        gateway_module, "_probe_anthropic_model_identifier", return_value=outcome
    ) as probe:
        if outcome == "verified":
            resolved = service._resolve_requested_model(
                "claude-fable-5-1", provider="anthropic"
            )
            assert resolved.credentials_secret_id == model.credentials_secret_id
            assert resolved.model_identifier == "claude-fable-5-1"
        else:
            with pytest.raises(ModelGatewayAPIError):
                service._resolve_requested_model(
                    "claude-fable-5-1", provider="anthropic"
                )
        assert probe.call_args.kwargs["api_key"] is True


@pytest.mark.parametrize(
    "requested",
    ["claude-opus-5-4", "claude-sonnet-5-6", "gpt-6", "claude-opus-5-6-extra"],
)
def test_managed_agent_release_boundaries(
    db_session: Session, test_user: models.User, requested: str
) -> None:
    """Reject other families, downgrades and non-Claude identifiers."""
    agent, _, service = _enrolled_service(db_session, test_user)
    _set_agent_allowlist(db_session, test_user, agent, ["anthropic/claude-opus-5-5"])
    model = models.AIModel(
        name="Example", provider_name="anthropic", model_identifier=requested
    )
    with pytest.raises(ModelGatewayAPIError) as err:
        service._raise_if_model_not_allowed(model, {"model": requested})
    assert err.value.status_code == 403


def test_exact_agent_pin_and_independent_key_stay_exact(
    db_session: Session,
    test_user: models.User,
) -> None:
    """Neither an exact model ID nor a separate key policy follows releases."""
    from preloop.models.crud import crud_account
    from preloop.services.subject_governance import (
        SUBJECT_TYPE_API_KEYS,
        set_subject_governance,
    )

    agent, pinned, service = _enrolled_service(db_session, test_user)
    _set_agent_allowlist(db_session, test_user, agent, [str(pinned.id)])
    new = "claude-fable-5-1"
    model = service._resolve_requested_model(new, provider="anthropic")
    with pytest.raises(ModelGatewayAPIError):
        service._raise_if_model_not_allowed(model, {"model": new})
    _set_agent_allowlist(db_session, test_user, agent, [PINNED_ALIAS])
    service._raise_if_model_not_allowed(model, {"model": new})
    account = crud_account.get(db_session, id=test_user.account_id)
    meta = set_subject_governance(
        account.meta_data,
        subject_type=SUBJECT_TYPE_API_KEYS,
        subject_id=str(service.auth_context.api_key.id),
        config={"allowed_models": [PINNED_ALIAS]},
    )
    crud_account.update(db_session, db_obj=account, obj_in={"meta_data": meta})
    with pytest.raises(ModelGatewayAPIError):
        service._raise_if_model_not_allowed(model, {"model": new})


def test_account_rule_blocks_first_and_repeat_invoke(
    db_session: Session, test_user: models.User
) -> None:
    """An account denial survives registration and same-secret rebinding."""
    from preloop.plugins import account_hooks

    agent, _, service = _enrolled_service(db_session, test_user)
    _set_agent_allowlist(db_session, test_user, agent, [PINNED_ALIAS])
    new = "claude-fable-5-1"

    def decision(
        context: account_hooks.AuthorizationContext,
        action: str,
        resource: models.AIModel,
    ) -> account_hooks.Decision:
        """Deny the release by identifier, including before its ID is known."""
        if (
            action == account_hooks.ACTION_MODEL_INVOKE
            and resource.model_identifier == new
        ):
            return account_hooks.Decision("deny")
        return account_hooks.Decision("allow")

    previous = account_hooks.get_authorizer()
    account_hooks.register_authorizer(decision)
    try:
        for _ in range(2):
            gateway = OpenAIGatewayService(db_session, service.auth_context)
            with pytest.raises(ModelGatewayAPIError) as err:
                gateway._resolve_requested_model(new, provider="anthropic")
            assert err.value.status_code == 403
    finally:
        account_hooks.register_authorizer(previous)
