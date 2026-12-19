"""Votes, routing and agent refusal are shared by the Inbox, Home and notices."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import HTTPException, Response
from sqlalchemy.orm import Session

from preloop.api.endpoints.console_navigation import operator_id
from preloop.models import models
from preloop.models.crud import console_inbox as crud
from preloop.models.crud import crud_chat

DECIDER = crud.InboxAccess(view_approvals=True, decide_approvals=True)


def held(
    db: Session,
    user: models.User,
    *,
    users: list | None = None,
    teams: list | None = None,
    responses: list | None = None,
) -> models.ApprovalRequest:
    """Add one pending call under a workflow routed as given."""
    flow = models.ApprovalWorkflow(
        account_id=user.account_id,
        name=f"Route {uuid4().hex[:6]}",
        approval_type="standard",
        approver_user_ids=users,
        approver_team_ids=teams,
    )
    db.add(flow)
    db.flush()
    now = datetime.now(UTC).replace(tzinfo=None)
    row = models.ApprovalRequest(
        account_id=user.account_id,
        approval_workflow_id=flow.id,
        execution_id=uuid4().hex,
        tool_name="example_write",
        tool_args={"path": "/tmp/example"},
        requested_at=now,
        expires_at=now + timedelta(minutes=10),
        approval_token=uuid4().hex,
        responses=responses,
    )
    db.add(row)
    db.flush()
    return row


def waiting_ids(db: Session, user: models.User) -> set[str]:
    """Request ids routed to this person and still waiting on them."""
    items, _ = crud.read_page(db, user, DECIDER)
    return {i["evidence"]["request_id"] for i in items if i["eligible"]}


@pytest.mark.parametrize(
    "route", ["nobody", "me", "other", "my_team", "other_team", "me_and_other_team"]
)
def test_routing_matches_the_notice_eligibility(
    db_session: Session, test_user: models.User, route: str
) -> None:
    """The Inbox routes exactly the requests a chat or phone notice would."""
    mine = models.Team(account_id=test_user.account_id, name=f"Mine {uuid4().hex}")
    theirs = models.Team(account_id=test_user.account_id, name=f"Theirs {uuid4().hex}")
    db_session.add_all([mine, theirs])
    db_session.flush()
    db_session.add(models.TeamMembership(team_id=mine.id, user_id=test_user.id))
    db_session.flush()
    users, teams = {
        "nobody": (None, None),
        "me": ([test_user.id], None),
        "other": ([uuid4()], None),
        "my_team": (None, [mine.id]),
        "other_team": (None, [theirs.id]),
        "me_and_other_team": ([test_user.id], [theirs.id]),
    }[route]
    row = held(db_session, test_user, users=users, teams=teams)
    expected = crud_chat.eligible_approver(db_session, test_user, row.id)
    assert (str(row.id) in waiting_ids(db_session, test_user)) is expected


def test_partial_quorum_is_shared(db_session: Session, test_user: models.User) -> None:
    """Another approver's vote leaves the request waiting on me; mine moves it."""
    other = {"user_id": str(uuid4()), "approved": True}
    row = held(db_session, test_user, responses=[other])
    assert str(row.id) in waiting_ids(db_session, test_user)
    before = crud.read_counts(db_session, test_user, DECIDER)["waiting"]
    row.responses = [other, {"user_id": str(test_user.id), "approved": False}]
    db_session.flush()
    assert str(row.id) not in waiting_ids(db_session, test_user)
    assert crud.read_counts(db_session, test_user, DECIDER)["waiting"] == before - 1
    decided, _ = crud.read_page(db_session, test_user, DECIDER, state="decided")
    item = next(i for i in decided if i["evidence"]["request_id"] == str(row.id))
    assert item["evidence"]["my_vote"] is False
    assert len(item["evidence"]["votes"]) == 2


def test_revision_changes_with_each_vote(
    db_session: Session, test_user: models.User
) -> None:
    """A stale screen can tell the request changed before it decides."""
    row = held(db_session, test_user)
    first = crud.read_page(db_session, test_user, DECIDER)[0][0]["revision"]
    row.responses = [{"user_id": str(uuid4()), "approved": True}]
    db_session.flush()
    assert crud.read_page(db_session, test_user, DECIDER)[0][0]["revision"] != first


def test_agent_key_cannot_read_the_inbox() -> None:
    """An agent's API key never reaches the routed queue, so it cannot self-approve."""
    user = SimpleNamespace(_auth_api_key=object())
    request = SimpleNamespace(state=SimpleNamespace())
    with pytest.raises(HTTPException) as refused:
        operator_id(request, Response(), user)  # type: ignore[arg-type]
    assert refused.value.status_code == 403
