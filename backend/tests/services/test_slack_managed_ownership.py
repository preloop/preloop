"""One Slack workspace moving between Preloop accounts through the managed app."""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import time
from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from preloop.api.endpoints import chat, chat_setup
from preloop.models import models
from preloop.services.chat_providers import ChatProviderError

WORKSPACE = "TEXAMPLE"
SECRET = "fixture-signing-secret"


@pytest.fixture
def rig(monkeypatch: pytest.MonkeyPatch) -> Iterator[SimpleNamespace]:
    """Two accounts sharing one managed Slack app and one event URL."""
    url = os.getenv("CHAT_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Requires isolated CHAT_TEST_DATABASE_URL")
    engine = create_engine(url)
    factory = sessionmaker(bind=engine)
    users: dict[str, SimpleNamespace] = {}
    with factory() as db:
        # A crashed earlier run must not leave a managed row owning the workspace.
        db.query(models.ChatConnection).filter_by(
            workspace_id=WORKSPACE, slack_oauth_install=True
        ).delete()
        for label in ("a", "b"):
            account = models.Account(organization_name=f"Synthetic {label}")
            db.add(account)
            db.flush()
            user = models.User(
                account_id=account.id,
                username=f"{label}-{uuid4().hex}",
                email=f"{label}@example.com",
                hashed_password="unused",
                is_active=True,
            )
            db.add(user)
            db.flush()
            users[label] = SimpleNamespace(
                id=user.id, account_id=account.id, person_id=user.person_id
            )
        db.commit()
    current = {"user": users["a"]}
    app = FastAPI()
    app.include_router(chat_setup.router, prefix="/api/v1")
    app.include_router(chat.router, prefix="/api/v1")

    def sessions() -> Iterator[Any]:
        with factory() as db:
            yield db

    app.dependency_overrides[chat_setup.get_db_session] = sessions
    app.dependency_overrides[chat.get_db_session] = sessions
    app.dependency_overrides[chat_setup.manager] = lambda: current["user"]
    monkeypatch.setattr(chat_setup, "oauth_configured", lambda: True)
    monkeypatch.setenv("CHAT_SLACK_CLIENT_ID", "synthetic")
    monkeypatch.setenv("CHAT_SLACK_CLIENT_SECRET", "synthetic")
    monkeypatch.setenv("CHAT_SLACK_SIGNING_SECRET", SECRET)
    monkeypatch.setenv(
        "CHAT_SLACK_REDIRECT_URI",
        "https://preloop.example.com/api/v1/chat/setup/slack/callback",
    )
    monkeypatch.setattr(
        chat_setup,
        "discover",
        AsyncMock(
            return_value={
                "name": "Example workspace",
                "bot_user_id": "UBOT",
                "workspaces": [{"id": WORKSPACE, "name": "Example workspace"}],
            }
        ),
    )
    yield SimpleNamespace(app=app, factory=factory, users=users, current=current)
    with factory() as db:
        for user in users.values():
            db.query(models.Account).filter_by(id=user.account_id).delete()
        # A person outlives its memberships; a leftover one keeps the address
        # taken for later tests in the same database.
        db.query(models.Person).filter(
            models.Person.id.in_([user.person_id for user in users.values()])
        ).delete(synchronize_session=False)
        db.commit()
    engine.dispose()


def _signed(body: dict[str, Any]) -> tuple[bytes, dict[str, str]]:
    raw = json.dumps(body).encode()
    stamp = str(int(time.time()))
    digest = hmac.new(SECRET.encode(), f"v0:{stamp}:".encode() + raw, hashlib.sha256)
    return raw, {
        "Content-Type": "application/json",
        "X-Slack-Request-Timestamp": stamp,
        "X-Slack-Signature": "v0=" + digest.hexdigest(),
    }


async def _send(rig: SimpleNamespace, body: dict[str, Any]) -> httpx.Response:
    raw, headers = _signed(body)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=rig.app), base_url="https://example.com"
    ) as client:
        return await client.post(
            "/api/v1/chat/slack/events", content=raw, headers=headers
        )


async def _message(rig: SimpleNamespace) -> httpx.Response:
    return await _send(
        rig,
        {
            "type": "event_callback",
            "team_id": WORKSPACE,
            "event_id": "Ev" + uuid4().hex[:12].upper(),
            "event_time": int(time.time()),
            "event": {
                "type": "message",
                "channel_type": "im",
                "user": "UEXAMPLE",
                "channel": "DEXAMPLE",
                "text": "hello",
                "ts": "1720000000.000100",
            },
        },
    )


async def _lifecycle(
    rig: SimpleNamespace, kind: str, event_time: float | None = None
) -> httpx.Response:
    event: dict[str, Any] = {"type": kind}
    if kind == "tokens_revoked":
        event["tokens"] = {"oauth": [], "bot": ["UBOT"]}
    return await _send(
        rig,
        {
            "type": "event_callback",
            "team_id": WORKSPACE,
            "event_id": "Ev" + uuid4().hex[:12].upper(),
            "event_time": int(event_time if event_time is not None else time.time()),
            "event": event,
        },
    )


