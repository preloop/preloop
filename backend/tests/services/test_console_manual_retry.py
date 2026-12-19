"""Exercise the direct retry decision without dispatch or a provider."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy.orm import Session

from preloop.api.endpoints import flows
from preloop.models import models
from preloop.models.crud.flow_feedback import RepairRetryConflictError
from preloop.services.flow_feedback import decide
from preloop.services.flow_feedback_provider import FeedbackState
from preloop.services.flow_trigger_service import FlowTriggerService


def test_manual_attempt_only_bypasses_the_turn_ceiling() -> None:
    """Check policy priority without attempting an actual repair."""
    now = datetime.now(UTC)
    thread = SimpleNamespace(
        policy={"max_turns": 2, "max_cost": 10, "max_no_progress": 1},
        turns=2,
        cost=0,
        no_progress=0,
        expires_at=now + timedelta(hours=1),
    )
    feedback = [SimpleNamespace(kind="review", head_sha="current")]
    state = FeedbackState("current", checks_passed=True)
    assert decide(thread, state, feedback, now=now)[1] == "turn_budget_exhausted"

    def manual() -> tuple[str, str | None]:
        return decide(thread, state, feedback, now=now, manual_retry=True)

    assert manual() == ("repair", None)
    assert thread.turns == 2
    thread.cost = 10
    assert manual()[1] == "cost_budget_exhausted"
    thread.cost = 0
    thread.no_progress = 1
    assert manual()[1] == "no_progress"
    thread.no_progress = 0
    thread.expires_at = now
    assert manual()[1] == "subscription_expired"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status", "event_type", "thread", "manual"),
    [
        ("FAILED", "implementation_feedback", True, True),
        ("TIMED_OUT", "implementation_feedback", True, True),
        ("TIMEOUT", "implementation_feedback", True, None),
        ("FAILED", "implementation_feedback", False, None),
        ("FAILED", "conversation", True, None),
        ("FAILED", "ordinary", False, False),
    ],
)
async def test_direct_retry_dispatch(
    status: str, event_type: str, thread: bool, manual: bool | None
) -> None:
    """Classify before dispatch and preserve the original authorization context."""
    user = models.User(id=uuid4(), account_id=uuid4(), username="example")
    original = models.FlowExecution(
        id=uuid4(),
        flow_id=uuid4(),
        status=status,
        trigger_event_details={
            "type": event_type,
            "_resume": {"thread_id": str(uuid4())} if thread else {},
        },
    )
    trigger = AsyncMock(side_effect=RepairRetryConflictError("Head changed"))
    with (
        patch.object(flows.crud_flow_execution, "get", return_value=original) as read,
        patch.object(flows.crud_flow, "get", return_value=MagicMock()),
        patch.object(FlowTriggerService, "trigger_flow", trigger),
        pytest.raises(HTTPException) as error,
    ):
        await flows.retry_flow_execution(
            db=MagicMock(), execution_id=original.id, current_user=user
        )
    assert read.call_args.kwargs["account_id"] == str(user.account_id)
    assert error.value.status_code == 409
    if manual is None:
        trigger.assert_not_awaited()
    else:
        trigger.assert_awaited_once()
        args = trigger.call_args.kwargs
        assert args["manual_repair"] is manual
        assert args["retry_of_execution_id"] == original.id
        assert args["authorization_context"].user is user
        assert error.value.detail == "Head changed"


def test_repair_reason_only_for_controller_rows(db_session: Session) -> None:
    """A conversation with the same result text must not offer a repair."""
    from preloop.models import crud
    from preloop.models.crud.base import CRUDBase

    for table in ("flow", "flow_execution"):
        db_session.connection().exec_driver_sql(
            f"CREATE TEMP TABLE {table} (LIKE {table} INCLUDING DEFAULTS) ON COMMIT DROP"
        )
    account = uuid4()
    publisher = uuid4()
    flow = CRUDBase(models.Flow).create(
        db_session,
        commit=False,
        obj_in=dict(
            account_id=account,
            name="Example",
            prompt_template="Example",
            agent_config={},
        ),
    )
    for event_type in ("conversation", "implementation_feedback"):
        CRUDBase(models.FlowExecution).create(
            db_session,
            commit=False,
            obj_in=dict(
                flow_id=flow.id,
                status="TIMED_OUT",
                trigger_event_details={
                    "type": event_type,
                    "_resume": {
                        "thread_id": str(uuid4()),
                        "resume_root": str(publisher),
                    },
                },
                result={"continuation": {"stop_reason": "repair_runtime_failed"}},
            ),
        )
    db_session.expunge_all()
    rows = crud.crud_flow_execution.get_multi(
        db_session, account_id=str(account), lightweight=True
    )
    assert len(rows) == 2
    assert {row.resume_of for row in rows} == {str(publisher)}
    assert {row.repair_stop_reason for row in rows} == {None, "repair_runtime_failed"}
