"""Mattermost approval buttons, from the delivered post to the recorded vote."""

import json
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI, HTTPException
from sqlalchemy.orm import sessionmaker

from preloop.config import settings
from preloop.models import models
from preloop.models.crud import (
    crud_approval_request,
    crud_approval_workflow,
    crud_chat,
)
from preloop.services import chat_providers, chat_worker, mattermost_approvals
from preloop.utils.encryption import encrypt_value
from tests.services import test_chat_backend as fixtures

fixture_db = fixtures.fixture_db
real_app = fixtures.real_app
PUBLIC_URL = "https://app.example.com"


@pytest.fixture
def mattermost(
    fixture_db: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> SimpleNamespace:
    """Link the member over a direct-message bot and record its API calls."""
    f = fixture_db
    f.connection.provider = "mattermost"
    f.connection.credentials_encrypted = encrypt_value(
        json.dumps(
            {
                # A direct-message connection has no slash-command secret.
                "verification_secret": "",
                "bot_token": "fixture-token",
                "bot_user_id": "bot-test",
                "base_url": "https://mattermost.example.com",
            }
        )
    )
    f.identity.approval_notifications = True
    f.db.commit()
    monkeypatch.setattr(settings, "preloop_url", PUBLIC_URL)
    monkeypatch.setattr(
        chat_worker, "get_session_factory", lambda: sessionmaker(f.engine)
    )
    f.posts, f.edits = [], []

    async def send(
        config: Any, target: str, text: str, *args: Any, **kwargs: Any
    ) -> str:
        f.posts.append({"target": target, "text": text, **kwargs})
        return "post-1"

    async def edit(
        config: Any, address: Any, message_id: str, text: str, **kwargs: Any
    ) -> None:
        f.edits.append({"message_id": message_id, "text": text, **kwargs})

    monkeypatch.setattr(chat_worker, "send_private_reply", send)
    monkeypatch.setattr(chat_providers, "edit_private_reply", edit)
    monkeypatch.setattr(mattermost_approvals, "edit_private_reply", edit)
    return f


def make_request(
    f: SimpleNamespace, tool_args: dict[str, Any] | None = None, **values: Any
) -> models.ApprovalRequest:
    """Create a request on the unrestricted default workflow."""
    workflow = crud_approval_workflow.get_default(f.db, account_id=str(f.account.id))
    if workflow is None:
        workflow = models.ApprovalWorkflow(
            account_id=f.account.id,
            name="Default",
            is_default=True,
            approval_type="standard",
            approvals_required=values.pop("approvals_required", 1),
        )
        f.db.add(workflow)
        f.db.commit()
    return crud_approval_request.create(
        f.db,
        obj_in={
            "account_id": f.account.id,
            "approval_workflow_id": workflow.id,
            "tool_name": "sample_tool",
            "tool_args": tool_args if tool_args is not None else {"count": 2},
            "managed_agent_name": "Example @channel agent",
            "expires_at": datetime.utcnow() + timedelta(minutes=5),
            **values,
        },
    )


async def deliver(
    f: SimpleNamespace, app: FastAPI, request: models.ApprovalRequest
) -> models.ChatWork:
    """Queue and send the private copy for the linked member."""
    assert (
        chat_worker.enqueue_approval_notifications(
            f.account.id, request.id, [f.user.id]
        )
        == 1
    )
    assert await chat_worker.process_one(f.db, app)
    (row,) = crud_chat.work.get_multi(
        f.db,
        account_id=str(f.account.id),
        event_id=f"approval:{request.id}:{f.user.id}",
    )
    assert row.provider_message_id == "post-1", row.last_error
    return row


def buttons(f: SimpleNamespace) -> dict[str, dict[str, Any]]:
    """Return the buttons of the delivered post by name."""
    (attachment,) = f.posts[-1]["attachments"]
    return {action["name"]: action for action in attachment["actions"]}


async def press(
    f: SimpleNamespace,
    app: FastAPI,
    button: dict[str, Any],
    *,
    context: dict[str, Any] | None = None,
    **changes: Any,
) -> httpx.Response:
    """Post what a Mattermost server sends for a pressed button."""
    url = button["integration"]["url"]
    assert url == f"{PUBLIC_URL}/api/v1/chat/ingress/{f.connection.id}"
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url=PUBLIC_URL
    ) as client:
        return await client.post(
            url,
            json={
                "user_id": f.identity.external_user_id,
                "post_id": "post-1",
                "channel_id": "dm",
                "trigger_id": str(uuid4()),
                "context": {**button["integration"]["context"], **(context or {})},
                **changes,
            },
        )


