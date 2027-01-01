"""Slack's signed form envelope for buttons and modal submissions."""

import hashlib
import hmac
import json
from datetime import datetime, timedelta
from time import time
from types import SimpleNamespace
from typing import Any
from urllib.parse import urlencode
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import FastAPI
from preloop.models import models
from preloop.models.crud import (
    crud_approval_event,
    crud_approval_request,
    crud_audit_log,
    crud_chat,
    crud_user,
)
from preloop.services.chat_providers import (
    ChatProviderConfig,
    ChatProviderError,
    verify_ingress,
)
from preloop.services.chat_setup import slack_manifest
from preloop.services.chat_worker import process_one, enqueue_approval_notifications
from sqlalchemy.orm import sessionmaker
from tests.services import test_chat_backend as fixtures


@pytest.mark.parametrize("kind", ["block_actions", "view_submission"])
def test_signed_interaction(kind: str) -> None:
    """Bind the unmodified form body, workspace and timestamp before dispatch."""
    config = ChatProviderConfig(
        "slack", "TEXAMPLE", "test-signing-secret", "test-token"
    )
    payload = {
        "type": kind,
        "api_app_id": "AEXAMPLE",
        "team": {"id": "TEXAMPLE"},
        "user": {"id": "UEXAMPLE"},
        **(
            {
                "actions": [
                    {"type": "button", "action_id": "approve", "value": "example"}
                ],
                "channel": {"id": "CEXAMPLE"},
                "trigger_id": "example.1",
                "container": {
                    "type": "message",
                    "message_ts": "1.1",
                    "channel_id": "CEXAMPLE",
                },
            }
            if kind == "block_actions"
            else {
                "view": {
                    "callback_id": "decline",
                    "private_metadata": "example",
                    "state": {
                        "values": {
                            "reason": {
                                "reason": {"type": "plain_text_input", "value": "later"}
                            }
                        }
                    },
                }
            }
        ),
    }
    if kind == "view_submission":
        # Slack echoes the complete view inside a URL-encoded envelope.
        payload["view"]["blocks"] = [{"type": "section", "text": "🌍" * 1000}] * 16
    raw = urlencode({"payload": json.dumps(payload)}).encode()
    timestamp = "1700000000"
    digest = hmac.new(
        config.verification_secret.encode(),
        b"v0:" + timestamp.encode() + b":" + raw,
        hashlib.sha256,
    )
    headers = {
        "X-Slack-Request-Timestamp": timestamp,
        "X-Slack-Signature": "v0=" + digest.hexdigest(),
        "Content-Type": "application/x-www-form-urlencoded",
    }
    ingress = verify_ingress(config, raw, headers, now=int(timestamp))
    assert ingress.interaction == payload
    assert ingress.slack_app_id == "AEXAMPLE"
    with pytest.raises(ChatProviderError):
        verify_ingress(config, raw + b" ", headers, now=int(timestamp))
    with pytest.raises(ChatProviderError):
        verify_ingress(config, raw, headers, now=int(timestamp) + 301)
    with pytest.raises(ChatProviderError):
        verify_ingress(
            ChatProviderConfig("slack", "TOTHER", config.verification_secret, ""),
            raw,
            headers,
            now=int(timestamp),
        )


def test_manifest_enables_interactivity() -> None:
    """Use the same reserved callback for events and interactive forms."""
    url = "https://example.com/api/v1/chat/ingress/example"
    assert slack_manifest(url)["settings"]["interactivity"] == {
        "is_enabled": True,
        "request_url": url,
    }


