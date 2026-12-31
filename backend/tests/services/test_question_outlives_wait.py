"""An ``ask_user`` question outlives the wait of the call that asked it.

The real gate on a real database, with committed rows as a server has them.
The wait is shortened by a clock that does not sleep. No person, chat or
agent is contacted.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
import pytest_asyncio
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import approval_request as approval_request_crud
from preloop.services import approval_helper, human_items
from preloop.services.approval_attribution import CallerAttribution
from preloop.services.approval_helper import _question_digest, require_approval
from preloop.services.approval_service import ApprovalService
from preloop.services.continuation import QUESTION_OPEN_WINDOW

pytestmark = pytest.mark.asyncio

QUESTION = {"question": "Which region should the example bucket use?"}


@pytest_asyncio.fixture
async def asked(
    approval_db_engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[dict[str, Any]]:
    """An account with an approval route and two agents, and a fast clock."""
    account_id, workflow_id = uuid4(), uuid4()
    agents = [uuid4(), uuid4()]
    now = datetime.now(UTC).replace(tzinfo=None)
    with Session(approval_db_engine) as db:
        db.add(models.Account(id=account_id, organization_name="Example"))
        db.flush()
        db.add(
            models.ApprovalWorkflow(
                id=workflow_id,
                account_id=account_id,
                name="Review",
                workflow_type="simple",
                async_approval_enabled=False,
            )
        )
        for agent_id in agents:
            db.add(
                models.ManagedAgent(
                    id=agent_id,
                    account_id=account_id,
                    agent_kind="claude_code",
                    session_source_type="claude_code",
                    session_source_id=f"example-{agent_id.hex[:8]}",
                    display_name="Example agent",
                    lifecycle_updated_at=now,
                    last_seen_at=now,
                )
            )
        db.commit()
    update = AsyncMock()
    notify = AsyncMock()
    monkeypatch.setattr(ApprovalService, "send_notifications", notify)
    monkeypatch.setattr(ApprovalService, "_broadcast_pending", AsyncMock())
    monkeypatch.setattr(ApprovalService, "_broadcast_approval_update", update)
    real_sleep = asyncio.sleep

    async def no_sleep(_: float) -> None:
        await real_sleep(0)

    monkeypatch.setattr(approval_helper.asyncio, "sleep", no_sleep)
    try:
        yield {
            "account_id": account_id,
            "workflow_id": workflow_id,
            "agents": agents,
            "update": update,
            "notify": notify,
            "sleep": real_sleep,
        }
    finally:
        with Session(approval_db_engine) as db:
            db.delete(db.get(models.Account, account_id))
            db.commit()


async def ask(asked: dict[str, Any], agent: int = 0, **values: Any) -> tuple[bool, Any]:
    """Ask as one of the agents and wait until the call returns."""
    fields: dict[str, Any] = {
        "tool_name": "ask_user",
        "tool_source": "builtin",
        "account_id": str(asked["account_id"]),
        "arguments": QUESTION,
        "workflow_id": str(asked["workflow_id"]),
        "requested_timeout_seconds": 4,
        "caller_attribution": CallerAttribution(
            managed_agent_id=asked["agents"][agent]
        ),
        **values,
    }
    return await require_approval(**fields)


def requests(engine: Engine, asked: dict[str, Any]) -> list[models.ApprovalRequest]:
    """Every request of the account, oldest first."""
    with Session(engine) as db:
        rows = db.scalars(
            select(models.ApprovalRequest)
            .where(models.ApprovalRequest.account_id == asked["account_id"])
            .order_by(models.ApprovalRequest.requested_at)
        ).all()
        db.expunge_all()
        return list(rows)


async def test_the_question_stays_open_when_the_wait_ends(
    approval_db_engine: Engine, asked: dict[str, Any]
) -> None:
    """The tool says so with the id; the question waits for seven days."""
    approved, said = await ask(asked)
    assert approved is False
    payload = json.loads(said)
    [row] = requests(approval_db_engine, asked)
    assert payload["status"] == "question_open"
    assert "continuation" in payload["message"]
    assert "Do not finish your turn" not in payload["message"]
    assert "Nothing will wake" not in payload["message"]
    assert payload["request_id"] == str(row.id)
    assert str(row.id) in payload["message"]
    assert "get_approval_status" in payload["message"]
    assert row.status == "pending" and row.resolved_at is None
    context = row.rule_context or {}
    assert context.get("wait_ended_at")
    assert "caller_stopped_at" not in context
    assert context.get("asked_count") in (None, 1)
    left = row.expires_at - datetime.now(UTC).replace(tzinfo=None)
    assert QUESTION_OPEN_WINDOW - timedelta(minutes=5) < left <= QUESTION_OPEN_WINDOW
    assert payload["open_until"]
    # An open page learns that nobody waits on the answer any more.
    assert [call.args[1] for call in asked["update"].await_args_list] == ["updated"]


async def test_the_same_question_again_is_one_item_with_a_count(
    approval_db_engine: Engine, asked: dict[str, Any]
) -> None:
    """Another question, and the same one from another agent, are new items."""
    await ask(asked)
    _, again = await ask(asked)
    [row] = requests(approval_db_engine, asked)
    assert json.loads(again)["request_id"] == str(row.id)
    assert (row.rule_context or {})["asked_count"] == 2
    assert (row.rule_context or {}).get("wait_ended_at")
    await ask(asked)
    [row] = requests(approval_db_engine, asked)
    assert (row.rule_context or {})["asked_count"] == 3

    await ask(asked, arguments={"question": "Which branch?"})
    await ask(asked, agent=1)
    rows = requests(approval_db_engine, asked)
    assert len(rows) == 3
    assert [(r.rule_context or {}).get("asked_count") for r in rows[1:]] == [None, None]
    assert {r.managed_agent_id for r in rows} == set(asked["agents"])


async def test_a_question_asked_again_has_a_waiting_caller_once_more(
    approval_db_engine: Engine, asked: dict[str, Any]
) -> None:
    """While the second call waits, the mark of the ended wait is gone."""
    await ask(asked)
    [row] = requests(approval_db_engine, asked)
    assert (row.rule_context or {}).get("wait_ended_at")
    second = asyncio.create_task(ask(asked, requested_timeout_seconds=600))
    try:
        for _ in range(200):
            await asked["sleep"](0.05)
            [row] = requests(approval_db_engine, asked)
            if (row.rule_context or {}).get("asked_count") == 2:
                break
        assert (row.rule_context or {}).get("asked_count") == 2
        assert "wait_ended_at" not in (row.rule_context or {})
    finally:
        second.cancel()
        with pytest.raises(asyncio.CancelledError):
            await second
    # The caller hung up: the question stays open and the mark is back.
    [row] = requests(approval_db_engine, asked)
    assert row.status == "pending"
    assert (row.rule_context or {}).get("wait_ended_at")


async def test_a_caller_that_leaves_while_the_repeat_is_counted_ends_the_wait(
    approval_db_engine: Engine,
    asked: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The mark comes back when the caller leaves before the wait starts."""
    await ask(asked)
    counted = asyncio.Event()
    count_repeat = approval_request_crud.ask_again

    async def pause_after_the_count(*args: Any, **kwargs: Any) -> None:
        assert await count_repeat(*args, **kwargs) is not None
        counted.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(approval_request_crud, "ask_again", pause_after_the_count)
    second = asyncio.create_task(ask(asked, requested_timeout_seconds=600))
    await asyncio.wait_for(counted.wait(), timeout=20)
    [row] = requests(approval_db_engine, asked)
    assert "wait_ended_at" not in (row.rule_context or {})
    second.cancel()
    with pytest.raises(asyncio.CancelledError):
        await second
    [row] = requests(approval_db_engine, asked)
    assert row.status == "pending"
    assert (row.rule_context or {}).get("asked_count") == 2
    assert (row.rule_context or {}).get("wait_ended_at")


