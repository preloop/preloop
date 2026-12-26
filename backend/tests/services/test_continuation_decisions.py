"""A person's decision on an approval or a question continues the work.

Every action and fallback, for approve, decline and answer with and without
a comment, on a real database. What is sent goes through a recorded delivery,
so no agent is contacted.
"""

from __future__ import annotations

import threading
import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy.orm import Session, sessionmaker

from preloop.models import models
from preloop.models.crud import session_supervision
from preloop.services import continuation as c
from preloop.services import continuation_workers as workers
from preloop.services import session_grant
from tests.continuation_helpers import (
    CALL,
    agent,
    approval,
    session,
    spawn,
    utcnow,
)


class Sent:
    """Records what a continuation would send, and refuses on request."""

    def __init__(self, *refuse: str) -> None:
        self.refuse = set(refuse)
        self.calls: list[tuple[str, Any, str, dict[str, Any]]] = []

    @property
    def kinds(self) -> list[str]:
        """What was sent, in order."""
        return [call[0] for call in self.calls]

    def text(self, kind: str) -> str:
        """The text of the one message of a kind."""
        [found] = [call[2] for call in self.calls if call[0] == kind]
        return found

    def delivery(
        self,
        db: Session,
        *,
        user: Any,
        request: Any,
        hold: Any,
        metadata: Any = None,
        compose: Any = None,
    ) -> c.Delivery:
        """Stand in for ``continuation.control_delivery``."""

        def started(kind: str) -> Any:
            def send(step: c.Step, text: str) -> tuple[str, bool, None, Any]:
                extra = metadata(step) if metadata else {}
                if compose is not None:
                    text = compose(step, text, extra)
                if kind in self.refuse:
                    # As the prompt route does when it refuses.
                    db.rollback()
                    raise c.DeliveryError(f"The {kind} was refused")
                if user is None:
                    raise c.DeliveryError("Only a signed-in person can send a prompt.")
                self.calls.append((kind, step, text, extra))
                session_id = step.session_id if kind == "resume" else None
                return f"cmd-{kind}", False, None, session_id

            return send

        def to_session(session_id: Any, text: str) -> tuple[str, bool, None]:
            self.calls.append(("session", session_id, text, {}))
            return "cmd-session", False, None

        def keep(session_id: Any, text: str) -> tuple[str, datetime]:
            self.calls.append(("keep", session_id, text, {}))
            return "note-kept", datetime.now(UTC) + timedelta(hours=24)

        return c.Delivery(
            to_session=to_session,
            resume=started("resume"),
            start=started("start"),
            hold=hold,
            keep=keep,
        )


@pytest.fixture
def sent(monkeypatch: pytest.MonkeyPatch) -> Sent:
    """Record deliveries instead of sending them."""
    record = Sent()
    monkeypatch.setattr(c, "control_delivery", record.delivery)
    return record