fixture_db = fixtures.fixture_db
real_app = fixtures.real_app


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("decision", "required", "needs_reason"),
    [
        ("approve", 1, False),
        ("decline", 1, False),
        ("approve", 2, False),
        ("approve", 1, True),
        ("decline", 1, True),
    ],
)
@pytest.mark.parametrize("oauth", [False, True])
async def test_slack_button_to_console_audit(
    oauth: bool,
    fixture_db: SimpleNamespace,
    real_app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
    decision: str,
    required: int,
    needs_reason: bool,
) -> None:
    """Exercise signed Slack callbacks, the durable worker and the actual decision route."""
    f = fixture_db
    caller = "Example client, signed in as Member A" if oauth else "API key Automation"
    workspace = f.connection.workspace_id
    target = "CEXAMPLE"
    calls: list[tuple[str, dict[str, Any]]] = []

    async def slack(
        config: ChatProviderConfig, method: str, **payload: Any
    ) -> dict[str, Any]:
        assert config.workspace_id == workspace
        calls.append((method, payload))
        if method == "conversations.open":
            return {"ok": True, "channel": {"id": "DEXAMPLE"}}
        return {"ok": True, "channel": target, "ts": "1720000000.123456"}

    monkeypatch.setattr("preloop.services.slack_approvals.slack_post", slack)
    workflow = models.ApprovalWorkflow(
        account_id=f.account.id,
        name="Review",
        require_reason=needs_reason,
        approval_type="standard",
        approver_user_ids=[str(f.user.id)],
        approvals_required=required,
    )
    f.db.add(workflow)
    key = models.ApiKey(account_id=f.account.id, name="Automation")
    f.db.add(key)
    f.db.commit()
    request = crud_approval_request.create(
        f.db,
        obj_in={
            "account_id": f.account.id,
            "approval_workflow_id": workflow.id,
            "tool_name": "sample_tool",
            "tool_args": {
                "count": 2,
                **(
                    {"body": "keep-private", "details": "x" * 1240}
                    if required == 2
                    else {}
                ),
            },
            "api_key_id": None if oauth else key.id,
            "managed_agent_name": caller if oauth else None,
            "requester_session_digest": None,
            "rule_context": {
                **(
                    {"mcp_execution": "poll"}
                    if oauth
                    else {"requester_user_id": str(f.user.id)}
                ),
                "rule_name": "Review larger batches",
                "expression": "args.count > 1",
            },
            "expires_at": datetime.utcnow() + timedelta(minutes=5),
        },
    )
    monkeypatch.setattr(
        "preloop.services.chat_worker.get_session_factory",
        lambda: sessionmaker(bind=f.engine),
    )
    from preloop.services import continuation
    from tests.continuation_helpers import Sent, agent, session, utcnow
    from tests.permission_helpers import grant_permission

    sent = Sent()
    if oauth:
        grant_permission(f.db, f.user, "control_managed_agent")
        owner = agent(f.db, f.user)
        asker = session(
            f.db, owner, ended_at=None, turn_state="your_turn", turn_ended_at=utcnow()
        )
        owner.runtime_session_id = asker.id
        request.runtime_session_id = asker.id
        request.managed_agent_id = owner.id
        f.db.commit()
        monkeypatch.setattr(continuation, "control_delivery", sent.delivery)
        monkeypatch.setattr(
            "preloop.models.db.session.get_session_factory",
            lambda: sessionmaker(f.engine),
        )
    with_dm = decision == "approve" and required == 1
    if with_dm:
        crud_chat.identities.update(
            f.db, db_obj=f.identity, obj_in={"approval_notifications": True}
        )
        crud_user.set_passkey_only(f.db, user=f.user, enabled=True, end_sessions=True)
    destination = {
        "connection_id": str(f.connection.id),
        "channel_id": target,
        "dms": with_dm,
    }
    assert enqueue_approval_notifications(
        f.account.id, request.id, [f.user.id], destination=destination
    ) == (2 if with_dm else 1)
    # Change the channel choice after queueing, before the worker sends.
    share = oauth and required == 2
    if share:
        f.account.meta_data = {"approval_chat_content": {"channels": True}}
        f.db.commit()
    receipt = crud_chat.work.get_multi(
        f.db, account_id=str(f.account.id), event_id=f"approval:{request.id}:channel"
    )[0]
    await process_one(f.db, real_app)
    method, message = calls.pop()
    assert method == "chat.postMessage" and "*count*\\n2" in str(message)
    assert message["blocks"][0]["text"]["text"] == "Sample tool"
    assert caller in str(message["blocks"])
    assert ("keep-private" in str(message["blocks"])) == share
    assert "keep-private" not in message["text"] + str(receipt.payload)
    assert "*count*\\n2" not in message["text"]
    assert "<!date^" in str(message) and "{ago}" in str(message)
    if with_dm:
        await process_one(f.db, real_app)
        assert [method for method, _ in calls] == [
            "conversations.open",
            "chat.postMessage",
        ]
        assert calls[-1][1]["channel"] == "DEXAMPLE"
        # Click the button from the private message that the member received.
        dm_message = calls[-1][1]
        assert (caller if oauth else f.user.username) in str(dm_message["blocks"])
        assert caller in dm_message["text"]
        assert f.user.username not in str(message["blocks"])
        calls.clear()
    deliveries = [
        event.detail
        for event in crud_approval_event.get_by_request(
            f.db, approval_request_id=request.id
        )
        if event.event_type == "notification_sent"
    ]
    assert deliveries == ["Notification via Slack channel (sent)"] + (
        [f"Notification via Slack DM to {f.user.username} (sent)"] if with_dm else []
    )
    button_action = "review" if required == 2 else decision
    button = next(
        b for b in message["blocks"][-1]["elements"] if b["action_id"] == button_action
    )
    url = f"/api/v1/chat/ingress/{f.connection.id}"

    if required == 2:
        # A centrally installed app uses one callback across tenants.
        crud_chat.connections.update(
            f.db, db_obj=f.connection, obj_in={"slack_oauth_install": True}
        )
        monkeypatch.setenv("CHAT_SLACK_SIGNING_SECRET", "fixture-secret")
        url = "/api/v1/chat/slack/events"

    async def callback(body: dict[str, Any]) -> httpx.Response:
        raw = urlencode(
            {"payload": json.dumps({"team": {"id": workspace}, **body})}
        ).encode()
        timestamp = str(int(time()))
        digest = hmac.new(
            b"fixture-secret", f"v0:{timestamp}:".encode() + raw, hashlib.sha256
        )
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=real_app), base_url="https://example.com"
        ) as client:
            return await client.post(
                url,
                content=raw,
                headers={
                    "Content-Type": "application/x-www-form-urlencoded",
                    "X-Slack-Request-Timestamp": timestamp,
                    "X-Slack-Signature": "v0=" + digest.hexdigest(),
                },
            )

    click = {
        "type": "block_actions",
        "api_app_id": "AEXAMPLE",
        "user": {"id": "external-test"},
        "trigger_id": "sample.trigger",
        "actions": [button],
        "channel": {"id": target},
        "container": {
            "type": "message",
            "channel_id": target,
            "message_ts": "1720000000.123456",
        },
    }
    for mismatch in ({"channel_id": "OTHER"}, {"message_ts": "0.0"}):
        assert (
            await callback({**click, "container": {**click["container"], **mismatch}})
        ).status_code == 400
        assert not calls and not request.responses
    assert (await callback({**click, "user": {"id": "UUNLINKED"}})).status_code == 200
    method, prompt = calls.pop()
    assert method == "chat.postEphemeral" and prompt["user"] == "UUNLINKED"
    assert "#slack-link=" in prompt["text"]
    outsider = models.User(
        account_id=f.account.id,
        username=f"reader-{uuid4()}",
        email="reader@example.com",
        hashed_password="unused",
        is_active=True,
    )
    f.db.add(outsider)
    f.db.commit()
    proof = prompt["text"].split("#slack-link=", 1)[1].split("|", 1)[0].split(".")[-1]
    crud_chat.accept_slack_link(f.db, f.connection, outsider, proof, "UUNLINKED")
    with pytest.raises(ValueError):
        crud_chat.accept_slack_link(f.db, f.connection, outsider, proof, "UUNLINKED")
    assert (await callback({**click, "user": {"id": "UUNLINKED"}})).status_code == 200
    method, refusal = calls.pop()
    assert method == "chat.postEphemeral" and "eligible" in refusal["text"]
    assert request.responses is None
    if with_dm:
        click["actions"] = [
            b
            for b in dm_message["blocks"][-1]["elements"]
            if b["action_id"] == decision
        ]
        click["channel"] = {"id": "DEXAMPLE"}
        click["container"]["channel_id"] = "DEXAMPLE"
    if share:
        # A modal needs a fresh grant even if the original message had one.
        f.account.meta_data = {}
        f.db.commit()
        assert (await callback(click)).status_code == 200
        assert "keep-private" not in str(calls.pop())
        f.account.meta_data = {"approval_chat_content": {"channels": True}}
        f.db.commit()
    elif required == 2:
        # Enabling content must not upgrade previously concealed deliveries.
        f.account.meta_data = {"approval_chat_content": {"channels": True}}
        f.db.commit()
    assert (await callback(click)).status_code == 200
    f.db.refresh(f.connection)
    assert f.connection.slack_app_id == "AEXAMPLE"
    submission = click
    if button_action == "review":
        method, modal = calls.pop()
        assert method == "views.open"
        assert caller in str(modal)
        assert ("keep-private" in str(modal)) == share
        assert "x" * 1240 in str(modal)
        denied = {
            "type": "view_submission",
            "user": {"id": "UUNLINKED"},
            "view": {**modal["view"], "id": "VDENIED", "state": {"values": {}}},
        }
        assert (await callback(denied)).status_code == 200
        method, response = calls.pop()
        assert (
            method == "chat.postEphemeral"
            and "eligible" in response["text"]
            and not request.responses
        )
        submission = {
            "type": "view_submission",
            "user": click["user"],
            "view": {**modal["view"], "id": "VREVIEW", "state": {"values": {}}},
        }
        assert (await callback(submission)).status_code == 200
    if decision == "decline" or needs_reason:
        method, modal = calls.pop()
        assert method == "views.open"
        assert modal["view"]["blocks"][-1]["optional"] is not needs_reason
        assert modal["view"]["callback_id"] == decision
        assert caller in str(modal)
        submission = {
            "type": "view_submission",
            "user": click["user"],
            "view": {
                **modal["view"],
                "id": "VEXAMPLE",
                "state": {
                    "values": {
                        "reason": {
                            "reason": {
                                "type": "plain_text_input",
                                "value": "Review the count",
                            }
                        }
                    }
                },
            },
        }
        if needs_reason:
            field = submission["view"]["state"]["values"]["reason"]["reason"]
            field["value"] = "  "
            assert (await callback(submission)).status_code == 200
            method, notice = calls.pop()
            assert method == "chat.postEphemeral" and "reason" in notice["text"]
            assert not request.responses
            field["value"] = "Review the count"
        assert (await callback(submission)).status_code == 200
    method, interim = calls.pop()
    assert ("keep-private" in str(interim)) == share
    assert caller in interim["text"] and caller in str(interim["blocks"])
    assert method == "chat.update"
    label = "Approving…" if decision == "approve" else "Denying…"
    assert label in str(interim["blocks"]) and "*count*\\n2" in str(interim["blocks"])
    assert all(block["type"] != "actions" for block in interim["blocks"])
    assert (await callback(submission)).status_code == 200
    assert not calls
    await process_one(f.db, real_app)
    f.db.expire_all()
    expected = (
        "pending"
        if required == 2
        else {"approve": "approved", "decline": "declined"}[decision]
    )
    assert request.status == expected
    assert sent.kinds == (["session"] if oauth and required == 1 else [])
    assert not crud_audit_log.get_by_account(
        f.db, account_id=f.account.id, action="auth.passkey_only.login_refused"
    )
    assert len(request.responses) == 1 and request.responses[0]["user_id"] == str(
        f.user.id
    )
    if decision == "decline" or needs_reason:
        assert request.approver_comment == "Review the count"
    assert any(
        "slack" in event.detail.lower() and event.actor_id == f.user.id
        for event in request.events
    )
    f.db.refresh(receipt)
    assert receipt.next_attempt_at <= datetime.utcnow()
    await process_one(f.db, real_app)
    method, update = calls.pop()
    assert ("keep-private" in str(update)) == share
    assert "keep-private" not in update["text"]
    assert caller in update["text"] and caller in str(update["blocks"])
    assert method == "chat.update" and update["channel"] == target
    assert f.user.username in str(update["blocks"])
    f.db.expire_all()
    assert len(
        [event for event in request.events if event.event_type == "notification_sent"]
    ) == len(deliveries)
    if required == 1:
        assert (await callback(click)).status_code == 200
        method, refusal = calls.pop()
        assert method == "chat.postEphemeral" and "closed" in refusal["text"]
        assert len(request.responses) == 1
        summary = (
            f"{'Denied' if decision == 'decline' else 'Approved'} by {f.user.username}"
        )
        if oauth:
            summary += " · The session was told."
            if decision == "approve":
                summary += " · The call runs when the agent asks again."
        if decision == "decline":
            summary += "\nReason: Review the count"
        assert update["blocks"][-2]["elements"][0]["text"] == summary
        timing = next(
            element["text"]
            for block in update["blocks"]
            for element in block.get("elements", [])
            if element.get("type") == "mrkdwn" and "<!date^" in element["text"]
        )
        assert "Expires" not in timing and "{ago}" not in timing
        assert "<!date^" in timing
    if with_dm and oauth:
        await process_one(f.db, real_app)
        method, direct = calls.pop()
        assert method == "chat.update" and direct["channel"] == "DEXAMPLE"
        assert "The session was told." in str(direct["blocks"])
        assert sent.kinds == ["session"]
    if required == 2:
        assert "1 of 2 approved" in str(update["blocks"])
        request.expires_at = datetime.utcnow() - timedelta(seconds=1)
        f.db.commit()
        crud_chat.work.update(
            f.db, db_obj=receipt, obj_in={"next_attempt_at": datetime.utcnow()}
        )
        await process_one(f.db, real_app)
        method, update = calls.pop()
        assert method == "chat.update" and "Expired" in str(update["blocks"])
    assert all(block["type"] != "actions" for block in update["blocks"])
    assert f.user.username in str(update["blocks"])


