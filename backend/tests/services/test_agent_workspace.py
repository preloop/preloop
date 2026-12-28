"""A workspace started before the first Send: who gets one, and what it becomes.

Local PostgreSQL and the synthetic agent rig only. No container or model runs.
"""

import json
import threading
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from io import BytesIO
from pathlib import Path
from typing import Any
from unittest.mock import patch
from uuid import UUID, uuid4

import pytest
from preloop.agents import opencode_conversation as driver
from preloop.agents.conversation_runtime import MESSAGE_SLOT
from preloop.api.endpoints import flow_conversations as conversations
from preloop.config import settings
from preloop.models import models
from preloop.models.crud import (
    agent_settings,
    crud_api_key,
    crud_flow,
    crud_flow_execution,
)
from preloop.models.crud import flow_conversation as threads
from preloop.schemas.flow_conversation import RuntimeTurnUpdate
from preloop.services import (
    agent_openers,
    agent_request,
    agent_workspace,
    flow_conversations,
)
from preloop.services import builtin_conversation as agent
from preloop.services import builtin_management as management
from preloop.services.model_gateway_auth import ModelGatewayAuthContext
from preloop.services.model_gateway_budget_enforcer import reserve_agent_request

from tests.services.test_agent_acting import _change, _flow, _reader
from tests.services.test_agent_injection import (  # noqa: F401 - fixture import
    Fixture,
    deployment_pays,
    rig,
)

START = "/api/v1/agent/conversations"
# Words the reader looks at: they may allow something.
PAUSE = "Which agents could I pause?"
PREPARE = "/api/v1/agent/workspace"


@pytest.fixture
def ready(rig: Fixture) -> Fixture:  # noqa: F811 - fixture reuse
    """Enable the agent for the rig's account."""
    assert rig.save().status_code == 200
    return rig


def prepare(fx: Fixture, model_id: Any = None) -> str | None:
    """Ask for a workspace as the panel does."""
    result = fx.client.post(PREPARE, json={"model_id": str(model_id or fx.model.id)})
    assert result.status_code == 200, result.text
    return result.json()["workspace_id"]


def send(fx: Fixture, workspace: str | None, **changes: Any) -> Any:
    """Send the first message of a conversation."""
    body = {
        "model_id": str(fx.model.id),
        "request_id": str(uuid4()),
        "message": "Which agents run here?",
        "workspace_id": workspace,
        **changes,
    }
    return fx.client.post(START, json=body)


def row_of(fx: Fixture, identity: str | None) -> models.FlowConversation:
    """Read one stored row."""
    assert identity
    row = threads.get(fx.db, UUID(identity), fx.user.account_id)
    assert row
    return row


def test_unused_workspace_is_no_conversation(ready: Fixture) -> None:
    """It holds a container and nothing a person, a list or a counter can see."""
    row = row_of(ready, prepare(ready))
    assert (row.state, row.turns, row.broker_session) == (threads.WARM, 0, None)
    assert threads.messages(ready.db, row.id) == []
    assert ready.client.get("/api/v1/flow-conversations").json() == []
    assert agent_settings.count_open_work(ready.db, ready.user.id) == (0, 0)
    assert threads.count_warm(ready.db) == 1


def test_only_running_workspaces_are_counted(ready: Fixture) -> None:
    """Other runs, whatever their payload says, and finished ones do not count."""
    row = row_of(ready, prepare(ready))
    run = crud_flow_execution.get(ready.db, id=row.execution_id)
    assert run
    before = threads.count_warm(ready.db)
    for payload in ({}, {"_conversation_id": "not an id"}):
        ready.db.add(
            models.FlowExecution(
                flow_id=row.flow_id, status="RUNNING", trigger_event_details=payload
            )
        )
    ready.db.flush()
    assert threads.count_warm(ready.db) == before == 1
    run.status = "SUCCEEDED"
    ready.db.flush()
    assert threads.count_warm(ready.db) == 0


