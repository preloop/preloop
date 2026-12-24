"""Your plan: every step is derived from live evidence, never from a save."""

from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import console_setup as setup

PLAN = "/api/v1/console/plan"
OUTCOMES = "/api/v1/console/outcomes"


def everything(_permission: str) -> bool:
    """Full read access."""
    return True


def states(steps: list[setup.Step]) -> list[str]:
    """Step states in order."""
    return [step.state for step in steps]


def server(db: Session, user: models.User, *, scanned: bool) -> models.MCPServer:
    """An account MCP server, optionally with one scanned tool."""
    row = models.MCPServer(
        account_id=user.account_id,
        name=f"docs-{uuid4().hex[:6]}",
        url="https://example.com/mcp",
        last_scan_at=datetime.now(UTC).isoformat() if scanned else None,
    )
    db.add(row)
    db.flush()
    if scanned:
        db.add(
            models.MCPTool(
                mcp_server_id=row.id,
                name="search_docs",
                input_schema={},
                discovered_at=datetime.now(UTC).isoformat(),
            )
        )
        db.flush()
    return row


def held_call(
    db: Session,
    user: models.User,
    *,
    target: models.MCPServer | None = None,
    **values: Any,
) -> models.ApprovalRequest:
    """A call held by a tool rule's workflow."""
    workflow = models.ApprovalWorkflow(
        account_id=user.account_id,
        name=f"wf-{uuid4().hex[:6]}",
        approval_type="standard",
    )
    db.add(workflow)
    db.flush()
    config = models.ToolConfiguration(
        tool_name="stripe_create_refund",
        tool_source="mcp" if target else "builtin",
        mcp_server_id=target.id if target else None,
        account_id=user.account_id,
        approval_workflow_id=workflow.id,
    )
    db.add(config)
    db.flush()
    rule_id = uuid4()
    db.add(
        models.ToolAccessRule(
            id=rule_id,
            account_id=user.account_id,
            tool_configuration_id=config.id,
            condition_type="expression",
            action="require_approval",
            priority=1,
            is_enabled=True,
            approval_workflow_id=workflow.id,
        )
    )
    row = models.ApprovalRequest(
        account_id=user.account_id,
        tool_configuration_id=config.id,
        approval_workflow_id=workflow.id,
        execution_id=uuid4().hex,
        tool_name="stripe_create_refund",
        tool_args={"amount": 100},
        status="pending",
        requested_at=datetime.now(UTC),
        approval_token=uuid4().hex,
        rule_context={"rule_id": str(rule_id)},
        **values,
    )
    db.add(row)
    db.flush()
    return row


def review_flow(db: Session, user: models.User, *, enabled: bool = True) -> models.Flow:
    """A review flow triggered by pull requests."""
    row = models.Flow(
        account_id=user.account_id,
        name=f"Review {uuid4().hex[:6]}",
        prompt_template="Review the pull request.",
        agent_type="openhands",
        agent_config={},
        trigger_event_source="tracker",
        trigger_event_types=["pull_request_opened"],
        is_enabled=enabled,
    )
    db.add(row)
    db.flush()
    return row


def run(db: Session, flow: models.Flow, status: str) -> models.FlowExecution:
    """One finished run of a flow."""
    row = models.FlowExecution(flow_id=flow.id, status=status)
    db.add(row)
    db.flush()
    return row


def test_approve_rail_before_and_after_each_event(
    db_session: Session, test_user: models.User
) -> None:
    """Slow scanner, a rule never hit, a held call, then a decision."""
    account = test_user.account_id
    rail = setup.rail(db_session, account, "approve", everything)
    assert states(rail) == ["todo", "todo", "todo", "waiting"]
    assert rail[3].evidence == "Waiting for a matching call."
    server(db_session, test_user, scanned=False)
    assert setup.rail(db_session, account, "approve", everything)[0].state == "waiting"
    server(db_session, test_user, scanned=True)
    first = setup.rail(db_session, account, "approve", everything)[0]
    assert (first.state, first.facts["tools"]) == ("done", 1)
    call = held_call(db_session, test_user)
    rail = setup.rail(db_session, account, "approve", everything)
    assert rail[1].state == "done"
    assert rail[3].state == "needs_you"  # matching call without a decision
    call.status = "approved"
    call.decided_by_ai = True
    db_session.flush()
    assert setup.rail(db_session, account, "approve", everything)[3].state != "done"
    call.decided_by_ai = False
    db_session.flush()
    assert setup.rail(db_session, account, "approve", everything)[3].state == "done"