@pytest.mark.asyncio
async def test_channel_delivery_rechecks_account(
    fixture_db: SimpleNamespace, real_app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A queued channel post cannot outlive suspension of the account."""
    from unittest.mock import AsyncMock

    f = fixture_db
    workflow = models.ApprovalWorkflow(
        account_id=f.account.id, name="Review", approval_type="standard"
    )
    f.db.add(workflow)
    f.db.flush()
    request = crud_approval_request.create(
        f.db,
        obj_in={
            "account_id": f.account.id,
            "approval_workflow_id": workflow.id,
            "tool_name": "sample_tool",
            "tool_args": {},
        },
    )
    receipt = crud_chat.receive(
        f.db,
        connection=f.connection,
        event_id=str(uuid4()),
        external_user_id="",
        payload={"channel_id": "CEXAMPLE", "slack_approval": str(request.id)},
    )
    f.account.is_active = False
    f.db.commit()
    post = AsyncMock(return_value={"ok": True, "ts": "1.1"})
    monkeypatch.setattr("preloop.services.slack_approvals.slack_post", post)
    await process_one(f.db, real_app)
    post.assert_not_awaited()
    f.db.refresh(receipt)
    assert receipt.status == "cancelled"


def test_display_arguments_independently_of_condition() -> None:
    """Show unrelated values and indented JSON while hiding nested content."""
    from preloop.services.slack_approvals import approval_message

    request = models.ApprovalRequest(
        tool_name="review_sample",
        status="pending",
        tool_args={
            "title": "example phrase",
            "unrelated": "unpublished note",
            "items": [{"count": 3, "fileContents": "internal memo"}],
        },
        approval_workflow=models.ApprovalWorkflow(approval_type="standard"),
        rule_context={
            "expression": 'args.title.contains("args.unrelated") || args.items[0]["count"] > 2',
            "expression_type": "cel",
            "referenced_args": ["title", "unrelated", "items"],
        },
    )
    message, _ = approval_message(request, uuid4(), [])
    assert "unpublished note" not in message["text"]
    text = str(message["blocks"])
    assert "*title · compared by the rule*\\nexample phrase" in text
    assert "3" in text
    assert "unpublished note" in text and "internal memo" not in text
    assert "items · compared by the rule" in text
    assert '    "count": 3,' in text


def test_slack_says_that_a_polled_call_runs_when_its_agent_asks_again() -> None:
    """Approved alone would read as if the call had run."""
    from preloop.services.slack_approvals import approval_message

    said = "The call runs when the agent asks again."
    approval = models.ApprovalRequest(
        tool_name="review_sample",
        tool_args={"title": "example"},
        status="pending",
        rule_context={"mcp_execution": "poll"},
        approval_workflow=models.ApprovalWorkflow(approval_type="standard"),
    )

    def body() -> str:
        return str(
            approval_message(approval, uuid4(), ["Example approver"])[0]["blocks"]
        )

    assert body().count(said) == 1
    approval.status = "approved"
    assert body().count(said) == 1
    approval.status = "declined"
    assert said not in body()
    approval.status = "approved"
    approval.rule_context = {"mcp_execution": "inline"}
    assert said not in body()


def test_slack_display_names_oauth_caller_and_catalog_amount() -> None:
    """Show the same conversion for a catalog amount referenced by a rule."""
    from preloop.services.slack_approvals import approval_message

    approval = models.ApprovalRequest(
        tool_name="billing_stripe_api_write",
        tool_args={"parameters": {"amount": 8000, "prompt": "omit me"}},
        managed_agent_name="Claude Code, signed in as Example member",
        status="pending",
        rule_context={
            "expression": "args.parameters.amount > 5000",
            "expression_type": "cel",
        },
        approval_workflow=models.ApprovalWorkflow(approval_type="standard"),
    )
    message, _ = approval_message(approval, uuid4(), [])
    body = str(message["blocks"])
    assert "Asked by Claude Code" in body
    assert "Example member" not in str(message)
    assert body.count("amount 80.00 (sent as 8000 cents)") == 1
    assert "omit me" not in body


@pytest.mark.parametrize(
    "status,reason,names,expected",
    [
        ("cancelled", "dismissed", ["Jane Doe"], "Dismissed by Jane Doe"),
        ("expired", "session_ended", [], "The session that asked has ended"),
    ],
)
def test_slack_says_why_a_request_closed_without_a_decision(
    status: str, reason: str, names: list[str], expected: str
) -> None:
    """A dismissed request is not shown as denied, and takes no decision."""
    from preloop.services.slack_approvals import approval_message

    approval = models.ApprovalRequest(
        tool_name="review_sample",
        status=status,
        rule_context={"closure": {"reason": reason}},
        approval_workflow=models.ApprovalWorkflow(approval_type="standard"),
    )
    message, pending = approval_message(approval, uuid4(), names)
    assert not pending
    assert expected in str(message["blocks"])
    assert "Denied" not in str(message) and "'actions'" not in str(message)


@pytest.mark.parametrize("visible", [True, False])
def test_slack_decline_reason_and_api_key_attribution(visible: bool) -> None:
    """A closed Slack message shows permitted free text as literal text."""
    from preloop.services.slack_approvals import approval_message

    approval = models.ApprovalRequest(
        tool_name="review_sample",
        status="declined",
        approver_comment="Above the allowed amount <!channel>",
        approval_workflow=models.ApprovalWorkflow(
            approval_type="standard",
            approval_config={"expose_comment_to_agent": visible},
        ),
    )
    message, pending = approval_message(
        approval, uuid4(), ["Example approver"], api_key_name="Automation"
    )
    assert not pending
    assert message["blocks"][0]["text"]["text"] == "Review sample"
    assert "Asked by API key Automation" in str(message["blocks"])
    summary = message["blocks"][-2]["elements"][0]
    assert summary["type"] == "plain_text"
    assert ("Reason: Above the allowed amount <!channel>" in summary["text"]) is visible


@pytest.mark.asyncio
async def test_slack_channels_and_link_routes(
    fixture_db: SimpleNamespace, real_app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Discover joined channels as a manager and consume a member offer once."""
    from unittest.mock import AsyncMock
    from preloop.api.auth import get_current_active_user
    from preloop.api.endpoints import chat

    f = fixture_db
    real_app.dependency_overrides[get_current_active_user] = lambda: f.user
    channels = AsyncMock(
        return_value={
            "channels": [{"id": "CEXAMPLE", "name": "approvals", "is_private": True}],
            "response_metadata": {"next_cursor": "next-page"},
        }
    )
    monkeypatch.setattr("preloop.services.chat_setup.provider_request", channels)
    base = f"/api/v1/chat/connections/{f.connection.id}"
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=real_app), base_url="https://example.com"
    ) as client:
        response = await client.get(base + "/slack-channels", params={"cursor": "page"})
        assert response.status_code == 200, response.text
        assert response.json() == {
            "channels": [{"id": "CEXAMPLE", "name": "approvals"}],
            "next_cursor": "next-page",
        }
        assert "cursor=page" in channels.await_args.args[-1]
        channels.side_effect = [
            channels.return_value,
            {"channel": {"id": "CSAVED", "name": "saved-destination"}},
        ]
        response = await client.get(
            base + "/slack-channels", params={"selected_channel": "CSAVED"}
        )
        assert response.json()["channels"][-1] == {
            "id": "CSAVED",
            "name": "saved-destination",
        }
        assert channels.await_args.args[-1] == "/conversations.info?channel=CSAVED"
        monkeypatch.setattr(chat, "has_permission", lambda *args: False)
        assert (await client.get(base + "/slack-channels")).status_code == 403
        assert channels.await_count == 3

        crud_chat.connections.update(
            f.db, db_obj=f.connection, obj_in={"slack_app_id": "AEXAMPLE"}
        )
        for suffix in ("", "?limit=1"):
            listing = (await client.get("/api/v1/chat/connections" + suffix)).json()
            assert listing["providers_connected"] == ["slack"]
            assert (
                listing["connections"][0]["open_dm_url"]
                == "https://slack.com/app_redirect?app=AEXAMPLE&team=team-test"
            )
        count = (await client.get("/api/v1/chat/connections?count_only=true")).json()
        assert "providers_connected" not in count
        crud_chat.identities.delete(f.db, id=f.identity.id)
        proof = crud_chat.offer_slack_link(f.db, f.connection, "UMEMBER", "@member")
        body = {"slack_user_id": "UMEMBER", "proof": proof}
        assert (
            await client.post(
                f"/api/v1/chat/connections/{uuid4()}/slack-link", json=body
            )
        ).status_code == 404
        preview = base + "/slack-link/preview"
        assert (
            await client.post(preview, json={**body, "slack_user_id": "OTHER"})
        ).status_code == 409
        for _ in range(2):
            assert (await client.post(preview, json=body)).json()[
                "slack_user_label"
            ] == "@member"
            assert not crud_chat.identity(f.db, f.connection.id, user_id=f.user.id)
        body["approval_notifications"] = True
        assert (await client.post(base + "/slack-link", json=body)).json() == {
            "linked": True,
            "external_user_label": "@member",
        }
        assert (await client.post(preview, json=body)).status_code == 409
        assert crud_chat.identity(
            f.db, f.connection.id, user_id=f.user.id
        ).approval_notifications
        assert (await client.post(base + "/slack-link", json=body)).status_code == 409
        assert (await client.delete(base + "/identity")).status_code == 204
        for action in ("chat_identity_linked", "chat_identity_unlinked"):
            (event,) = crud_audit_log.get_by_account(
                f.db, account_id=f.account.id, action=action
            )
            assert event.user_id == f.user.id
            assert event.details["method"] == "slack_offer"
            assert event.details["chat_member_id"] == "UMEMBER"
            assert proof not in str(event.details)
        stale = crud_chat.offer_slack_link(f.db, f.connection, "UMEMBER")
        offer = crud_chat.slack_offer(f.db, f.connection, f.user, stale, "UMEMBER")
        crud_chat.work.update(
            f.db,
            db_obj=offer,
            obj_in={"next_attempt_at": datetime.utcnow() - timedelta(seconds=1)},
        )
        for path in (preview, base + "/slack-link"):
            assert (
                await client.post(path, json={**body, "proof": stale})
            ).status_code == 409
        fresh = crud_chat.offer_slack_link(f.db, f.connection, "UMEMBER")
        crud_chat.connections.update(
            f.db, db_obj=f.connection, obj_in={"enabled": False}
        )
        for path in (preview, base + "/slack-link"):
            assert (
                await client.post(path, json={**body, "proof": fresh})
            ).status_code == 409
        assert (await client.get(base + "/slack-channels")).status_code == 404