def test_asking_again_keeps_the_same_workspace(ready: Fixture) -> None:
    """Focus and typing repeat the request; one container serves them all."""
    first = prepare(ready)
    row = row_of(ready, first)
    run = row.execution_id
    row.idle_deadline = datetime.now(UTC) + timedelta(seconds=5)
    ready.db.flush()
    assert prepare(ready) == first
    left = row.idle_deadline.replace(tzinfo=UTC) - datetime.now(UTC)
    assert left > timedelta(seconds=threads.WARM_SECONDS - 10)
    assert row.execution_id == run


def test_repeated_requests_cannot_keep_it_forever(ready: Fixture) -> None:
    """The extension stops at the fixed lifetime."""
    row = row_of(ready, prepare(ready))
    row.created_at = datetime.now(UTC).replace(tzinfo=None) - timedelta(
        seconds=threads.WARM_MAX_SECONDS - 3
    )
    threads.extend_warm(ready.db, row)
    left = row.idle_deadline.replace(tzinfo=UTC) - datetime.now(UTC)
    assert left < timedelta(seconds=4)


def test_first_message_claims_it(ready: Fixture) -> None:
    """Send adds the turn, the person's session and the ordinary lifecycle."""
    workspace = prepare(ready)
    before = row_of(ready, workspace).execution_id
    assert conversations.runtime_poll(row=row_of(ready, workspace), db=ready.db) == {
        "stop": False,
        "interrupt": False,
        "turn": 0,
        "message": None,
    }
    result = send(ready, workspace)
    assert result.status_code == 200, result.text
    assert result.json()["id"] == workspace
    row = row_of(ready, workspace)
    assert (row.state, row.turns, row.execution_id) == ("working", 1, before)
    assert row.broker_session and row.idle_deadline is None
    message = conversations.runtime_poll(row=row, db=ready.db)["message"]
    assert message.endswith("Which agents run here?")
    assert len(ready.client.get("/api/v1/flow-conversations").json()) == 1


def test_a_container_that_is_still_starting_stays_starting(ready: Fixture) -> None:
    """Nothing claims the agent works before its container has reported."""
    workspace = prepare(ready)
    assert send(ready, workspace).status_code == 200
    assert row_of(ready, workspace).state == "starting"


def test_a_retried_send_is_the_same_message(ready: Fixture) -> None:
    """A lost response neither repeats the turn nor starts another conversation."""
    workspace, key = prepare(ready), str(uuid4())
    first = send(ready, workspace, request_id=key)
    again = send(ready, workspace, request_id=key)
    assert first.json()["id"] == again.json()["id"] == workspace
    assert row_of(ready, workspace).turns == 1
    changed = send(ready, workspace, request_id=key, message="Something else")
    assert changed.status_code == 409