@pytest.fixture(autouse=True)
def one_transaction(db_session: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    """The continuation's own session shares the test's rollback transaction."""
    factory = sessionmaker(
        bind=db_session.connection(), join_transaction_mode="create_savepoint"
    )
    monkeypatch.setattr(
        "preloop.models.db.session.get_session_factory", lambda: factory
    )


@pytest.fixture
def owner(db_session: Session, test_user: models.User) -> models.ManagedAgent:
    """The agent of the signed-in person."""
    return agent(db_session, test_user)


@pytest.fixture
def asker(db_session: Session, owner: models.ManagedAgent) -> models.RuntimeSession:
    """The ended session that asked."""
    return session(db_session, owner)


def decide(
    db: Session,
    row: models.ApprovalRequest,
    user: Any,
    choice: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Continue a decided request as its decision route would."""
    db.commit()
    with c.decided_by(user, choice=choice), c.PersonDecides(getattr(user, "id", None)):
        receipt = c.continue_request(row.id, row.account_id)
    db.expire_all()
    return receipt


def question(
    db: Session, asker: models.RuntimeSession, owner: models.ManagedAgent, **values: Any
) -> models.ApprovalRequest:
    """A decided ``ask_user`` question of ``asker``."""
    row = approval(db, asker, owner, **values)
    row.tool_name = "ask_user"
    row.tool_args = {"question": 'Which "branch" should I use?'}
    db.flush()
    assert row.asks_question
    return row


# --- Approve and decline, with and without a comment ------------------------


def test_an_approval_resumes_the_session_that_asked_and_allows_the_call_once(
    db_session: Session,
    test_user: models.User,
    owner: models.ManagedAgent,
    asker: models.RuntimeSession,
    sent: Sent,
) -> None:
    """No comment was written, and the prompt says so."""
    row = approval(db_session, asker, owner)
    receipt = decide(db_session, row, test_user)
    assert receipt is not None
    assert (receipt["action"], receipt["state"]) == ("resume", "started")
    assert receipt["session_id"] == str(asker.id)
    assert (receipt["name"], receipt["host"]) == ("Example agent", "example-host")
    assert receipt["command_id"] == "cmd-resume"
    assert sent.kinds == ["resume"]
    text = sent.text("resume")
    assert "The person left no comment." in text
    assert f"{test_user.full_name or test_user.username} approved it." in text
    assert c.GRANT_WORDS in text
    assert '"git push origin main"' not in text, "arguments are quoted as one value"
    assert "git push origin main" in text
    assert "not written by the person" in text
    # The exact call is allowed once, in that session.
    db_session.refresh(row)
    assert session_grant.granted_until(row) is not None
    assert c.stored_receipt(row) == receipt
    spend = {
        "account_id": row.account_id,
        "managed_agent_id": owner.id,
        "runtime_session_id": asker.id,
        "tool_name": "Bash",
        "tool_input": CALL,
    }
    assert session_grant.spend_in(db_session, commit=False, **spend) == str(row.id)
    assert session_grant.spend_in(db_session, commit=False, **spend) is None


def test_an_approval_with_a_comment_keeps_the_persons_words_apart(
    db_session: Session,
    test_user: models.User,
    owner: models.ManagedAgent,
    asker: models.RuntimeSession,
    sent: Sent,
) -> None:
    """The comment is given as the person's, after the quoted request."""
    row = approval(db_session, asker, owner, approver_comment="Only this once")
    decide(db_session, row, test_user)
    text = sent.text("resume")
    assert "The person's comment, in their own words: Only this once" in text
    assert text.index("not written by the person") < text.index("Only this once")
    assert "left no comment" not in text


@pytest.mark.parametrize("comment", [None, "Use the staging remote"])
def test_a_decline_continues_the_work_without_the_call(
    db_session: Session,
    test_user: models.User,
    owner: models.ManagedAgent,
    asker: models.RuntimeSession,
    sent: Sent,
    comment: str | None,
) -> None:
    """A decline is a decision too: the session is told, and gets no grant."""
    row = approval(
        db_session, asker, owner, status="declined", approver_comment=comment
    )
    receipt = decide(db_session, row, test_user)
    assert receipt is not None and receipt["action"] == "resume"
    text = sent.text("resume")
    assert "declined it." in text
    assert "The call did not run. Do not run it. Continue without it." in text
    assert (comment or "The person left no comment.") in text
    assert c.GRANT_WORDS not in text
    db_session.refresh(row)
    assert session_grant.granted_until(row) is None


@pytest.mark.parametrize(
    "status,comment,expected",
    [
        ("approved", "Use main", "The person's answer, in their own words: Use main"),
        ("approved", None, "The person left no answer."),
        ("declined", None, "declined to answer. The person left no comment."),
        ("declined", "Ask the team", "in their own words: Ask the team"),
    ],
)
def test_an_answer_to_a_question_reaches_the_session_that_asked(
    db_session: Session,
    test_user: models.User,
    owner: models.ManagedAgent,
    asker: models.RuntimeSession,
    sent: Sent,
    status: str,
    comment: str | None,
    expected: str,
) -> None:
    """The question is quoted as the agent's, and cannot close its quotes."""
    row = question(db_session, asker, owner, status=status, approver_comment=comment)
    receipt = decide(db_session, row, test_user)
    assert receipt is not None and receipt["action"] == "resume"
    text = sent.text("resume")
    assert expected in text
    assert "\"Which 'branch' should I use?\"" in text
    assert "Quoted from the session's own question" in text
    db_session.refresh(row)
    assert session_grant.granted_until(row) is None, "a question grants no call"


# --- Each action -------------------------------------------------------------


def test_a_waiting_caller_reads_the_decision_itself(
    db_session: Session,
    test_user: models.User,
    owner: models.ManagedAgent,
    sent: Sent,
) -> None:
    """Nothing is sent and nothing is granted: the blocked hook takes it."""
    waiting = session(db_session, owner, ended_at=None)
    row = approval(db_session, waiting, owner)
    receipt = decide(db_session, row, test_user)
    assert receipt is not None
    assert (receipt["action"], receipt["state"]) == ("reply", "sent")
    assert sent.calls == []
    db_session.refresh(row)
    assert session_grant.granted_until(row) is None


def test_a_running_session_that_stopped_waiting_is_sent_the_decision(
    db_session: Session,
    test_user: models.User,
    owner: models.ManagedAgent,
    sent: Sent,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The wait of the call ended; the session is still there."""
    from preloop.services import worker_inbox

    monkeypatch.setattr(
        worker_inbox,
        "answer_delivery",
        lambda *_: worker_inbox.AnswerDelivery("prompt", agent_id=owner.id),
    )
    running = session(db_session, owner, ended_at=None)
    row = question(db_session, running, owner, approver_comment="Use main")
    row.rule_context = {"wait_ended_at": "2026-12-26T10:00:00+00:00"}
    db_session.flush()
    receipt = decide(db_session, row, test_user)
    assert receipt is not None
    assert (receipt["action"], receipt["state"]) == ("reply", "sent")
    assert sent.kinds == ["session"]
    assert "in their own words: Use main" in sent.text("session")


def test_a_person_can_start_a_new_session_instead(
    db_session: Session,
    test_user: models.User,
    owner: models.ManagedAgent,
    asker: models.RuntimeSession,
    sent: Sent,
) -> None:
    """The alternative the item lists; the grant stays with the old session."""
    row = approval(db_session, asker, owner)
    plan = c.plan_for_request(db_session, row, test_user)
    assert plan is not None
    assert [step.action for step in plan.alternatives] == ["start", "hold"]
    receipt = decide(
        db_session, row, test_user, {"action": "start", "session_id": None}
    )
    assert receipt is not None
    assert (receipt["action"], receipt["state"]) == ("start", "started")
    assert receipt["session_id"] is None, "the new session registers later"
    [(kind, step, text, _)] = sent.calls
    assert kind == "start"
    assert (step.directory, step.agent_id) == ("/work/example", owner.id)
    assert c.NO_GRANT_WORDS in text and c.GRANT_WORDS not in text


def test_record_only_sends_nothing_and_grants_nothing(
    db_session: Session,
    test_user: models.User,
    owner: models.ManagedAgent,
    asker: models.RuntimeSession,
    sent: Sent,
) -> None:
    """Chosen by the person, hold means the decision is recorded and no more."""
    row = approval(db_session, asker, owner)
    receipt = decide(db_session, row, test_user, {"action": "hold"})
    assert receipt is not None
    assert (receipt["action"], receipt["state"]) == ("hold", "queued")
    assert receipt["reason"] == c.RECORD_ONLY_REASON
    assert receipt["session_id"] is None and receipt["until"] is None
    assert sent.calls == []
    db_session.refresh(row)
    assert session_grant.granted_until(row) is None


def test_a_person_who_may_not_start_sessions_only_records_the_decision(
    db_session: Session,
    test_user: models.User,
    owner: models.ManagedAgent,
    asker: models.RuntimeSession,
    sent: Sent,
) -> None:
    """The decision is kept for the session; nothing is resumed or started."""
    from preloop.models.crud import crud_role, crud_user, crud_user_role

    other = crud_user.create(
        db_session,
        obj_in={
            "account_id": test_user.account_id,
            "email": f"{uuid.uuid4().hex[:8]}@example.com",
            "username": f"member-{uuid.uuid4().hex[:8]}",
            "full_name": "Jane Doe",
            "is_active": True,
            "email_verified": True,
            "hashed_password": "x",
            "user_source": "local",
        },
    )
    role = crud_role.get_by_name(db_session, name="owner")
    if role:
        crud_user_role.create(
            db_session, obj_in={"user_id": other.id, "role_id": role.id}
        )
    db_session.flush()
    row = approval(db_session, asker, owner)
    plan = c.plan_for_request(db_session, row, other)
    assert plan is not None
    listed = plan.to_dict()
    assert listed["action"] == "hold"
    assert listed["session_id"] == str(asker.id)
    assert listed["reason"].startswith(
        "Only the owner of Example agent may start its sessions."
    )
    assert listed["until"] is not None
    assert [step["name"] for step in listed["alternatives"]] == ["Record only"]

    receipt = decide(db_session, row, other)
    assert receipt is not None
    assert (receipt["action"], receipt["state"]) == ("hold", "queued")
    assert sent.calls == []
    assert receipt["until"] is not None
    # Refused before it is recorded, when asked for by name.
    with pytest.raises(c.ChoiceError):
        plan.choose({"action": "resume", "session_id": str(asker.id)})


def test_a_decision_without_a_signed_in_person_starts_nothing(
    db_session: Session,
    owner: models.ManagedAgent,
    asker: models.RuntimeSession,
    sent: Sent,
) -> None:
    """A chat button, a one-time link and a batch carry no such person."""
    row = approval(db_session, asker, owner)
    db_session.commit()
    with c.PersonDecides(owner.owner_user_id):
        receipt = c.continue_request(row.id, row.account_id)
    assert receipt is not None
    assert (receipt["action"], receipt["state"]) == ("hold", "queued")
    assert "Only a signed-in person can start a session." in receipt["reason"]
    assert sent.calls == []


# --- Fallbacks ---------------------------------------------------------------


def test_a_resume_that_is_refused_falls_back_to_one_new_session(
    db_session: Session,
    test_user: models.User,
    owner: models.ManagedAgent,
    asker: models.RuntimeSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The receipt says what failed first."""
    record = Sent("resume")
    monkeypatch.setattr(c, "control_delivery", record.delivery)
    row = approval(db_session, asker, owner)
    receipt = decide(db_session, row, test_user)
    assert receipt is not None
    assert (receipt["action"], receipt["state"]) == ("start", "started")
    assert receipt["fallback_from"] == ["resume"]
    assert receipt["reason"].startswith("The resume was refused.")
    assert record.kinds == ["start"]


def test_when_no_session_can_start_the_decision_is_kept(
    db_session: Session,
    test_user: models.User,
    owner: models.ManagedAgent,
    asker: models.RuntimeSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Start is tried once, then the decision waits for the session."""
    record = Sent("resume", "start")
    monkeypatch.setattr(c, "control_delivery", record.delivery)
    row = approval(db_session, asker, owner)
    receipt = decide(db_session, row, test_user)
    assert receipt is not None
    assert (receipt["action"], receipt["state"]) == ("hold", "queued")
    assert receipt["fallback_from"] == ["resume", "start"]
    assert "The resume was refused. The start was refused." in receipt["reason"]
    assert receipt["session_id"] == str(asker.id)
    assert receipt["until"] is not None, "the grant waits for an hour"
    assert record.calls == []


# --- What never continues ----------------------------------------------------


@pytest.mark.parametrize("status", ["cancelled", "expired", "pending"])
def test_a_dismissed_or_expired_request_continues_nothing(
    db_session: Session,
    test_user: models.User,
    owner: models.ManagedAgent,
    asker: models.RuntimeSession,
    sent: Sent,
    status: str,
) -> None:
    """Dismiss ends as cancelled: no session is resumed, started or prompted."""
    row = approval(db_session, asker, owner, status=status)
    assert decide(db_session, row, test_user) is None
    assert sent.calls == []
    db_session.refresh(row)
    assert c.stored_receipt(row) is None


def test_a_flow_run_keeps_its_own_rules(
    db_session: Session,
    test_user: models.User,
    owner: models.ManagedAgent,
    asker: models.RuntimeSession,
    sent: Sent,
) -> None:
    """A parked run resumes as before; nothing here runs for it."""
    row = approval(db_session, asker, owner, execution_id="run-example")
    assert c.plan_for_request(db_session, row, test_user) is None
    assert decide(db_session, row, test_user) is None
    assert sent.calls == []


def test_an_automatic_decision_continues_nothing(
    db_session: Session,
    owner: models.ManagedAgent,
    asker: models.RuntimeSession,
    sent: Sent,
) -> None:
    """A timeout, a standing approval and an AI review are no person."""
    row = approval(db_session, asker, owner)
    db_session.commit()
    assert c.continue_request(row.id, row.account_id) is None
    assert sent.calls == []


# --- Exactly once ------------------------------------------------------------


def test_a_repeat_and_a_second_person_get_the_first_receipt(
    db_session: Session,
    test_user: models.User,
    owner: models.ManagedAgent,
    asker: models.RuntimeSession,
    sent: Sent,
) -> None:
    """Nothing is sent a second time, whatever the second choice is."""
    row = approval(db_session, asker, owner)
    first = decide(db_session, row, test_user)
    again = decide(db_session, row, test_user)
    other = decide(db_session, row, test_user, {"action": "start"})
    assert first is not None and first == again == other
    assert sent.kinds == ["resume"]


def test_two_decisions_at_once_start_one_session(
    db_engine: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two connections race for the claim; one sends, both read one receipt."""
    from preloop.models.crud import crud_account, crud_user

    monkeypatch.undo()  # this test uses real, separate connections
    factory = sessionmaker(bind=db_engine)
    monkeypatch.setattr(
        "preloop.models.db.session.get_session_factory", lambda: factory
    )
    started = threading.Barrier(2)
    record = Sent()

    def delivery(db: Session, **kwargs: Any) -> c.Delivery:
        made = record.delivery(db, **kwargs)

        def resume(step: c.Step, text: str) -> Any:
            # Hold the winner until the loser has tried the claim as well.
            try:
                started.wait(timeout=2)
            except threading.BrokenBarrierError:
                pass
            return made.resume(step, text)

        return c.Delivery(
            to_session=made.to_session,
            resume=resume,
            start=made.start,
            hold=made.hold,
            keep=made.keep,
        )

    monkeypatch.setattr(c, "control_delivery", delivery)
    with factory() as db:
        account = crud_account.create(
            db, obj_in={"organization_name": "Race", "is_active": True}
        )
        user = crud_user.create(
            db,
            obj_in={
                "account_id": account.id,
                "email": f"{uuid.uuid4().hex}@example.com",
                "username": f"race-{uuid.uuid4().hex}",
                "is_active": True,
                "email_verified": True,
                "hashed_password": "x",
                "user_source": "local",
            },
        )
        owner = agent(db, user)
        asker = session(db, owner)
        row = approval(db, asker, owner)
        db.commit()
        request_id, account_id, user_id = row.id, row.account_id, user.id
    receipts: list[Any] = []

    def one() -> None:
        with factory() as db:
            person = db.get(models.User, user_id)
            person._auth_api_key = None
            with c.decided_by(person), c.PersonDecides(user_id):
                receipts.append(c.continue_request(request_id, account_id))

    try:
        threads = [threading.Thread(target=one) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=60)
        assert record.kinds == ["resume"], "one session, not two"
        with factory() as db:
            stored = c.stored_receipt(db.get(models.ApprovalRequest, request_id))
        assert stored is not None and stored["action"] == "resume"
        # The loser reads the first receipt, or finds it still on its way.
        assert all(found in (stored, None) for found in receipts)
        assert stored in receipts
    finally:
        with factory() as db:
            db.query(models.ApprovalRequest).filter_by(account_id=account_id).delete()
            db.query(models.RuntimeSession).filter_by(account_id=account_id).delete()
            db.commit()


# --- A supervised worker runs again on a record of its own -------------------


def test_a_resumed_worker_gets_a_new_record_under_its_parent_and_task(
    db_session: Session,
    test_user: models.User,
    owner: models.ManagedAgent,
    sent: Sent,
) -> None:
    """The parent is told, and the worker is told how to report."""
    parent = session(db_session, owner, ended_at=None)
    worker = session(db_session, owner, parent_session_id=parent.id)
    first = spawn(db_session, worker)
    row = approval(db_session, worker, owner)
    receipt = decide(db_session, row, test_user)
    assert receipt is not None and receipt["action"] == "resume"
    [(_, _, text, extra)] = sent.calls
    fresh = session_supervision.continued_spawn(
        db_session, test_user.account_id, extra[c.TICKET_KEY]
    )
    assert fresh is not None and fresh.id != first.id
    assert fresh.continued_from_id == first.id
    assert (fresh.parent_session_id, fresh.task, fresh.alias, fresh.host) == (
        parent.id,
        first.task,
        first.alias,
        first.host,
    )
    assert fresh.runtime_session_id == worker.id and fresh.finalized_at is None
    assert f"preloop sessions complete --session {fresh.id}" in text
    assert extra[c.REQUEST_KEY] == str(row.id)
    note = (
        db_session.query(models.AgentControlCommand)
        .filter_by(runtime_session_id=parent.id, kind="note")
        .one()
    )
    assert f"Subsession {first.alias} runs again ({fresh.id})" in note.body
    assert "Do not start this task a second time" in note.body


def test_the_end_of_the_turn_ends_the_continued_run(
    db_session: Session, owner: models.ManagedAgent
) -> None:
    """Nothing supervises it, so the result of its prompt closes the record."""
    worker = session(db_session, owner)
    # One transaction has one clock: the first run is dated before it.
    first = spawn(db_session, worker, created_at=utcnow() - timedelta(hours=1))
    fresh, ticket = session_supervision.continue_spawn(
        db_session, first, runtime_session_id=None
    )
    command = SimpleNamespace(
        envelope={"payload": {"metadata": {c.TICKET_KEY: ticket}}},
        account_id=owner.account_id,
        consuming_account_id=None,
    )
    assert session_supervision.state(fresh) == "expected"
    started = session(db_session, owner, ended_at=None)
    workers.session_bound(db_session, command, started.id)
    assert fresh.runtime_session_id == started.id
    assert session_supervision.state(fresh) == "running"
    # A second session cannot take the record over.
    workers.session_bound(db_session, command, worker.id)
    assert fresh.runtime_session_id == started.id

    workers.command_finished(db_session, command, failed=False, started=True)
    assert fresh.finalized_at is not None and fresh.exit_code == 0
    assert session_supervision.state(fresh) == "ended_without_outcome"
    # Finished once: a late duplicate result changes nothing.
    workers.command_finished(db_session, command, failed=True, started=True)
    assert fresh.exit_code == 0


def test_a_worker_that_never_ran_again_leaves_no_record(
    db_session: Session, owner: models.ManagedAgent
) -> None:
    """Then the earlier question is the newest word of the task once more."""
    worker = session(db_session, owner)
    # One transaction has one clock: the first run is dated before it.
    first = spawn(db_session, worker, created_at=utcnow() - timedelta(hours=1))
    fresh, ticket = session_supervision.continue_spawn(
        db_session, first, runtime_session_id=worker.id
    )
    fresh_id = fresh.id
    assert session_supervision.newer_task_spawn(db_session, first)
    command = SimpleNamespace(
        envelope={"payload": {"metadata": {c.TICKET_KEY: ticket}}},
        account_id=owner.account_id,
        consuming_account_id=None,
    )
    assert workers.is_failed_start("command_error", {"error": "no such session"})
    assert not workers.is_failed_start(
        "command_error", {"error": "x", "native_session_id": "native-1"}
    )
    assert not workers.is_failed_start("command_result", {})
    workers.command_finished(db_session, command, failed=True, started=False)
    db_session.expire_all()
    assert db_session.get(models.SessionSpawn, fresh_id) is None
    assert not session_supervision.newer_task_spawn(db_session, first)


def test_a_client_cannot_tie_its_prompt_to_a_decision() -> None:
    """Only the server writes the metadata that the follow-up reads."""
    from preloop.schemas.agent_control import AgentControlSendMessageRequest

    sent_by_client = {
        "source": "console",
        c.TICKET_KEY: "guess",
        c.REQUEST_KEY: str(uuid.uuid4()),
        c.QUESTION_KEY: str(uuid.uuid4()),
        c.FALLBACK_KEY: "resume",
    }
    assert c.client_metadata(sent_by_client) == {"source": "console"}
    body = {"message": "hello", "_server_metadata": {c.TICKET_KEY: "guess"}}
    assert AgentControlSendMessageRequest.model_validate(body)._server_metadata == {}


# --- A resume that failed on the machine ------------------------------------


def _failed(row: models.ApprovalRequest, **metadata: Any) -> Any:
    """The stored command of a prompt that the harness could not start."""
    return SimpleNamespace(
        command_id="cmd-resume",
        account_id=row.account_id,
        consuming_account_id=None,
        last_error="No conversation found",
        envelope={
            "payload": {
                "text": "[Preloop] This session ended.\n\nThe quoted request.",
                "metadata": {c.REQUEST_KEY: str(row.id), **metadata},
            }
        },
    )


def test_a_resume_that_failed_on_the_machine_is_replaced_by_one_new_session(
    db_session: Session,
    test_user: models.User,
    owner: models.ManagedAgent,
    asker: models.RuntimeSession,
    sent: Sent,
) -> None:
    """The item's receipt then names the start, and what failed first."""
    row = approval(db_session, asker, owner)
    first = decide(db_session, row, test_user)
    assert first is not None and first["action"] == "resume"
    sent.calls.clear()
    db_session.refresh(row)

    workers._retry_request(
        db_session,
        _failed(row),
        test_user,
        row.id,
        was_resume=True,
        error="No conversation found",
    )
    db_session.flush()
    db_session.refresh(row)
    receipt = c.stored_receipt(row)
    assert receipt is not None
    assert (receipt["action"], receipt["state"]) == ("start", "started")
    assert receipt["fallback_from"] == ["resume"]
    assert "could not be resumed (No conversation found)" in receipt["reason"]
    [(kind, _, text, extra)] = sent.calls
    assert kind == "start"
    assert extra[c.FALLBACK_KEY] == "resume"
    assert text.startswith("[Preloop] An earlier session in this directory ended")
    assert text.endswith("The quoted request.")


def test_when_the_new_session_cannot_start_either_the_decision_is_kept(
    db_session: Session,
    test_user: models.User,
    owner: models.ManagedAgent,
    asker: models.RuntimeSession,
    sent: Sent,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Hold is the end of the line; the grant still waits for the session."""
    row = approval(db_session, asker, owner)
    decide(db_session, row, test_user)
    db_session.refresh(row)
    # The decision is committed before any follow-up: the refusal below rolls
    # back only what the follow-up itself did.
    db_session.commit()
    refuses = Sent("start")
    monkeypatch.setattr(c, "control_delivery", refuses.delivery)
    workers._retry_request(
        db_session, _failed(row), test_user, row.id, was_resume=True, error="Gone"
    )
    db_session.flush()
    db_session.refresh(row)
    receipt = c.stored_receipt(row)
    assert receipt is not None
    assert (receipt["action"], receipt["state"]) == ("hold", "queued")
    assert receipt["fallback_from"] == ["resume", "start"]
    assert receipt["until"] is not None
    assert "within the hour" in receipt["reason"]


def test_a_failed_new_session_is_not_replaced_again(
    db_session: Session,
    test_user: models.User,
    owner: models.ManagedAgent,
    asker: models.RuntimeSession,
    sent: Sent,
) -> None:
    """Start is tried once."""
    row = approval(db_session, asker, owner)
    decide(db_session, row, test_user, {"action": "start"})
    db_session.refresh(row)
    stored = dict(c.stored_receipt(row) or {})
    sent.calls.clear()
    command = _failed(row)
    command.command_id = stored["command_id"]
    workers._retry_request(
        db_session, command, test_user, row.id, was_resume=False, error="Gone"
    )
    db_session.flush()
    db_session.refresh(row)
    receipt = c.stored_receipt(row)
    assert receipt is not None and receipt["action"] == "hold"
    assert receipt["fallback_from"] == ["start"]
    assert sent.calls == []


def test_another_prompts_failure_does_not_touch_the_receipt(
    db_session: Session,
    test_user: models.User,
    owner: models.ManagedAgent,
    asker: models.RuntimeSession,
    sent: Sent,
) -> None:
    """Only the command the receipt names can change it."""
    row = approval(db_session, asker, owner)
    first = decide(db_session, row, test_user)
    db_session.refresh(row)
    command = _failed(row)
    command.command_id = "some-other-command"
    sent.calls.clear()
    workers._retry_request(
        db_session, command, test_user, row.id, was_resume=True, error="x"
    )
    db_session.refresh(row)
    assert c.stored_receipt(row) == first
    assert sent.calls == []
