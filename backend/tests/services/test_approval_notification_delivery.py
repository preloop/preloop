"""Approval notifications arrive at once, offer a decision and stop when settled."""

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, Mock, patch
from uuid import uuid4

import pytest
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import crud_approval_request, notification_preferences
from preloop.models.db.session import SyncApprovalSession
from preloop.services import approval_service as service_module
from preloop.services.approval_service import (
    ApprovalService,
    _send_android_push_transport,
)
from preloop.services.push_notifications.apns_service import APNsService
from preloop.services.push_notifications.fcm_service import _send_fcm_sync
from preloop.services.push_notifications.notification_payloads import (
    NotificationPayloadBuilder,
)
from tests.services import test_chat_backend as fixtures

fixture_db = fixtures.fixture_db
IOS_TOKEN = "a" * 64
ANDROID_TOKEN = "cXqNs9TgQ1mR2vB3nK4pLd:APA91b" + "Z" * 134


def pending(**values: Any) -> models.ApprovalRequest:
    """Build an ordinary request of medium priority."""
    return models.ApprovalRequest(
        id=uuid4(),
        account_id=uuid4(),
        tool_name="pay",
        tool_args={"amount": 25, "currency": "EUR"},
        summary="Pay 25 EUR to Example Ltd",
        status="pending",
        requested_at=datetime.utcnow(),
        expires_at=datetime.utcnow() + timedelta(minutes=5),
        **values,
    )


@pytest.mark.asyncio
async def test_ordinary_request_is_pushed_for_immediate_delivery() -> None:
    """Power-saving delivery let phones hold a request back until opened."""
    user_id = uuid4()
    request = pending()
    loop = MagicMock()
    loop.run_in_executor = AsyncMock(
        return_value=(
            [user_id],
            [(user_id, IOS_TOKEN, None)],
            [(user_id, ANDROID_TOKEN)],
        )
    )
    apns = Mock(send_notification=AsyncMock(return_value=(True, 200, None)))
    fcm = AsyncMock(return_value={"success": True})
    push = "preloop.services.push_notifications"
    with (
        patch("asyncio.get_event_loop", return_value=loop),
        patch(f"{push}.get_apns_service", return_value=apns),
        patch(f"{push}.select_apns_service", return_value=apns),
        patch(f"{push}.is_fcm_configured", return_value=True),
        patch(f"{push}.send_fcm_notification", fcm),
    ):
        result = await ApprovalService(
            AsyncMock(), "https://app.example.com"
        )._send_push_notification(
            request, models.ApprovalWorkflow(approver_user_ids=[user_id])
        )

    assert result["sent"] == 2
    sent = apns.send_notification.await_args.kwargs
    assert sent["priority"] == 10
    deadline = request.expires_at.replace(tzinfo=UTC)
    assert sent["expiration"] == int(deadline.timestamp())
    assert sent["payload"]["aps"]["category"] == "APPROVAL_REQUEST"
    assert fcm.await_args.kwargs["priority"] == "high"


@pytest.mark.asyncio
async def test_apns_stops_at_the_deadline() -> None:
    """The deadline travels as a header, and only when there is one."""
    service = APNsService("TEAM", "KEY", "com.example.app", auth_key="fake")
    client = MagicMock()
    client.__aenter__ = AsyncMock(return_value=client)
    client.__aexit__ = AsyncMock(return_value=None)
    client.post = AsyncMock(return_value=MagicMock(status_code=200))
    with (
        patch("httpx.AsyncClient", return_value=client),
        patch.object(service, "_generate_jwt_token", return_value="fake"),
    ):
        await service.send_notification(IOS_TOKEN, {"aps": {}}, expiration=1800000000)
        assert client.post.await_args.kwargs["headers"]["apns-expiration"] == (
            "1800000000"
        )
        await service.send_notification(IOS_TOKEN, {"aps": {}})
        assert "apns-expiration" not in client.post.await_args.kwargs["headers"]


@pytest.mark.parametrize("minutes", [5, -5, None])
def test_android_approval_is_built_by_the_app(minutes: int | None) -> None:
    """Android draws a combined message itself, without Approve and Decline."""
    data = NotificationPayloadBuilder.new_approval_request(
        request_id="request-id",
        tool_name="pay",
        summary="Pay 25 EUR to Example Ltd",
        expires_at=None
        if minutes is None
        else datetime.utcnow() + timedelta(minutes=minutes),
    )["data"]
    with patch("firebase_admin.messaging.send", return_value="projects/x/1") as send:
        result = _send_fcm_sync(ANDROID_TOKEN, "Release agent", "Pay 25 EUR", data)
    assert result["success"] is True
    message = send.call_args.args[0]
    assert message.notification is None
    assert message.android.notification is None
    assert message.android.priority == "high"
    assert message.data["title"] and message.data["body"]
    ttl = message.android.ttl
    if minutes is None or minutes < 0:
        # Nobody is told about an expired request, so a past deadline is frozen.
        assert ttl is None
    else:
        assert timedelta(minutes=4) < ttl <= timedelta(minutes=5)


