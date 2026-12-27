"""A stored Codex login outlives sleep, lost replies and a refused renewal."""

import json
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from typing import Any
from unittest.mock import MagicMock, patch
from uuid import UUID, uuid4

import pytest
from sqlalchemy import Engine, event
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import crud_account, crud_ai_model
from preloop.services import codex_login_renewal as renewal
from preloop.services import secret_service as module
from preloop.services.secret_service import CredentialRefreshError, SecretService
from preloop.utils.encryption import decrypt_value, encrypt_value
from tests.fake_openai_auth import (
    DAY_MS,
    FakeOpenAIAuth,
    access_token,
    fake_openai_auth,
    now_ms,
)

HOUR_MS = 3_600_000


@pytest.fixture
def openai(monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeOpenAIAuth]:
    with fake_openai_auth() as fake:
        monkeypatch.setattr(module, "OPENAI_CODEX_TOKEN_URL", f"{fake.url}/oauth/token")
        yield fake


@pytest.fixture(autouse=True)
def notices() -> Iterator[MagicMock]:
    with patch(
        "preloop.services.model_credential_alerts.enqueue_credential_rejection_notice"
    ) as send:
        yield send


@pytest.fixture
def login(
    db_engine: Engine, openai: FakeOpenAIAuth, monkeypatch: pytest.MonkeyPatch
) -> Iterator[UUID]:
    """A committed login that was signed in just now; other rows stay untouched."""
    with Session(db_engine) as db:
        account_id = crud_account.create(
            db, obj_in={"organization_name": f"Codex login {uuid4()}"}
        ).id
        model = crud_ai_model.create_with_account(
            db=db,
            obj_in={
                "name": "Synthetic Codex model",
                "provider_name": "openai-codex",
                "model_identifier": "gpt-5.4",
                "credential_type": "oauth_openai_codex",
                "credential_payload": {
                    k: v for k, v in openai.bundle().items() if k != "type"
                },
            },
            account_id=account_id,
        )
        secret_id = model.credentials_secret_id
    try:
        yield secret_id
    finally:
        with Session(db_engine) as db:
            for table in (models.AuditLog, models.AIModel, models.SecretReference):
                db.query(table).filter_by(account_id=account_id).delete()
            db.query(models.Account).filter_by(id=account_id).delete()
            db.commit()


def age(db_engine: Engine, openai: FakeOpenAIAuth, secret_id: UUID, days: float) -> str:
    """Replace the stored login by one that was signed in ``days`` ago."""
    openai.clock_ms = now_ms() - int(days * DAY_MS)
    bundle = openai.bundle()
    openai.clock_ms = now_ms()
    with Session(db_engine) as db:
        db.get(models.SecretReference, secret_id).encrypted_value = encrypt_value(
            json.dumps(bundle)
        )
        db.commit()
    return str(bundle["access"])


def move_expiry(db_engine: Engine, secret_id: UUID, expires_ms: int) -> None:
    """Let the stored access token expire without waiting for it."""
    with Session(db_engine) as db:
        secret = db.get(models.SecretReference, secret_id)
        payload = json.loads(decrypt_value(secret.encrypted_value))
        payload["expires"] = expires_ms
        secret.encrypted_value = encrypt_value(json.dumps(payload))
        db.commit()


def forget_last_attempt(db_engine: Engine, secret_id: UUID) -> None:
    """Move past the retry window."""
    with Session(db_engine) as db:
        secret = db.get(models.SecretReference, secret_id)
        meta = dict(secret.meta_data)
        meta["last_refresh_failed_at"] = "2020-01-01T00:00:00+00:00"
        secret.meta_data = meta
        db.commit()


def stored(db_engine: Engine, secret_id: UUID) -> tuple[models.SecretReference, dict]:
    with Session(db_engine) as db:
        secret = db.get(models.SecretReference, secret_id)
        db.expunge(secret)
        return secret, json.loads(decrypt_value(secret.encrypted_value))


def renew(db_engine: Engine, secret_id: UUID) -> str:
    with Session(db_engine) as db:
        return renewal.renew_login(db, secret_id)


