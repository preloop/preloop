"""Server-owned security markers at browser authentication boundaries."""

from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from preloop.api.auth.jwt import decode_token
from preloop.api.auth.observation import AuthObservation
from preloop.api.auth.router import router
from preloop.config import settings
from preloop.models.db.session import get_db_session


def test_registration_login_and_rotation(
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
    auth_observations: list[AuthObservation],
) -> None:
    app = FastAPI()
    app.include_router(router, prefix="/auth")
    app.dependency_overrides[get_db_session] = lambda: db_session
    monkeypatch.setattr(
        "preloop.api.auth.router.complete_new_account_setup_background",
        lambda **kw: None,
    )
    monkeypatch.setattr(settings, "require_email_verification", False)
    monkeypatch.setattr(settings, "registration_enabled", True)
    name = "sample" + uuid4().hex[:12]
    credentials = {"username": name, "password": "test-password-123"}
    with TestClient(app) as client:
        signup = client.post(
            "/auth/register", json={**credentials, "email": name + "@example.com"}
        )
        assert signup.status_code == 201
        uid = UUID(signup.json()["id"])
        assert auth_observations == [AuthObservation(uid, None, True)]
        failed = client.post(
            "/auth/token/json", json={**credentials, "password": "wrong-password"}
        )
        assert failed.status_code == 401
        assert len(auth_observations) == 1
        for path, kind in [("/auth/token", "data"), ("/auth/token/json", "json")]:
            login = client.post(path, **{kind: credentials})
            assert login.status_code == 200
            session_id = UUID(
                decode_token(login.json()["access_token"]).claims["login_session_id"]
            )
            assert auth_observations[-1] == AuthObservation(uid, session_id, False)
            refresh = client.post(
                "/auth/refresh", json={"refresh_token": login.json()["refresh_token"]}
            )
            assert refresh.status_code == 200
            assert auth_observations[-1] == AuthObservation(uid, session_id, False)
        assert len(auth_observations) == 5
