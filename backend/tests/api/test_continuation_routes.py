"""The decision routes say what a decision does next, and do it once.

Through the HTTP routes on a real database: approve, decline, a batch, a
dismissal and a worker's answer. What would be sent to an agent goes through
a recorded delivery, so no agent is contacted.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from typing import Any
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from preloop.api.endpoints import approval_requests
from preloop.api.endpoints import console_inbox as inbox_api
from preloop.api.endpoints import session_supervision as supervision_api
from preloop.api.endpoints.agent_permission import PermissionIdentity
from preloop.models import models
from preloop.models.crud import crud_attention_dismissal, session_supervision
from preloop.models.db.session import SyncApprovalSession
from preloop.services import continuation as c
from preloop.services import inbox_dismissal, session_grant
from preloop.services.approval_service import ApprovalService
from preloop.services.worker_inbox import item_id
from tests.continuation_helpers import Sent, agent, approval, session, spawn, utcnow

API = "/api/v1/approval-requests"
INBOX = "/api/v1/console/inbox"
Worker = tuple[models.SessionSpawn, models.SessionOutcome]


@pytest.fixture(autouse=True)
def one_database(
    app: FastAPI, db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> dict[str, AsyncMock]:
    """Decide and continue on the fixture database, and notify nobody.

    Build the app first so lazily imported routes bind the real session
    factory before this fixture replaces it for the continuation.
    """

    @asynccontextmanager
    async def shared() -> AsyncIterator[SyncApprovalSession]:
        yield SyncApprovalSession(db_session)

    for module in (inbox_dismissal, approval_requests):
        monkeypatch.setattr(module, "get_async_db_session", shared)

    class Same:
        """The continuation's own session is the fixture's, left open.

        A route passes the signed-in person on, who is loaded in the fixture
        session. A second session on the same connection would interleave
        its savepoints with that one's.
        """

        def __enter__(self) -> Session:
            return db_session

        def __exit__(self, *_: object) -> None:
            return None

    monkeypatch.setattr("preloop.models.db.session.get_session_factory", lambda: Same)
    told = {
        name: AsyncMock()
        for name in (
            "_broadcast_approval_update",
            "_release_parked_executions",
            "_deliver_item_answer",
            "_enqueue_lifecycle",
            "_end_unleased_execution",
        )
    }
    for name, mock in told.items():
        monkeypatch.setattr(ApprovalService, name, mock)
    return told


@pytest.fixture
def sent(monkeypatch: pytest.MonkeyPatch) -> Sent:
    """Record deliveries instead of sending them."""
    record = Sent()
    monkeypatch.setattr(c, "control_delivery", record.delivery)
    return record


@pytest.fixture
def owner(db_session: Session, test_user: models.User) -> models.ManagedAgent:
    """The agent of the signed-in person."""
    return agent(db_session, test_user)


@pytest.fixture
def asker(db_session: Session, owner: models.ManagedAgent) -> models.RuntimeSession:
    """The ended session that made the call."""
    return session(db_session, owner)


@pytest.fixture
def pending(
    db_session: Session, asker: models.RuntimeSession, owner: models.ManagedAgent
) -> models.ApprovalRequest:
    """An open hook-recorded approval of the ended session."""
    return approval(db_session, asker, owner, status="pending")


def rows(client: TestClient, **params: Any) -> dict[str, dict[str, Any]]:
    """One Inbox read by item id."""
    response = client.get(INBOX, params=params)
    assert response.status_code == 200, response.text
    return {row["id"]: row for row in response.json()["items"]}


def stored(db: Session, row: models.ApprovalRequest) -> dict[str, Any] | None:
    """The receipt kept with a request."""
    db.expire_all()
    return c.stored_receipt(db.get(models.ApprovalRequest, row.id))


# --- Before the decision: the item says what it will do ----------------------


def test_an_open_request_says_what_a_decision_does_next(
    client: TestClient,
    pending: models.ApprovalRequest,
    asker: models.RuntimeSession,
) -> None:
    """The Inbox row and the single read carry the same plan."""
    listed = rows(client)[f"approval:{pending.id}"]["if_decided"]
    assert (listed["action"], listed["session_id"]) == ("resume", str(asker.id))
    assert (listed["name"], listed["host"]) == ("Example agent", "example-host")
    assert listed["reason"]
    assert [step["action"] for step in listed["alternatives"]] == ["start", "hold"]
    assert listed["alternatives"][-1]["session_id"] is None
    read = client.get(f"{API}/{pending.id}")
    assert read.status_code == 200, read.text
    assert read.json()["if_decided"] == listed
    assert read.json()["continuation"] is None


def test_a_decided_request_carries_no_plan(
    client: TestClient,
    db_session: Session,
    asker: models.RuntimeSession,
    owner: models.ManagedAgent,
) -> None:
    """A plan is what a decision would do; afterwards there is a receipt."""
    row = approval(db_session, asker, owner)
    assert client.get(f"{API}/{row.id}").json()["if_decided"] is None


# --- Approve and decline, with and without a comment -------------------------


@pytest.mark.parametrize("verb", ["approve", "decline"])
@pytest.mark.parametrize("comment", [None, "Only on the release branch"])
def test_a_decision_continues_the_work_and_says_so(
    client: TestClient,
    db_session: Session,
    pending: models.ApprovalRequest,
    asker: models.RuntimeSession,
    sent: Sent,
    verb: str,
    comment: str | None,
) -> None:
    """Both decisions resume the session; only an approval allows the call."""
    body = {"comment": comment} if comment else {}
    response = client.post(f"{API}/{pending.id}/{verb}", json=body)
    assert response.status_code == 200, response.text
    receipt = response.json()["continuation"]
    assert (receipt["action"], receipt["state"]) == ("resume", "started")
    assert receipt["session_id"] == str(asker.id)
    assert (receipt["name"], receipt["host"]) == ("Example agent", "example-host")
    assert receipt["fallback_from"] == []
    assert sent.kinds == ["resume"]
    text = sent.text("resume")
    if comment:
        assert comment in text
    else:
        assert "no comment" in text.lower()
    # The same receipt wherever the request is read afterwards.
    assert stored(db_session, pending) == receipt
    assert client.get(f"{API}/{pending.id}").json()["continuation"] == receipt
    decided = rows(client, state="decided")[f"approval:{pending.id}"]
    assert decided["evidence"]["continuation"] == receipt
    db_session.expire_all()
    row = db_session.get(models.ApprovalRequest, pending.id)
    approved = verb == "approve"
    assert row.status == ("approved" if approved else "declined")
    assert (session_grant.granted_until(row) is not None) is approved


def test_the_decide_route_continues_like_approve_and_decline(
    client: TestClient, pending: models.ApprovalRequest, sent: Sent
) -> None:
    """One route for both decisions takes the same path."""
    response = client.post(
        f"{API}/{pending.id}/decide",
        json={"approved": False, "continue_with": {"action": "start"}},
    )
    assert response.status_code == 200, response.text
    assert response.json()["continuation"]["action"] == "start"
    assert sent.kinds == ["start"]


# --- continue_with -----------------------------------------------------------


@pytest.mark.parametrize(
    "choice",
    [
        {"action": "prompt_parent"},
        {"action": "reply"},
        {"action": "resume", "session_id": str(uuid4())},
    ],
)
def test_a_way_the_item_does_not_list_is_refused(
    client: TestClient,
    db_session: Session,
    pending: models.ApprovalRequest,
    sent: Sent,
    choice: dict[str, Any],
) -> None:
    """Nothing is decided and nothing is sent."""
    response = client.post(
        f"{API}/{pending.id}/approve", json={"continue_with": choice}
    )
    assert response.status_code == 422, response.text
    db_session.expire_all()
    row = db_session.get(models.ApprovalRequest, pending.id)
    assert row.status == "pending" and not row.responses
    assert stored(db_session, pending) is None
    assert sent.calls == []


def test_record_only_decides_and_sends_nothing(
    client: TestClient,
    db_session: Session,
    pending: models.ApprovalRequest,
    sent: Sent,
) -> None:
    """The decision stands; no session is resumed and no call is allowed."""
    response = client.post(
        f"{API}/{pending.id}/approve", json={"continue_with": {"action": "hold"}}
    )
    assert response.status_code == 200, response.text
    receipt = response.json()["continuation"]
    assert (receipt["action"], receipt["state"]) == ("hold", "queued")
    assert receipt["session_id"] is None and receipt["until"] is None
    assert receipt["reason"] == c.RECORD_ONLY_REASON
    assert sent.calls == []
    db_session.expire_all()
    row = db_session.get(models.ApprovalRequest, pending.id)
    assert row.status == "approved"
    assert session_grant.granted_until(row) is None


# --- Exactly once ------------------------------------------------------------


@pytest.mark.parametrize("second", ["approve", "decline", "decide"])
def test_a_repeated_decision_reads_the_first_receipt(
    client: TestClient,
    db_session: Session,
    pending: models.ApprovalRequest,
    sent: Sent,
    second: str,
) -> None:
    """A repeat, a retry and a change of mind start nothing."""
    first = client.post(f"{API}/{pending.id}/approve").json()["continuation"]
    assert first["action"] == "resume" and sent.kinds == ["resume"]
    body: dict[str, Any] = {"continue_with": {"action": "start"}}
    if second == "decide":
        body["approved"] = False
    again = client.post(f"{API}/{pending.id}/{second}", json=body)
    assert again.status_code == 400, again.text
    assert again.json() == {
        "detail": "Request already approved",
        "continuation": first,
    }
    assert sent.kinds == ["resume"]
    assert stored(db_session, pending) == first


# --- What never continues ----------------------------------------------------


def test_a_dismissal_sends_nothing_and_keeps_no_receipt(
    client: TestClient,
    db_session: Session,
    pending: models.ApprovalRequest,
    sent: Sent,
) -> None:
    """Dismiss is the way to close an item and start nothing."""
    shown = rows(client)[f"approval:{pending.id}"]
    assert shown["if_decided"]["action"] == "resume" and shown["can_dismiss"]
    response = client.post(
        INBOX + "/dismiss",
        json={"items": [{"id": shown["id"], "revision": shown["revision"]}]},
    )
    assert response.status_code == 200, response.text
    assert response.json()["results"][0]["result"] == "dismissed"
    db_session.expire_all()
    row = db_session.get(models.ApprovalRequest, pending.id)
    assert row.status == "cancelled"
    assert c.stored_receipt(row) is None
    assert session_grant.granted_until(row) is None
    assert sent.calls == []
    # A late decision on it is refused without a receipt.
    late = client.post(f"{API}/{pending.id}/approve")
    assert late.status_code == 400 and "continuation" not in late.json()
    assert sent.calls == []


def test_a_batch_never_resumes_or_starts(
    client: TestClient,
    db_session: Session,
    asker: models.RuntimeSession,
    owner: models.ManagedAgent,
    sent: Sent,
) -> None:
    """A batch names no person for one request: its decisions are kept."""
    first = approval(db_session, asker, owner, status="pending")
    second = approval(
        db_session, asker, owner, status="pending", tool_input={"command": "ls"}
    )
    response = client.post(
        f"{API}/decide-batch",
        json={"ids": [str(first.id), str(second.id)], "approved": True},
    )
    assert response.status_code == 200, response.text
    assert sent.calls == []
    for row in (first, second):
        receipt = stored(db_session, row)
        assert receipt is None or receipt["action"] == "hold"
        assert db_session.get(models.ApprovalRequest, row.id).status == "approved"


def test_a_chat_button_on_the_decision_route_starts_nothing(
    client: TestClient,
    db_session: Session,
    pending: models.ApprovalRequest,
    test_user: models.User,
    sent: Sent,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Chat decides through this route, with a token bound to it."""
    monkeypatch.setattr(test_user, "_auth_bound_channel_action", True, raising=False)
    response = client.post(
        f"{API}/{pending.id}/decide",
        json={"approved": True, "comment": "Human chat decision (c0ffee)"},
    )
    assert response.status_code == 200, response.text
    receipt = response.json()["continuation"]
    assert (receipt["action"], receipt["state"]) == ("hold", "queued")
    assert "Only a signed-in person can start a session." in receipt["reason"]
    assert sent.calls == []
    # The approval itself counts: the exact call is allowed once.
    db_session.expire_all()
    row = db_session.get(models.ApprovalRequest, pending.id)
    assert row.status == "approved"
    assert session_grant.granted_until(row) is not None


