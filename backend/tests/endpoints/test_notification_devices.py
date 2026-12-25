"""Each device keeps its own push token, and its pairing key follows it."""

import threading
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any, Optional
from unittest.mock import AsyncMock, patch

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import crud_account, crud_user
from preloop.models.crud import notification_preferences as crud_preferences
from preloop.models.models.notification_preferences import (
    MAX_DEVICE_TOKENS,
    NotificationPreferences,
)

URL = "/api/v1/notification-preferences"
IPHONE, IPHONE_NEW, IPAD, WORK_PHONE = ("a" * 64, "b" * 64, "c" * 64, "d" * 64)
ANDROID = "cXqNs9TgQ1mR2vB3nK4pLd:APA91b" + "Z" * 134

Pair = Callable[[Optional[str]], models.ApiKey]


@pytest.fixture
def pair(client: TestClient, db_session: Session) -> Pair:
    """Pair a device by QR code and return the key it signs in with."""

    def _pair(token: Optional[str]) -> models.ApiKey:
        code = client.get(f"{URL}/me/qr-code").json()["token"]
        with patch(
            "preloop.services.websocket_manager.manager.broadcast_json",
            new_callable=AsyncMock,
        ):
            paired = client.post(
                f"{URL}/register-via-token?token={code}",
                json={
                    "platform": "ios",
                    "token": token,
                    "device_name": f"Phone {uuid.uuid4()}",
                },
            )
        assert paired.status_code == 200, paired.text
        key = db_session.get(models.ApiKey, uuid.UUID(paired.json()["api_key_id"]))
        assert key is not None
        return key

    return _pair


@contextmanager
def signed_in_with(user: models.User, key: models.ApiKey) -> Iterator[None]:
    """Make requests as the device that holds ``key``."""
    user._auth_api_key = key  # type: ignore[attr-defined]
    try:
        yield
    finally:
        del user._auth_api_key  # type: ignore[attr-defined]


def register(client: TestClient, token: str, platform: str = "ios") -> list[str]:
    """Register a token and return every stored token, oldest first."""
    response = client.post(
        f"{URL}/me/register-device", json={"platform": platform, "token": token}
    )
    assert response.status_code == 200, response.text
    return [device["token"] for device in response.json()["mobile_device_tokens"]]


def test_two_ios_devices_and_an_android_all_stay(client: TestClient) -> None:
    """A second device of one platform does not take the pushes from the first."""
    assert register(client, IPHONE) == [IPHONE]
    assert register(client, IPAD) == [IPHONE, IPAD]
    assert register(client, ANDROID, "android") == [IPHONE, IPAD, ANDROID]


def test_the_same_token_is_stored_once(client: TestClient) -> None:
    """An app registers on every launch; that is still one device."""
    register(client, IPHONE)
    register(client, IPAD)
    assert register(client, IPHONE) == [IPAD, IPHONE]


def test_a_new_token_without_a_pairing_key_is_a_new_device(client: TestClient) -> None:
    """After a password sign-in only the token identifies the device."""
    register(client, IPHONE)
    assert register(client, IPHONE_NEW) == [IPHONE, IPHONE_NEW]


def test_a_rotated_token_replaces_only_that_devices_token(
    client: TestClient, test_user: models.User, pair: Pair
) -> None:
    """The iPhone's new token leaves the iPad's token and key alone."""
    iphone_key, ipad_key = pair(IPHONE), pair(IPAD)

    with signed_in_with(test_user, iphone_key):
        assert register(client, IPHONE_NEW) == [IPAD, IPHONE_NEW]

    assert iphone_key.scopes == ["decide_approvals", {"device_token": IPHONE_NEW}]
    assert ipad_key.scopes == ["decide_approvals", {"device_token": IPAD}]