def request(
    db_engine: Engine, secret_id: UUID, rejected: str | None = None
) -> str | None:
    """Resolve the login as one model request does."""
    with Session(db_engine) as db:
        model = db.query(models.AIModel).filter_by(credentials_secret_id=secret_id)
        result = SecretService().resolve_ai_model_credentials(
            model.one(), db=db, allow_refresh=True, rejected_access=rejected
        )
        assert result is not None
        return result.value


@pytest.mark.parametrize(("days", "due"), [(4.9, False), (5.1, True), (9, True)])
def test_login_is_renewed_at_half_its_lifetime_without_traffic(
    db_engine: Engine, openai: FakeOpenAIAuth, login: UUID, days: float, due: bool
) -> None:
    before = age(db_engine, openai, login, days)
    with Session(db_engine) as db:
        assert (login in renewal.due_logins(db)) is due
    assert renew(db_engine, login) == ("renewed" if due else "not_due")
    secret, payload = stored(db_engine, login)
    assert (payload["access"] != before) is due
    assert len(openai.requests) == int(due)
    if due:
        assert payload["expires"] > now_ms() + 9 * DAY_MS
        assert secret.status == "active"


@pytest.mark.parametrize(("asleep", "local_works"), [(3, True), (12, False)])
def test_a_sleeping_laptop_finds_a_live_login(
    db_engine: Engine,
    openai: FakeOpenAIAuth,
    login: UUID,
    notices: MagicMock,
    asleep: int,
    local_works: bool,
) -> None:
    """The lid closes on a login that both sides share, four days after sign-in."""
    age(db_engine, openai, login, 4)
    assert renew(db_engine, login) == "not_due"
    _, laptop = stored(db_engine, login)

    for _ in range(asleep):
        _, payload = stored(db_engine, login)
        issued = module.SecretService._access_token_claims(payload["access"])["iat"]
        payload["access"] = access_token(int(issued) * 1000 - DAY_MS)
        payload["expires"] -= DAY_MS
        with Session(db_engine) as db:
            db.get(models.SecretReference, login).encrypted_value = encrypt_value(
                json.dumps(payload)
            )
            db.commit()
        renew(db_engine, login)

    secret, payload = stored(db_engine, login)
    assert secret.status == "active"
    assert payload["expires"] > now_ms() + 5 * DAY_MS
    assert (laptop["expires"] - asleep * DAY_MS > now_ms()) is local_works
    if not local_works:
        # Codex may try its used token before the hook pulls. That is refused,
        # and the login Preloop holds goes on working.
        assert openai.renew(laptop["refresh"])[0] == 401
    assert request(db_engine, login) == payload["access"]
    assert notices.call_count == 0


def test_a_model_request_does_not_wait_for_the_early_renewal(
    db_engine: Engine, openai: FakeOpenAIAuth, login: UUID
) -> None:
    before = age(db_engine, openai, login, 7)
    assert request(db_engine, login) == before
    assert openai.requests == []


def test_two_replicas_renew_one_login_once(
    db_engine: Engine, openai: FakeOpenAIAuth, login: UUID
) -> None:
    age(db_engine, openai, login, 6)
    start = Barrier(2, timeout=5)

    def attempt() -> str:
        start.wait()
        return renew(db_engine, login)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = sorted(f.result() for f in [pool.submit(attempt) for _ in "ab"])
    assert "renewed" in results
    assert len(openai.requests) == 1
    assert stored(db_engine, login)[0].status == "active"


def test_a_lost_reply_is_unknown_and_the_login_keeps_working(
    db_engine: Engine, openai: FakeOpenAIAuth, login: UUID, notices: MagicMock
) -> None:
    """The provider used the token, and the answer never arrived."""
    before = age(db_engine, openai, login, 6)
    openai.lose_replies = 1
    assert renew(db_engine, login) == "unknown"
    secret, _ = stored(db_engine, login)
    assert secret.status == "active"
    assert not SecretService.oauth_repair_required(secret)
    # One attempt per window.
    assert renew(db_engine, login) == "waiting"
    assert len(openai.requests) == 1

    forget_last_attempt(db_engine, login)
    assert renew(db_engine, login) == "refused"
    secret, _ = stored(db_engine, login)
    assert secret.meta_data["last_refresh_code"] == "refresh_token_reused"
    assert secret.status == "active"
    # A refused token is not offered again, and requests go on.
    forget_last_attempt(db_engine, login)
    assert renew(db_engine, login) == "waiting"
    assert len(openai.requests) == 2
    assert request(db_engine, login) == before
    notices.assert_not_called()