def test_a_typed_comment_reaches_the_session_as_the_persons_words(
    client: TestClient, pending: models.ApprovalRequest, sent: Sent
) -> None:
    """The route passes on what the person typed, unchanged."""
    response = client.post(
        f"{API}/{pending.id}/approve", json={"comment": "Only this once"}
    )
    assert response.status_code == 200, response.text
    assert "The person's comment, in their own words: Only this once" in sent.text(
        "resume"
    )


def test_a_decision_outside_a_decision_route_starts_nothing(
    db_session: Session,
    pending: models.ApprovalRequest,
    test_user: models.User,
    sent: Sent,
) -> None:
    """Without the person a route named, the service only keeps the decision."""
    pending.status = "approved"
    pending.resolved_at = utcnow()
    db_session.commit()
    # No context at all: an automatic decision.
    assert c.continue_request(pending.id, pending.account_id) is None
    # A person's id without the authenticated person: a chat button or a link.
    with c.PersonDecides(test_user.id):
        receipt = c.continue_request(pending.id, pending.account_id)
    assert receipt is not None and receipt["action"] == "hold"
    assert sent.calls == []


# --- Who is told what --------------------------------------------------------


def test_a_reader_who_may_not_decide_is_shown_no_plan(
    client: TestClient,
    db_session: Session,
    pending: models.ApprovalRequest,
    test_user: models.User,
    add: Callable[..., Worker],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The plan is the reader's own; it widens nothing for anybody else."""
    worker = add()
    both = rows(client)
    assert both[f"approval:{pending.id}"]["if_decided"]
    assert both[item_id(worker[0].id)]["if_decided"]
    assert both[item_id(worker[0].id)]["evidence"]["can_answer"] is True

    # A run's own credential reads the Inbox and may not answer or decide.
    monkeypatch.setattr(inbox_api, "is_managed_execution_credential", lambda _: True)
    row = rows(client)[item_id(worker[0].id)]
    assert row["if_decided"] is None
    assert row["evidence"]["can_answer"] is False
    refused = client.post(
        f"{INBOX}/workers/{worker[0].id}/answer",
        json={"answer": "Use main", "outcome_id": str(worker[1].id)},
    )
    assert refused.status_code == 403
    monkeypatch.undo()

    # A request routed to somebody else is not theirs to decide: no plan.
    other = models.User(
        account_id=test_user.account_id,
        username=f"member-{uuid4().hex[:8]}",
        email=f"member-{uuid4().hex[:8]}@example.com",
        full_name="Jane Doe",
    )
    db_session.add(other)
    db_session.flush()
    route = db_session.get(models.ApprovalWorkflow, pending.approval_workflow_id)
    route.approver_user_ids = [other.id]
    db_session.flush()
    assert f"approval:{pending.id}" not in rows(client)
    theirs = rows(client, routed="others")[f"approval:{pending.id}"]
    assert theirs["eligible"] is False and theirs["if_decided"] is None


# --- A worker's question ------------------------------------------------------


@pytest.fixture
def add(db_session: Session, owner: models.ManagedAgent) -> Callable[..., Worker]:
    """Add an ended worker of the person's agent that asked a question."""

    def build(host: str = "example-host.example.com", **above: Any) -> Worker:
        parent = session(db_session, owner, **above)
        worker = session(db_session, owner, parent_session_id=parent.id)
        row = spawn(db_session, worker, host=host)
        outcome = session_supervision.append_outcome(
            db_session,
            row.id,
            declared_by="session",
            state="needs_owner",
            question="Which branch?",
            pull_requests=[],
        )
        db_session.refresh(outcome)
        return row, outcome

    return build


def answer(client: TestClient, worker: Worker, **body: Any) -> Any:
    """Answer the question a worker declared."""
    return client.post(
        f"{INBOX}/workers/{worker[0].id}/answer",
        json={"answer": "Use main", "outcome_id": str(worker[1].id), **body},
    )


def test_an_answer_resumes_the_worker_once(
    client: TestClient, add: Callable[..., Worker], sent: Sent
) -> None:
    """The row names the plan, the route follows it, a repeat reads it."""
    worker = add()
    plan = rows(client)[item_id(worker[0].id)]["if_decided"]
    assert plan["action"] == "resume"
    assert plan["session_id"] == str(worker[0].runtime_session_id)
    assert plan["host"] == "example-host"
    first = answer(client, worker)
    assert first.status_code == 200, first.text
    receipt = first.json()
    assert receipt["continuation"]["action"] == "resume"
    assert receipt["continuation"]["state"] == "started"
    assert "answer" not in receipt["continuation"]
    assert sent.kinds == ["resume"]
    assert sent.text("resume").rstrip().endswith("Use main") or (
        "Use main" in sent.text("resume")
    )
    again = answer(client, worker, answer="Use another branch")
    assert again.status_code == 200 and again.json() == receipt
    assert sent.kinds == ["resume"]


def test_an_answer_refuses_a_way_the_item_does_not_list(
    client: TestClient, add: Callable[..., Worker], sent: Sent
) -> None:
    """The question keeps waiting and nothing is sent."""
    worker = add()
    refused = answer(client, worker, continue_with={"action": "reply"})
    assert refused.status_code == 422, refused.text
    other = answer(
        client,
        worker,
        continue_with={"action": "resume", "session_id": str(uuid4())},
    )
    assert other.status_code == 422, other.text
    assert sent.calls == []
    assert item_id(worker[0].id) in rows(client)


def test_an_answer_can_be_recorded_only(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    add: Callable[..., Worker],
    sent: Sent,
) -> None:
    """Nothing is sent to a session; the answer is kept with the item."""
    worker = add()
    response = answer(client, worker, continue_with={"action": "hold"})
    assert response.status_code == 200, response.text
    receipt = response.json()
    assert receipt["delivered_to"] is None
    assert (receipt["state"], receipt["delivery"]) == ("recorded", "note")
    assert receipt["queued"] is False
    assert receipt["continuation"]["action"] == "hold"
    assert receipt["continuation"]["reason"] == c.RECORD_ONLY_REASON
    assert sent.calls == []
    assert db_session.query(models.AgentControlCommand).count() == 0
    kept = crud_attention_dismissal.get_by_item(
        db_session,
        account_id=test_user.account_id,
        item_id=item_id(worker[0].id),
    )
    assert kept is not None and kept.fingerprint.startswith("answer:")
    assert item_id(worker[0].id) not in rows(client)
    decided = rows(client, state="decided")[item_id(worker[0].id)]
    assert decided["evidence"]["comment"] == "Use main"
    assert decided["evidence"]["continuation"]["action"] == "hold"
    assert answer(client, worker).json() == receipt


def test_a_worker_of_another_machine_is_never_resumed(
    client: TestClient, add: Callable[..., Worker], sent: Sent
) -> None:
    """A host mismatch offers neither resume nor start, and takes neither."""
    # Nobody above it can be resumed either: the answer is only kept.
    worker = add(host="other-host.example.com", start_directory=None)
    plan = rows(client)[item_id(worker[0].id)]["if_decided"]
    offered = {plan["action"], *(step["action"] for step in plan["alternatives"])}
    assert offered == {"hold"}
    assert "other-host" in plan["reason"]
    for action in ("resume", "start"):
        refused = answer(
            client,
            worker,
            continue_with={
                "action": action,
                "session_id": str(worker[0].runtime_session_id)
                if action == "resume"
                else None,
            },
        )
        assert refused.status_code == 422, refused.text
    kept = answer(client, worker)
    assert kept.status_code == 200, kept.text
    assert kept.json()["continuation"]["action"] == "hold"
    assert not {"resume", "start"} & set(sent.kinds)


def test_the_session_above_a_worker_of_another_machine_takes_the_answer(
    client: TestClient, add: Callable[..., Worker], sent: Sent
) -> None:
    """The parent runs where its agent does; the worker stays where it was."""
    worker = add(host="other-host.example.com")
    plan = rows(client)[item_id(worker[0].id)]["if_decided"]
    offered = [plan, *plan["alternatives"]]
    assert [step["action"] for step in offered] == ["prompt_parent", "hold"]
    assert plan["session_id"] == str(worker[0].parent_session_id)
    assert plan["session_id"] != str(worker[0].runtime_session_id)
    response = answer(client, worker)
    assert response.status_code == 200, response.text
    assert response.json()["continuation"]["action"] == "prompt_parent"
    [(kind, target, _, _)] = sent.calls
    assert (kind, target) == ("session", worker[0].parent_session_id)


# --- A continued worker reports on its own record ----------------------------


def _runtime(owner: models.ManagedAgent, session_id: Any) -> PermissionIdentity:
    """The credential of one session of the agent."""
    return PermissionIdentity(
        account_id=str(owner.account_id),
        user_id=None,
        api_key_id=uuid4(),
        managed_agent_id=owner.id,
        runtime_session_id=session_id,
        managed_agent_name="Example agent",
    )


def test_a_continued_worker_reports_on_its_own_record(
    db_session: Session, owner: models.ManagedAgent
) -> None:
    """Only its session, only for that record, and only while it runs."""
    parent = session(db_session, owner, ended_at=None)
    worker = session(db_session, owner, parent_session_id=parent.id)
    other = session(db_session, owner, parent_session_id=parent.id)
    first = spawn(db_session, worker)
    fresh, _ = session_supervision.continue_spawn(
        db_session, first, runtime_session_id=worker.id
    )
    db_session.flush()
    own = _runtime(owner, worker.id)
    check = supervision_api._continues_itself
    assert check(db_session, own, worker.id, fresh) is True
    # The record that asked is not the continued one.
    assert check(db_session, own, worker.id, first) is False
    # An operator and a caller that names no session are not the worker.
    assert check(db_session, None, worker.id, fresh) is False
    assert check(db_session, own, None, fresh) is False
    # Another session cannot report for it, also not by naming the worker.
    assert check(db_session, _runtime(owner, other.id), other.id, fresh) is False
    with pytest.raises(HTTPException) as refused:
        check(db_session, _runtime(owner, other.id), worker.id, fresh)
    assert refused.value.status_code == 404
    # Once the run is over its record is closed.
    fresh.finalized_at = utcnow()
    db_session.flush()
    assert check(db_session, own, worker.id, fresh) is False
