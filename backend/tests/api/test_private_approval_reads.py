"""Private approval reads and account-wide decision oversight."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import cast
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from preloop.models import crud, models
from preloop.models.crud import owner_consent
from preloop.services import evidence_job, retention_export
from preloop.services.evidence_selection import (
    EventSelection,
    EvidenceSelection,
    event_page,
)
from tests.endpoints.test_work_cases import _member

QUEUE = "/api/v1/approval-requests"
MARKER = "sample-workspace"


def _consent(
    db: Session, owner: models.User, requester: models.User
) -> models.ApprovalRequest:
    """Bind the owner separately from the member who may poll status."""
    _, row, _ = owner_consent.get_or_create(
        db,
        account_id=owner.account_id,
        owner_user_id=owner.id,
        action="agent_session_start",
        subject_id=uuid4().hex,
        request_key=uuid4().hex,
        details={"workspace_label": MARKER, "requester_user_id": str(requester.id)},
        describe=lambda: (MARKER, {"runner_flow": {"workspace": MARKER}}),
    )
    return row


@pytest.mark.parametrize("renamed", [False, True])
def test_private_payload_reads(
    client: TestClient, db_session: Session, test_user: models.User, renamed: bool
) -> None:
    """A general viewer can poll their request but cannot open the owner's data."""
    owner = _member(db_session, test_user.account_id)
    row = _consent(db_session, owner, test_user)
    if renamed:
        crud.crud_approval_request.update(
            db_session, db_obj=row, obj_in={"tool_name": "other_label"}
        )
    path = f"{QUEUE}/{row.id}"
    status = client.get(path + "/consent-status")
    assert status.status_code == 200 and set(status.json()) == {"status", "expires_at"}
    for suffix in ("", "/history", "/original-args", "/readiness"):
        assert client.get(path + suffix).status_code == 404
    assert not crud.crud_approval_event.has_event(
        db_session, approval_request_id=row.id, event_type="viewed"
    )
    for suffix in ("", "/record"):
        assert client.get(f"/api/v1/cases/approval/{row.id}{suffix}").status_code == 404


