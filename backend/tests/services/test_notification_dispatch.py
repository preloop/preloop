"""Cross-source delivery policy and durable receipt tests."""

import os
from datetime import datetime, timedelta
from typing import Any, Callable
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy.orm import Session
from sqlalchemy.engine import Engine

from preloop.models import models
from preloop.models.crud import console_inbox, notification_delivery as ledger
from preloop.services import notification_dispatch as dispatch
from tests.api import test_console_inbox_workers as workers
from tests.services import test_approval_notification_delivery as fixtures

fixture_db = fixtures.fixture_db
stored = fixtures.stored
add = workers.add
parent = workers.parent


@pytest.fixture(autouse=True)
def bind_receipts_db(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Use the job's isolated migrated database for cross-replica delivery."""
    if "fixture_db" in request.fixturenames and not os.getenv("CHAT_TEST_DATABASE_URL"):
        engine: Engine = request.getfixturevalue("db_engine")
        monkeypatch.setenv(
            "CHAT_TEST_DATABASE_URL", engine.url.render_as_string(hide_password=False)
        )


def test_inbox_coverage() -> None:
    """Every Inbox kind needs an explicit delivery policy."""
    assert set(console_inbox.KINDS) == set(dispatch.INBOX)
    assert set(dispatch.INBOX.values()) <= set(dispatch.KINDS)


@pytest.mark.parametrize("kind", sorted(dispatch.KINDS))
@pytest.mark.parametrize("channel", dispatch.CHANNELS)
@pytest.mark.parametrize("enabled", [False, True])
def test_delivery_matrix(kind: str, channel: str, enabled: bool) -> None:
    """A source cannot drop an enabled channel, even at a short deadline."""
    now = datetime.utcnow()
    for source in (
        "worker",
        "coordinator",
        "interactive",
        "flow",
        "runner",
        "hosted",
        "api",
        "schedule",
        "server",
    ):
        for seconds in (60, 300):
            expires = now + timedelta(seconds=seconds)
            item = dispatch.Item(kind, source, expires)
            plan = dispatch.plan(
                item, channel, enabled=enabled, connected=True, stagger=True, now=now
            )
            if enabled:
                assert now <= plan.due < expires
                assert (plan.due > now) == (
                    channel == "email" and dispatch.KINDS[kind].actionable
                )
            else:
                assert plan.reason == "off"
            assert (
                dispatch.plan(
                    item, channel, enabled=True, connected=False, stagger=True, now=now
                ).reason
                == "disconnected"
            )


def test_replicas_retry_only_failed_channel(fixture_db: SimpleNamespace) -> None:
    """A second process cannot claim the same attempt, even after restart."""
    f = fixture_db
    now = datetime.utcnow()
    item = "approval:" + str(uuid4())
    for channel in ("email", "mobile_push"):
        ledger.schedule(f.db, f.account.id, f.user.id, item, "approval", channel, now)
    f.db.commit()
    with Session(f.engine) as replica:
        first = ledger.claim(f.db, now, item=item)
        other = ledger.claim(replica, now, item=item)
        assert first.channel != other.channel
        assert ledger.claim(replica, now, item=item) is None
        ledger.finish(f.db, first, "failed", "provider", now)
        ledger.finish(replica, other, "sent", None, now)
        retry = ledger.claim(replica, now + timedelta(seconds=10), item=item)
        assert retry.channel == first.channel and retry.attempts == 2
        ledger.finish(replica, retry, "failed", "provider", now)
        assert ledger.claim(f.db, now + timedelta(days=1), item=item) is None
        records = ledger.receipts(f.db, f.account.id, f.user.id, [item])
        assert {r["state"] for r in records[item]} == {"failed", "sent"}


@pytest.mark.parametrize(
    "state,voted,eligible",
    [("approved", False, True), ("pending", True, True), ("pending", False, False)],
)
def test_stop_on_answer_or_recipient_change(
    state: str, voted: bool, eligible: bool
) -> None:
    """Recheck the individual voter immediately before dispatch."""
    uid = uuid4()
    request = SimpleNamespace(
        status=state, responses=[{"user_id": str(uid)}] if voted else []
    )
    assert not dispatch.still_needed(request, uid, eligible)


def test_override_precedence_and_no_late_steps() -> None:
    """Flow wins over route and account, except for personal opt-outs."""
    from preloop.models.notification_policy import NotificationPolicy

    rules = NotificationPolicy.resolve(
        {"delays": {"email": 300, "slack": 30}},
        {"delays": {"email": 120}, "alerts": {"review": False}},
        {"delays": {"email": 90}},
    )
    assert rules.delays == {"email": 90, "slack": 30}
    now = datetime.utcnow()
    for seconds in (60, 300):
        item = dispatch.Item("approval", "flow", now + timedelta(seconds=seconds))
        times = [
            dispatch.plan(
                item,
                channel,
                enabled=True,
                connected=True,
                stagger=False,
                now=now,
                rules=rules,
            ).due
            for channel in ("slack", "email")
        ]
        assert now < times[0] < times[1] < item.expires
    assert (
        dispatch.plan(
            dispatch.Item("review", "worker", None),
            "email",
            enabled=True,
            connected=True,
            stagger=False,
            now=now,
            rules=rules,
        ).reason
        == "off"
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "outcome",
    [
        "success",
        "native_day",
        "question_week",
        "refused",
        "raised",
        "no_devices",
        "mail_error",
        "chat_only",
        "off",
        "push_only",
        "mail_only",
    ],
)
async def test_delivery_isolated_and_durable(
    stored: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
    outcome: str,
) -> None:
    """Real schedules survive a new session and failed push advances mail."""
    from unittest.mock import AsyncMock
    from preloop.models.crud import notification_preferences
    from preloop.models.db.session import SyncApprovalSession
    from preloop.services.approval_service import ApprovalService
    from preloop.services import chat_worker

    s = stored
    uid = s.f.user.id
    if outcome in {"native_day", "question_week"}:
        native = outcome == "native_day"
        s.request.tool_name = "Shell" if native else "ask_user"
        s.request.rule_context = {"tool_source": "agent" if native else "builtin"}
        s.request.expires_at = datetime.utcnow() + timedelta(days=1 if native else 7)
        assert dispatch.approval_kind(s.request) == ("native" if native else "ask_user")
    prefs = notification_preferences.create(
        s.f.db,
        uid,
        enable_mobile_push=outcome not in {"chat_only", "mail_only"},
        enable_email=outcome != "push_only",
        stagger_email=outcome not in {"off", "mail_error"},
        mobile_device_tokens=[{"platform": "ios", "token": "test-device"}],
    )
    s.f.db.commit()
    assert prefs.user_id == uid

    def queue(*args: object, queued_recipients: set, **kwargs: object) -> int:
        if outcome == "chat_only":
            queued_recipients.add(uid)
        return len(queued_recipients)

    monkeypatch.setattr(chat_worker, "enqueue_approval_notifications", queue)
    push = AsyncMock(return_value={"success": True, "sent": 1})
    mail = AsyncMock(return_value={"success": True, "sent": 1})
    if outcome == "refused":
        push.return_value = {"success": False, "failed": 1}
    if outcome == "raised":
        push.side_effect = OSError()
    if outcome == "no_devices":
        push.return_value = {"no_devices": True}
    if outcome == "mail_error":
        mail.side_effect = OSError()
    monkeypatch.setattr(ApprovalService, "_send_push_notification", push)
    monkeypatch.setattr(ApprovalService, "_send_email_notification", mail)
    monkeypatch.setattr(s.service, "_audit_notification_result", AsyncMock())
    monkeypatch.setattr(s.service, "_resolve_bypass", AsyncMock(return_value=None))
    result = await s.service.send_notifications(s.request, s.workflow)
    delayed = outcome in {"success", "chat_only", "native_day", "question_week"}
    assert ("email_delayed" in result) == delayed
    assert push.await_count == int(outcome not in {"mail_only", "chat_only"})
    assert mail.await_count == int(not delayed and outcome != "push_only")
    if delayed:
        assert result["email_delayed"]["delay_seconds"] == 60
        with Session(s.f.engine) as other:
            attempt = ledger.claim(
                other,
                datetime.utcnow() + timedelta(seconds=65),
                item=f"approval:{s.request.id}",
            )
            assert attempt.channel == "email"
            await dispatch.perform(
                ApprovalService(SyncApprovalSession(other), "https://example.com"),
                attempt,
            )
        if outcome == "native_day":
            # The server and an older hook can both report the same handoff.
            # Neither should send another alert or create another timer.
            monkeypatch.setattr(s.service, "_broadcast_approval_update", AsyncMock())
            for detail in ("The hook stopped waiting", "The hook disconnected"):
                row = await s.service.expire_request(
                    s.request.id, reason="hook_deadline", detail=detail
                )
                assert row and row.status == "pending"
                assert row.rule_context["wait_ended_at"]
            await s.service.send_notifications(s.request, s.workflow)
            with Session(s.f.engine) as other:
                assert (
                    ledger.claim(
                        other,
                        datetime.utcnow() + timedelta(seconds=600),
                        account_id=s.f.account.id,
                        item=f"approval:{s.request.id}",
                    )
                    is None
                )
            push.assert_awaited_once()
        mail.assert_awaited_once()
    if outcome == "mail_error":
        assert result["email"]["success"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "change",
    [
        "approved",
        "declined",
        "expired",
        "cancelled",
        "voted",
        "revoked",
        "off",
        "disabled_account",
    ],
)
async def test_revalidate_before_delayed_send(
    stored: SimpleNamespace, change: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A late timer cannot send to a previous reviewer or a closed request."""
    from unittest.mock import AsyncMock
    from preloop.models.crud import notification_preferences
    from preloop.models.db.session import SyncApprovalSession
    from preloop.services.approval_service import ApprovalService

    s = stored
    uid = s.f.user.id
    item = f"approval:{s.request.id}"
    ledger.schedule(
        s.f.db, s.f.account.id, uid, item, "approval", "email", datetime.utcnow()
    )
    s.f.db.commit()
    if change == "off":
        notification_preferences.create(s.f.db, uid, enable_email=False)
        s.f.db.commit()
    elif change == "disabled_account":
        s.f.account.is_active = False
        s.f.db.commit()
    elif change == "revoked":
        s.workflow.approver_user_ids = [uuid4()]
        s.f.db.commit()
    elif change == "voted":
        s.settle(responses=[{"user_id": str(uid)}])
    elif change == "expired":
        s.settle(expires_at=datetime.utcnow() - timedelta(seconds=1))
    else:
        s.settle(status=change)
    mail = AsyncMock()
    monkeypatch.setattr(ApprovalService, "_send_email_notification", mail)
    with Session(s.f.engine) as other:
        attempt = ledger.claim(other, datetime.utcnow(), item=item)
        result = await dispatch.perform(
            ApprovalService(SyncApprovalSession(other), "https://example.com"), attempt
        )
        assert result["skipped"]
    mail.assert_not_awaited()


@pytest.mark.asyncio
async def test_personal_test_never_takes_an_address(
    fixture_db: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only the verified member's address can receive the labelled test."""
    from unittest.mock import AsyncMock, Mock
    from preloop.api.endpoints import notification_preferences as endpoint
    from preloop.utils import email
    from fastapi import HTTPException

    f = fixture_db
    budget = AsyncMock()
    monkeypatch.setattr(endpoint, "_enforce_test_push_rate_limit", budget)
    sent = Mock(return_value=True)
    monkeypatch.setattr(email, "send_email", sent)
    f.user.email_verified = False
    with pytest.raises(HTTPException):
        await endpoint.test_my_channel("email", f.user)
    sent.assert_not_called()
    f.user.email_verified = True
    assert (await endpoint.test_my_channel("email", f.user))["sent"]
    assert sent.call_args.args[0] == f.user.email


def test_inbox_event_no_history_or_self_notification(
    fixture_db: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Submission publishes once. A requester cannot review their own request."""
    from preloop.models.crud import server_request
    from preloop.services import inbox_notifications
    from sqlalchemy.orm import sessionmaker

    f = fixture_db
    monkeypatch.setattr(
        inbox_notifications, "get_session_factory", lambda: sessionmaker(f.engine)
    )
    created, new = server_request.submit(
        f.db, f.user, server_key="demo", name="Demo", reason="Review"
    )
    f.db.commit()
    assert new
    event = ledger.next_event(f.db)
    assert event.item == f"server-request:{created.id}"
    assert not inbox_notifications.eligible(f.db, f.user, event)
    f.db.rollback()
    assert inbox_notifications.route()
    assert (
        ledger.receipts(f.db, f.account.id, f.user.id, [f"server-request:{created.id}"])
        == {}
    )


def test_edits_do_not_claim_an_earlier_question(fixture_db: SimpleNamespace) -> None:
    """An edit invalidates previously scheduled deliveries for this person."""
    f = fixture_db
    item = f"approval:{uuid4()}"
    now = datetime.utcnow()
    for phase in ("initial", "edit:1"):
        ledger.schedule(
            f.db, f.account.id, f.user.id, item, "approval", "email", now, phase=phase
        )
    f.db.commit()
    assert ledger.claim(f.db, now, item=item, phase="edit:1").phase == "edit:1"
    assert ledger.claim(f.db, now, item=item) is None


def test_muted_approver_is_omitted(
    stored: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A personal mute applies even if another reviewer is still listening."""
    from preloop.models.crud.approval_bypass import crud_approval_bypass

    monkeypatch.setattr(
        crud_approval_bypass, "get_active_for_user", lambda *a, **k: object()
    )
    assert (
        dispatch.current(stored.f.db, stored.request, stored.f.user.id, "email")
        == "muted"
    )


@pytest.mark.asyncio
async def test_reminder_and_escalation_have_distinct_delivery_phases(
    stored: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A reminder and a new reviewer use the ordinary personal dispatcher."""
    from unittest.mock import AsyncMock

    s = stored
    monkeypatch.setattr(s.service, "_record_event", AsyncMock())
    send = AsyncMock(return_value={"mobile_push": {"sent": 1}})
    monkeypatch.setattr(s.service, "send_notifications", send)
    s.workflow.escalation_user_ids = [s.f.user.id]
    await s.service.send_window_reminder(s.request, s.workflow, 50)
    await s.service._send_escalation_notifications(s.request, s.workflow)
    assert [call.kwargs["delivery_phase"] for call in send.await_args_list] == [
        "reminder:50",
        "escalation",
    ]
    assert send.await_args_list[-1].kwargs["recipient_user_ids"] == [s.f.user.id]


def test_subscribed_notice_isolated_and_not_replayed(
    fixture_db: SimpleNamespace,
) -> None:
    """A failed alert retries once and does not interrupt another channel."""
    from unittest.mock import Mock
    from preloop.models.crud import notification_preferences

    f = fixture_db
    notification_preferences.create(
        f.db,
        f.user.id,
        enable_mobile_push=True,
        mobile_device_tokens=[{"platform": "ios", "token": "fake"}],
    )
    f.db.commit()
    item = f"policy:{uuid4()}"
    email = Mock(side_effect=[OSError(), OSError()])
    push = Mock(return_value=1)
    for _ in range(2):
        dispatch.inform(
            f.db, f.account.id, item, "policy", [f.user], email=email, push=push
        )
    assert email.call_count == 2
    push.assert_called_once()
    assert {
        r["state"] for r in ledger.receipts(f.db, f.account.id, f.user.id, [item])[item]
    } == {"sent", "failed"}


def test_chat_refusal_advances_email_once(fixture_db: SimpleNamespace) -> None:
    """A rejected personal DM releases mail and gets one new attempt."""
    from preloop.models.crud import crud_chat

    f = fixture_db
    item = f"approval:{uuid4()}"
    channel = f"slack:{f.connection.id}"
    now = datetime.utcnow()
    for name, due in ((channel, None), ("email", now + timedelta(seconds=30))):
        ledger.schedule(f.db, f.account.id, f.user.id, item, "approval", name, due)
    crud_chat.receive(
        f.db,
        connection=f.connection,
        event_id=f"{item}:{f.user.id}",
        user_id=f.user.id,
        external_user_id=f.identity.external_user_id,
        payload={
            "delivery_channel": channel,
            "delivery_item": item,
            "delivery_phase": "initial",
            "personal_approval": True,
        },
    )
    work = crud_chat.claim(f.db)
    crud_chat.transition(f.db, work, "failed", last_error="Provider refused")
    assert work.status == "pending"
    assert ledger.claim(f.db, datetime.utcnow(), item=item).channel == "email"
    work.next_attempt_at = now
    f.db.commit()
    work = crud_chat.claim(f.db)
    crud_chat.transition(f.db, work, "failed", last_error="Provider refused")
    assert work.status == "failed"
    assert any(
        r["state"] == "failed" and r["channel"] == "slack"
        for r in ledger.receipts(f.db, f.account.id, f.user.id, [item])[item]
    )


@pytest.mark.parametrize(
    "name,context,arguments,expected",
    [
        ("ask_user", {"tool_source": "mcp"}, {}, "mcp"),
        ("ask_user", {"tool_source": "agent"}, {}, "native"),
        ("ask_user", {"tool_source": "builtin"}, {"items": [{}, {}]}, "multi_question"),
        ("inspect", {"source": "sensitive_data_rule"}, {}, "sensitive"),
        ("complete", {"source": "model_io_rule"}, {}, "model_hold"),
        ("list", {"source": "registry"}, {}, "tool_review"),
    ],
)
def test_alert_category_uses_trusted_origin(
    name: str, context: dict[str, str], arguments: dict[str, object], expected: str
) -> None:
    """A same-named foreign tool cannot inherit a question's opt-out."""
    from preloop.models import models

    item = models.ApprovalRequest(
        tool_name=name, tool_args=arguments, rule_context=context
    )
    assert dispatch.approval_kind(item) == expected


def test_inbox_notice_coverage() -> None:
    """The actual projection readers and the delivery registry must match."""
    from preloop.models.crud.console_inbox_notices import CORE_READERS

    assert set(CORE_READERS) == set(dispatch.NOTICES)
    assert set(dispatch.NOTICES.values()) <= set(dispatch.KINDS)


def test_unpriced_calls_share_one_event(fixture_db: SimpleNamespace) -> None:
    """Bursting traffic does not create one pricing alert per call."""
    from preloop.models.crud import crud_api_usage

    f = fixture_db
    for _ in range(2):
        crud_api_usage.log_gateway_request(
            f.db,
            endpoint="/v1/responses",
            method="POST",
            account_id=str(f.account.id),
            duration=1,
            status_code=200,
            total_tokens=10,
            model_alias="demo",
        )
    event = ledger.next_event(f.db)
    assert event.item == "price:demo"
    ledger.routed(f.db, event, [])
    assert ledger.next_event(f.db) is None


def test_receipts_are_scoped_to_the_reader(fixture_db: SimpleNamespace) -> None:
    """No other person's channel state or outside-account receipt is disclosed."""
    f = fixture_db
    key = "approval:" + str(uuid4())
    ledger.schedule(
        f.db, f.account.id, f.user.id, key, "approval", "email", None, reason="off"
    )
    f.db.commit()
    assert ledger.receipts(f.db, f.account.id, uuid4(), [key]) == {}
    assert ledger.receipts(f.db, uuid4(), f.user.id, [key]) == {}
    assert ledger.unreachable(f.db, f.account.id, [key]) == {key}
    ledger.schedule(
        f.db, f.account.id, f.user.id, key, "approval", "mobile_push", datetime.utcnow()
    )
    assert ledger.unreachable(f.db, f.account.id, [key]) == set()


def test_no_backlog_when_policy_changed(stored: SimpleNamespace) -> None:
    """Saving a switch changes future plans and never queues old approvals."""
    from preloop.models.crud import crud_approval_workflow
    from preloop.models.schemas.tool_configuration import ApprovalWorkflowUpdate

    s = stored
    overrides = {"alerts": {"ask_user": False}, "delays": {"mattermost": 15}}
    updated = crud_approval_workflow.update(
        s.f.db,
        db_obj=s.workflow,
        obj_in=ApprovalWorkflowUpdate(notification_policy=overrides),
    )
    assert updated.notification_policy == overrides
    assert (
        dispatch.settings_for(s.f.db, s.f.account.id, updated).alerts["ask_user"]
        is False
    )
    key = f"approval:{s.request.id}"
    assert ledger.receipts(s.f.db, s.f.account.id, s.f.user.id, [key]) == {}


def test_desktop_permission_and_receipt(stored: SimpleNamespace) -> None:
    """Only one tab can show an eligible alert and only that user can confirm it."""
    from preloop.api.endpoints.approval_requests import desktop_delivery

    s = stored
    params = dict(request_id=s.request.id, db=s.f.db, current_user=s.f.user)
    key = f"approval:{s.request.id}"
    assert desktop_delivery(action="claim", **params)
    assert not desktop_delivery(action="claim", **params)
    assert desktop_delivery(action="sent", **params)
    receipts = ledger.receipts(s.f.db, s.f.account.id, s.f.user.id, [key])
    assert receipts[key] == [dict(channel="desktop", state="sent", reason=None)]


def test_desktop_disabled_by_route(stored: SimpleNamespace) -> None:
    """Permission in a browser does not bypass a route's alert policy."""
    from preloop.api.endpoints.approval_requests import desktop_delivery

    s = stored
    s.workflow.notification_policy = {"alerts": {"approval": False}}
    s.f.db.commit()
    assert not desktop_delivery(
        request_id=s.request.id, db=s.f.db, current_user=s.f.user, action="claim"
    )


def test_alert_worker_owner(
    db_session: Session, test_user: models.User, add: Callable[..., Any]
) -> None:
    """Only an outstanding worker declaration alerts its permitted reader."""
    from preloop.services.inbox_notifications import eligible
    from tests.permission_helpers import grant_permission

    for permission in ("view_runtime_sessions", "control_managed_agent"):
        grant_permission(db_session, test_user, permission)
    spawn, outcome = add("needs_owner")
    event = ledger.next_event(db_session)
    assert event.item == f"worker:{spawn.id}"
    assert event.phase == f"needs_owner:{outcome.id}"
    assert eligible(db_session, test_user, event)
    event.phase = "needs_owner:" + str(uuid4())
    assert not eligible(db_session, test_user, event)


def test_empty_audience_is_visible_to_owner(fixture_db: SimpleNamespace) -> None:
    """A workspace with members but no eligible actor still needs a warning."""
    f = fixture_db
    f.account.primary_user_id = f.user.id
    item = "worker:" + str(uuid4())
    ledger.publish(f.db, f.account.id, item, "worker_question")
    f.db.commit()
    event = ledger.next_event(f.db)
    ledger.routed(f.db, event, ledger.members(f.db, event))
    assert ledger.unreachable(f.db, f.account.id, [item]) == {item}


def test_dm_failed_before_email_admission(fixture_db: SimpleNamespace) -> None:
    """A chat worker may finish before the API records a staggered email."""
    f = fixture_db
    key = f"approval:{uuid4()}"
    now = datetime.utcnow()
    ledger.observe(
        f.db,
        f.account.id,
        key,
        f.user.id,
        "approval",
        "slack:" + str(f.connection.id),
        "initial",
        "failed",
    )
    ledger.schedule(
        f.db,
        f.account.id,
        f.user.id,
        key,
        "approval",
        "email",
        now + timedelta(seconds=30),
    )
    ledger.release_after_refusal(f.db, f.account.id, key, f.user.id, "initial", now)
    f.db.commit()
    assert ledger.claim(f.db, now, item=key).channel == "email"


def test_recheck_route_when_item_delayed(stored: SimpleNamespace) -> None:
    """A delivery still attached to its original ORM objects must recheck votes."""
    s = stored
    uid = s.f.user.id
    assert dispatch.current(s.f.db, s.request, uid, "email") is None
    s.settle(responses=[{"user_id": str(uid)}])
    assert dispatch.current(s.f.db, s.request, uid, "email") == "no_longer_needed"


def test_real_inbox_destinations(
    fixture_db: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A new server review goes privately to a linked reviewer on every channel."""
    from unittest.mock import AsyncMock, Mock
    from sqlalchemy.orm import sessionmaker
    from preloop.models.crud import server_request, notification_preferences
    from preloop.services import (
        inbox_notifications,
        chat_providers,
        policy_notice_delivery,
    )
    from preloop.utils import email

    f = fixture_db
    requester = models.User(
        username=f"requester-{uuid4()}",
        email="requester@example.com",
        hashed_password="unused",
        is_active=True,
        account_id=f.account.id,
    )
    f.db.add(requester)
    f.identity.approval_notifications = True
    notification_preferences.create(
        f.db,
        f.user.id,
        enable_mobile_push=True,
        enable_email=True,
        stagger_email=False,
        mobile_device_tokens=[{"platform": "ios", "token": "fake"}],
    )
    f.db.flush()
    row, _ = server_request.submit(
        f.db, requester, server_key="demo", name="Demo", reason="Private context"
    )
    f.db.commit()
    item = f"server-request:{row.id}"
    monkeypatch.setattr(
        inbox_notifications, "get_session_factory", lambda: sessionmaker(f.engine)
    )
    dm = AsyncMock(return_value="sent")
    mail = Mock(return_value=True)
    push = Mock(return_value=1)
    monkeypatch.setattr(chat_providers, "send_private_reply", dm)
    monkeypatch.setattr(email, "send_email", mail)
    monkeypatch.setattr(policy_notice_delivery, "send_push_to_owners", push)
    assert inbox_notifications.route()
    assert ledger.receipts(f.db, f.account.id, requester.id, [item]) == {}
    for _ in range(3):
        attempt = ledger.claim(f.db, datetime.utcnow(), item=item)
        assert attempt.user_id == f.user.id
        assert inbox_notifications.send(attempt, "https://example.com")["sent"] == 1
        ledger.finish(f.db, attempt, "sent", None, datetime.utcnow())
    assert ledger.claim(f.db, datetime.utcnow(), item=item) is None
    dm.assert_awaited_once()
    mail.assert_called_once()
    push.assert_called_once()
    assert "Private context" not in dm.await_args.args[2]
    assert "?item=server-request%3A" in mail.call_args.args[2]
    server_request.withdraw(f.db, row)
    f.db.commit()
    assert (
        inbox_notifications.send(attempt, "https://example.com")["reason"]
        == "no_longer_needed"
    )


def test_interrupted_chat_send_releases_siblings_without_reposting(
    fixture_db: SimpleNamespace,
) -> None:
    """An uncertain post leaves a terminal receipt and lets email proceed."""
    from preloop.models.crud import crud_chat

    f = fixture_db
    item = f"approval:{uuid4()}"
    channel = f"slack:{f.connection.id}"
    now = datetime.utcnow()
    for name, due in ((channel, None), ("email", now + timedelta(seconds=30))):
        ledger.schedule(f.db, f.account.id, f.user.id, item, "approval", name, due)
    crud_chat.receive(
        f.db,
        connection=f.connection,
        event_id=f"{item}:{f.user.id}",
        user_id=f.user.id,
        external_user_id=f.identity.external_user_id,
        payload={
            "delivery_channel": channel,
            "delivery_item": item,
            "delivery_phase": "initial",
        },
    )
    work = crud_chat.claim(f.db)
    crud_chat.work.update(
        f.db,
        db_obj=work,
        obj_in={"status": "sending", "lease_until": now - timedelta(seconds=1)},
    )
    with Session(f.engine) as replica:
        assert crud_chat.claim(replica) is None
        receipts = ledger.receipts(replica, f.account.id, f.user.id, [item])[item]
        assert {
            "channel": "slack",
            "state": "failed",
            "reason": "unconfirmed",
        } in receipts
        assert ledger.claim(replica, datetime.utcnow(), item=item).channel == "email"


def test_teams_ambiguous_post_is_not_replayed(
    fixture_db: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Save the conversation but do not repeat a possibly accepted activity."""
    from unittest.mock import AsyncMock
    from sqlalchemy.orm import sessionmaker
    from preloop.api.endpoints import chat
    from preloop.services import inbox_notifications, teams_auth

    f = fixture_db
    f.connection.provider = "teams"
    f.identity.approval_notifications = True
    f.identity.provider_state = {}
    item = f"server-request:{uuid4()}"
    ledger.schedule(
        f.db,
        f.account.id,
        f.user.id,
        item,
        "connection",
        f"teams:{f.connection.id}",
        datetime.utcnow(),
    )
    f.db.commit()
    monkeypatch.setattr(
        inbox_notifications, "get_session_factory", lambda: sessionmaker(f.engine)
    )
    monkeypatch.setattr(inbox_notifications, "eligible", lambda *args: True)
    monkeypatch.setattr(
        chat,
        "provider_config",
        lambda _: SimpleNamespace(
            provider="teams", bot_user_id="bot", workspace_id="workspace"
        ),
    )
    monkeypatch.setattr(teams_auth, "bot_token", AsyncMock(return_value="unused"))
    post = AsyncMock(side_effect=[(201, {}, {"id": "conversation"}), (503, {}, {})])
    monkeypatch.setattr(teams_auth, "request_json", post)
    attempt = ledger.claim(f.db, datetime.utcnow(), item=item)
    result = inbox_notifications.send(attempt, "https://example.com")
    state, reason = dispatch.outcome(result)
    ledger.finish(f.db, attempt, state, reason, datetime.utcnow())
    assert (state, reason) == ("failed", "unconfirmed")
    assert (
        ledger.claim(f.db, datetime.utcnow() + timedelta(minutes=2), item=item) is None
    )
    f.db.refresh(f.identity)
    assert f.identity.provider_state["conversation_id"] == "conversation"
    assert post.await_count == 2


def test_connection_note_requires_tool_management(
    stored: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The new account note review has the same management gate as a vote."""
    from preloop.services import connection_note

    s = stored
    s.request.rule_context = {"connection_note_review": True}
    s.f.db.commit()
    assert dispatch.approval_kind(s.request) == "note"
    monkeypatch.setattr(connection_note, "permitted_account", lambda *args: None)
    assert (
        dispatch.current(s.f.db, s.request, s.f.user.id, "email") == "no_longer_needed"
    )