async def test_a_caller_that_disconnects_is_owed_the_answer(
    approval_db_engine: Engine, asked: dict[str, Any]
) -> None:
    """A waiting human item whose caller is gone has its answer delivered."""
    call = asyncio.create_task(
        ask(
            asked,
            requested_timeout_seconds=600,
            item_columns={"item_kind": "decide"},
        )
    )
    try:
        for _ in range(200):
            await asked["sleep"](0.05)
            rows = requests(approval_db_engine, asked)
            if rows and rows[0].item_kind:
                break
        await asked["sleep"](0)
    finally:
        call.cancel()
        with pytest.raises(asyncio.CancelledError):
            await call
    [row] = requests(approval_db_engine, asked)
    assert row.status == "pending" and row.item_kind == "decide"
    context = row.rule_context or {}
    assert context.get("wait_ended_at")
    assert "caller_stopped_at" not in context
    assert not human_items.answer_is_owed(row), "nothing is owed before an answer"
    row.status = "approved"
    assert human_items.answer_is_owed(row)
    row.rule_context = {k: v for k, v in context.items() if k != "wait_ended_at"}
    assert not human_items.answer_is_owed(row), "a waiting caller reads it itself"


async def test_request_approval_joins_after_wait(
    approval_db_engine: Engine, asked: dict[str, Any]
) -> None:
    """Both asking tools stay actionable after a brief wait."""
    fields = {"tool_name": "request_approval", "arguments": {"action": "Example"}}
    approved, said = await ask(asked, **fields)
    _, again = await ask(asked, **fields)
    assert approved is False
    [row] = requests(approval_db_engine, asked)
    assert row.status == "pending"
    assert json.loads(again)["request_id"] == str(row.id)
    assert "continue with other work" in json.loads(said)["message"].lower()
    assert abs(row.expires_at - row.requested_at - timedelta(days=7)) < timedelta(
        seconds=2
    )


