"""Supervised workers in the Inbox: who sees them, when they leave, answers."""

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from preloop.api.endpoints import console_inbox as api
from preloop.models import models
from preloop.models.crud import (
    crud_agent_control_command,
    crud_attention_dismissal,
    session_supervision,
)
from preloop.services import worker_inbox
from preloop.services.flow_pr_binding import normalize_pr_url

INBOX = "/api/v1/console/inbox"
COUNT = INBOX + "/count"
DISMISS = "/api/v1/attention/dismissals/"
RESULTS = "/api/v1/runtime-sessions/workers"

Worker = tuple[models.SessionSpawn, models.SessionOutcome | None]


def utcnow() -> datetime:
    """Naive UTC, as supervision timestamps are stored."""
    return datetime.now(UTC).replace(tzinfo=None)


def session(db: Session, user: models.User, **values: Any) -> models.RuntimeSession:
    """Add one session of a harness that no managed agent claims."""
    fields: dict[str, Any] = {
        "session_source_type": "opencode",
        "session_source_id": f"example:{uuid4().hex}",
        "started_at": utcnow(),
        "last_activity_at": utcnow(),
        **values,
    }
    row = models.RuntimeSession(account_id=user.account_id, **fields)
    db.add(row)
    db.flush()
    return row


@pytest.fixture
def parent(db_session: Session, test_user: models.User) -> models.RuntimeSession:
    """The live session that starts the workers."""
    return session(db_session, test_user, title="Release conductor")


@pytest.fixture
def add(
    db_session: Session, test_user: models.User, parent: models.RuntimeSession
) -> Callable[..., Worker]:
    """Add a registered worker in the given state."""

    def build(
        state: str | None = "failed",
        *,
        running: bool = False,
        registered: bool = True,
        under: models.RuntimeSession | None = parent,
        outcome: dict[str, Any] | None = None,
        **values: Any,
    ) -> Worker:
        now = utcnow()
        ended = None if running else values.get("finalized_at", now)
        child = (
            session(
                db_session,
                test_user,
                parent_session_id=under.id if under else None,
                ended_at=ended,
            )
            if registered
            else None
        )
        fields: dict[str, Any] = {
            "alias": f"docs-{uuid4().hex[:6]}",
            "task": f"Refresh docs {uuid4().hex[:6]}",
            "claimed_at": now,
            "exited_at": ended,
            "finalized_at": ended,
            "exit_code": None if running else 0,
            **values,
        }
        spawn = models.SessionSpawn(
            account_id=test_user.account_id,
            parent_session_id=under.id if under else None,
            runtime_session_id=child.id if child else None,
            ticket_hash=uuid4().hex,
            ticket_expires_at=now + timedelta(minutes=15),
            **fields,
        )
        db_session.add(spawn)
        db_session.flush()
        if state is None:
            return spawn, None
        facts = {"question": "Which branch?"} if state == "needs_owner" else {}
        declared = session_supervision.append_outcome(
            db_session,
            spawn.id,
            declared_by="session",
            state=state,
            **{"pull_requests": [], **facts, **(outcome or {})},
        )
        db_session.refresh(declared)
        return spawn, declared

    return build


def items(client: TestClient, **params: Any) -> dict[str, dict[str, Any]]:
    """The worker rows of one Inbox read, by item id."""
    response = client.get(INBOX, params=params)
    assert response.status_code == 200, response.text
    return {
        row["id"]: row
        for row in response.json()["items"]
        if row["evidence"].get("source") == "worker"
    }


def key(spawn: models.SessionSpawn) -> str:
    """The Inbox id of a worker."""
    return worker_inbox.item_id(spawn.id)


def answer(client: TestClient, worker: Worker, text: str = "Use main") -> Any:
    """Answer the question a worker declared."""
    spawn, outcome = worker
    assert outcome is not None
    return client.post(
        f"{INBOX}/workers/{spawn.id}/answer",
        json={"answer": text, "outcome_id": str(outcome.id)},
    )


