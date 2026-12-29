"""The routed Inbox authorizes and routes before it sorts, counts and pages."""

from dataclasses import replace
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


def test_who_waits_comes_first_then_the_newest(
    db_session: Session, test_user: models.User
) -> None:
    """A deadline nobody waits for says nothing about the order."""
    flow = workflow(db_session, test_user)
    gone = {"rule_context": {"caller_stopped_at": "2026-01-01T00:00:00+00:00"}}
    old = request(
        db_session, test_user, flow, requested_ago=timedelta(minutes=9), **gone
    )
    new = request(
        db_session,
        test_user,
        flow,
        requested_ago=timedelta(minutes=5),
        expires_in=timedelta(minutes=50),
        **gone,
    )
    waits = request(db_session, test_user, flow, expires_in=timedelta(minutes=60))
    open_end = request(db_session, test_user, flow, expires_in=None)
    expected = [str(row.id) for row in (waits, open_end, new, old)]
    items = page(db_session, test_user)
    assert ids(items) == expected
    states = [item["asker"]["state"] for item in items]
    assert states == ["waiting", "waiting", "ended", "ended"]
    # The database pages in the same order as the list is merged in.
    paged, cursor = [], None
    while True:
        found, cursor = crud.read_page(
            db_session, test_user, EVERYTHING, limit=1, cursor=cursor
        )
        paged += ids(found)
        if not cursor:
            break
    assert paged == expected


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


@pytest.mark.parametrize("hidden", [None, "reference_only", "tool_args_redacted"])
@pytest.mark.parametrize("key", ["sql_inspection", "code_inspection"])
def test_inspection_follows_argument_visibility(
    db_session: Session, test_user: models.User, hidden: str | None, key: str
) -> None:
    """The Inbox may outline only the arguments visible to the reviewer."""
    reading = {
        "complete": True,
        "statements" if key == "sql_inspection" else "requests": [],
    }
    context: dict[str, Any] = {key: reading}
    if hidden:
        context[hidden] = True
    request(
        db_session, test_user, workflow(db_session, test_user), rule_context=context
    )
    evidence = page(db_session, test_user)[0]["evidence"]
    assert evidence["arguments_complete"] is (hidden is None)
    if hidden:
        assert "inspection" not in evidence
    else:
        assert evidence["inspection"] == reading


def test_only_complete_inputs_can_be_decided_inline(
    db_session: Session, test_user: models.User
) -> None:
    """Distinguish a no-argument call from unavailable or protected input."""
    from preloop.services.sensitive_data.reference import (
        REFERENCE_MARKER,
        SEALED_ARGS_KEY,
    )

    flow = workflow(db_session, test_user)
    for name, args in [
        ("empty", {}),
        ("missing", None),
        ("reference", {REFERENCE_MARKER: True}),
        ("sealed", {SEALED_ARGS_KEY: "withheld"}),
    ]:
        request(db_session, test_user, flow, tool_name=name, tool_args=args)
    rows = {r["evidence"]["tool"]: r["evidence"] for r in page(db_session, test_user)}
    assert rows["empty"]["arguments_complete"] is True
    assert rows["sealed"]["arguments"] == {}
    for name in ("missing", "reference", "sealed"):
        assert rows[name]["arguments_complete"] is False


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


