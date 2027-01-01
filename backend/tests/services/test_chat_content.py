"""Account choices, access boundaries and literal chat rendering."""

import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock
from uuid import uuid4

import pytest
from fastapi import HTTPException

from preloop.models import models
from preloop.services import chat_approval_context as context
from preloop.services import mattermost_approvals as mm
from preloop.services import slack_approvals as slack
from preloop.services.sensitive_data.reference import (
    REFERENCE_MARKER,
    POLICY_HELD_ARGS_KEY,
    SEALED_ARGS_KEY,
)
from tests.services import test_chat_backend as fixtures

fixture_db = fixtures.fixture_db


def call(**args: Any) -> models.ApprovalRequest:
    """Build an ordinary call without any connected provider."""
    return models.ApprovalRequest(
        id=uuid4(),
        tool_name="send_reply",
        status="pending",
        tool_args=args,
        rule_context={},
        approval_workflow=models.ApprovalWorkflow(approval_type="standard"),
    )


def test_identifier_only_exception() -> None:
    """A name alone cannot turn arbitrary text into an identifier."""
    request = call(
        message_id="m-123",
        replyMessageId="123456.123",
        fileIds=["abc", "xyz"],
        documentID=42,
        message_ids=["contains spaces"],
        file_id="https://example.com",
        body_id="a" * 129,
        text_id="two lines\n",
        code="42",
        payload={"file_id": "f-1"},
    )
    args = {a.name: a.value for a in context.approval_arguments(request)}
    assert args["message_id"] == "m-123" and args["documentID"] == "42"
    assert args["replyMessageId"] == "123456.123"
    assert json.loads(args["fileIds"]) == ["abc", "xyz"]
    assert "f-1" in args["payload"]
    for key in ("message_ids", "file_id", "body_id", "text_id", "code"):
        assert not args[key]


@pytest.mark.parametrize(
    "flag",
    [
        "reference_only",
        REFERENCE_MARKER,
        "held_spans",
        "has_held_content",
        "tool_args_redacted",
        "approver_view",
        "source",
        SEALED_ARGS_KEY,
        POLICY_HELD_ARGS_KEY,
    ],
)
def test_filtered_even_with_consent(flag: str) -> None:
    """A display choice cannot reveal policy or reference material."""
    request = call(message_markdown="withheld sample")
    if flag == REFERENCE_MARKER:
        request.tool_args[flag] = True
    elif flag in (SEALED_ARGS_KEY, POLICY_HELD_ARGS_KEY):
        request.tool_args[flag] = "unused"
    else:
        request.rule_context = {
            flag: {"approver_view": "redacted", "source": "sensitive_data_rule"}.get(
                flag, True
            )
        }
    for view in (
        slack.approval_message(request, uuid4(), [], show_content=True),
        slack.review_modal(request, "receipt", None, None, show_content=True),
        mm.approval_card(request, show_content=True),
    ):
        assert "withheld sample" not in str(view)


def test_literal_and_credentials() -> None:
    """Render only literal text, even inside serialized arguments."""
    literal = (
        "Hello<br />🌍\n<!channel> @all [link](https://example.com) ``` <b>text</b>"
    )
    request = call(
        message_markdown=literal,
        body={"token": "hidden1", "content": "nested"},
        code="password=hidden2",
        text=json.dumps({"secret": "hidden3"}),
        content="Bearer sample12345",
        payload=json.dumps({"body": "encoded"}),
    )
    message, _ = slack.approval_message(request, uuid4(), [], show_content=True)
    modal = slack.review_modal(request, "receipt", None, None, show_content=True)
    text, attachment, _ = mm.approval_card(request, show_content=True)
    assert "Hello" not in message["text"] + text + attachment["fallback"]
    for view in (message, modal, attachment):
        assert "nested" in str(view) and "encoded" in str(view)
        assert not any(
            word in str(view)
            for word in ("hidden1", "hidden2", "hidden3", "sample12345")
        )
    assert "@all" not in str(attachment)
    for view in (message, modal):
        assert literal.replace("<br />", "\n") in [
            item["text"]
            for b in view["blocks"]
            if b["type"] == "rich_text"
            for group in b["elements"]
            for item in group["elements"]
            if item["type"] == "text"
        ]