def make_due(f: SimpleNamespace) -> None:
    """Bring queued work forward instead of waiting."""
    f.db.expire_all()
    for row in crud_chat.work.get_multi(f.db, account_id=str(f.account.id)):
        if row.status == "pending":
            row.next_attempt_at = datetime.utcnow()
    f.db.commit()


def decisions(f: SimpleNamespace) -> list[models.ChatWork]:
    """Return the queued button decisions."""
    f.db.expire_all()
    return [
        row
        for row in crud_chat.work.get_multi(f.db, account_id=str(f.account.id))
        if row.payload.get("mattermost_decision")
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("name", "status", "progress", "color"),
    [
        ("Approve", "approved", "Approving…", "#26D962"),
        ("Deny", "declined", "Denying…", "#FF5D5D"),
    ],
)
async def test_button_decides_and_closes_the_post(
    mattermost: SimpleNamespace,
    real_app: FastAPI,
    name: str,
    status: str,
    progress: str,
    color: str,
) -> None:
    """One press records the member's vote and replaces the buttons."""
    f = mattermost
    request = make_request(f, {"amount": 25, "note": "see [this](http://x.example)"})
    receipt = await deliver(f, real_app, request)
    post = f.posts[-1]
    assert post["target"] == f.identity.external_user_id
    assert f"({PUBLIC_URL}/console/approval/{request.id})" in post["text"]
    assert "?action=" not in post["text"], "links that only open a page are gone"
    (attachment,) = post["attachments"]
    fields = {field["title"]: field["value"] for field in attachment["fields"]}
    assert fields["Tool"].startswith("sample")
    assert fields["amount"] == "25"
    assert "[this](" not in fields["note"], "agent text must not become a link"
    assert "@channel" not in json.dumps(post["attachments"]) + post["text"]
    assert "text" not in attachment
    assert list(buttons(f)) == ["Approve", "Deny"]

    response = await press(f, real_app, buttons(f)[name])
    assert response.status_code == 200
    (updated,) = response.json()["update"]["props"]["attachments"]
    assert "actions" not in updated and progress in updated["text"]

    make_due(f)
    assert await chat_worker.process_one(f.db, real_app)
    f.db.refresh(request)
    assert request.status == status
    assert request.answered_via == "mattermost"
    votes = [e for e in request.events if e.actor_id == f.user.id]
    assert any("mattermost" in event.detail.lower() for event in votes)

    make_due(f)
    assert await chat_worker.process_one(f.db, real_app)
    f.db.refresh(receipt)
    assert receipt.status == "delivered"
    final = f.edits[-1]
    assert final["message_id"] == "post-1"
    (closed,) = final["attachments"]
    assert "actions" not in closed
    assert closed["color"] == color
    assert status in closed["text"].lower()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("change", "code"),
    [
        ({"context": {"signature": "0" * 64}}, 401),
        ({"context": {"action": "decline"}}, 401),
        ({"context": {"receipt": str(uuid4())}}, 401),
        ({"context": {"signature": None}}, 401),
        ({"context": {"signature": "é"}}, 401),
        ({"user_id": "someone-else"}, 400),
        ({"user_id": None}, 400),
        ({"post_id": "another-post"}, 400),
    ],
)
async def test_forged_or_foreign_press_changes_nothing(
    mattermost: SimpleNamespace,
    real_app: FastAPI,
    change: dict[str, Any],
    code: int,
) -> None:
    """A press must be signed by Preloop and come from the copy's recipient."""
    f = mattermost
    request = make_request(f)
    await deliver(f, real_app, request)
    response = await press(f, real_app, buttons(f)["Approve"], **change)
    assert response.status_code == code
    assert decisions(f) == []
    f.db.refresh(request)
    assert request.status == "pending"


@pytest.mark.asyncio
async def test_connection_without_secret_still_refuses_slash_commands(
    mattermost: SimpleNamespace, real_app: FastAPI
) -> None:
    """Accepting signed presses must not open the form route."""
    f = mattermost
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=real_app), base_url=PUBLIC_URL
    ) as client:
        response = await client.post(
            f"/api/v1/chat/ingress/{f.connection.id}",
            data={"token": "", "user_id": "external-test", "text": "List agents"},
        )
    assert response.status_code == 401


