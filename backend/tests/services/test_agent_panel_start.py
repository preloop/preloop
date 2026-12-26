"""Owner snapshots after dispatch, before the first runtime update."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import Mock
from uuid import uuid4

import pytest
from fastapi import HTTPException, Response
from sqlalchemy import literal, select
from sqlalchemy.orm import Session, aliased

from preloop.api.endpoints import agent_panel as panel
from preloop.models import models
from preloop.models.crud import crud_flow_execution


@dataclass
class Snapshot:
    read: Callable[[], panel.PanelEvents]
    thread: models.FlowConversation
    turn: models.FlowConversationMessage
    hold: models.AgentHold
    access: dict[str, Any]
    run: dict[str, Any]
    host: dict[str, Any]
    lookup: Mock


@pytest.fixture
def snapshot(monkeypatch: pytest.MonkeyPatch, db_session: Session) -> Snapshot:
    """Exercise the actual CRUD filters with constant rows and no runtime."""
    user = models.User(id=uuid4(), account_id=uuid4())
    thread = models.FlowConversation(
        id=uuid4(),
        account_id=user.account_id,
        flow_id=uuid4(),
        owner_user_id=user.id,
        execution_id=uuid4(),
        state="starting",
        notice="Starting your conversation.",
        turns=1,
        max_turns=30,
        end_requested=False,
    )
    turn = models.FlowConversationMessage(
        id=uuid4(),
        conversation_id=thread.id,
        execution_id=thread.execution_id,
        turn=1,
        status="pending",
        text="Show my tasks",
        answer="",
    )
    hold = models.AgentHold(
        request_id=uuid4(),
        status="ready",
        expires_at=datetime.now(UTC) + timedelta(minutes=5),
        receipts=[],
    )
    access = dict(
        reason="account_off",
        available=False,
        can_audit=False,
        history_flow_id=thread.flow_id,
    )
    host = dict(id=thread.flow_id, account_id=user.account_id, builtin_agent=True)
    run = dict(
        id=thread.execution_id,
        flow_id=thread.flow_id,
        trigger_event_details={
            "_conversation_id": str(thread.id),
            "_session_thread_id": str(thread.id),
            "_conversation_owner_user_id": str(user.id),
        },
        status="FAILED",
        failure_category="approval_unavailable",
        error_message="Private diagnostic",
        end_time=datetime.now(UTC),
        runtime_attempt_id=uuid4(),
        runtime_launch_name=None,
        agent_session_reference=None,
        stop_requested_at=None,
        park_request_id=None,
    )
    monkeypatch.setattr(panel.agent, "human", Mock())
    monkeypatch.setattr(panel.agent, "eligibility", Mock(return_value=access))
    monkeypatch.setattr(panel.flow_conversation, "get", Mock(return_value=thread))
    monkeypatch.setattr(panel.flow_conversation, "messages", Mock(return_value=[turn]))
    monkeypatch.setattr(
        panel.agent_hold, "conversation_decisions", Mock(return_value=[hold])
    )
    monkeypatch.setattr(
        panel.action_receipt, "conversation_changes", Mock(return_value=[])
    )
    lookup = Mock(wraps=crud_flow_execution.conversation_start_failed)
    monkeypatch.setattr(crud_flow_execution, "conversation_start_failed", lookup)

    def read() -> panel.PanelEvents:
        # Use typed, single-row projections instead of provisioning an account.
        with monkeypatch.context() as data:
            for model, fields in ((models.Flow, host), (models.FlowExecution, run)):
                row = select(
                    *(
                        literal(value, type_=getattr(model, key).type).label(key)
                        for key, value in fields.items()
                    )
                ).subquery()
                data.setattr(
                    models, model.__name__, aliased(model, row, adapt_on_names=True)
                )
            response = Response()
            result = panel.conversation_events(
                thread.id, response, "", db_session, user
            )
            assert response.headers["Cache-Control"] == "private, no-store"
            return result

    return Snapshot(read, thread, turn, hold, access, run, host, lookup)


@pytest.mark.parametrize("state", ["starting", "failed"])
def test_failed_start_settles_only_the_snapshot(snapshot: Snapshot, state: str) -> None:
    """A detail read may have recovered the thread but left its turn pending."""
    snapshot.thread.state = state
    snapshot.run["status"] = "STARTING"
    before = snapshot.read()
    assert before.pending_turn
    snapshot.run["status"] = "FAILED"
    after = snapshot.read()
    # Only the turn failed: the conversation takes the next message.
    assert (after.state, after.pending_turn) == ("stopped", False)
    assert after.notice == "The agent could not start this turn. Ask again."
    assert after.messages[-1].status == "failed"
    assert not after.messages[-1].answer and not after.messages[-1].suggestion
    assert "Private diagnostic" not in after.model_dump_json()
    assert "approval_unavailable" not in after.model_dump_json()
    assert not after.can_propose
    assert after.holds == before.holds and snapshot.hold.status == "ready"
    assert after.revision != before.revision
    assert snapshot.read() == after
    assert snapshot.thread.state == state and snapshot.turn.status == "pending"
    assert snapshot.thread.notice == before.notice


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("status", "RUNNING"),
        ("status", "WAITING_FOR_HUMAN"),
        ("status", "SUCCEEDED"),
        ("status", "UNKNOWN"),
        ("id", uuid4()),
        ("flow_id", uuid4()),
        ("trigger_event_details", {}),
        ("end_time", None),
        ("runtime_launch_name", "launch"),
        ("agent_session_reference", "session"),
        ("stop_requested_at", datetime.now(UTC)),
        ("park_request_id", uuid4()),
    ],
)
def test_unconfirmed_start_failure(
    snapshot: Snapshot, field: str, value: object
) -> None:
    snapshot.run[field] = value
    assert snapshot.read().pending_turn


def test_binding_must_match(snapshot: Snapshot) -> None:
    for marker in snapshot.run["trigger_event_details"]:
        with pytest.MonkeyPatch.context() as patch:
            patch.setitem(snapshot.run["trigger_event_details"], marker, str(uuid4()))
            assert snapshot.read().pending_turn
    snapshot.host["builtin_agent"] = False
    assert snapshot.read().pending_turn
    snapshot.host.update(builtin_agent=True, account_id=uuid4())
    assert snapshot.read().pending_turn


@pytest.mark.parametrize(
    ("record", "field", "value"),
    [
        ("thread", "state", "working"),
        ("thread", "end_requested", True),
        ("thread", "stop_reason", "dispatch_failed"),
        ("thread", "execution_id", None),
        ("turn", "execution_id", uuid4()),
        ("turn", "turn", 2),
        ("turn", "status", "working"),
        ("turn", "status", "completed"),
        ("turn", "answer", "Partial answer"),
    ],
)
def test_other_work_stays_unchanged(
    snapshot: Snapshot, record: str, field: str, value: object
) -> None:
    setattr(getattr(snapshot, record), field, value)
    result = snapshot.read()
    snapshot.lookup.assert_not_called()
    assert result.state == snapshot.thread.state
    assert result.messages[-1].status == snapshot.turn.status
    assert result.messages[-1].answer == snapshot.turn.answer


@pytest.mark.parametrize("denial", ["old_console", "instance_off", "owner", "host"])
def test_denial_precedes_execution_read(snapshot: Snapshot, denial: str) -> None:
    if denial == "owner":
        snapshot.thread.owner_user_id = uuid4()
    elif denial == "host":
        snapshot.access["history_flow_id"] = uuid4()
    else:
        snapshot.access["reason"] = denial
    with pytest.raises(HTTPException) as exc:
        snapshot.read()
    assert exc.value.status_code == 404
    snapshot.lookup.assert_not_called()
