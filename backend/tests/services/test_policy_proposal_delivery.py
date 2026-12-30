"""Review links use opted-in approval channels and actual transport receipts."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import (
    crud_audit_log,
    crud_chat,
    crud_user,
    notification_preferences,
    policy_proposal as queue,
)
from preloop.services import chat_worker, policy_proposal_delivery as delivery
from preloop.services.chat_providers import ChatProviderError
from preloop.services.policy_proposals import display
from tests.permission_helpers import grant_permission
from tests.services import test_chat_backend

fixture_db = test_chat_backend.fixture_db


@pytest.fixture
def proposal(db_session: Session, test_user: models.User) -> models.PolicyProposal:
    """Create an independent review with a sensitive draft."""
    grant_permission(db_session, test_user, "manage_policies")
    return queue.create(
        db_session,
        account_id=test_user.account_id,
        proposer={"user_id": str(test_user.id)},
        author="example",
        base_digest="example",
        patch={"private": "do-not-send"},
        review={
            "summary": dict(added=1, changed=2, removed=3, loosens=True),
            "diff": {"changes": []},
        },
        expires_at=datetime.now(UTC) + timedelta(days=1),
    )


def reviewer(db: Session, row: models.PolicyProposal) -> models.User:
    """Create an active manager in the same account."""
    user = crud_user.create(
        db,
        obj_in=dict(
            account_id=row.account_id,
            username=uuid4().hex,
            email=f"{uuid4().hex}@example.com",
            is_active=True,
            email_verified=True,
        ),
    )
    grant_permission(db, user, "manage_policies")
    return user


def link(db: Session, user: models.User, provider: str) -> models.ChatIdentity:
    """Opt a member into a private destination without a route webhook."""
    connection = crud_chat.connections.create(
        db,
        obj_in=dict(
            account_id=user.account_id,
            provider=provider,
            name="Example",
            workspace_id=uuid4().hex,
            credentials_encrypted="unused",
        ),
    )
    return crud_chat.identities.create(
        db,
        obj_in=dict(
            account_id=user.account_id,
            connection_id=connection.id,
            external_user_id=str(user.id),
            user_id=user.id,
            approval_notifications=True,
        ),
    )


@pytest.fixture
def dm(monkeypatch: pytest.MonkeyPatch) -> AsyncMock:
    """Keep all chat traffic local."""
    send = AsyncMock(return_value="receipt")
    monkeypatch.setattr(chat_worker, "send_private_reply", send)
    monkeypatch.setattr(
        chat_worker,
        "provider_config",
        lambda c: SimpleNamespace(slack_token_expires_at=0),
    )
    return send


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", ["slack", "discord", "teams", "mattermost"])
async def test_private_review(
    db_session: Session,
    proposal: models.PolicyProposal,
    test_user: models.User,
    dm: AsyncMock,
    provider: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Notify each reviewer once and follow up on withdrawal, including the author."""
    db = db_session
    first, second = reviewer(db, proposal), reviewer(db, proposal)
    for user in (test_user, first, second, first):
        link(db, user, provider)
    for user in (test_user, first, second):
        notification_preferences.create(db, user.id, enable_email=False)
    mail = Mock()
    monkeypatch.setattr("preloop.services.request_delivery.send_email", mail)
    url = display(proposal)["console_url"]
    delivery.notify(db, proposal, url)
    assert await chat_worker.process_one(db, None)
    assert await chat_worker.process_one(db, None)
    assert not await chat_worker.process_one(db, None)
    mail.assert_not_called()
    assert {call.args[1] for call in dm.await_args_list} == {
        str(first.id),
        str(second.id),
    }
    for call in dm.await_args_list:
        text = call.args[2]
        assert "Test User" in text and "May loosen access" in text
        assert "1 rule added, 2 changed, 3 removed" in text
        assert proposal.expires_at.astimezone(UTC).strftime("%H:%M UTC") in text
        assert url in text and "/apply" not in text and "do-not-send" not in text
    delivery.sweep(db, datetime.now(UTC) + timedelta(minutes=2))
    assert display(proposal, summary_only=True)["reviewer_notified"] is True
    events = crud_audit_log.get_by_account(
        db, account_id=proposal.account_id, resource_id=str(proposal.id)
    )
    assert any(
        e.details.get("channel") == provider and e.details.get("sent") == 2
        for e in events
    )
    queue.finish(db, proposal, "withdrawn", test_user.id)
    delivery.sweep(db, datetime.now(UTC) + timedelta(minutes=3))
    dm.reset_mock()
    while await chat_worker.process_one(db, None):
        pass
    assert {c.args[1] for c in dm.await_args_list} == {
        str(u.id) for u in (first, second, test_user)
    }
    assert dm.await_count == 3
    assert all("withdrawn" in c.args[2] for c in dm.await_args_list)


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["off", "revoked", "provider"])
async def test_no_delivery(
    db_session: Session, proposal: models.PolicyProposal, dm: AsyncMock, failure: str
) -> None:
    """Queued, disabled and rejected messages do not count as sent."""
    db = db_session
    user = reviewer(db, proposal)
    identity = link(db, user, "slack")
    notification_preferences.create(db, user.id, enable_email=False)
    if failure == "off":
        identity.approval_notifications = False
    dm.side_effect = ChatProviderError("refused")
    db.commit()
    delivery.notify(db, proposal, display(proposal)["console_url"])
    if failure == "revoked":
        identity.approval_notifications = False
        db.commit()
    assert await chat_worker.process_one(db, None) == (failure != "off")
    assert dm.await_count == int(failure == "provider")
    if failure == "provider":
        work = crud_chat.work.get_multi(db, connection_id=identity.connection_id)[0]
        assert work.status == "pending" and work.attempts == 1
        work.next_attempt_at = datetime.utcnow()
        db.commit()
        assert await chat_worker.process_one(db, None)
        assert dm.await_count == 2
    delivery.sweep(db, datetime.now(UTC) + timedelta(minutes=2))
    assert display(proposal, summary_only=True)["reviewer_notified"] is False
    events = crud_audit_log.get_by_account(
        db, account_id=proposal.account_id, resource_id=str(proposal.id)
    )
    assert any(
        e.action == "policy_proposal_no_reviewer_notified" and e.status == "failure"
        for e in events
    )


