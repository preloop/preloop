"""The routed Inbox authorizes and routes before it sorts, counts and pages."""

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from preloop.api.endpoints import console_inbox as api
from preloop.models import models
from preloop.models.crud import console_inbox as crud

INBOX = "/api/v1/console/inbox"
COUNT = "/api/v1/console/inbox/count"
EVERYTHING = crud.InboxAccess(
    view_approvals=True,
    decide_approvals=True,
    manage_agents=True,
    view_flows=True,
    view_cost=True,
    manage_budgets=True,
)


def workflow(
    db: Session,
    user: models.User,
    *,
    users: list[Any] | None = None,
    teams: list[Any] | None = None,
) -> models.ApprovalWorkflow:
    """Add an approval workflow routed to the given people or teams."""
    row = models.ApprovalWorkflow(
        account_id=user.account_id,
        name=f"Refunds {uuid4().hex[:6]}",
        approval_type="standard",
        approver_user_ids=users,
        approver_team_ids=teams,
    )
    db.add(row)
    db.flush()
    return row


def request(
    db: Session,
    user: models.User,
    flow: models.ApprovalWorkflow,
    *,
    expires_in: timedelta | None = timedelta(minutes=10),
    requested_ago: timedelta = timedelta(minutes=1),
    **values: Any,
) -> models.ApprovalRequest:
    """Add one held call with complete arguments."""
    now = utcnow()
    fields: dict[str, Any] = {
        "tool_name": "stripe_create_refund",
        "tool_args": {"amount": 24000, "currency": "gbp", "customer": "cus_example"},
        "managed_agent_name": "Example agent",
        "requested_at": now - requested_ago,
        "expires_at": None if expires_in is None else now + expires_in,
        "approval_token": uuid4().hex,
        **values,
    }
    row = models.ApprovalRequest(
        account_id=user.account_id,
        approval_workflow_id=flow.id,
        execution_id=uuid4().hex,
        **fields,
    )
    db.add(row)
    db.flush()
    return row


def utcnow() -> datetime:
    """Naive UTC, as approval timestamps are stored."""
    return datetime.now(UTC).replace(tzinfo=None)


def page(db: Session, user: models.User, **kwargs: Any) -> list[dict[str, Any]]:
    """Read one page with full access unless told otherwise."""
    access = kwargs.pop("access", EVERYTHING)
    items, _ = crud.read_page(db, user, access, **kwargs)
    return items


def ids(items: list[dict[str, Any]]) -> list[str]:
    """The request ids of approval rows, in order."""
    return [i["evidence"]["request_id"] for i in items if "request_id" in i["evidence"]]


def test_routing_by_person_team_and_unnamed(
    db_session: Session, test_user: models.User
) -> None:
    """Named person, a team of theirs and an unnamed workflow route; others do not."""
    other = uuid4()
    team = models.Team(account_id=test_user.account_id, name=f"Ops {uuid4().hex}")
    db_session.add(team)
    db_session.flush()
    db_session.add(models.TeamMembership(team_id=team.id, user_id=test_user.id))
    db_session.flush()
    mine = request(
        db_session, test_user, workflow(db_session, test_user, users=[test_user.id])
    )
    teamed = request(
        db_session, test_user, workflow(db_session, test_user, teams=[team.id])
    )
    unnamed = request(db_session, test_user, workflow(db_session, test_user))
    elsewhere = request(
        db_session, test_user, workflow(db_session, test_user, users=[other])
    )
    routed = set(ids(page(db_session, test_user)))
    assert {str(mine.id), str(teamed.id), str(unnamed.id)} <= routed
    assert str(elsewhere.id) not in routed
    assert (
        crud.read_counts(db_session, test_user, EVERYTHING)["by_kind"]["approvals"] == 3
    )


def test_without_permission_nothing_is_routed(
    db_session: Session, test_user: models.User
) -> None:
    """Without approval rights there is no item, no count and no decided row."""
    request(db_session, test_user, workflow(db_session, test_user))
    none = crud.InboxAccess()
    assert page(db_session, test_user, access=none) == []
    assert page(db_session, test_user, access=none, state="decided") == []
    assert crud.read_counts(db_session, test_user, none)["waiting"] == 0
    readonly = crud.InboxAccess(view_approvals=True)
    assert page(db_session, test_user, access=readonly) == []


