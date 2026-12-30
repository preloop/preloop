"""A question to the agent does not wait behind workspaces nobody uses.

Local PostgreSQL and the real admission. Runs are synthetic: a workspace that was
asked to stop frees its slot when the test says that its container is gone.
"""

from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from preloop.api.endpoints import agent_panel
from preloop.api.endpoints import flow_conversations as conversations
from preloop.models import models
from preloop.models.crud import (
    agent_slots,
    crud_flow_execution,
    crud_user,
)
from preloop.models.crud import flow_conversation as threads
from preloop.services import flow_conversations, flow_execution_runner
from preloop.services.execution_concurrency import (
    ACCOUNT_CAP_NAK_DELAY_SECONDS,
    QUESTION_NAK_DELAY_SECONDS,
)
from sqlalchemy.orm import Session

from tests.services.agent_acting_support import _flow
from tests.services.agent_test_support import (  # noqa: F401 - fixture import
    Fixture,
    rig,
)
from tests.services.test_agent_workspace import (  # noqa: F401 - fixture import
    START,
    prepare,
    ready,
    row_of,
    send,
    update,
)

CAP = 5


def run_of(fx: Fixture, row: models.FlowConversation) -> models.FlowExecution:
    """Read the run behind a conversation."""
    run = crud_flow_execution.get(fx.db, id=row.execution_id)
    assert run
    return run


def queue(fx: Fixture, row: models.FlowConversation) -> models.FlowConversation:
    """Leave a run as dispatch does, before any worker has seen it."""
    run = run_of(fx, row)
    run.status, run.queued_reason = "PENDING", None
    run.orchestrator_worker_id = run.orchestrator_heartbeat_at = None
    run.launch_requested_at = run.agent_session_reference = None
    fx.db.commit()
    return row


def ask(fx: Fixture, message: str = "Which agents run here?") -> Any:
    """Send the first message of a new conversation, which a worker will find."""
    result = send(fx, None, message=message)
    assert result.status_code == 200, result.text
    return queue(fx, row_of(fx, result.json()["id"]))


def claim(fx: Fixture, row: models.FlowConversation) -> bool:
    """Try to admit the run as a worker does, and start its container."""
    claimed = crud_flow_execution.claim_execution(
        fx.db, execution_id=row.execution_id, worker_id="worker-1", account_cap=CAP
    )
    if claimed is None:
        return False
    claimed.status, claimed.agent_session_reference = "RUNNING", f"job/{uuid4()}"
    fx.db.commit()
    return True


def answer(fx: Fixture, row: models.FlowConversation) -> None:
    """Finish the open turn."""
    update(fx, row, answer="Two agents run here.", finished=True)


def answered(fx: Fixture) -> models.FlowConversation:
    """Open a conversation, admit it and answer it."""
    row = ask(fx)
    assert claim(fx, row)
    answer(fx, row)
    return row


def told_to_stop(fx: Fixture, row: models.FlowConversation) -> bool:
    """Ask as the container does twice a second."""
    return bool(conversations.runtime_poll(row=row, db=fx.db)["stop"])


def gone(fx: Fixture, row: models.FlowConversation) -> None:
    """The container saved its work and exited."""
    run = run_of(fx, row)
    run.status, run.agent_session_reference = "SUCCEEDED", None
    run.orchestrator_worker_id = None
    fx.db.commit()


def fill(fx: Fixture, count: int) -> list[models.FlowExecution]:
    """Run ordinary flows."""
    flow = _flow(fx)
    runs = [
        models.FlowExecution(
            flow_id=flow.id, status="RUNNING", agent_session_reference=f"job/{uuid4()}"
        )
        for _ in range(count)
    ]
    fx.db.add_all(runs)
    fx.db.commit()
    return runs


def test_ten_questions_in_a_row_wait_for_no_slot(
    ready: Fixture,  # noqa: F811
) -> None:
    """Every one is admitted at its first try, twice as many as may run."""
    rows: list[models.FlowConversation] = []
    for _ in range(2 * CAP):
        row = ask(ready)
        assert claim(ready, row), f"question {len(rows) + 1} waited"
        for other in rows:
            if run_of(ready, other).status == "RUNNING" and told_to_stop(ready, other):
                gone(ready, other)
        answer(ready, row)
        rows.append(row)
    # The latest stay open. The oldest closed first and can be continued.
    running = [run_of(ready, row).status == "RUNNING" for row in rows]
    assert running == [False] * 6 + [True] * 4
    first = rows[0]
    flow_conversations.reconcile(ready.db, first)
    assert (first.state, first.end_requested) == ("stopped", False)
    assert threads.restartable(first)
    assert threads.messages(ready.db, first.id)[0].answer == "Two agents run here."
    again = ready.client.post(
        f"{START}/{first.id}/messages",
        json={
            "model_id": str(ready.model.id),
            "request_id": str(uuid4()),
            "message": "And which of them failed?",
        },
    )
    assert again.status_code == 200, again.text
    assert (first.state, first.turns) == ("starting", 2)
    assert claim(ready, queue(ready, first))