@pytest.mark.asyncio
@pytest.mark.parametrize("reason", ["decided", "expired", "unlinked", "voted"])
async def test_press_after_the_request_closed_is_explained(
    mattermost: SimpleNamespace, real_app: FastAPI, reason: str
) -> None:
    """The member gets a private explanation and no vote is queued."""
    f = mattermost
    request = make_request(f)
    await deliver(f, real_app, request)
    if reason == "decided":
        request.status = "declined"
    elif reason == "expired":
        request.expires_at = datetime.utcnow() - timedelta(minutes=1)
    elif reason == "voted":
        request.responses = [{"user_id": str(f.user.id), "decision": "approved"}]
    else:
        f.db.delete(f.identity)
    f.db.commit()
    identity = "external-test"
    response = await press(f, real_app, buttons(f)["Approve"], user_id=identity)
    assert response.status_code == 200
    assert response.json() == {"ephemeral_text": mattermost_approvals.CLOSED}
    assert decisions(f) == []


@pytest.mark.asyncio
async def test_member_without_permission_cannot_decide(
    mattermost: SimpleNamespace, real_app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A role change after delivery takes the buttons' authority away."""
    f = mattermost
    await deliver(f, real_app, make_request(f))
    monkeypatch.setattr(
        mattermost_approvals,
        "has_permission",
        lambda user, permission, db: permission != "decide_approvals",
    )
    response = await press(f, real_app, buttons(f)["Approve"])
    assert response.json() == {"ephemeral_text": mattermost_approvals.CLOSED}
    assert decisions(f) == []


@pytest.mark.asyncio
async def test_repeated_press_is_one_decision(
    mattermost: SimpleNamespace, real_app: FastAPI
) -> None:
    """A retried callback carries the same trigger and is stored once."""
    f = mattermost
    await deliver(f, real_app, make_request(f))
    for _ in range(2):
        assert (
            await press(f, real_app, buttons(f)["Approve"], trigger_id="one")
        ).status_code == 200
    assert len(decisions(f)) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "error",
    [HTTPException(403, "Confirm with your passkey"), RuntimeError("No database")],
)
async def test_failed_decision_returns_the_buttons(
    mattermost: SimpleNamespace,
    real_app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
    error: Exception,
) -> None:
    """The console route has the last word, and the member learns of a refusal."""
    f = mattermost
    request = make_request(f)
    await deliver(f, real_app, request)
    await press(f, real_app, buttons(f)["Approve"])

    async def refuse(self: Any, *args: Any, **kwargs: Any) -> None:
        raise error

    monkeypatch.setattr(mattermost_approvals.ChatBroker, "request", refuse)
    make_due(f)
    if isinstance(error, HTTPException):
        assert await chat_worker.process_one(f.db, real_app)
    else:
        with pytest.raises(RuntimeError):
            await chat_worker.process_one(f.db, real_app)
    f.db.refresh(request)
    assert request.status == "pending"
    (attachment,) = f.edits[-1]["attachments"]
    assert [action["name"] for action in attachment["actions"]] == ["Approve", "Deny"]
    assert attachment["text"] == mattermost_approvals.FAILED


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("tool_args", "label", "names"),
    [
        ({"text": "keep-private"}, "Not shown here", "text"),
        ({"command": "x" * 300 + "keep-private"}, "Shortened", "command"),
        ({"details": "🌐" * 151}, "Shortened", "details"),
        (
            {**{f"arg{i}": i for i in range(8)}, "arg8": "keep-private", "arg9": 99},
            "Not shown here",
            "arg8, arg9",
        ),
    ],
)
async def test_summary_can_be_approved(
    mattermost: SimpleNamespace,
    real_app: FastAPI,
    tool_args: dict[str, Any],
    label: str,
    names: str,
) -> None:
    """A summary names missing details and still accepts a signed approval."""
    f = mattermost
    f.account.meta_data = {"approval_chat_content": {"direct_messages": False}}
    f.db.commit()
    request = make_request(f, tool_args)
    await deliver(f, real_app, request)
    post = f.posts[-1]
    assert "keep-private" not in json.dumps(post, default=str)
    assert f"({PUBLIC_URL}/console/approval/{request.id})" in post["text"]
    assert list(buttons(f)) == ["Approve", "Deny"]
    (attachment,) = post["attachments"]
    assert attachment["text"] == (
        "This is a summary. Open the request in Preloop to see everything."
    )
    fields = {field["title"]: field["value"] for field in attachment["fields"]}
    assert set(fields[label].split(", ")) == set(names.split(", "))
    if label == "Shortened":
        assert fields[names].endswith("…\n```" if names == "command" else "…")
    else:
        assert fields.keys().isdisjoint(names.split(", "))

    response = await press(f, real_app, buttons(f)["Approve"])
    assert response.status_code == 200
    make_due(f)
    assert await chat_worker.process_one(f.db, real_app)
    f.db.refresh(request)
    assert request.status == "approved"
    assert request.answered_via == "mattermost"