def test_log_out_after_a_rotation_revokes_the_key(
    client: TestClient, db_session: Session, test_user: models.User, pair: Pair
) -> None:
    """The key follows every rotation, so removing the last token ends it."""
    iphone_key, ipad_key = pair(IPHONE), pair(IPAD)
    iphone_id, ipad_id = iphone_key.id, ipad_key.id
    with signed_in_with(test_user, iphone_key):
        register(client, IPHONE_NEW)
        assert register(client, WORK_PHONE) == [IPAD, WORK_PHONE]
        removed = client.delete(f"{URL}/me/device/{WORK_PHONE}")

    assert removed.status_code == 200, removed.text
    assert [d["token"] for d in removed.json()["mobile_device_tokens"]] == [IPAD]
    db_session.expire_all()
    assert db_session.get(models.ApiKey, iphone_id) is None
    assert db_session.get(models.ApiKey, ipad_id) is not None


def test_an_older_key_of_the_same_phone_follows_too(
    client: TestClient, db_session: Session, test_user: models.User, pair: Pair
) -> None:
    """A phone paired twice has two keys; logging out revokes both."""
    ids = [pair(IPHONE).id, pair(IPHONE).id]
    newest = db_session.get(models.ApiKey, ids[1])
    assert newest is not None
    with signed_in_with(test_user, newest):
        register(client, IPHONE_NEW)
        client.delete(f"{URL}/me/device/{IPHONE_NEW}")
    db_session.expire_all()
    assert [db_session.get(models.ApiKey, key_id) for key_id in ids] == [None, None]


def test_other_keys_do_not_become_pairing_keys(
    client: TestClient, db_session: Session, test_user: models.User, pair: Pair
) -> None:
    """A normal API key that registers a token is neither linked nor replaced."""
    key = pair(IPHONE)
    key.scopes = ["read"]
    db_session.flush()
    with signed_in_with(test_user, key):
        assert register(client, IPAD) == [IPHONE, IPAD]
    assert key.scopes == ["read"]


def test_the_list_is_bounded_and_drops_the_longest_silent_token() -> None:
    """Registering again keeps a device; the one unheard of longest goes."""
    prefs = NotificationPreferences()
    for number in range(MAX_DEVICE_TOKENS):
        prefs.add_device_token("ios", f"token-{number}")
    prefs.add_device_token("ios", "token-0")
    prefs.add_device_token("ios", "one-more")
    tokens = prefs.get_device_tokens()
    assert len(tokens) == MAX_DEVICE_TOKENS
    assert "token-0" in tokens and "one-more" in tokens
    assert "token-1" not in tokens


@pytest.mark.parametrize("has_preferences", [True, False])
def test_two_devices_registering_at_once_are_both_kept(
    db_engine: Engine, has_preferences: bool
) -> None:
    """The second writer waits for the first, also when neither finds a row."""
    with Session(db_engine) as db:
        account = crud_account.create(
            db, obj_in={"organization_name": f"devices-{uuid.uuid4()}"}
        )
        user = crud_user.create(
            db,
            obj_in={
                "account_id": account.id,
                "username": f"devices-{uuid.uuid4()}",
                "email": f"{uuid.uuid4()}@example.com",
                "hashed_password": "x",
            },
        )
        if has_preferences:
            crud_preferences.get_or_create(db, user.id)
        db.commit()
        user_id, account_id = user.id, account.id

    errors: list[Any] = []

    def second() -> None:
        try:
            with Session(db_engine) as db:
                crud_preferences.add_device_token(db, user_id, "ios", IPAD)
                db.commit()
        except Exception as exc:  # reported on the test's thread below
            errors.append(exc)

    try:
        with Session(db_engine) as db:
            crud_preferences.add_device_token(db, user_id, "ios", IPHONE)
            worker = threading.Thread(target=second)
            worker.start()
            worker.join(timeout=0.5)
            assert worker.is_alive()
            db.commit()
        worker.join(timeout=10)
        assert not worker.is_alive() and not errors
        with Session(db_engine) as db:
            assert crud_preferences.get_device_tokens(db, user_id) == [IPHONE, IPAD]
    finally:
        with Session(db_engine) as db:
            db.delete(db.get(models.User, user_id))
            db.delete(db.get(models.Account, account_id))
            db.commit()
