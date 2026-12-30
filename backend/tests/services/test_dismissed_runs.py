"""A dismissed request ends the runs behind it and starts nothing."""

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import AsyncMock

import pytest
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import crud_approval_request, crud_flow_execution
from preloop.models.crud.flow_execution import FlowExecution
from preloop.services import approval_park
from preloop.services.flow_child_wait import resume_parent_if_ready
from preloop.utils.approval_closure import DISMISSED, closure
from tests.api.console_inbox_support import workflow
from tests.bound_session import bound_session_factory
from tests.park_chain import make_chain, make_flow

pytestmark = pytest.mark.asyncio


@pytest.fixture(autouse=True)
def dispatched(db_session: Session, monkeypatch: pytest.MonkeyPatch) -> AsyncMock:
    """Use the test transaction everywhere, and catch anything that starts."""
    monkeypatch.setattr(
        "preloop.models.db.session.get_session_factory",
        lambda: bound_session_factory(db_session),
    )
    dispatch = AsyncMock()
    monkeypatch.setattr(
        "preloop.services.flow_execution_dispatcher.dispatch_execute", dispatch
    )
    return dispatch


def dismissed_request(
    db: Session, user: models.User, run: FlowExecution, *, parked: bool = True
) -> models.ApprovalRequest:
    """A request of this run that a person closed after the run parked on it."""
    row: models.ApprovalRequest = crud_approval_request.create(
        db,
        obj_in={
            "account_id": user.account_id,
            "approval_workflow_id": workflow(db, user).id,
            "tool_name": "example_write",
            "tool_args": {},
            "execution_id": str(run.id),
        },
    )
    if parked:
        park(db, run, row.id)
    row.status = "cancelled"
    row.resolved_at = datetime.now(UTC).replace(tzinfo=None)
    row.rule_context = {"closure": closure(DISMISSED, user.id)}
    db.commit()
    return row


def runs(db: Session) -> int:
    """How many runs exist."""
    return db.query(models.FlowExecution).count()


def park(db: Session, run: FlowExecution, wait: Any, kind: str = "human") -> None:
    """Park a run as the platform does: the request, then the confirmation."""
    crud_flow_execution.request_park(
        db,
        execution_id=run.id,
        approval_request_id=wait,
        expires_at=datetime.now(UTC) + timedelta(hours=1),
        kind=kind,
    )
    crud_flow_execution.confirm_park(
        db, execution_id=run.id, compute_seconds=60, kind=kind
    )
    db.refresh(run)


async def test_a_parked_run_ends_as_cancelled(
    db_session: Session, test_user: models.User, dispatched: AsyncMock
) -> None:
    """The whole chain ends. Neither the decision path nor the sweep resumes it."""
    flow = make_flow(db_session, test_user.account_id)
    chain = make_chain(db_session, flow, 2)
    run = chain[-1]
    request = dismissed_request(db_session, test_user, run)
    before = runs(db_session)

    for _ in range(2):
        assert await approval_park.resume_parked_executions(request.id) == []
    for row in chain:
        db_session.refresh(row)
        assert row.status == "STOPPED"
        assert row.failure_category == "cancelled"
    assert run.stop_source == DISMISSED
    assert "dismissed" in run.error_message
    assert run.resume_execution_id is None
    assert runs(db_session) == before
    dispatched.assert_not_awaited()


async def test_a_run_waiting_for_the_dismissed_one_does_not_resume(
    db_session: Session, test_user: models.User, dispatched: AsyncMock
) -> None:
    """A parent is not started again by the end of its dismissed child."""
    flow = make_flow(db_session, test_user.account_id)
    [parent] = make_chain(db_session, flow, 1)
    [child] = make_chain(db_session, flow, 1)
    child.parent_execution_id = child.root_execution_id = parent.id
    db_session.flush()
    park(db_session, parent, uuid.uuid4(), kind="children")
    request = dismissed_request(db_session, test_user, child)
    before = runs(db_session)

    await approval_park.resume_parked_executions(request.id)
    assert await resume_parent_if_ready(parent.id) is None
    for row in (parent, child):
        db_session.refresh(row)
        assert (row.status, row.stop_source) == ("STOPPED", DISMISSED)
    assert runs(db_session) == before
    dispatched.assert_not_awaited()


@pytest.mark.parametrize(
    ("reference", "status"),
    [(None, "STOPPED"), ("runner:queued:example", "STOPPED"), ("runner:job", None)],
)
async def test_runner_consent_ends_a_run_that_has_no_runner_yet(
    db_session: Session,
    test_user: models.User,
    dispatched: AsyncMock,
    reference: str | None,
    status: str | None,
) -> None:
    """A run that a runner already took is not touched."""
    flow = make_flow(db_session, test_user.account_id)
    [run] = make_chain(db_session, flow, 1)
    run.agent_session_reference = reference
    request = dismissed_request(db_session, test_user, run, parked=False)
    db_session.add(
        models.OwnerConsent(
            account_id=test_user.account_id,
            approval_request_id=request.id,
            owner_user_id=test_user.id,
            action="runner_flow",
            subject_id=str(uuid.uuid4()),
            request_key=str(run.id),
        )
    )
    db_session.commit()
    await approval_park.cancel_unleased_execution(request.id)
    db_session.refresh(run)
    assert run.status == (status or "RUNNING")
    dispatched.assert_not_awaited()