def test_decided_all_time_reaches_older_rows_in_pages(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """``all`` lifts the lower bound, stays paged and is never the default."""
    flow = workflow(db_session, test_user)
    old = request(
        db_session,
        test_user,
        flow,
        status="approved",
        requested_ago=timedelta(days=500),
        expires_in=None,
        resolved_at=utcnow() - timedelta(days=499),
    )
    for _ in range(50):
        request(db_session, test_user, flow, status="approved", resolved_at=utcnow())
    query = {"state": "decided", "kind": "approvals"}
    assert client.get(COUNT, params=query).json()["decided"] == 50
    assert client.get(COUNT, params={**query, "range": "1y"}).json()["decided"] == 50
    query["range"] = "all"
    assert client.get(COUNT, params=query).json()["decided"] == 51
    first = client.get(INBOX, params=query).json()
    assert len(first["items"]) == 50
    last = client.get(INBOX, params={**query, "cursor": first["next_cursor"]}).json()
    assert ids(last["items"]) == [str(old.id)]


def test_decided_filters_cover_history_and_bind_cursor(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Options precede paging and cursors cannot cross filter boundaries."""
    flow = workflow(db_session, test_user)
    for _ in range(51):
        request(db_session, test_user, flow, status="approved", tool_name="publish")
    request(db_session, test_user, flow, status="cancelled", tool_name="export")
    request(db_session, test_user, flow, status="declined", tool_name="publish")
    request(db_session, test_user, flow, status="approved", tool_name="ask_user")
    request(
        db_session,
        test_user,
        workflow(db_session, test_user, users=[uuid4()]),
        status="approved",
        tool_name="hidden",
    )
    filters = {
        "state": "decided",
        "kind": "approvals",
        "tool": "publish",
        "status": "approved",
    }
    counts = client.get(COUNT, params=filters).json()
    assert counts["decided"] == 51
    assert counts["tools"] == ["export", "publish"]
    first = client.get(INBOX, params=filters).json()
    assert len(first["items"]) == 50
    more = dict(filters, cursor=first["next_cursor"])
    last = client.get(INBOX, params=more).json()
    assert len(last["items"]) == 1
    assert last["next_cursor"] is None
    for change in (
        {"tool": "export"},
        {"status": "declined"},
        {"q": "publish"},
        {"range": "1y"},
        {"kind": "questions"},
    ):
        assert client.get(INBOX, params={**more, **change}).status_code == 422
    for status in ("cancelled", "declined"):
        query = {"state": "decided", "status": status}
        assert client.get(COUNT, params=query).json()["decided"] == 1
        assert (
            client.get(INBOX, params=query).json()["items"][0]["evidence"]["status"]
            == status
        )
    assert (
        client.get(COUNT, params={"state": "decided", "kind": "questions"}).json()[
            "decided"
        ]
        == 1
    )
    assert client.get(COUNT, params={**filters, "q": "nothing"}).json()["decided"] == 0


def test_incomplete_votes_follow_effective_deadlines(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A frozen or auto-approval deadline does not expire a recorded vote."""
    flow = workflow(db_session, test_user)
    for name, timeout in (("auto", "approve"), ("frozen", "decline")):
        request(
            db_session,
            test_user,
            flow,
            tool_name=name,
            timeout_decision=timeout,
            expires_in=timedelta(minutes=-1),
            responses=[{"user_id": str(test_user.id), "decision": "approved"}],
        )
    monkeypatch.setattr(
        crud.crud_approval_request,
        "stale_pending_cutoff",
        lambda *a, **k: utcnow() - timedelta(minutes=5),
    )
    params = {"state": "decided", "status": "pending", "limit": "1"}
    assert client.get(COUNT, params=params).json()["decided"] == 2
    first = client.get(INBOX, params=params).json()
    second = client.get(INBOX, params={**params, "cursor": first["next_cursor"]}).json()
    assert {page["items"][0]["evidence"]["tool"] for page in [first, second]} == {
        "auto",
        "frozen",
    }
    for result in [first, second]:
        item = result["items"][0]
        assert item["evidence"]["status"] == "pending"
        assert not item["eligible"]
    monkeypatch.setattr(
        crud.crud_approval_request, "stale_pending_cutoff", lambda *a, **k: None
    )
    assert client.get(COUNT, params=params).json()["decided"] == 1
    assert (
        client.get(INBOX, params=params).json()["items"][0]["evidence"]["tool"]
        == "auto"
    )


def test_decided_effective_status_and_scope(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A pending vote and an expired request are separate, routed history."""
    flow = workflow(db_session, test_user)
    request(
        db_session,
        test_user,
        flow,
        tool_name="pending_vote",
        responses=[{"user_id": str(test_user.id), "decision": "approved"}],
    )
    for i in range(3):
        request(
            db_session,
            test_user,
            flow,
            tool_name="old",
            requested_ago=timedelta(days=60 + i),
            expires_in=timedelta(minutes=-i - 1),
            timeout_decision="decline",
        )
    for status, tool, total in (("pending", "pending_vote", 1), ("expired", "old", 3)):
        params = {"state": "decided", "status": status, "limit": "1"}
        counts = client.get(COUNT, params=params).json()
        assert counts["decided"] == total
        body = client.get(INBOX, params=params).json()
        assert body["items"][0]["evidence"]["tool"] == tool
        assert not body["items"][0]["eligible"]
    cursor = body["next_cursor"]
    assert cursor
    denied = crud.InboxAccess()
    monkeypatch.setattr(api, "inbox_access", lambda *_: denied)
    assert client.get(INBOX, params={**params, "cursor": cursor}).status_code == 422
    assert client.get(INBOX, params=params).json()["items"] == []
    assert client.get(COUNT, params=params).json()["tools"] == []


def test_organization_inventory_only_surfaces_real_failures(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Inventory needs no setup notice. A failed local enrollment still does."""
    from preloop.models.crud import crud_managed_agent, crud_managed_agent_enrollment

    monkeypatch.setattr(api, "members_have_full_access", lambda: False)
    monkeypatch.setattr(
        api, "get_user_permissions", lambda *_: ["manage_agents", "view_agents"]
    )
    agent = crud_managed_agent.upsert_external_agent(
        db_session,
        account_id=test_user.account_id,
        session_source_type="claude_org_device",
        session_source_id=str(uuid4()),
        agent_kind="claude_code",
        display_name="Claude Code",
    )
    item_id = f"agent:{agent.id}"
    assert item_id not in {row["id"] for row in client.get(INBOX).json()["items"]}
    crud_managed_agent_enrollment.create_for_agent(
        db_session,
        account_id=test_user.account_id,
        agent_id=agent.id,
        created_by_user_id=test_user.id,
        enrollment_type="cli_managed_config",
        status="validation_failed",
        validation_result={"live_validation_status": "failed"},
    )
    assert item_id in {row["id"] for row in client.get(INBOX).json()["items"]}


def test_agent_setup_scoped_across_inbox_home_and_badge(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    test_viewer_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Only active visible agents route to managers or their own operator."""
    from preloop.plugins import account_hooks

    def add(user: models.User, name: str, state: str = "active") -> models.ManagedAgent:
        agent = models.ManagedAgent(
            account_id=user.account_id,
            owner_user_id=user.id,
            display_name=name,
            agent_kind="codex",
            session_source_type="client",
            session_source_id=name,
            lifecycle_updated_at=utcnow(),
            last_seen_at=utcnow(),
            lifecycle_state=state,
        )
        db_session.add(agent)
        db_session.flush()
        return agent

    agent = add(test_user, "Build monitor")
    add(test_user, "Retired", "decommissioned")
    add(test_user, "Paused", "suspended")
    add(test_viewer_user, "Other membership")
    other = add(test_user, "Unassigned")
    other.owner_user_id = None
    db_session.flush()
    rights = ["view_agents", "manage_own_agents"]
    monkeypatch.setattr(api, "members_have_full_access", lambda: False)
    monkeypatch.setattr(api, "get_user_permissions", lambda *_: rights)
    rows = client.get(INBOX, params={"limit": 3}).json()["items"]
    assert len(rows) == 1
    item = rows[0]
    assert item["id"] == f"agent:{agent.id}"
    assert item["fingerprint"] == "incomplete|unsupported||none:0"
    assert item["evidence"]["source"] == "agent"
    assert item["evidence"]["onboarding_state"] == "incomplete"
    assert "config" not in str(item["evidence"])
    assert client.get(COUNT).json()["waiting"] == 1
    rights.append("manage_agents")
    assert client.get(COUNT).json()["by_kind"]["failures"] == 2
    params = {"kind": "failures", "q": "build"}
    assert len(client.get(INBOX, params=params).json()["items"]) == 1
    assert client.get(COUNT, params=params).json()["waiting"] == 1
    from preloop.models.crud import crud_attention_dismissal

    crud_attention_dismissal.upsert(
        db_session,
        account_id=test_user.account_id,
        item_id=item["id"],
        fingerprint=item["fingerprint"],
        reason="expected",
        dismissed_by_user_id=test_user.id,
        snooze_until=None,
    )
    assert client.get(COUNT, params=params).json()["waiting"] == 0
    assert client.get(INBOX + "/dismissed").json()["items"][0]["id"] == item["id"]

    def deny(
        ctx: account_hooks.AuthorizationContext, action: str, resource: Any
    ) -> account_hooks.Decision:
        if action == account_hooks.ACTION_RESOURCE_VIEW:
            return account_hooks.Decision("deny")
        return account_hooks.ALLOW

    monkeypatch.setattr(account_hooks, "_authorizer", deny)
    assert client.get(INBOX + "/dismissed").json()["items"] == []
    assert client.get(COUNT).json()["waiting"] == 0
    url = "/api/v1/attention/dismissals/" + item["id"]
    assert (
        client.put(url, json={"fingerprint": "other", "reason": "fixed"}).status_code
        == 404
    )
    assert client.delete(url).status_code == 404
    rights.clear()
    assert client.get(INBOX).json()["items"] == []


def test_agent_session_and_validation_changes_restore_problem(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Configured agents only surface for a failed check or visible latest failure."""
    agent = models.ManagedAgent(
        account_id=test_user.account_id,
        owner_user_id=test_user.id,
        display_name="Monitor",
        agent_kind="custom",
        session_source_type="custom",
        session_source_id="monitor",
        last_seen_at=utcnow(),
        lifecycle_updated_at=utcnow(),
    )
    db_session.add(agent)
    db_session.flush()
    enrollment = models.ManagedAgentEnrollment(
        account_id=test_user.account_id,
        managed_agent_id=agent.id,
        enrollment_type="cli_managed_config",
        validation_result={"preloop_server_present": True},
    )
    db_session.add(enrollment)
    db_session.flush()
    assert (
        page(
            db_session,
            test_user,
            access=api.inbox_access(db_session, test_user),
            kind="failures",
        )
        == []
    )
    enrollment.validation_result = {
        "preloop_server_present": True,
        "live_validation_status": "failed",
    }
    db_session.flush()
    params = {"kind": "failures"}
    body = client.get(INBOX, params=params).json()
    item = body["items"][0]
    assert item["detail"] == "Live check failed"
    dismissal = "/api/v1/attention/dismissals/" + item["id"]
    payload = {"fingerprint": item["fingerprint"], "reason": "expected"}
    assert client.put(dismissal, json=payload).status_code == 200
    assert client.get(INBOX, params=params).json()["items"] == []
    session = models.RuntimeSession(
        account_id=test_user.account_id,
        session_source_type="custom",
        session_source_id="monitor",
        started_at=utcnow() - timedelta(days=14),
    )
    db_session.add(session)
    db_session.flush()
    failed_at = utcnow() - timedelta(minutes=10)
    for code, stamp in (
        (200, utcnow()),
        (400, failed_at),
        (500, failed_at - timedelta(minutes=1)),
    ):
        db_session.add(
            models.ApiUsage(
                account_id=test_user.account_id,
                runtime_session_id=session.id,
                endpoint="/v1/runtime",
                method="POST",
                status_code=code,
                timestamp=stamp,
                duration=1,
            )
        )
    db_session.flush()
    updated = client.get(INBOX, params=params).json()
    evidence = updated["items"][0]["evidence"]
    assert evidence["session_id"] == str(session.id)
    assert (evidence["failed"], evidence["total"]) == (2, 3)
    assert evidence["last_failed_at"] == failed_at.replace(tzinfo=UTC).isoformat()
    assert client.get(COUNT).json()["waiting"] == 1
    assert client.get(INBOX + "/dismissed").json()["items"] == []
    monkeypatch.setattr(
        api,
        "inbox_access",
        lambda *_: crud.InboxAccess(manage_agents=True, view_agents=True),
    )
    assert client.get(INBOX, params=params).json()["items"] == []
    assert (
        "session_id"
        not in client.get(INBOX + "/dismissed").json()["items"][0]["evidence"]
    )
    assert updated["scope"] == body["scope"] == client.get(COUNT).json()["scope"]
    assert client.get(INBOX + "/dismissed").json()["scope"] == body["scope"]


def person(db: Session, user: models.User, name: str) -> models.User:
    """Add another member of the same account with a display name."""
    handle = uuid4().hex[:8]
    row = models.User(
        account_id=user.account_id,
        username=f"member-{handle}",
        email=f"member-{handle}@example.com",
        full_name=name,
    )
    db.add(row)
    db.flush()
    return row


def notice(minutes_ago: int) -> crud.InboxEntry:
    """A plugin notice older than any request, as a large account has many."""
    now = datetime.now(UTC)
    return crud.InboxEntry(
        id=f"discovery:{uuid4().hex}",
        kind="discoveries",
        priority=crud.PRIORITY["discoveries"],
        deadline=None,
        requested=now - timedelta(minutes=minutes_ago),
        revision="1",
        eligible=True,
        title="A plugin changed outside its pin",
        detail="Example plugin",
    )


def test_a_request_says_when_its_tool_is_hard_to_undo(
    db_session: Session, test_user: models.User
) -> None:
    """The tool's own server or the call itself marks it; silence does not."""
    server = models.MCPServer(
        account_id=test_user.account_id,
        name="Billing",
        url="https://billing.example.com/mcp",
        transport="http-streaming",
        auth_type="none",
        tool_prefix="bill",
    )
    db_session.add(server)
    db_session.flush()
    for name, hint in (("void", True), ("read", False), ("list", None)):
        db_session.add(
            models.MCPTool(
                mcp_server_id=server.id,
                name=name,
                input_schema={},
                discovered_at=utcnow(),
                annotations=None if hint is None else {"destructiveHint": hint},
            )
        )
    flow = workflow(db_session, test_user, users=[test_user.id])
    marked = {
        tool: str(
            request(
                db_session, test_user, flow, tool_name=tool, server_name="Billing"
            ).id
        )
        for tool in ("bill_void", "void", "bill_read", "bill_list", "delete_card")
    }
    rows = {
        row["evidence"]["request_id"]: row["evidence"]["high_risk"]
        for row in page(db_session, test_user)
        if row["kind"] == "approvals"
    }
    assert {tool: rows[key] for tool, key in marked.items()} == {
        "bill_void": True,
        "void": True,
        "bill_read": False,
        "bill_list": False,
        "delete_card": True,
    }


def test_decisions_come_first_and_are_counted_apart_from_notices(
    db_session: Session, test_user: models.User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Ninety older notices never push a request off the first page (#3355)."""
    notices = [notice(600 + n) for n in range(90)]
    monkeypatch.setattr(crud, "_grouped", lambda *_a, **_k: list(notices))
    held = request(db_session, test_user, workflow(db_session, test_user))
    items = page(db_session, test_user, limit=50)
    assert items[0]["evidence"]["request_id"] == str(held.id)
    assert [i["kind"] for i in items[1:]] == ["discoveries"] * 49
    counts = crud.read_counts(db_session, test_user, EVERYTHING)
    assert counts["decisions"] == 1
    assert counts["waiting"] == 91
    assert counts["by_kind"]["discoveries"] == 90


def test_routed_to_me_keeps_only_requests_that_name_me(
    db_session: Session, test_user: models.User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Named person or team, escalated to me; not unnamed, not notices (#3355)."""
    monkeypatch.setattr(crud, "_grouped", lambda *_a, **_k: [notice(5)])
    team = models.Team(account_id=test_user.account_id, name=f"Ops {uuid4().hex}")
    db_session.add(team)
    db_session.flush()
    db_session.add(models.TeamMembership(team_id=team.id, user_id=test_user.id))
    db_session.flush()
    named = request(
        db_session, test_user, workflow(db_session, test_user, users=[test_user.id])
    )
    teamed = request(
        db_session, test_user, workflow(db_session, test_user, teams=[team.id])
    )
    unnamed = request(db_session, test_user, workflow(db_session, test_user))
    escalation = workflow(db_session, test_user, users=[uuid4()])
    escalation.escalation_user_ids = [test_user.id]
    db_session.flush()
    waiting_escalation = request(db_session, test_user, escalation)
    escalated = request(
        db_session, test_user, escalation, escalation_triggered_at=utcnow()
    )
    everything = set(ids(page(db_session, test_user)))
    assert str(unnamed.id) in everything
    mine = page(db_session, test_user, routed_to_me=True)
    assert {i["kind"] for i in mine} == {"approvals"}
    assert set(ids(mine)) == {str(named.id), str(teamed.id), str(escalated.id)}
    assert str(waiting_escalation.id) not in everything
    counts = crud.read_counts(db_session, test_user, EVERYTHING)
    marked = [
        item
        for item in page(db_session, test_user)
        if item["evidence"].get("routed_to_me")
    ]
    assert set(ids(marked)) == set(ids(mine))
    assert counts["routed_to_me"] == 3
    # Narrowing never widens: without the right to decide nothing is routed.
    readonly = crud.InboxAccess(view_approvals=True)
    assert page(db_session, test_user, access=readonly, routed_to_me=True) == []
    assert crud.read_counts(db_session, test_user, readonly)["routed_to_me"] == 0


def test_restricted_inbox_omits_caller_from_saved_title(
    db_session: Session, test_user: models.User
) -> None:
    """A stored summary cannot reveal another member through the title."""
    label = "Client, signed in as jane@example.com"
    held = request(
        db_session,
        test_user,
        workflow(db_session, test_user),
        managed_agent_name=label,
        rule_context={"requester_user_id": str(uuid4())},
        summary=f"{label} requests access",
    )
    row = next(
        i
        for i in page(
            db_session,
            test_user,
            access=crud.InboxAccess(view_approvals=True, decide_approvals=True),
        )
        if i["evidence"]["request_id"] == str(held.id)
    )
    assert row["title"] == "Client requests access"
    assert row["evidence"]["agent"] == "Client"


def test_a_request_names_the_person_who_asked(
    db_session: Session, test_user: models.User
) -> None:
    """The row says which person's credential asked, beside the agent (#3355)."""
    asker = person(db_session, test_user, "Jane Doe")
    key = models.ApiKey(
        account_id=test_user.account_id,
        user_id=asker.id,
        name="laptop",
        key_hash=uuid4().hex,
    )
    db_session.add(key)
    db_session.flush()
    flow = workflow(db_session, test_user)
    held = request(
        db_session,
        test_user,
        flow,
        api_key_id=key.id,
        rule_context={
            "rule_name": "Large refunds",
            "explanation": "amount 24000 exceeds 10000",
        },
    )
    signed_in = request(
        db_session,
        test_user,
        flow,
        managed_agent_name=None,
        rule_context={"requester_user_id": str(asker.id)},
    )
    visible = page(db_session, test_user, access=replace(EVERYTHING, name_people=True))
    item = next(i for i in visible if i["evidence"]["request_id"] == str(signed_in.id))
    assert item["evidence"]["requester"] == "Jane Doe"
    assert item["title"].startswith("Jane Doe")
    anonymous = request(db_session, test_user, flow)
    rows = {i["evidence"]["request_id"]: i for i in page(db_session, test_user)}
    evidence = rows[str(held.id)]["evidence"]
    assert evidence["requester"] == "Jane Doe"
    assert evidence["rule_name"] == "Large refunds"
    assert evidence["why"] == "amount 24000 exceeds 10000"
    assert rows[str(anonymous.id)]["evidence"]["requester"] is None
    assert rows[str(signed_in.id)]["evidence"]["requester"] is None


def test_api_routed_to_me_filter(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """The page accepts routed=me and rejects any other value."""
    request(db_session, test_user, workflow(db_session, test_user))
    assert client.get(INBOX, params={"routed": "me"}).status_code == 200
    assert client.get(INBOX, params={"routed": "others"}).json()["items"] == []
    assert client.get(INBOX, params={"routed": "team"}).status_code == 422
    body = client.get(COUNT).json()
    assert {"decisions", "routed_to_me", "for_others"} <= set(body)


def test_what_others_decide_is_listed_apart_and_never_offered(
    db_session: Session, test_user: models.User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An admin sees what waits for the owner, and still cannot decide it."""
    monkeypatch.setattr(crud, "_grouped", lambda *_a, **_k: [notice(5)])
    access = replace(EVERYTHING, name_people=True)
    owner = person(db_session, test_user, "Jane Doe")
    route = workflow(db_session, test_user, users=[owner.id])
    mine = request(db_session, test_user, workflow(db_session, test_user))
    theirs = request(db_session, test_user, route)
    done = request(
        db_session, test_user, route, status="approved", resolved_at=utcnow()
    )
    # The owner's private consent request stays private, also as a number.
    request(db_session, test_user, route, tool_name="owner_consent")

    assert ids(page(db_session, test_user, access=access)) == [str(mine.id)]
    rows = page(db_session, test_user, access=access, for_others=True)
    assert ids(rows) == [str(theirs.id)]
    [row] = rows
    assert row["eligible"] is False
    assert row["evidence"]["can_approve"] is False
    assert row["evidence"]["for_others"] is True
    assert row["evidence"]["workflow"]

    counts = crud.read_counts(db_session, test_user, access)
    assert counts["for_others"] == 1
    # The badge and every other number stay what this person can act on.
    assert counts["decisions"] == 1
    assert counts["by_kind"]["approvals"] == 1

    decided = page(
        db_session, test_user, access=access, state="decided", for_others=True
    )
    assert ids(decided) == [str(done.id)]
    history = crud.read_counts(
        db_session, test_user, access, history=True, status="approved"
    )
    assert history["for_others"] == 1
    assert history["decided"] == 0


def test_requests_outside_a_persons_access_are_not_even_counted(
    db_session: Session, test_user: models.User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Limited to their own work, or without approval access: no list, no number."""
    monkeypatch.setattr(crud, "_grouped", lambda *_a, **_k: [])
    owner = person(db_session, test_user, "Jane Doe")
    request(db_session, test_user, workflow(db_session, test_user, users=[owner.id]))
    for access in (
        replace(EVERYTHING, name_people=False),
        crud.InboxAccess(name_people=True),
        crud.InboxAccess(name_people=True, view_owner_consent=True),
    ):
        for state in ("waiting", "decided"):
            assert (
                page(db_session, test_user, access=access, state=state, for_others=True)
                == []
            )
            counts = crud.read_counts(
                db_session, test_user, access, history=state == "decided"
            )
            assert counts["for_others"] == 0


def test_a_vote_of_mine_is_never_counted_as_others(
    db_session: Session, test_user: models.User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A request I voted on is in my history, not in what others decide."""
    monkeypatch.setattr(crud, "_grouped", lambda *_a, **_k: [])
    access = replace(EVERYTHING, name_people=True)
    route = workflow(db_session, test_user)
    request(
        db_session,
        test_user,
        route,
        responses=[{"user_id": str(test_user.id), "decision": "approved"}],
    )
    assert page(db_session, test_user, access=access, for_others=True) == []
    assert crud.read_counts(db_session, test_user, access)["for_others"] == 0


@pytest.mark.parametrize("configured", [True, False])
def test_builtin_approval_labels(
    client: TestClient, db_session: Session, test_user: models.User, configured: bool
) -> None:
    """Inbox, approval lists and detail identify built-ins without renaming calls."""
    from preloop.models import schemas
    from preloop.models.crud import crud_tool_configuration

    config = crud_tool_configuration.create(
        db_session,
        config_in=schemas.ToolConfigurationCreate.model_validate(
            dict(
                account_id=str(test_user.account_id),
                tool_source="builtin",
                tool_name="search",
            )
        ),
    )
    row = request(
        db_session,
        test_user,
        workflow(db_session, test_user),
        tool_name="search",
        tool_configuration_id=config.id if configured else None,
        rule_context=None
        if configured
        else {"source": "tool_set", "tool_source": "builtin"},
    )
    evidence = page(db_session, test_user)[0]["evidence"]
    assert evidence["tool"] == "search"
    assert evidence["tool_source"] == "builtin"
    queue = "/api/v1/approval-requests"
    for item in (client.get(queue).json()[0], client.get(f"{queue}/{row.id}").json()):
        assert item["tool_name"] == "search"
        assert item["tool_source"] == "builtin"


def test_a_held_call_names_its_agent_or_flow(
    db_session: Session, test_user: models.User
) -> None:
    """Ids alone name the asker: by agent, by session, then by flow."""
    route = workflow(db_session, test_user, users=[test_user.id])
    other = models.Account(organization_name=f"Other {uuid4().hex}")
    db_session.add(other)
    db_session.flush()

    def agent(name: str, account_id: Any) -> models.ManagedAgent:
        row = models.ManagedAgent(
            account_id=account_id,
            display_name=name,
            agent_kind="codex",
            session_source_type="client",
            session_source_id=uuid4().hex,
            lifecycle_updated_at=utcnow(),
            last_seen_at=utcnow(),
            lifecycle_state="active",
        )
        db_session.add(row)
        db_session.flush()
        return row

    named = agent("Release helper", test_user.account_id)
    foreign = agent("Another account", other.id)
    session = models.RuntimeSession(
        account_id=test_user.account_id,
        session_source_type="client",
        session_source_id=uuid4().hex,
        runtime_principal_type="managed_agent",
        runtime_principal_id=str(named.id),
        started_at=utcnow(),
    )
    flow = models.Flow(
        account_id=test_user.account_id,
        name="Nightly triage",
        prompt_template="Triage",
        agent_type="codex",
        agent_config={},
    )
    db_session.add_all([session, flow])
    db_session.flush()
    run = models.FlowExecution(flow_id=flow.id, status="RUNNING")
    db_session.add(run)
    db_session.flush()

    def ask(**values: Any) -> str:
        execution = values.pop("execution_id", None)
        row = request(db_session, test_user, route, managed_agent_name=None, **values)
        if execution is not None:
            row.execution_id = str(execution)
            db_session.flush()
        return str(row.id)

    expected = {
        ask(managed_agent_id=named.id): "Release helper",
        ask(runtime_session_id=session.id): "Release helper",
        ask(execution_id=run.id): "Nightly triage",
        ask(managed_agent_id=foreign.id): "An agent",
        ask(): "An agent",
    }
    found = {
        i["evidence"]["request_id"]: i
        for i in page(
            db_session, test_user, access=replace(EVERYTHING, view_agents=True)
        )
        if i["evidence"].get("request_id") in expected
    }
    assert {key: i["evidence"]["agent"] for key, i in found.items()} == expected
    assert {i["title"] for i in found.values()} == {
        f"{name} asks to run stripe_create_refund" for name in expected.values()
    }


def test_a_call_without_an_agent_names_its_key(
    db_session: Session, test_user: models.User
) -> None:
    """A key with nothing behind it is what asked, so the Inbox says which."""
    route = workflow(db_session, test_user, users=[test_user.id])
    other = models.Account(organization_name="Other keys")
    db_session.add(other)
    db_session.flush()

    def key(name: str, account: Any = None, **context: str) -> models.ApiKey:
        row = models.ApiKey(
            account_id=account or test_user.account_id,
            user_id=test_user.id,
            name=name,
            key_hash=uuid4().hex,
            context_data=context or None,
        )
        db_session.add(row)
        db_session.flush()
        return row

    expected = {}
    for row, label in (
        (key("Billing bot"), "API key Billing bot"),
        # The key belongs to an agent or a run this person was not shown.
        (key("Agent secret", managed_agent_id=str(uuid4())), "An agent"),
        (key("Run secret", flow_execution_id=str(uuid4())), "An agent"),
        (key("Foreign secret", other.id), "An agent"),
    ):
        held = request(db_session, test_user, route, managed_agent_name=None)
        held.api_key_id = row.id
        expected[str(held.id)] = label
    # A session that belongs to an agent this person may not open.
    session = models.RuntimeSession(
        account_id=test_user.account_id,
        session_source_type="client",
        session_source_id=uuid4().hex,
        runtime_principal_type="managed_agent",
        runtime_principal_id=str(uuid4()),
        started_at=utcnow(),
    )
    db_session.add(session)
    db_session.flush()
    held = request(db_session, test_user, route, managed_agent_name=None)
    held.api_key_id = key("Session secret").id
    held.runtime_session_id = session.id
    expected[str(held.id)] = "An agent"
    # A run of a flow this person may not open.
    flow = models.Flow(
        account_id=test_user.account_id,
        name="Flow secret",
        prompt_template="Triage",
        agent_type="codex",
        agent_config={},
    )
    db_session.add(flow)
    db_session.flush()
    run = models.FlowExecution(flow_id=flow.id, status="RUNNING")
    db_session.add(run)
    db_session.flush()
    held = request(db_session, test_user, route, managed_agent_name=None)
    held.api_key_id = key("Execution secret").id
    held.execution_id = str(run.id)
    expected[str(held.id)] = "An agent"
    db_session.flush()
    for view_agents in (True, False):
        items = page(
            db_session,
            test_user,
            access=replace(EVERYTHING, view_agents=view_agents, view_flows=False),
            kind="approvals",
        )
        assert {
            item["evidence"]["request_id"]: item["evidence"]["agent"] for item in items
        } == expected
        assert "secret" not in str(items)


@pytest.mark.parametrize("hidden", ["authorizer", "permission", "owner"])
def test_a_held_call_never_names_a_hidden_agent_or_flow(
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
    hidden: str,
) -> None:
    """An approver who may not open the agent or flow reads "An agent"."""
    from preloop.plugins import account_hooks
    from preloop.services import member_scope

    route = workflow(db_session, test_user, users=[test_user.id])
    owner = person(db_session, test_user, "Someone else")
    secret = models.ManagedAgent(
        account_id=test_user.account_id,
        owner_user_id=owner.id,
        display_name="Secret agent",
        agent_kind="codex",
        session_source_type="client",
        session_source_id=uuid4().hex,
        lifecycle_updated_at=utcnow(),
        last_seen_at=utcnow(),
        lifecycle_state="active",
    )
    flow = models.Flow(
        account_id=test_user.account_id,
        created_by_user_id=owner.id,
        name="Secret flow",
        prompt_template="Triage",
        agent_type="codex",
        agent_config={},
    )
    db_session.add_all([secret, flow])
    db_session.flush()
    session = models.RuntimeSession(
        account_id=test_user.account_id,
        session_source_type="client",
        session_source_id=uuid4().hex,
        runtime_principal_type="managed_agent",
        runtime_principal_id=str(secret.id),
        started_at=utcnow(),
    )
    run = models.FlowExecution(flow_id=flow.id, status="RUNNING")
    db_session.add_all([session, run])
    db_session.flush()
    for values in (
        {"managed_agent_id": secret.id},
        {"runtime_session_id": session.id},
        {"execution_id": str(run.id)},
    ):
        row = request(db_session, test_user, route, managed_agent_name=None)
        for key, value in values.items():
            setattr(row, key, value)
    db_session.flush()

    # The names are there for someone who may open them.
    access = replace(EVERYTHING, view_agents=True)
    seen = str(page(db_session, test_user, access=access, kind="approvals"))
    assert "Secret agent" in seen and "Secret flow" in seen
    if hidden == "authorizer":

        def deny(ctx: Any, action: str, resource: Any) -> account_hooks.Decision:
            if action == account_hooks.ACTION_RESOURCE_VIEW:
                return account_hooks.Decision("deny")
            return account_hooks.ALLOW

        monkeypatch.setattr(account_hooks, "_authorizer", deny)
    elif hidden == "permission":
        access = replace(access, view_agents=False, view_flows=False)
    else:
        monkeypatch.setattr(
            member_scope, "own_work_user_id", lambda *_, **__: test_user.id
        )
    items = page(db_session, test_user, access=access, kind="approvals")
    assert len(items) == 3
    assert {item["evidence"]["agent"] for item in items} == {"An agent"}
    assert "Secret" not in str(items)


STOPPED = {"rule_name": "Refunds", "caller_stopped_at": "2026-12-24T10:00:00Z"}


def test_a_request_says_that_its_caller_stopped_waiting(
    db_session: Session, test_user: models.User
) -> None:
    """Before the decision and after it: an approval then runs nothing."""
    flow = workflow(db_session, test_user, users=[test_user.id])
    held = request(db_session, test_user, flow, rule_context={"rule_name": "Refunds"})
    first = page(db_session, test_user)[0]
    assert first["evidence"]["caller_stopped"] is False
    held.rule_context = STOPPED
    db_session.flush()
    now = page(db_session, test_user)[0]
    assert now["evidence"]["caller_stopped"] is True
    assert now["evidence"]["did_not_run"] is False
    # The choice changed, so a selection made before it is read again.
    assert now["revision"] != first["revision"]
    held.status, held.resolved_at = "approved", utcnow()
    held.responses = [{"user_id": str(test_user.id), "decision": "approved"}]
    db_session.flush()
    done = page(db_session, test_user, state="decided")[0]
    assert done["evidence"]["did_not_run"] is True
    held.tool_result = {"status": "ok"}
    db_session.flush()
    ran = page(db_session, test_user, state="decided")[0]
    assert ran["evidence"]["did_not_run"] is False


def test_a_request_says_that_it_runs_when_its_agent_asks_again(
    db_session: Session, test_user: models.User
) -> None:
    """A polling agent has not given up, so this is not a call that did not run."""
    flow = workflow(db_session, test_user, users=[test_user.id])
    held = request(db_session, test_user, flow, rule_context={"mcp_execution": "poll"})

    def facts(state: str) -> tuple[bool, bool, bool]:
        db_session.flush()
        found = page(db_session, test_user, state=state)[0]["evidence"]
        return found["awaiting_poll"], found["caller_stopped"], found["did_not_run"]

    assert facts("waiting") == (True, False, False)
    held.status, held.resolved_at = "approved", utcnow()
    held.responses = [{"user_id": str(test_user.id), "decision": "approved"}]
    assert facts("decided") == (True, False, False)
    before = page(db_session, test_user, state="decided")[0]["revision"]
    held.tool_result = {"text": "done"}
    assert facts("decided") == (False, False, False)
    assert page(db_session, test_user, state="decided")[0]["revision"] != before


def test_an_answered_question_is_never_a_call_that_did_not_run(
    db_session: Session, test_user: models.User
) -> None:
    """Its answer reaches a later session instead."""
    request(
        db_session,
        test_user,
        workflow(db_session, test_user),
        tool_name="ask_user",
        tool_args={"question": "Which region?"},
        rule_context=STOPPED,
        status="approved",
        resolved_at=utcnow(),
    )
    row = page(db_session, test_user, state="decided")[0]
    assert row["evidence"]["did_not_run"] is False
    assert row["evidence"]["caller_stopped"] is False


def test_a_decided_row_names_who_decided(
    db_session: Session, test_user: models.User
) -> None:
    """A vote stores an id only. Members under the own-work rule see no names."""
    voter = person(db_session, test_user, "Jane Doe")
    row = request(
        db_session,
        test_user,
        workflow(db_session, test_user),
        status="approved",
        resolved_at=utcnow(),
        responses=[
            {"user_id": str(voter.id), "decision": "approved"},
            {"user_id": str(uuid4()), "decision": "approved"},
            {"user_id": "anonymous", "decision": "approved"},
        ],
    )

    def votes(access: crud.InboxAccess) -> list[dict[str, Any]]:
        items = page(db_session, test_user, state="decided", access=access)
        found = next(i for i in items if i["evidence"]["request_id"] == str(row.id))
        return found["evidence"]["votes"]

    named = votes(replace(EVERYTHING, name_people=True))
    assert [v["username"] for v in named] == ["Jane Doe", None, None]
    assert not any(v["hidden"] for v in named)
    assert all(v["username"] is None and v["hidden"] for v in votes(EVERYTHING))


def test_requests_and_problems_are_two_places(
    db_session: Session, test_user: models.User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each place pages its own kinds; without one the queue is as before."""
    rows = [notice(9), *(replace(notice(n), kind="failures") for n in range(3))]
    rows = [replace(row, id=f"{row.kind}:{n}") for n, row in enumerate(rows)]
    monkeypatch.setattr(crud, "_grouped", lambda *_a, **_k: list(rows))
    request(db_session, test_user, workflow(db_session, test_user))

    def kinds(**filters: Any) -> list[str]:
        return [i["kind"] for i in page(db_session, test_user, **filters)]

    assert sorted(kinds()) == ["approvals", "discoveries", *["failures"] * 3]
    assert kinds(group="requests") == ["approvals", "discoveries"]
    assert kinds(group="problems") == ["failures"] * 3
    assert kinds(group="problems", kind="approvals") == []
    items, cursor = crud.read_page(
        db_session, test_user, EVERYTHING, group="problems", limit=1
    )
    assert cursor
    with pytest.raises(ValueError):
        crud.read_page(
            db_session, test_user, EVERYTHING, group="requests", cursor=cursor
        )
    with pytest.raises(ValueError):
        page(db_session, test_user, group="other")


def test_decided_totals_describe_the_listed_rows(
    db_session: Session, test_user: models.User
) -> None:
    """Every number shares the list's range, filters and routing."""
    flow = workflow(db_session, test_user)
    vote = [{"user_id": str(test_user.id), "decision": "approved"}]
    now = utcnow()

    def decided(status: str, **values: Any) -> None:
        request(db_session, test_user, flow, status=status, resolved_at=now, **values)

    decided("approved", responses=vote, requested_ago=timedelta(minutes=4))
    decided("approved", responses=vote, rule_context=STOPPED)
    decided("approved", auto_approved_reason="timeout")
    decided("declined", tool_name="other_tool")
    decided("expired")
    request(
        db_session,
        test_user,
        flow,
        status="approved",
        responses=vote,
        requested_ago=timedelta(days=9),
        resolved_at=now - timedelta(days=8),
    )

    def totals(**filters: Any) -> dict[str, Any]:
        return crud.read_counts(
            db_session,
            test_user,
            EVERYTHING,
            since=datetime.now(UTC) - timedelta(days=7),
            history=True,
            **filters,
        )

    counts = totals()
    ends = counts["outcomes"]
    assert counts["decided"] == 5
    assert (ends["approved"], ends["declined"], ends["expired"]) == (3, 1, 1)
    assert (ends["did_not_run"], ends["by_person"], ends["auto"]) == (1, 2, 1)
    assert ends["avg_response_minutes"] == 2
    assert totals(tool="other_tool")["outcomes"]["approved"] == 0
    assert crud.read_counts(db_session, test_user, EVERYTHING)["outcomes"] == {}
