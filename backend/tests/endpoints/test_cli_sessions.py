"""Per-login CLI sessions: revocable CLI JWTs (issue #839, slice 2).

These run the real OAuth and auth routers against the test database. A CLI
login creates a ``cli_session`` row; revoking it through ``/oauth/revoke``,
``DELETE /auth/sessions/cli/{id}`` or refresh-token reuse rules must stop
both the access and the refresh token of that login, and no other login.
"""

import time
from datetime import UTC, datetime, timedelta
from typing import Any, Iterator
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from preloop.api.auth import auth_router
from preloop.api.auth.jwt import (
    MAX_SESSION_DAYS,
    create_access_token,
    create_refresh_token,
    decode_token,
    get_user_from_token_if_valid_sync,
)

# Imported at module level: the client fixture patches get_db_session, and a
# first import under that patch would bind the mock into the route signature.
from preloop.api.endpoints.flow_reviews import human_session
from preloop.api.endpoints.oauth_server import router as oauth_router
from preloop.models.crud import console_session as rotation
from preloop.models.crud import crud_cli_session
from preloop.models.db.session import get_db_session
from preloop.models.models.user import User
from preloop.services.authentication_policy import switched_authentication


class _NoCloseSession:
    """Hand the shared test session to code that closes what it opens."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def close(self) -> None:
        """Keep the per-test transaction open."""

    def __getattr__(self, name: str) -> Any:
        return getattr(self._session, name)


@pytest.fixture
def client(db_session: Session) -> Iterator[TestClient]:
    app = FastAPI()
    app.include_router(oauth_router)
    app.include_router(auth_router, prefix="/api/v1/auth")
    app.dependency_overrides[get_db_session] = lambda: db_session
    with patch(
        "preloop.models.db.session.get_db_session",
        side_effect=lambda: iter([_NoCloseSession(db_session)]),
    ):
        yield TestClient(app)


def _cli_login(
    client: TestClient,
    user: User,
    *,
    hostname: str = "laptop.example.com",
    user_agent: str = "preloop-cli/0.17.0",
) -> dict:
    """Run the no-PKCE code exchange the CLI uses and return the tokens."""
    db_code = MagicMock()
    db_code.is_used = False
    db_code.expires_at = time.time() + 600
    db_code.redirect_uri = "http://127.0.0.1:9999/callback"
    db_code.code_challenge = ""
    db_code.client_id = "cli"
    db_code.user_id = user.id
    db_code.account_id = user.account_id
    db_code.auth_generation = user.auth_generation
    db_code.auth_context = {
        "amr": ["password"],
        "auth_account_id": str(user.account_id),
        "nsg": user.non_sso_auth_generation,
    }
    with patch(
        "preloop.models.crud.oauth_mcp_token.crud_oauth_mcp_auth_code"
    ) as auth_codes:
        auth_codes.get_by_code.return_value = db_code
        response = client.post(
            "/oauth/token",
            data={
                "grant_type": "authorization_code",
                "code": "code",
                "client_id": "cli",
                "redirect_uri": db_code.redirect_uri,
                "device_name": hostname,
            },
            headers={"User-Agent": user_agent},
        )
    assert response.status_code == 200, response.text
    return response.json()


def _refresh(client: TestClient, refresh_token: str):
    return client.post(
        "/oauth/token",
        data={"grant_type": "refresh_token", "refresh_token": refresh_token},
    )


def _me(client: TestClient, access_token: str):
    return client.get(
        "/api/v1/auth/users/me",
        headers={"Authorization": f"Bearer {access_token}"},
    )


def test_cli_login_records_session_and_binds_both_tokens(client, db_session, test_user):
    tokens = _cli_login(client, test_user)

    access = decode_token(tokens["access_token"])
    refresh = decode_token(tokens["refresh_token"])
    assert access.sid is not None
    assert access.sid == refresh.sid
    assert access.jti is None
    assert refresh.jti

    rows = crud_cli_session.list_active(db_session, user_id=test_user.id)
    assert [str(row.id) for row in rows] == [access.sid]
    assert rows[0].refresh_jti == refresh.jti
    assert rows[0].hostname == "laptop.example.com"
    assert rows[0].user_agent == "preloop-cli/0.17.0"
    assert _me(client, tokens["access_token"]).status_code == 200


def test_oauth_revoke_with_refresh_token_kills_refresh_and_access(client, test_user):
    tokens = _cli_login(client, test_user)

    revoked = client.post("/oauth/revoke", data={"token": tokens["refresh_token"]})

    assert revoked.status_code == 200
    assert revoked.json() == {"status": "revoked"}
    assert _refresh(client, tokens["refresh_token"]).json()["error"] == (
        "invalid_grant"
    )
    assert _me(client, tokens["access_token"]).status_code == 401


def test_oauth_revoke_with_access_token_kills_the_whole_login(client, test_user):
    tokens = _cli_login(client, test_user)

    revoked = client.post("/oauth/revoke", data={"token": tokens["access_token"]})

    assert revoked.status_code == 200
    assert _me(client, tokens["access_token"]).status_code == 401
    assert _refresh(client, tokens["refresh_token"]).status_code == 400


def test_revoking_one_login_leaves_the_other_signed_in(client, test_user):
    laptop = _cli_login(client, test_user, hostname="laptop")
    server = _cli_login(client, test_user, hostname="build-host")

    client.post("/oauth/revoke", data={"token": laptop["refresh_token"]})

    assert _me(client, laptop["access_token"]).status_code == 401
    assert _me(client, server["access_token"]).status_code == 200
    assert _refresh(client, server["refresh_token"]).status_code == 200


def test_revoked_session_access_token_fails_websocket_style_auth(
    client, db_session, test_user
):
    tokens = _cli_login(client, test_user)
    assert get_user_from_token_if_valid_sync(tokens["access_token"], db_session)

    client.post("/oauth/revoke", data={"token": tokens["refresh_token"]})

    assert get_user_from_token_if_valid_sync(tokens["access_token"], db_session) is None


def test_refresh_rotates_and_rejects_reuse_of_old_refresh_token(
    client, db_session, test_user
):
    tokens = _cli_login(client, test_user)
    first = _refresh(client, tokens["refresh_token"])
    assert first.status_code == 200
    rotated = first.json()

    old = decode_token(tokens["refresh_token"])
    new = decode_token(rotated["refresh_token"])
    assert new.sid == old.sid
    assert new.jti != old.jti

    reuse = _refresh(client, tokens["refresh_token"])
    assert reuse.status_code == 400
    assert reuse.json()["error"] == "invalid_grant"
    assert _refresh(client, rotated["refresh_token"]).status_code == 200


def test_refresh_with_sid_but_no_jti_is_rejected(client, test_user):
    tokens = _cli_login(client, test_user)
    sid = decode_token(tokens["refresh_token"]).sid
    forged = create_access_token(
        {"sub": str(test_user.id), "scopes": [], "refresh": True, "sid": sid},
        expires_delta=timedelta(days=1),
    )

    assert _refresh(client, forged).status_code == 400


def test_legacy_cli_refresh_token_moves_onto_a_session(client, db_session, test_user):
    legacy = create_access_token(
        {"sub": str(test_user.id), "scopes": [], "refresh": True},
        expires_delta=timedelta(days=365),
    )

    response = _refresh(client, legacy)

    assert response.status_code == 200
    body = response.json()
    sid = decode_token(body["refresh_token"]).sid
    assert sid is not None
    assert [
        str(r.id)
        for r in crud_cli_session.list_active(db_session, user_id=test_user.id)
    ] == [sid]
    client.post("/oauth/revoke", data={"token": body["refresh_token"]})
    assert _me(client, body["access_token"]).status_code == 401


def _old_cli_token(user: User) -> str:
    """A command line refresh token from before sessions existed."""
    return create_access_token(
        {"sub": str(user.id), "scopes": [], "refresh": True},
        expires_delta=timedelta(days=365),
    )


def test_old_cli_login_has_no_session_end(client, test_user, monkeypatch):
    """The limit of a switched pair is never applied to a plain CLI login."""
    ticks = iter(range(int(time.time()), int(time.time()) + 10_000))
    monkeypatch.setattr(
        "preloop.api.endpoints.oauth_server.time.time", lambda: next(ticks)
    )

    response = _refresh(client, _old_cli_token(test_user))

    assert response.status_code == 200, response.text
    left = _expires(response.json()["refresh_token"]) - datetime.now(UTC)
    assert left > timedelta(days=364)


def test_old_cli_refresh_token_upgrades_only_once(client, db_session, test_user):
    """The upgrade moves the login to its session; the old token is then used."""
    legacy = _old_cli_token(test_user)
    upgraded = _refresh(client, legacy).json()
    assert _me(client, upgraded["access_token"]).status_code == 200
    later = rotation.utcnow() + timedelta(minutes=2)

    with patch.object(rotation, "utcnow", lambda: later):
        again = _refresh(client, legacy)

    assert again.status_code == 400
    assert again.json()["error"] == "invalid_grant"
    assert len(crud_cli_session.list_active(db_session, user_id=test_user.id)) == 1
    assert _refresh(client, upgraded["refresh_token"]).status_code == 200


def test_old_cli_token_can_be_retried_after_a_lost_reply(client, test_user):
    """A client that never got its new pair upgrades with the old token later."""
    legacy = _old_cli_token(test_user)
    lost = _refresh(client, legacy).json()
    later = rotation.utcnow() + timedelta(hours=9)

    with patch.object(rotation, "utcnow", lambda: later):
        retried = _refresh(client, legacy)

    assert retried.status_code == 200, retried.text
    pair = retried.json()
    assert (
        decode_token(pair["refresh_token"]).jti
        == decode_token(lost["refresh_token"]).jti
    )
    assert _me(client, pair["access_token"]).status_code == 200
    assert _refresh(client, pair["refresh_token"]).status_code == 200
    assert _refresh(client, legacy).status_code == 400


def test_parallel_commands_upgrade_an_old_cli_token_together(
    client, db_session, test_user
):
    """Both commands end with the same token, whichever one is stored last."""
    legacy = _old_cli_token(test_user)
    first = _refresh(client, legacy)
    second = _refresh(client, legacy)

    assert first.status_code == second.status_code == 200
    stored = [decode_token(r.json()["refresh_token"]) for r in (first, second)]
    assert stored[0].sid == stored[1].sid
    assert stored[0].jti == stored[1].jti
    assert len(crud_cli_session.list_active(db_session, user_id=test_user.id)) == 1


def test_revoked_upgrade_cannot_be_repeated(client, test_user):
    """Logging out of the upgraded login also ends the old token."""
    legacy = _old_cli_token(test_user)
    upgraded = _refresh(client, legacy).json()
    client.post("/oauth/revoke", data={"token": upgraded["refresh_token"]})

    assert _refresh(client, legacy).status_code == 400


def _before_rotation(user: User, *, age_days: int = 0, **context: Any) -> str:
    """A console refresh token in the format used before rotation."""
    started = int(time.time()) - age_days * 86400
    return create_access_token(
        {"sub": str(user.id), "scopes": [], "refresh": True, "sat": started},
        expires_delta=timedelta(days=7),
        auth_context=context or None,
    )


@pytest.mark.parametrize(
    "mint", [lambda user: create_refresh_token(str(user.id)), _before_rotation]
)
def test_console_refresh_token_cannot_become_a_cli_session(
    client, db_session, test_user, mint
):
    """A console sign-in stays one, and the attempt does not use it up."""
    console = mint(test_user)

    response = _refresh(client, console)

    assert response.status_code == 400
    assert response.json()["error"] == "invalid_grant"
    assert crud_cli_session.list_active(db_session, user_id=test_user.id) == []
    refreshed = client.post("/api/v1/auth/refresh", json={"refresh_token": console})
    assert refreshed.status_code == 200


def _switched_pair(db: Session, claims: dict, user: User) -> str:
    """Mint what ``POST /auth/switch-account`` returns for these claims."""
    context = switched_authentication(
        db, user, claims=claims, source_account_id=uuid4()
    )
    return create_refresh_token(str(user.id), auth_context=context)


def test_cli_account_switch_still_binds_to_a_session(client, db_session, test_user):
    """Released clients trade the pair of an account switch for a session."""
    login = decode_token(_cli_login(client, test_user)["access_token"])
    pair = _switched_pair(db_session, login.claims, test_user)

    bound = _refresh(client, pair)

    assert bound.status_code == 200, bound.text
    sid = decode_token(bound.json()["refresh_token"]).sid
    assert sid is not None and sid != login.sid
    assert _refresh(client, bound.json()["refresh_token"]).status_code == 200


def test_console_account_switch_does_not_bind(client, db_session, test_user):
    """Switching accounts in the console does not make a command line login."""
    claims = {"amr": ["password"]}

    response = _refresh(client, _switched_pair(db_session, claims, test_user))

    assert response.status_code == 400


def test_account_switch_from_before_the_upgrade_still_binds(client, test_user):
    """Old clients keep an unbound pair until its first refresh, once."""
    pair = _before_rotation(
        test_user, amr=["password"], auth_account_id=str(uuid4()), nsg=0
    )

    assert _refresh(client, pair).status_code == 200


def _expires(token: str) -> datetime:
    return datetime.fromtimestamp(decode_token(token).claims["exp"], UTC)


def test_account_switch_from_before_the_upgrade_keeps_its_session_end(
    client, db_session, test_user
):
    """It may come from the console, so it ends when that session would have."""
    age = MAX_SESSION_DAYS - 2
    end = datetime.now(UTC) + timedelta(days=2, minutes=1)
    pair = _before_rotation(
        test_user,
        age_days=age,
        amr=["password"],
        auth_account_id=str(uuid4()),
        nsg=test_user.non_sso_auth_generation,
    )

    bound = _refresh(client, pair).json()
    renewed = _refresh(client, bound["refresh_token"]).json()
    claims = decode_token(renewed["access_token"]).claims
    switched = _refresh(client, _switched_pair(db_session, claims, test_user)).json()

    for tokens in (bound, renewed, switched):
        assert _expires(tokens["refresh_token"]) <= end


def test_account_switch_past_its_session_end_does_not_bind(
    client, db_session, test_user
):
    """A session that is over in the console is over here too."""
    pair = _before_rotation(
        test_user,
        age_days=MAX_SESSION_DAYS + 1,
        amr=["password"],
        auth_account_id=str(uuid4()),
        nsg=0,
    )

    assert _refresh(client, pair).status_code == 400
    assert crud_cli_session.list_active(db_session, user_id=test_user.id) == []


def test_oauth_revoke_for_jwt_without_session_still_does_not_claim_success(
    client, test_user
):
    console_refresh = create_access_token(
        {"sub": str(test_user.id), "scopes": [], "refresh": True},
        expires_delta=timedelta(days=1),
    )

    response = client.post("/oauth/revoke", data={"token": console_refresh})

    assert response.status_code == 400
    assert response.json()["error"] == "unsupported_token_type"


def test_console_refresh_endpoint_rejects_cli_session_refresh_token(client, test_user):
    tokens = _cli_login(client, test_user)

    response = client.post(
        "/api/v1/auth/refresh", json={"refresh_token": tokens["refresh_token"]}
    )

    assert response.status_code == 401


def test_list_cli_sessions_marks_current_and_hides_revoked(client, test_user):
    laptop = _cli_login(client, test_user, hostname="laptop")
    server = _cli_login(client, test_user, hostname="build-host")
    gone = _cli_login(client, test_user, hostname="old-host")
    client.post("/oauth/revoke", data={"token": gone["refresh_token"]})

    response = client.get(
        "/api/v1/auth/sessions/cli",
        headers={"Authorization": f"Bearer {laptop['access_token']}"},
    )

    assert response.status_code == 200
    rows = {row["hostname"]: row for row in response.json()}
    assert set(rows) == {"laptop", "build-host"}
    assert rows["laptop"]["current"] is True
    assert rows["build-host"]["current"] is False
    assert rows["build-host"]["id"] == decode_token(server["access_token"]).sid


def test_delete_cli_session_revokes_only_that_session(client, test_user):
    laptop = _cli_login(client, test_user, hostname="laptop")
    server = _cli_login(client, test_user, hostname="build-host")
    server_sid = decode_token(server["access_token"]).sid
    auth = {"Authorization": f"Bearer {laptop['access_token']}"}

    response = client.delete(f"/api/v1/auth/sessions/cli/{server_sid}", headers=auth)

    assert response.status_code == 204
    assert _me(client, server["access_token"]).status_code == 401
    assert _refresh(client, server["refresh_token"]).status_code == 400
    assert _me(client, laptop["access_token"]).status_code == 200
    again = client.delete(f"/api/v1/auth/sessions/cli/{server_sid}", headers=auth)
    assert again.status_code == 404


def test_delete_cli_session_of_another_user_is_not_found(
    client, test_user, test_viewer_user
):
    mine = _cli_login(client, test_user)
    theirs = _cli_login(client, test_viewer_user)
    their_sid = decode_token(theirs["access_token"]).sid

    response = client.delete(
        f"/api/v1/auth/sessions/cli/{their_sid}",
        headers={"Authorization": f"Bearer {mine['access_token']}"},
    )

    assert response.status_code == 404
    assert _me(client, theirs["access_token"]).status_code == 200


def test_oauth_revoke_with_unknown_session_returns_success(client, test_user):
    token = create_access_token(
        {"sub": str(test_user.id), "scopes": [], "sid": str(uuid4())},
        expires_delta=timedelta(minutes=5),
    )

    response = client.post("/oauth/revoke", data={"token": token})

    assert response.status_code == 200
    assert _me(client, token).status_code == 401


def test_revoke_all_marks_every_cli_session_revoked(client, db_session, test_user):
    laptop = _cli_login(client, test_user, hostname="laptop")
    _cli_login(client, test_user, hostname="build-host")

    response = client.post(
        "/api/v1/auth/sessions/revoke-all",
        headers={"Authorization": f"Bearer {laptop['access_token']}"},
    )

    assert response.status_code == 200
    db_session.expire_all()
    assert crud_cli_session.list_active(db_session, user_id=test_user.id) == []
    fresh = _cli_login(client, test_user, hostname="new-host")
    listed = client.get(
        "/api/v1/auth/sessions/cli",
        headers={"Authorization": f"Bearer {fresh['access_token']}"},
    )
    assert [row["hostname"] for row in listed.json()] == ["new-host"]


def test_oauth_revoke_with_expired_cli_token_revokes_its_session(
    client, db_session, test_user
):
    tokens = _cli_login(client, test_user)
    refresh = decode_token(tokens["refresh_token"])
    expired = create_access_token(
        {
            "sub": str(test_user.id),
            "scopes": [],
            "refresh": True,
            "sid": refresh.sid,
            "jti": refresh.jti,
        },
        expires_delta=timedelta(minutes=-5),
    )

    response = client.post("/oauth/revoke", data={"token": expired})

    assert response.status_code == 200
    db_session.expire_all()
    assert crud_cli_session.list_active(db_session, user_id=test_user.id) == []
    assert _me(client, tokens["access_token"]).status_code == 401


def test_cli_login_token_cannot_make_flow_review_decisions(
    client, db_session, test_user
):
    """Only a console session may set a review grant or decide a proposal."""
    probe = FastAPI()
    probe.dependency_overrides[get_db_session] = lambda: db_session

    @probe.get("/probe")
    def _probe(user: User = Depends(human_session)) -> dict:
        return {"id": str(user.id)}

    cli_token = _cli_login(client, test_user)["access_token"]
    console_token = create_access_token(
        {"sub": str(test_user.id), "scopes": []},
        expires_delta=timedelta(minutes=5),
        auth_generation=test_user.auth_generation,
        auth_context={
            "amr": ["password"],
            "auth_account_id": str(test_user.account_id),
            "nsg": test_user.non_sso_auth_generation,
        },
    )
    probe_client = TestClient(probe)

    def call(token: str):
        return probe_client.get("/probe", headers={"Authorization": f"Bearer {token}"})

    with patch(
        "preloop.models.db.session.get_db_session",
        side_effect=lambda: iter([_NoCloseSession(db_session)]),
    ):
        cli = call(cli_token)
        console = call(console_token)

    assert cli.status_code == 403
    assert cli.json()["detail"] == "Sign in to review flow changes"
    assert console.status_code == 200, console.text