@pytest.mark.asyncio
async def test_first_of_two_votes_keeps_the_request_open(
    mattermost: SimpleNamespace, real_app: FastAPI
) -> None:
    """The voter's copy closes and says who is still needed."""
    f = mattermost
    request = make_request(f, approvals_required=2)
    await deliver(f, real_app, request)
    await press(f, real_app, buttons(f)["Approve"])
    for _ in range(2):
        make_due(f)
        assert await chat_worker.process_one(f.db, real_app)
    f.db.refresh(request)
    assert request.status == "pending"
    (attachment,) = f.edits[-1]["attachments"]
    assert "actions" not in attachment
    assert "Waiting for other approvers" in attachment["text"]


def test_nested_and_redacted_arguments_are_named() -> None:
    """The card identifies partial values without revealing their contents."""
    request = models.ApprovalRequest(
        id=uuid4(),
        account_id=uuid4(),
        tool_name="sample_tool",
        tool_args={"options": {"body": "keep-private"}, "password": "keep-private"},
    )
    _, attachment, summary = mattermost_approvals.approval_card(request)
    assert summary
    assert "keep-private" not in json.dumps(attachment)
    fields = {field["title"]: field["value"] for field in attachment["fields"]}
    assert fields["Not shown here"] == "options, password"


def test_other_members_names_are_literal_text() -> None:
    """Another approver's display name cannot format, link or mention."""
    request = models.ApprovalRequest(
        id=uuid4(), account_id=uuid4(), tool_name="sample_tool", tool_args={}
    )
    _, attachment, _ = mattermost_approvals.approval_card(
        request, recipients="Also asked: @all [Sam](https://x.example) **B**"
    )
    text = json.dumps(attachment, ensure_ascii=False)
    assert "Also asked" in text
    for active in ("@all", "[Sam](", " **B**"):
        assert active not in text


@pytest.mark.parametrize(
    ("url", "supported"),
    [
        ("https://app.example.com", True),
        ("https://10.0.0.8", True),
        ("http://app.example.com", False),
        ("https://localhost:8000", False),
        ("https://127.0.0.1", False),
        ("https://[::1]", False),
    ],
)
def test_buttons_need_a_reachable_callback(
    monkeypatch: pytest.MonkeyPatch, url: str, supported: bool
) -> None:
    """A button that can only fail is worse than a link."""
    monkeypatch.setattr(settings, "preloop_url", url)
    assert mattermost_approvals.callbacks_supported() is supported


@pytest.mark.asyncio
@pytest.mark.parametrize("already_sent", [False, True])
async def test_required_reason_uses_console(
    mattermost: SimpleNamespace, real_app: FastAPI, already_sent: bool
) -> None:
    """Deny requires a reason even when policy changed after delivery."""
    f = mattermost
    request = make_request(f)
    if already_sent:
        await deliver(f, real_app, request)
    crud_approval_workflow.update(
        f.db, db_obj=request.approval_workflow, obj_in={"require_reason": True}
    )
    if already_sent:
        response = await press(f, real_app, buttons(f)["Deny"])
        assert "reason" in response.json()["ephemeral_text"]
    else:
        await deliver(f, real_app, request)
        (attachment,) = f.posts[-1]["attachments"]
        assert not attachment.get("actions")
        assert "reason" in attachment["text"]
    assert f"/console/approval/{request.id}" in f.posts[-1]["text"]
    f.db.refresh(request)
    assert request.status == "pending" and not request.responses


