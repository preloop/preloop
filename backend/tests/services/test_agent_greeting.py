"""A greeting is answered from the account at once, and the next turn knows it.

Local PostgreSQL and the synthetic agent rig only. No container or model runs.
"""

from typing import Any
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from preloop.agents.conversation_runtime import MESSAGE_SLOT, ConversationRuntime
from preloop.api.endpoints import flow_conversations as conversations
from preloop.models import models
from preloop.models.crud import agent_slots, crud_flow_execution
from preloop.models.crud import flow_conversation as threads
from preloop.services import agent_openers, agent_request, agent_workspace
from preloop.services.flow_trigger_service import FlowTriggerService

from tests.services.test_agent_injection import (  # noqa: F401 - fixture import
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

DISPATCH = conversations.dispatch
NEXT = "Which repositories do you see?"


@pytest.fixture
def real(
    ready: Fixture,  # noqa: F811 - fixture reuse
    monkeypatch: pytest.MonkeyPatch,
) -> Fixture:
    """Dispatch as in production, and fail when a model is asked.

    The application's sessions write nothing before a read by themselves, so
    a launch must not depend on it here either.
    """
    monkeypatch.setattr(ready.db, "autoflush", False)

    def read(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("A greeting must not wait for a model.")

    monkeypatch.setattr(agent_request, "read", read)
    monkeypatch.setattr(conversations, "dispatch", DISPATCH)
    monkeypatch.setattr(FlowTriggerService, "_start_flow_execution", AsyncMock())
    return ready


def _follow(fx: Fixture, row: models.FlowConversation, text: str = NEXT) -> None:
    result = fx.client.post(
        f"{START}/{row.id}/messages",
        json={
            "model_id": str(fx.model.id),
            "request_id": str(uuid4()),
            "message": text,
        },
    )
    assert result.status_code == 200, result.text
    fx.db.refresh(row)


def _heard(fx: Fixture, row: models.FlowConversation) -> list[tuple[str, int]]:
    """Run the container's own loop until it has handed over one message."""
    run = crud_flow_execution.get(fx.db, id=row.execution_id)
    assert run and run.trigger_event_details
    prompt = f"Instructions.\n\n{run.trigger_event_details['_conversation_message']}"
    heard: list[tuple[str, int]] = []

    def transport(body: Any = None) -> Any:
        state = conversations.runtime_poll(row=row, db=fx.db)
        return {**state, "stop": bool(heard)}

    with pytest.MonkeyPatch.context() as env:
        env.setenv("PRELOOP_CONVERSATION_TURN", "0")
        ConversationRuntime(transport).run(prompt, lambda *said: heard.append(said))
    return heard


@pytest.mark.parametrize("text", ["hi", "Hello!", "what can you do", "help"])
def test_a_greeting_is_answered_in_the_same_request(real: Fixture, text: str) -> None:
    """The answer is the account's own first step, beside the card with all."""
    sent = send(real, None, message=text)
    assert sent.status_code == 200, sent.text
    (turn,) = sent.json()["messages"]
    assert turn["status"] == "completed"
    row = row_of(real, sent.json()["id"])
    steps = agent_openers.shown(threads.messages(real.db, row.id)[0].agent_usage)
    assert steps[0]["action"] in turn["answer"]
    assert steps[0]["fact"][1:] in turn["answer"]
    assert turn["answer"].startswith("Hello.") is (text in {"hi", "Hello!"})


@pytest.mark.parametrize("text", ["What is Preloop?", "who are you", "hi, " + NEXT])
def test_a_question_still_goes_to_the_model(
    real: Fixture, monkeypatch: pytest.MonkeyPatch, text: str
) -> None:
    """The next steps would not answer it."""
    monkeypatch.setattr(agent_request, "read", lambda *a, **k: None)
    sent = send(real, None, message=text)
    assert sent.json()["messages"][0]["status"] == "pending"


def test_the_next_question_goes_to_the_workspace_that_started(real: Fixture) -> None:
    """It gets the account, the greeting and the question, in one message."""
    row = row_of(real, send(real, None, message="hi").json()["id"])
    assert (row.state, row.notice) == ("waiting", threads.COMING)
    run = crud_flow_execution.get(real.db, id=row.execution_id)
    assert run and run.trigger_event_details
    assert run.trigger_event_details["_conversation_message"] == MESSAGE_SLOT
    _follow(real, row)
    # Its container has not reported yet, and the panel says so.
    assert row.state == "starting"
    ((message, turn),) = _heard(real, row)
    assert turn == 2
    assert MESSAGE_SLOT not in message
    for part in ("Instructions.", "Person: hi", "You: Hello.", "Role: "):
        assert message.count(part) == 1, part
    assert message.endswith(NEXT)


def test_a_workspace_that_reported_answers_as_a_running_one(real: Fixture) -> None:
    """The notice follows the container."""
    row = row_of(real, send(real, None, message="hi").json()["id"])
    assert conversations.runtime_poll(row=row, db=real.db)["message"] is None
    assert row.notice == threads.WAITING
    _follow(real, row)
    assert row.state == "working"
    update(real, row, answer="Two.", finished=True)
    _follow(real, row, "And which do they use?")
    text = conversations.runtime_poll(row=row, db=real.db)["message"]
    # Its session has the earlier turns now.
    assert "Earlier in this conversation" not in text


def test_a_greeting_keeps_the_workspace_that_was_ready(real: Fixture) -> None:
    """The one started at the first keystroke waits for the real question."""
    workspace = prepare(real)
    row = row_of(real, workspace)
    conversations.runtime_poll(row=row, db=real.db)
    run = row.execution_id
    assert send(real, workspace, message="hi").json()["id"] == workspace
    real.db.refresh(row)
    assert (row.state, row.notice) == ("waiting", threads.WAITING)
    _follow(real, row)
    assert (row.state, row.execution_id) == ("working", run)


@pytest.mark.parametrize("why", ["full", "refused"])
def test_a_greeting_needs_no_workspace(
    real: Fixture, monkeypatch: pytest.MonkeyPatch, why: str
) -> None:
    """Without room the answer stands, and the next question starts one."""
    launch = FlowTriggerService.trigger_flow
    if why == "full":
        monkeypatch.setattr(agent_workspace, "has_room", lambda *a: False)
    else:

        async def refuse(*args: Any, **kwargs: Any) -> None:
            raise PermissionError("Not now.")

        # The real launch rolls back what the request had not committed.
        monkeypatch.setattr(FlowTriggerService, "trigger_flow", refuse)
    sent = send(real, None, message="hi")
    assert sent.status_code == 200, sent.text
    assert sent.json()["messages"][0]["status"] == "completed"
    row = row_of(real, sent.json()["id"])
    assert (row.state, row.notice) == ("stopped", threads.NO_WORKSPACE)
    monkeypatch.setattr(FlowTriggerService, "trigger_flow", launch)
    _follow(real, row)
    run = crud_flow_execution.get(real.db, id=row.execution_id)
    assert run and run.trigger_event_details
    message = run.trigger_event_details["_conversation_message"]
    assert message.count("Person: hi") == 1 and message.endswith(NEXT)
    assert "Role: " in message


def test_its_workspace_takes_nobodys_place(real: Fixture) -> None:
    """Nobody waits for it, so no idle conversation is closed for it."""
    row = row_of(real, send(real, None, message="hi").json()["id"])
    run = crud_flow_execution.get(real.db, id=row.execution_id)
    assert run
    assert agent_slots._asked(real.db, run) is None
    assert not any(slot.waiting() for slot in agent_slots.live(real.db, row.flow_id))
    _follow(real, row)
    assert agent_slots._asked(real.db, run) == row.flow_id


def test_a_repeated_greeting_is_one_conversation(real: Fixture) -> None:
    """A lost response neither answers twice nor starts a second workspace."""
    key = str(uuid4())
    first = send(real, None, message="hi", request_id=key).json()
    again = send(real, None, message="hi", request_id=key).json()
    assert first["id"] == again["id"]
    assert len(again["messages"]) == 1
    assert first["execution_id"] == again["execution_id"]


def test_a_starter_brings_what_the_server_already_found(real: Fixture) -> None:
    """The first look at what Preloop does is not a model round of its own."""
    text = "Review our pull requests automatically and help us ship faster"
    row = row_of(real, send(real, None, message=text).json()["id"])
    run = crud_flow_execution.get(real.db, id=row.execution_id)
    assert run and run.trigger_event_details
    message = run.trigger_event_details["_conversation_message"]
    assert '"id": "review"' in message and "without a lookup" in message
    assert message.endswith(text)
