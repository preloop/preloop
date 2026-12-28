"""Range facts and recent cases of one agent, read by the console agent page."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

from preloop.models import models
from preloop.models.crud import console_preference, crud_approval_workflow
from preloop.models.schemas.tool_configuration import ApprovalWorkflowCreate
from preloop.services.dynamic_mcp_server import UserContext
from preloop.services.tool_set_access import record_denial

URL = "/api/v1/agents/{agent_id}/activity"


def _agent(db: Any, user: Any, *, owner: Any = None) -> tuple[Any, Any]:
    now = datetime.now(UTC).replace(tzinfo=None)
    source_id = f"page-{uuid4().hex[:8]}"
    session = models.RuntimeSession(
        account_id=user.account_id,
        session_source_type="claude_code",
        session_source_id=source_id,
        runtime_principal_type="claude_code",
        runtime_principal_id=source_id,
        started_at=now - timedelta(minutes=5),
        last_activity_at=now - timedelta(minutes=1),
    )
    db.add(session)
    db.flush()
    agent = models.ManagedAgent(
        id=uuid4(),
        account_id=user.account_id,
        runtime_session_id=session.id,
        agent_kind="claude_code",
        session_source_type="claude_code",
        session_source_id=source_id,
        display_name="Page agent",
        enrolled_via="runtime_session_token",
        lifecycle_state="active",
        lifecycle_updated_at=now,
        last_seen_at=now,
        owner_user_id=owner,
    )
    db.add(agent)
    db.flush()
    return agent, session


def _call(db: Any, user: Any, session: Any, status: str, *, ago: int = 2) -> None:
    db.add(
        models.RuntimeSessionActivity(
            account_id=user.account_id,
            runtime_session_id=session.id,
            activity_type="tool_call",
            status=status,
            timestamp=datetime.now(UTC) - timedelta(minutes=ago),
        )
    )
    db.flush()


def _case(
    db: Any,
    user: Any,
    agent: Any,
    *,
    status: str,
    ago_minutes: int,
    voter: Any = None,
    tool: str = "read_customer",
) -> models.ApprovalRequest:
    workflow = crud_approval_workflow.create(
        db,
        obj_in=ApprovalWorkflowCreate(
            name=f"WF {uuid4().hex[:6]}", approval_type="manual"
        ),
        account_id=str(user.account_id),
    )
    db.flush()
    config = models.ToolConfiguration(
        tool_name=f"{tool}-{uuid4().hex[:6]}",
        tool_source="builtin",
        account_id=user.account_id,
        approval_workflow_id=workflow.id,
    )
    db.add(config)
    db.flush()
    responses = (
        [
            {
                "user_id": str(voter),
                "decision": "approved" if status == "approved" else "declined",
                "timestamp": datetime.now(UTC).isoformat(),
            }
        ]
        if voter is not None
        else []
    )
    row = models.ApprovalRequest(
        account_id=user.account_id,
        tool_configuration_id=config.id,
        approval_workflow_id=workflow.id,
        execution_id=f"exec-{uuid4().hex[:6]}",
        tool_name=tool,
        tool_args={"secret": "never returned"},
        status=status,
        requested_at=(datetime.now(UTC) - timedelta(minutes=ago_minutes)).replace(
            tzinfo=None
        ),
        managed_agent_id=agent.id,
        responses=responses,
    )
    db.add(row)
    db.flush()
    return row


def test_range_facts_count_calls_holds_and_denials(
    client: Any, db_session: Any, test_user: Any
) -> None:
    """Six-fact strip: distinct calls, holds raised, refusals and declines."""
    agent, session = _agent(db_session, test_user)
    for status in ("succeeded", "succeeded", "denied", "refused", "pending_approval"):
        _call(db_session, test_user, session, status)
    _call(db_session, test_user, session, "succeeded", ago=60 * 24 * 40)
    _case(db_session, test_user, agent, status="approved", ago_minutes=3)
    _case(db_session, test_user, agent, status="declined", ago_minutes=4)
    _case(db_session, test_user, agent, status="approved", ago_minutes=60 * 24 * 40)
    db_session.commit()

    body = client.get(URL.format(agent_id=agent.id)).json()

    assert body["totals"]["tool_calls"] == 5
    assert body["totals"]["held"] == 2
    assert body["totals"]["denied"] == 3
    assert body["totals"]["last_seen"] is not None

    week = client.get(
        URL.format(agent_id=agent.id),
        params={
            "start_date": (datetime.now(UTC) - timedelta(days=60)).isoformat(),
            "end_date": datetime.now(UTC).isoformat(),
        },
    ).json()
    assert week["totals"]["tool_calls"] == 6
    assert week["totals"]["held"] == 3


def test_cases_newest_first_with_approver_and_cursor(
    client: Any, db_session: Any, test_user: Any
) -> None:
    """Cases page newest first, name the approver and resume at a cursor."""
    agent, _ = _agent(db_session, test_user)
    older = _case(
        db_session,
        test_user,
        agent,
        status="approved",
        ago_minutes=9,
        voter=test_user.id,
    )
    newer = _case(db_session, test_user, agent, status="pending", ago_minutes=1)
    consent = _case(
        db_session,
        test_user,
        agent,
        status="pending",
        ago_minutes=2,
        tool="owner_consent",
    )
    db_session.commit()

    first = client.get(URL.format(agent_id=agent.id), params={"limit": 1}).json()
    assert [case["id"] for case in first["cases"]] == [str(newer.id)]
    assert first["cases"][0]["href"] == f"/console/approval/{newer.id}"
    assert "tool_args" not in first["cases"][0]
    assert first["next_cursor"]

    second = client.get(
        URL.format(agent_id=agent.id),
        params={"limit": 5, "cursor": first["next_cursor"]},
    ).json()
    ids = [case["id"] for case in second["cases"]]
    assert ids == [str(older.id)]
    assert str(consent.id) not in ids
    assert second["cases"][0]["approver"]
    assert second["next_cursor"] is None

    approved = client.get(
        URL.format(agent_id=agent.id), params={"case_status": "approved"}
    ).json()
    assert [case["id"] for case in approved["cases"]] == [str(older.id)]


def test_cases_say_when_an_approved_call_has_not_run(
    client: Any, db_session: Any, test_user: Any
) -> None:
    """An approval alone does not mean that the call ran."""
    agent, _ = _agent(db_session, test_user)
    expected = {}
    for ago, context, state in (
        (1, {"mcp_execution": "inline"}, (False, False)),
        (2, {"caller_stopped_at": "2026-12-16T09:00:00Z"}, (True, False)),
        (3, {"mcp_execution": "poll"}, (False, True)),
    ):
        row = _case(db_session, test_user, agent, status="approved", ago_minutes=ago)
        row.rule_context = context
        expected[str(row.id)] = state
    db_session.commit()

    cases = client.get(URL.format(agent_id=agent.id)).json()["cases"]
    assert {
        case["id"]: (case["did_not_run"], case["awaiting_poll"]) for case in cases
    } == expected


def test_a_case_carries_what_its_title_and_badge_need(
    client: Any, db_session: Any, test_user: Any
) -> None:
    """The agent's words, the command and the automatic reason, nothing else."""
    agent, _ = _agent(db_session, test_user)
    row = _case(db_session, test_user, agent, status="approved", ago_minutes=1)
    row.auto_approved_reason = "bypass"
    row.tool_args = {
        "command": "make build",
        "description": "Build the site",
        "token": "never returned",
    }
    _case(db_session, test_user, agent, status="pending", ago_minutes=2)
    db_session.commit()

    response = client.get(URL.format(agent_id=agent.id))
    first, second = response.json()["cases"]
    assert first["auto_approved_reason"] == "bypass"
    assert first["decided_by_ai"] is False
    assert first["arguments"] == {
        "command": "make build",
        "description": "Build the site",
    }
    assert second["arguments"] == {}
    assert "never returned" not in response.text


