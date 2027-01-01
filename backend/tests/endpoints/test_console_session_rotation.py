"""Console refresh tokens rotate, and nobody is signed out by it.

A refresh token that was replaced is refused shortly after its replacement is
first used. Until then it still works, so a reply that never arrived, two tabs
renewing together or a phone that lost its connection keep the sign-in.
"""

import threading
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import jwt as pyjwt
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from preloop.api.auth import auth_router
from preloop.api.auth.jwt import (
    ALGORITHM,
    SECRET_KEY,
    create_refresh_token,
    decode_token,
    refresh_token_identity,
)
from preloop.models.crud import console_session as rotation
from preloop.models.crud import crud_account, crud_user
from preloop.models.crud.console_session import crud_console_session
from preloop.models.db.session import get_db_session
from preloop.models.models.console_session import ConsoleSession
from preloop.models.models.user import User


class _Clock:
    """Move the rotation clock without waiting."""

    def __init__(self) -> None:
        self.now = datetime.now(UTC)

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **delta: float) -> None:
        """Move time forward."""
        self.now += timedelta(**delta)


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> _Clock:
    """Replace the clock the grace period is measured with."""
    value = _Clock()
    monkeypatch.setattr(rotation, "utcnow", value)
    return value


@pytest.fixture(autouse=True)
def forget_seen_tokens() -> Iterator[None]:
    """Start as a server process that has seen no token yet."""
    crud_console_session.forget_seen()
    yield
    crud_console_session.forget_seen()


@pytest.fixture
def client(db_session: Session) -> TestClient:
    """Serve the auth routes on the test transaction."""
    app = FastAPI()
    app.include_router(auth_router, prefix="/api/v1/auth")
    app.dependency_overrides[get_db_session] = lambda: db_session
    return TestClient(app)


def _sign_in(user: User) -> str:
    """Mint a refresh token as every sign-in path does."""
    return create_refresh_token(
        sub=str(user.id), scopes=[], auth_generation=user.auth_generation
    )


def _before_upgrade(user: User, **claims: Any) -> str:
    """Mint a refresh token in the format used before rotation."""
    now = datetime.now(UTC)
    return pyjwt.encode(
        {
            "sub": str(user.id),
            "scopes": [],
            "refresh": True,
            "sat": int(now.timestamp()),
            "exp": now + timedelta(days=7),
            "gen": user.auth_generation,
            **claims,
        },
        SECRET_KEY,
        algorithm=ALGORITHM,
    )


def _refresh(client: TestClient, token: str) -> Any:
    return client.post("/api/v1/auth/refresh", json={"refresh_token": token})


def _use(client: TestClient, pair: dict[str, Any]) -> None:
    """Call the API with the access token of a pair."""
    response = client.get(
        "/api/v1/auth/users/me",
        headers={"Authorization": f"Bearer {pair['access_token']}"},
    )
    assert response.status_code == 200, response.text


@pytest.mark.parametrize("mint", [_sign_in, _before_upgrade])
def test_used_refresh_token_is_refused(
    client: TestClient, test_user: User, clock: _Clock, mint: Any
) -> None:
    """Once the new pair is in use, the old refresh token stops working."""
    old = mint(test_user)
    pair = _refresh(client, old).json()
    _use(client, pair)
    clock.advance(seconds=61)

    assert _refresh(client, old).status_code == 401
    # Refusing the old token does not end the session that replaced it.
    assert _refresh(client, pair["refresh_token"]).status_code == 200


def test_rotation_continues_through_many_refreshes(
    client: TestClient, test_user: User, clock: _Clock
) -> None:
    """Each new token works once, and the session start is carried along."""
    token = _sign_in(test_user)
    started = decode_token(token).session_started_at
    seen = {token}
    for _ in range(4):
        response = _refresh(client, token)
        assert response.status_code == 200
        pair = response.json()
        _use(client, pair)
        token = pair["refresh_token"]
        assert token not in seen
        seen.add(token)
        clock.advance(days=1)
    assert decode_token(token).session_started_at == started


@pytest.mark.parametrize("mint", [_sign_in, _before_upgrade])
def test_two_tabs_refreshing_together_both_stay_signed_in(
    client: TestClient, test_user: User, clock: _Clock, mint: Any
) -> None:
    """Whichever reply is stored last, the stored token keeps working."""
    shared = mint(test_user)
    first = _refresh(client, shared).json()
    _use(client, first)
    clock.advance(seconds=5)
    second = _refresh(client, shared)
    assert second.status_code == 200
    _use(client, second.json())
    clock.advance(hours=23)

    for pair in (first, second.json()):
        renewed = _refresh(client, pair["refresh_token"])
        assert renewed.status_code == 200, renewed.text


