"""The end of a session closes the calls that only its hook could still use."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud.session_end_approvals import NATIVE_PARK_MARKER
from preloop.models.db.session import SyncApprovalSession
from preloop.services import native_flow_park, session_end_approvals
from preloop.services.approval_service import ApprovalService
from preloop.utils.approval_closure import closed_reason
from preloop.utils.approval_origin import EXTERNAL_GRANT_MARKER, TOOL_ORIGIN_MARKER
from tests.api.console_inbox_support import request, workflow

NATIVE = {TOOL_ORIGIN_MARKER: "native", "command": "make example"}


@pytest.fixture(autouse=True)
def _one_transaction(db_session: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    """Run the async service on the fixture transaction."""

    @asynccontextmanager
    async def opened() -> AsyncIterator[SyncApprovalSession]:
        yield SyncApprovalSession(db_session)

    monkeypatch.setattr(session_end_approvals, "get_async_db_session", opened)


def runtime(
    db: Session, user: models.User, source_id: str = "", **values: Any
) -> models.RuntimeSession:
    """Add a session that its SessionEnd hook ended, unless told otherwise."""
    now = datetime.now(UTC)
    row = models.RuntimeSession(
        **{
            "account_id": user.account_id,
            "session_source_type": "claude_code",
            "session_source_id": source_id or uuid4().hex,
            "started_at": now - timedelta(hours=1),
            "last_activity_at": now,
            "ended_at": now,
            "turn_state": "ended",
        }
        | values
    )
    db.add(row)
    db.flush()
    return row


@pytest.mark.asyncio
async def test_only_what_the_hook_waited_for_is_closed(
    db_session: Session, test_user: models.User
) -> None:
    """A request that somebody can still use after the end stays open."""
    route = workflow(db_session, test_user)
    ended = runtime(db_session, test_user, "agent:one")
    subagent = runtime(
        db_session,
        test_user,
        "agent:one:sub",
        parent_session_id=ended.id,
        ended_at=None,
        turn_state=None,
    )
    worker = runtime(
        db_session,
        test_user,
        "agent:two",
        parent_session_id=ended.id,
        ended_at=None,
        turn_state=None,
    )
    # Quiet for long is not over: a hook that waits looks the same.
    quiet = runtime(db_session, test_user, turn_state="waiting_for_approval")

    def ask(session: models.RuntimeSession, **values: Any) -> models.ApprovalRequest:
        row = request(db_session, test_user, route)
        row.runtime_session_id = session.id
        row.execution_id = None
        row.tool_args = NATIVE
        for name, value in values.items():
            setattr(row, name, value)
        db_session.flush()
        return row

    gone = [ask(ended), ask(subagent)]
    kept = [
        ask(worker),
        ask(quiet),
        ask(ended, tool_args={"command": "a call Preloop runs itself"}),
        ask(ended, tool_args={**NATIVE, NATIVE_PARK_MARKER: "x"}),
        ask(ended, tool_args={**NATIVE, EXTERNAL_GRANT_MARKER: "x"}),
        ask(ended, item_kind="decide"),
        ask(ended, execution_id=uuid4().hex),
    ]
    closed = await session_end_approvals.close_left_approvals(
        account_id=test_user.account_id
    )
    assert closed == len(gone)
    for row in gone:
        db_session.refresh(row)
        assert (row.status, closed_reason(row)) == ("expired", "session_ended")
        assert row.approver_comment == "Expired: the session ended"
        assert not row.responses
    for row in kept:
        db_session.refresh(row)
        assert (row.status, closed_reason(row)) == ("pending", None)


@pytest.mark.asyncio
async def test_a_decision_that_came_first_stands(
    db_session: Session, test_user: models.User
) -> None:
    """The end of the session does not overwrite an answer."""
    row = request(db_session, test_user, workflow(db_session, test_user))
    row.runtime_session_id = runtime(db_session, test_user).id
    row.tool_args = NATIVE
    row.status = "approved"
    db_session.flush()
    service = ApprovalService(SyncApprovalSession(db_session), "http://localhost")
    after = await service.expire_request(
        row.id, reason="session_ended", detail="x", closed_as="session_ended"
    )
    assert after is not None
    assert (after.status, closed_reason(after)) == ("approved", None)
    assert await session_end_approvals.close_left_approvals() == 0


def test_the_park_marker_is_the_one_the_hook_sets() -> None:
    """The query layer cannot import the service that owns the name."""
    assert NATIVE_PARK_MARKER == native_flow_park.NATIVE_PARK_MARKER
