"""Dismissing closes an Inbox item and never starts or resumes work."""

from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session


from preloop.api.endpoints import approval_requests
from preloop.models import models
from preloop.models.crud import (
    crud_approval_event,
    crud_attention_dismissal,
    session_supervision,
)
from preloop.models.db.session import SyncApprovalSession
from preloop.services import inbox_dismissal
from preloop.services.approval_service import ApprovalService
from preloop.services.external_approval import agent_visible_comment
from preloop.utils.approval_closure import DISMISSED_MESSAGE, closed_by, closed_reason
from tests.api.console_inbox_support import person, request, workflow
from tests.api.test_console_inbox_workers import add, key, parent

__all__ = ["add", "parent"]

INBOX = "/api/v1/console/inbox"
DISMISS = INBOX + "/dismiss"
#: What a dismissal must never create: work, or a message to a session.
WORK = (
    models.AgentControlCommand,
    models.FlowExecution,
    models.RuntimeSession,
    models.SessionSpawn,
)


@pytest.fixture(autouse=True)
def decisions(
    db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> dict[str, AsyncMock]:
    """Close requests on the fixture database and watch what is sent."""

    @asynccontextmanager
    async def shared() -> AsyncIterator[SyncApprovalSession]:
        yield SyncApprovalSession(db_session)

    for module in (inbox_dismissal, approval_requests):
        monkeypatch.setattr(module, "get_async_db_session", shared)
    sent = {
        name: AsyncMock()
        for name in (
            "_broadcast_approval_update",
            "_release_parked_executions",
            "_deliver_item_answer",
            "_enqueue_lifecycle",
            "_end_unleased_execution",
        )
    }
    for name, mock in sent.items():
        monkeypatch.setattr(ApprovalService, name, mock)
    return sent


def rows(client: TestClient, **params: Any) -> dict[str, dict[str, Any]]:
    """One Inbox read by item id."""
    response = client.get(INBOX, params=params)
    assert response.status_code == 200, response.text
    return {row["id"]: row for row in response.json()["items"]}


def dismiss(client: TestClient, *items: dict[str, Any]) -> list[dict[str, Any]]:
    """Dismiss rows as the Inbox showed them."""
    response = client.post(
        DISMISS,
        json={"items": [{"id": i["id"], "revision": i["revision"]} for i in items]},
    )
    assert response.status_code == 200, response.text
    return response.json()["results"]


def work(db: Session) -> list[int]:
    """How much work exists, to prove that none was added."""
    return [db.scalar(select(func.count()).select_from(table)) or 0 for table in WORK]


@pytest.mark.parametrize("of_a_run", [False, True])
@pytest.mark.parametrize("question", [False, True])
def test_a_request_closes_without_a_decision(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    decisions: dict[str, AsyncMock],
    question: bool,
    of_a_run: bool,
) -> None:
    """It ends as cancelled with who and why, and nobody is quoted."""
    asked = (
        {"tool_name": "ask_user", "tool_args": {"question": "Which branch?"}}
        if question
        else {}
    )
    row = request(db_session, test_user, workflow(db_session, test_user), **asked)
    if not of_a_run:
        # Closed in the shared transaction of the selection.
        row.execution_id = None
        db_session.flush()
    shown = rows(client)[f"approval:{row.id}"]
    assert shown["can_dismiss"] is True and shown["settled"] is None
    before = work(db_session)
    count = client.get(INBOX + "/count").json()["waiting"]

    [result] = dismiss(client, shown)
    assert result == {
        "id": shown["id"],
        "result": "dismissed",
        "by": None,
        "can_restore": False,
    }
    db_session.refresh(row)
    assert row.status == "cancelled" and closed_reason(row) == "dismissed"
    assert closed_by(row) == str(test_user.id)
    assert row.approver_comment is None and not row.responses
    # What the waiting caller reads.
    assert agent_visible_comment(row) == DISMISSED_MESSAGE
    assert work(db_session) == before
    decisions["_deliver_item_answer"].assert_not_awaited()
    [live] = decisions["_broadcast_approval_update"].await_args_list
    assert live.args[1] == "cancelled"

    assert shown["id"] not in rows(client)
    assert client.get(INBOX + "/count").json()["waiting"] == count - 1
    decided = rows(client, state="decided")[shown["id"]]["evidence"]
    assert (decided["status"], decided["reason"], decided["dismissed_by"]) == (
        "cancelled",
        "dismissed",
        "Test User",
    )
    [event] = [
        found
        for found in crud_approval_event.get_by_request(
            db_session, approval_request_id=row.id
        )
        if found.event_type == "dismissed"
    ]
    assert event.actor_id == test_user.id


@pytest.mark.parametrize("note_first", [False, True])
def test_note_review_needs_its_own_console_vote(
    client: TestClient, db_session: Session, test_user: models.User, note_first: bool
) -> None:
    """An ordinary dismissal cannot supply or inherit a note's authorization."""
    route = workflow(db_session, test_user, users=[test_user.id])
    # Bulk dismiss locks in id order. Exercise both orders on the same route.
    first, last = sorted((uuid4(), uuid4()))
    plain = request(db_session, test_user, route, id=last if note_first else first)
    note = request(
        db_session,
        test_user,
        route,
        id=first if note_first else last,
        tool_name="update_connection_note",
        tool_args={"current_note": "", "note": "Check first", "reason": "Clarify"},
        rule_context={"connection_note_review": True},
    )
    plain.execution_id = note.execution_id = None
    db_session.flush()
    shown = rows(client)
    results = dismiss(
        client, shown[f"approval:{plain.id}"], shown[f"approval:{note.id}"]
    )
    assert [item["result"] for item in results] == ["dismissed", "forbidden"]
    db_session.refresh(note)
    assert note.status == "pending"


def test_a_selection_closes_together_and_one_by_one(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Each request gets its own outcome, whichever way it is closed."""
    route = workflow(db_session, test_user)
    rows_by_name = {
        name: request(db_session, test_user, route)
        for name in ("plain", "second", "run", "changed", "decided", "third")
    }
    for name, row in rows_by_name.items():
        if name != "run":
            row.execution_id = None
    db_session.flush()
    shown = rows(client)
    items = {name: shown[f"approval:{row.id}"] for name, row in rows_by_name.items()}
    items["changed"] = {**items["changed"], "revision": "pending:9:9"}
    rows_by_name["decided"].status = "approved"
    db_session.flush()
    before = work(db_session)
    results = dismiss(client, *items.values())
    assert [result["result"] for result in results] == [
        "dismissed",
        "dismissed",
        "dismissed",
        "changed",
        "already_decided",
        "dismissed",
    ]
    assert work(db_session) == before
    for name in ("plain", "second", "run", "third"):
        row = rows_by_name[name]
        db_session.refresh(row)
        assert (row.status, closed_by(row)) == ("cancelled", str(test_user.id))
        assert row.resolved_at is not None and row.approver_comment is None
        events = crud_approval_event.get_by_request(
            db_session, approval_request_id=row.id
        )
        assert [event.event_type for event in events] == ["dismissed"]
    db_session.refresh(rows_by_name["changed"])
    assert rows_by_name["changed"].status == "pending"
    audited = set(
        db_session.scalars(
            select(models.AuditLog.resource_id).where(
                models.AuditLog.account_id == test_user.account_id,
                models.AuditLog.action == "approval_cancelled",
            )
        )
    )
    assert {str(rows_by_name["plain"].id), str(rows_by_name["second"].id)} <= audited


def test_an_old_link_cannot_approve_what_was_dismissed(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """The page behind the link says who put it away, and takes no decision."""
    row = request(db_session, test_user, workflow(db_session, test_user))
    [result] = dismiss(client, rows(client)[f"approval:{row.id}"])
    assert result["result"] == "dismissed"
    link = f"/approval/{row.id}"
    token = {"token": row.approval_token}
    page = client.get(link + "/data", params=token).json()
    assert (page["status"], page["closed_reason"], page["dismissed_by"]) == (
        "cancelled",
        "dismissed",
        "Test User",
    )
    late = client.post(link + "/decide", params=token, json={"action": "approve"})
    assert late.status_code == 400
    assert late.json()["detail"] == "Approval request already dismissed by Test User"
    assert client.post(
        f"/api/v1/approval-requests/{row.id}/approve", json={}
    ).status_code in (400, 409)
    db_session.refresh(row)
    assert row.status == "cancelled" and not row.responses


def test_the_second_person_learns_what_happened(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Of a decision and a dismissal, the first one stands."""
    flow = workflow(db_session, test_user)
    first = request(db_session, test_user, flow)
    second = request(db_session, test_user, flow)
    shown = rows(client)
    pair = [shown[f"approval:{row.id}"] for row in (first, second)]
    [closed] = dismiss(client, pair[0])
    assert closed["result"] == "dismissed"

    other = person(db_session, test_user, "Jane Doe")
    second.status = "declined"
    second.resolved_at = datetime.now(UTC).replace(tzinfo=None)
    second.responses = [{"user_id": str(other.id), "decision": "declined"}]
    db_session.flush()
    results = dismiss(client, *pair)
    assert [r["result"] for r in results] == ["already_decided"] * 2
    assert [r["by"] for r in results] == ["Test User", "Jane Doe"]
    db_session.refresh(second)
    assert second.status == "declined"


def test_a_vote_since_the_page_was_read_is_not_thrown_away(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """A request with a new vote is a different one from what was shown."""
    row = request(db_session, test_user, workflow(db_session, test_user))
    shown = rows(client)[f"approval:{row.id}"]
    row.responses = [{"user_id": str(uuid4()), "decision": "approved"}]
    db_session.flush()
    assert dismiss(client, shown)[0]["result"] == "changed"
    db_session.refresh(row)
    assert row.status == "pending"


def test_only_a_decider_can_close_a_request(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """A rule that names somebody else keeps the request with them."""
    other = person(db_session, test_user, "Jane Doe")
    row = request(
        db_session, test_user, workflow(db_session, test_user, users=[str(other.id)])
    )
    item = {"id": f"approval:{row.id}", "revision": "pending:0:0"}
    missing = {"id": f"approval:{uuid4()}", "revision": "pending:0:0"}
    odd = {"id": "approval:not-an-id", "revision": ""}
    results = dismiss(client, item, missing, odd)
    assert [r["result"] for r in results] == ["forbidden", "not_found", "not_found"]
    db_session.refresh(row)
    assert row.status == "pending"


@pytest.mark.parametrize(
    "context", [{"managed_agent_id": "x"}, {"flow_execution_id": "x"}, {}]
)
def test_an_agent_credential_never_dismisses(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    context: dict[str, str],
) -> None:
    """Even a key that may decide cannot close what its own agent asked."""
    row = request(db_session, test_user, workflow(db_session, test_user))
    shown = rows(client)[f"approval:{row.id}"]
    credential = models.ApiKey(
        account_id=test_user.account_id,
        user_id=test_user.id,
        name="Example key",
        key_hash=uuid4().hex,
        key_prefix="example",
        scopes=["decide_approvals"],
        context_data=context or {"runtime_session_id": "x"},
        created_at=datetime.now(UTC).replace(tzinfo=None),
    )
    vars(test_user)["_auth_api_key"] = credential
    try:
        response = client.post(
            DISMISS,
            json={"items": [{"id": shown["id"], "revision": shown["revision"]}]},
        )
    finally:
        vars(test_user).pop("_auth_api_key")
    assert response.status_code == 403
    db_session.refresh(row)
    assert row.status == "pending"


def test_worker_rows_hide_and_come_back(
    client: TestClient, db_session: Session, add: Callable[..., Any]
) -> None:
    """A worker is not answered or restarted, and Restore undoes it."""
    asked, _ = add("needs_owner")
    failed, _ = add("failed")
    shown = rows(client)
    before = work(db_session)
    results = dismiss(client, shown[key(asked)], shown[key(failed)])
    assert [r["result"] for r in results] == ["dismissed"] * 2
    assert all(r["can_restore"] for r in results)
    assert work(db_session) == before
    assert not {key(asked), key(failed)} & rows(client).keys()

    again = dismiss(client, shown[key(asked)])[0]
    assert (again["result"], again["by"]) == ("already_decided", "Test User")
    restored = client.delete(f"/api/v1/attention/dismissals/{key(asked)}")
    assert restored.status_code == 204
    assert key(asked) in rows(client)


def test_a_new_declaration_is_not_dismissed_unseen(
    client: TestClient, db_session: Session, add: Callable[..., Any]
) -> None:
    """A worker that spoke again since the page was read stays."""
    spawn, _ = add("needs_owner")
    shown = rows(client)[key(spawn)]
    session_supervision.append_outcome(
        db_session,
        spawn.id,
        declared_by="session",
        state="needs_owner",
        question="And which tag?",
        pull_requests=[],
    )
    assert dismiss(client, shown)[0]["result"] == "changed"
    assert key(spawn) in rows(client)


def test_a_claim_has_one_winner(db_session: Session, test_user: models.User) -> None:
    """The same state can be dismissed once, a new state again."""

    def claim(fingerprint: str) -> set[str]:
        return crud_attention_dismissal.claim(
            db_session,
            account_id=test_user.account_id,
            fingerprints={"failure:example": fingerprint},
            dismissed_by_user_id=test_user.id,
        )

    assert claim("one") == {"failure:example"}
    assert claim("one") == set()
    assert claim("two") == {"failure:example"}


def test_the_generic_dismissal_refuses_a_request(client: TestClient) -> None:
    """It used to accept one and hide nothing."""
    response = client.put(
        f"/api/v1/attention/dismissals/approval:{uuid4()}",
        json={"fingerprint": "x", "reason": "expected"},
    )
    assert response.status_code == 422


def test_the_selection_is_bounded(client: TestClient) -> None:
    """Two hundred items, and at least one."""
    item = {"id": "worker:x", "revision": "x"}
    assert client.post(DISMISS, json={"items": [item] * 201}).status_code == 422
    assert client.post(DISMISS, json={"items": []}).status_code == 422
    assert client.post(DISMISS, json={"items": [item] * 200}).status_code == 200


def test_the_single_request_says_how_to_dismiss_it(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """A phone that opened a push needs no Inbox read to close the request."""
    row = request(db_session, test_user, workflow(db_session, test_user))
    path = f"/api/v1/approval-requests/{row.id}"
    before = client.get(path).json()
    assert before["can_dismiss"] is True and before["closed_reason"] is None
    dismiss(client, {"id": f"approval:{row.id}", "revision": before["revision"]})
    after = client.get(path).json()
    assert after["status"] == "cancelled" and after["can_dismiss"] is False
    assert after["closed_reason"] == "dismissed"
    assert after["dismissed_by"] == "Test User"
    # An old link or push cannot approve it any more.
    late = client.post(f"{path}/approve", json={})
    assert late.status_code == 400 and "cancelled" in late.json()["detail"]


def test_an_overdue_request_was_not_dismissed(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """The deadline was first, and it is recorded as such."""
    row = request(db_session, test_user, workflow(db_session, test_user))
    shown = rows(client)[f"approval:{row.id}"]
    row.expires_at = datetime.now(UTC).replace(tzinfo=None) - timedelta(seconds=1)
    db_session.flush()
    [result] = dismiss(client, shown)
    assert (result["result"], result["by"]) == ("already_decided", None)
    db_session.refresh(row)
    assert row.status == "expired"