@pytest.mark.parametrize(
    "answer", [{}, {"refresh_token": None}, {"refresh_token": " "}]
)
def test_a_renewal_without_a_new_refresh_token_keeps_the_old_one(
    answer: dict[str, Any],
) -> None:
    body = {"access_token": access_token(now_ms()), "expires_in": 9}
    with patch.object(module.urllib_request, "urlopen") as urlopen:
        reply = urlopen.return_value.__enter__.return_value
        reply.read.return_value = json.dumps({**body, **answer}).encode()
        renewed = SecretService()._refresh_openai_codex_token("synthetic-old")
    assert renewed["refresh"] == "synthetic-old"


def test_a_read_timeout_is_unknown(
    db_engine: Engine, openai: FakeOpenAIAuth, login: UUID
) -> None:
    before = age(db_engine, openai, login, 6)
    with patch.object(module.urllib_request, "urlopen") as urlopen:
        urlopen.return_value.__enter__.return_value.read.side_effect = TimeoutError(
            "The read operation timed out"
        )
        assert renew(db_engine, login) == "unknown"
    assert request(db_engine, login) == before


def test_process_killed_between_reply_and_save(
    db_engine: Engine, openai: FakeOpenAIAuth, login: UUID
) -> None:
    before = age(db_engine, openai, login, 6)

    class Killed(BaseException):
        pass

    with Session(db_engine) as db:

        @event.listens_for(db, "before_commit")
        def die(_: Session) -> None:
            # Releasing the lock's savepoint also reports a commit.
            if openai.requests:
                raise Killed

        with pytest.raises(Killed):
            renewal.renew_login(db, login)
    assert len(openai.requests) == 1
    secret, payload = stored(db_engine, login)
    assert (secret.status, payload["access"]) == ("active", before)
    # The next pass learns that the token is used, and the login still serves.
    assert renew(db_engine, login) == "refused"
    assert request(db_engine, login) == before


def push(db_engine: Engine, secret_id: UUID, bundle: dict[str, Any]) -> None:
    """Upload a login as the CLI does."""
    with Session(db_engine) as db:
        model = (
            db.query(models.AIModel).filter_by(credentials_secret_id=secret_id).one()
        )
        crud_ai_model.update(
            db,
            db_obj=model,
            obj_in={
                "credential_type": "oauth_openai_codex",
                "credential_payload": {k: v for k, v in bundle.items() if k != "type"},
            },
        )


@pytest.mark.parametrize("expired", [False, True])
def test_a_newer_local_login_repairs_a_refused_one(
    db_engine: Engine,
    openai: FakeOpenAIAuth,
    login: UUID,
    notices: MagicMock,
    expired: bool,
) -> None:
    """The laptop renewed first, so its login is newer than the stored one."""
    age(db_engine, openai, login, 6)
    _, old = stored(db_engine, login)
    status, answer = openai.renew(old["refresh"])
    assert status == 200
    if expired:
        move_expiry(db_engine, login, now_ms() - 1000)
    assert renew(db_engine, login) == ("sign_in_required" if expired else "refused")
    assert notices.call_count == int(expired)
    # Uploading the same used login changes nothing and does not fail while it works.
    if not expired:
        push(db_engine, login, old)
        assert stored(db_engine, login)[1]["access"] == old["access"]

    push(
        db_engine,
        login,
        {
            "access": answer["access_token"],
            "refresh": answer["refresh_token"],
            "expires": now_ms() + 10 * DAY_MS,
            "account_id": "example-account",
        },
    )
    secret, payload = stored(db_engine, login)
    assert (secret.status, payload["access"]) == ("active", answer["access_token"])
    assert "last_refresh_code" not in secret.meta_data
    assert request(db_engine, login) == answer["access_token"]
    # The used token cannot come back.
    with pytest.raises(ValueError, match="consumed or revoked"):
        push(db_engine, login, {**old, "expires": now_ms() + 20 * DAY_MS})