def test_partial_vote_moves_to_decided_with_my_vote(
    db_session: Session, test_user: models.User
) -> None:
    """A prior vote never invites another; it shows under Decided as mine."""
    flow = workflow(db_session, test_user)
    flow.approvals_required = 2
    row = request(
        db_session,
        test_user,
        flow,
        responses=[{"user_id": str(test_user.id), "approved": True}],
    )
    assert str(row.id) not in ids(page(db_session, test_user))
    decided = page(db_session, test_user, state="decided")
    item = next(i for i in decided if i["evidence"]["request_id"] == str(row.id))
    assert item["evidence"]["my_vote"] is True
    assert item["evidence"]["status"] == "pending"
    assert item["eligible"] is False


def test_read_only_requester_sees_own_request_waiting_on_others(
    db_session: Session, test_user: models.User
) -> None:
    """Own requests are listed, never decidable by their requester, never counted."""
    key = models.ApiKey(
        account_id=test_user.account_id,
        user_id=test_user.id,
        name="laptop",
        key_hash=uuid4().hex,
    )
    db_session.add(key)
    db_session.flush()
    own = request(
        db_session, test_user, workflow(db_session, test_user), api_key_id=key.id
    )
    routed = request(db_session, test_user, workflow(db_session, test_user))
    items = page(db_session, test_user)
    assert ids(items) == [str(routed.id), str(own.id)]
    assert items[1]["eligible"] is False and items[1]["evidence"]["own"] is True
    counts = crud.read_counts(db_session, test_user, EVERYTHING)
    assert counts["by_kind"]["approvals"] == 1 and counts["mine"] == 1


def test_expiry_is_decided_not_denied(
    db_session: Session, test_user: models.User
) -> None:
    """A request past its deadline leaves Waiting and reads as expired."""
    row = request(
        db_session,
        test_user,
        workflow(db_session, test_user),
        expires_in=timedelta(minutes=-1),
    )
    assert str(row.id) not in ids(page(db_session, test_user))
    item = page(db_session, test_user, state="decided")[0]
    assert item["evidence"]["status"] == "expired"


def test_order_deadline_then_oldest_then_id(
    db_session: Session, test_user: models.User
) -> None:
    """Nearest deadline first; identical deadlines fall back to age, then id."""
    flow = workflow(db_session, test_user)
    deadline = utcnow() + timedelta(minutes=5)
    later = request(db_session, test_user, flow, expires_in=timedelta(minutes=30))
    newer = request(db_session, test_user, flow, requested_ago=timedelta(minutes=1))
    older = request(db_session, test_user, flow, requested_ago=timedelta(minutes=9))
    twin = request(db_session, test_user, flow, requested_ago=timedelta(minutes=9))
    for row in (newer, older, twin):
        row.expires_at = deadline
    twin.requested_at = older.requested_at
    db_session.flush()
    first, second = sorted([older, twin], key=lambda r: f"approval:{r.id}")
    assert ids(page(db_session, test_user)) == [
        str(first.id),
        str(second.id),
        str(newer.id),
        str(later.id),
    ]