@pytest.mark.asyncio
async def test_loopback_instance_keeps_links(
    mattermost: SimpleNamespace, real_app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A local install sends the text prompt without buttons."""
    monkeypatch.setattr(settings, "preloop_url", "http://localhost:8000")
    f = mattermost
    request = make_request(f)
    await deliver(f, real_app, request)
    assert not f.posts[-1].get("attachments")
    assert str(request.id) in f.posts[-1]["text"]


@pytest.mark.asyncio
async def test_provider_payloads(monkeypatch: pytest.MonkeyPatch) -> None:
    """Attachments travel as post props, and an edit always replaces them."""
    config = chat_providers.ChatProviderConfig(
        "mattermost",
        "team",
        "",
        "fixture-token",
        base_url="https://mattermost.example.com",
        bot_user_id="bot-test",
    )
    sent: list[dict[str, Any]] = []

    async def patch(*args: Any, **kwargs: Any) -> dict[str, Any]:
        sent.append(kwargs["payload"])
        return {}

    monkeypatch.setattr("preloop.services.chat_setup.provider_request", patch)
    await chat_providers.edit_private_reply(config, {}, "post-1", "closed")
    await chat_providers.edit_private_reply(
        config, {}, "post-1", "closed", attachments=[{"text": "Approved"}]
    )
    assert [body["props"]["attachments"] for body in sent] == [
        [],
        [{"text": "Approved"}],
    ]


@pytest.mark.asyncio
async def test_literal_body_survives_vote_without_entering_receipt(
    mattermost: SimpleNamespace, real_app: FastAPI
) -> None:
    """The stored receipt is sufficient to recreate a permitted private card."""
    f = mattermost
    f.account.meta_data = {"approval_chat_content": {"direct_messages": True}}
    f.db.commit()
    request = make_request(f, {"body": "sample body<br>second line"})
    receipt = await deliver(f, real_app, request)
    assert "sample body" not in str(receipt.payload) + receipt.reply
    assert "sample body" in str(f.posts[-1]["attachments"])
    assert "sample body" not in f.posts[-1]["text"]
    response = await press(f, real_app, buttons(f)["Approve"])
    assert "sample body" in str(response.json()["update"])
    for _ in range(2):
        make_due(f)
        assert await chat_worker.process_one(f.db, real_app)
    assert "sample body" in str(f.edits[-1]["attachments"])


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["none", "revoke", "unlink", "permission", "refuse"])
async def test_button_wakes_only_its_session(
    mattermost: SimpleNamespace,
    real_app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
    change: str,
) -> None:
    """A replayed press has one effect and a failed resume never starts a replacement."""
    from preloop.services import continuation
    from tests.continuation_helpers import Sent, agent, session
    from tests.permission_helpers import grant_permission

    f = mattermost
    grant_permission(f.db, f.user, "control_managed_agent")
    owner = agent(f.db, f.user)
    asker = session(f.db, owner)
    owner.runtime_session_id = asker.id
    f.db.commit()
    sent = Sent("resume") if change == "refuse" else Sent()
    monkeypatch.setattr(continuation, "control_delivery", sent.delivery)
    monkeypatch.setattr(
        "preloop.models.db.session.get_session_factory", lambda: sessionmaker(f.engine)
    )
    request = make_request(
        f,
        managed_agent_id=owner.id,
        runtime_session_id=asker.id,
        rule_context={"mcp_execution": "poll"},
    )
    await deliver(f, real_app, request)
    for _ in range(2):
        await press(f, real_app, buttons(f)["Approve"], trigger_id="one")
    assert len(decisions(f)) == 1
    if change == "revoke":
        owner.lifecycle_state = "decommissioned"
    elif change == "unlink":
        f.db.delete(f.identity)
    elif change == "permission":
        monkeypatch.setattr(
            "preloop.utils.permissions.user_holds_permission",
            lambda db, user, name: name != "control_managed_agent",
        )
    f.db.commit()
    make_due(f)
    await chat_worker.process_one(f.db, real_app)
    f.db.refresh(request)
    assert sent.kinds == (["resume"] if change == "none" else [])
    if change == "unlink":
        assert request.status == "pending"
        return
    assert request.status == "approved"
    receipt = continuation.stored_receipt(request)
    assert receipt and receipt["action"] == ("resume" if change == "none" else "hold")
    make_due(f)
    await chat_worker.process_one(f.db, real_app)
    assert continuation.chat_result(request).rstrip(".") in str(f.edits[-1])