def test_only_a_denial_shows_its_reason(
    client: Any, db_session: Any, test_user: Any
) -> None:
    """The list says why a case was denied; an approval comment stays inside."""
    agent, _ = _agent(db_session, test_user)
    for ago, status, comment in (
        (1, "declined", " Use the test account "),
        (2, "declined", None),
        (3, "approved", "Looks fine"),
    ):
        row = _case(db_session, test_user, agent, status=status, ago_minutes=ago)
        row.approver_comment = comment
    db_session.commit()

    cases = client.get(URL.format(agent_id=agent.id)).json()["cases"]
    assert [case["denial_reason"] for case in cases] == [
        "Use the test account",
        None,
        None,
    ]


def test_a_case_its_agent_asked_about_again_is_told_apart(
    client: Any, db_session: Any, test_user: Any
) -> None:
    """Nobody answered in Preloop, so the agent asked at its own prompt."""
    agent, _ = _agent(db_session, test_user)
    handed = _case(db_session, test_user, agent, status="expired", ago_minutes=2)
    handed.rule_context = {
        "asked_locally_on_expiry": True,
        "asked_locally_by": "cursor",
    }
    plain = _case(db_session, test_user, agent, status="expired", ago_minutes=1)
    db_session.commit()

    cases = client.get(URL.format(agent_id=agent.id)).json()["cases"]

    assert {case["id"]: case["local_prompt"] for case in cases} == {
        str(handed.id): "unknown",
        str(plain.id): None,
    }


