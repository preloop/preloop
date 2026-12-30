"""Slack and Mattermost show a corrected request and approve no other version."""

from __future__ import annotations

import hashlib
import hmac
import json
from datetime import datetime, timedelta
from time import time
from types import SimpleNamespace
from typing import Any
from urllib.parse import urlencode
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI
from preloop.models import models
from preloop.models.crud import crud_chat
from preloop.services import mattermost_approvals
from preloop.services.chat_worker import enqueue_approval_notifications, process_one
from preloop.services.slack_approvals import _read_ref
from sqlalchemy.orm import sessionmaker
from tests.services import test_mattermost_approvals as mm

fixture_db = mm.fixture_db
real_app = mm.real_app
mattermost = mm.mattermost


def correct(f: SimpleNamespace, request: models.ApprovalRequest, count: int) -> None:
    """Store a correction the way an approver's edit does."""
    before = request.tool_args["count"]
    request.argument_edits = [
        *(request.argument_edits or []),
        {
            "at": "2026-12-29T10:00:00+00:00",
            "by": str(uuid4()),
            "by_name": "John Roe",
            "changes": [{"name": "count", "before": before, "after": count}],
        },
    ]
    request.tool_args = {**request.tool_args, "count": count}
    f.db.commit()


@pytest.mark.asyncio
@pytest.mark.parametrize("summary", [False, True])
async def test_mattermost_press_covers_the_version_of_its_card(
    mattermost: SimpleNamespace, real_app: FastAPI, summary: bool
) -> None:
    """A press on the older card decides nothing and says why."""
    f = mattermost
    request = mm.make_request(f, {"count": 2, "text": "private"} if summary else None)
    await mm.deliver(f, real_app, request)
    await mm.press(f, real_app, mm.buttons(f)["Approve"])
    correct(f, request, 1)
    mm.make_due(f)
    assert await process_one(f.db, real_app)
    f.db.refresh(request)
    assert request.status == "pending" and not request.responses
    (attachment,) = f.edits[-1]["attachments"]
    assert mattermost_approvals.CHANGED in attachment["text"]
    if summary:
        assert "This is a summary." in attachment["text"]
    assert [a["name"] for a in attachment["actions"]] == ["Approve", "Deny"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "button, corrected_after, status",
    [("Approve", False, "approved"), ("Deny", True, "declined")],
)
async def test_mattermost_card_of_a_corrected_request(
    mattermost: SimpleNamespace,
    real_app: FastAPI,
    button: str,
    corrected_after: bool,
    status: str,
) -> None:
    """The card shows both values. A denial counts whatever the person saw."""
    f = mattermost
    request = mm.make_request(f)
    correct(f, request, 1)
    await mm.deliver(f, real_app, request)
    card = json.dumps(f.posts[-1]["attachments"], ensure_ascii=False)
    assert "Changed by an approver" in card and "count (was 2)" in card
    await mm.press(f, real_app, mm.buttons(f)[button])
    if corrected_after:
        correct(f, request, 5)
    mm.make_due(f)
    assert await process_one(f.db, real_app)
    f.db.refresh(request)
    assert request.status == status


@pytest.mark.asyncio
@pytest.mark.parametrize("corrected_after", [False, True])
async def test_slack_press_covers_the_version_of_its_message(
    fixture_db: SimpleNamespace,
    real_app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
    corrected_after: bool,
) -> None:
    """The signed button names the version, and an older one is refused."""
    f = fixture_db
    calls: list[tuple[str, dict[str, Any]]] = []

    async def slack(config: Any, method: str, **payload: Any) -> dict[str, Any]:
        calls.append((method, payload))
        return {"ok": True, "channel": "CEXAMPLE", "ts": "1720000000.123456"}

    monkeypatch.setattr("preloop.services.slack_approvals.slack_post", slack)
    monkeypatch.setattr(
        "preloop.services.chat_worker.get_session_factory",
        lambda: sessionmaker(bind=f.engine),
    )
    request = mm.make_request(f)
    correct(f, request, 1)
    destination = {
        "connection_id": str(f.connection.id),
        "channel_id": "CEXAMPLE",
        "dms": False,
    }
    assert enqueue_approval_notifications(
        f.account.id, request.id, [f.user.id], destination=destination
    )
    await process_one(f.db, real_app)
    _, message = calls.pop()
    assert "Changed by an approver" in str(message["blocks"])
    button = next(
        b for b in message["blocks"][-1]["elements"] if b["action_id"] == "approve"
    )
    assert button["value"].endswith(".1")

    raw = urlencode(
        {
            "payload": json.dumps(
                {
                    "team": {"id": f.connection.workspace_id},
                    "type": "block_actions",
                    "api_app_id": "AEXAMPLE",
                    "user": {"id": "external-test"},
                    "trigger_id": "sample.trigger",
                    "actions": [button],
                    "channel": {"id": "CEXAMPLE"},
                    "container": {
                        "type": "message",
                        "channel_id": "CEXAMPLE",
                        "message_ts": "1720000000.123456",
                    },
                }
            )
        }
    ).encode()
    stamp = str(int(time()))
    digest = hmac.new(b"fixture-secret", f"v0:{stamp}:".encode() + raw, hashlib.sha256)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=real_app), base_url="https://example.com"
    ) as client:
        answer = await client.post(
            f"/api/v1/chat/ingress/{f.connection.id}",
            content=raw,
            headers={
                "Content-Type": "application/x-www-form-urlencoded",
                "X-Slack-Request-Timestamp": stamp,
                "X-Slack-Signature": "v0=" + digest.hexdigest(),
            },
        )
    assert answer.status_code == 200, answer.text
    if corrected_after:
        correct(f, request, 5)
    calls.clear()
    for work in crud_chat.work.get_multi(f.db, account_id=str(f.account.id)):
        if work.payload.get("slack_decision"):
            work.next_attempt_at = datetime.utcnow() - timedelta(seconds=1)
    f.db.commit()
    await process_one(f.db, real_app)
    f.db.refresh(request)
    if corrected_after:
        assert request.status == "pending" and not request.responses
        told = [p["text"] for m, p in calls if m == "chat.postEphemeral"]
        assert len(told) == 1 and "changed the arguments" in told[0]
    else:
        assert request.status == "approved"


def test_a_slack_reference_is_a_delivery_and_a_version() -> None:
    """Messages from before this feature carry no version."""
    receipt = uuid4()
    assert _read_ref(str(receipt)) == (receipt, 0)
    assert _read_ref(f"{receipt}.12") == (receipt, 12)
    for bad in (
        f"{receipt}.",
        f"{receipt}.-1",
        f"{receipt}.²",
        "x.1",
        f"{receipt}.1.1",
    ):
        with pytest.raises(ValueError):
            _read_ref(bad)