@pytest.mark.parametrize("state", ["waiting", "decided"])
def test_fifty_row_boundary_pages_without_gaps(
    db_session: Session, test_user: models.User, state: str
) -> None:
    """Fifty-one rows page as fifty and one, with no repeat and no gap."""
    flow = workflow(db_session, test_user)
    rows = []
    for index in range(51):
        row = request(
            db_session, test_user, flow, requested_ago=timedelta(seconds=index)
        )
        if state == "decided":
            row.status = "approved"
            # Ten share one decision time to exercise the id tie-break.
            row.resolved_at = utcnow() - timedelta(seconds=index // 10)
        rows.append(row)
    db_session.flush()
    first, cursor = crud.read_page(db_session, test_user, EVERYTHING, state=state)
    assert len(first) == 50 and cursor
    second, end = crud.read_page(
        db_session, test_user, EVERYTHING, state=state, cursor=cursor
    )
    assert len(second) == 1 and end is None
    seen = ids(first) + ids(second)
    assert sorted(seen) == sorted(str(r.id) for r in rows)
    counts = crud.read_counts(db_session, test_user, EVERYTHING)
    assert counts["waiting" if state == "waiting" else "decided"] == 51


def test_kind_filter_and_questions(db_session: Session, test_user: models.User) -> None:
    """Questions are their own kind and filter independently of approvals."""
    flow = workflow(db_session, test_user)
    call = request(db_session, test_user, flow)
    question = request(
        db_session, test_user, flow, item_kind="question", summary="Which region?"
    )
    assert ids(page(db_session, test_user, kind="approvals")) == [str(call.id)]
    asked = page(db_session, test_user, kind="questions")
    assert ids(asked) == [str(question.id)]
    assert asked[0]["evidence"]["question"] == "Which region?"
    counts = crud.read_counts(db_session, test_user, EVERYTHING)["by_kind"]
    assert counts["questions"] == 1 and counts["approvals"] == 1


def test_complete_arguments_and_consequence_facts(
    db_session: Session, test_user: models.User
) -> None:
    """The decision view gets every permitted argument, not a summary."""
    args = {"amount": 24000, "note": "x" * 5000}
    request(db_session, test_user, workflow(db_session, test_user), tool_args=args)
    evidence = page(db_session, test_user)[0]["evidence"]
    assert evidence["arguments"] == args
    assert evidence["tool"] == "stripe_create_refund"
    assert evidence["agent"] == "Example agent"


def test_search_and_bad_cursor(db_session: Session, test_user: models.User) -> None:
    """Search narrows rows and counts alike; a foreign cursor is refused."""
    flow = workflow(db_session, test_user)
    request(db_session, test_user, flow, tool_name="github_merge")
    request(db_session, test_user, flow)
    assert len(page(db_session, test_user, search="merge")) == 1
    assert (
        crud.read_counts(db_session, test_user, EVERYTHING, search="merge")["by_kind"][
            "approvals"
        ]
        == 1
    )
    decided_cursor = crud.encode_cursor([-1, "approval:x"])
    with pytest.raises(ValueError):
        crud.read_page(db_session, test_user, EVERYTHING, cursor=decided_cursor)


def test_api_reads_page_and_count(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """The endpoints return the same routed count the list pages through."""
    flow = workflow(db_session, test_user)
    for _ in range(3):
        request(db_session, test_user, flow)
    body = client.get(INBOX, params={"limit": 2}).json()
    assert len(body["items"]) == 2 and body["next_cursor"]
    rest = client.get(INBOX, params={"cursor": body["next_cursor"]}).json()
    assert len(rest["items"]) == 1
    count = client.get(COUNT).json()
    assert count["waiting"] == 3 and count["by_kind"]["approvals"] == 3
    assert client.get(INBOX, params={"kind": "nonsense"}).status_code == 422
    assert client.get(INBOX, params={"cursor": "!!"}).status_code == 422


def test_api_scopes_by_permission(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A member without approval rights sees no routed approval in list or count."""
    request(db_session, test_user, workflow(db_session, test_user))
    monkeypatch.setattr(api, "members_have_full_access", lambda: False)
    monkeypatch.setattr(api, "get_user_permissions", lambda *_: ["view_flows"])
    assert client.get(INBOX).json()["items"] == []
    assert client.get(COUNT).json()["waiting"] == 0


def test_ask_user_carries_its_options(
    db_session: Session, test_user: models.User
) -> None:
    """A question from ask_user is a question with its options and free text."""
    request(
        db_session,
        test_user,
        workflow(db_session, test_user),
        tool_name="ask_user",
        tool_args={"question": "Which region?", "options": ["eu", "us"]},
    )
    asked = page(db_session, test_user, kind="questions")
    assert asked[0]["evidence"]["question"] == "Which region?"
    assert asked[0]["evidence"]["options"] == ["eu", "us"]
    assert asked[0]["evidence"]["allow_free_text"] is True
    assert page(db_session, test_user, kind="approvals") == []