async def _install(
    rig: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
    label: str,
    token: str,
) -> httpx.Response:
    """Run Add to Slack, the OAuth callback and Finish for one account."""
    rig.current["user"] = rig.users[label]
    monkeypatch.setattr(
        chat_setup,
        "_exchange_slack",
        AsyncMock(return_value={"access_token": token, "team": {"id": WORKSPACE}}),
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=rig.app),
        base_url="https://preloop.example.com",
    ) as client:
        started = await client.post("/api/v1/chat/setup/slack/oauth")
        assert started.status_code == 200, started.text
        state = parse_qs(urlsplit(started.json()["authorization_url"]).query)["state"]
        callback = await client.get(
            "/api/v1/chat/setup/slack/callback",
            params={"state": state[0], "code": "synthetic-code"},
        )
        assert callback.status_code == 200, callback.text
        return await client.post(
            f"/api/v1/chat/setup/{started.json()['id']}/finish",
            json={"workspace_id": WORKSPACE},
        )


def _connections(rig: SimpleNamespace, label: str) -> list[models.ChatConnection]:
    with rig.factory() as db:
        return (
            db.query(models.ChatConnection)
            .filter_by(account_id=rig.users[label].account_id)
            .all()
        )


def _work(rig: SimpleNamespace, label: str) -> int:
    with rig.factory() as db:
        return (
            db.query(models.ChatWork)
            .filter_by(account_id=rig.users[label].account_id)
            .count()
        )


def _probe(monkeypatch: pytest.MonkeyPatch, result: bool | Exception) -> AsyncMock:
    probe = AsyncMock(
        side_effect=result if isinstance(result, Exception) else None,
        return_value=result,
    )
    monkeypatch.setattr(chat_setup, "slack_token_revoked", probe, raising=False)
    return probe


@pytest.mark.asyncio
@pytest.mark.parametrize("notice", ["app_uninstalled", "tokens_revoked"])
async def test_uninstall_then_other_account_install_routes_only_to_new_owner(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, notice: str
) -> None:
    """A installs, the workspace uninstalls, B installs: events reach only B."""
    _probe(monkeypatch, False)
    first = await _install(rig, monkeypatch, "a", "xoxb-first")
    assert first.status_code == 201, first.text
    assert (await _message(rig)).status_code == 200
    assert _work(rig, "a") == 1
    (owned,) = _connections(rig, "a")
    with rig.factory() as db:
        db.add(
            models.ChatConversationBinding(
                account_id=owned.account_id,
                connection_id=owned.id,
                scope="dm:UEXAMPLE",
                external_user_id="UEXAMPLE",
                owner_user_id=rig.users["a"].id,
                conversation_id=uuid4(),
            )
        )
        db.commit()

    retired = await _lifecycle(rig, notice)
    assert retired.status_code == 200, retired.text
    assert [row.enabled for row in _connections(rig, "a")] == [False]
    with rig.factory() as db:
        binding = (
            db.query(models.ChatConversationBinding)
            .filter_by(connection_id=owned.id)
            .one()
        )
        assert binding.closed is True
    # Slack sends nothing after uninstall; a stray event finds no owner.
    assert (await _message(rig)).status_code == 404

    second = await _install(rig, monkeypatch, "b", "xoxb-second")
    assert second.status_code == 201, second.text
    assert (await _message(rig)).status_code == 200
    assert (_work(rig, "a"), _work(rig, "b")) == (1, 1)

    # A retried lifecycle notice from before B's install must not retire B.
    late = await _lifecycle(rig, notice, event_time=time.time() - 3600)
    assert late.status_code == 200
    assert [row.enabled for row in _connections(rig, "b")] == [True]
    assert (await _message(rig)).status_code == 200
    assert (_work(rig, "a"), _work(rig, "b")) == (1, 2)


