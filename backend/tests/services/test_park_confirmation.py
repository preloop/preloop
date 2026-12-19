"""A park confirmation describes this write, even if another claim follows."""

import asyncio
from types import SimpleNamespace
from unittest.mock import ANY, AsyncMock, Mock, call, patch

import pytest

from preloop.models.crud import crud_flow_execution


def _db(count: int) -> Mock:
    """Supply only the conditional update and its transaction boundary."""
    db = Mock(spec_set=["query", "commit", "rollback", "refresh"])
    db.query.return_value.filter.return_value.update.return_value = count
    return db


def _finalize(db: Mock, *, kind: str = "human") -> Mock:
    """Capture diagnostics with inert checkpoint and runtime boundaries."""
    from preloop.services import flow_orchestrator as module

    runner = Mock(
        spec_set=[
            "db",
            "execution_log",
            "tool_calls_count",
            "total_tokens",
            "estimated_cost",
            "_update_execution_log",
            "_sync_runtime_session",
        ],
        db=db,
        execution_log=SimpleNamespace(id="execution-1", status="RUNNING"),
        tool_calls_count=2,
        total_tokens=30,
        estimated_cost=0.5,
        _update_execution_log=AsyncMock(),
        _sync_runtime_session=Mock(),
    )
    with patch.object(module, "logger") as log:
        asyncio.run(
            module.FlowExecutionOrchestrator._finalize_park(
                runner,
                agent_result={"park": {"kind": kind, "compute_seconds": 17}},
                output_summary=None,
                merged_result={"checkpoint": True},
            )
        )
    runner._update_execution_log.assert_awaited_once_with(
        model_output_summary=None,
        failure_category=None,
        actions_taken_summary=None,
        mcp_usage_logs=None,
        result={"checkpoint": True},
        tool_calls_count=2,
        total_tokens=30,
        estimated_cost=0.5,
    )
    runner._sync_runtime_session.assert_called_once_with(ended_at=ANY)
    db.query.return_value.filter.return_value.update.assert_called_once()
    return log


@pytest.mark.parametrize("count, applied", [(1, True), (0, False), (-1, False)])
def test_park_acknowledges_only_one_match(count: int, applied: bool) -> None:
    db = _db(count)
    assert (
        crud_flow_execution.confirm_park(
            db, execution_id="execution-1", compute_seconds=17, commit=False
        )
        is applied
    )
    db.commit.assert_not_called()


@pytest.mark.parametrize(
    "status", ["STOPPED", "RUNNING", "WAITING_FOR_HUMAN", "RESUMING"]
)
def test_refresh_cannot_turn_a_missed_update_into_confirmation(status: str) -> None:
    db = _db(0)
    db.refresh.side_effect = lambda row: setattr(row, "status", status)
    log = _finalize(db)
    db.commit.assert_called_once_with()
    db.refresh.assert_called_once()
    db.rollback.assert_not_called()
    log.info.assert_not_called()
    log.warning.assert_called_once()
    assert "retry" not in str(log.mock_calls).lower()


def test_committed_park_can_already_have_a_continuation() -> None:
    db = _db(1)
    db.refresh.side_effect = lambda row: setattr(row, "status", "RESUMING")
    log = _finalize(db, kind="children")
    db.commit.assert_called_once_with()
    db.refresh.assert_called_once()
    values = db.query.return_value.filter.return_value.update.call_args.args[0]
    assert "WAITING_FOR_CHILDREN" in values.values()
    assert 17 in values.values()
    log.info.assert_called_once()
    assert "confirmed" in log.info.call_args.args[0].lower()


@pytest.mark.parametrize("failure", ["update", "commit"])
def test_failed_confirmation_rolls_back_before_refresh(failure: str) -> None:
    db = _db(1)
    update = db.query.return_value.filter.return_value.update
    operation = update if failure == "update" else db.commit
    operation.side_effect = RuntimeError("private detail")
    log = _finalize(db)
    assert db.method_calls[-2:] == [call.rollback(), call.refresh(ANY)]
    log.info.assert_not_called()
    log.error.assert_called_once()
    assert "retry" not in str(log.mock_calls).lower()
    assert "private detail" not in str(log.mock_calls)


@pytest.mark.parametrize("count", [0, 1])
def test_refresh_failure_does_not_change_the_acknowledgement(count: int) -> None:
    def expire(row: SimpleNamespace) -> None:
        del row.id
        raise RuntimeError("refresh failed")

    db = _db(count)
    db.refresh.side_effect = expire
    log = _finalize(db)
    db.rollback.assert_called_once_with()
    assert log.info.call_count == count
    assert "execution-1" in str(log.mock_calls)


def test_failed_rollback_does_not_escape_as_a_terminal_error() -> None:
    db = _db(1)
    db.commit.side_effect = RuntimeError("commit failed")
    db.rollback.side_effect = RuntimeError("rollback failed")
    log = _finalize(db)
    db.refresh.assert_not_called()
    log.info.assert_not_called()
    assert "rollback" in str(log.error.mock_calls).lower()