def test_revoked_connection_reopens_the_step(
    db_session: Session, test_user: models.User
) -> None:
    """A revoked tools-only connection no longer counts."""
    token = models.OAuthMCPAccessToken(
        token_hash=uuid4().hex,
        client_id="client",
        user_id=test_user.id,
        account_id=test_user.account_id,
        auth_context={},
        scopes=[],
    )
    db_session.add(token)
    db_session.flush()
    account = test_user.account_id
    assert setup.rail(db_session, account, "approve", everything)[2].state == "done"
    token.is_revoked = True
    db_session.flush()
    assert setup.rail(db_session, account, "approve", everything)[2].state == "todo"


@pytest.mark.parametrize("kind", ["github", "gitlab", "azure_devops", "bitbucket"])
def test_each_review_tracker_is_a_peer(
    db_session: Session, test_user: models.User, kind: str
) -> None:
    """Each of the four trackers verifies the first review step."""
    db_session.add(
        models.Tracker(
            account_id=test_user.account_id,
            name=kind,
            tracker_type=kind,
            is_valid=True,
        )
    )
    db_session.flush()
    step = setup.rail(db_session, test_user.account_id, "review", everything)[0]
    assert step.state == "done"
    assert step.facts["providers"] == [kind]


def test_review_needs_a_posted_review_not_just_a_run(
    db_session: Session, test_user: models.User
) -> None:
    """A successful run without a publication receipt stays waiting."""
    account = test_user.account_id
    flow = review_flow(db_session, test_user, enabled=False)
    assert setup.rail(db_session, account, "review", everything)[1].evidence == (
        "The review flow is paused."
    )
    flow.is_enabled = True
    execution = run(db_session, flow, "SUCCEEDED")
    rail = setup.rail(db_session, account, "review", everything)
    assert rail[1].state == "done"
    assert (rail[2].state, rail[2].evidence) == (
        "waiting",
        "A run finished but no review was posted.",
    )
    db_session.add(
        models.ReviewPublicationReceipt(
            account_id=account,
            execution_id=execution.id,
            provider="github",
            repository="example/api",
            pull_request="7",
            review_action="comment",
        )
    )
    db_session.flush()
    posted = setup.rail(db_session, account, "review", everything)[2]
    assert posted.state == "done"
    assert posted.href == f"/console/flows/executions/{execution.id}"


def test_govern_rail_uncovered_device_and_pending_delivery(
    db_session: Session, test_user: models.User
) -> None:
    """Gaps stay visible; the first saved decision completes the rail."""
    account = test_user.account_id
    assert states(setup.rail(db_session, account, "govern", everything)) == [
        "todo",
        "waiting",
        "todo",
    ]
    now = datetime.now(UTC)
    db_session.add_all(
        [
            models.DiscoveryDevice(
                account_id=account, workstation_fingerprint="fp-1", reported_at=now
            ),
            models.ExpectedDevice(
                account_id=account,
                device_ref_hash="a" * 64,
                platform="macos",
                attributes={},
                last_reported_at=now,
            ),
            models.ExpectedDevice(
                account_id=account,
                device_ref_hash="b" * 64,
                platform="macos",
                attributes={},
            ),
        ]
    )
    db_session.flush()
    found = setup.rail(db_session, account, "govern", everything)[0]
    assert found.state == "done"
    assert found.evidence == "1 of 2 expected machines report."
    assert found.facts["gaps"] == 1
    db_session.add_all(
        [
            models.ExtensionDecisionEvent(
                account_id=account,
                agent_kind="claude_code",
                extension_kind="skill",
                extension_id="notes",
                action="state_changed",
            ),
            models.ExtensionPolicyDelivery(
                account_id=account,
                agent_kind="claude_code",
                workstation_fingerprint="fp-1",
                platform="macos",
                state="not_delivered",
                reported_at=now,
            ),
        ]
    )
    db_session.flush()
    decided = setup.rail(db_session, account, "govern", everything)[2]
    assert decided.state == "done"
    assert decided.facts["delivery"] == {"not_delivered": 1}