def test_the_first_message_is_read_for_its_workspace(
    ready: Fixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A workspace that waited gives the same grant as a new conversation."""
    flow = _flow(ready)
    seen = _reader(
        monkeypatch,
        {"kind": "change", "changes": [_change("flow.pause", "Review")]},
    )
    used: list[UUID] = []
    read = agent_request.read

    def spy(*args: Any, conversation_id: UUID, **kwargs: Any) -> Any:
        used.append(conversation_id)
        return read(*args, conversation_id=conversation_id, **kwargs)

    monkeypatch.setattr(agent_request, "read", spy)
    text = "Please pause the Review flow."
    workspace, key = prepare(ready), str(uuid4())
    assert seen == []
    assert send(ready, workspace, message=text, request_id=key).status_code == 200
    first = threads.messages(ready.db, row_of(ready, workspace).id)[0]
    assert len(seen) == 1 and used == [UUID(str(workspace))]
    assert first.agent_usage["model_requests"] == 1
    # The same grant as a message that starts its own conversation.
    fresh = send(ready, None, message=text)
    assert fresh.status_code == 200, fresh.text
    other = threads.messages(ready.db, UUID(fresh.json()["id"]))[0]
    assert first.agent_intent == other.agent_intent
    assert str(flow.id) in json.dumps(first.agent_intent)
    # A retry is the same message and is not read again.
    assert send(ready, workspace, message=text, request_id=key).status_code == 200
    assert len(seen) == 2


def test_a_greeting_gets_its_card_in_a_claimed_workspace(ready: Fixture) -> None:
    """The next steps and the account's facts are those of any first message."""
    workspace = prepare(ready)
    assert send(ready, workspace, message="hi").status_code == 200
    row = row_of(ready, workspace)
    sent = conversations.runtime_poll(row=row, db=ready.db)["message"]
    assert sent.endswith("The person's message:\n\nhi")
    fresh = send(ready, None, message="hi").json()["id"]
    claimed, other = (
        agent_openers.shown(threads.messages(ready.db, identity)[0].agent_usage)
        for identity in (row.id, UUID(fresh))
    )
    assert claimed and claimed == other


def test_a_workspace_that_is_gone_does_not_stop_the_reading(
    ready: Fixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The message starts its own conversation and is read for that one."""
    seen = _reader(monkeypatch, {"kind": "question", "changes": []})
    row = row_of(ready, prepare(ready))
    threads.save(ready.db, row, state="ended", end_requested=True)
    result = send(ready, str(row.id), message="Could you pause what runs here?")
    assert result.status_code == 200, result.text
    assert result.json()["id"] != str(row.id)
    assert len(seen) == 1


def test_a_retry_without_the_workspace_is_the_same_message(
    ready: Fixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The request alone names the message, so nothing runs or costs twice."""
    seen = _reader(monkeypatch, {"kind": "question", "changes": []})
    workspace, key = prepare(ready), str(uuid4())
    first = send(ready, workspace, request_id=key, message=PAUSE)
    again = send(ready, None, request_id=key, message=PAUSE)
    assert first.json()["id"] == again.json()["id"] == workspace
    assert row_of(ready, workspace).turns == 1 and len(seen) == 1
    assert threads.get(ready.db, UUID(key), ready.user.account_id) is None
    changed = send(ready, None, request_id=key, message="Something else")
    assert changed.status_code == 409


def test_only_a_first_message_opens_a_workspace(ready: Fixture) -> None:
    """A follow-up to it is refused, and it stays a workspace."""
    row = row_of(ready, prepare(ready))
    result = ready.client.post(
        f"{START}/{row.id}/messages",
        json={
            "model_id": str(ready.model.id),
            "request_id": str(uuid4()),
            "message": "Which agents run here?",
        },
    )
    assert result.status_code == 409 and "has not started" in result.text
    assert (row.state, row.turns, row.origin) == (threads.WARM, 0, threads.UNUSED)


def _expired(fx: Fixture, row: models.FlowConversation) -> None:
    row.idle_deadline = datetime.now(UTC) - timedelta(seconds=1)


def _ended(fx: Fixture, row: models.FlowConversation) -> None:
    row.end_requested = True


def _run_over(fx: Fixture, row: models.FlowConversation) -> None:
    run = crud_flow_execution.get(fx.db, id=row.execution_id)
    assert run
    run.status = "FAILED"


@pytest.mark.parametrize("lost", [_expired, _ended, _run_over])
def test_send_never_waits_on_a_workspace_that_is_gone(
    ready: Fixture, lost: Callable[[Fixture, models.FlowConversation], None]
) -> None:
    """It starts its own container, as it does without the id."""
    workspace = prepare(ready)
    lost(ready, row_of(ready, workspace))
    ready.db.flush()
    result = send(ready, workspace)
    assert result.status_code == 200, result.text
    assert result.json()["id"] != workspace
    assert row_of(ready, workspace).turns == 0


def test_another_persons_workspace_is_never_used(ready: Fixture) -> None:
    """An id is no permission."""
    workspace = prepare(ready)
    other = models.User(
        id=uuid4(),
        account_id=ready.user.account_id,
        username="jane-doe",
        email="jane@example.com",
        is_active=True,
    )
    ready.db.add(other)
    ready.db.flush()
    row = row_of(ready, workspace)
    row.owner_user_id = other.id
    ready.db.flush()
    result = send(ready, workspace)
    assert result.status_code == 200, result.text
    assert result.json()["id"] != workspace
    assert (row.turns, row.state) == (0, threads.WARM)


def test_it_closes_itself_unused(ready: Fixture) -> None:
    """The runtime's own poll ends it; nobody has to come back."""
    row = row_of(ready, prepare(ready))
    _expired(ready, row)
    ready.db.flush()
    assert conversations.runtime_poll(row=row, db=ready.db)["stop"] is True
    assert (row.state, row.stop_reason) == ("ended", "unused_workspace")
    assert prepare(ready) not in {None, str(row.id)}


@pytest.mark.parametrize("why", ["agent_off", "classic", "setting", "model"])
def test_nobody_else_gets_one(
    ready: Fixture, monkeypatch: pytest.MonkeyPatch, why: str
) -> None:
    """No container for a person the agent is not offered to, or another payer."""
    model_id: Any = None
    if why == "agent_off":
        assert ready.save(enabled=False).status_code == 200
    elif why == "classic":
        revision = ready.client.get("/api/v1/console/me").json()["revision"]
        changed = ready.client.patch(
            "/api/v1/console/me", json={"revision": revision, "new_console": False}
        )
        assert changed.status_code == 200, changed.text
    elif why == "setting":
        monkeypatch.setattr(settings, "agent_warm_workspaces_max", 0)
    else:
        model_id = uuid4()
    assert prepare(ready, model_id) is None
    assert threads.count_warm(ready.db) == 0


def test_a_daily_cap_that_is_reached_starts_nothing(
    ready: Fixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A person who cannot ask on the built-in model gets no container for it."""
    deployment_pays(ready, monkeypatch)
    assert prepare(ready)
    monkeypatch.setattr(
        agent,
        "eligibility",
        lambda db, user: {"available": False, "reason": "daily_cap"},
    )
    assert agent.workspace_host(ready.db, ready.user, ready.model.id) is False


@pytest.mark.parametrize(
    ("running", "warm", "room"),
    [
        ({}, 0, True),
        ({"own": 3}, 0, True),
        ({"own": 4}, 0, False),
        ({"other": 7}, 1, True),
        ({"other": 8}, 0, False),
        ({}, 2, False),
    ],
)
def test_real_runs_keep_their_room(
    ready: Fixture,
    monkeypatch: pytest.MonkeyPatch,
    running: dict[str, int],
    warm: int,
    room: bool,
) -> None:
    """The account keeps a slot, the worker keeps two, and few may wait."""
    account = ready.user.account_id
    counts = {account if k == "own" else uuid4(): n for k, n in running.items()}
    monkeypatch.setattr(
        agent_workspace.crud_flow_execution,
        "count_admitted_by_account",
        lambda *args, **kwargs: counts,
    )
    monkeypatch.setattr(
        agent_workspace.flow_conversation, "count_warm", lambda db: warm
    )
    monkeypatch.setattr(agent_workspace, "account_running_cap", lambda account: 5)
    monkeypatch.setattr(settings, "flow_execution_max_inflight", 10)
    monkeypatch.setattr(settings, "agent_warm_workspaces_max", 2)
    assert agent_workspace.has_room(ready.db, account) is room


@pytest.mark.parametrize(("message", "turn"), [(MESSAGE_SLOT, "0"), ("Hello", "1")])
def test_the_container_learns_that_it_waits(
    ready: Fixture, monkeypatch: pytest.MonkeyPatch, message: str, turn: str
) -> None:
    """Also when the message was accepted before the container came up."""
    workspace = prepare(ready)
    assert send(ready, workspace).status_code == 200
    row = row_of(ready, workspace)
    run = crud_flow_execution.get(ready.db, id=row.execution_id)
    assert run
    details = {
        "_conversation_id": str(row.id),
        "_conversation_message": message,
        "_conversation_owner_user_id": str(row.owner_user_id),
        "_runtime_attempt_id": str(run.runtime_attempt_id),
    }
    environment = flow_conversations.runtime_environment(
        ready.db,
        {
            "trigger_event_data": details,
            "execution_id": str(run.id),
            "account_id": str(row.account_id),
            "flow_id": str(row.flow_id),
            "runtime_attempt_id": str(run.runtime_attempt_id),
            "timeout_seconds": 600,
            "model_gateway_enabled": True,
        },
    )
    assert environment["PRELOOP_CONVERSATION_TURN"] == turn


def test_it_never_ends_conversations_on_another_model(ready: Fixture) -> None:
    """Only a Send that showed the new payer may rebind the shared host."""
    policy = agent_settings.get(ready.db, ready.user.account_id)
    assert policy and policy.flow_id
    flow = crud_flow.get(ready.db, id=policy.flow_id, include_builtin=True)
    assert flow
    flow.ai_model_id = None
    ready.db.flush()
    state = agent.eligibility(ready.db, ready.user)
    allowed = agent.workspace_host(ready.db, ready.user, ready.model.id)
    assert allowed is bool(state["available"] and state["flow_id"])


def open_turn(fx: Fixture) -> models.FlowConversation:
    """Claim a workspace whose container already polls."""
    workspace = prepare(fx)
    waiting = row_of(fx, workspace)
    run = crud_flow_execution.get(fx.db, id=waiting.execution_id)
    assert run
    run.status, run.orchestrator_worker_id = "RUNNING", "worker-1"
    conversations.runtime_poll(row=waiting, db=fx.db)
    assert send(fx, workspace).status_code == 200
    return row_of(fx, workspace)


def update(fx: Fixture, row: models.FlowConversation, **changes: Any) -> None:
    """Report from the runtime."""
    values: dict[str, Any] = {"answer": "", "finished": False, "error": False}
    threads.runtime_turn(fx.db, row, turn=row.turns, **{**values, **changes})


def test_stop_gives_up_the_turn_and_keeps_the_conversation(ready: Fixture) -> None:
    """The agent loses its access at once; the next message is an ordinary one."""
    row = open_turn(ready)
    update(ready, row, answer="Part of", activity="writing")
    path = f"{START}/{row.id}/stop"
    assert row.broker_session
    assert ready.client.post(path).status_code == 200
    message = threads.messages(ready.db, row.id)[0]
    assert (message.status, row.broker_session) == (threads.STOPPING, None)
    poll = conversations.runtime_poll(row=row, db=ready.db)
    assert (poll["interrupt"], poll["stop"]) == (True, False)
    # A snapshot that crosses the request does not reopen the turn.
    update(ready, row, answer="Part of it", activity="writing")
    assert message.status == threads.STOPPING
    assert ready.client.post(path).status_code == 200
    update(ready, row, answer="Part of it", finished=True, interrupted=True)
    assert (message.status, message.answer) == ("interrupted", "Part of it")
    assert (row.state, row.end_requested) == ("waiting", False)
    poll = conversations.runtime_poll(row=row, db=ready.db)
    assert (poll["interrupt"], poll["message"]) == (False, None)
    again = ready.client.post(
        f"{START}/{row.id}/messages",
        json={
            "model_id": str(ready.model.id),
            "request_id": str(uuid4()),
            "message": "Only the ones that failed",
        },
    )
    assert again.status_code == 200, again.text
    assert row.turns == 2 and row.broker_session


def test_the_turn_after_a_stop_has_its_tools(
    ready: Fixture, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A Stop during start-up must not leave the conversation without tools.

    The real driver runs against the real poll, report, tool admission and
    request count. Only the model and the harness are scripted: as the harness
    does, it lists the tools once and again only after a reconnect.
    """
    # The container already polls, so its driver takes the turn from the start.
    row = open_turn(ready)
    broker_caller = ready.caller(row)
    key = crud_api_key.get(
        ready.db, id=broker_caller.api_key_id, account_id=str(row.account_id)
    )
    auth = ModelGatewayAuthContext(token="", api_key=key, user=ready.user)
    listed: list[list[str]] = []
    offered: list[tuple[int, list[str]]] = []
    stopped, late = threading.Event(), threading.Event()

    def list_tools() -> None:
        """Read what the server grants at this moment."""
        grant = management.admission(ready.db, broker_caller)
        listed.append(list(agent.TOOLS) if grant else [])

    def connect_late(url: str) -> None:
        """The first list is read just after the person pressed Stop."""
        assert stopped.wait(10)
        list_tools()
        late.set()

    def request(url: str, body: Any = None, **kwargs: Any) -> dict[str, Any]:
        """Answer as the harness does."""
        if url.endswith("/connect"):
            list_tools()
        if url.endswith("/mcp"):
            return {"preloop": {"status": "connected"}}
        return {"id": "ses_example"}

    def run_turn(
        url: str, model: str, text: str, turn: int, session: str, events: Any
    ) -> tuple[str, bool]:
        """Stop the first turn. Answer the second as the model does."""
        if turn == 1:
            assert ready.client.post(f"{START}/{row.id}/stop").status_code == 200
            stopped.set()
            assert late.wait(10)
            report(turn=1, answer="", finished=True, error=False, interrupted=True)
            again = ready.client.post(
                f"{START}/{row.id}/messages",
                json={
                    "model_id": str(ready.model.id),
                    "request_id": str(uuid4()),
                    "message": "Which agents run here?",
                },
            )
            assert again.status_code == 200, again.text
            return session, False
        reserve_agent_request(ready.db, auth, ready.model, {})
        offered.append((turn, listed[-1]))
        words = "Two agents run here." if listed[-1] else "<tool_call>x</tool_call>"
        report(turn=turn, answer=words, finished=True, error=False)
        row.end_requested = True
        ready.db.flush()
        return session, True

    def report(**values: Any) -> dict[str, bool]:
        """Send a snapshot through the runtime's own route."""
        return conversations.runtime_update(
            RuntimeTurnUpdate(**values), row=row, db=ready.db
        )

    def control(body: dict[str, Any] | None = None) -> dict[str, Any]:
        """Poll the real route. The connecting step needs no report here."""
        return {} if body else conversations.runtime_poll(row=row, db=ready.db)

    prompt = tmp_path / "prompt"
    prompt.write_text("Instructions. " + MESSAGE_SLOT)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.setenv("PRELOOP_CONVERSATION_TURN", "1")
    monkeypatch.setattr(driver, "SESSION_ID_FILE", tmp_path / "session")
    monkeypatch.setattr(driver.sys, "argv", ["driver", "model", str(prompt), ""])
    monkeypatch.setattr(driver, "control", control)
    monkeypatch.setattr(driver, "request", request)
    monkeypatch.setattr(driver, "run_turn", run_turn)
    monkeypatch.setattr(driver, "connect_tools", connect_late)
    monkeypatch.setattr(driver, "last_message_id", lambda *args: "msg")
    monkeypatch.setattr(
        driver.urllib.request, "urlopen", lambda *args, **kwargs: BytesIO(b"")
    )
    with patch.object(driver.subprocess, "Popen") as launch:
        launch.return_value.poll.return_value = None
        assert driver.main() == 0
    # The list read after the Stop was empty; the second turn read its own.
    assert listed == [[], list(agent.TOOLS)]
    assert offered == [(2, list(agent.TOOLS))]
    first, second = threads.messages(ready.db, row.id)
    assert (first.status, second.status) == ("interrupted", "completed")
    assert second.answer == "Two agents run here."
    # Its own count: the message, if it was read, and this one request.
    assert (second.agent_usage or {})["model_requests"] == 1


def test_a_message_stopped_before_it_was_read_still_reaches_the_runtime(
    ready: Fixture,
) -> None:
    """It has to confirm the turn, or the conversation would wait for ever."""
    row = open_turn(ready)
    assert ready.client.post(f"{START}/{row.id}/stop").status_code == 200
    poll = conversations.runtime_poll(row=row, db=ready.db)
    assert poll["message"].endswith("Which agents run here?")
    assert poll["interrupt"]


def queued_run(fx: Fixture, row: models.FlowConversation) -> models.FlowExecution:
    """Hold the turn's run back at the account's limit, as a worker does."""
    run = crud_flow_execution.get(fx.db, id=row.execution_id)
    assert run
    run.status, run.queued_reason = "PENDING", "account_concurrency_cap"
    run.orchestrator_worker_id = run.launch_requested_at = None
    run.agent_session_reference = None
    fx.db.flush()
    return run


def test_stop_withdraws_a_first_message_that_waits_in_the_queue(
    ready: Fixture,
) -> None:
    """No runtime will ever ask, so the run is stopped and never starts."""
    result = send(ready, None)
    row = row_of(ready, result.json()["id"])
    run = queued_run(ready, row)
    assert ready.client.post(f"{START}/{row.id}/stop").status_code == 200
    ready.db.refresh(run)
    assert run.status == "STOPPED" and run.stop_confirmed_at
    assert threads.messages(ready.db, row.id)[0].status == "interrupted"
    assert (row.state, row.end_requested) == ("ended", True)
    claimed = crud_flow_execution.claim_execution(
        ready.db, execution_id=run.id, worker_id="worker-1"
    )
    assert claimed is None


def test_stop_in_the_queue_keeps_an_earlier_checkpoint(ready: Fixture) -> None:
    """The next message resumes the run that holds the saved work."""
    row = open_turn(ready)
    update(ready, row, answer="Two agents.", finished=True)
    earlier = row.execution_id
    later = models.FlowExecution(flow_id=row.flow_id, status="PENDING")
    ready.db.add(later)
    ready.db.flush()
    threads.admit(
        ready.db, row, text="And now?", request_id=uuid4(), starting=True
    ).execution_id = later.id
    row.execution_id = later.id
    ready.db.flush()
    queued_run(ready, row)
    assert ready.client.post(f"{START}/{row.id}/stop").status_code == 200
    assert (row.state, row.execution_id) == ("stopped", earlier)
    assert not row.end_requested
    assert flow_conversations.admission_notice(row) is None


def test_stop_leaves_a_run_that_a_worker_has_taken_to_it(ready: Fixture) -> None:
    """Its runtime confirms the stop, so the container is not lost."""
    result = send(ready, None)
    row = row_of(ready, result.json()["id"])
    run = queued_run(ready, row)
    run.orchestrator_worker_id = "worker-1"
    ready.db.flush()
    assert ready.client.post(f"{START}/{row.id}/stop").status_code == 200
    ready.db.refresh(run)
    assert run.status == "PENDING"
    assert threads.messages(ready.db, row.id)[0].status == threads.STOPPING


def test_a_stopped_answer_is_never_replaced(ready: Fixture) -> None:
    """What was written so far stays, without internals or a stock answer."""
    row = open_turn(ready)
    assert ready.client.post(f"{START}/{row.id}/stop").status_code == 200
    report = RuntimeTurnUpdate(
        turn=1, answer="I called preloop_guide.", finished=True, interrupted=True
    )
    conversations.runtime_update(report, row=row, db=ready.db)
    message = threads.messages(ready.db, row.id)[0]
    assert (message.status, message.answer) == ("interrupted", "")
    assert threads.REPLACED not in (message.agent_usage or {})


def test_stop_without_an_open_turn_changes_nothing(ready: Fixture) -> None:
    """A late press, after the answer, is no error and ends nothing."""
    row = open_turn(ready)
    update(ready, row, answer="Two agents.", finished=True)
    assert ready.client.post(f"{START}/{row.id}/stop").status_code == 200
    assert threads.messages(ready.db, row.id)[0].status == "completed"
    assert row.state == "waiting"
    with pytest.raises(ValueError):
        row.state, message = "working", threads.messages(ready.db, row.id)[0]
        message.status = "working"
        ready.db.flush()
        update(ready, row, finished=True, interrupted=True)


def test_only_the_owner_stops_a_turn(ready: Fixture) -> None:
    """Another member's conversation does not exist for this route."""
    row = open_turn(ready)
    other = models.User(
        id=uuid4(),
        account_id=ready.user.account_id,
        username="john-doe",
        email="john@example.com",
        is_active=True,
    )
    ready.db.add(other)
    ready.db.flush()
    row.owner_user_id = other.id
    ready.db.flush()
    assert ready.client.post(f"{START}/{row.id}/stop").status_code == 404
    assert threads.messages(ready.db, row.id)[0].status == "pending"
