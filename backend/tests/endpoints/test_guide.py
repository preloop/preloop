"""Endpoint tests for ``/api/v1/guide/me``."""

from __future__ import annotations

import uuid
from typing import Any, Iterator

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import crud_delivery_report_policy, crud_user
from preloop.models.crud import user_guide_preference as crud_guide

BASE = "/api/v1/guide/me"


def _rows(db: Session) -> int:
    return db.execute(
        select(func.count()).select_from(models.UserGuidePreference)
    ).scalar_one()


def _client_as(db: Session, user: models.User) -> Iterator[TestClient]:
    from preloop.api.app import create_app
    from preloop.api.auth import get_current_active_user
    from preloop.models.db.session import get_db_session

    app = create_app()
    app.dependency_overrides[get_db_session] = lambda: db
    app.dependency_overrides[get_current_active_user] = lambda: user
    with TestClient(app) as client:
        yield client


def _member(db: Session, account_id: uuid.UUID) -> models.User:
    """A second person in the account, holding no roles."""
    suffix = uuid.uuid4().hex[:8]
    user = crud_user.create(
        db,
        obj_in={
            "account_id": account_id,
            "email": f"jane.doe.{suffix}@example.com",
            "username": f"jane-{suffix}",
            "full_name": "Jane Doe",
            "is_active": True,
            "email_verified": True,
            "hashed_password": "example",
            "user_source": "local",
        },
    )
    db.flush()
    return user


def test_get_without_a_row_returns_defaults_and_writes_nothing(
    client: TestClient, db_session: Session
) -> None:
    """Protects AC 2: a first read is all defaults and creates no row.

    Rejects a GET that lazily inserts a row, which would turn every Overview
    load into a write.
    """
    before = _rows(db_session)
    response = client.get(BASE)
    assert response.status_code == 200
    body = response.json()
    assert body == {
        "intent": None,
        "welcome_dismissed": False,
        "next_steps_hidden": False,
        "skipped_steps": {},
        "legacy_migrated": False,
        "delivery_report_enabled": True,
    }
    assert _rows(db_session) == before


def test_patch_intent_then_read_it_back(client: TestClient) -> None:
    """Protects AC 3: the intent the wizard sends is what the next GET returns."""
    response = client.patch(BASE, json={"intent": "flows"})
    assert response.status_code == 200
    assert response.json()["intent"] == "flows"
    assert client.get(BASE).json()["intent"] == "flows"


def test_patch_flags_map_onto_timestamps(client: TestClient) -> None:
    """``welcome_dismissed`` and ``legacy_migrated`` round-trip as booleans.

    Rejects a PATCH that stores the flag but reports it back as false, and
    one where ``welcome_dismissed: false`` does not restore the takeover.
    """
    body = client.patch(
        BASE,
        json={"welcome_dismissed": True, "legacy_migrated": True},
    ).json()
    assert body["welcome_dismissed"] is True
    assert body["legacy_migrated"] is True
    body = client.patch(BASE, json={"welcome_dismissed": False}).json()
    assert body["welcome_dismissed"] is False
    assert body["legacy_migrated"] is True


@pytest.mark.parametrize(
    "payload",
    [
        {"intent": "other"},
        {"skipped_steps": {f"step-{n}": "1" for n in range(33)}},
        {"skipped_steps": {"Not_A_Step": "1"}},
        {"skipped_steps": {"setup-budget": "x" * 129}},
        {"next_steps_hidden": True, "theme": "dark"},
    ],
    ids=["unknown-intent", "33-entries", "bad-key", "long-fingerprint", "extra-key"],
)
def test_invalid_patches_are_refused(
    client: TestClient, db_session: Session, payload: dict[str, Any]
) -> None:
    """Protects AC 3 and AC 4: each malformed body is a 422 and writes nothing.

    Rejects a server that silently ignores an unknown key or truncates an
    oversized skipped map instead of refusing it.
    """
    before = _rows(db_session)
    assert client.patch(BASE, json=payload).status_code == 422
    assert _rows(db_session) == before


def test_32_skipped_entries_are_accepted(client: TestClient) -> None:
    """The cap is inclusive: 32 entries fit, so the 422 above is the 33rd."""
    skipped = {f"step-{n}": "1" for n in range(32)}
    response = client.patch(BASE, json={"skipped_steps": skipped})
    assert response.status_code == 200
    assert response.json()["skipped_steps"] == skipped


def test_one_users_patch_never_changes_anothers_row(
    client: TestClient, db_session: Session, test_user: Any
) -> None:
    """Protects AC 5: the row written is always the caller's own.

    Rejects an endpoint that keys the row by account instead of by user.
    """
    other = _member(db_session, test_user.account_id)
    crud_guide.upsert(db_session, user_id=other.id, changes={"intent": "govern"})
    assert client.patch(BASE, json={"intent": "flows"}).status_code == 200
    assert crud_guide.get(db_session, user_id=other.id).intent == "govern"
    assert crud_guide.get(db_session, user_id=test_user.id).intent == "flows"


def test_unauthenticated_requests_are_401(db_session: Session) -> None:
    """Protects AC 5: no session means no guide state, read or write."""
    from preloop.api.app import create_app
    from preloop.models.db.session import get_db_session

    app = create_app()
    app.dependency_overrides[get_db_session] = lambda: db_session
    with TestClient(app) as anon:
        assert anon.get(BASE).status_code == 401
        assert anon.patch(BASE, json={"intent": "flows"}).status_code == 401


def test_delivery_report_enabled_matches_the_subscription(
    client: TestClient, db_session: Session, test_user: Any
) -> None:
    """Protects AC 6: the guide and the subscription agree on the flag.

    Rejects a guide that reads its own copy of the policy and so still says
    ``true`` after the account turned the report off.
    """
    from preloop.models.crud import crud_account

    account = crud_account.get(db_session, id=test_user.account_id)
    account.primary_user_id = test_user.id
    crud_delivery_report_policy.save_overrides(
        db_session, account_id=test_user.account_id, overrides={"enabled": False}
    )
    db_session.flush()
    subscription = client.get("/api/v1/delivery-report/subscription").json()
    guide = client.get(BASE).json()
    assert subscription["report_enabled"] is False
    assert guide["delivery_report_enabled"] is subscription["report_enabled"]


def test_delivery_report_enabled_is_null_without_view_flows(
    db_session: Session, test_user: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Protects AC 6: a caller who cannot read flows learns nothing about the report.

    With roles enforced, a member holding no role lacks ``view_flows``. Rejects
    a guide that returns the account's flag to them anyway.
    """
    from preloop.utils import permissions

    monkeypatch.setattr(permissions, "members_have_full_access", lambda: False)
    member = _member(db_session, test_user.account_id)
    for client in _client_as(db_session, member):
        response = client.get(BASE)
        assert response.status_code == 200
        assert response.json()["delivery_report_enabled"] is None
