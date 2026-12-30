"""Every push names its switch, carries its links and drops dead tokens."""

import json
import uuid
from contextlib import ExitStack
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any, Callable, Optional, get_args
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import budget_notice, crud_budget_policy
from preloop.models.crud import notification_preferences as crud_preferences
from preloop.models.models.notification_preferences import NotificationSwitch
from preloop.services import (
    approval_service,
    budget_delivery,
    flow_failure_alerts,
    push_notifications,
    push_proxy,
)
from preloop.services import policy_notice_delivery as delivery
from preloop.services.push_notifications import dead_tokens, fcm_service, test_send
from preloop.services.push_notifications.dead_tokens import is_dead_apns_token
from preloop.services.push_notifications.notification_payloads import (
    NotificationPayloadBuilder,
)

IPHONE, IPAD = "a" * 64, "b" * 64
ANDROID = "cXqNs9TgQ1mR2vB3nK4pLd:APA91b" + "Z" * 134

Transport = Callable[..., Any]


@pytest.fixture
def owner(db_session: Session, test_user: models.User) -> models.User:
    """A person with two iPhones or iPads and one Android phone."""
    prefs = crud_preferences.get_or_create(db_session, test_user.id)
    prefs.enable_mobile_push = True
    for token in (IPHONE, IPAD):
        prefs.add_device_token("ios", token)
    prefs.add_device_token("android", ANDROID)
    db_session.flush()
    return test_user


def send(
    db: Session,
    owner: models.User,
    *,
    apns: Optional[Transport] = None,
    fcm: Optional[Transport] = None,
    proxy: Optional[Transport] = None,
    **kwargs: Any,
) -> tuple[int, AsyncMock, AsyncMock, AsyncMock]:
    """Send one push over mocked transports, pruning in the test's session."""
    apns_send = AsyncMock(side_effect=apns, return_value=(True, 200, None))
    fcm_send = AsyncMock(side_effect=fcm, return_value={"success": True})
    proxy_send = AsyncMock(side_effect=proxy, return_value={"success": True})
    client = None if proxy else MagicMock(send_notification=apns_send)
    session = MagicMock()
    session.return_value.return_value.__enter__.return_value = db
    session.return_value.return_value.__exit__.return_value = False
    with ExitStack() as stack:
        for target, name, value in (
            (push_notifications, "get_apns_service", lambda *_: client),
            (push_notifications, "is_fcm_configured", lambda: not proxy),
            (push_notifications, "send_fcm_notification", fcm_send),
            (push_proxy, "is_push_proxy_configured", lambda: bool(proxy)),
            (push_proxy, "send_push_via_proxy", proxy_send),
            (dead_tokens, "get_session_factory", session),
        ):
            stack.enter_context(patch.object(target, name, value))
        message = {"title": "T", "body": "B", "data": {"type": "x"}, **kwargs}
        sent = delivery.send_push_to_owners(db, [owner], **message)
    return sent, apns_send, fcm_send, proxy_send


def test_every_device_receives(db_session: Session, owner: models.User) -> None:
    """Both iOS devices and the Android phone get the push."""
    sent, apns, fcm, _ = send(db_session, owner)
    assert sent == 3
    assert [c.kwargs["device_token"] for c in apns.await_args_list] == [IPHONE, IPAD]
    assert fcm.await_args.kwargs["token"] == ANDROID


@pytest.mark.parametrize("switch", get_args(NotificationSwitch))
def test_a_switch_silences_its_kind_and_no_other(
    db_session: Session, owner: models.User, switch: str
) -> None:
    """Turning one switch off leaves the other kinds on."""
    prefs = crud_preferences.get_by_user(db_session, owner.id)
    assert prefs is not None
    setattr(prefs, switch, False)
    db_session.flush()
    for kind in get_args(NotificationSwitch):
        sent = send(db_session, owner, preference=kind)[0]
        assert sent == (0 if kind == switch else 3), kind


