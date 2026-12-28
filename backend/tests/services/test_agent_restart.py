"""A question that needs a new workspace is answered, whatever became of the old.

Local PostgreSQL and the synthetic agent rig only. The real dispatch and the
real run preparation are used; no container or model runs.
"""

import asyncio
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi import Response
from preloop.api.endpoints import agent_panel as panel
from preloop.api.endpoints import flow_conversations as conversations
from preloop.models import models
from preloop.models.crud import agent_slots, crud_flow, crud_flow_execution
from preloop.models.crud import flow_conversation as threads
from preloop.services import flow_conversations
from preloop.services.flow_orchestrator import FlowExecutionOrchestrator
from preloop.services.flow_trigger_service import FlowTriggerService

from tests.services.test_agent_injection import (  # noqa: F401 - fixture import
    Fixture,
    rig,
)
from tests.services.test_agent_workspace import (  # noqa: F401 - fixture import
    START,
    ready,
    row_of,
    send,
)

# The rig replaces it for tests that need no run.
DISPATCH = conversations.dispatch
FIRST, SECOND = "Which agents run here?", "Which repository do they read?"


@pytest.fixture
def real(
    ready: Fixture,  # noqa: F811 - fixture reuse
    monkeypatch: pytest.MonkeyPatch,
) -> Fixture:
    """Dispatch as in production, up to the message a worker would pick up."""
    monkeypatch.setattr(conversations, "dispatch", DISPATCH)
    monkeypatch.setattr(FlowTriggerService, "_start_flow_execution", AsyncMock())
    return ready


def _run(fx: Fixture, row: models.FlowConversation) -> models.FlowExecution:
    run = crud_flow_execution.get(fx.db, id=row.execution_id)
    assert run
    return run


def _prepare(fx: Fixture, row: models.FlowConversation) -> dict[str, Any]:
    """Prepare the conversation's run as a worker does before a container starts."""
    run = _run(fx, row)
    orchestrator = FlowExecutionOrchestrator(
        fx.db,
        flow_id=run.flow_id,
        trigger_event_data=run.trigger_event_details,
        nats_client=AsyncMock(),
    )
    orchestrator.execution_log = run
    run.status = "INITIALIZING"
    fx.db.commit()
    orchestrator._get_flow_details()
    return asyncio.run(orchestrator._prepare_execution_context())


def _answered(fx: Fixture) -> models.FlowConversation:
    """Ask a first question and answer it."""
    result = send(fx, None, message=FIRST)
    assert result.status_code == 200, result.text
    row = row_of(fx, result.json()["id"])
    _prepare(fx, row)
    turn = threads.messages(fx.db, row.id)[-1]
    turn.status, turn.answer = "completed", "Two agents run here."
    row.state = "waiting"
    row.idle_deadline = datetime.now(UTC) + timedelta(hours=1)
    _run(fx, row).status = "RUNNING"
    fx.db.commit()
    return row


def _saved(fx: Fixture, row: models.FlowConversation) -> list[models.FlowArtifact]:
    """Stop the workspace after it saved the session and the files."""
    run, saved = _run(fx, row), []
    for kind in ("native_session", "workspace"):
        saved.append(
            models.FlowArtifact(
                account_id=row.account_id,
                flow_id=row.flow_id,
                execution_id=run.id,
                thread_id=str(row.id),
                kind=kind,
                manifest={"sha256": "0" * 64, "size": 1, "version": 1, "metadata": {}},
                manifest_sha256="0" * 64,
                ciphertext=b"x",
                expires_at=datetime.now(UTC) + timedelta(hours=1),
            )
        )
    fx.db.add_all(saved)
    fx.db.flush()
    flow = crud_flow.get(fx.db, id=row.flow_id)
    assert flow
    run.cli_session = {
        "agent_type": flow.agent_type,
        "session_id": "ses_abcdefghijklmnop",
        "artifact_reference": {"artifact_id": str(saved[0].id)},
    }
    run.status, row.state, row.idle_deadline = "SUCCEEDED", "stopped", None
    fx.db.commit()
    return saved


def _ask(fx: Fixture, row: models.FlowConversation, text: str = SECOND) -> Any:
    result = fx.client.post(
        f"{START}/{row.id}/messages",
        json={
            "model_id": str(fx.model.id),
            "request_id": str(uuid4()),
            "message": text,
        },
    )
    fx.db.refresh(row)
    return result


def _expire(fx: Fixture, saved: list[models.FlowArtifact]) -> None:
    for artifact in saved:
        artifact.expires_at = datetime.now(UTC) - timedelta(seconds=1)


def _purge(fx: Fixture, saved: list[models.FlowArtifact]) -> None:
    for artifact in saved:
        artifact.ciphertext = None