def test_a_question_at_the_limit_frees_the_oldest_idle_workspace(
    ready: Fixture,  # noqa: F811
) -> None:
    """It asks once, says why, and starts when that container is gone."""
    first, second = answered(ready), answered(ready)
    fill(ready, CAP - 2)
    row = ask(ready)
    assert not claim(ready, row)
    assert told_to_stop(ready, first) and not told_to_stop(ready, second)
    assert (first.stop_reason, first.notice) == (
        agent_slots.YIELDED,
        agent_slots.YIELDED_NOTICE,
    )
    # Asking again while it closes takes no second one.
    assert not claim(ready, row)
    assert not told_to_stop(ready, second)
    gone(ready, first)
    assert claim(ready, row)


def test_a_stuck_container_does_not_hold_up_the_question(
    ready: Fixture,  # noqa: F811
) -> None:
    """After half a minute another idle workspace is asked."""
    first, second = answered(ready), answered(ready)
    fill(ready, CAP - 2)
    row = ask(ready)
    assert not claim(ready, row)
    first.idle_deadline = datetime.now(UTC) - timedelta(
        seconds=agent_slots.CLOSING_SECONDS + 1
    )
    ready.db.commit()
    assert not claim(ready, row)
    assert told_to_stop(ready, second)


def test_two_waiting_questions_free_two_workspaces(
    ready: Fixture,  # noqa: F811
) -> None:
    """Each question gets its own slot."""
    idle = [answered(ready) for _ in range(3)]
    fill(ready, CAP - 3)
    assert [claim(ready, ask(ready)) for _ in range(2)] == [False, False]
    assert [told_to_stop(ready, row) for row in idle] == [True, True, False]


def test_an_unused_workspace_goes_first(ready: Fixture) -> None:  # noqa: F811
    """Nobody has written in it, so nothing at all is lost."""
    talked = answered(ready)
    unused = row_of(ready, prepare(ready))
    run_of(ready, unused).agent_session_reference = "job/unused"
    fill(ready, CAP - 2)
    assert not claim(ready, ask(ready))
    assert told_to_stop(ready, unused) and unused.state == "ended"
    assert not told_to_stop(ready, talked)


@pytest.mark.parametrize("kind", ["hold", "plan", "working", "ended"])
def test_what_somebody_needs_is_never_stopped(
    ready: Fixture,  # noqa: F811
    kind: str,
) -> None:
    """An open review needs its live run, and an open turn its container."""
    row = ask(ready)
    assert claim(ready, row)
    if kind != "working":
        answer(ready, row)
    shared: dict[str, Any] = {
        "account_id": row.account_id,
        "user_id": row.owner_user_id,
        "digest": "d",
        "expires_at": datetime.now(UTC) + timedelta(minutes=5),
    }
    if kind == "hold":
        ready.db.add(
            models.AgentHold(
                **shared,
                request_id=uuid4(),
                revision="1",
                status="held",
                payload={"agent_id": "preloop_agent", "conversation_id": str(row.id)},
                receipts=[],
            )
        )
    elif kind == "plan":
        ready.db.add(
            models.ActionPlan(
                **shared,
                conversation_id=row.id,
                payload={},
                status="preview",
                result={},
            )
        )
    elif kind == "ended":
        row.end_requested, row.stop_reason = True, "ended"
    ready.db.commit()
    before = (row.state, row.stop_reason, row.idle_deadline)
    flows = fill(ready, CAP - 1)
    assert not claim(ready, ask(ready))
    ready.db.refresh(row)
    assert (row.state, row.stop_reason, row.idle_deadline) == before
    assert {run.status for run in flows} == {"RUNNING"}
    assert not any(run.stop_requested_at for run in flows)


def test_a_flow_never_stops_a_conversation(ready: Fixture) -> None:  # noqa: F811
    """The queue of ordinary runs is what it was, and so is their admission."""
    idle = answered(ready)
    last, waiting = fill(ready, CAP)[-2:]
    for run in (last, waiting):
        run.status, run.agent_session_reference = "PENDING", None
    ready.db.commit()

    def admit(run: models.FlowExecution) -> bool:
        return bool(
            crud_flow_execution.claim_execution(
                ready.db, execution_id=run.id, worker_id="worker-1", account_cap=CAP
            )
        )

    assert (admit(last), admit(waiting)) == (True, False)
    assert not told_to_stop(ready, idle)


def test_another_accounts_conversation_is_not_touched(
    ready: Fixture,  # noqa: F811
) -> None:
    """Only runs of this account's own agent are looked at."""
    row = answered(ready)
    assert [slot.thread.id for slot in agent_slots.live(ready.db, row.flow_id)] == [
        row.id
    ]
    assert agent_slots.live(ready.db, uuid4()) == []


