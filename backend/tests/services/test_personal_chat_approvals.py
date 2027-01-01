"""Private approval preferences use the member's linked, authorized identity."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi import FastAPI, HTTPException
from sqlalchemy.orm import sessionmaker

from preloop.api.endpoints import chat
from preloop.models import models
from preloop.models.crud import (
    crud_approval_request,
    crud_approval_workflow,
    crud_audit_log,
    crud_chat,
    crud_person,
    crud_user,
    crud_user_role,
    mfa,
    notification_preferences,
)
from preloop.services import chat_worker
from preloop.services.chat_assistant import ChatBroker
from tests.services import test_chat_backend as fixtures

fixture_db = fixtures.fixture_db
real_app = fixtures.real_app
PLATFORMS = ["slack", "mattermost", "discord", "teams"]


def default_request(f: SimpleNamespace) -> models.ApprovalRequest:
    """Create an unrestricted default workflow with no chat destination."""
    workflow = crud_approval_workflow.get_default(f.db, account_id=str(f.account.id))
    if workflow is None:
        workflow = models.ApprovalWorkflow(
            account_id=f.account.id,
            name="Default",
            is_default=True,
            approval_type="standard",
        )
        f.db.add(workflow)
        f.db.commit()
    return crud_approval_request.create(
        f.db,
        obj_in={
            "account_id": f.account.id,
            "approval_workflow_id": workflow.id,
            "tool_name": "sample_tool",
            "tool_args": {},
            "expires_at": datetime.utcnow() + timedelta(minutes=5),
        },
    )


def test_private_recipients_snapshot(
    fixture_db: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Snapshot eligible DM recipients and keep their identities out of channel posts."""
    f = fixture_db
    request = default_request(f)
    crud_chat.identities.update(
        f.db, db_obj=f.identity, obj_in={"approval_notifications": True}
    )
    second_connection = crud_chat.connections.create(
        f.db,
        obj_in={
            "account_id": f.account.id,
            "workspace_id": "second-workspace",
            "provider": "discord",
            "name": "Second connection",
            "credentials_encrypted": f.connection.credentials_encrypted,
        },
    )
    crud_chat.identities.create(
        f.db,
        obj_in={
            "account_id": f.account.id,
            "connection_id": second_connection.id,
            "user_id": f.user.id,
            "external_user_id": "second-member",
            "approval_notifications": True,
        },
    )
    long_name = "Reviewer " + "x" * 100
    for label, opted_in in [(long_name, True), ("Opted out", False)]:
        uid = uuid4()
        user = crud_user.create(
            f.db,
            obj_in={
                "account_id": f.account.id,
                "username": str(uid),
                "email": f"{uid}@example.com",
                "full_name": label,
                "hashed_password": "unused",
            },
        )
        crud_user_role.assign_role(f.db, user_id=user.id, role_id=f.role.id)
        crud_chat.identities.create(
            f.db,
            obj_in={
                "account_id": f.account.id,
                "connection_id": f.connection.id,
                "user_id": user.id,
                "external_user_id": str(uid),
                "approval_notifications": opted_in,
            },
        )
    monkeypatch.setattr(
        chat_worker, "get_session_factory", lambda: sessionmaker(f.engine)
    )
    assert (
        chat_worker.enqueue_approval_notifications(
            f.account.id,
            request.id,
            [],
            include_workspace_approvers=True,
            destination={
                "connection_id": str(f.connection.id),
                "channel_id": "CEXAMPLE",
            },
        )
        == 4
    )
    rows = crud_chat.work.get_multi(f.db, account_id=str(f.account.id))
    assert {row.payload.get("chat_recipient_context") for row in rows} == {
        None,
        f"Also asked: {long_name[:80]}",
        f"Also asked: {f.user.username}",
    }
    assert (
        next(row for row in rows if row.user_id == f.user.id).payload[
            "chat_recipient_context"
        ]
        == f"Also asked: {long_name[:80]}"
    )
    assert (
        "chat_recipient_context"
        not in next(row for row in rows if not row.user_id).payload
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", PLATFORMS)
async def test_linked_delivery_survives_passkey_only(
    fixture_db: SimpleNamespace,
    real_app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
    provider: str,
) -> None:
    """Deliver consecutive requests across a sign-in policy change on the same link."""
    f = fixture_db
    connection = crud_chat.connections.update(
        f.db, db_obj=f.connection, obj_in={"provider": provider}
    )
    crud_chat.identities.update(
        f.db, db_obj=f.identity, obj_in={"approval_notifications": True}
    )
    factor = mfa.enroll(f.db, f.user.id, "synthetic-factor")
    mfa.confirm(f.db, factor, now=datetime.now(UTC))
    f.db.commit()
    monkeypatch.setattr(
        chat_worker, "get_session_factory", lambda: sessionmaker(f.engine)
    )
    slack = AsyncMock(
        side_effect=[
            {"channel": {"id": "DPRIVATE"}},
            {"ts": "1.1"},
            {"channel": {"id": "DPRIVATE"}},
            {"ts": "2.2"},
        ]
    )
    send = AsyncMock(return_value="sent")
    monkeypatch.setattr("preloop.services.slack_approvals.slack_post", slack)
    monkeypatch.setattr(chat_worker, "send_private_reply", send)

    for delivery in (1, 2):
        if delivery == 2:
            crud_user.set_passkey_only(
                f.db, user=f.user, enabled=True, end_sessions=True
            )
        request = default_request(f)
        assert (
            chat_worker.enqueue_approval_notifications(
                f.account.id, request.id, [f.user.id]
            )
            == 1
        )
        assert await chat_worker.process_one(f.db, real_app)
        (row,) = crud_chat.work.get_multi(
            f.db,
            account_id=str(f.account.id),
            event_id=f"approval:{request.id}:{f.user.id}",
        )
        assert row.provider_message_id, row.last_error
        if provider == "slack":
            assert slack.await_count == 2 * delivery
            assert slack.await_args.args[1] == "chat.postMessage"
        else:
            assert send.await_count == delivery
            assert send.await_args.args[1] == f.identity.external_user_id

    broker = ChatBroker(f.db, connection, f.identity.external_user_id, real_app)
    assert (await broker.read("models"))["items"] == []
    assert not crud_audit_log.get_by_account(
        f.db, account_id=f.account.id, action="auth.passkey_only.login_refused"
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", PLATFORMS)
@pytest.mark.parametrize("outcome", ["approved", "declined", "expired"])
async def test_personal_approval_lifecycle(
    fixture_db: SimpleNamespace,
    real_app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
    provider: str,
    outcome: str,
) -> None:
    """Pair from preferences, receive a default request, vote and edit the DM."""
    f = fixture_db
    crud_user.update(f.db, db_obj=f.user, obj_in={"full_name": "Review Team"})
    connection = crud_chat.connections.update(
        f.db, db_obj=f.connection, obj_in={"provider": provider}
    )
    crud_chat.identities.delete(f.db, id=f.identity.id)
    preference = chat.ApprovalPreference(enabled=True)
    opt_in = chat.set_approval_notifications(connection.id, preference, f.db, f.user)
    assert opt_in["enabled"] is False
    identity = crud_chat.consume_code(
        f.db, connection, "paired-member", opt_in["link"]["code"]
    )
    assert identity.approval_notifications
    from preloop.models.crud.approval_readiness import chat_destinations

    assert chat_destinations(f.db, account_id=f.account.id, user_ids={f.user.id}) == [
        provider
    ]
    assert chat.list_connections(f.db, f.user)["connections"][0][
        "approval_notifications"
    ]
    request = default_request(f)
    monkeypatch.setattr(
        chat_worker, "get_session_factory", lambda: sessionmaker(f.engine)
    )
    recipients = set()
    assert (
        chat_worker.enqueue_approval_notifications(
            f.account.id,
            request.id,
            [],
            include_workspace_approvers=True,
            queued_recipients=recipients,
        )
        == 1
    )

    assert recipients == {f.user.id}
    revoke = provider == "discord" and outcome == "declined"
    if outcome == "approved" or revoke:
        request.tool_args = {"message_markdown": "Literal sample 🌍"}
        f.account.meta_data = {"approval_chat_content": {"direct_messages": True}}
        f.db.commit()

    slack = AsyncMock(
        side_effect=[{"channel": {"id": "DPRIVATE"}}, {"ts": "1.1"}, {"ok": True}]
    )
    monkeypatch.setattr("preloop.services.slack_approvals.slack_post", slack)
    send = AsyncMock(return_value="sent-1")
    edit = AsyncMock()
    monkeypatch.setattr(chat_worker, "send_private_reply", send)
    monkeypatch.setattr("preloop.services.chat_providers.edit_private_reply", edit)
    assert await chat_worker.process_one(f.db, real_app)
    row = crud_chat.work.get_multi(
        f.db,
        account_id=str(f.account.id),
        event_id=f"approval:{request.id}:{f.user.id}",
    )[0]
    assert row.user_id == f.user.id
    if outcome == "approved" or revoke:
        sent = slack if provider == "slack" else send
        assert "Literal sample" in str(sent.await_args.kwargs)
        assert "Literal sample" not in str(row.payload) + str(row.reply)
    if provider == "slack":
        assert slack.await_args.args[1] == "chat.postMessage"
        assert slack.await_args.kwargs["channel"] == "DPRIVATE"
    else:
        assert send.await_args.args[1] == identity.external_user_id
        assert str(request.id) in send.await_args.args[2]
    if outcome == "approved":
        await ChatBroker(f.db, connection, identity.external_user_id, real_app).command(
            f"/approve {request.id}", str(uuid4())
        )
        f.db.expire_all()
        assert request.status == "approved"
        assert request.answered_via == provider
        assert any(
            provider in event.detail.lower() and event.actor_id == f.user.id
            for event in request.events
        )
    elif outcome == "expired":
        request.expires_at = datetime.utcnow() - timedelta(seconds=1)
        f.db.commit()
    else:
        # Simulate another approver deciding outside this chat.
        if revoke:
            f.account.meta_data = {"approval_chat_content": {"direct_messages": False}}

        request.status = "declined"
        f.db.commit()
    crud_chat.work.update(
        f.db, db_obj=row, obj_in={"next_attempt_at": datetime.utcnow()}
    )
    assert await chat_worker.process_one(f.db, real_app)
    f.db.refresh(row)
    assert row.status == "delivered"
    if revoke:
        assert edit.await_args.kwargs["attachments"] == []
    if outcome == "approved":
        edited = slack if provider == "slack" else edit
        assert "Literal sample" in str(edited.await_args.kwargs)
    if provider == "slack":
        assert (
            slack.await_args.args[1] == "chat.update"
            and slack.await_args.kwargs["ts"] == "1.1"
        )
    else:
        message_id, text = edit.await_args.args[2:]
        assert message_id == "sent-1"
        assert text.startswith(f"Preloop approval {request.id}: {outcome}")
        assert "wants to run sample_tool" in text
        if outcome == "approved":
            assert "by Review Team" in text
        if provider == "teams":
            before = send.await_args.kwargs["card"]["content"]
            after = edit.await_args.kwargs["card"]["content"]
            assert [action["title"] for action in before["actions"]] == [
                "Approve",
                "Decline",
                "Open in Preloop",
            ]
            assert after["actions"] == [before["actions"][-1]]
            assert before["body"][0] == after["body"][0]
            if outcome == "approved":
                assert (
                    after["body"][1]["facts"][-1]["value"] == "Approved by Review Team"
                )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "reason", ["disabled", "decided", "expired", "voted", "suspended_identity"]
)
async def test_immediate_chat_rechecks_before_first_send(
    fixture_db: SimpleNamespace,
    real_app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
    reason: str,
) -> None:
    """A due personal delivery checks the current request and opt-in."""
    f = fixture_db
    request = default_request(f)
    identity = crud_chat.identities.update(
        f.db, db_obj=f.identity, obj_in={"approval_notifications": True}
    )
    prefs = notification_preferences.create(
        f.db,
        f.user.id,
        enable_mobile_push=True,
        mobile_device_tokens=[{"token": "sample", "platform": "ios"}],
    )
    f.db.commit()
    assert prefs.stagger_email
    monkeypatch.setattr(
        chat_worker, "get_session_factory", lambda: sessionmaker(f.engine)
    )
    assert (
        chat_worker.enqueue_approval_notifications(
            f.account.id, request.id, [f.user.id]
        )
        == 1
    )
    row = crud_chat.work.get_multi(
        f.db,
        account_id=str(f.account.id),
        event_id=f"approval:{request.id}:{f.user.id}",
    )[0]
    assert row.next_attempt_at <= datetime.utcnow()
    if reason == "disabled":
        identity.approval_notifications = False
    elif reason == "suspended_identity":
        crud_person.set_status(f.db, person_id=f.user.person_id, status="suspended")
    elif reason == "decided":
        request.status = "approved"
    elif reason == "expired":
        request.expires_at = datetime.utcnow() - timedelta(minutes=1)
    else:
        request.responses = [{"user_id": str(f.user.id), "decision": "approved"}]
    f.db.commit()
    crud_chat.work.update(
        f.db, db_obj=row, obj_in={"next_attempt_at": datetime.utcnow()}
    )
    send = AsyncMock()
    monkeypatch.setattr("preloop.services.slack_approvals.slack_post", send)
    assert await chat_worker.process_one(f.db, real_app)
    f.db.refresh(row)
    assert row.status == "cancelled"
    assert row.last_error
    history = chat.list_connections(f.db, f.user)["connections"][0]["approval_delivery"]
    assert history["last_cancellation"] == row.last_error
    assert "last_failure" not in history
    send.assert_not_awaited()


def test_disabled_and_foreign_connections_cannot_opt_in(
    fixture_db: SimpleNamespace,
) -> None:
    """Preference writes require an enabled connection on the member's account."""
    f = fixture_db
    crud_chat.connections.update(f.db, db_obj=f.connection, obj_in={"enabled": False})
    for connection_id, expected in ((f.connection.id, 409), (uuid4(), 404)):
        with pytest.raises(HTTPException) as error:
            chat.set_approval_notifications(
                connection_id, chat.ApprovalPreference(enabled=True), f.db, f.user
            )
        assert error.value.status_code == expected


def test_upgraded_slack_pairing_also_receives_workflow_channel_request(
    fixture_db: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An upgraded pairing receives its own prompt alongside the shared post."""
    f = fixture_db
    request = default_request(f)
    crud_chat.identities.update(
        f.db, db_obj=f.identity, obj_in={"approval_notifications": True}
    )
    prefs = notification_preferences.create(
        f.db,
        f.user.id,
        enable_mobile_push=True,
        mobile_device_tokens=[{"token": "sample", "platform": "ios"}],
    )
    prefs.notify_when_needed = False
    f.db.commit()
    monkeypatch.setattr(
        chat_worker, "get_session_factory", lambda: sessionmaker(f.engine)
    )
    assert (
        chat_worker.enqueue_approval_notifications(
            f.account.id,
            request.id,
            [f.user.id],
            destination={
                "connection_id": str(f.connection.id),
                "channel_id": "CEXAMPLE",
                "channel_name": "refunds",
                "dms": True,
            },
        )
        == 2
    )
    rows = crud_chat.work.get_multi(f.db, account_id=str(f.account.id))
    assert {row.event_id for row in rows} == {
        f"approval:{request.id}:channel",
        f"approval:{request.id}:{f.user.id}",
    }
    (dm,) = [row for row in rows if row.external_user_id]
    assert dm.payload["chat_recipient_context"] == "Also posted in #refunds"
    # Other members may have received push. This member disabled approval push.
    assert all(row.next_attempt_at <= datetime.utcnow() for row in rows)


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", PLATFORMS)
async def test_private_question_can_be_answered(
    fixture_db: SimpleNamespace,
    real_app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
    provider: str,
) -> None:
    """Deliver a choice prompt and record the answer through the decision API."""
    from fastapi import BackgroundTasks

    from preloop.services.slack_approvals import handle_interaction

    f = fixture_db
    connection = crud_chat.connections.update(
        f.db, db_obj=f.connection, obj_in={"provider": provider}
    )
    crud_chat.identities.update(
        f.db, db_obj=f.identity, obj_in={"approval_notifications": True}
    )
    request = crud_approval_request.update(
        f.db,
        db_obj=default_request(f),
        obj_in={
            "tool_name": "ask_user",
            "tool_args": {
                "is_question": True,
                "question": "Which size should we use?",
                "options": ["Small", "Large"],
                "allow_free_text": False,
            },
        },
    )
    monkeypatch.setattr(
        chat_worker, "get_session_factory", lambda: sessionmaker(f.engine)
    )
    slack = AsyncMock(side_effect=[{"channel": {"id": "DPRIVATE"}}, {"ts": "1.1"}])
    monkeypatch.setattr("preloop.services.slack_approvals.slack_post", slack)
    send = AsyncMock(return_value="sent-1")
    monkeypatch.setattr(chat_worker, "send_private_reply", send)
    assert chat_worker.enqueue_approval_notifications(
        f.account.id, request.id, [f.user.id]
    )
    assert await chat_worker.process_one(f.db, real_app)
    row = crud_chat.work.get_multi(
        f.db,
        account_id=str(f.account.id),
        event_id=f"approval:{request.id}:{f.user.id}",
    )[0]
    if provider == "slack":
        message = slack.await_args.kwargs
        assert "2. Large" in message["blocks"][0]["text"]["text"]
        assert message["blocks"][-1]["elements"][0]["action_id"] == "answer"
        handle_interaction(
            f.db,
            connection,
            chat.provider_config(connection),
            {
                "type": "view_submission",
                "view": {
                    "callback_id": "answer",
                    "id": "synthetic-modal",
                    "private_metadata": str(row.id),
                    "state": {"values": {"answer": {"answer": {"value": "2"}}}},
                },
                "user": {"id": f.identity.external_user_id},
            },
            BackgroundTasks(),
        )
    else:
        assert "Which size should we use?" in send.await_args.args[2]
        assert "2. Large" in send.await_args.args[2]
        crud_chat.receive(
            f.db,
            connection=connection,
            event_id="synthetic-answer",
            external_user_id=f.identity.external_user_id,
            payload={"text": f"/answer {request.id} 2", "private": True},
        )
    assert await chat_worker.process_one(f.db, real_app)
    f.db.refresh(request)
    assert request.status == "approved"
    assert request.approver_comment == "Large"
    assert request.answered_via == provider


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", PLATFORMS)
async def test_linked_member_can_test_delivery(
    fixture_db: SimpleNamespace,
    real_app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
    provider: str,
) -> None:
    """A test reaches only the linked caller and updates their delivery status."""
    f = fixture_db
    connection = crud_chat.connections.update(
        f.db, db_obj=f.connection, obj_in={"provider": provider}
    )
    send = AsyncMock(return_value="test-post")
    monkeypatch.setattr(chat_worker, "send_private_reply", send)
    first = chat.send_test_approval(connection.id, f.db, f.user)
    assert await chat_worker.process_one(f.db, real_app)
    second = chat.send_test_approval(connection.id, f.db, f.user)
    assert second != first
    assert await chat_worker.process_one(f.db, real_app)
    assert send.await_count == 2
    assert send.await_args.args[1] == f.identity.external_user_id
    assert "Test approval from Preloop" in send.await_args.args[2]
    status = chat.list_connections(f.db, f.user)["connections"][0]["approval_delivery"]
    assert status["last_delivered_at"]
    assert "last_failure" not in status


@pytest.mark.asyncio
async def test_mattermost_edit_refusal_uses_trusted_private_followup(
    fixture_db: SimpleNamespace,
    real_app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A definitive edit refusal sends a status-only DM with the local CA."""
    from contextlib import asynccontextmanager
    from typing import AsyncIterator

    from preloop.services.chat_providers import ChatProviderError

    f = fixture_db
    connection = crud_chat.connections.update(
        f.db, db_obj=f.connection, obj_in={"provider": "mattermost"}
    )
    crud_chat.identities.update(
        f.db, db_obj=f.identity, obj_in={"approval_notifications": True}
    )
    request = default_request(f)
    monkeypatch.setattr(
        chat_worker, "get_session_factory", lambda: sessionmaker(f.engine)
    )
    assert chat_worker.enqueue_approval_notifications(
        f.account.id, request.id, [f.user.id]
    )
    ca = object()
    seen_cas = []

    @asynccontextmanager
    async def client(*, trust_env: bool, verify: object) -> AsyncIterator[object]:
        assert not trust_env
        seen_cas.append(verify)
        yield object()

    send = AsyncMock(side_effect=["original-post", "follow-up"])
    monkeypatch.setattr(chat_worker, "send_private_reply", send)
    assert await chat_worker.process_one(f.db, real_app)
    row = crud_chat.work.get_multi(f.db, connection_id=connection.id)[0]
    crud_approval_request.update(f.db, db_obj=request, obj_in={"status": "declined"})
    crud_chat.work.update(
        f.db, db_obj=row, obj_in={"next_attempt_at": datetime.utcnow()}
    )

    monkeypatch.setattr(chat_worker.ssl, "create_default_context", lambda: ca)
    monkeypatch.setattr(chat_worker.httpx, "AsyncClient", client)
    monkeypatch.setattr(
        "preloop.services.chat_providers.edit_private_reply",
        AsyncMock(side_effect=ChatProviderError("Cannot edit post")),
    )
    assert await chat_worker.process_one(f.db, real_app)
    f.db.refresh(row)
    assert row.status == "delivered"
    assert row.provider_message_id == "original-post"
    assert seen_cas == [ca]
    target, text = send.await_args.args[1:]
    assert target == f.identity.external_user_id
    assert text.startswith(f"Preloop approval {request.id}: declined")
    assert "wants to run sample_tool" in text


@pytest.mark.asyncio
async def test_revoked_approval_keeps_cancellation_reason_if_edit_is_rejected(
    fixture_db: SimpleNamespace,
    real_app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A rejected cleanup edit keeps the reason for the revoked delivery."""
    from preloop.services.chat_providers import ChatProviderError

    f = fixture_db
    connection = crud_chat.connections.update(
        f.db, db_obj=f.connection, obj_in={"provider": "mattermost"}
    )
    crud_chat.identities.update(
        f.db, db_obj=f.identity, obj_in={"approval_notifications": True}
    )
    request = default_request(f)
    monkeypatch.setattr(
        chat_worker, "get_session_factory", lambda: sessionmaker(f.engine)
    )
    send = AsyncMock(return_value="original-post")
    monkeypatch.setattr(chat_worker, "send_private_reply", send)
    assert chat_worker.enqueue_approval_notifications(
        f.account.id, request.id, [f.user.id]
    )
    assert await chat_worker.process_one(f.db, real_app)
    row = crud_chat.work.get_multi(f.db, connection_id=connection.id)[0]
    crud_chat.identities.delete(f.db, id=f.identity.id)
    crud_chat.work.update(
        f.db, db_obj=row, obj_in={"next_attempt_at": datetime.utcnow()}
    )
    edit = AsyncMock(side_effect=ChatProviderError("Cannot edit post"))
    monkeypatch.setattr("preloop.services.chat_providers.edit_private_reply", edit)
    assert await chat_worker.process_one(f.db, real_app)
    f.db.refresh(row)
    assert row.status == "cancelled"
    assert row.last_error == "Linked identity is no longer available"
    edit.assert_awaited_once()
    send.assert_awaited_once()


@pytest.mark.parametrize(
    ("overrides", "reply", "expected"),
    [
        ({"is_question": False}, "Small", None),
        ({"question_schema": {"type": "object"}}, "Small", None),
        ({}, "  ", None),
        ({}, "a" * 1001, None),
        ({}, "3", None),
        ({}, "Medium", None),
        ({}, "Large", {"selected_option": "Large"}),
        ({"allow_free_text": True}, " Medium ", {"answer_text": "Medium"}),
    ],
    ids=[
        "not-question",
        "structured-form",
        "blank",
        "too-long",
        "outside-options",
        "no-free-text",
        "exact-option",
        "free-text",
    ],
)
def test_chat_question_answer_validation(
    overrides: dict[str, object], reply: str, expected: dict[str, str] | None
) -> None:
    """Only supported and nonempty chat answers produce an approval decision."""
    from preloop.services.chat_questions import question_decision

    question = {
        "is_question": True,
        "question_options": ["Small", "Large"],
        "allow_free_text": False,
        **overrides,
    }
    if expected is None:
        with pytest.raises(HTTPException) as error:
            question_decision(question, reply)
        assert error.value.status_code == 422
    else:
        assert question_decision(question, reply) == {"approved": True, **expected}


@pytest.mark.asyncio
@pytest.mark.parametrize("refusal", ["identity", "slack"])
async def test_personal_approval_reports_authentication_refusal(
    fixture_db: SimpleNamespace,
    real_app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    refusal: str,
) -> None:
    """Delivery history distinguishes internal sign-in policy from bot credentials."""
    from preloop.services.chat_setup import SlackCredentialError

    f = fixture_db
    if refusal == "identity":
        monkeypatch.setattr(
            "preloop.plugins.account_hooks.is_token_revoked", lambda *_: True
        )
    f.identity.approval_notifications = True
    f.db.commit()
    request = default_request(f)
    monkeypatch.setattr(
        chat_worker, "get_session_factory", lambda: sessionmaker(f.engine)
    )
    assert (
        chat_worker.enqueue_approval_notifications(
            f.account.id, request.id, [f.user.id]
        )
        == 1
    )
    post = AsyncMock(side_effect=SlackCredentialError())
    monkeypatch.setattr("preloop.services.slack_approvals.slack_post", post)

    assert await chat_worker.process_one(f.db, real_app)
    row = crud_chat.work.get_multi(
        f.db,
        account_id=str(f.account.id),
        event_id=f"approval:{request.id}:{f.user.id}",
    )[0]
    assert row.status == "pending" and row.attempts == 1
    row.next_attempt_at = datetime.utcnow()
    f.db.commit()
    assert await chat_worker.process_one(f.db, real_app)
    f.db.refresh(row)
    assert row.status == "failed"
    if refusal == "slack":
        assert post.await_count == 2
        deliveries = chat.list_deliveries(f.connection.id, f.db, f.user)["deliveries"]
        assert (
            row.last_error
            == "Slack rejected the connection credential. Reconnect Slack."
        )
        assert deliveries[0]["last_error"] == row.last_error
        return
    assert "linked approver" in row.last_error
    assert "Session revoked" in caplog.text
    post.assert_not_awaited()
    crud_chat.work.update(
        f.db, db_obj=row, obj_in={"last_error": "Action denied or unavailable (401)"}
    )
    deliveries = chat.list_deliveries(f.connection.id, f.db, f.user)["deliveries"]
    assert "linked approver" in deliveries[0]["last_error"]


def test_private_queue_failure_does_not_skip_other_links(
    fixture_db: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A broken installation has one retry without aborting another destination."""
    from typing import Any
    from preloop.models.crud import notification_delivery
    from tests.services.test_policy_proposal_delivery import link

    f = fixture_db
    request = default_request(f)
    crud_chat.identities.update(
        f.db, db_obj=f.identity, obj_in={"approval_notifications": True}
    )
    link(f.db, f.user, "discord")
    monkeypatch.setattr(
        chat_worker, "get_session_factory", lambda: sessionmaker(f.engine)
    )
    receive = crud_chat.receive
    failed = []

    def queue(*args: Any, **kwargs: Any) -> models.ChatWork:
        if kwargs["connection"].id == f.connection.id:
            failed.append(kwargs["event_id"])
            raise RuntimeError("queue unavailable")
        return receive(*args, **kwargs)

    monkeypatch.setattr(crud_chat, "receive", queue)
    assert (
        chat_worker.enqueue_approval_notifications(
            f.account.id, request.id, [f.user.id]
        )
        == 1
    )
    assert len(failed) == 2 and failed[0] == failed[1]
    key = f"approval:{request.id}"
    records = notification_delivery.receipts(f.db, f.account.id, f.user.id, [key])[key]
    states = {row["channel"]: row["state"] for row in records}
    assert states[f.connection.provider] == "failed"
    assert states["discord"] == "pending"


def test_route_dm_honors_personal_opt_out(
    fixture_db: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A shared post remains eligible when a member switches off private alerts."""
    f = fixture_db
    request = default_request(f)
    crud_chat.identities.update(
        f.db, db_obj=f.identity, obj_in={"approval_notifications": False}
    )
    monkeypatch.setattr(
        chat_worker, "get_session_factory", lambda: sessionmaker(f.engine)
    )
    assert (
        chat_worker.enqueue_approval_notifications(
            f.account.id,
            request.id,
            [f.user.id],
            destination={
                "connection_id": str(f.connection.id),
                "channel_id": "CEXAMPLE",
                "dms": True,
            },
        )
        == 1
    )
    rows = crud_chat.work.get_multi(f.db, account_id=str(f.account.id))
    assert [row.event_id for row in rows] == [f"approval:{request.id}:channel"]