@pytest.mark.asyncio
@pytest.mark.parametrize("permitted", [False, True])
async def test_sample_dm_requires_eligible_approver(
    fixture_db: SimpleNamespace,
    real_app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
    permitted: bool,
) -> None:
    """Reject an undeliverable test DM without persisting an orphaned request."""
    from preloop.api.auth import get_current_active_user
    from preloop.api.endpoints import chat_setup

    f = fixture_db
    real_app.dependency_overrides[get_current_active_user] = lambda: f.user
    workflow = models.ApprovalWorkflow(
        account_id=f.account.id,
        name="Default",
        approval_type="standard",
        is_default=True,
        approver_user_ids=[str(uuid4())] if permitted else [],
    )
    f.db.add(workflow)
    f.db.commit()
    monkeypatch.setattr(
        chat_setup,
        "has_permission",
        lambda user, perm, db: perm != "decide_approvals" or permitted,
    )
    from unittest.mock import AsyncMock

    monkeypatch.setattr(chat_setup, "slack_channel_name", AsyncMock(return_value=None))
    path = f"/api/v1/chat/setup/slack/{f.connection.id}/test"
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=real_app), base_url="https://example.com"
    ) as client:
        rejected = await client.post(path, json={"approval": True})
        assert rejected.status_code == 422, rejected.text
        assert "eligible approver" in rejected.json()["detail"]
        assert crud_approval_request.get_multi(f.db, account_id=str(f.account.id)) == []
        assert crud_chat.work.get_multi(f.db, account_id=str(f.account.id)) == []
        shared = await client.post(
            path, json={"approval": True, "channel_id": "CEXAMPLE"}
        )
        assert shared.status_code == 200, shared.text