def test_other_accounts_agent_is_not_found(
    client: Any, db_session: Any, test_user: Any
) -> None:
    """An unknown or foreign agent id is a 404, never an empty strip."""
    assert client.get(URL.format(agent_id=uuid4())).status_code == 404


def test_bad_cursor_is_rejected(client: Any, db_session: Any, test_user: Any) -> None:
    """A malformed cursor is a 422 rather than a silent first page."""
    agent, _ = _agent(db_session, test_user)
    db_session.commit()
    response = client.get(URL.format(agent_id=agent.id), params={"cursor": "nope"})
    assert response.status_code == 422


def test_cases_hidden_without_approval_access(
    client: Any, db_session: Any, test_user: Any, monkeypatch: Any
) -> None:
    """A hidden approval cannot contribute a count or reveal a decision."""
    from preloop.utils import permissions

    agent, _ = _agent(db_session, test_user)
    _case(db_session, test_user, agent, status="approved", ago_minutes=2)
    db_session.commit()
    real = permissions.user_holds_permission
    monkeypatch.setattr(
        permissions,
        "user_holds_permission",
        lambda db, user, name: (
            False if name == "view_approvals" else real(db, user, name)
        ),
    )

    body = client.get(URL.format(agent_id=agent.id)).json()

    assert body["cases_visible"] is False
    assert body["cases"] == []
    assert body["totals"]["held"] is None
    assert body["totals"]["denied"] is None
    assert body["totals"]["tool_calls"] == 0


def test_own_work_member_sees_cases_only_for_own_agent(
    client: Any, db_session: Any, test_user: Any, monkeypatch: Any
) -> None:
    """A member limited to their own work sees cases of agents they own."""
    from preloop.api.endpoints import account

    mine, _ = _agent(db_session, test_user, owner=test_user.id)
    theirs, _ = _agent(db_session, test_user)
    for agent in (mine, theirs):
        _case(db_session, test_user, agent, status="pending", ago_minutes=1)
    db_session.commit()
    from preloop.services import agent_visibility

    monkeypatch.setattr(account, "own_work_user_id", lambda db, user: user.id)
    monkeypatch.setattr(agent_visibility, "own_work_user_id", lambda db, user: user.id)

    assert client.get(URL.format(agent_id=mine.id)).json()["cases_visible"] is True
    other = client.get(URL.format(agent_id=theirs.id)).json()
    assert other["cases_visible"] is False
    assert all(value is None for value in other["totals"].values())
    detail = client.get(
        f"/api/v1/agents/{theirs.id}?lightweight=true&include=aggregate"
    )
    assert detail.json()["aggregate"] is None


def test_tool_calls_follow_every_session_the_agent_owns(
    client: Any, db_session: Any, test_user: Any
) -> None:
    """Calls in a session run as ("managed_agent", id) count like the aggregate."""
    agent, _ = _agent(db_session, test_user)
    now = datetime.now(UTC).replace(tzinfo=None)
    run = models.RuntimeSession(
        account_id=test_user.account_id,
        session_source_type="flow_run",
        session_source_id=f"run-{uuid4().hex[:8]}",
        runtime_principal_type="managed_agent",
        runtime_principal_id=str(agent.id),
        started_at=now,
        last_activity_at=now,
    )
    other = models.RuntimeSession(
        account_id=test_user.account_id,
        session_source_type="claude_code",
        session_source_id=f"other-{uuid4().hex[:8]}",
        runtime_principal_type="claude_code",
        runtime_principal_id="someone-else",
        started_at=now,
        last_activity_at=now,
    )
    db_session.add_all([run, other])
    db_session.flush()
    _call(db_session, test_user, run, "succeeded")
    _call(db_session, test_user, other, "succeeded")
    db_session.commit()

    body = client.get(URL.format(agent_id=agent.id)).json()

    assert body["totals"]["tool_calls"] == 1