def test_sign_in_is_asked_for_once_when_the_access_token_ends(
    db_engine: Engine, openai: FakeOpenAIAuth, login: UUID, notices: MagicMock
) -> None:
    age(db_engine, openai, login, 6)
    openai.renew(stored(db_engine, login)[1]["refresh"])
    assert renew(db_engine, login) == "refused"
    notices.assert_not_called()

    move_expiry(db_engine, login, now_ms() - 1000)
    with Session(db_engine) as db:
        assert login in renewal.due_logins(db)
    assert renew(db_engine, login) == "sign_in_required"
    assert notices.call_count == 1
    secret, _ = stored(db_engine, login)
    assert SecretService.oauth_repair_required(secret)
    for _ in range(2):
        with pytest.raises(CredentialRefreshError) as error:
            request(db_engine, login)
        assert error.value.code == "refresh_token_reused"
        renew(db_engine, login)
    assert notices.call_count == 1
    assert len(openai.requests) == 2
    with Session(db_engine) as db:
        assert login not in renewal.due_logins(db)


def test_a_rejected_access_token_does_not_count_as_working(
    db_engine: Engine, openai: FakeOpenAIAuth, login: UUID
) -> None:
    before = age(db_engine, openai, login, 6)
    openai.renew(stored(db_engine, login)[1]["refresh"])
    with pytest.raises(CredentialRefreshError):
        request(db_engine, login, rejected=before)


def test_an_expired_login_recovers_after_an_outage(
    db_engine: Engine, openai: FakeOpenAIAuth, login: UUID, notices: MagicMock
) -> None:
    age(db_engine, openai, login, 11)
    openai.fail_with = 503
    assert renew(db_engine, login) == "unknown"
    assert stored(db_engine, login)[0].status == "active"
    openai.fail_with = None
    assert request(db_engine, login) == stored(db_engine, login)[1]["access"]
    notices.assert_not_called()


def test_a_revoked_token_is_a_verdict(
    db_engine: Engine, openai: FakeOpenAIAuth, login: UUID
) -> None:
    """Codex's own client knows this code; it was read as "try again later"."""
    age(db_engine, openai, login, 11)
    openai._live.clear()
    assert renew(db_engine, login) == "sign_in_required"
    assert (
        stored(db_engine, login)[0].meta_data["last_refresh_code"]
        == "refresh_token_invalidated"
    )


def test_a_reply_without_a_new_refresh_token_keeps_the_old_one(
    db_engine: Engine, openai: FakeOpenAIAuth, login: UUID
) -> None:
    age(db_engine, openai, login, 6)
    _, old = stored(db_engine, login)
    answer = openai.login()
    del answer["refresh_token"], answer["expires_in"]
    with patch.object(openai, "renew", return_value=(200, answer)):
        assert renew(db_engine, login) == "renewed"
    _, payload = stored(db_engine, login)
    assert payload["access"] == answer["access_token"]
    assert payload["refresh"] == old["refresh"]
    assert payload["expires"] > now_ms() + 9 * DAY_MS


def test_unused_and_returned_logins_are_left_alone(
    db_engine: Engine, openai: FakeOpenAIAuth, login: UUID
) -> None:
    age(db_engine, openai, login, 6)
    with Session(db_engine) as db:
        db.get(models.SecretReference, login).status = "handed_back"
        db.commit()
        assert login not in renewal.due_logins(db)
        assert renewal.renew_login(db, login) == "not_due"
        db.get(models.SecretReference, login).status = "active"
        model = db.query(models.AIModel).filter_by(credentials_secret_id=login).one()
        model.credentials_secret_id = None
        db.commit()
        assert login not in renewal.due_logins(db)
    assert openai.requests == []