def test_a_sender_that_names_no_switch_keeps_the_general_one(
    db_session: Session, owner: models.User
) -> None:
    """Existing callers still respect ``notify_when_needed``."""
    prefs = crud_preferences.get_by_user(db_session, owner.id)
    assert prefs is not None
    prefs.notify_when_needed = False
    db_session.flush()
    assert send(db_session, owner)[0] == 0


def test_an_unknown_switch_is_refused(db_session: Session, owner: models.User) -> None:
    """A misspelled name must not push people who opted out."""
    with pytest.raises(ValueError, match="notify_budget"):
        send(db_session, owner, preference="notify_budget")


def test_without_subtitle_the_payload_is_unchanged(
    db_session: Session, owner: models.User
) -> None:
    """The exact bytes and arguments of a push that sets no subtitle."""
    _, apns, fcm, _ = send(db_session, owner, thread_id="t", category="C")
    assert json.dumps(apns.await_args.kwargs["payload"]) == (
        '{"aps": {"alert": {"title": "T", "body": "B"}, "sound": "default", '
        '"thread-id": "t", "category": "C"}, "data": {"type": "x", "category": "C"}}'
    )
    assert fcm.await_args.kwargs == {
        "token": ANDROID,
        "title": "T",
        "body": "B",
        "data": {"type": "x", "category": "C"},
        "priority": "normal",
    }


def test_subtitle_reaches_every_transport(
    db_session: Session, owner: models.User
) -> None:
    """APNs shows it in the alert; the others hand it on, shortened."""
    long = "s" * 400
    _, apns, fcm, _ = send(db_session, owner, subtitle=long)
    alert = apns.await_args.kwargs["payload"]["aps"]["alert"]
    assert alert == {"title": "T", "subtitle": "s" * 180, "body": "B"}
    assert fcm.await_args.kwargs["subtitle"] == "s" * 180

    proxied = send(
        db_session, owner, subtitle="s", proxy=lambda **_: {"success": True}
    )[3]
    assert [c.kwargs["subtitle"] for c in proxied.await_args_list] == ["s"] * 3
    plain = send(db_session, owner, proxy=lambda **_: {"success": True})[3]
    assert all("subtitle" not in c.kwargs for c in plain.await_args_list)


@pytest.mark.parametrize("subtitle", [None, "Worker of Release prep"])
def test_fcm_message_carries_subtitle_as_data(subtitle: Optional[str]) -> None:
    """Android has no subtitle field, so the app reads ``data.subtitle``."""
    with patch("firebase_admin.messaging.send", return_value="projects/p/m") as sender:
        result = fcm_service._send_fcm_sync(
            ANDROID, "T", "B", {"type": "x"}, "normal", subtitle
        )
    assert result["success"], result
    expected = {"type": "x", **({"subtitle": subtitle} if subtitle else {})}
    assert sender.call_args.args[0].data == expected