@pytest.mark.asyncio
async def test_missed_uninstall_releases_workspace_when_old_token_is_revoked(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A never saw the uninstall; B's install proves A's token is dead."""
    probe = _probe(monkeypatch, False)
    assert (await _install(rig, monkeypatch, "a", "xoxb-first")).status_code == 201
    probe = _probe(monkeypatch, True)
    second = await _install(rig, monkeypatch, "b", "xoxb-second")
    assert second.status_code == 201, second.text
    assert probe.await_args.args == ("xoxb-first",)
    assert [row.enabled for row in _connections(rig, "a")] == [False]
    assert (await _message(rig)).status_code == 200
    assert (_work(rig, "a"), _work(rig, "b")) == (0, 1)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("token", "probe_result"),
    [
        ("xoxb-first", True),  # Slack returned the same live installation token
        ("xoxb-second", False),  # Old token still works: still installed
        ("xoxb-second", ChatProviderError("Slack unavailable")),  # Unknown
    ],
)
async def test_live_or_unknown_installation_keeps_owner_and_refuses_takeover(
    rig: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
    token: str,
    probe_result: bool | Exception,
) -> None:
    """Without proof the old token is revoked, the workspace stays with A."""
    _probe(monkeypatch, False)
    assert (await _install(rig, monkeypatch, "a", "xoxb-first")).status_code == 201
    probe = _probe(monkeypatch, probe_result)
    second = await _install(rig, monkeypatch, "b", token)
    assert second.status_code == 409, second.text
    assert "already" in second.json()["detail"]
    if token == "xoxb-first":
        probe.assert_not_awaited()
    assert [row.enabled for row in _connections(rig, "a")] == [True]
    assert _connections(rig, "b") == []
    assert (await _message(rig)).status_code == 200
    assert (_work(rig, "a"), _work(rig, "b")) == (1, 0)


@pytest.mark.asyncio
async def test_lifecycle_notice_for_other_workspace_or_bot_changes_nothing(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Revocations name a workspace and bot; unrelated ones leave A in place."""
    _probe(monkeypatch, False)
    assert (await _install(rig, monkeypatch, "a", "xoxb-first")).status_code == 201
    other = await _send(
        rig,
        {
            "type": "event_callback",
            "team_id": "TOTHER",
            "event_id": "EvOTHER",
            "event_time": int(time.time()),
            "event": {"type": "app_uninstalled"},
        },
    )
    assert other.status_code == 200
    user_only = await _send(
        rig,
        {
            "type": "event_callback",
            "team_id": WORKSPACE,
            "event_id": "EvUSER",
            "event_time": int(time.time()),
            "event": {
                "type": "tokens_revoked",
                "tokens": {"oauth": ["UEXAMPLE"], "bot": []},
            },
        },
    )
    assert user_only.status_code == 200
    other_bot = await _send(
        rig,
        {
            "type": "event_callback",
            "team_id": WORKSPACE,
            "event_id": "EvOTHERBOT",
            "event_time": int(time.time()),
            "event": {
                "type": "tokens_revoked",
                "tokens": {"oauth": [], "bot": ["UOTHER"]},
            },
        },
    )
    assert other_bot.status_code == 200
    assert [row.enabled for row in _connections(rig, "a")] == [True]
    unsigned = await httpx.AsyncClient(
        transport=httpx.ASGITransport(app=rig.app), base_url="https://example.com"
    ).post(
        "/api/v1/chat/slack/events",
        json={"type": "event_callback", "team_id": WORKSPACE, "event": {}},
    )
    assert unsigned.status_code == 401
    assert [row.enabled for row in _connections(rig, "a")] == [True]


def test_managed_manifest_subscribes_to_lifecycle_events() -> None:
    """The managed app must receive uninstall and revocation notices."""
    from preloop.services.chat_setup import slack_manifest

    managed = slack_manifest("https://example.com/events", managed=True)
    events = managed["settings"]["event_subscriptions"]["bot_events"]
    assert {"app_uninstalled", "tokens_revoked"} <= set(events)
    manual = slack_manifest("https://example.com/events")
    assert manual["settings"]["event_subscriptions"]["bot_events"] == [
        "message.im",
        "app_mention",
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status", "body", "expected"),
    [
        (200, {"ok": True, "team_id": WORKSPACE}, False),
        (200, {"ok": False, "error": "token_revoked"}, True),
        (200, {"ok": False, "error": "invalid_auth"}, True),
        (200, {"ok": False, "error": "account_inactive"}, True),
        # An expired rotating token may still have a valid refresh token.
        (200, {"ok": False, "error": "token_expired"}, ChatProviderError),
        (200, {"ok": False, "error": "ratelimited"}, ChatProviderError),
        (503, {"ok": False, "error": "token_revoked"}, ChatProviderError),
    ],
)
async def test_token_check_only_reports_definitive_revocation(
    monkeypatch: pytest.MonkeyPatch,
    status: int,
    body: dict[str, Any],
    expected: bool | type[Exception],
) -> None:
    """Only Slack's revoked-token answers release a workspace."""
    from preloop.services import slack_oauth

    seen: list[httpx.Request] = []

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(status, json=body)

    real = httpx.AsyncClient
    monkeypatch.setattr(
        slack_oauth.httpx,
        "AsyncClient",
        lambda **kwargs: real(transport=httpx.MockTransport(answer), **kwargs),
    )
    if isinstance(expected, bool):
        assert await slack_oauth.slack_token_revoked("xoxb-old") is expected
    else:
        with pytest.raises(expected):
            await slack_oauth.slack_token_revoked("xoxb-old")
    assert str(seen[0].url) == "https://slack.com/api/auth.test"
    assert seen[0].headers["authorization"] == "Bearer xoxb-old"