def test_reminder_and_expiry(
    db_session: Session,
    proposal: models.PolicyProposal,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Two sweeps share one reminder and cannot revive an expired decision."""
    db = db_session
    user = reviewer(db, proposal)
    mail = Mock(return_value=True)
    monkeypatch.setattr("preloop.services.request_delivery.send_email", mail)
    delivery.notify(db, proposal, display(proposal)["console_url"])
    due = proposal.expires_at - timedelta(hours=12)
    delivery.sweep(db, due - timedelta(seconds=1))
    assert mail.call_count == 1
    delivery.sweep(db, due)
    delivery.sweep(db, due)
    assert mail.call_count == 2
    assert "Reminder" in mail.call_args.args[1]
    assert mail.call_args.args[0] == user.email
    delivery.sweep(db, proposal.expires_at)
    delivery.sweep(db, proposal.expires_at)
    assert proposal.status == "expired"
    assert mail.call_count == 4
    assert all("expired" in c.args[1] for c in mail.call_args_list[2:])


def test_extra_permissions(
    db_session: Session,
    proposal: models.PolicyProposal,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Tool sets, routes and personal rules require additional grants."""
    db = db_session
    user = reviewer(db, proposal)
    monkeypatch.setattr(
        "preloop.utils.permissions.members_have_full_access", lambda: False
    )
    assert delivery.can_review(db, proposal, user)
    for key in ("approval_workflows", "tool_sets", "member_rule"):
        proposal.patch = {key: {"example": True}}
        assert not delivery.can_review(db, proposal, user)


def test_push_and_email_failure(
    db_session: Session,
    proposal: models.PolicyProposal,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A refused email does not prevent push, and a muted device stays silent."""
    db = db_session
    first, muted = reviewer(db, proposal), reviewer(db, proposal)
    for user in (first, muted):
        prefs = notification_preferences.create(
            db,
            user.id,
            enable_mobile_push=True,
            mobile_device_tokens=[{"platform": "ios", "token": "synthetic"}],
        )
        prefs.notify_when_needed = user == first
        prefs.stagger_email = False
    db.commit()
    mail = Mock(side_effect=[False, OSError()])
    push = Mock(return_value=1)
    monkeypatch.setattr("preloop.services.request_delivery.send_email", mail)
    monkeypatch.setattr("preloop.services.request_delivery.send_push_to_owners", push)
    url = display(proposal)["console_url"]
    delivery.notify(db, proposal, url)
    assert mail.call_count == 2 and push.call_count == 1
    assert push.call_args.args[1] == [first]
    assert push.call_args.kwargs["data"]["url"] == url
    assert "category" not in push.call_args.kwargs
    assert display(proposal)["reviewer_notified"]
    queue.finish(db, proposal, "applied", first.id)
    mail.reset_mock(side_effect=True)
    delivery.sweep(db, proposal.expires_at)
    assert push.call_count == 2
    assert mail.call_count == 1 and mail.call_args.args[0] == test_user.email
    assert "applied" in mail.call_args.args[1]


def test_replica_claim(
    fixture_db: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Another PostgreSQL session skips the locked row and the committed claim."""
    f = fixture_db
    row = queue.create(
        f.db,
        account_id=f.account.id,
        proposer={"user_id": str(f.user.id)},
        author="example",
        base_digest="example",
        patch={},
        review={"summary": dict(added=1, changed=0, removed=0, loosens=False)},
        expires_at=datetime.now(UTC) + timedelta(days=1),
    )
    reviewer(f.db, row)
    f.db.commit()
    mail = Mock(return_value=True)
    monkeypatch.setattr("preloop.services.request_delivery.send_email", mail)
    delivery.notify(f.db, row, display(row)["console_url"])
    due = row.expires_at - timedelta(hours=12)
    with Session(f.engine) as replica:
        assert queue.due_notice(f.db, due) == row
        assert queue.due_notice(replica, due) is None
        f.db.rollback()
        delivery.sweep(replica, due)
        delivery.sweep(f.db, due)
    assert mail.call_count == 2


@pytest.mark.asyncio
async def test_withdraw_before_worker(
    db_session: Session,
    proposal: models.PolicyProposal,
    test_user: models.User,
    dm: AsyncMock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A queued DM cannot prompt for an already withdrawn proposal."""
    db = db_session
    user = reviewer(db, proposal)
    link(db, user, "slack")
    notification_preferences.create(db, user.id, enable_email=False)
    monkeypatch.setattr(
        "preloop.services.request_delivery.send_email", Mock(return_value=True)
    )
    delivery.notify(db, proposal, display(proposal)["console_url"])
    queue.finish(db, proposal, "withdrawn", test_user.id)
    assert await chat_worker.process_one(db, None)
    delivery.sweep(db, proposal.expires_at)
    assert not await chat_worker.process_one(db, None)
    dm.assert_not_awaited()


def test_decision_during_reminder(
    db_session: Session,
    proposal: models.PolicyProposal,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Stop a reminder when someone decides during fan-out."""
    db = db_session
    reviewer(db, proposal)
    reviewer(db, proposal)
    mail = Mock(return_value=True)
    monkeypatch.setattr("preloop.services.request_delivery.send_email", mail)
    delivery.notify(db, proposal, display(proposal)["console_url"])
    assert mail.call_count == 2

    def decide(*args: str) -> bool:
        """Withdraw during the first reminder."""
        if "Reminder" in args[1]:
            queue.finish(db, proposal, "withdrawn", test_user.id)
        return True

    mail.side_effect = decide
    delivery.sweep(db, proposal.expires_at - timedelta(hours=12))
    assert sum("Reminder" in call.args[1] for call in mail.call_args_list) == 1


def test_delayed_proposal_stops_after_an_answer(
    db_session: Session,
    proposal: models.PolicyProposal,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A proposal uses the same durable offsets and live decision check as a gate."""
    from preloop.models.crud import notification_delivery as ledger
    from preloop.services import request_delivery

    db = db_session
    user = reviewer(db, proposal)
    link(db, user, "slack")
    notification_preferences.create(db, user.id, enable_email=True, stagger_email=True)
    mail = Mock(return_value=True)
    monkeypatch.setattr(request_delivery, "send_email", mail)
    key = f"policy_proposal:{proposal.id}"
    delivery.notify(db, proposal, display(proposal)["console_url"])
    mail.assert_not_called()
    states = ledger.receipts(db, proposal.account_id, user.id, [key])[key]
    assert {r["channel"] for r in states if r["state"] == "pending"} == {
        "email",
        "slack",
    }
    attempt = ledger.claim(db, datetime.utcnow() + timedelta(seconds=61), item=key)
    assert attempt.channel == "email"
    queue.finish(db, proposal, "withdrawn", test_user.id)
    assert request_delivery.send(db, attempt)["skipped"]
    mail.assert_not_called()


def test_queue_failure_releases_staggered_review_email(
    db_session: Session,
    proposal: models.PolicyProposal,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A chat queue rollback must not erase a sibling or stall the reviewer."""
    from preloop.models.crud import notification_delivery as ledger

    user = reviewer(db_session, proposal)
    link(db_session, user, "slack")
    notification_preferences.create(
        db_session, user.id, enable_email=True, stagger_email=True
    )
    mail = Mock(return_value=True)
    monkeypatch.setattr("preloop.services.request_delivery.send_email", mail)
    monkeypatch.setattr(crud_chat, "receive", Mock(side_effect=RuntimeError))
    delivery.notify(db_session, proposal, display(proposal)["console_url"])
    mail.assert_called_once()
    key = f"policy_proposal:{proposal.id}"
    receipts = ledger.receipts(db_session, user.account_id, user.id, [key])[key]
    assert {
        r["channel"]: r["state"] for r in receipts if r["channel"] in {"slack", "email"}
    } == {"slack": "failed", "email": "sent"}
