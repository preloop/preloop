"""Lifecycle decisions for the original execution during a park continuation."""

from datetime import datetime, timezone
from types import SimpleNamespace
from typing import cast
from unittest.mock import Mock, patch
from uuid import UUID

from preloop.services import flow_orchestrator as module

_EXECUTION = UUID(int=1)
_ATTEMPT = UUID(int=2)
_REQUEST = UUID(int=3)
_CONTINUATION = UUID(int=4)
_PARKED_AT = datetime(2026, 1, 1, tzinfo=timezone.utc)


def _row(**changes: object) -> SimpleNamespace:
    """Build committed metadata for a claimed park on the original execution."""
    values = dict(
        id=_EXECUTION,
        runtime_attempt_id=_ATTEMPT,
        status="RESUMING",
        park_request_id=_REQUEST,
        parked_at=_PARKED_AT,
        park_kind="human",
        resume_execution_id=None,
    )
    return SimpleNamespace(**{**values, **changes})


def _eligible(
    row: SimpleNamespace | None,
    *,
    attempt: UUID | None = _ATTEMPT,
    for_attempt: bool = True,
    unreadable: bool = False,
    execution_id: UUID | None = _EXECUTION,
) -> bool:
    """Read only the state predicate, starting with a stale cached wait."""
    cached = _row(id=execution_id, status="WAITING_FOR_HUMAN")
    db = Mock()

    def refresh(record: SimpleNamespace) -> None:
        assert record is cached
        if unreadable:
            raise RuntimeError("unavailable")
        assert row is not None
        vars(record).update(vars(row))

    db.refresh.side_effect = refresh
    owner = cast(
        module.FlowExecutionOrchestrator,
        SimpleNamespace(execution_log=cached, _runtime_attempt_id=attempt, db=db),
    )
    select = module.FlowExecutionOrchestrator._execution_reached_terminal_state
    with patch.object(
        module.crud_flow_execution, "get", return_value=None if row is None else cached
    ) as read:
        result = select(owner, for_attempt=True) if for_attempt else select(owner)
    read.assert_called_once_with(db, id=execution_id)
    assert db.refresh.call_count == int(row is not None)
    return result


def test_released_attempt_survives_claim_and_link() -> None:
    """The original attempt stays released on either side of the link write."""
    for kind in ("human", "children", None):
        for link in (None, _CONTINUATION):
            row = _row(park_kind=kind, resume_execution_id=link)
            assert _eligible(row)
            assert not _eligible(row, for_attempt=False)


def test_release_is_bound_to_the_original_attempt() -> None:
    """A different execution or a replacement attempt cannot inherit release."""
    assert not _eligible(_row(id=_CONTINUATION))
    assert not _eligible(
        _row(id=None, resume_execution_id=_CONTINUATION), execution_id=None
    )
    assert not _eligible(_row(runtime_attempt_id=UUID(int=5)))
    assert not _eligible(_row(runtime_attempt_id=None))
    assert not _eligible(_row(), attempt=None)
    assert not _eligible(_row(runtime_attempt_id=None), attempt=None)
    assert not _eligible(_row(resume_execution_id=_EXECUTION))


def test_unproven_release_keeps_the_existing_guard() -> None:
    """A claim or a link alone cannot prove that the original attempt ended."""
    for link in (None, _CONTINUATION):
        assert not _eligible(_row(parked_at=None, resume_execution_id=link))
        assert not _eligible(_row(park_request_id=None, resume_execution_id=link))
    assert not _eligible(_row(park_kind="unknown"))
    assert not _eligible(_row(parked_at=True))
    assert not _eligible(_row(park_request_id=""))
    assert not _eligible(None)
    assert not _eligible(_row(), unreadable=True)


def test_unrelated_states_keep_their_existing_decisions() -> None:
    """Only the attempt decision for a confirmed, claimed park changes."""
    for status in ("PENDING", "QUEUED", "INITIALIZING", "STARTING", "RUNNING", ""):
        assert not _eligible(_row(status=status, resume_execution_id=_CONTINUATION))
    for status in (
        "SUCCEEDED",
        "FAILED",
        "STOPPED",
        "CANCELLED",
        "WAITING_FOR_HUMAN",
        "WAITING_FOR_CHILDREN",
    ):
        row = _row(status=status, parked_at=None, runtime_attempt_id=None)
        assert _eligible(row, attempt=None)
        assert _eligible(row, for_attempt=False)
