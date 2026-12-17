"""Public registration challenge, replay and bootstrap policy tests."""

import secrets
import time
from unittest.mock import MagicMock, patch

import pytest
from altcha import Challenge, Payload, solve_challenge
from fastapi import BackgroundTasks, FastAPI, HTTPException, Response
from fastapi.testclient import TestClient
from sqlalchemy.exc import SQLAlchemyError

from preloop.api.auth import auth_router, bootstrap
from preloop.api.auth import registration_altcha as guard
from preloop.api.auth.router import register, registration_challenge
from preloop.config import settings
from preloop.schemas.auth import AuthUserCreate
from preloop.services import rate_limit


@pytest.fixture
def proof(monkeypatch: pytest.MonkeyPatch) -> Payload:
    monkeypatch.setattr(settings, "registration_enabled", True)
    monkeypatch.setattr(settings, "registration_altcha_enabled", True)
    monkeypatch.setattr(settings.security, "secret_key", secrets.token_hex(32))
    response = Response()
    with patch.object(guard.secrets, "randbelow", return_value=0):
        challenge = Challenge.from_dict(registration_challenge(response))
    assert response.headers["cache-control"] == "no-store"
    solution = solve_challenge(challenge)
    assert solution is not None
    return Payload(challenge, solution)


def test_placeholder_key_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings.security, "secret_key", "")
    with pytest.raises(HTTPException) as exc:
        guard.issue()
    assert exc.value.status_code == 503


def test_one_use_even_across_replicas(proof: Payload) -> None:
    with (
        patch.object(guard.crud_rate_limit, "purge_expired"),
        patch.object(guard.crud_rate_limit, "hit", side_effect=[1, 2]) as hit,
    ):
        guard.require_proof(MagicMock(), proof.to_base64())
        proof.solution.time = 7  # Changing client metadata cannot change the nonce.
        with pytest.raises(HTTPException) as exc:
            guard.require_proof(MagicMock(), proof.to_base64())
        assert exc.value.status_code == 403
        assert hit.call_args_list[0].kwargs == hit.call_args_list[1].kwargs


def test_rejects_tampering_expiry_and_malformed_input(proof: Payload) -> None:
    expiry = proof.challenge.parameters.expires_at
    assert expiry
    with patch.object(guard.crud_rate_limit, "hit") as store:
        with patch.object(time, "time", return_value=expiry + 1):
            with pytest.raises(HTTPException):
                guard.require_proof(MagicMock(), proof.to_base64())
        proof.challenge.parameters.expires_at = expiry - 1
        for bad in (None, "not a proof", "e30=", proof.to_base64()):
            with pytest.raises(HTTPException) as exc:
                guard.require_proof(MagicMock(), bad)
            assert exc.value.status_code == 403
        proof.challenge.parameters.expires_at = expiry
        proof.solution.derived_key = "00" * 32
        with pytest.raises(HTTPException):
            guard.require_proof(MagicMock(), proof.to_base64())
        store.assert_not_called()


def test_replay_store_failure_denies_registration(proof: Payload) -> None:
    with patch.object(guard.crud_rate_limit, "hit", side_effect=SQLAlchemyError):
        with pytest.raises(HTTPException) as exc:
            guard.require_proof(MagicMock(), proof.to_base64())
        assert exc.value.status_code == 503


@pytest.mark.parametrize("enabled, open_signup", [(False, True), (True, False)])
def test_disabled_endpoint(
    monkeypatch: pytest.MonkeyPatch, enabled: bool, open_signup: bool
) -> None:
    monkeypatch.setattr(settings, "registration_enabled", open_signup)
    monkeypatch.setattr(settings, "registration_altcha_enabled", enabled)
    with pytest.raises(HTTPException) as exc:
        registration_challenge(Response())
    assert exc.value.status_code == 404


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "enabled, claim", [(True, False), (False, False), (True, True)]
)
async def test_proof_before_user_lookup(
    monkeypatch: pytest.MonkeyPatch, enabled: bool, claim: bool
) -> None:
    monkeypatch.setattr(settings, "registration_altcha_enabled", enabled)
    decision = bootstrap.RegistrationDecision(allowed=True, claims_instance=claim)
    with (
        patch.object(bootstrap, "bootstrap_pending", return_value=claim),
        patch.object(bootstrap, "users_exist", return_value=True),
        patch.object(bootstrap, "evaluate_registration", return_value=decision),
        patch("preloop.api.auth.router.crud_user.get_by_username") as lookup,
        pytest.raises(HTTPException) as exc,
    ):
        await register(
            AuthUserCreate(
                username="jane", email="jane@example.com", password="Example123"
            ),
            BackgroundTasks(),
            MagicMock(),
            MagicMock(),
        )
    if enabled and not claim:
        assert exc.value.status_code == 403
        lookup.assert_not_called()
    else:
        assert exc.value.status_code == 400
        lookup.assert_called_once()