def test_questions_and_failures_are_listed_and_counted(
    client: TestClient, add: Callable[..., Worker], parent: models.RuntimeSession
) -> None:
    """A question and two kinds of failure wait. A clean exit does not."""
    before = client.get(COUNT).json()
    asked, _ = add("needs_owner", alias="docs", task="Refresh docs")
    failed, _ = add(
        "failed",
        exit_code=1,
        outcome={
            "summary": "Build broke\nsee log",
            "pull_requests": ["https://example.com/pull/1"],
        },
    )
    crashed, _ = add(None, exit_code=137, exit_signal=9)
    silent, _ = add(None, exit_code=None)
    clean, _ = add("clean", outcome={"summary": "Done"})
    quiet, _ = add(None)
    running, _ = add("failed", running=True)

    rows = items(client)
    assert set(rows) == {key(asked), key(failed), key(crashed), key(silent)}
    question = rows[key(asked)]
    assert question["kind"] == "questions" and question["eligible"]
    assert question["title"] == "Which branch?"
    # A parent without an alias or an agent is not named by its first prompt.
    assert question["detail"] == "docs · Refresh docs"
    assert question["asker"]["state"] == "ended"
    evidence = question["evidence"]
    assert evidence["question"] == "Which branch?"
    assert evidence["can_answer"] is True
    assert evidence["answer_to"] == {
        "kind": "parent",
        "session_id": str(parent.id),
        "name": "Release conductor",
        "alias": None,
        "agent": None,
    }
    failure = rows[key(failed)]
    assert failure["kind"] == "failures"
    assert failure["title"] == f"Worker {failed.alias} failed"
    assert failure["detail"].startswith("Build broke see log")
    assert failure["evidence"]["links"] == ["https://example.com/pull/1"]
    assert failure["evidence"]["exit_code"] == 1
    assert "signal 9" in rows[key(crashed)]["detail"]
    assert rows[key(silent)]["title"].endswith("ended without a report")

    counts = client.get(COUNT).json()
    assert counts["by_kind"]["questions"] - before["by_kind"]["questions"] == 1
    assert counts["by_kind"]["failures"] - before["by_kind"]["failures"] == 3
    assert counts["waiting"] - before["waiting"] == 4
    assert counts["decisions"] - before["decisions"] == 1

    assert set(items(client, kind="questions")) == {key(asked)}
    assert set(items(client, kind="failures")) == {
        key(failed),
        key(crashed),
        key(silent),
    }
    assert not items(client, kind="limits")
    assert counts["earlier"] - before["earlier"] == 1
    [earlier] = items(client, group="earlier").values()
    assert earlier["id"] == key(quiet)
    assert earlier["settled"] == {
        "reason": "exited_normally",
        "text": "Exited normally without a report",
    }
    # A link to it still opens it.
    assert set(items(client, q=key(quiet))) == {key(quiet)}
    assert set(items(client, q=key(failed))) == {key(failed)}


def test_a_parent_is_named_by_its_agent_not_only_by_its_first_prompt(
    db_session: Session,
    client: TestClient,
    add: Callable[..., Worker],
    parent: models.RuntimeSession,
) -> None:
    """The title is often a prompt, so the agent and the alias come with it."""
    parent.title = "Read docs/START.md and begin"
    parent.runtime_principal_type = "managed_agent"
    parent.runtime_principal_name = "Example agent"
    parent.alias = "conductor"
    db_session.flush()
    asked, _ = add("needs_owner")
    target = items(client)[key(asked)]["evidence"]["answer_to"]
    assert (target["agent"], target["alias"]) == ("Example agent", "conductor")

    # A person's or a key's name is not the name of an agent.
    parent.runtime_principal_type = "user"
    parent.alias = None
    db_session.flush()
    target = items(client)[key(asked)]["evidence"]["answer_to"]
    assert (target["agent"], target["alias"]) == (None, None)


def test_paging_keeps_worker_rows_in_one_order(
    client: TestClient, add: Callable[..., Worker]
) -> None:
    """Questions lead, and a cursor neither repeats nor skips a worker."""
    expected = {key(add("needs_owner")[0]) for _ in range(3)}
    expected |= {key(add("failed")[0]) for _ in range(3)}
    seen: list[str] = []
    cursor = None
    while True:
        params = {"limit": 2, **({"cursor": cursor} if cursor else {})}
        body = client.get(INBOX, params=params).json()
        seen += [row["id"] for row in body["items"]]
        cursor = body["next_cursor"]
        if not cursor:
            break
    workers = [found for found in seen if found.startswith("worker:")]
    assert len(workers) == 6 and set(workers) == expected


def test_requests_and_problems_split_worker_rows(
    client: TestClient, add: Callable[..., Worker]
) -> None:
    """A question is a request and a failure a problem; neither is routed."""
    question, _ = add("needs_owner")
    failure, _ = add("failed")
    assert set(items(client, group="requests")) == {key(question)}
    assert set(items(client, group="problems")) == {key(failure)}
    assert items(client, group="problems", kind="questions") == {}
    assert items(client, routed="me") == {}
    assert items(client, routed="others") == {}