def test_no_session_or_cost_grants(
    client: Any, db_session: Any, test_user: Any, monkeypatch: Any
) -> None:
    """Independent grants control the agent's counts and spend."""
    from preloop.utils import permissions

    agent, session = _agent(db_session, test_user)
    _call(db_session, test_user, session, "denied")
    _case(db_session, test_user, agent, status="approved", ago_minutes=2)
    db_session.commit()
    missing = {"view_cost"}
    monkeypatch.setattr(
        permissions, "user_holds_permission", lambda db, user, name: name not in missing
    )
    path = f"/api/v1/agents/{agent.id}"
    detail = client.get(
        path + "?lightweight=true&include=aggregate,usage_by_model"
    ).json()
    assert detail["aggregate"] is None
    assert detail["usage_by_model"] == []
    activity = client.get(path + "/activity").json()
    assert activity["totals"]["tool_calls"] == 1
    assert activity["totals"]["sessions"] == 1
    missing.add("view_runtime_sessions")
    activity = client.get(path + "/activity").json()
    assert activity["totals"]["tool_calls"] is None
    assert activity["totals"]["sessions"] is None
    assert activity["totals"]["denied"] is None
    assert activity["totals"]["held"] == 1
    assert activity["cases_visible"]


def test_agent_session_total_matches_reader(
    client: Any, db_session: Any, test_user: Any
) -> None:
    """Per-run identities and the bound session share one reader count."""
    agent, session = _agent(db_session, test_user)
    now = datetime.now(UTC)
    for source in (agent.session_source_id + ":run", "unrelated:run"):
        run = models.RuntimeSession(
            account_id=test_user.account_id,
            session_source_type=session.session_source_type,
            session_source_id=source,
            runtime_principal_type=session.runtime_principal_type,
            runtime_principal_id=source,
            started_at=(now - timedelta(days=12)).replace(tzinfo=None),
            last_activity_at=(now - timedelta(minutes=3)).replace(tzinfo=None),
        )
        db_session.add(run)
        db_session.flush()
        _call(db_session, test_user, run, "succeeded")
    db_session.commit()
    filters = {
        "agent_id": str(agent.id),
        "start_date": (now - timedelta(days=7)).isoformat(),
    }
    page = client.post(
        "/api/v1/sessions/query", json={"filters": filters, "limit": 5}
    ).json()
    count = client.post(
        "/api/v1/sessions/query", json={"filters": filters, "count_only": True}
    ).json()
    facts = client.get(
        URL.format(agent_id=agent.id), params={"start_date": filters["start_date"]}
    ).json()["totals"]
    assert facts["tool_calls"] == 1
    assert facts["sessions"] == count["total"] == len(page["items"]) == 2


def test_range_cost_reads_only_the_agents_runs(
    db_session: Any, test_user: Any, monkeypatch: Any
) -> None:
    """The agent's spend is probed by its runs, with the same total.

    On a copy of a large installation the agent page mapped every receipt of
    the account in the range, about 400 thousand a month, to keep the few of
    one agent.
    """
    from preloop.models.crud import session_collection
    from preloop.services.session_reader import reader_scope

    agent, session = _agent(db_session, test_user)
    now = datetime.now(UTC).replace(tzinfo=None)
    other = models.RuntimeSession(
        account_id=test_user.account_id,
        session_source_type="claude_code",
        session_source_id=f"other-{uuid4().hex[:8]}",
        runtime_principal_type="claude_code",
        runtime_principal_id="someone-else",
        started_at=now,
        last_activity_at=now,
    )
    db_session.add(other)
    db_session.flush()
    for runtime, cost in ((session, 1.5), (session, 2.0), (other, 40.0)):
        db_session.add(
            models.ApiUsage(
                account_id=test_user.account_id,
                runtime_session_id=runtime.id,
                action_type="model_gateway",
                endpoint="/v1/messages",
                method="POST",
                status_code=200,
                duration=0.1,
                model_alias="example-model",
                estimated_cost=cost,
                currency="USD",
                timestamp=now - timedelta(minutes=2),
            )
        )
    db_session.flush()
    probes: list[Any] = []
    original = session_collection._metered

    def spy(scope: Any, runtime_ids: Any = None, threads: Any = None) -> Any:
        probes.append(runtime_ids)
        return original(scope, runtime_ids, threads)

    monkeypatch.setattr(session_collection, "_metered", spy)
    scope = reader_scope(db_session, test_user)
    assert scope is not None
    cost = session_collection.agent_range_cost(
        db_session,
        scope,
        agent.id,
        datetime.now(UTC) - timedelta(days=1),
        datetime.now(UTC) + timedelta(minutes=1),
    )
    assert cost == 3.5
    assert probes == [[session.id]]