def test_the_next_question_goes_on_from_saved_work(real: Fixture) -> None:
    """The run restores the session its predecessor saved, and starts."""
    row = _answered(real)
    saved = _saved(real, row)
    before = row.execution_id
    assert _ask(real, row).status_code == 200
    assert row.execution_id != before
    context = _prepare(real, row)
    details = context["trigger_event_data"]
    assert details["_resume"]["cli_session"]["session_id"] == "ses_abcdefghijklmnop"
    assert context["native_session_reference"]["artifact_id"] == str(saved[0].id)
    assert context["checkpoint_resume_authorized"] is True
    # The restored session has the earlier turns, so only the new words go in.
    assert FIRST not in context["prompt"]
    assert SECOND in context["prompt"]


@pytest.mark.parametrize("lose", [_expire, _purge])
def test_lost_work_starts_a_workspace_that_knows_the_conversation(
    real: Fixture,
    lose: Callable[[Fixture, list[models.FlowArtifact]], None],
) -> None:
    """Gone between Send and start: the stored turns take its place."""
    row = _answered(real)
    saved = _saved(real, row)
    assert _ask(real, row).status_code == 200
    lose(real, saved)
    real.db.commit()
    context = _prepare(real, row)
    assert "_resume" not in context["trigger_event_data"]
    assert "native_session_reference" not in context
    for words in (FIRST, "Two agents run here.", SECOND):
        assert context["prompt"].count(words) == 1


def test_a_shared_conversation_still_needs_its_checkpoint(real: Fixture) -> None:
    """Its workspace may hold work that is stored nowhere else."""
    row = _answered(real)
    _expire(real, _saved(real, row))
    flow = crud_flow.get(real.db, id=row.flow_id)
    assert flow
    details = {
        "_conversation_id": str(row.id),
        "_resume": {"execution_id": str(row.execution_id)},
    }
    restart = flow_conversations.restart_details
    assert restart(real.db, flow, row.execution_id, details) is not None
    shared = models.Flow(builtin_agent=False, account_id=flow.account_id)
    assert restart(real.db, shared, row.execution_id, details) is None


def test_a_checkpoint_of_another_conversation_is_refused(real: Fixture) -> None:
    """The run of a checkpoint is found through this conversation's own turns."""
    row, other = _answered(real), _answered(real)
    _saved(real, other)
    assert threads.earlier_execution(real.db, row, other.execution_id) is None
    own = threads.earlier_execution(real.db, other, other.execution_id)
    assert own and own.id == other.execution_id


def test_a_question_while_the_workspace_closes_gets_a_new_one(real: Fixture) -> None:
    """Nobody is told to wait for a container that saves its work."""
    row = _answered(real)
    old = row.execution_id
    row.idle_deadline = datetime.now(UTC) - timedelta(seconds=1)
    real.db.commit()
    result = _ask(real, row)
    assert result.status_code == 200, result.text
    assert row.state == "starting"
    assert row.execution_id != old
    context = _prepare(real, row)
    assert "_resume" not in context["trigger_event_data"]
    assert "Two agents run here." in context["prompt"]
    assert SECOND in context["prompt"]


def test_both_runs_of_a_moved_conversation_count(real: Fixture) -> None:
    """The old container holds a slot until it is gone; the question waits."""
    row = _answered(real)
    old = _run(real, row)
    old.agent_session_reference = "job/old"
    row.idle_deadline = datetime.now(UTC) - timedelta(seconds=1)
    real.db.commit()
    assert _ask(real, row).status_code == 200
    new = _run(real, row)
    new.status, new.queued_reason = "PENDING", "account_cap"
    real.db.commit()
    slots = {slot.run_id: slot for slot in agent_slots.live(real.db, row.flow_id)}
    assert set(slots) == {old.id, new.id}
    now = datetime.now(UTC)
    assert slots[new.id].waiting() and not slots[old.id].waiting()
    assert slots[old.id].closing(now) and not slots[old.id].idle(now)
    behind = agent_slots.waiting_behind(real.db, row)
    assert behind.closing and behind.own == []


@pytest.mark.parametrize(
    ("category", "words"),
    [
        ("model_auth", "choose another model in Models"),
        ("budget_exceeded", "review it in Budgets"),
        (None, "could not start this turn"),
    ],
)
def test_a_start_that_fails_says_what_to_do(
    real: Fixture, category: str | None, words: str
) -> None:
    """The run's own error is never shown, only what the person can do."""
    result = send(real, None, message=FIRST)
    row = row_of(real, result.json()["id"])
    run = _run(real, row)
    run.status, run.failure_category = "FAILED", category
    run.error_message = "internal detail"
    run.end_time = datetime.now(UTC)
    real.db.commit()
    notice = flow_conversations.start_failure(real.db, row)
    assert words in notice
    assert "internal detail" not in notice
    auth = str(real.client.headers["Authorization"])
    shown = panel.conversation_events(row.id, Response(), auth, real.db, real.user)
    assert shown.notice == notice