@pytest.mark.parametrize("size", [1500, 6000, 41000])
def test_review_and_limits(size: int) -> None:
    """The form is complete or has no submit action."""
    request = call(body="🌍" * size + "END")
    message, _ = slack.approval_message(request, uuid4(), [], show_content=True)
    modal = slack.review_modal(request, "receipt", None, None, show_content=True)
    assert "Review and approve" in str(message) and "shortened" in str(message)
    assert "END" not in str(message)
    assert ("submit" in modal) == (size < 20000)
    if "submit" in modal:
        assert str(modal).count("🌍") == size and "END" in str(modal)
    else:
        assert "Open case to decide" in str(modal)
    for surface, maximum in ((message, 50), (modal, 100)):
        assert len(surface["blocks"]) <= maximum
        assert slack._text_size(surface["blocks"]) <= 40000
    _, attachment, summary = mm.approval_card(request, show_content=True)
    assert summary and "Shortened" in str(attachment)
    assert len(json.dumps(attachment)) < 760000


def test_settings(fixture_db: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> None:
    """Only account administrators can change independently audited choices."""
    from preloop.api.endpoints import chat
    from preloop.models.crud import crud_audit_log

    f = fixture_db
    log = Mock(wraps=crud_audit_log.log_action)
    monkeypatch.setattr(crud_audit_log, "log_action", log)
    assert chat.list_connections(f.db, f.user)["approval_content"] == {
        "direct_messages": True,
        "channels": False,
    }
    patch = chat.ContentUpdate(destination="direct_messages", enabled=False)
    assert chat.update_approval_content(patch, f.db, f.user) == {
        "direct_messages": False,
        "channels": False,
    }
    chat.update_approval_content(patch, f.db, f.user)
    assert log.call_count == 1 and log.call_args.kwargs["details"] == {
        "direct_messages": {"from": True, "to": False}
    }
    member = models.User(id=uuid4(), account_id=f.account.id, is_active=True)
    with pytest.raises(HTTPException) as denied:
        chat.update_approval_content(patch, f.db, member)
    assert denied.value.status_code == 403
    from tests.permission_helpers import grant_permission

    member.username = f"member-{member.id}"
    member.email = "admin@example.com"
    member.hashed_password = "unused"
    f.db.add(member)
    f.db.flush()
    grant_permission(f.db, member, "manage_account")
    channel = chat.ContentUpdate(destination="channels", enabled=True)
    assert chat.update_approval_content(channel, f.db, member) == {
        "direct_messages": False,
        "channels": True,
    }


@pytest.mark.parametrize(
    ("saved", "direct", "channels"),
    [
        (None, True, False),
        ({"channels": True}, True, True),
        ({"direct_messages": False}, False, False),
        ({"direct_messages": "yes", "channels": 1}, False, False),
    ],
)
def test_defaults(saved: dict[str, Any] | None, direct: bool, channels: bool) -> None:
    """Direct messages start on. A saved choice wins, and only a boolean counts."""
    account = models.Account(meta_data={context.CONTENT_SETTING: saved})
    assert context.content_settings(account) == {
        "direct_messages": direct,
        "channels": channels,
    }


def test_channel_and_dm_scope(
    fixture_db: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A channel has no member's private consent scope. Revocations win."""
    f = fixture_db
    request = call(body="Sample content")
    request.account_id = f.account.id

    visible = Mock(return_value=request)
    monkeypatch.setattr(context.crud_approval_request, "get_visible", visible)
    f.account.meta_data = {
        context.CONTENT_SETTING: {"channels": True, "direct_messages": False}
    }
    assert context.content_allowed(f.db, f.account, request, direct=False)
    assert visible.call_args.kwargs["viewer_id"] is None
    assert not context.content_allowed(
        f.db, f.account, request, direct=True, actor=f.user
    )
    f.account.meta_data = {context.CONTENT_SETTING: {"direct_messages": True}}
    assert not context.content_allowed(f.db, f.account, request, direct=False)
    assert context.content_allowed(f.db, f.account, request, direct=True, actor=f.user)
    assert visible.call_args.kwargs["viewer_id"] == f.user.id
    visible.return_value = None
    assert not context.content_allowed(
        f.db, f.account, request, direct=True, actor=f.user
    )
    visible.return_value = request
    f.user.is_active = False
    assert not context.content_allowed(
        f.db, f.account, request, direct=True, actor=f.user
    )


@pytest.mark.parametrize("provider", ["slack", "teams", "mattermost"])
def test_webhook_content_in_card_only(provider: str) -> None:
    """Add literal content only to the outgoing card and keep the outbox safe."""
    from preloop.services.chat_content_delivery import channel_message
    from preloop.services.teams_webhook import approval_card

    request = call(body="@all <br>**hello** 🌍" + "x" * 5000)
    payload: dict[str, Any]
    if provider == "teams":
        payload = approval_card(
            "Request", "send_reply", "pending", "https://example.com"
        )
    elif provider == "slack":
        payload = {"text": "fallback", "blocks": [{"type": "actions"}]}
    else:
        payload = {"text": "fallback", "attachments": [{"fallback": "Request"}]}
    result = channel_message(provider, payload, request)
    assert "hello" in str(result) and "shortened" in str(result).lower()
    assert "hello" not in str(payload) and "hello" not in result.get("text", "")
    if provider == "teams":
        assert "RichTextBlock" in str(result)
        assert len(json.dumps(result)) <= 28 * 1024
    if provider == "mattermost":
        assert "@all" not in str(result)


@pytest.mark.asyncio
async def test_slack_echo_of_complete_review() -> None:
    """A complete Unicode view can exceed the ordinary provider response cap."""
    import httpx
    from preloop.services.chat_providers import ChatProviderConfig
    from preloop.services.chat_setup import provider_request

    view = slack.review_modal(
        call(body="例" * 35000), "receipt", None, None, show_content=True
    )
    assert "submit" in view
    transport = httpx.MockTransport(
        lambda request: httpx.Response(200, json={"ok": True, "view": view})
    )
    async with httpx.AsyncClient(transport=transport) as client:
        response = await provider_request(
            ChatProviderConfig("slack", "workspace", "", "sample"),
            "POST",
            "/views.open",
            client=client,
            delivery=True,
        )
    assert response["view"] == view


def test_webhook_rechecks_before_signing(fixture_db: SimpleNamespace) -> None:
    """Retries use the current route and choice, never the first attempt's text."""
    from sqlalchemy.orm import sessionmaker

    from preloop.services.chat_content_delivery import workflow_body
    from tests.services.test_mattermost_approvals import make_request

    f = fixture_db
    request = make_request(f, {"body": "sample body"})
    url = "https://example.com/approval"
    request.approval_workflow.channel_configs = {"slack": {"url": url}}
    f.db.commit()
    route = (f.account.id, request.approval_workflow_id, request.id, "slack")
    factory = sessionmaker(f.engine)
    queued = b'{"blocks":[{"type":"actions"}],"text":"notice"}'
    assert workflow_body(factory, route, url, queued) == queued
    f.account.meta_data = {context.CONTENT_SETTING: {"channels": True}}
    f.db.commit()
    assert b"sample body" in workflow_body(factory, route, url, queued)
    assert workflow_body(factory, route, url + "/changed", queued) == queued
    f.account.meta_data = {}
    f.db.commit()
    assert workflow_body(factory, route, url, queued) == queued


def test_many_arguments_preserve_actions_and_complete_review() -> None:
    """Keep long messages discoverable even after eight ordinary options."""
    request = call(**{f"option_{i}": "small" for i in range(10)}, body="visible reply")
    message, _ = slack.approval_message(request, uuid4(), [], show_content=True)
    assert "visible reply" in str(message["blocks"])
    assert "Review and approve" in str(message)
    request.tool_args = {f"body_{i}": "🌍" * 900 for i in range(30)}
    message, _ = slack.approval_message(request, uuid4(), [], show_content=True)
    view = slack.review_modal(request, "receipt", None, None, show_content=True)
    assert "Open case to decide" in str(view) and "submit" not in view
    assert len(message["blocks"]) <= 50 and slack._text_size(message["blocks"]) <= 40000
    assert len(view["blocks"]) <= 100 and slack._text_size(view["blocks"]) <= 40000
    for block in message["blocks"] + view["blocks"]:
        if block["type"] == "rich_text":
            assert all(slack._text_size(part) <= 2000 for part in block["elements"])
    assert message["blocks"][-1]["type"] == "actions"


def test_short_content_does_not_require_a_second_review() -> None:
    """An ordinary message within the preview can be decided directly."""
    request = call(message_markdown="sample reply" * 75)
    message, _ = slack.approval_message(request, uuid4(), [], show_content=True)
    assert "sample reply" in str(message["blocks"])
    assert message["blocks"][-1]["elements"][0]["action_id"] == "approve"
    assert "sample reply" not in message["text"]
    assert "sample reply" not in str(slack.approval_message(request, uuid4(), []))