def test_range_cost_binds_each_run_list_once(db_session: Any, test_user: Any) -> None:
    """A long run history stays one parameter per list, not one per id."""
    from sqlalchemy import event, select

    from preloop.models.crud import session_collection
    from preloop.services.session_reader import reader_scope

    scope = reader_scope(db_session, test_user)
    assert scope is not None
    runs = [uuid4() for _ in range(70_000)]
    threads = [uuid4() for _ in range(70_000)]
    sizes: list[int] = []

    def record(*args: Any) -> None:
        parameters = args[3]
        sizes.append(len(parameters) if hasattr(parameters, "__len__") else 0)

    engine = db_session.get_bind()
    event.listen(engine, "before_cursor_execute", record)
    try:
        for kept in ((runs, threads), (runs, None)):
            receipts = session_collection._metered(scope, *kept)
            assert db_session.execute(select(receipts.c.target)).all() == []
    finally:
        event.remove(engine, "before_cursor_execute", record)
    assert sizes and max(sizes) < 40


def test_calls_outside_the_tool_set_count_as_denied(
    client: Any, db_session: Any, test_user: Any
) -> None:
    """The gateway refuses these before a session exists; the page counts them."""
    state = console_preference.get(db_session, test_user)
    console_preference.update(
        db_session, test_user, revision=state.revision, changes={"new_console": True}
    )
    agent, _ = _agent(db_session, test_user)
    other, _ = _agent(db_session, test_user)

    for target in (agent, agent, other):
        record_denial(
            db_session,
            UserContext(
                user_id=str(test_user.id),
                account_id=str(test_user.account_id),
                username="agent-owner",
                managed_agent_id=str(target.id),
            ),
            "refund",
            "Lookup only",
        )
    db_session.commit()

    totals = client.get(URL.format(agent_id=agent.id)).json()["totals"]
    assert totals["denied"] == 2
    assert totals["tool_calls"] == 2
    assert client.get(URL.format(agent_id=other.id)).json()["totals"]["denied"] == 1


def test_cases_do_not_wait_for_the_facts(
    client: Any, db_session: Any, test_user: Any, monkeypatch: Any
) -> None:
    """A part that was not asked for is not read, and the answer says so."""
    from preloop.models.crud import agent_activity

    agent, session = _agent(db_session, test_user)
    _call(db_session, test_user, session, "succeeded")
    _case(db_session, test_user, agent, status="approved", ago_minutes=3)
    db_session.commit()
    url = URL.format(agent_id=agent.id)
    whole = client.get(url).json()
    assert whole["parts"] == ["facts", "cost", "cases"]

    facts = client.get(url, params={"parts": "facts"}).json()
    assert facts["parts"] == ["facts"]
    assert facts["totals"] == whole["totals"]
    assert facts["cases"] == []

    def refuse(*_args: Any, **_kwargs: Any) -> None:
        raise AssertionError("The counts were not asked for.")

    monkeypatch.setattr(agent_activity, "range_facts", refuse)
    cases = client.get(url, params={"parts": "cases"}).json()
    assert cases["parts"] == ["cases"]
    assert cases["cases"] == whole["cases"]
    assert cases["totals"]["tool_calls"] is None

    assert client.get(url, params={"parts": "cases,prices"}).status_code == 422
    assert client.get(url, params={"parts": ""}).status_code == 422
    unknown = URL.format(agent_id=uuid4())
    assert client.get(unknown, params={"parts": "cases"}).status_code == 404


def test_a_call_with_two_events_counts_once(db_session: Any, test_user: Any) -> None:
    """A pending call and its refusal are one call, and one refused call."""
    from preloop.models.crud import agent_activity
    from preloop.services.session_reader import reader_scope

    agent, session = _agent(db_session, test_user)
    now = datetime.now(UTC)
    for status, call, ago in (
        ("pending_approval", "one", 5),
        ("denied", "one", 4),
        ("denied", "one", 3),
        ("succeeded", "two", 2),
        ("denied", "", 6),
        ("denied", None, 7),
        (None, "three", 8),
    ):
        db_session.add(
            models.RuntimeSessionActivity(
                account_id=test_user.account_id,
                runtime_session_id=session.id,
                activity_type="tool_call",
                status=status,
                metadata_={} if call is None else {"correlation_id": call},
                timestamp=now - timedelta(minutes=ago),
            )
        )
    db_session.flush()

    def facts(new: bool) -> Any:
        return agent_activity.range_facts(
            db_session,
            account_id=test_user.account_id,
            agent_id=agent.id,
            scope=reader_scope(db_session, test_user),
            cases_visible=True,
            since=now - timedelta(days=1),
            until=now + timedelta(minutes=1),
            include_key_calls=new,
        )

    assert (facts(True).sessions, facts(True).tool_calls, facts(True).denied) == (
        1,
        5,
        3,
    )
    # Classic counts the events.
    assert (facts(False).tool_calls, facts(False).denied) == (7, 4)