def test_own_work_members_do_not_learn_who_answered(
    db_session: Session,
    client: TestClient,
    test_user: models.User,
    add: Callable[..., Worker],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Names follow the rule of votes on approvals."""
    worker = add("needs_owner")
    assert answer(client, worker).status_code == 200
    other = models.User(
        account_id=test_user.account_id,
        username="john",
        email="john@example.com",
        full_name="John Doe",
        hashed_password="x",
    )
    db_session.add(other)
    db_session.flush()
    row = crud_attention_dismissal.get_active_for_account(
        db_session, account_id=test_user.account_id, now=datetime.now(UTC)
    )[0]
    row.dismissed_by_user_id = other.id
    db_session.flush()

    def named() -> str | None:
        found = items(client, state="decided")[key(worker[0])]
        return found["evidence"]["answered_by"]

    assert named() == "John Doe"
    # Only the name rule changes here, not which workers are visible.
    monkeypatch.setattr(api, "own_work_user_id", lambda *_: test_user.id)
    assert named() is None


def test_items_leave_when_they_stop_being_true(
    db_session: Session,
    client: TestClient,
    add: Callable[..., Worker],
    parent: models.RuntimeSession,
) -> None:
    """A stop, a restart, a newer result and an old event end the need."""
    now = utcnow()
    add("needs_owner", stop_requested_at=now)
    add("failed", stop_requested_at=now, stop_reason="No longer needed")
    for state in ("needs_owner", "failed"):
        add(state, task=f"Again {state}", created_at=now - timedelta(hours=1))
        add("clean", task=f"Again {state}", outcome={"summary": "Done"})
        orphan = {"under": None, "task": f"Alone {state}"}
        add(state, created_at=now - timedelta(hours=1), **orphan)
        add("clean", outcome={"summary": "Done"}, **orphan)
    fixed, _ = add("failed")
    session_supervision.append_outcome(
        db_session,
        fixed.id,
        declared_by="operator",
        state="clean",
        summary="It was fine",
        pull_requests=[],
    )
    add("failed", finalized_at=now - worker_inbox.HISTORY_WINDOW - timedelta(hours=1))
    assert items(client) == {}

    # The same words under another parent are other work.
    other = session(db_session, parent, title="Another conductor")
    kept, _ = add("failed", task="Shared", created_at=now - timedelta(hours=1))
    add("clean", task="Shared", under=other, outcome={"summary": "Done"})
    # Without a task there is nothing to match.
    bare, _ = add("failed", task=None, created_at=now - timedelta(hours=1))
    add("clean", task=None, outcome={"summary": "Done"})
    assert set(items(client)) == {key(kept), key(bare)}


def test_a_failure_the_parent_took_up_leaves_unless_the_owner_was_alerted(
    db_session: Session,
    client: TestClient,
    test_user: models.User,
    add: Callable[..., Worker],
    parent: models.RuntimeSession,
) -> None:
    """The parent's turn settles a failure, as for the alert, but no silence."""

    def told(state: str | None, **values: Any) -> str:
        note_id = uuid4().hex[:16]
        note = crud_agent_control_command.create_note(
            db_session,
            account_id=test_user.account_id,
            managed_agent_id=None,
            runtime_session_id=parent.id,
            note_id=note_id,
            body="Subsession exited",
            envelope={},
            author_display=None,
            author_auth_method="agent",
            created_by_user_id=None,
            expires_at=None,
            commit=False,
        )
        note.acknowledged_turn_id = "turn-1"
        return key(add(state, parent_note_id=note_id, **values)[0])

    told("failed")
    alerted = told("failed", owner_alert_state="failed")
    silent = told(None, exit_code=None)
    question = told("needs_owner")
    assert set(items(client)) == {alerted, silent, question}


def test_what_needs_nobody_any_more_moves_to_earlier(
    db_session: Session,
    client: TestClient,
    test_user: models.User,
    add: Callable[..., Worker],
    parent: models.RuntimeSession,
) -> None:
    """Closed work, a picked up question and age settle a row, with a reason."""
    now = utcnow()
    urls = [f"https://github.com/example/repo/pull/{n}" for n in (1, 2)]
    for number, state in ((1, "merged"), (2, "open")):
        db_session.add(
            models.IssueCostPullRequest(
                account_id=test_user.account_id,
                pr_key=normalize_pr_url(urls[number - 1]),
                state=state,
            )
        )
    db_session.flush()
    merged, _ = add("needs_owner", outcome={"pull_requests": urls[:1]})
    half, _ = add("needs_owner", outcome={"pull_requests": urls})
    old, _ = add("failed", finalized_at=now - timedelta(days=8))
    recent, _ = add("failed", finalized_at=now - timedelta(days=6))
    before = client.get(COUNT).json()
    assert before["earlier"] == 2
    assert before["by_kind"]["questions"] == 1
    assert set(items(client)) == {key(half), key(recent)}
    reasons = {
        found: row["settled"]["reason"]
        for found, row in items(client, group="earlier").items()
    }
    assert reasons == {key(merged): "work_closed", key(old): "old"}
    # A link to one item still opens it, whatever group the page asks for.
    assert set(items(client, group="requests", q=key(merged))) == {key(merged)}
    home = client.get(INBOX + "/home").json()
    shown = {row["id"] for row in home["page"]["items"]}
    behind = {row["id"] for rows in home["behind"].values() for row in rows}
    assert not {key(merged), key(old)} & (shown | behind)
    assert home["counts"]["waiting"] == before["waiting"]


def test_visibility_is_that_of_worker_results(
    db_session: Session,
    client: TestClient,
    test_user: models.User,
    add: Callable[..., Worker],
    parent: models.RuntimeSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A member kept to their own work sees the same workers in both places."""
    owner = models.ManagedAgent(
        account_id=test_user.account_id,
        owner_user_id=test_user.id,
        display_name="Mine",
        agent_kind="opencode",
        session_source_type="opencode",
        session_source_id=f"mine-{uuid4().hex}",
        lifecycle_updated_at=utcnow(),
        last_seen_at=utcnow(),
        lifecycle_state="active",
    )
    db_session.add(owner)
    db_session.flush()
    mine = session(
        db_session,
        test_user,
        session_source_id=f"{owner.session_source_id}:run",
        title="My conductor",
    )
    unclaimed, _ = add("needs_owner", registered=False, under=mine)
    theirs, _ = add("failed", under=mine)
    own_child, own_outcome = add("needs_owner")
    child = db_session.get(models.RuntimeSession, own_child.runtime_session_id)
    assert child is not None
    child.session_source_id = f"{owner.session_source_id}:child"
    hidden, hidden_outcome = add("needs_owner")
    db_session.flush()
    everyone = {key(row) for row in (unclaimed, theirs, own_child, hidden)}
    assert set(items(client)) == everyone

    from preloop.api.endpoints import session_supervision as supervision
    from preloop.services import member_scope

    for module in (api, supervision, member_scope):
        monkeypatch.setattr(module, "own_work_user_id", lambda *_: test_user.id)
    rows = items(client)
    assert set(rows) == {key(unclaimed), key(own_child)}
    listed = client.get(RESULTS + "/results", params={"result": "exceptions"}).json()
    assert {f"worker:{row['spawn_id']}" for row in listed["items"]} == set(rows)
    assert {row["inbox_item_id"] for row in listed["items"]} == set(rows)
    # Somebody else's parent session is neither named nor written to.
    evidence = rows[key(own_child)]["evidence"]
    assert evidence["parent"] is None and evidence["parent_session_id"] is None
    assert "Release conductor" not in str(rows)
    # Without that parent only the worker itself is left, and it has ended.
    assert evidence["answer_to"]["session_id"] == str(child.id)
    # Nothing can start: the row says the answer is only kept, and for whom.
    plan = rows[key(own_child)]["if_decided"]
    assert plan["action"] == "hold" and plan["session_id"] == str(child.id)
    assert "if it is resumed" in plan["reason"]
    assert "Release conductor" not in str(plan)
    assert evidence["can_answer"] is True and "answer_blocked" not in evidence
    assert evidence["answer_delivery"]["mode"] == "note"
    assert client.get(COUNT).json()["by_kind"]["questions"] == 2
    kept = answer(client, (own_child, own_outcome))
    assert kept.status_code == 200, kept.text
    assert kept.json()["continuation"]["action"] == "hold"
    assert kept.json()["delivered_to"]["session_id"] == str(child.id)
    assert kept.json()["reason"] == plan["reason"]
    assert client.get(COUNT).json()["by_kind"]["questions"] == 1

    assert answer(client, (hidden, hidden_outcome)).status_code == 404
    body = {"fingerprint": "x", "reason": "fixed"}
    assert client.put(DISMISS + key(hidden), json=body).status_code == 404
    assert client.delete(DISMISS + key(hidden)).status_code == 404
    assert client.put(DISMISS + "worker:nonsense", json=body).status_code == 404


@pytest.mark.parametrize(
    "evidence", ["source", "principal", "activity", "usage", "ancestor", "root"]
)
def test_sessions_of_the_built_in_agent_hide_their_workers(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    add: Callable[..., Worker],
    evidence: str,
) -> None:
    """Every kind of private evidence hides what Worker results hides."""
    flow = models.Flow(
        account_id=test_user.account_id,
        name="Preloop agent",
        builtin_agent=True,
        agent_type="opencode",
        agent_config={},
        prompt_template="Help",
    )
    db_session.add(flow)
    db_session.flush()
    run = models.FlowExecution(flow_id=flow.id, status="SUCCEEDED")
    db_session.add(run)
    db_session.flush()
    typed = {
        "session_source_type": "flow_execution",
        "session_source_id": f"{run.id}:client",
    }
    owner = {
        "runtime_principal_type": "flow_execution",
        "runtime_principal_id": str(run.id),
    }
    direct = {"source": typed, "principal": owner, "ancestor": typed, "root": typed}
    host = session(db_session, test_user, **direct.get(evidence, {}))
    if evidence == "ancestor":
        middle = session(db_session, test_user, parent_session_id=host.id)
        host = session(db_session, test_user, parent_session_id=middle.id)
        middle.root_session_id = host.id  # A malformed cycle still ends.
    elif evidence == "root":
        host = session(db_session, test_user, root_session_id=host.id)
    elif evidence == "activity":
        db_session.add(
            models.RuntimeSessionActivity(
                account_id=test_user.account_id,
                runtime_session_id=host.id,
                flow_execution_id=run.id,
                activity_type="message",
            )
        )
    elif evidence == "usage":
        db_session.add(
            models.ApiUsage(
                account_id=test_user.account_id,
                runtime_session_id=host.id,
                flow_id=flow.id,
                endpoint="/v1/messages",
                method="POST",
                status_code=200,
                duration=0.1,
            )
        )
    db_session.flush()
    hidden = [
        add("needs_owner", under=host),
        add("failed", under=host, registered=False),
        add(None, under=host, exit_code=1),
    ]
    shown = [add("needs_owner"), add("failed", registered=False)]

    assert items(client).keys() == {key(spawn) for spawn, _ in shown}
    listed = {
        row["spawn_id"] for row in client.get(RESULTS + "/results").json()["items"]
    }
    assert listed == {str(spawn.id) for spawn, _ in shown}
    assert answer(client, hidden[0]).status_code == 404
    account = str(test_user.account_id)
    ids = [spawn.parent_session_id for spawn, _ in hidden + shown]
    assert session_supervision._private_among(db_session, account, ids) == {host.id}


def test_private_aliases_and_permission_hide_workers(
    client: TestClient,
    add: Callable[..., Worker],
    parent: models.RuntimeSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A private parent hides its workers, and so does a missing permission."""
    from sqlalchemy import select

    worker = add("needs_owner")
    assert items(client)
    with monkeypatch.context() as patch:
        # The reader of private history keeps the complete filter.
        patch.setattr(
            "preloop.models.crud.agent_settings.history_owner",
            lambda *_: (uuid4(), uuid4()),
        )
        patch.setattr(
            "preloop.models.crud.agent_settings.private_aliases",
            lambda *_: [
                select(models.RuntimeSession.id).where(
                    models.RuntimeSession.id == parent.id
                )
            ],
        )
        assert items(client) == {}
        assert answer(client, worker).status_code == 404
    rights = ["view_approvals", "view_flows"]
    monkeypatch.setattr(api, "members_have_full_access", lambda: False)
    monkeypatch.setattr(api, "get_user_permissions", lambda *_: rights)
    assert items(client) == {}
    assert client.get(COUNT).json()["by_kind"]["questions"] == 0
    # Reading is not steering: without control the question shows, unanswerable.
    rights.append("view_runtime_sessions")
    row = items(client)[key(worker[0])]
    assert row["evidence"]["can_answer"] is False
    assert row["evidence"]["answer_to"] is not None


def test_another_account_sees_nothing(
    db_session: Session, add: Callable[..., Worker], test_viewer_user: models.User
) -> None:
    """Workers never cross the account boundary."""
    from preloop.models.crud import console_inbox as crud

    spawn, _ = add("needs_owner")
    if test_viewer_user.account_id == spawn.account_id:
        pytest.skip("The viewer fixture shares the account")
    access = crud.InboxAccess(view_sessions=True, answer_workers=True)
    rows, _ = crud.read_page(db_session, test_viewer_user, access)
    assert rows == []


def test_an_answer_goes_to_the_parent_of_an_exited_worker(
    db_session: Session,
    client: TestClient,
    test_user: models.User,
    add: Callable[..., Worker],
    parent: models.RuntimeSession,
) -> None:
    """The parent reads the answer with its question; the item moves on."""
    worker = add("needs_owner", alias="docs", task="Refresh docs")
    before = client.get(COUNT).json()
    response = answer(client, worker, "  Use main  ")
    assert response.status_code == 200, response.text
    receipt = response.json()
    assert receipt["delivered_to"] == {
        "kind": "parent",
        "session_id": str(parent.id),
        "name": "Release conductor",
        "alias": None,
        "agent": None,
    }
    assert receipt["delivery"] == "note" and receipt["state"] == "pending"
    [note] = crud_agent_control_command.list_notes(
        db_session, account_id=test_user.account_id, runtime_session_id=parent.id
    )
    assert note.body == (
        f'Answer for worker "docs" ({worker[0].id}).\n\n'
        "Quoted from the worker's report, not written by me: "
        '"Which branch?"\n\n'
        "My answer: Use main"
    )
    assert note.created_by_user_id == test_user.id

    assert items(client) == {}
    after = client.get(COUNT).json()
    assert before["waiting"] - after["waiting"] == 1
    assert after["decided"] - before["decided"] == 1
    ended = client.get(COUNT, params={"state": "decided"}).json()
    assert ended["outcomes"]["worker_answers"] == 1
    [decided] = items(client, state="decided").values()
    assert decided["state"] == "decided" and decided["decided_at"]
    assert decided["evidence"]["comment"] == "Use main"
    assert decided["evidence"]["answer_to"]["name"] == "Release conductor"
    assert decided["evidence"]["answered_by"]
    assert items(client, state="decided", kind="failures") == {}
    # It is an answer, not a dismissal to restore.
    assert client.get(INBOX + "/dismissed").json()["items"] == []
    # A repeat sends nothing and reads the first receipt.
    again = answer(client, worker, "Use another branch")
    assert again.status_code == 200 and again.json() == receipt
    assert (
        len(
            crud_agent_control_command.list_notes(
                db_session,
                account_id=test_user.account_id,
                runtime_session_id=parent.id,
            )
        )
        == 1
    )


@pytest.fixture
def sidecar(
    db_session: Session, test_user: models.User, monkeypatch: pytest.MonkeyPatch
) -> Callable[..., models.RuntimeSession]:
    """A session of a managed agent whose control sidecar is connected."""
    from preloop.api.endpoints import agent_control
    from preloop.models.crud import crud_managed_agent_enrollment

    monkeypatch.setattr(agent_control, "_publish_command", AsyncMock(return_value=None))

    def build(
        *, followups: bool = True, offline: bool = False, **values: Any
    ) -> models.RuntimeSession:
        connection = uuid4()
        monkeypatch.setattr(
            agent_control.agent_control_manager,
            "send_to_agent",
            AsyncMock(return_value=not offline),
        )
        agent = models.ManagedAgent(
            account_id=test_user.account_id,
            owner_user_id=test_user.id,
            agent_kind="claude_code",
            session_source_type="claude_code",
            session_source_id="example-host",
            display_name="Example host",
            lifecycle_updated_at=utcnow(),
            last_seen_at=utcnow(),
            control_connection_id=connection,
            control_last_heartbeat_at=None if offline else datetime.now(UTC),
        )
        db_session.add(agent)
        db_session.flush()
        crud_managed_agent_enrollment.create_for_agent(
            db_session,
            account_id=agent.account_id,
            agent_id=agent.id,
            created_by_user_id=test_user.id,
            enrollment_type="runtime_plugin_control",
            adapter_key="claude_code",
            validation_result={
                "control_channel_configured": True,
                "talk_connection_id": str(connection),
                "talk_capabilities": {
                    "followup_prompts": followups,
                    "start_directory": True,
                },
            },
            commit=False,
        )
        fields = {
            "title": "Release conductor",
            "session_source_type": "claude_code",
            "session_source_id": "example-host:native-1",
            "runtime_principal_type": "claude_code",
            "runtime_principal_id": "example-host",
            "control_owned": True,
            "start_directory": "/tmp/example",
            "turn_state": "your_turn",
            **values,
        }
        row = session(db_session, test_user, **fields)
        agent.runtime_session_id = row.id
        db_session.flush()
        return row

    return build


@pytest.mark.parametrize(
    "state,values,queued,hooks",
    [
        ("idle", {}, False, False),
        ("mid-turn", {"turn_state": "working"}, True, False),
        (
            "mid-turn, older sidecar",
            {"turn_state": "working", "followups": False},
            True,
            False,
        ),
        ("offline", {"offline": True}, True, False),
        ("terminal", {"control_owned": False, "turn_state": "working"}, True, True),
        ("ended", {"ended_at": utcnow()}, False, False),
    ],
)
def test_an_answer_is_a_prompt_where_an_agent_takes_prompts(
    db_session: Session,
    client: TestClient,
    add: Callable[..., Worker],
    sidecar: Callable[..., models.RuntimeSession],
    state: str,
    values: dict[str, Any],
    queued: bool,
    hooks: bool,
) -> None:
    """An answer is a follow-up: also mid-turn it is a prompt, never a note."""
    from preloop.models.crud.agent_control_command import is_hook_prompt

    host = sidecar(**values)
    worker = add("needs_owner", under=host, alias="docs")
    row = items(client)[key(worker[0])]
    way = row["evidence"]["answer_delivery"]
    assert (way["mode"], way["queued"]) == ("prompt", queued)

    response = answer(client, worker)
    assert response.status_code == 200, response.text
    receipt = response.json()
    assert receipt["delivered_to"]["session_id"] == str(host.id)
    assert (receipt["delivery"], receipt["queued"]) == ("prompt", queued)
    [sent] = db_session.query(models.AgentControlCommand).all()
    # Terminal hooks read a prompt from a flagged note row.
    assert sent.kind == ("note" if hooks else "command")
    assert is_hook_prompt(sent) is hooks
    text = sent.body or sent.envelope["payload"]["text"]
    assert text.startswith('Answer for worker "docs"')
    assert text.endswith("My answer: Use main")
    assert items(client) == {}
    [decided] = items(client, state="decided").values()
    assert decided["evidence"]["comment"] == "Use main"
    assert decided["evidence"]["answer_to"]["name"] == "Release conductor"
    again = answer(client, worker)
    assert again.status_code == 200 and again.json() == receipt
    assert db_session.query(models.AgentControlCommand).count() == 1


def test_a_failure_cannot_be_answered(
    client: TestClient, db_session: Session, add: Callable[..., Worker]
) -> None:
    """A failure waits in the Inbox too, but it asked nothing."""
    worker = add("failed")
    before = items(client)
    assert answer(client, worker).status_code == 409
    assert db_session.query(models.AgentControlCommand).count() == 0
    assert items(client) == before and set(before) == {key(worker[0])}
    assert items(client, state="decided") == {}


@pytest.mark.parametrize("hidden_by", ["owner", "private"])
def test_hidden_rows_do_not_use_up_the_limit(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    add: Callable[..., Worker],
    monkeypatch: pytest.MonkeyPatch,
    hidden_by: str,
) -> None:
    """Newer rows the person may not see neither displace nor hide theirs."""
    monkeypatch.setattr(worker_inbox, "ROW_LIMIT", 2)
    now = utcnow()
    mine, _ = add("failed", created_at=now - timedelta(hours=1))
    other = session(db_session, test_user)
    for minute in range(7):
        add("failed", under=other, created_at=now - timedelta(minutes=minute))
    if hidden_by == "private":
        monkeypatch.setattr(
            session_supervision,
            "_private_among",
            lambda _db, _account, ids: {other.id} & set(ids),
        )
    else:
        monkeypatch.setattr(
            "preloop.services.member_scope.own_work_user_id", lambda *_: test_user.id
        )
        monkeypatch.setattr(
            session_supervision,
            "owned_sessions",
            lambda *_: {mine.runtime_session_id, mine.parent_session_id},
        )
    assert set(items(client)) == {key(mine)}
    counts = client.get(COUNT).json()
    assert counts["by_kind"]["failures"] == 1 and counts["partial"] is False
    # Past the last batch the count admits that it is not complete.
    monkeypatch.setattr(worker_inbox, "MAX_BATCHES", 1)
    assert client.get(COUNT).json()["partial"] is True


def test_reading_answers_is_bounded(
    db_session: Session, test_user: models.User, add: Callable[..., Worker]
) -> None:
    """Old answers do not make a page or a period read more."""
    from preloop.models.crud import crud_attention_dismissal

    asked = [add("needs_owner") for _ in range(4)]
    for days, (spawn, outcome) in enumerate(asked):
        row = crud_attention_dismissal.upsert(
            db_session,
            account_id=test_user.account_id,
            item_id=key(spawn),
            fingerprint=f"answer:{outcome.id}:note-{days}",
            reason="fixed",
        )
        row.created_at = utcnow() - timedelta(days=days)
    db_session.flush()

    def read(**bounds: Any) -> list[str]:
        account = str(test_user.account_id)
        return list(session_supervision.worker_answers(db_session, account, **bounds))

    ids = [key(spawn) for spawn, _ in asked]
    assert read() == ids
    assert read(item_ids=ids[2:3]) == ids[2:3]
    assert read(item_ids=[]) == []
    assert read(since=utcnow() - timedelta(hours=30)) == ids[:2]
    assert read(limit=3) == ids[:3]


def test_an_answer_without_a_managed_agent_is_a_note(
    client: TestClient, add: Callable[..., Worker]
) -> None:
    """Without an agent that takes prompts the receipt says it is a note."""
    worker = add("needs_owner")
    way = items(client)[key(worker[0])]["evidence"]["answer_delivery"]
    assert way["mode"] == "note" and way["queued"] is False
    receipt = answer(client, worker).json()
    assert (receipt["delivery"], receipt["queued"]) == ("note", False)
    assert receipt["reason"] == way["reason"]
    assert receipt["reason"]


def test_a_refused_prompt_leaves_the_question_waiting(
    client: TestClient,
    db_session: Session,
    add: Callable[..., Worker],
    sidecar: Callable[..., models.RuntimeSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The checks of the prompt route apply, and a refusal hides nothing."""
    from fastapi import HTTPException

    from preloop.api.endpoints import agent_control

    def refuse(*_: Any) -> None:
        raise HTTPException(409, "Another person controls this session")

    worker = add("needs_owner", under=sidecar())
    with monkeypatch.context() as patch:
        patch.setattr(agent_control, "_check_controller", refuse)
        assert answer(client, worker).status_code == 409
    assert db_session.query(models.AgentControlCommand).count() == 0
    assert set(items(client)) == {key(worker[0])}
    assert answer(client, worker).status_code == 200


def test_a_question_is_answered_once_while_an_answer_is_sent(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    add: Callable[..., Worker],
) -> None:
    """The claim blocks a second answer, and does not outlive a crash."""
    from preloop.models.crud import crud_attention_dismissal

    worker = add("needs_owner")
    claim = crud_attention_dismissal.upsert(
        db_session,
        account_id=test_user.account_id,
        item_id=key(worker[0]),
        fingerprint=f"answer:{worker[1].id}:sending",
        reason="fixed",
    )
    assert items(client) == {} and items(client, state="decided") == {}
    assert answer(client, worker).status_code == 409
    claim.created_at = utcnow() - timedelta(minutes=2)
    db_session.flush()
    assert set(items(client)) == {key(worker[0])}
    assert answer(client, worker).status_code == 200


def test_the_text_for_a_parent_quotes_the_worker_safely() -> None:
    """The apps compose the same text, so its form is fixed here."""
    spawn = models.SessionSpawn(id=uuid4(), alias=' docs\n"x" ' + "a" * 90)
    long = 'Pick  "main"\n\nor\tnot? '
    outcome = models.SessionOutcome(question=long + "b" * 300)
    alias = ("docs 'x' " + "a" * 90)[:80]
    question = ("Pick 'main' or not? " + "b" * 300)[:300]
    assert worker_inbox.answer_text(spawn, outcome, "parent", "Use main") == (
        f'Answer for worker "{alias}" ({spawn.id}).\n\n'
        f"Quoted from the worker's report, not written by me: "
        f'"{question}…"\n\n'
        "My answer: Use main"
    )
    spawn.alias, outcome.question = "  ", "b" * 300
    assert worker_inbox.answer_text(spawn, outcome, "parent", "Yes") == (
        f"Answer for a worker ({spawn.id}).\n\n"
        f"Quoted from the worker's report, not written by me: "
        f'"{"b" * 300}"\n\n'
        "My answer: Yes"
    )


def test_an_answer_goes_to_a_worker_that_still_runs(
    db_session: Session,
    client: TestClient,
    test_user: models.User,
    add: Callable[..., Worker],
) -> None:
    """A live worker reads its own answer."""
    worker = add("needs_owner", running=True)
    row = items(client)[key(worker[0])]
    assert row["evidence"]["answer_to"]["kind"] == "worker"
    receipt = answer(client, worker).json()
    assert receipt["delivered_to"]["kind"] == "worker"
    [note] = crud_agent_control_command.list_notes(
        db_session,
        account_id=test_user.account_id,
        runtime_session_id=worker[0].runtime_session_id,
    )
    assert note.body == "Use main"


@pytest.mark.parametrize("lost", ["expired", "undeliverable", "late"])
def test_an_answer_that_never_arrived_brings_the_question_back(
    db_session: Session,
    client: TestClient,
    test_user: models.User,
    add: Callable[..., Worker],
    parent: models.RuntimeSession,
    lost: str,
) -> None:
    """The queue follows the delivery, not the click."""
    worker = add("needs_owner")
    assert answer(client, worker, "Use main").status_code == 200
    [note] = crud_agent_control_command.list_notes(
        db_session, account_id=test_user.account_id, runtime_session_id=parent.id
    )
    if lost == "late":
        note.expires_at = datetime.now(UTC) - timedelta(minutes=1)
    else:
        note.status = lost
    db_session.flush()
    row = items(client)[key(worker[0])]
    undelivered = row["evidence"]["undelivered_answer"]
    assert undelivered["text"] == "Use main"
    assert undelivered["state"] == ("expired" if lost == "late" else lost)
    assert items(client, state="decided") == {}
    assert answer(client, worker, "Use main again").status_code == 200
    assert items(client) == {}


def test_a_question_nobody_can_read_an_answer_to_says_so(
    db_session: Session,
    client: TestClient,
    add: Callable[..., Worker],
    parent: models.RuntimeSession,
) -> None:
    """With nobody to resume or start, the row says the answer is only kept."""
    worker = add("needs_owner")
    parent.ended_at = utcnow()
    db_session.flush()
    row = items(client)[key(worker[0])]
    plan = row["if_decided"]
    assert plan["action"] == "hold"
    assert plan["reason"].startswith("No managed agent runs this session")
    assert "if it is resumed" in plan["reason"]
    assert [step["action"] for step in plan["alternatives"]] == ["hold"]
    assert row["evidence"]["can_answer"] is True
    assert row["evidence"]["answer_delivery"] == {
        "mode": "note",
        "queued": False,
        "reason": plan["reason"],
    }
    kept = answer(client, worker)
    assert kept.status_code == 200, kept.text
    receipt = kept.json()
    assert (receipt["delivery"], receipt["queued"]) == ("note", False)
    assert receipt["continuation"]["action"] == "hold"
    assert receipt["continuation"]["until"]
    assert receipt["reason"] == plan["reason"]
    assert key(worker[0]) not in items(client)


def test_a_stale_question_is_not_answered(
    db_session: Session, client: TestClient, add: Callable[..., Worker]
) -> None:
    """An answer names the declaration it was written for."""
    spawn, first = add("needs_owner")
    session_supervision.append_outcome(
        db_session,
        spawn.id,
        declared_by="parent",
        state="needs_owner",
        question="Which tag?",
        pull_requests=[],
    )
    assert answer(client, (spawn, first)).status_code == 409
    assert client.post(
        f"{INBOX}/workers/{spawn.id}/answer",
        json={"answer": "   ", "outcome_id": str(uuid4())},
    ).status_code in (409, 422)
    assert items(client)[key(spawn)]["evidence"]["question"] == "Which tag?"


def test_an_agent_cannot_answer_for_a_person(
    client: TestClient, add: Callable[..., Worker], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A run's own credential reads the question and may not answer it."""
    worker = add("needs_owner")
    monkeypatch.setattr(api, "is_managed_execution_credential", lambda _: True)
    assert items(client)[key(worker[0])]["evidence"]["can_answer"] is False
    assert answer(client, worker).status_code == 403


def test_a_handled_failure_leaves_until_it_is_restored_or_changes(
    db_session: Session,
    client: TestClient,
    test_user: models.User,
    add: Callable[..., Worker],
) -> None:
    """Handled works like a dismissed flow failure, for this worker only."""
    spawn, _ = add("failed")
    other, _ = add("failed")
    row = items(client)[key(spawn)]
    url = DISMISS + key(spawn)
    body = {"fingerprint": row["fingerprint"], "reason": "fixed"}
    assert client.put(url, json=body).status_code == 200
    assert set(items(client)) == {key(other)}
    [hidden] = client.get(INBOX + "/dismissed").json()["items"]
    assert hidden["id"] == key(spawn)
    node = client.get(f"{RESULTS}/spawns/{spawn.id}").json()
    assert node["inbox_item_id"] is None
    assert client.delete(url).status_code == 204
    assert set(items(client)) == {key(spawn), key(other)}
    assert client.put(url, json=body).status_code == 200
    session_supervision.append_outcome(
        db_session,
        spawn.id,
        declared_by="parent",
        state="failed",
        summary="Another reason",
        pull_requests=[],
    )
    assert key(spawn) in items(client)
    crud_attention_dismissal.delete_by_item(
        db_session, account_id=test_user.account_id, item_id=key(spawn)
    )
    node = client.get(f"{RESULTS}/spawns/{spawn.id}").json()
    assert UUID(node["spawn_id"]) == spawn.id
    assert node["inbox_item_id"] == key(spawn)