@pytest.mark.asyncio
@pytest.mark.parametrize("channel", ["", "CREVIEW"])
async def test_setup_delivery_history_tracks_its_own_receipt(
    fixture_db: SimpleNamespace,
    real_app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
    channel: str,
) -> None:
    """Expose the sample to its sender from queueing through the decision."""
    from unittest.mock import AsyncMock

    from preloop.api.auth import get_current_active_user
    from preloop.api.endpoints import chat
    from preloop.models.crud import crud_approval_workflow

    f = fixture_db
    real_app.dependency_overrides[get_current_active_user] = lambda: f.user
    crud_approval_workflow.create(
        f.db,
        obj_in={"name": "Review", "is_default": True, "approval_type": "standard"},
        account_id=str(f.account.id),
    )
    monkeypatch.setattr(
        "preloop.services.slack_approvals.slack_post",
        AsyncMock(
            return_value={
                "ok": True,
                "ts": "1.1",
                "channel": {"id": channel or "DDM", "name": "reviews"},
            }
        ),
    )
    monkeypatch.setattr(
        "preloop.api.endpoints.chat_setup.slack_channel_name",
        AsyncMock(return_value="reviews"),
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=real_app), base_url="https://example.com"
    ) as client:
        queued_after = datetime.utcnow()
        response = await client.post(
            f"/api/v1/chat/setup/slack/{f.connection.id}/test",
            json={"approval": True, "channel_id": channel},
        )
        assert response.status_code == 200
        receipt_id = UUID(response.json()["delivery_id"])

    def history() -> dict[str, Any]:
        return chat.list_deliveries(f.connection.id, f.db, f.user, receipt_id)[
            "deliveries"
        ][0]

    assert history()["destination"] == (
        "#reviews" if channel else "DM to external-test"
    )
    queued = history()
    assert queued["sent"] is False
    created = datetime.fromisoformat(queued["created_at"].removesuffix("Z"))
    assert queued_after <= created <= datetime.utcnow()
    assert await process_one(f.db, real_app)
    assert history()["sent_at"] and history()["decision"] == "pending"
    receipt = crud_chat.work.get(f.db, id=receipt_id)
    request = crud_approval_request.get(
        f.db, id=UUID(receipt.payload["slack_approval"])
    )
    # Auto-approval and desktop control have their own timeout authorities.
    past = datetime.utcnow() - timedelta(seconds=1)
    crud_approval_request.update(
        f.db, db_obj=request, obj_in={"expires_at": past, "timeout_decision": "approve"}
    )
    assert history()["decision"] == "pending"
    crud_approval_request.update(
        f.db,
        db_obj=request,
        obj_in={"tool_name": "desktop_control", "timeout_decision": "decline"},
    )
    assert history()["decision"] == "pending"
    now = datetime.utcnow()
    crud_approval_request.update(
        f.db, db_obj=request, obj_in={"status": "approved", "resolved_at": now}
    )
    assert history()["decision"] == "approved"
    assert history()["resolved_at"] == now.isoformat() + "Z"
    assert not crud_chat.recent_deliveries(
        f.db,
        connection_id=f.connection.id,
        account_id=f.account.id,
        user_id=uuid4(),
        delivery_id=receipt_id,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["pending", "expired"])