@pytest.mark.asyncio
async def test_uses_one_session_and_commits_before_lock(proof: Payload) -> None:
    db = MagicMock()
    with (
        patch.object(bootstrap, "bootstrap_pending", return_value=False),
        patch.object(bootstrap, "users_exist", return_value=False),
        patch.object(
            bootstrap,
            "evaluate_registration",
            return_value=bootstrap.RegistrationDecision(allowed=True),
        ),
        patch(
            "preloop.api.auth.router.crud_user.acquire_registration_bootstrap_lock",
            side_effect=lambda _: db.commit.assert_called_once(),
        ) as lock,
        patch("preloop.api.auth.router.crud_user.get_by_username"),
        patch.object(guard.crud_rate_limit, "purge_expired"),
        patch.object(guard.crud_rate_limit, "hit", return_value=1) as hit,
        pytest.raises(HTTPException) as exc,
    ):
        await register(
            AuthUserCreate(
                username="jane",
                email="jane@example.com",
                password="Example123",
                altcha=proof.to_base64(),
            ),
            BackgroundTasks(),
            MagicMock(),
            db,
        )
    assert exc.value.status_code == 400
    assert hit.call_args.args[0] is db
    lock.assert_called_once_with(db)
    db.commit.assert_called_once()


@pytest.mark.asyncio
async def test_concurrent_bootstrap_does_not_skip_proof(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "registration_enabled", True)
    monkeypatch.setattr(settings, "registration_altcha_enabled", True)
    with (
        patch.object(bootstrap, "bootstrap_pending", return_value=True),
        patch.object(bootstrap, "users_exist", return_value=True),
        patch.object(
            bootstrap,
            "evaluate_registration",
            return_value=bootstrap.RegistrationDecision(allowed=True),
        ),
        patch("preloop.api.auth.router.crud_user.get_by_username") as lookup,
        pytest.raises(HTTPException) as exc,
    ):
        await register(
            AuthUserCreate(
                username="jane", email="jane@example.com", password="Example123"
            ),
            BackgroundTasks(),
            MagicMock(),
            MagicMock(),
        )
    assert exc.value.status_code == 403
    lookup.assert_not_called()


def test_challenge_has_separate_ip_budget(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "registration_enabled", True)
    monkeypatch.setattr(settings, "registration_altcha_enabled", True)
    monkeypatch.setattr(settings.security, "secret_key", secrets.token_hex(32))
    monkeypatch.setattr(rate_limit, "_clock", lambda: 1_800_000_030.0)
    monkeypatch.setenv("RATE_LIMIT_AUTH_REGISTER_CHALLENGE", "2/600")
    app = FastAPI()
    rate_limit.install_rate_limit_handler(app)
    app.include_router(auth_router, prefix="/api/v1/auth")
    with TestClient(app) as client:
        url = "/api/v1/auth/register/challenge"
        a, b = client.get(url), client.get(url)
        assert a.status_code == b.status_code == 200
        assert a.json()["signature"] != b.json()["signature"]
        assert client.get(url).status_code == 429
        assert client.post("/api/v1/auth/register", json={}).status_code == 422


def test_successful_proofs_share_cleanup_cadence(
    proof: Payload, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(rate_limit, "_postgres_store", rate_limit.PostgresStore())
    monkeypatch.setattr(rate_limit, "_clock", lambda: 1_800_000_030.0)
    with (
        patch.object(guard.crud_rate_limit, "hit", return_value=1),
        patch.object(guard.crud_rate_limit, "purge_expired") as purge,
    ):
        for _ in range(2):
            guard.require_proof(MagicMock(), proof.to_base64())
        purge.assert_called_once()