@pytest.mark.parametrize("mint", [_sign_in, _before_upgrade])
def test_lost_response_can_be_retried_hours_later(
    client: TestClient, test_user: User, clock: _Clock, mint: Any
) -> None:
    """A phone that never received the reply still holds a working token."""
    held = mint(test_user)
    assert _refresh(client, held).status_code == 200  # reply lost
    clock.advance(hours=9)
    assert _refresh(client, held).status_code == 200  # reply lost again
    clock.advance(hours=9)

    retried = _refresh(client, held)

    assert retried.status_code == 200
    _use(client, retried.json())
    clock.advance(seconds=61)
    assert _refresh(client, held).status_code == 401
    assert _refresh(client, retried.json()["refresh_token"]).status_code == 200


def test_presenting_the_new_refresh_token_also_retires_the_old_one(
    client: TestClient, test_user: User, clock: _Clock
) -> None:
    """A client that only refreshes still leaves the old token behind."""
    old = _sign_in(test_user)
    pair = _refresh(client, old).json()
    assert _refresh(client, pair["refresh_token"]).status_code == 200

    assert _refresh(client, old).status_code == 401


def test_refusal_does_not_touch_other_sign_ins(
    client: TestClient, test_user: User, clock: _Clock
) -> None:
    """Each sign-in rotates on its own."""
    laptop, phone = _sign_in(test_user), _sign_in(test_user)
    _use(client, _refresh(client, laptop).json())
    clock.advance(seconds=61)
    assert _refresh(client, laptop).status_code == 401

    assert _refresh(client, phone).status_code == 200


def test_signature_text_is_not_part_of_an_older_tokens_identity(
    test_user: User,
) -> None:
    """Another spelling of the same signature is not a new token."""
    old = _before_upgrade(test_user)
    claims = decode_token(old)

    assert refresh_token_identity(old, claims) == refresh_token_identity(
        old + "=", claims
    )
    assert refresh_token_identity(old, claims) != refresh_token_identity(
        _before_upgrade(test_user, scopes=["other"]), claims
    )


def test_a_token_refused_for_another_reason_is_not_used_up(
    client: TestClient,
    db_session: Session,
    test_user: User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Rotation happens last, so a refusal leaves the token as it was."""
    token = _sign_in(test_user)
    monkeypatch.setattr("preloop.api.auth.router.MAX_SESSION_DAYS", -1)
    assert _refresh(client, token).status_code == 401
    monkeypatch.undo()

    assert db_session.query(ConsoleSession).count() == 0


def test_expired_rows_of_the_person_are_removed(
    client: TestClient, db_session: Session, test_user: User, clock: _Clock
) -> None:
    """The table does not keep sessions whose tokens have all expired."""
    _refresh(client, _sign_in(test_user))
    clock.advance(days=8)
    _refresh(client, _sign_in(test_user))

    assert db_session.query(ConsoleSession).count() == 1


@pytest.fixture
def committed_user(db_engine: Engine) -> Iterator[User]:
    """A user other connections can see, removed again afterwards."""
    with Session(db_engine, expire_on_commit=False) as db:
        account = crud_account.create(
            db, obj_in={"organization_name": "Rotation", "is_active": True}
        )
        name = f"rotation-{uuid4().hex[:8]}"
        user = crud_user.create(
            db,
            obj_in={
                "account_id": account.id,
                "email": f"{name}@example.test",
                "username": name,
                "is_active": True,
                "email_verified": True,
                "hashed_password": "unused",
                "user_source": "local",
            },
        )
        db.commit()
        yield user
        db.delete(db.merge(user))
        db.flush()
        db.delete(db.merge(account))
        db.commit()


def test_simultaneous_refreshes_on_two_connections(
    db_engine: Engine, committed_user: User
) -> None:
    """Real parallel requests get the same replacement, never a refusal."""
    session_id, presented = uuid4(), uuid4().hex
    barrier = threading.Barrier(6)
    issued: list[str | None] = []

    def refresh() -> None:
        with Session(db_engine) as db:
            barrier.wait()
            issued.append(
                crud_console_session.rotate(
                    db,
                    session_id=session_id,
                    user_id=committed_user.id,
                    presented_jti=presented,
                    new_jti=uuid4().hex,
                    expires_at=datetime.now(UTC) + timedelta(days=7),
                )
            )

    threads = [threading.Thread(target=refresh) for _ in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=20)

    assert len(issued) == 6
    assert None not in issued
    assert len(set(issued)) == 1


def test_first_use_is_recorded_by_a_request_that_only_reads(
    db_engine: Engine, committed_user: User
) -> None:
    """The mark is written after the request released its connection."""
    session_id, new_jti = uuid4(), uuid4().hex
    with Session(db_engine) as db:
        crud_console_session.rotate(
            db,
            session_id=session_id,
            user_id=committed_user.id,
            presented_jti=uuid4().hex,
            new_jti=new_jti,
            expires_at=datetime.now(UTC) + timedelta(days=7),
        )
    with Session(db_engine) as request:
        request.get(User, committed_user.id)
        crud_console_session.note_used(request, session_id=session_id, jti=new_jti)

    with Session(db_engine) as db:
        row = db.get(ConsoleSession, session_id)
        assert row is not None
        assert row.replacement_used_at is not None