@pytest.mark.asyncio
async def test_proxy_request_carries_subtitle_only_when_given(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A hosted instance sees the same request as before without one."""
    monkeypatch.setattr(push_proxy, "PUSH_PROXY_URL", "https://push.example.com")
    monkeypatch.setattr(push_proxy, "PUSH_PROXY_API_KEY", "key")
    response = MagicMock(status_code=200)
    response.json.return_value = {"success": True}
    post = AsyncMock(return_value=response)
    message = dict(platform="ios", device_token=IPHONE, title="T", body="B")
    with patch("httpx.AsyncClient.post", post):
        await push_proxy.send_push_via_proxy(**message)
        await push_proxy.send_push_via_proxy(**message, subtitle="S")
    plain, titled = (call.kwargs["json"] for call in post.await_args_list)
    assert plain == {**message, "data": {}}
    assert titled == {**plain, "subtitle": "S"}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "answer,dead",
    [
        ({"should_prune": True}, True),
        ({"should_prune": False}, False),
        ({"should_prune": None}, False),
        ({"should_prune": "true"}, False),
        ({}, False),
    ],
)
async def test_proxy_verdict_on_the_token_is_passed_on(
    monkeypatch: pytest.MonkeyPatch, answer: dict[str, Any], dead: bool
) -> None:
    """An older proxy sends no verdict, which means that the token stays."""
    monkeypatch.setattr(push_proxy, "PUSH_PROXY_URL", "https://push.example.com")
    monkeypatch.setattr(push_proxy, "PUSH_PROXY_API_KEY", "key")
    response = MagicMock(status_code=200)
    response.json.return_value = {"success": False, "error": "E", **answer}
    with patch("httpx.AsyncClient.post", AsyncMock(return_value=response)):
        result = await push_proxy.send_push_via_proxy(
            platform="android", device_token=ANDROID, title="T", body="B"
        )
    assert result == {"success": False, "error": "E", "should_prune": dead}


def test_ios_behind_the_proxy_gets_category_and_thread_id(
    db_session: Session, owner: models.User
) -> None:
    """Without them the push has no action buttons and is not grouped."""

    def proxy(**_: Any) -> dict[str, Any]:
        return {"success": True}

    calls = send(db_session, owner, proxy=proxy, thread_id="t", category="C")[3]
    sent = {c.kwargs["device_token"]: c.kwargs for c in calls.await_args_list}
    for token in (IPHONE, IPAD):
        assert (sent[token]["category"], sent[token]["thread_id"]) == ("C", "t")
    # Android reads its category from the data.
    assert not {"category", "thread_id"} & sent[ANDROID].keys()
    assert sent[ANDROID]["data"]["category"] == "C"


@pytest.mark.parametrize(
    "status,reason,environment,dead",
    [
        (410, "Unregistered", "production", True),
        (410, None, None, True),
        (None, "Unregistered", None, True),
        (400, "BadDeviceToken", None, True),
        (400, "BadDeviceToken", "sandbox", False),
        (403, "InvalidProviderToken", None, False),
        (500, None, None, False),
        (0, "timeout", None, False),
    ],
)
def test_dead_apns_tokens(
    status: Optional[int], reason: Optional[str], environment: Optional[str], dead: bool
) -> None:
    """A server fault never costs a device its registration."""
    assert is_dead_apns_token(status, reason, environment) is dead


@pytest.mark.parametrize("proxied", [False, True])
def test_a_dead_token_is_removed_and_the_others_stay(
    db_session: Session, owner: models.User, proxied: bool
) -> None:
    """One iPad is gone: the iPhone and the Android phone stay registered."""

    def apns(*, device_token: str, **_: Any) -> tuple[bool, int, Optional[str]]:
        gone = device_token == IPAD
        return (False, 410, "Unregistered") if gone else (True, 200, None)

    def proxy(*, device_token: str, **_: Any) -> dict[str, Any]:
        gone = device_token == IPAD
        return {"success": not gone, "error": "Unregistered" if gone else None}

    assert send(db_session, owner, apns=apns, proxy=proxy if proxied else None)[0] == 2
    assert crud_preferences.get_device_tokens(db_session, owner.id) == [IPHONE, ANDROID]


def test_dead_fcm_token_is_removed_but_an_outage_is_not(
    db_session: Session, owner: models.User
) -> None:
    """Only the verdict of the FCM error classification removes a token."""
    send(db_session, owner, fcm=lambda **_: {"success": False, "should_prune": False})
    assert ANDROID in crud_preferences.get_device_tokens(db_session, owner.id)
    send(db_session, owner, fcm=lambda **_: {"success": False, "should_prune": True})
    assert crud_preferences.get_device_tokens(db_session, owner.id) == [IPHONE, IPAD]


@pytest.mark.parametrize("answer", [{"should_prune": True}, {}])
def test_dead_android_token_behind_the_proxy(
    db_session: Session,
    owner: models.User,
    monkeypatch: pytest.MonkeyPatch,
    answer: dict[str, Any],
) -> None:
    """From the HTTP answer of the proxy to the stored tokens."""
    monkeypatch.setattr(push_proxy, "PUSH_PROXY_URL", "https://push.example.com")
    monkeypatch.setattr(push_proxy, "PUSH_PROXY_API_KEY", "key")
    real_send = push_proxy.send_push_via_proxy

    async def post(_client: Any, _url: str, **request: Any) -> MagicMock:
        failed = request["json"]["platform"] == "android"
        response = MagicMock(status_code=200)
        response.json.return_value = (
            {"success": False, "error": "E", **answer} if failed else {"success": True}
        )
        return response

    monkeypatch.setattr("httpx.AsyncClient.post", post)
    assert send(db_session, owner, proxy=real_send)[0] == 2
    kept = crud_preferences.get_device_tokens(db_session, owner.id)
    assert kept == ([IPHONE, IPAD] if answer else [IPHONE, IPAD, ANDROID])


@pytest.mark.asyncio
async def test_escalation_removes_dead_tokens() -> None:
    """An escalation contact may never get a normal approval push."""
    from tests.services.test_apns_environment_routing import _approval_fixtures

    service = approval_service.ApprovalService(AsyncMock(), "https://app.test")
    service._record_event = AsyncMock()  # type: ignore[method-assign]
    request, workflow = _approval_fixtures()
    request.external_url = None
    user_id = uuid.uuid4()
    workflow.escalation_user_ids = [user_id]
    workflow.escalation_team_ids = None
    client = MagicMock()
    client.send_notification = AsyncMock(
        side_effect=[(False, 410, "Unregistered"), (True, 200, None)]
    )
    loop = MagicMock()
    loop.run_in_executor = AsyncMock(
        return_value=(
            {user_id},
            [(user_id, IPAD, None), (user_id, IPHONE, None)],
            [(user_id, ANDROID)],
        )
    )
    with (
        patch("asyncio.get_event_loop", return_value=loop),
        patch.object(push_notifications, "get_apns_service", return_value=client),
        patch.object(push_notifications, "is_fcm_configured", return_value=True),
        patch.object(
            push_notifications,
            "send_fcm_notification",
            AsyncMock(return_value={"success": False, "should_prune": True}),
        ),
    ):
        result = await service._send_push_notification(
            request, workflow, escalated=True
        )
    assert (result["sent"], result["invalid_tokens_removed"]) == (1, 2)
    assert loop.run_in_executor.await_args.args[1:] == (
        dead_tokens.remove_dead_tokens,
        [(user_id, IPAD), (user_id, ANDROID)],
    )


@pytest.mark.asyncio
async def test_escalation_behind_the_proxy() -> None:
    """iPhones get buttons and grouping; a dead Android token is removed."""
    from tests.services.test_apns_environment_routing import _approval_fixtures

    service = approval_service.ApprovalService(AsyncMock(), "https://app.test")
    service._record_event = AsyncMock()  # type: ignore[method-assign]
    request, workflow = _approval_fixtures()
    request.external_url = None
    user_id = uuid.uuid4()
    workflow.escalation_user_ids = [user_id]
    workflow.escalation_team_ids = None
    loop = MagicMock()
    loop.run_in_executor = AsyncMock(
        return_value=({user_id}, [(user_id, IPHONE, None)], [(user_id, ANDROID)])
    )
    dead = {"success": False, "error": "E", "should_prune": True}
    proxy = AsyncMock(side_effect=[{"success": True}, dead])
    with (
        patch("asyncio.get_event_loop", return_value=loop),
        patch.object(push_notifications, "get_apns_service", return_value=None),
        patch.object(push_notifications, "is_fcm_configured", return_value=False),
        patch.object(push_proxy, "is_push_proxy_configured", return_value=True),
        patch.object(push_proxy, "send_push_via_proxy", proxy),
    ):
        await service._send_push_notification(request, workflow, escalated=True)
    ios = proxy.await_args_list[0].kwargs
    assert ios["category"]
    assert ios["thread_id"] == "approval-requests"
    assert loop.run_in_executor.await_args.args[1:] == (
        dead_tokens.remove_dead_tokens,
        [(user_id, ANDROID)],
    )


@pytest.mark.parametrize(
    "ids,url",
    [(["newest", "older"], "/console/runs/newest"), ([], "/console/flows")],
)
def test_flow_failure_opens_the_newest_run(ids: list[str], url: str) -> None:
    """The push lands on the run; without one it opens Flows as before."""
    flow = SimpleNamespace(id=uuid.uuid4(), account_id=uuid.uuid4(), name="Nightly")
    streak = flow_failure_alerts.FailureStreak(count=2, execution_ids=ids)
    with (
        patch.object(
            delivery,
            "policy_owners",
            return_value=[SimpleNamespace(id=uuid.uuid4(), email="member@example.com")],
        ),
        patch.object(delivery, "send_push_to_owners", return_value=0) as push,
    ):
        flow_failure_alerts.deliver_failure_alert(
            MagicMock(), flow=flow, streak=streak, threshold=3
        )
    assert push.call_args.kwargs["preference"] == "notify_flow_failures"
    data = push.call_args.kwargs["data"]
    assert (data["url"], data["account_id"]) == (url, str(flow.account_id))
    assert (data["type"], data["flow_id"]) == ("flow_failure_alert", str(flow.id))


BUDGET = dict(
    limit_type="hard",
    subject_type="account",
    period="monthly",
    limit_usd=50.0,
    current_spend_usd=41.2,
    body="B",
)


def test_budget_limit_payload_without_new_fields_is_unchanged() -> None:
    """The exact bytes that a caller unaware of the new fields sends."""
    facts = (
        '"type": "budget_limit_exceeded", "limit_type": "hard", "subject_type": '
        '"account", "period": "monthly", "limit_usd": 50.0, "current_spend_usd": 41.2'
    )
    payload = NotificationPayloadBuilder.budget_limit_exceeded(**BUDGET)  # type: ignore[arg-type]
    assert json.dumps(payload, ensure_ascii=False) == (
        '{"aps": {"alert": {"title": "Budget Hard Limit Exceeded", "subtitle": '
        '"account · monthly", "body": "B"}, "sound": "default", "category": '
        '"BUDGET_ALERT", "thread-id": "budget-alerts", "interruption-level": '
        f'"time-sensitive"}}, {facts}, "data": {{{facts}}}}}'
    )


def test_budget_limit_payload_names_and_opens_the_budget() -> None:
    """The new fields are in the data that the apps read."""
    payload = NotificationPayloadBuilder.budget_limit_exceeded(
        **BUDGET,  # type: ignore[arg-type]
        subtitle="Reviews",
        budget_name="Reviews",
        resets_at=datetime(2027, 1, 1, tzinfo=UTC),
        policy_id="p1",
        account_id="a1",
    )
    assert payload["aps"]["alert"]["subtitle"] == "Reviews"
    new = {
        "budget_name": "Reviews",
        "resets_at": "2027-01-01T00:00:00+00:00",
        "policy_id": "p1",
        "url": "/console/spend/budgets?policy=p1",
        "account_id": "a1",
    }
    assert new.items() <= payload["data"].items()
    assert payload["data"].items() <= payload.items()


@pytest.mark.parametrize("on", [True, False])
@pytest.mark.parametrize(
    "period,start,resets_at",
    [
        ("monthly", datetime(2026, 12, 1, tzinfo=UTC), "2027-01-01T00:00:00+00:00"),
        ("all_time", None, None),
    ],
)
def test_budget_push_respects_its_switch_and_names_the_budget(
    db_session: Session,
    owner: models.User,
    on: bool,
    period: str,
    start: Optional[datetime],
    resets_at: Optional[str],
) -> None:
    """Budgets have their own switch, whatever the general one says."""
    prefs = crud_preferences.get_by_user(db_session, owner.id)
    assert prefs is not None
    prefs.enable_email = False
    prefs.notify_when_needed = not on
    prefs.notify_budgets = on
    policy = crud_budget_policy.create(
        db_session,
        obj_in=dict(
            account_id=owner.account_id,
            subject_type="user",
            subject_id=owner.id,
            period=models.BudgetPeriod(period),
            soft_limit_usd=40,
            hard_limit_usd=50,
            reviewed_delivery=True,
            notify_on_soft=True,
            notification_user_ids=[owner.id],
        ),
    )
    budget_notice.enqueue(
        db_session, policy, start=start, spent=41.2, projected=None, kinds=["warning"]
    )
    row = budget_notice.claim(db_session, now=datetime.now(UTC))
    assert row is not None
    with patch.object(budget_delivery, "send_push_to_owners", return_value=1) as push:
        _, mobile = budget_delivery._deliver(db_session, row)
    if not on:
        assert mobile == "disabled"
        push.assert_not_called()
        return
    assert mobile == "sent"
    assert push.call_args.kwargs["preference"] == "notify_budgets"
    expected = {
        "type": "budget",
        "url": f"/console/spend/budgets?policy={policy.id}",
        "budget_name": owner.full_name,
        "current_spend_usd": 41.2,
        "limit_usd": 50.0,
        "policy_id": str(policy.id),
        "account_id": str(owner.account_id),
        **({"resets_at": resets_at} if resets_at else {}),
    }
    assert push.call_args.kwargs["data"] == expected


@pytest.mark.parametrize("on", [True, False])
@pytest.mark.parametrize(
    "scope,kind,warn_at",
    [
        ("user", "warning", 40),
        ("team", "warning", 40),
        ("user", "test:1", 40),
        ("team", "test:1", None),
    ],
)
def test_estimate_budget_push_respects_the_switch_and_names_no_limit(
    db_session: Session,
    owner: models.User,
    on: bool,
    scope: str,
    kind: str,
    warn_at: Optional[float],
) -> None:
    """An alert on estimated usage is a budget push, but neither limit nor bill."""
    prefs = crud_preferences.get_by_user(db_session, owner.id)
    assert prefs is not None
    prefs.enable_email = False
    prefs.notify_when_needed = not on
    prefs.notify_budgets = on
    team = models.Team(account_id=owner.account_id, name="Platform")
    db_session.add(team)
    db_session.flush()
    subject, name = (
        (team.id, "Platform") if scope == "team" else (owner.id, owner.full_name)
    )
    policy = crud_budget_policy.create(
        db_session,
        obj_in=dict(
            account_id=owner.account_id,
            subject_type=f"{scope}_estimate",
            subject_id=subject,
            period=models.BudgetPeriod.monthly,
            soft_limit_usd=warn_at,
            reviewed_delivery=True,
            notify_on_soft=True,
            notification_user_ids=[owner.id],
        ),
    )
    budget_notice.enqueue(
        db_session,
        policy,
        start=datetime(2026, 12, 1, tzinfo=UTC),
        spent=41.2,
        projected=None,
        kinds=[kind],
    )
    row = budget_notice.claim(db_session, now=datetime.now(UTC))
    assert row is not None
    with patch.object(budget_delivery, "send_push_to_owners", return_value=1) as push:
        _, mobile = budget_delivery._deliver(db_session, row)
    if not on:
        assert mobile == "disabled"
        push.assert_not_called()
        return
    assert mobile == "sent"
    sent = push.call_args.kwargs
    assert sent["preference"] == "notify_budgets"
    assert "estimated usage" in sent["title"].lower()
    assert "Basis: estimate" in sent["body"] and "not a bill" in sent["body"]
    assert sent["data"] == {
        "type": "budget",
        "url": f"/console/spend/budgets?policy={policy.id}",
        "budget_name": name,
        "current_spend_usd": 41.2,
        "policy_id": str(policy.id),
        "account_id": str(owner.account_id),
        "resets_at": "2027-01-01T00:00:00+00:00",
    }


@pytest.mark.parametrize("kind", ["approval", "question"])
def test_test_push_names_the_account(kind: Any) -> None:
    """The diagnostic push has the shape of a real one."""
    payload = test_send.build_test_payload(kind, "r1", "a1")
    assert payload["data"]["account_id"] == "a1"


def test_policy_notice_names_the_account() -> None:
    """The app can switch to the account the notice belongs to."""
    hit = SimpleNamespace(
        id=uuid.uuid4(), account_id=uuid.uuid4(), rule_id="r", excerpt="e", target="t"
    )
    data = delivery.build_push_payload(hit)["data"]  # type: ignore[arg-type]
    assert data["account_id"] == str(hit.account_id)