async def test_flow_runs_and_filed_items_keep_their_own_rules() -> None:
    """A flow run parks on its question; a filed item has nobody waiting."""
    agent, run = CallerAttribution(managed_agent_id=uuid4()), "run-example"
    in_flow = CallerAttribution(managed_agent_id=uuid4(), execution_id=run)

    def digest(caller: Any = agent, **changed: Any) -> str | None:
        fields: dict[str, Any] = {
            "tool_name": "ask_user",
            "tool_source": "builtin",
            "arguments": dict(QUESTION),
            "filed": False,
            **changed,
        }
        return _question_digest(
            fields["tool_name"],
            fields["tool_source"],
            fields["arguments"],
            caller,
            filed=fields["filed"],
        )

    assert digest() is not None
    assert digest(in_flow) is None
    assert digest(filed=True) is None
    assert digest(tool_name="request_approval") != digest()
    assert digest(tool_source="mcp") is None
    # The wait is not part of the question; its words are.
    assert digest(arguments={**QUESTION, "timeout_seconds": 60}) == digest()
    assert digest(arguments={"question": "Which branch?"}) != digest()


async def test_a_question_asked_again_by_another_session_becomes_that_sessions(
    approval_db_engine: Engine, asked: dict[str, Any]
) -> None:
    """The answer reaches who waits now, and must not also resume who asked first."""
    now = datetime.now(UTC).replace(tzinfo=None)
    first, second = uuid4(), uuid4()
    with Session(approval_db_engine) as db:
        for session_id in (first, second):
            db.add(
                models.RuntimeSession(
                    id=session_id,
                    account_id=asked["account_id"],
                    session_source_type="claude_code",
                    session_source_id=f"example:native-{session_id.hex[:8]}",
                    runtime_principal_type="claude_code",
                    runtime_principal_id="example",
                    started_at=now,
                    last_activity_at=now,
                )
            )
        db.commit()

    def caller(session_id: Any) -> CallerAttribution:
        return CallerAttribution(
            managed_agent_id=asked["agents"][0], runtime_session_id=session_id
        )

    await ask(asked, caller_attribution=caller(first))
    [row] = requests(approval_db_engine, asked)
    assert row.runtime_session_id == first
    await ask(asked, caller_attribution=caller(second))
    [row] = requests(approval_db_engine, asked)
    assert (row.rule_context or {})["asked_count"] == 2
    assert row.runtime_session_id == second
    # A repeat that names no session leaves the question where it is.
    await ask(asked)
    [row] = requests(approval_db_engine, asked)
    assert (row.rule_context or {})["asked_count"] == 3
    assert row.runtime_session_id == second


async def test_concurrent_repeats_send_one_notification(
    approval_db_engine: Engine, asked: dict[str, Any]
) -> None:
    """Race the initial lookup and creation for the same agent."""
    results = await asyncio.gather(ask(asked), ask(asked))
    [row] = requests(approval_db_engine, asked)
    assert {json.loads(result)["request_id"] for _, result in results} == {str(row.id)}
    assert asked["notify"].await_count == 1


async def test_short_agent_wait_does_not_enable_approval_on_silence(
    approval_db_engine: Engine, asked: dict[str, Any]
) -> None:
    """Lengthening a request must preserve the original fail-closed result."""
    with Session(approval_db_engine) as db:
        route = db.get(models.ApprovalWorkflow, asked["workflow_id"])
        assert route
        route.timeout_decision = "approve"
        db.commit()
    await ask(asked, tool_name="request_approval", arguments={"action": "Example"})
    [row] = requests(approval_db_engine, asked)
    assert row.timeout_decision == "decline"
    assert row.status == "pending"


@pytest.mark.parametrize("tool", ["ask_user", "request_approval"])
async def test_async_questions_owe_the_answer_on_the_next_turn(
    approval_db_engine: Engine, asked: dict[str, Any], tool: str
) -> None:
    """An async route has no inline reader, including after a repeat."""
    with Session(approval_db_engine) as db:
        route = db.get(models.ApprovalWorkflow, asked["workflow_id"])
        assert route
        route.async_approval_enabled = True
        db.commit()
    for _ in range(2):
        _, said = await ask(asked, tool_name=tool)
        assert json.loads(said)["status"] == "pending_approval"
        assert "Do not finish your turn" not in said
        assert "Nothing will wake" not in said
        [row] = requests(approval_db_engine, asked)
        assert row.rule_context and row.rule_context.get("wait_ended_at")
    assert asked["notify"].await_count == 1