def test_automate_failed_run_stays_open(
    db_session: Session, test_user: models.User
) -> None:
    """A failed first run links its cause and does not finish the rail."""
    flow = review_flow(db_session, test_user)
    failed = run(db_session, flow, "FAILED")
    rail = setup.rail(db_session, test_user.account_id, "automate", everything)
    assert rail[0].state == "done"
    assert rail[2].state == "needs_you"
    assert rail[2].href == f"/console/flows/executions/{failed.id}"


def test_no_access_and_errors_are_unknown_never_done(
    db_session: Session, test_user: models.User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A step the caller cannot read, or that fails, says Cannot tell yet."""
    server(db_session, test_user, scanned=True)
    rail = setup.rail(
        db_session, test_user.account_id, "approve", lambda p: p != "view_tools"
    )
    assert rail[0].state == "unknown"
    assert rail[0].facts == {"reason": "no_access"}

    def broken(*_args: Any) -> setup.Step:
        from sqlalchemy.exc import OperationalError

        raise OperationalError("select", {}, Exception("timeout"))

    monkeypatch.setitem(setup.READS, "rule", broken)
    rail = setup.rail(db_session, test_user.account_id, "approve", everything)
    assert rail[1].state == "unknown"
    assert rail[0].state == "done"  # other steps still read


def test_plan_read_for_single_rail(client: TestClient) -> None:
    """One outcome returns its rail and no team plan."""
    client.put(OUTCOMES, json={"choices": ["approve"]})
    body = client.get(PLAN).json()
    assert body["kind"] == "rail"
    assert [rail["outcome"] for rail in body["rails"]] == ["approve"]
    assert [s["key"] for s in body["rails"][0]["steps"]] == [
        "server",
        "rule",
        "connect",
        "decision",
    ]
    assert body["team"] is None


def colleague(db: Session, user: models.User) -> models.User:
    """A second active person in the account."""
    row = models.User(
        account_id=user.account_id,
        username=f"second-{uuid4().hex[:6]}",
        email=f"{uuid4().hex[:6]}@example.com",
        is_active=True,
    )
    db.add(row)
    db.flush()
    return row


def test_plan_read_for_mixed_outcomes(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """With a colleague, two outcomes keep all six rows and count only their own."""
    colleague(db_session, test_user)
    client.put(OUTCOMES, json={"choices": ["review", "approve"]})
    body = client.get(PLAN).json()
    assert body["kind"] == "team"
    team = body["team"]
    assert [s["key"] for s in team["steps"]] == list(models.PLAN_STEP_KEYS)
    assert team["rails"] == ["approve", "review"]
    assert all(s["owner"]["id"] == str(test_user.id) for s in team["steps"])
    assert team["progress"] == {"verified": 0, "skipped": 0, "total": 2}
    # "Bring the team" is optional here, so it is never next.
    assert team["next"]["key"] in {"review", "controls"}


def test_team_controls_show_each_of_three(
    db_session: Session, test_user: models.User
) -> None:
    """Controls report which of rule, budget and check have evidence."""
    held_call(db_session, test_user)
    step = next(
        s
        for s in setup.team_plan(db_session, test_user.account_id, everything)
        if s.key == "controls"
    )
    assert step.evidence == "1 of 3 in place."
    assert step.facts["controls"] == {"rule": True, "budget": False, "check": False}


def test_saved_schedule_without_report(
    db_session: Session, test_user: models.User
) -> None:
    """A saved weekly schedule waits for its first report."""
    db_session.add(
        models.Flow(
            account_id=test_user.account_id,
            name="Delivery report",
            prompt_template="Report.",
            agent_type="openhands",
            agent_config={"report_kind": "delivery_report"},
            trigger_event_source="schedule",
            schedule_config={"cron": "0 9 * * 1", "timezone": "Europe/Paris"},
        )
    )
    db_session.flush()
    step = next(
        s
        for s in setup.team_plan(db_session, test_user.account_id, everything)
        if s.key == "reports"
    )
    assert (step.state, step.evidence) == ("waiting", "Schedule saved. No report yet.")
    assert step.facts["timezone"] == "Europe/Paris"


def test_saved_targets_are_conditional_and_isolate_runs(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """An unrelated success cannot complete either selected flow."""
    other = review_flow(db_session, test_user)
    run(db_session, other, "SUCCEEDED")
    selected = review_flow(db_session, test_user)
    failed = run(db_session, selected, "FAILED")
    choices = ["automate", "review"]
    initial = client.put(OUTCOMES, json={"choices": choices}).json()
    page = client.get(f"{PLAN}/targets/automate", params={"q": selected.name}).json()
    assert page["total"] == 1
    assert page["items"][0]["id"] == str(selected.id)
    data = {
        "choices": choices,
        "revision": initial["revision"],
        "targets": {key: {"flow_id": str(selected.id)} for key in choices},
    }
    saved = client.put(OUTCOMES, json=data)
    assert saved.status_code == 200
    assert saved.json()["revision"] != initial["revision"]
    assert client.put(OUTCOMES, json=data).status_code == 409
    rails = client.get(PLAN).json()["rails"]
    assert all(r["target"]["name"] == selected.name for r in rails)
    assert rails[1]["steps"][-1]["href"].endswith(str(failed.id))
    assert rails[0]["steps"][-1]["state"] == "waiting"
    selected.retired_at = datetime.now(UTC)
    db_session.flush()
    rails = client.get(PLAN).json()["rails"]
    assert all("name" not in r["target"] for r in rails)
    assert selected.name not in str(rails)
    assert all(s["state"] == "unknown" for r in rails for s in r["steps"])


def test_targets_reject_foreign_and_denied_resources(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    test_viewer_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A target ID neither grants access nor exposes foreign inventory."""
    from preloop.plugins import account_hooks

    foreign = server(db_session, test_viewer_user, scanned=True)
    mine = server(db_session, test_user, scanned=False)
    initial = client.put(OUTCOMES, json={"choices": ["approve"]}).json()

    def save(row: models.MCPServer) -> int:
        return client.put(
            OUTCOMES,
            json={
                "choices": ["approve"],
                "revision": initial["revision"],
                "targets": {"approve": {"server_id": str(row.id)}},
            },
        ).status_code

    assert save(foreign) == 422
    assert save(mine) == 200
    rail = client.get(PLAN).json()["rails"][0]
    assert rail["steps"][0]["state"] == "waiting"
    monkeypatch.setattr(account_hooks, "get_authorizer", lambda: object())
    monkeypatch.setattr(account_hooks, "filter_viewable", lambda *_args: [])
    assert mine.name not in client.get(PLAN).text
    assert client.get(f"{PLAN}/targets/approve").json()["total"] == 0
    assert foreign.name not in client.get(PLAN).text


def test_scoped_extension_decision_tracks_current_content(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Only the chosen reported identity and content can satisfy the rail."""
    now = datetime.now(UTC)
    fields = dict(
        account_id=test_user.account_id,
        agent_kind="cli",
        extension_kind="skill",
        extension_id="test-item",
        content_hash="a" * 64,
    )
    item = models.DiscoveredExtension(
        **fields,
        workstation_fingerprint="device",
        source_kind="local",
        scope="user",
        first_seen_at=now,
        last_seen_at=now,
    )
    db_session.add(item)
    db_session.flush()
    initial = client.put(OUTCOMES, json={"choices": ["govern"]}).json()
    assert client.put(
        OUTCOMES,
        json={
            "choices": ["govern"],
            "revision": initial["revision"],
            "targets": {"govern": {"extension_id": str(item.id)}},
        },
    ).is_success

    def state() -> str:
        return client.get(PLAN).json()["rails"][0]["steps"][-1]["state"]

    assert state() == "todo"
    db_session.add(models.ExtensionDecisionEvent(**fields, action="pin_added"))
    db_session.flush()
    assert state() == "done"
    item.content_hash = "b" * 64
    db_session.flush()
    assert state() == "todo"


def test_personal_call_is_bound_to_live_login(
    db_session: Session,
    test_user: models.User,
) -> None:
    """A different or revoked login never supplies the personal case link."""
    token = models.OAuthMCPAccessToken(
        token_hash=uuid4().hex,
        client_id="client",
        user_id=test_user.id,
        account_id=test_user.account_id,
        auth_context={},
        scopes=[],
    )
    db_session.add(token)
    request = held_call(db_session, test_user, requester_session_digest=uuid4().hex)
    assert setup.personal_call(db_session, test_user) is None
    request.requester_session_digest = token.token_hash
    db_session.flush()
    assert setup.personal_call(db_session, test_user) == {
        "href": f"/console/approval/{request.id}",
        "status": "Held",
    }
    # Approved after the waiting call had gone: nothing ran.
    request.status = "approved"
    request.rule_context = {"caller_stopped_at": "2026-01-01T10:00:00+00:00"}
    db_session.flush()
    assert setup.personal_call(db_session, test_user) == {
        "href": f"/console/approval/{request.id}",
        "status": "Approved, did not run",
    }
    token.is_revoked = True
    db_session.flush()
    assert setup.personal_call(db_session, test_user) is None


def test_unselected_inventory_requires_a_real_choice(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An empty inventory starts setup. Several candidates never pick the first."""
    from preloop.plugins import account_hooks

    monkeypatch.setattr(account_hooks, "get_authorizer", lambda: object())
    client.put(OUTCOMES, json={"choices": ["automate"]})

    def first() -> dict[str, Any]:
        return client.get(PLAN).json()["rails"][0]["steps"][0]

    assert first()["href"] == "/console/flows/new"
    one = review_flow(db_session, test_user)
    assert first()["href"] == f"/console/flows/{one.id}"
    review_flow(db_session, test_user)
    # Two flows are saved, so that step is done; no flow is named for them.
    assert (first()["state"], first()["facts"]) == ("done", {})
    assert first()["href"] is None
    steps = client.get(PLAN).json()["rails"][0]["steps"]
    assert steps[-1]["facts"] == {"reason": "choose"}


def test_a_mature_account_counts_what_it_already_did(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Several servers and none chosen: the steps done anywhere are done."""
    client.put(OUTCOMES, json={"choices": ["approve"]})
    server(db_session, test_user, scanned=True)
    target = server(db_session, test_user, scanned=True)

    def read() -> dict[str, Any]:
        return client.get(PLAN).json()["rails"][0]

    before = read()
    assert before["progress"]["verified"] == 1
    assert [step["facts"] for step in before["steps"][1:]] == [{"reason": "choose"}] * 3
    call = held_call(db_session, test_user, target=target)
    call.status = "approved"
    # A colleague connected the agent, not the person who reads the plan.
    agent_key(db_session, colleague(db_session, test_user))
    db_session.flush()
    rail = read()
    assert rail["progress"] == {"verified": 4, "skipped": 0, "total": 4}
    assert "name" not in rail["target"]
    # Nobody chose a server, so no step points at one.
    assert {step["href"] for step in rail["steps"]} == {None}
    preview = client.get(PLAN + "/preview").json()["rails"]
    assert [r["progress"] for r in preview if r["outcome"] == "approve"] == [
        rail["progress"]
    ]


def test_a_flow_that_ran_speaks_for_the_account(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """The oldest flow never ran; a newer one did, so a first run exists."""
    client.put(OUTCOMES, json={"choices": ["automate"]})
    review_flow(db_session, test_user)
    run(db_session, review_flow(db_session, test_user), "SUCCEEDED")
    [rail] = client.get(PLAN).json()["rails"]
    assert [step["state"] for step in rail["steps"]] == ["done"] * 3


def test_single_inventory_names_its_target_without_asking(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With one candidate the rail names it and offers no picker; two ask."""
    from preloop.plugins import account_hooks

    monkeypatch.setattr(account_hooks, "get_authorizer", lambda: object())
    client.put(OUTCOMES, json={"choices": ["automate"]})

    def target() -> dict[str, Any]:
        return client.get(PLAN).json()["rails"][0]["target"]

    assert "name" not in target()
    one = review_flow(db_session, test_user)
    assert target()["name"] == one.name
    assert target()["id"] == str(one.id)
    assert target()["only"] is True
    review_flow(db_session, test_user)
    assert "name" not in target()
    assert "only" not in target()


@pytest.mark.parametrize(
    ("repository", "number", "expected"),
    [
        ("example/other", "7", "waiting"),
        ("example/api", "9", "waiting"),
        ("example/api", "7", "done"),
    ],
)
def test_receipt_must_match_selected_repository_and_request(
    db_session: Session,
    test_user: models.User,
    repository: str,
    number: str,
    expected: str,
) -> None:
    """A receipt for another repository or request cannot finish this flow."""
    flow = review_flow(db_session, test_user)
    execution = models.FlowExecution(
        flow_id=flow.id,
        status="SUCCEEDED",
        trigger_event_details={
            "payload": {"repository": {"full_name": "example/api"}, "number": 7}
        },
    )
    db_session.add(execution)
    db_session.flush()
    db_session.add(
        models.ReviewPublicationReceipt(
            account_id=test_user.account_id,
            execution_id=execution.id,
            provider="github",
            repository=repository,
            pull_request=number,
            review_action="comment",
        )
    )
    db_session.flush()
    steps = setup.rail(db_session, test_user.account_id, "review", everything, flow)
    assert steps[-1].state == expected


def test_controls_respect_read_access_and_saved_enforcement(
    db_session: Session, test_user: models.User
) -> None:
    """The sheet rechecks its saved policy without revealing inaccessible facts."""
    db_session.add(
        models.ExtensionEnforcementPolicy(
            account_id=test_user.account_id,
            agent_kind="claude_code",
            options={"deny_unapproved_at_runtime": True},
        )
    )
    db_session.flush()

    def controls(can: setup.Can) -> setup.Step:
        return next(
            s
            for s in setup.team_plan(db_session, test_user.account_id, can)
            if s.key == "controls"
        )

    assert controls(everything).facts["controls"]["check"]
    denied = controls(lambda p: p == "view_policies")
    assert denied.state == "unknown"
    assert denied.facts["controls"] == {"rule": False}


def test_approval_target_requires_the_same_server_rule_and_member_session(
    db_session: Session, test_user: models.User
) -> None:
    """A decision for a different server, rule or login is unrelated."""
    mine = server(db_session, test_user, scanned=True)
    other = server(db_session, test_user, scanned=True)
    token = models.OAuthMCPAccessToken(
        token_hash=uuid4().hex,
        client_id="client",
        user_id=test_user.id,
        account_id=test_user.account_id,
        auth_context={},
        scopes=[],
    )
    db_session.add(token)
    request = held_call(
        db_session, test_user, target=mine, requester_session_digest=token.token_hash
    )

    def state(target: models.MCPServer) -> str:
        db_session.flush()
        steps = setup.rail(
            db_session,
            test_user.account_id,
            "approve",
            everything,
            target,
            test_user.id,
        )
        return steps[-1].state

    assert state(other) == "waiting"
    assert state(mine) == "needs_you"
    request.status = "approved"
    request.decided_by_ai = False
    assert state(mine) == "done"
    token.is_revoked = True
    assert state(mine) == "waiting"
    token.is_revoked = False
    request.rule_context = {"rule_id": str(uuid4())}
    assert state(mine) == "waiting"


def test_a_call_held_by_a_tool_set_reaches_the_decision_step(
    db_session: Session, test_user: models.User
) -> None:
    """An agent's own selection can hold a call before any rule matches it."""
    mine = server(db_session, test_user, scanned=True)
    other = server(db_session, test_user, scanned=True)
    _, _, key = agent_key(db_session, test_user)
    request = held_call(db_session, test_user, target=mine, api_key_id=key.id)

    def state(target: models.MCPServer) -> str:
        db_session.flush()
        return setup.rail(
            db_session,
            test_user.account_id,
            "approve",
            everything,
            target,
            test_user.id,
        )[-1].state

    request.rule_context = {"source": "tool_set", "tool_set": "Agent selection"}
    assert state(mine) == "needs_you"
    assert state(other) == "waiting"  # held on another server
    request.status = "approved"
    request.decided_by_ai = False
    assert state(mine) == "done"
    request.rule_context = {"source": "something_else"}
    assert state(mine) == "waiting"
    request.rule_context = {"source": "tool_set"}
    key.is_active = False
    assert state(mine) == "waiting"  # the person's own agent no longer counts


def test_the_decision_step_needs_a_call_that_ran(
    db_session: Session, test_user: models.User
) -> None:
    """An approval nobody was waiting for any more completes nothing."""
    request = held_call(db_session, test_user)
    request.decided_by_ai = False

    def step() -> setup.Step:
        db_session.flush()
        return setup._decision(db_session, test_user.account_id)

    stopped = {**request.rule_context, "caller_stopped_at": "2026-12-24T10:00:00Z"}
    polled = {**request.rule_context, "mcp_execution": "poll"}
    request.status = "approved"
    request.rule_context = stopped
    assert step().state == "waiting"
    assert "did not run" in step().evidence
    assert step().href == f"/console/approval/{request.id}"
    request.rule_context = polled
    assert step().state == "waiting"
    assert step().evidence == (
        "Approved. The call has not run yet: it runs when the agent asks again."
    )
    # It has started, and nothing has come back from it yet.
    request.tool_result = {"_executing": True}
    assert step().state == "waiting"
    assert "is running" in step().evidence
    request.tool_result = {"status": "ok"}
    assert step().state == "done"
    request.tool_result = None
    request.rule_context = {"rule_id": stopped["rule_id"]}
    assert step().state == "done"
    # Nothing shows what became of a call that a coding agent's hook held.
    assert step().evidence == "A held call was approved."
    request.rule_context = {**request.rule_context, "tool_source": "builtin"}
    assert step().evidence == "An approved call ran."


def test_a_denial_completes_the_step_when_a_caller_heard_it(
    db_session: Session, test_user: models.User
) -> None:
    """A denied call proves the gate, unless nobody was waiting any more."""
    request = held_call(db_session, test_user)
    request.decided_by_ai = False
    request.status = "declined"
    rule = dict(request.rule_context)
    waited = {**rule, "tool_source": "mcp", "mcp_execution": "inline"}

    def step() -> setup.Step:
        db_session.flush()
        return setup._decision(db_session, test_user.account_id)

    request.rule_context = waited
    assert step().state == "waiting"  # no person decided it
    request.responses = [{"user_id": str(test_user.id), "decision": "declined"}]
    assert step().state == "done"
    assert step().evidence == "The call was denied and did not run."
    assert step().href == f"/console/approval/{request.id}"
    request.rule_context = {**waited, "caller_stopped_at": "2026-12-24T10:00:00Z"}
    assert step().state == "waiting"
    assert "nobody was waiting" in step().evidence
    request.rule_context = {**waited, "mcp_execution": "poll"}
    assert step().state == "waiting"
    assert "Nothing shows" in step().evidence
    # A hook may have given up unnoticed, so the step claims no more than this.
    request.rule_context = rule
    assert step().state == "done"
    assert step().evidence == "A held call was denied."


def oauth_token(
    db: Session, user: models.User, **values: Any
) -> models.OAuthMCPAccessToken:
    """One sign-in of an app, already past its one hour life by default."""
    row = models.OAuthMCPAccessToken(
        **{
            "token_hash": uuid4().hex,
            "client_id": f"client-{uuid4().hex[:6]}",
            "user_id": user.id,
            "account_id": user.account_id,
            "auth_context": {},
            "scopes": [],
            "expires_at": 1,
            **values,
        }
    )
    db.add(row)
    db.flush()
    return row


def agent_key(
    db: Session, user: models.User, *, used: bool = True
) -> tuple[models.ManagedAgent, models.ManagedAgentCredential, models.ApiKey]:
    """An agent with its own key instead of a member sign-in."""
    agent = models.ManagedAgent(
        account_id=user.account_id,
        owner_user_id=user.id,
        display_name=f"agent-{uuid4().hex[:6]}",
        agent_kind="custom",
        session_source_type="custom",
        session_source_id=uuid4().hex,
        session_reference=uuid4().hex,
        lifecycle_state="active",
        lifecycle_updated_at=datetime.now(UTC).replace(tzinfo=None),
        last_seen_at=datetime.now(UTC).replace(tzinfo=None),
    )
    key = models.ApiKey(
        account_id=user.account_id,
        user_id=user.id,
        name=f"key-{uuid4().hex[:6]}",
        key_hash=uuid4().hex,
        key_prefix=uuid4().hex[:8],
        scopes=["mcp:read"],
        last_used_at=datetime.now(UTC).replace(tzinfo=None) if used else None,
    )
    db.add_all([agent, key])
    db.flush()
    credential = models.ManagedAgentCredential(
        account_id=user.account_id,
        managed_agent_id=agent.id,
        api_key_id=key.id,
        created_by_user_id=user.id,
        name=key.name,
        last_issued_at=datetime.now(UTC).replace(tzinfo=None),
    )
    db.add(credential)
    db.flush()
    return agent, credential, key


def test_finished_steps_stay_finished_after_the_sign_in_expires(
    db_session: Session, test_user: models.User
) -> None:
    """An idle app does not undo the plan. Revoking it does."""
    mine = server(db_session, test_user, scanned=True)
    token = oauth_token(db_session, test_user)
    call = held_call(
        db_session, test_user, target=mine, requester_session_digest=token.token_hash
    )
    call.status = "approved"

    def rail() -> list[str]:
        db_session.flush()
        return states(
            setup.rail(
                db_session,
                test_user.account_id,
                "approve",
                everything,
                mine,
                test_user.id,
            )
        )

    assert rail() == ["done"] * 4
    token.is_revoked = True
    assert rail() == ["done", "done", "todo", "waiting"]


def test_an_older_sign_in_generation_does_not_count(
    db_session: Session, test_user: models.User
) -> None:
    """Signing out everywhere ends the connection too."""
    oauth_token(db_session, test_user)
    test_user.auth_generation += 1
    db_session.flush()
    rail = setup.rail(
        db_session,
        test_user.account_id,
        "approve",
        everything,
        None,
        test_user.id,
    )
    assert rail[2].state == "todo"


def test_an_agent_with_its_own_key_counts_until_it_is_revoked(
    db_session: Session, test_user: models.User
) -> None:
    """The key must have been used, and the agent, credential and key be live."""
    mine = server(db_session, test_user, scanned=True)
    agent, credential, key = agent_key(db_session, test_user, used=False)
    call = held_call(db_session, test_user, target=mine, api_key_id=key.id)
    call.status = "approved"

    def rail(user: models.User = test_user) -> list[str]:
        db_session.flush()
        return states(
            setup.rail(
                db_session,
                test_user.account_id,
                "approve",
                everything,
                mine,
                user.id,
            )
        )[2:]

    assert rail()[0] == "todo"
    key.last_used_at = datetime.now(UTC).replace(tzinfo=None)
    assert rail() == ["done", "done"]
    for row, name, revoked, live in (
        (agent, "lifecycle_state", "suspended", "active"),
        (credential, "status", "revoked", "active"),
        (key, "is_active", False, True),
    ):
        setattr(row, name, revoked)
        assert rail() == ["todo", "waiting"], name
        setattr(row, name, live)
    assert rail() == ["done", "done"]


def test_evidence_of_another_account_never_counts(
    db_session: Session, test_user: models.User
) -> None:
    """The same person elsewhere proves nothing here."""
    other = models.Account(organization_name=f"other-{uuid4().hex[:6]}")
    db_session.add(other)
    db_session.flush()
    oauth_token(db_session, test_user, account_id=other.id)
    agent, credential, key = agent_key(db_session, test_user)
    agent.account_id = credential.account_id = key.account_id = other.id
    db_session.flush()
    rail = setup.rail(
        db_session, test_user.account_id, "approve", everything, None, test_user.id
    )
    assert rail[2].state == "todo"


def test_open_steps_lead_to_their_dialog(
    db_session: Session, test_user: models.User
) -> None:
    """An unfinished step never opens an empty list."""
    mine = server(db_session, test_user, scanned=True)

    def links(outcome: str, target: Any = None) -> list[str | None]:
        return [
            step.href
            for step in setup.rail(
                db_session,
                test_user.account_id,
                outcome,
                everything,
                target,
                test_user.id,
            )
        ]

    assert links("approve", mine)[1:3] == [
        f"/console/rules?dialog=write&server={mine.id}&plan=approve",
        "/console/agents/connections?dialog=connect&plan=approve",
    ]
    assert links("approve")[1] == "/console/rules?dialog=write&plan=approve"
    assert links("review")[:2] == ["/console/flows/new?setup=reviews"] * 2


def test_one_person_gets_no_team_plan_unless_asked(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Two outcomes stay two short lists until somebody else joins."""
    saved = client.put(OUTCOMES, json={"choices": ["approve", "review"]}).json()
    assert saved["plan"] is False
    body = client.get(PLAN).json()
    assert body["kind"] == "rail"
    assert [rail["outcome"] for rail in body["rails"]] == ["approve", "review"]
    assert body["team"] is None

    colleague(db_session, test_user)
    body = client.get(PLAN).json()
    assert body["kind"] == "team"
    assert len(body["team"]["steps"]) == 6


def test_one_person_who_asks_for_a_team_gets_the_team_plan(client: TestClient) -> None:
    """The team card is the way to ask."""
    saved = client.put(OUTCOMES, json={"choices": ["team"]}).json()
    assert saved["plan"] is True
    assert client.get(PLAN).json()["kind"] == "team"
