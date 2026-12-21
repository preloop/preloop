"""A signed-in session that is not a browser sign-in gets 403 with a code.

The person is authenticated, so the second factor endpoints answer 403
``console_session_required`` instead of the 401 that made the web client
sign them out. A missing, expired or invalid token still gets 401.
"""

import uuid
from datetime import timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from preloop.api.auth.jwt import create_access_token
from preloop.models.crud import crud_cli_session
from tests import test_passkey_only as passkey_support
from tests.test_passkey_only import _access, _bearer, _context, _user

api = passkey_support.api
CODE = "console_session_required"
MESSAGE = "Sign in to the console in a browser to manage your second factor."

# Every endpoint guarded by person_session, with a body it accepts.
GUARDED: list[tuple[str, str, dict[str, Any] | None]] = [
    ("GET", "/api/v1/auth/mfa/status", None),
    ("POST", "/api/v1/auth/mfa/enroll", None),
    ("POST", "/api/v1/auth/mfa/enroll/confirm", {"code": "000000"}),
    ("POST", "/api/v1/auth/mfa/disable", {"code": "000000"}),
    ("POST", "/api/v1/auth/mfa/recovery-codes", {"code": "000000"}),
    ("POST", "/api/v1/auth/mfa/step-up", {"code": "000000"}),
    ("POST", "/api/v1/auth/webauthn/register/options", {}),
    ("POST", "/api/v1/auth/webauthn/register/verify", {"credential": {}}),
]


def _body(user: Any, path: str, body: dict[str, Any] | None) -> Any:
    """Complete a body that needs a challenge bound to this person."""
    if body is None or not path.endswith("register/verify"):
        return body
    from preloop.api.auth.webauthn_router import _issue_challenge_token

    token = _issue_challenge_token(b"synthetic", "register", str(user.person_id))
    return {**body, "challenge_token": token}


def _cli_token(db: Session, user: Any) -> str:
    """A valid token issued to the command line tool: it carries a session id."""
    session = crud_cli_session.create(db, user_id=user.id, refresh_jti=uuid.uuid4().hex)
    return create_access_token(
        data={"sub": str(user.id), "scopes": [], "sid": str(session.id)},
        auth_generation=user.auth_generation,
        auth_context=_context(user, ["password"]),
    )


def _scoped_token(user: Any) -> str:
    """A valid token that carries scopes, such as a delegated one."""
    return create_access_token(
        data={"sub": str(user.id), "scopes": ["read"]},
        auth_generation=user.auth_generation,
        auth_context=_context(user, ["password"]),
    )


def test_status_answers_by_kind_of_session(
    api: TestClient, db_session: Session
) -> None:
    """403 with a code for a CLI session, 200 for a console, 401 for none."""
    user = _user(db_session)
    path = "/api/v1/auth/mfa/status"
    refused = api.get(path, headers=_bearer(_cli_token(db_session, user)))
    assert refused.status_code == 403, refused.text
    assert refused.json()["detail"] == {"code": CODE, "message": MESSAGE}
    console = api.get(path, headers=_bearer(_access(user, ["password"])))
    assert console.status_code == 200, console.text
    assert api.get(path).status_code == 401
    expired_token = create_access_token(
        data={"sub": str(user.id), "scopes": []},
        expires_delta=timedelta(seconds=-60),
        auth_generation=user.auth_generation,
        auth_context=_context(user, ["password"]),
    )
    assert api.get(path, headers=_bearer(expired_token)).status_code == 401
    assert api.get(path, headers=_bearer("not-a-token")).status_code == 401


@pytest.mark.parametrize(("method", "path", "body"), GUARDED)
@pytest.mark.parametrize("kind", ["cli", "scoped"])
def test_every_guarded_endpoint_gives_the_same_403(
    api: TestClient,
    db_session: Session,
    method: str,
    path: str,
    body: dict[str, Any] | None,
    kind: str,
) -> None:
    """Each second factor and passkey endpoint refuses with the same code."""
    user = _user(db_session)
    token = _cli_token(db_session, user) if kind == "cli" else _scoped_token(user)
    response = api.request(
        method, path, headers=_bearer(token), json=_body(user, path, body)
    )
    assert response.status_code == 403, response.text
    assert response.json()["detail"]["code"] == CODE