async def test_first_post_after_deadline_records_only_an_expiry_notice(
    fixture_db: SimpleNamespace,
    real_app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
    status: str,
) -> None:
    """An expiry notice was posted, but nobody received a button in time."""
    from unittest.mock import AsyncMock

    from preloop.models.crud import crud_approval_workflow

    f = fixture_db
    workflow = crud_approval_workflow.create(
        f.db,
        obj_in={"name": "Review", "approval_type": "standard"},
        account_id=str(f.account.id),
    )
    request = crud_approval_request.create(
        f.db,
        obj_in={
            "account_id": f.account.id,
            "approval_workflow_id": workflow.id,
            "tool_name": "sample_tool",
            "tool_args": {},
            "expires_at": datetime.utcnow() - timedelta(seconds=1),
            "status": status,
        },
    )
    receipt = crud_chat.receive(
        f.db,
        connection=f.connection,
        event_id=f"approval:{request.id}:channel",
        external_user_id="",
        payload={"channel_id": "CREVIEW", "slack_approval": str(request.id)},
    )
    post = AsyncMock(return_value={"ok": True, "ts": "1.1"})
    monkeypatch.setattr("preloop.services.slack_approvals.slack_post", post)
    assert await process_one(f.db, real_app)
    f.db.refresh(receipt)
    assert receipt.payload["posted_after_expiry"] and receipt.payload["delivered_at"]
    blocks = post.await_args.kwargs["blocks"]
    assert "Nobody answered, so the call was refused." in str(blocks)
    assert all(block["type"] != "actions" for block in blocks)