def test_other_android_messages_are_still_drawn_by_the_system() -> None:
    """Session and test notifications keep their title and body."""
    with patch("firebase_admin.messaging.send", return_value="projects/x/1") as send:
        _send_fcm_sync(ANDROID_TOKEN, "Done", "Session finished", {"type": "other"})
    assert send.call_args.args[0].notification.title == "Done"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("data", "app_renders"),
    [
        ({"request_kind": "approval"}, True),
        ({"request_kind": "question"}, True),
        ({"type": "policy_notice"}, False),
        ({"type": "talk_turn_finished"}, False),
    ],
)
async def test_android_proxy_leaves_other_alerts_to_the_system(
    data: dict[str, Any], app_renders: bool
) -> None:
    """Only requests need the app; direct FCM draws the same line."""
    send = AsyncMock(return_value={"success": True})
    with patch("preloop.services.push_proxy.send_push_via_proxy", send):
        await _send_android_push_transport(
            token=ANDROID_TOKEN,
            title="Release agent",
            body="Pay 25 EUR",
            data=data,
            priority="high",
            fcm_available=False,
            use_proxy=True,
        )
    assert send.await_args.kwargs.get("data_only", False) is app_renders


@pytest.mark.parametrize(
    ("values", "category", "requires_open"),
    [
        ({"summary": "Pay 25 EUR"}, "APPROVAL_REQUEST", False),
        ({"summary": "Read it", "tool_name": "read"}, "LOW_RISK_APPROVAL", False),
        ({"summary": "x" * 400}, "APPROVAL_REQUEST", False),
        ({"summary": "x" * 401}, "APPROVAL_REQUEST", False),
        ({"summary": "Pay", "review_required": True}, "REVIEW_APPROVAL", True),
        ({"tool_args": {"path": "a", "count": 2}}, "APPROVAL_REQUEST", False),
        ({"tool_args": {"path": "a" * 60}}, "APPROVAL_REQUEST", False),
        ({"tool_args": {"path": "a", "content": "b"}}, "APPROVAL_REQUEST", False),
    ],
)
def test_only_a_call_the_server_kept_back_loses_the_decide_actions(
    values: dict[str, Any], category: str, requires_open: bool
) -> None:
    """A shortened alert says so and keeps Approve and Decline."""
    payload = NotificationPayloadBuilder.new_approval_request(
        **{"request_id": "request-id", "tool_name": "pay", **values}
    )
    assert payload["aps"]["category"] == category
    assert payload["requires_open"] is requires_open
    assert payload["data"]["requires_open"] is requires_open


@pytest.fixture
def stored(fixture_db: SimpleNamespace) -> Iterator[SimpleNamespace]:
    """A stored request, held by the sender and decided through another session."""
    f = fixture_db
    workflow = models.ApprovalWorkflow(
        account_id=f.account.id, name="Default", approver_user_ids=[str(f.user.id)]
    )
    f.db.add(workflow)
    f.db.commit()
    request = crud_approval_request.create(
        f.db,
        obj_in={
            "account_id": f.account.id,
            "approval_workflow_id": workflow.id,
            "tool_name": "pay",
            "tool_args": {"amount": 25},
            "expires_at": datetime.utcnow() + timedelta(minutes=5),
        },
    )
    service = ApprovalService(SyncApprovalSession(f.db), "https://app.example.com")

    def settle(**values: Any) -> None:
        with Session(f.engine) as other:
            row = other.get(models.ApprovalRequest, request.id)
            for name, value in values.items():
                setattr(row, name, value)
            other.commit()

    yield SimpleNamespace(
        f=f, request=request, workflow=workflow, service=service, settle=settle
    )


CLOSINGS = [
    {"status": "approved"},
    {"status": "declined"},
    {"expires_at": datetime(2026, 1, 1)},
]


@pytest.mark.asyncio
@pytest.mark.parametrize("closing", [None, *CLOSINGS])
async def test_email_checks_the_request_before_sending(
    stored: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
    closing: dict[str, Any] | None,
) -> None:
    """A decision made meanwhile reaches the sender's stale copy."""
    s = stored
    assert s.request.status == "pending"
    if closing:
        s.settle(**closing)
    send = AsyncMock(return_value=SimpleNamespace(sent=True, reason=None))
    monkeypatch.setattr("preloop.utils.email.send_approval_request_email", send)
    result = await s.service._send_email_notification(
        s.request, s.workflow, user_ids=[s.f.user.id]
    )
    assert send.await_count == (0 if closing else 1)
    if closing:
        assert (result["sent"], result["skipped"]) == (0, 1)