def test_ending_a_conversation_counts_as_its_slot_closing(
    ready: Fixture,  # noqa: F811
) -> None:
    """The person ended one to make room, so no second one is taken."""
    first, second = answered(ready), answered(ready)
    fill(ready, CAP - 2)
    path = f"{START}/{second.id}/end"
    assert ready.client.post(path).status_code == 200
    assert not claim(ready, ask(ready))
    assert not told_to_stop(ready, first)
    assert second.stop_reason == "ended"


@pytest.mark.asyncio
@pytest.mark.parametrize("question", [True, False])
async def test_a_question_asks_again_sooner_than_a_flow(
    ready: Fixture,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    question: bool,
) -> None:
    """The slot it needs is being freed. A flow keeps its interval."""
    answered(ready)
    runs = fill(ready, CAP)
    if question:
        run_id = ask(ready).execution_id
    else:
        run_id, runs[0].status = runs[0].id, "PENDING"
        runs[0].agent_session_reference = None
        ready.db.commit()
    monkeypatch.setattr(
        "preloop.services.execution_concurrency.account_running_cap", lambda _: CAP
    )
    nak = AsyncMock()
    result = await flow_execution_runner.claim_and_run_execution(
        str(run_id),
        session_factory=lambda: Session(
            bind=ready.db.connection(), join_transaction_mode="create_savepoint"
        ),
        nak=nak,
    )
    delay = QUESTION_NAK_DELAY_SECONDS if question else ACCOUNT_CAP_NAK_DELAY_SECONDS
    assert result["status"] == "account_cap_queued"
    assert result["retry_seconds"] == delay
    nak.assert_awaited_once_with(delay)


def _waiting(fx: Fixture, row: models.FlowConversation) -> Any:
    """Read the step as the panel does."""
    turns = threads.messages(fx.db, row.id)
    return agent_panel._progress(fx.db, fx.user, row, turns)


def test_a_wait_says_what_holds_the_workspaces(
    ready: Fixture,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The person's own conversations by their words, flows by their number."""
    busy = [ask(ready, f"Question {n}: which agents run?") for n in range(3)]
    busy[0].created_at = datetime(2026, 1, 1)
    assert all(claim(ready, row) for row in busy)
    fill(ready, CAP - 3)
    row = ask(ready)
    assert not claim(ready, row)
    step = _waiting(ready, row)
    assert step.phase == "queued"
    assert step.label == (
        "Waiting for a free workspace: 2 flow runs are in progress and "
        "3 of your conversations are open"
    )
    assert (step.oldest.conversation_id, step.oldest.state) == (busy[0].id, "answering")
    assert step.oldest.title == "Question 0: which agents run?"
    # A flow this person may not see is work, without a number.
    monkeypatch.setattr(agent_panel, "filter_viewable", lambda *args: [])
    label = _waiting(ready, row).label
    assert "flow" not in label
    assert label.endswith("open and other work is running in this account")


def test_a_wait_never_names_another_persons_conversation(
    ready: Fixture,  # noqa: F811
) -> None:
    """Neither the words, nor the number, nor a way to end it."""
    other = ask(ready, "A private question")
    assert claim(ready, other)
    colleague = crud_user.create(
        ready.db,
        obj_in={
            "username": f"colleague-{uuid4().hex[:8]}",
            "email": f"{uuid4().hex[:8]}@example.com",
            "account_id": ready.user.account_id,
            "hashed_password": "x",
        },
    )
    other.owner_user_id = colleague.id
    ready.db.commit()
    fill(ready, CAP - 1)
    row = ask(ready)
    assert not claim(ready, row)
    step = _waiting(ready, row)
    assert step.oldest is None
    assert "conversation" not in step.label and "private" not in step.label
    assert step.label.endswith("and other work is running in this account")


def test_a_wait_for_a_closing_workspace_offers_nothing_to_end(
    ready: Fixture,  # noqa: F811
) -> None:
    """The slot is on its way, so there is nothing to decide."""
    answered(ready)
    fill(ready, CAP - 1)
    row = ask(ready)
    assert not claim(ready, row)
    step = _waiting(ready, row)
    assert step.label.startswith("Another workspace is closing.")
    assert step.oldest is None


def test_an_open_review_is_named_before_its_conversation_is_ended(
    ready: Fixture,  # noqa: F811
) -> None:
    """Ending it cancels the change, so the person has to know."""
    row = answered(ready)
    ready.db.add(
        models.AgentHold(
            account_id=row.account_id,
            user_id=row.owner_user_id,
            request_id=uuid4(),
            digest="d",
            revision="1",
            expires_at=datetime.now(UTC) + timedelta(minutes=5),
            status="held",
            payload={"agent_id": "preloop_agent", "conversation_id": str(row.id)},
            receipts=[],
        )
    )
    ready.db.commit()
    fill(ready, CAP - 1)
    waiting = ask(ready)
    assert not claim(ready, waiting)
    step = _waiting(ready, waiting)
    assert (step.oldest.conversation_id, step.oldest.state) == (row.id, "review")