def test_shared_workflow_receipts_follow_management_and_view_permission(
    fixture_db: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A manager sees shared posts, while private tests and decisions stay scoped."""
    from fastapi import HTTPException
    from preloop.api.endpoints import approval_requests, chat
    from tests.services.test_personal_chat_approvals import default_request

    f = fixture_db
    request = default_request(f)
    shared = crud_chat.receive(
        f.db,
        connection=f.connection,
        event_id=f"approval:{request.id}:channel",
        external_user_id="",
        payload={
            "channel_id": "CREVIEW",
            "channel_name": "reviews",
            "slack_approval": str(request.id),
        },
    )
    other = crud_chat.receive(
        f.db,
        connection=f.connection,
        event_id=f"slack-test:{uuid4()}",
        external_user_id="another-member",
        payload={"actor_id": str(uuid4()), "slack_approval": str(request.id)},
    )
    mine = crud_chat.receive(
        f.db,
        connection=f.connection,
        event_id=f"slack-test:{uuid4()}",
        external_user_id=f.identity.external_user_id,
        payload={"actor_id": str(f.user.id), "slack_approval": str(request.id)},
    )

    def rows(receipt: models.ChatWork) -> list[dict[str, Any]]:
        return chat.list_deliveries(f.connection.id, f.db, f.user, receipt.id)[
            "deliveries"
        ]

    assert rows(shared)[0]["destination"] == "#reviews"
    assert not rows(other)
    crud_chat.work.update(
        f.db,
        db_obj=shared,
        obj_in={"last_error": "Invite the app.", "status": "failed"},
    )
    health = chat.list_connections(f.db, f.user)["connections"][0]["approval_delivery"]
    assert health["last_failure_destination"] == "#reviews"
    assert health["last_failure_status"] == "failed"
    monkeypatch.setattr(chat, "has_permission", lambda *args: False)
    assert not rows(shared)
    assert rows(mine)[0]["decision"] == "pending"

    def deny(*args: Any, **kwargs: Any) -> None:
        raise HTTPException(403)

    monkeypatch.setattr(approval_requests, "check_global_approval_permission", deny)
    assert rows(mine)[0]["decision"] is None


@pytest.mark.parametrize("size", [40, 300, 1240, 41000])
def test_review_limits(size: int) -> None:
    """Keep long arguments out of banners and require a complete review."""
    from preloop.services.slack_approvals import approval_message, review_modal

    request = models.ApprovalRequest(
        id=uuid4(),
        tool_name="refund",
        status="pending",
        tool_args={"other": "z" * size, "currency": "EUR", "amount": 42},
        rule_context={
            "referenced_args": ["amount", "currency"],
            "rule_name": "Check",
            "expression": "amount > 10",
        },
        approval_workflow=models.ApprovalWorkflow(approval_type="standard"),
    )
    message, _ = approval_message(request, uuid4(), [], requester="Reviewer")
    blocks = str(message["blocks"])
    assert "Asked by Reviewer" in message["text"] and "EUR" not in message["text"]
    assert blocks.index("amount") < blocks.index("currency") < blocks.index("other")
    assert blocks.count("compared by the rule") == 2
    assert ("Review and approve" in blocks) == (size > 300)
    if size == 1240:
        assert "z" * 300 + "… (1,240 characters)" in blocks
    request.tool_args["note_body"] = "private value"
    modal = review_modal(request, "receipt", None, None)
    assert ("submit" in modal) == (size < 40000)
    assert "private value" not in str(modal) and "private value" not in str(
        approval_message(request, uuid4(), [])
    )
    if size < 40000:
        assert "Not shown in Slack" in str(modal)
    else:
        assert "Open case to decide" in str(modal)


def test_claim_decision_first(fixture_db: SimpleNamespace) -> None:
    """A signed decision wins the next worker pass over older rechecks."""
    f = fixture_db
    for i in range(200):
        crud_chat.receive(
            f.db,
            connection=f.connection,
            external_user_id="",
            event_id=f"check-{i}",
            payload={"slack_approval": str(uuid4())},
        )
    decision = crud_chat.receive(
        f.db,
        connection=f.connection,
        external_user_id="member",
        event_id="slack-action:example",
        payload={"slack_decision": str(uuid4())},
    )
    assert crud_chat.claim(f.db).id == decision.id


def test_quorum_and_automatic_outcomes() -> None:
    """A vote removes the voter's controls even before final resolution."""
    from preloop.services.slack_approvals import approval_message

    request = models.ApprovalRequest(
        id=uuid4(),
        tool_name="refund",
        status="pending",
        responses=[{"decision": "approved"}],
        approval_workflow=models.ApprovalWorkflow(
            approval_type="standard", approvals_required=2
        ),
    )
    message, _ = approval_message(request, uuid4(), [], recipient_voted=True)
    assert "Your response was recorded · 1 of 2 approved" in str(message)
    assert all(block["type"] != "actions" for block in message["blocks"])
    request.status = "approved"
    request.auto_approved_reason = "timeout"
    assert "Approved automatically at the deadline" in str(
        approval_message(request, uuid4(), [])
    )


def test_park_expiry_wakes_chat(fixture_db: SimpleNamespace) -> None:
    """A parked expiry commits the outcome and both due times together."""
    from preloop.services.approval_park import _mark_expired
    from tests.services.test_personal_chat_approvals import default_request

    f = fixture_db
    request = default_request(f)
    copies = [
        crud_chat.receive(
            f.db,
            connection=f.connection,
            external_user_id=target,
            event_id=f"approval:{request.id}:{target}",
            payload={"slack_approval": str(request.id)},
            next_attempt_at=datetime.utcnow() + timedelta(minutes=1),
        )
        for target in ("channel", "member")
    ]
    _mark_expired(f.db, [request.id], datetime.utcnow())
    f.db.expire_all()
    assert request.status == "expired"
    assert all(row.next_attempt_at <= datetime.utcnow() for row in copies)


@pytest.mark.parametrize("reason", ["true", " Review changes ", True])
def test_literal_call_details_and_safe_json(reason: str | bool) -> None:
    """The message and form show literal arguments in decision order."""
    from preloop.services.slack_approvals import approval_message, review_modal
    from preloop.services.mattermost_approvals import approval_card

    literal = "<!channel> <@U012345> ``` *bold* <https://example.com|link>"
    request = models.ApprovalRequest(
        id=uuid4(),
        status="pending",
        tool_name="execute_sql",
        agent_reasoning=literal,
        server_name="Warehouse",
        tool_args={
            "query": "SELECT 1",
            "command": literal,
            "script": "print(2)",
            "items": json.dumps([{"count": 2, "body": "withheld"}]),
            "project": "Example",
            "priority": "High",
            "code": "withheld",
            literal: literal,
        },
        rule_context={"rule_name": "Review changes", "expression": reason},
        approval_workflow=models.ApprovalWorkflow(approval_type="standard"),
    )
    message, _ = approval_message(request, uuid4(), [])
    modal = review_modal(request, "receipt", None, None)
    for surface in (message, modal):
        blocks = surface["blocks"]
        assert blocks[0]["text"]["text"] == "Execute SQL"
        assert str(blocks).count("execute_sql") == 1
        assert "withheld" not in str(blocks) and "Why" not in str(blocks)
        assert (
            str(blocks).index("Agent reason")
            < str(blocks).index("SELECT")
            < str(blocks).index("Warehouse")
        )
        code = [
            el["elements"][0]["text"]
            for b in blocks
            if b["type"] == "rich_text"
            for el in b["elements"]
            if el["type"] == "rich_text_preformatted"
        ]
        assert code[:3] == ["SELECT 1", literal, "print(2)"]
        assert '\n    "count": 2' in code[3]
        fields = next(block["fields"] for block in blocks if "fields" in block)
        assert [f["text"] for f in fields] == ["*project*\nExample", "*priority*\nHigh"]
        for block in blocks:
            for item in block.get("fields", []) + block.get("elements", []):
                if item["type"] == "mrkdwn":
                    assert literal not in item["text"]
    _, attachment, _ = approval_card(request)
    fields = {field["title"]: field["value"] for field in attachment["fields"]}
    assert "Explanation" not in fields and "withheld" not in str(fields)
    assert fields["command"].count(chr(96) * 3) == 2
    assert "@U012345" not in str(fields)
    assert '\n    "count": 2' in fields["items"]


@pytest.mark.parametrize(
    "args", [{"script": "📦" * 25000}, {f"k{i}": "x!" for i in range(120)}]
)
def test_rich_text_bounds(args: dict[str, str]) -> None:
    """Oversize calls keep actions and cannot be approved from a partial form."""
    from preloop.services.slack_approvals import approval_message, review_modal

    request = models.ApprovalRequest(
        id=uuid4(),
        status="pending",
        tool_name="run_script",
        tool_args=args,
        approval_workflow=models.ApprovalWorkflow(approval_type="standard"),
    )
    message, _ = approval_message(request, uuid4(), [])
    modal = review_modal(request, "receipt", None, None)
    assert "submit" not in modal and "Open case to decide" in str(modal)
    assert [button["action_id"] for button in message["blocks"][-1]["elements"]] == [
        "review",
        "decline",
        "open",
    ]
    for surface, maximum in ((message, 50), (modal, 100)):
        assert len(surface["blocks"]) <= maximum
        for block in surface["blocks"]:
            if "text" in block:
                assert len(block["text"]["text"].encode("utf-16-le")) <= 6000
            if block["type"] == "rich_text":
                for section in block["elements"]:
                    assert (
                        sum(
                            len(el["text"].encode("utf-16-le"))
                            for el in section["elements"]
                        )
                        <= 4000
                    )