def test_private_queue_scope(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Count after binding checks and retain ordinary nonrecipient oversight."""
    other = _member(db_session, test_user.account_id)
    private = _consent(db_session, other, test_user)
    mine = _consent(db_session, test_user, other)
    workflow = crud.crud_approval_workflow.create(
        db_session,
        account_id=str(test_user.account_id),
        obj_in={
            "name": "Example",
            "approval_type": "standard",
            "approver_user_ids": [other.id],
        },
    )
    for name in ("ordinary", "owner_consent"):
        crud.crud_approval_request.create(
            db_session,
            obj_in={
                "account_id": test_user.account_id,
                "approval_workflow_id": workflow.id,
                "tool_name": name,
                "tool_args": {},
                "status": "pending",
                "expires_at": datetime.now(UTC).replace(tzinfo=None)
                + timedelta(hours=1),
            },
        )
    first = client.get(QUEUE, params={"limit": 1})
    second = client.get(QUEUE, params={"skip": 1, "limit": 1})
    assert first.headers["X-Total-Count"] == second.headers["X-Total-Count"] == "2"
    assert first.json()[0]["tool_name"] == "ordinary"
    assert second.json()[0]["id"] == str(mine.id)
    assert MARKER in client.get(f"{QUEUE}/{mine.id}").text
    assert client.get(f"{QUEUE}/{mine.id}/history").is_success
    assert client.get(f"{QUEUE}/{mine.id}/readiness").is_success
    for params in ({"q": MARKER}, {"tool_name": "owner_consent"}, {"inbox": True}):
        rows = client.get(QUEUE, params=params)
        assert [r["id"] for r in rows.json()] == [str(mine.id)]
    assert str(private.id) not in client.get(QUEUE + "?awaiting_me=true").text
    stats = client.get(QUEUE + "/stats").json()
    assert stats["total"] == stats["pending"] == 2

    test_user.__dict__["_auth_api_key"] = SimpleNamespace(
        context_data={"managed_agent_id": str(uuid4())}
    )
    try:
        assert client.get(f"{QUEUE}/{mine.id}").status_code == 404
        assert client.get(f"{QUEUE}/{mine.id}/history").status_code == 404
        assert client.get(QUEUE, params={"q": MARKER}).json() == []
        assert client.get(QUEUE + "/stats").json()["tools"] == ["ordinary"]
    finally:
        test_user.__dict__.pop("_auth_api_key", None)


def test_private_history_facets(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Renaming consent must not reveal it through history, tool facets or totals."""
    other = _member(db_session, test_user.account_id)
    now = datetime.now(UTC).replace(tzinfo=None)
    for owner, requester, tool in (
        (other, test_user, "hidden_tool"),
        (test_user, other, "visible_tool"),
    ):
        row = _consent(db_session, owner, requester)
        crud.crud_approval_request.update(
            db_session,
            db_obj=row,
            obj_in={"status": "approved", "resolved_at": now, "tool_name": tool},
        )
    inbox = "/api/v1/console/inbox"
    params = {"state": "decided", "status": "approved"}
    counts = client.get(inbox + "/count", params=params).json()
    assert counts["tools"] == ["visible_tool"]
    assert counts["decided"] == 1
    hidden = {**params, "tool": "hidden_tool"}
    assert client.get(inbox, params=hidden).json()["items"] == []
    assert client.get(inbox + "/count", params=hidden).json()["decided"] == 0


def test_private_decision_oversight(
    db_session: Session, test_user: models.User
) -> None:
    """Keep the audit decision, withholding the owner's display snapshot."""
    other = _member(db_session, test_user.account_id)
    row = _consent(db_session, other, test_user)
    now = datetime.now(UTC)
    crud.crud_approval_request.update(
        db_session,
        db_obj=row,
        obj_in={
            "status": "approved",
            "resolved_at": now.replace(tzinfo=None),
            "tool_name": "other_label",
        },
    )
    account = crud.crud_account.get(db_session, id=test_user.account_id)
    assert account is not None
    for user in (other, test_user):
        page = event_page(db_session, account, user, None, reference=str(row.id))
        approval = page["items"][0]["approval"]
        assert approval["id"] == str(row.id) and approval["status"] == "approved"
        assert (MARKER in str(page)) == (user == other)
    selection = EvidenceSelection(
        events=EventSelection(
            start=now - timedelta(hours=1),
            end=now + timedelta(hours=1),
            approval_id=row.id,
        ),
    )
    exported = evidence_job.snapshot(db_session, account, test_user, selection)
    assert str(row.id).encode() in exported.bodies["decisions.jsonl"]
    assert MARKER.encode() not in exported.bodies["decisions.jsonl"]
    records = retention_export._approval_rows(
        db_session,
        account_id=account.id,
        start=now - timedelta(hours=1),
        end=now + timedelta(hours=1),
    )
    assert records[0]["status"] == "approved" and MARKER not in str(records)


@pytest.mark.asyncio
async def test_consent_update_is_private(
    db_session: Session, test_user: models.User
) -> None:
    """Only the bound recipient gets the live update. Integrations get a receipt."""
    import json
    from unittest.mock import AsyncMock, patch

    from preloop.models.db.session import SyncApprovalSession
    from preloop.services.approval_service import ApprovalService
    from preloop.services.websocket_manager import WebSocketManager
    from preloop.api.endpoints import websockets

    peer = _member(db_session, test_user.account_id)
    row = _consent(db_session, test_user, peer)
    crud.crud_approval_request.update(
        db_session,
        db_obj=row,
        obj_in={
            "tool_name": "other_label",
            "status": "approved",
            "approver_comment": MARKER,
        },
    )
    publisher = AsyncMock()
    with (
        patch(
            "preloop.services.approval_service.get_task_publisher",
            return_value=publisher,
        ),
        patch(
            "preloop.services.event_webhooks.emitters.outbox.enqueue_event_async",
            return_value=SimpleNamespace(delivery_ids=[]),
        ) as enqueue,
    ):
        service = ApprovalService(
            cast(AsyncSession, SyncApprovalSession(db_session)), ""
        )
        await service._broadcast_approval_update(row, "approved")
    event = json.loads(publisher.nc.publish.await_args.args[1])
    assert enqueue.await_args is not None
    receipt = enqueue.await_args.kwargs["data"]
    assert receipt["decision"] == "approved"
    assert MARKER not in str(receipt)
    assert MARKER not in str(event)
    assert row.tool_args["workspace_label"] == MARKER

    sockets = WebSocketManager()
    owner_socket, peer_socket = AsyncMock(), AsyncMock()
    account_id = str(row.account_id)
    with (
        patch.object(websockets, "manager", sockets),
        patch.object(websockets, "run_db_async", return_value=True),
    ):
        peer_key = await sockets.connect_with_account(peer_socket, account_id)
        key = await sockets.connect_with_account(owner_socket, account_id)
        await websockets._set_topic_visibility(peer_key, peer)
        await websockets._set_topic_visibility(key, test_user)
        await sockets.broadcast_json(event, account_id)
        owner_socket.send_text.assert_awaited_once()
        peer_socket.send_text.assert_not_awaited()

        # Authenticating with a managed key must drop the previous human scope.
        test_user.__dict__["_auth_api_key"] = SimpleNamespace(
            id=uuid4(), context_data={"flow_execution_id": str(uuid4())}
        )
        try:
            await websockets._set_topic_visibility(key, test_user)
            await sockets.broadcast_json(event, account_id)
            owner_socket.send_text.assert_awaited_once()
        finally:
            test_user.__dict__.pop("_auth_api_key", None)
        sockets.disconnect(peer_key)
        assert not sockets.approval_recipients


@pytest.mark.asyncio
async def test_consent_cannot_be_replayed(
    db_session: Session, test_user: models.User
) -> None:
    """Owner consent is outside the tool replay reader, even for the same account."""
    from preloop.models.crud.approval_request import get_replay_request_async
    from preloop.models.db.session import SyncApprovalSession

    row = _consent(db_session, test_user, _member(db_session, test_user.account_id))
    assert (
        await get_replay_request_async(
            cast(AsyncSession, SyncApprovalSession(db_session)),
            request_id=row.id,
            account_id=str(row.account_id),
        )
        is None
    )
