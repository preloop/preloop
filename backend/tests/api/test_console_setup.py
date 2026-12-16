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


def held_call(db: Session, user: models.User, **values: Any) -> models.ApprovalRequest:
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
        tool_source="builtin",
        account_id=user.account_id,
        approval_workflow_id=workflow.id,
    )
    db.add(config)
    db.flush()
    db.add(
        models.ToolAccessRule(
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


def test_plan_read_for_mixed_outcomes(
    client: TestClient, test_user: models.User
) -> None:
    """Multi-selection keeps all six steps and links the chosen rails."""
    client.put(OUTCOMES, json={"choices": ["review", "approve"]})
    body = client.get(PLAN).json()
    assert body["kind"] == "team"
    team = body["team"]
    assert [s["key"] for s in team["steps"]] == list(models.PLAN_STEP_KEYS)
    assert team["rails"] == ["approve", "review"]
    assert all(s["owner"]["id"] == str(test_user.id) for s in team["steps"])
    assert team["progress"] == {"verified": 0, "skipped": 0, "total": 6}
    assert team["next"]["key"] == "team"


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