@pytest.mark.asyncio
@pytest.mark.parametrize("active", [True, False])
async def test_a_deactivated_approver_is_not_notified(
    stored: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, active: bool
) -> None:
    """Neither email nor push reaches a person whose access was removed."""
    s = stored
    prefs = notification_preferences.get_or_create(s.f.db, s.f.user.id)
    prefs.enable_mobile_push = True
    prefs.mobile_device_tokens = [{"platform": "ios", "token": IOS_TOKEN}]
    s.f.user.is_active = active
    s.f.db.commit()
    send = AsyncMock(return_value=SimpleNamespace(sent=True, reason=None))
    monkeypatch.setattr("preloop.utils.email.send_approval_request_email", send)
    monkeypatch.setattr(
        "preloop.models.db.session.get_db_session",
        lambda: iter([Session(s.f.engine)]),
    )
    await s.service._send_email_notification(
        s.request, s.workflow, user_ids=[s.f.user.id]
    )
    assert send.await_count == int(active)
    apns = Mock(send_notification=AsyncMock(return_value=(True, 200, None)))
    push = "preloop.services.push_notifications"
    with (
        patch(f"{push}.get_apns_service", return_value=apns),
        patch(f"{push}.select_apns_service", return_value=apns),
        patch(f"{push}.is_fcm_configured", return_value=False),
    ):
        await s.service._send_push_notification(
            s.request, s.workflow, user_ids=[s.f.user.id]
        )
    assert apns.send_notification.await_count == int(active)


@pytest.mark.asyncio
@pytest.mark.parametrize("closing", [None, *CLOSINGS])
async def test_push_checks_the_request_before_sending(
    stored: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
    closing: dict[str, Any] | None,
) -> None:
    """No device is contacted about a settled request."""
    s = stored
    if closing:
        s.settle(**closing)
    loop = MagicMock()
    loop.run_in_executor = AsyncMock(
        return_value=([s.f.user.id], [(s.f.user.id, IOS_TOKEN, None)], [])
    )
    apns = Mock(send_notification=AsyncMock(return_value=(True, 200, None)))
    push = "preloop.services.push_notifications"
    with (
        patch("asyncio.get_event_loop", return_value=loop),
        patch(f"{push}.get_apns_service", return_value=apns),
        patch(f"{push}.select_apns_service", return_value=apns),
        patch(f"{push}.is_fcm_configured", return_value=False),
    ):
        result = await s.service._send_push_notification(
            s.request, s.workflow, user_ids=[s.f.user.id]
        )
    assert apns.send_notification.await_count == (0 if closing else 1)
    if closing:
        assert (result["sent"], result["skipped"]) == (0, 1)


@pytest.mark.asyncio
@pytest.mark.parametrize("channel", ["slack", "mattermost", "teams", "webhook"])
async def test_channel_posts_check_the_request_before_sending(
    stored: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, channel: str
) -> None:
    """Chat posts are skipped; a generic webhook still pairs its events."""
    s = stored
    monkeypatch.setattr(
        "preloop.services.event_webhooks.approval_shim.resolve_webhook_target",
        Mock(return_value=(channel, "https://chat.example.com/hook")),
    )
    s.settle(status="approved")
    post = AsyncMock(return_value={"success": True})
    monkeypatch.setattr(s.service, "post_webhook_notification", post)
    for name in ("_send_push_notification", "_send_email_notification"):
        monkeypatch.setattr(s.service, name, AsyncMock(return_value={"success": True}))
    monkeypatch.setattr(s.service, "_resolve_bypass", AsyncMock(return_value=None))
    monkeypatch.setattr(s.service, "_audit_notification_result", AsyncMock())
    result = await s.service.send_notifications(
        s.request, s.workflow, recipient_user_ids=[]
    )
    assert post.await_count == (1 if channel == "webhook" else 0)
    if channel != "webhook":
        assert result[channel]["skipped"] is True


@pytest.mark.asyncio
async def test_escalation_checks_the_request_before_sending(
    stored: SimpleNamespace,
) -> None:
    """Nobody is escalated to about a request decided at the deadline."""
    s = stored
    s.settle(status="approved")
    loop = MagicMock()
    loop.run_in_executor = AsyncMock(return_value=([], [], []))
    with patch("asyncio.get_event_loop", return_value=loop):
        result = await s.service._send_escalation_notifications(s.request, s.workflow)
    loop.run_in_executor.assert_not_awaited()
    assert result["reason"] == "resolved"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("activated", "awaiting"),
    [(timedelta(minutes=-10), True), (timedelta(0), False), (None, False)],
)
async def test_tools_halt_keeps_an_overdue_request_open(
    stored: SimpleNamespace, activated: timedelta | None, awaiting: bool
) -> None:
    """A halt that began before the deadline froze it; a later one did not."""
    s = stored
    s.settle(expires_at=datetime.utcnow() - timedelta(minutes=5))
    if activated is not None:
        s.f.db.add(
            models.AccountHalt(
                account_id=s.f.account.id,
                scope="tools",
                is_active=True,
                activated_at=datetime.now(UTC) + activated,
            )
        )
        s.f.db.commit()
    assert await s.service._still_awaiting_decision(s.request.id) is awaiting
    assert service_module._push_expiration(datetime(2026, 1, 1)) == {}


@pytest.mark.asyncio
async def test_failed_check_does_not_hold_a_notification_back(
    stored: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A missing notification is worse than a late one."""
    monkeypatch.setattr(
        service_module, "awaiting_decision_async", AsyncMock(side_effect=RuntimeError)
    )
    assert await stored.service._still_awaiting_decision(stored.request.id) is True
