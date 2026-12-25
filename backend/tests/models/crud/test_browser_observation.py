"""Browser observations stay separate from ordinary user telemetry."""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy.orm import Session
from starlette.requests import Request

from preloop.api.auth.observation import AuthObservation, mark_auth_success
from preloop.models import models
from preloop.models.crud import browser_observation, crud_account, crud_user


def test_server_owned_boundary() -> None:
    request = Request({"type": "http"})
    uid, sid = uuid4(), uuid4()
    mark_auth_success(request, uid, {"sub": str(uid)})
    assert not hasattr(request.state, "auth_observation")
    mark_auth_success(request, uid, registration=True)
    assert request.state.auth_observation == AuthObservation(uid, None, True)
    mark_auth_success(request, uid, {"login_session_id": str(sid), "other": "ignored"})
    assert request.state.auth_observation == AuthObservation(uid, sid, False)


def test_same_browser_links_sessions_and_accounts(
    db_session: Session, test_user: models.User
) -> None:
    db = db_session
    account = crud_account.create(
        db, obj_in={"organization_name": "Another", "is_active": True}
    )
    other = crud_user.create(
        db,
        obj_in={
            "account_id": account.id,
            "email": "other@example.com",
            "username": "other",
            "is_active": True,
            "hashed_password": "unused",
        },
    )
    now = datetime.now(UTC)
    first = now - timedelta(days=100)
    for user, browser, session, moment in [
        (test_user, "a", None, first),
        (test_user, "a", "b", now),
        (test_user, "a", "b", first),
        (test_user, "a", "d", now),
        (other, "a", "c", now),
        (other, "f", "c", now),
    ]:
        browser_observation.record(
            db,
            user_id=user.id,
            browser_key=browser * 64,
            session_key=session * 64 if session else None,
            registration=session is None,
            now=moment,
        )
    links = browser_observation.admin_links(
        db, account_id=test_user.account_id, since=first
    )
    assert [row.user_id for row in links] == [test_user.id, other.id]
    assert links[0].registration and links[0].session_count == 2
    assert links[0].first_seen == first and links[0].last_seen == now
    assert links[1].session_count == 1
    assert browser_observation.admin_links(db, account_id=uuid4(), since=first) == []
    assert browser_observation.prune(db, before=now) == 1
    assert (
        browser_observation.prune(db, before=now + timedelta(days=1), batch_size=2) == 2
    )
    with pytest.raises(ValueError):
        browser_observation.record(
            db,
            user_id=test_user.id,
            browser_key="cookie",
            session_key=None,
            registration=True,
            now=now,
        )
