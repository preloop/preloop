"""Team rollout plan: corrected step reads, outcome rows and the member view.

Every state is derived on read. Nothing here stores whether a step was
verified; the tests change account evidence and read again.
"""

from datetime import UTC, datetime, timedelta
from typing import Any, Iterator
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import event
from sqlalchemy.orm import Session

from preloop.api.auth import get_current_active_user
from preloop.api.endpoints import console_outcomes
from preloop.models import models
from preloop.models.crud import console_setup as setup
from preloop.models.crud import crud_account_sso_connection, crud_role, crud_user
from tests.endpoints.test_delivery_report_policy import _project
from tests.permission_helpers import grant_permission

PLAN = "/api/v1/console/plan"
OUTCOMES = "/api/v1/console/outcomes"


def everything(_permission: str) -> bool:
    """Full read access."""
    return True


def member(
    db: Session, account_id: Any, name: str = "Jane Doe", active: bool = True
) -> models.User:
    """A member of the account."""
    handle = uuid4().hex
    return crud_user.create(
        db,
        obj_in={
            "account_id": account_id,
            "username": handle,
            "email": f"{handle}@example.com",
            "full_name": name,
            "is_active": active,
        },
    )


def invitation(
    db: Session, user: models.User, *, days: int = 7
) -> models.UserInvitation:
    """A pending invitation that expires in ``days`` (negative: expired)."""
    row = models.UserInvitation(
        account_id=user.account_id,
        email=f"{uuid4().hex[:8]}@example.com",
        invited_by=user.id,
        token=uuid4().hex,
        status="pending",
        expires_at=datetime.now(UTC) + timedelta(days=days),
    )
    db.add(row)
    db.flush()
    return row


def team_step(db: Session, user: models.User, key: str) -> setup.Step:
    """Derive one team step with full access."""
    return setup.team_plan(db, user.account_id, everything, keys={key})[0]


def flow(db: Session, user: models.User, **values: Any) -> models.Flow:
    """A saved flow of the account."""
    values.setdefault("account_id", user.account_id)
    row = models.Flow(
        name=f"Flow {uuid4().hex[:6]}",
        prompt_template="Do the work.",
        agent_type="openhands",
        agent_config=values.pop("agent_config", {}),
        **values,
    )
    db.add(row)
    db.flush()
    return row


def preset(db: Session, user: models.User) -> models.Flow:
    """A preset flow other flows can be saved from."""
    return flow(db, user, is_preset=True, account_id=None)


def report_flow(
    db: Session, user: models.User, *, scheduled: bool = True
) -> models.Flow:
    """The weekly delivery report flow, made from a preset."""
    return flow(
        db,
        user,
        agent_config={"report_kind": "delivery_report"},
        trigger_event_source="schedule",
        schedule_config={"cron": "0 9 * * 1", "timezone": "UTC"} if scheduled else None,
        source_preset_id=preset(db, user).id,
    )


def report_run(
    db: Session, row: models.Flow, *, status: str, result: Any, days_ago: int = 0
) -> models.FlowExecution:
    """One run of the report flow."""
    run = models.FlowExecution(
        flow_id=row.id,
        status=status,
        result=result,
        start_time=datetime.now(UTC) - timedelta(days=days_ago),
    )
    db.add(run)
    db.flush()
    return run


def tracker(db: Session, user: models.User) -> models.Tracker:
    """A connected, valid tracker."""
    row = models.Tracker(
        account_id=user.account_id,
        name="Code host",
        tracker_type="github",
        url="https://example.com",
        api_key="unused",
        is_active=True,
        is_valid=True,
    )
    db.add(row)
    db.flush()
    return row


def step(body: dict[str, Any], key: str) -> dict[str, Any]:
    """One step of the team plan in a plan read."""
    return next(s for s in body["team"]["steps"] if s["key"] == key)


# --------------------------------------------------------------------------
# Step 1: Bring the team
# --------------------------------------------------------------------------


def test_team_waits_on_pending_invitations_and_reads_sign_on(
    db_session: Session, test_user: models.User
) -> None:
    """Acceptance 15."""
    first = team_step(db_session, test_user, "team")
    assert first.state == "todo"
    member(db_session, test_user.account_id)
    done = team_step(db_session, test_user, "team")
    assert (done.state, done.evidence) == ("done", "2 members.")
    pending = invitation(db_session, test_user)
    waiting = team_step(db_session, test_user, "team")
    assert (waiting.state, waiting.evidence) == (
        "waiting",
        "2 members. 1 invitation pending.",
    )
    assert waiting.href == "/console/people/invitations"
    pending.expires_at = datetime.now(UTC) - timedelta(minutes=1)
    db_session.flush()
    assert team_step(db_session, test_user, "team").state == "done"
    crud_account_sso_connection.create_for_account(
        db_session,
        account_id=test_user.account_id,
        protocol="oidc",
        fields={
            "name": "Directory",
            "enabled": True,
            "oidc_issuer": "https://idp.example.com",
        },
    )
    signed = team_step(db_session, test_user, "team")
    assert signed.evidence == "2 members. Single sign-on is on."
    assert signed.facts["sso"] is True


def test_one_member_without_invitations_is_todo(
    db_session: Session, test_user: models.User
) -> None:
    """A single member and no invitation still needs the team brought in."""
    row = team_step(db_session, test_user, "team")
    assert row.state == "todo"
    assert row.facts == {"members": 1, "pending_invites": 0, "sso": False}


# --------------------------------------------------------------------------
# Step 2: Onboard agents
# --------------------------------------------------------------------------


def test_agents_counts_people_with_an_active_agent(
    db_session: Session, test_user: models.User
) -> None:
    """Acceptance 16."""
    colleague = member(db_session, test_user.account_id)
    now = datetime.now(UTC)

    def agent(owner: models.User, state: str) -> None:
        db_session.add(
            models.ManagedAgent(
                account_id=owner.account_id,
                owner_user_id=owner.id,
                display_name=uuid4().hex[:6],
                agent_kind="codex",
                session_source_type="client",
                session_source_id=uuid4().hex,
                lifecycle_updated_at=now,
                last_seen_at=now,
                lifecycle_state=state,
            )
        )
        db_session.flush()

    agent(test_user, "active")
    agent(test_user, "active")
    agent(colleague, "decommissioned")
    row = team_step(db_session, test_user, "agents")
    assert row.facts["members"] == 2
    assert row.facts["people_covered"] == 1
    assert row.evidence.endswith(" 1 of 2 people have an agent.")


# --------------------------------------------------------------------------
# Step 3: First flow, code review
# --------------------------------------------------------------------------


def test_paused_review_flow_keeps_its_sentence_and_link(
    db_session: Session, test_user: models.User
) -> None:
    """Acceptance 17."""
    paused = flow(
        db_session,
        test_user,
        trigger_event_source="tracker",
        trigger_event_types=["pull_request_opened"],
        is_enabled=False,
    )
    row = team_step(db_session, test_user, "review")
    assert (row.state, row.evidence) == ("todo", "The review flow is paused.")
    assert row.href == f"/console/flows/{paused.id}"


def test_no_review_flow_keeps_the_generic_need(
    db_session: Session, test_user: models.User
) -> None:
    """With no review flow at all the need is the sentence."""
    row = team_step(db_session, test_user, "review")
    assert row.state == "todo"
    assert row.evidence == "A tracker and a reviewer. Connect chat only if needed."


# --------------------------------------------------------------------------
# Step 4: More flows from presets
# --------------------------------------------------------------------------


def test_presets_ignore_review_report_retired_and_builtin_flows(
    db_session: Session, test_user: models.User
) -> None:
    """Acceptance 18."""
    source = preset(db_session, test_user).id
    flow(
        db_session,
        test_user,
        source_preset_id=source,
        trigger_event_source="tracker",
        trigger_event_types=["pull_request_opened"],
    )
    report_flow(db_session, test_user)
    flow(
        db_session,
        test_user,
        source_preset_id=source,
        retired_at=datetime.now(UTC),
    )
    flow(db_session, test_user, source_preset_id=source, builtin_agent=True)
    assert team_step(db_session, test_user, "presets").state == "todo"
    other = flow(db_session, test_user, source_preset_id=source)
    done = team_step(db_session, test_user, "presets")
    assert (done.state, done.facts["saved"]) == ("done", 1)
    paused = flow(db_session, test_user, source_preset_id=source, is_enabled=False)
    waiting = team_step(db_session, test_user, "presets")
    assert (waiting.state, waiting.evidence) == (
        "waiting",
        "1 of 2 preset flows are paused.",
    )
    assert other.id != paused.id


# --------------------------------------------------------------------------
# Step 6: Reports
# --------------------------------------------------------------------------


def test_reports_without_schedule_or_tracker(
    db_session: Session, test_user: models.User
) -> None:
    """Acceptance 19, the two To do sentences."""
    first = team_step(db_session, test_user, "reports")
    assert (first.state, first.evidence) == ("todo", "Needs a connected tracker first.")
    assert first.href == "/console/trackers"
    tracker(db_session, test_user)
    second = team_step(db_session, test_user, "reports")
    assert (second.state, second.evidence) == ("todo", "Not scheduled.")
    assert second.href == "/console/reports/delivery"
    assert second.facts["cost_per_pull_request"] is None


def test_reports_flow_schedule_waits_fails_and_posts(
    db_session: Session, test_user: models.User
) -> None:
    """Acceptance 19: waiting, a failed latest report, then a posted one."""
    row = report_flow(db_session, test_user)
    waiting = team_step(db_session, test_user, "reports")
    assert (waiting.state, waiting.href) == ("waiting", "/console/reports/delivery")
    report_run(db_session, row, status="SUCCEEDED", result={"summary": {}}, days_ago=14)
    failed = report_run(db_session, row, status="FAILED", result=None, days_ago=7)
    needs = team_step(db_session, test_user, "reports")
    assert (needs.state, needs.evidence) == ("needs_you", "The last report failed.")
    assert needs.href == f"/console/reports/delivery/{failed.id}"
    timed = report_run(db_session, row, status="TIMEOUT", result=None, days_ago=3)
    assert team_step(db_session, test_user, "reports").href.endswith(str(timed.id))
    posted = report_run(db_session, row, status="SUCCEEDED", result={"summary": {}})
    done = team_step(db_session, test_user, "reports")
    assert (done.state, done.evidence) == ("done", "Weekly report posted.")
    assert done.href == f"/console/reports/delivery/{posted.id}"


@pytest.mark.parametrize(
    ("status", "result"),
    [("FAILED", {"status": "error"}), ("SUCCEEDED", {"status": "error"})],
)
def test_reports_failed_run_with_a_result_is_not_done(
    db_session: Session, test_user: models.User, status: str, result: dict[str, Any]
) -> None:
    """A stored error report is a failure, not a posted report."""
    row = report_flow(db_session, test_user)
    failed = report_run(db_session, row, status=status, result=result)
    needs = team_step(db_session, test_user, "reports")
    assert (needs.state, needs.evidence) == ("needs_you", "The last report failed.")
    assert needs.href == f"/console/reports/delivery/{failed.id}"


def test_reports_made_by_hand_do_not_hide_a_failing_schedule(
    db_session: Session, test_user: models.User
) -> None:
    """Two failed scheduled runs need a person until a scheduled one succeeds."""
    row = report_flow(db_session, test_user)
    due = {"payload": {"scheduled_at": "2026-12-01T09:00:00Z"}}
    first = report_run(db_session, row, status="FAILED", result=None, days_ago=14)
    first.trigger_event_details = due
    report_run(db_session, row, status="SUCCEEDED", result={"summary": {}}, days_ago=1)
    db_session.flush()
    # One failure is not yet a failing schedule.
    assert team_step(db_session, test_user, "reports").state == "done"
    second = report_run(db_session, row, status="TIMEOUT", result=None, days_ago=7)
    second.trigger_event_details = due
    db_session.flush()
    needs = team_step(db_session, test_user, "reports")
    assert (needs.state, needs.evidence) == (
        "needs_you",
        "The scheduled reports are failing.",
    )
    assert needs.href == f"/console/reports/delivery/{second.id}"
    fixed = report_run(db_session, row, status="SUCCEEDED", result={"summary": {}})
    fixed.trigger_event_details = due
    db_session.flush()
    assert team_step(db_session, test_user, "reports").state == "done"


def test_reports_delivery_schedule_counts_as_scheduled(
    db_session: Session, test_user: models.User
) -> None:
    """Acceptance 19: the Reports page's own schedule is a schedule too."""
    report_flow(db_session, test_user, scheduled=False)
    project = _project(db_session, test_user.account_id, "example/app")
    db_session.add(
        models.DeliverySchedule(
            account_id=test_user.account_id,
            project_id=project.id,
            owner_id=test_user.id,
            settings={"timezone": "Europe/Paris"},
            revision=1,
            next_at=datetime.now(UTC) + timedelta(days=1),
        )
    )
    db_session.flush()
    row = team_step(db_session, test_user, "reports")
    assert (row.state, row.evidence) == ("waiting", "Schedule saved. No report yet.")
    assert row.facts["timezone"] == "Europe/Paris"


def test_reports_page_and_start_agree_on_the_schedule(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """A schedule kept on the flow, or held by others, is still a schedule."""
    from preloop.models.crud import console_preference

    chosen = console_preference.get(db_session, test_user, None)
    console_preference.update(
        db_session,
        test_user,
        revision=chosen.revision,
        changes={"new_console": True},
    )
    path = "/api/v1/delivery-reports/schedules"
    row = report_flow(db_session, test_user, scheduled=False)
    body = client.get(path).json()
    assert (body["flow"], body["others"]) == (None, False)
    row.schedule_config = {"cron": "0 9 * * 1", "timezone": "UTC"}
    project = _project(db_session, test_user.account_id, "example/app")
    colleague = models.User(
        account_id=test_user.account_id,
        username=f"colleague-{uuid4().hex[:8]}",
        email=f"{uuid4().hex[:8]}@example.com",
        is_active=True,
    )
    db_session.add(colleague)
    db_session.flush()
    db_session.add(
        models.DeliverySchedule(
            account_id=test_user.account_id,
            project_id=project.id,
            owner_id=colleague.id,
            settings={"timezone": "UTC", "recipients": []},
            revision=1,
            next_at=datetime.now(UTC) + timedelta(days=1),
        )
    )
    db_session.flush()
    body = client.get(path).json()
    assert body["flow"] == {"id": str(row.id), "name": row.name}
    assert body["others"] is True
    assert body["schedules"] == []
    row.is_enabled = False
    db_session.flush()
    assert client.get(path).json()["flow"] is None


@pytest.fixture
def flow_loads(db_session: Session) -> Iterator[list[str]]:
    """Record every statement that selects whole flow rows."""
    seen: list[str] = []

    def record(_conn: Any, _cursor: Any, statement: str, *_args: Any) -> None:
        seen.append(statement)

    engine = db_session.get_bind()
    event.listen(engine, "before_cursor_execute", record)
    try:
        yield seen
    finally:
        event.remove(engine, "before_cursor_execute", record)


def test_reports_never_loads_other_scheduled_flows(
    db_session: Session, test_user: models.User, flow_loads: list[str]
) -> None:
    """Acceptance 20: 300 scheduled flows, one bounded query per question."""
    db_session.add_all(
        [
            models.Flow(
                account_id=test_user.account_id,
                name=f"Nightly {n}",
                prompt_template="Run.",
                agent_type="openhands",
                agent_config={},
                trigger_event_source="schedule",
                schedule_config={"cron": "0 1 * * *"},
            )
            for n in range(300)
        ]
    )
    report_flow(db_session, test_user)
    db_session.flush()
    flow_loads.clear()
    row = team_step(db_session, test_user, "reports")
    assert row.state == "waiting"
    reads = [s for s in flow_loads if "FROM flow " in s or "FROM flow\n" in s]
    assert reads, flow_loads
    # Every flow read filters on the report kind in SQL and is limited.
    assert all("agent_config" in s and "LIMIT" in s for s in reads), reads


# --------------------------------------------------------------------------
# Optional rows and outcome rows
# --------------------------------------------------------------------------


def test_plan_without_team_counts_only_the_chosen_outcomes(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Acceptance 21."""
    member(db_session, test_user.account_id)
    client.put(OUTCOMES, json={"choices": ["review", "approve"]})
    body = client.get(PLAN).json()
    team = body["team"]
    assert [s["number"] for s in team["steps"]] == [1, 2, 3, 4, 5, 6]
    required = {s["key"] for s in team["steps"] if not s["optional"]}
    assert required == {"review", "controls"}
    assert team["progress"]["total"] == 2
    review = step(body, "review")
    assert review["facts"]["rail"]["outcome"] == "review"
    assert review["facts"]["rail"]["total"] == 3
    assert review["href"] == "/console?outcome=review"
    assert step(body, "controls")["facts"]["rail"]["outcome"] == "approve"
    assert team["next"]["key"] in {"review", "controls"}
    assert team["next"]["key"] != "team"
    refused = client.patch(
        f"{PLAN}/steps/team",
        json={
            "action": "skip",
            "revision": step(body, "team")["revision"],
            "reason": "x",
        },
    )
    assert refused.status_code == 422
    assert refused.json()["detail"] == "This step is optional."


def test_both_rails_done_completes_the_plan(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Acceptance 21: two complete outcomes complete the plan."""
    member(db_session, test_user.account_id)
    client.put(OUTCOMES, json={"choices": ["review", "approve"]})

    def done(_db: Any, _account: Any, outcome: str, *_args: Any) -> list[setup.Step]:
        return [setup.Step(key, setup.DONE, "Done.") for key, _ in setup.RAILS[outcome]]

    monkeypatch.setattr(setup, "rail", done)
    team = client.get(PLAN).json()["team"]
    assert team["progress"] == {"verified": 2, "skipped": 0, "total": 2}
    assert team["next"] is None


def test_team_choice_makes_every_step_required(client: TestClient) -> None:
    """Acceptance 22."""
    client.put(OUTCOMES, json={"choices": ["team", "review"]})
    team = client.get(PLAN).json()["team"]
    assert not any(s["optional"] for s in team["steps"])
    assert team["progress"]["total"] == 6
    assert "rail" not in step({"team": team}, "review")["facts"]


def test_removed_evidence_reopens_a_done_step(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Acceptance 23: pausing the review flow leaves Done on the next read."""
    client.put(OUTCOMES, json={"choices": ["team"]})
    tracker(db_session, test_user)
    review = flow(
        db_session,
        test_user,
        trigger_event_source="tracker",
        trigger_event_types=["pull_request_opened"],
    )
    run = models.FlowExecution(flow_id=review.id, status="SUCCEEDED")
    db_session.add(run)
    db_session.flush()
    db_session.add(
        models.ReviewPublicationReceipt(
            account_id=test_user.account_id,
            execution_id=run.id,
            repository="example/app",
            pull_request="7",
            provider="github",
            review_action="COMMENT",
        )
    )
    db_session.flush()
    assert step(client.get(PLAN).json(), "review")["state"] == "done"
    review.is_enabled = False
    db_session.flush()
    reopened = step(client.get(PLAN).json(), "review")
    assert reopened["state"] == "todo"
    assert reopened["evidence"] == "The review flow is paused."


def test_failed_read_is_unknown_never_done(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Acceptance 24."""
    from sqlalchemy.exc import OperationalError

    client.put(OUTCOMES, json={"choices": ["team"]})

    def broken(*_args: Any) -> setup.Step:
        raise OperationalError("select", {}, Exception("timeout"))

    monkeypatch.setitem(setup.READS, "presets", broken)
    body = client.get(PLAN).json()
    assert step(body, "presets")["state"] == "unknown"
    assert body["team"]["progress"]["verified"] == 0


# --------------------------------------------------------------------------
# Owners
# --------------------------------------------------------------------------


def test_deactivated_owner_reads_owner_left(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Acceptance 34: the name is not shown once the owner left."""
    client.put(OUTCOMES, json={"choices": ["team"]})
    gone = member(db_session, test_user.account_id, "Former Member", active=False)
    row = db_session.query(models.ConsolePlanStep).filter_by(
        account_id=test_user.account_id, step_key="agents"
    )[0]
    row.owner_id = gone.id
    db_session.flush()
    agents = step(client.get(PLAN).json(), "agents")
    assert agents["owner"] is None
    assert agents["owner_left"] is True
    assert agents["number"] == 2


@pytest.fixture
def as_member(app: FastAPI) -> Iterator[Any]:
    """Act as another member who is not a plan editor."""
    original = console_outcomes.has_permission

    def use(user: models.User) -> None:
        app.dependency_overrides[get_current_active_user] = lambda: user
        console_outcomes.has_permission = lambda *_args: False  # type: ignore[assignment]

    try:
        yield use
    finally:
        console_outcomes.has_permission = original  # type: ignore[assignment]


# --------------------------------------------------------------------------
# Start: the read-only preview
# --------------------------------------------------------------------------

PREVIEW = "/api/v1/console/plan/preview"


def test_preview_agrees_with_the_plan_read_after_saving(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Acceptance 2: same state word and sentence as the saved plan."""
    member(db_session, test_user.account_id)
    invitation(db_session, test_user)
    report_flow(db_session, test_user)
    preview = client.get(PREVIEW)
    assert preview.status_code == 200, preview.text
    team = preview.json()["team"]
    assert [s["number"] for s in team["steps"]] == [1, 2, 3, 4, 5, 6]
    assert team["progress"]["total"] == 6
    assert all("owner" not in s and "revision" not in s for s in team["steps"])
    client.put(OUTCOMES, json={"choices": ["team"]})
    saved = client.get(PLAN).json()["team"]["steps"]
    assert [(s["key"], s["state"], s["evidence"]) for s in team["steps"]] == [
        (s["key"], s["state"], s["evidence"]) for s in saved
    ]


def test_preview_writes_nothing(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Acceptance 3: no outcome row and no plan step row afterwards."""
    assert client.get(PREVIEW).status_code == 200
    db_session.expire_all()
    account = test_user.account_id
    assert (
        db_session.query(models.ConsoleOutcome).filter_by(account_id=account).count()
        == 0
    )
    assert (
        db_session.query(models.ConsolePlanStep).filter_by(account_id=account).count()
        == 0
    )


def test_preview_counts_each_outcome_it_may_target(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Acceptance 6: the four single outcomes carry their progress."""
    tracker(db_session, test_user)
    rails = {r["outcome"]: r["progress"] for r in client.get(PREVIEW).json()["rails"]}
    assert set(rails) == {"approve", "review", "govern", "automate"}
    assert rails["review"]["verified"] >= 1
    assert rails["review"]["total"] == 3


def test_preview_needs_the_permission_to_change_outcomes(
    client: TestClient, as_member: Any, test_viewer_user: models.User
) -> None:
    """Acceptance 4."""
    as_member(test_viewer_user)
    refused = client.get(PREVIEW)
    assert refused.status_code == 403
    assert refused.json()["detail"] == "Only an admin can change account setup."


# --------------------------------------------------------------------------
# Find
# --------------------------------------------------------------------------

NAVIGATION = "/api/v1/console/navigation"


def test_find_lists_the_plan_only_when_the_person_can_read_it(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    as_member: Any,
) -> None:
    """Acceptance 39."""
    assert "plan" not in client.get(NAVIGATION).json()["children"]["home"]
    client.put(OUTCOMES, json={"choices": ["approve"]})
    assert "plan" not in client.get(NAVIGATION).json()["children"]["home"]
    client.put(OUTCOMES, json={"choices": ["team"]})
    assert "plan" in client.get(NAVIGATION).json()["children"]["home"]
    colleague = member(db_session, test_user.account_id)
    as_member(colleague)
    assert "plan" not in client.get(NAVIGATION).json()["children"]["home"]
    row = (
        db_session.query(models.ConsolePlanStep)
        .filter_by(account_id=test_user.account_id, step_key="agents")
        .one()
    )
    row.owner_id = colleague.id
    db_session.flush()
    assert "plan" in client.get(NAVIGATION).json()["children"]["home"]


# --------------------------------------------------------------------------
# Hand off: who can take a step, and the Audit log
# --------------------------------------------------------------------------

PEOPLE = "/api/v1/console/plan/people"


def test_people_search_marks_who_can_take_the_step(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Acceptance 25: listed but not eligible without the step's permission."""
    from preloop.utils import permissions

    client.put(OUTCOMES, json={"choices": ["team"]})
    tom = member(db_session, test_user.account_id, "Tom Example")
    priya = member(db_session, test_user.account_id, "Priya Example")
    grant_permission(db_session, priya, "manage_policies")

    def marks() -> dict[str, bool]:
        people = client.get(PEOPLE, params={"step": "controls"}).json()["people"]
        return {p["name"]: p["eligible"] for p in people}

    # Exercise both modes regardless of which plugins are installed.
    monkeypatch.setattr(permissions, "members_have_full_access", lambda: True)
    assert marks()["Tom Example"] is True
    monkeypatch.setattr(permissions, "members_have_full_access", lambda: False)
    found = marks()
    assert found["Tom Example"] is False
    assert found["Priya Example"] is True
    assert tom.id != priya.id
    assert client.get(PEOPLE, params={"step": "nope"}).status_code == 422


def audit_events(db: Session, account_id: Any) -> list[models.AuditLog]:
    """Plan and outcome events of the account, oldest first."""
    return (
        db.query(models.AuditLog)
        .filter(
            models.AuditLog.account_id == account_id,
            models.AuditLog.resource_type.in_(["console_plan_step", "console_outcome"]),
        )
        .order_by(models.AuditLog.timestamp)
        .all()
    )


def test_each_plan_change_writes_exactly_one_event(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Acceptance 33 for choose, hand off, skip and restore."""
    account = test_user.account_id
    assert client.put(OUTCOMES, json={"choices": ["team"]}).status_code == 200
    events = audit_events(db_session, account)
    assert [(e.action, e.resource_id, e.user_id) for e in events] == [
        ("console_outcome_chosen", "team", test_user.id)
    ]
    # Saving the same choice again adds nothing and logs nothing.
    client.put(OUTCOMES, json={"choices": ["team"]})
    assert len(audit_events(db_session, account)) == 1

    colleague = member(db_session, account)
    grant_permission(db_session, colleague, "manage_agents")
    plan = client.get(PLAN).json()
    revision = step(plan, "agents")["revision"]
    handed = client.patch(
        f"{PLAN}/steps/agents",
        json={
            "action": "hand_off",
            "revision": revision,
            "owner_id": str(colleague.id),
        },
    )
    assert handed.status_code == 200
    moved = step(handed.json(), "agents")
    # The identical hand-off again is a no-op and writes nothing.
    client.patch(
        f"{PLAN}/steps/agents",
        json={
            "action": "hand_off",
            "revision": moved["revision"],
            "owner_id": str(colleague.id),
        },
    )
    # A stale change is refused and writes nothing.
    stale = client.patch(
        f"{PLAN}/steps/agents",
        json={"action": "skip", "revision": revision, "reason": "Later"},
    )
    assert stale.status_code == 409
    # A refused change (blank reason) writes nothing.
    blank = client.patch(
        f"{PLAN}/steps/agents",
        json={"action": "skip", "revision": moved["revision"], "reason": "  "},
    )
    assert blank.status_code == 422
    skipped = client.patch(
        f"{PLAN}/steps/agents",
        json={"action": "skip", "revision": moved["revision"], "reason": "Later"},
    )
    assert skipped.status_code == 200
    client.patch(
        f"{PLAN}/steps/agents",
        json={
            "action": "restore",
            "revision": step(skipped.json(), "agents")["revision"],
        },
    )
    events = audit_events(db_session, account)
    assert [(e.action, e.resource_id) for e in events] == [
        ("console_outcome_chosen", "team"),
        ("plan_step_handed_off", "agents"),
        ("plan_step_skipped", "agents"),
        ("plan_step_restored", "agents"),
    ]
    assert events[1].details == {
        "from_owner": str(test_user.id),
        "to_owner": str(colleague.id),
    }
    assert events[2].details == {"reason": "Later"}
    assert all(e.user_id == test_user.id for e in events)


# --------------------------------------------------------------------------
# Inbox: the step's own row and the editor's notices
# --------------------------------------------------------------------------


def inbox(db: Session, user: models.User) -> list[dict[str, Any]]:
    """The steps handed to this person and the notices about hand-offs."""
    from preloop.models.crud import console_inbox

    access = console_inbox.InboxAccess(view_flows=True)
    return [
        row
        for kind in ("steps", "assignments")
        for row in console_inbox.read_page(db, user, access, kind=kind)[0]
    ]


def inbox_count(db: Session, user: models.User) -> int:
    """The count of handed steps."""
    from preloop.models.crud import console_inbox

    counts = console_inbox.read_counts(
        db, user, console_inbox.InboxAccess(view_flows=True)
    )
    return int(counts["by_kind"].get("steps", 0))


def hand(client: TestClient, key: str, to: models.User) -> dict[str, Any]:
    """Hand a step to a member and return the plan read."""
    revision = step(client.get(PLAN).json(), key)["revision"]
    response = client.patch(
        f"{PLAN}/steps/{key}",
        json={"action": "hand_off", "revision": revision, "owner_id": str(to.id)},
    )
    assert response.status_code == 200, response.text
    return dict(response.json())


def test_inbox_row_carries_the_step_and_leaves_when_verified(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Acceptance 28: content, and leaving and returning with evidence."""
    client.put(OUTCOMES, json={"choices": ["team"]})
    priya = member(db_session, test_user.account_id, "Priya Example")
    grant_permission(db_session, priya, "create_flows")
    grant_permission(db_session, priya, "view_flows")
    hand(client, "presets", priya)
    rows = inbox(db_session, priya)
    assert [r["id"] for r in rows] == ["assignment:presets"]
    row = rows[0]
    assert row["title"] == "Test User handed you More flows from presets"
    assert row["evidence"]["number"] == 4
    assert row["evidence"]["sender"] == "Test User"
    assert row["evidence"]["state"] == "todo"
    assert row["evidence"]["sentence"] == "Choose what you need."
    assert row["evidence"]["can_hand_back"] is True
    assert row["fingerprint"] is None  # cannot be dismissed
    assert inbox_count(db_session, priya) == 1
    # Another person asked for it, so it is a request and not a problem.
    from preloop.models.crud import console_inbox

    access = console_inbox.InboxAccess(view_flows=True)
    places = {
        group: [
            r["id"]
            for r in console_inbox.read_page(db_session, priya, access, group=group)[0]
        ]
        for group in ("requests", "problems")
    }
    assert places == {"requests": ["assignment:presets"], "problems": []}
    # Verified: the row leaves by itself.
    saved = flow(
        db_session, test_user, source_preset_id=preset(db_session, test_user).id
    )
    assert inbox(db_session, priya) == []
    assert inbox_count(db_session, priya) == 0
    # It stops being verified: the row comes back.
    saved.is_enabled = False
    db_session.flush()
    back = inbox(db_session, priya)
    assert [r["evidence"]["state"] for r in back] == ["waiting"]


def test_inbox_row_leaves_when_skipped_handed_on_or_stopped(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Acceptance 28: skipped, handed to someone else, the plan stopped."""
    client.put(OUTCOMES, json={"choices": ["team"]})
    priya = member(db_session, test_user.account_id, "Priya Example")
    sam = member(db_session, test_user.account_id, "Sam Example")
    grant_permission(db_session, priya, "create_flows")
    grant_permission(db_session, priya, "view_flows")
    body = hand(client, "presets", priya)
    skipped = client.patch(
        f"{PLAN}/steps/presets",
        json={
            "action": "skip",
            "revision": step(body, "presets")["revision"],
            "reason": "Later",
        },
    ).json()
    assert inbox(db_session, priya) == []
    restored = client.patch(
        f"{PLAN}/steps/presets",
        json={"action": "restore", "revision": step(skipped, "presets")["revision"]},
    )
    assert restored.status_code == 200
    assert len(inbox(db_session, priya)) == 1
    grant_permission(db_session, sam, "create_flows")
    grant_permission(db_session, sam, "view_flows")
    hand(client, "presets", sam)
    assert inbox(db_session, priya) == []
    assert len(inbox(db_session, sam)) == 1
    # The plan stops: the team choice is removed.
    db_session.query(models.ConsoleOutcome).filter_by(
        account_id=test_user.account_id
    ).delete()
    db_session.flush()
    assert inbox(db_session, sam) == []
    assert inbox_count(db_session, sam) == 0


def test_own_step_creates_no_inbox_row(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Acceptance 29."""
    client.put(OUTCOMES, json={"choices": ["team"]})
    assert inbox(db_session, test_user) == []


def test_failed_read_keeps_the_row_without_state(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A step whose state cannot be read keeps its row, never hidden."""
    from sqlalchemy.exc import OperationalError

    client.put(OUTCOMES, json={"choices": ["team"]})
    priya = member(db_session, test_user.account_id, "Priya Example")
    grant_permission(db_session, priya, "create_flows")
    grant_permission(db_session, priya, "view_flows")
    hand(client, "presets", priya)

    def broken(*_args: Any, **_kwargs: Any) -> setup.Step:
        raise OperationalError("select", {}, Exception("timeout"))

    monkeypatch.setattr(setup, "plan_step", broken)
    rows = inbox(db_session, priya)
    assert len(rows) == 1
    assert rows[0]["evidence"]["state"] is None


def bind_invitation(
    client: TestClient, db_session: Session, test_user: models.User, key: str
) -> models.UserInvitation:
    """Bind a step to a fresh pending invitation by this editor."""
    invite = invitation(db_session, test_user)
    editor = crud_role.get_by_name(db_session, name="editor")
    assert editor is not None
    invite.role_ids = str(editor.id)
    db_session.flush()
    revision = step(client.get(PLAN).json(), key)["revision"]
    response = client.patch(
        f"{PLAN}/steps/{key}",
        json={
            "action": "hand_off",
            "revision": revision,
            "invitation_id": str(invite.id),
        },
    )
    assert response.status_code == 200, response.text
    return invite


def test_expired_invitation_tells_the_editor_once(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Acceptance 30."""
    from preloop.models.crud.attention_dismissal import crud_attention_dismissal

    client.put(OUTCOMES, json={"choices": ["team"]})
    invite = bind_invitation(client, db_session, test_user, "agents")
    assert inbox(db_session, test_user) == []
    invite.expires_at = datetime.now(UTC) - timedelta(hours=1)
    db_session.flush()
    rows = inbox(db_session, test_user)
    assert [r["id"] for r in rows] == ["plan-invite:agents"]
    assert rows[0]["title"] == f"The invitation for {invite.email} expired."
    assert rows[0]["detail"] == "Onboard agents is still with Test User."
    assert rows[0]["fingerprint"] == str(invite.id)
    crud_attention_dismissal.upsert(
        db_session,
        account_id=test_user.account_id,
        item_id="plan-invite:agents",
        fingerprint=str(invite.id),
        reason="dismissed",
        dismissed_by_user_id=test_user.id,
        commit=False,
    )
    assert inbox(db_session, test_user) == []
    # A later invitation that fails shows a new row.
    later = bind_invitation(client, db_session, test_user, "agents")
    later.status = "cancelled"
    db_session.flush()
    again = inbox(db_session, test_user)
    assert [r["fingerprint"] for r in again] == [str(later.id)]


def test_joining_without_access_tells_the_editor(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Acceptance 31."""
    from preloop.models.crud import console_plan
    from preloop.utils import permissions

    client.put(OUTCOMES, json={"choices": ["team"]})
    invite = bind_invitation(client, db_session, test_user, "agents")
    newcomer = member(db_session, test_user.account_id, "New Person")
    invite.status = "accepted"
    invite.accepted_by = newcomer.id
    db_session.flush()
    monkeypatch.setattr(permissions, "members_have_full_access", lambda: False)
    assert console_plan.route_accepted_invitation(db_session, invite, newcomer) == []
    monkeypatch.undo()
    rows = inbox(db_session, test_user)
    assert [r["id"] for r in rows] == ["plan-access:agents"]
    assert (
        rows[0]["title"] == "New Person joined without the access Onboard agents needs."
    )
    assert rows[0]["detail"] == "Onboard agents is still with Test User."


# --------------------------------------------------------------------------
# Hand back (F1) and the colleague's view. Separable: dropping hand back
# removes the tests below that send ``hand_back`` and nothing else.
# --------------------------------------------------------------------------


def hand_back(client: TestClient, key: str, revision: int, reason: str) -> Any:
    """Send one hand-back."""
    return client.patch(
        f"{PLAN}/steps/{key}",
        json={"action": "hand_back", "revision": revision, "reason": reason},
    )


def test_hand_back_returns_the_step_to_its_giver(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    as_member: Any,
) -> None:
    """Acceptance 32: the giver gets it back with the reason."""
    client.put(OUTCOMES, json={"choices": ["team"]})
    priya = member(db_session, test_user.account_id, "Priya Example")
    grant_permission(db_session, priya, "manage_agents")
    body = hand(client, "agents", priya)
    as_member(priya)
    mine = client.get(PLAN).json()
    assert step(mine, "agents")["can_hand_back"] is True
    revision = step(mine, "agents")["revision"]
    assert hand_back(client, "agents", revision, "   ").status_code == 422
    assert hand_back(client, "agents", revision, "x" * 1001).status_code == 422
    assert hand_back(client, "agents", revision - 1, "Not mine").status_code == 409
    returned = hand_back(client, "agents", revision, "  Not my area.  ")
    assert returned.status_code == 200, returned.text
    # Priya no longer owns it, so her plan read no longer carries it.
    assert returned.json()["team"]["steps"] == []
    again = hand_back(client, "agents", revision + 1, "Again")
    assert again.status_code == 403
    assert again.json()["detail"] == "This step is no longer yours."
    rows = inbox(db_session, test_user)
    assert [r["title"] for r in rows] == ["Priya Example handed back Onboard agents"]
    assert rows[0]["evidence"]["reason"] == "Not my area."
    assert rows[0]["evidence"]["can_hand_back"] is False
    assert inbox(db_session, priya) == []
    del body


def test_hand_back_never_cancels_a_pending_invitation(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    as_member: Any,
) -> None:
    """A step waiting on an invitation stays bound until the invitee joins."""
    from preloop.models.crud import console_plan

    client.put(OUTCOMES, json={"choices": ["team"]})
    priya = member(db_session, test_user.account_id, "Priya Example")
    grant_permission(db_session, priya, "manage_agents")
    hand(client, "agents", priya)
    invite = bind_invitation(client, db_session, test_user, "agents")
    as_member(priya)
    mine = client.get(PLAN).json()
    assert step(mine, "agents")["can_hand_back"] is False
    stored = (
        db_session.query(models.ConsolePlanStep)
        .filter_by(account_id=test_user.account_id, step_key="agents")
        .one()
    )
    refused = hand_back(client, "agents", stored.revision, "Not mine")
    assert refused.status_code == 403
    db_session.refresh(stored)
    assert stored.invitation_id == invite.id
    newcomer = member(db_session, test_user.account_id, "New Person")
    grant_permission(db_session, newcomer, "manage_agents")
    invite.status = "accepted"
    invite.accepted_by = newcomer.id
    db_session.flush()
    console_plan.route_accepted_invitation(db_session, invite, newcomer)
    db_session.refresh(stored)
    assert stored.owner_id == newcomer.id


def test_hand_back_shows_on_the_editors_plan_and_cannot_bounce(
    client: TestClient, db_session: Session, test_user: models.User, app: FastAPI
) -> None:
    """Acceptance 32: the plan row, and no second hand-back by the giver."""
    client.put(OUTCOMES, json={"choices": ["team"]})
    priya = member(db_session, test_user.account_id, "Priya Example")
    grant_permission(db_session, priya, "manage_agents")
    hand(client, "agents", priya)
    revision = step(client.get(PLAN).json(), "agents")["revision"]
    app.dependency_overrides[get_current_active_user] = lambda: priya
    assert hand_back(client, "agents", revision, "Not my area.").status_code == 200
    app.dependency_overrides[get_current_active_user] = lambda: test_user
    row = step(client.get(PLAN).json(), "agents")
    assert row["owner"]["id"] == str(test_user.id)
    assert row["assigned"]["back"] is True
    assert row["assigned"]["by"] == "Priya Example"
    assert row["assigned"]["reason"] == "Not my area."
    assert row["can_hand_back"] is False
    refused = hand_back(client, "agents", row["revision"], "Bounce")
    assert refused.status_code == 403


def test_hand_back_to_a_giver_who_left_leaves_no_owner(
    client: TestClient, db_session: Session, test_user: models.User, app: FastAPI
) -> None:
    """Acceptance 32: the step has no owner, and the editor can hand it off."""
    client.put(OUTCOMES, json={"choices": ["team"]})
    giver = member(db_session, test_user.account_id, "Former Admin")
    priya = member(db_session, test_user.account_id, "Priya Example")
    row = (
        db_session.query(models.ConsolePlanStep)
        .filter_by(account_id=test_user.account_id, step_key="agents")
        .one()
    )
    row.owner_id = priya.id
    row.assigned_by_id = giver.id
    row.history = [*row.history, {"action": "assigned", "actor": str(giver.id)}]
    giver.is_active = False
    db_session.flush()
    app.dependency_overrides[get_current_active_user] = lambda: priya
    returned = hand_back(client, "agents", row.revision, "Not mine.")
    assert returned.status_code == 200
    app.dependency_overrides[get_current_active_user] = lambda: test_user
    agents = step(client.get(PLAN).json(), "agents")
    assert agents["owner"] is None
    assert agents["unowned"] is True
    # Acceptance 34: a step without an active owner can be handed off.
    grant_permission(db_session, priya, "manage_agents")
    assert hand(client, "agents", priya)


def test_hand_back_allows_nothing_more(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    as_member: Any,
) -> None:
    """F1 negative lines: one field of one owned step, nothing else."""
    client.put(OUTCOMES, json={"choices": ["team"]})
    priya = member(db_session, test_user.account_id, "Priya Example")
    sam = member(db_session, test_user.account_id, "Sam Example")
    grant_permission(db_session, priya, "manage_agents")
    hand(client, "agents", priya)
    revisions = {
        s["key"]: s["revision"] for s in client.get(PLAN).json()["team"]["steps"]
    }
    as_member(priya)
    # Not a plan editor: no hand-off, skip or restore, even of her own step.
    for payload in (
        {"action": "hand_off", "owner_id": str(sam.id)},
        {"action": "skip", "reason": "Later"},
        {"action": "restore"},
    ):
        refused = client.patch(
            f"{PLAN}/steps/agents",
            json={**payload, "revision": revisions["agents"]},
        )
        assert refused.status_code == 403, payload
    # A hand-back cannot name a new owner.
    steer = client.patch(
        f"{PLAN}/steps/agents",
        json={
            "action": "hand_back",
            "revision": revisions["agents"],
            "reason": "x",
            "owner_id": str(sam.id),
        },
    )
    assert steer.status_code == 422
    # A step she does not own cannot be handed back.
    assert hand_back(client, "controls", revisions["controls"], "x").status_code == 403
    # A step created as hers (nobody gave it) cannot be handed back either.
    as_member(test_user)
    assert hand_back(client, "team", revisions["team"], "x").status_code == 403
    db_session.expire_all()
    stored = {
        r.step_key: (r.owner_id, r.revision)
        for r in db_session.query(models.ConsolePlanStep).filter_by(
            account_id=test_user.account_id
        )
    }
    assert stored["agents"] == (priya.id, revisions["agents"])
    assert stored["controls"] == (test_user.id, revisions["controls"])
    events = [e.action for e in audit_events(db_session, test_user.account_id)]
    assert "plan_step_handed_back" not in events


def test_hand_back_writes_one_audit_event(
    client: TestClient, db_session: Session, test_user: models.User, app: FastAPI
) -> None:
    """Acceptance 33 for hand back."""
    client.put(OUTCOMES, json={"choices": ["team"]})
    priya = member(db_session, test_user.account_id, "Priya Example")
    grant_permission(db_session, priya, "manage_agents")
    hand(client, "agents", priya)
    revision = step(client.get(PLAN).json(), "agents")["revision"]
    app.dependency_overrides[get_current_active_user] = lambda: priya
    hand_back(client, "agents", revision, "Not mine.")
    hand_back(client, "agents", revision, "Again.")  # refused, no event
    events = [
        e
        for e in audit_events(db_session, test_user.account_id)
        if e.action == "plan_step_handed_back"
    ]
    assert len(events) == 1
    assert events[0].user_id == priya.id
    assert events[0].details["reason"] == "Not mine."
    assert events[0].details["to_owner"] == str(test_user.id)


def test_member_is_sent_nothing_about_other_steps(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    as_member: Any,
) -> None:
    """Acceptance 35: the response body, not only the page."""
    import json

    client.put(OUTCOMES, json={"choices": ["team"]})
    tracker(db_session, test_user)
    report_flow(db_session, test_user)
    priya = member(db_session, test_user.account_id, "Priya Example")
    editor_view = client.get(PLAN).json()
    grant_permission(db_session, priya, "manage_agents")
    hand(client, "agents", priya)
    as_member(priya)
    body = client.get(PLAN).json()
    steps = body["team"]["steps"]
    assert [s["key"] for s in steps] == ["agents"]
    mine = steps[0]
    assert mine["number"] == 2
    assert mine["assigned"]["by"] == "Test User"
    assert mine["assigned"]["to_you"] is True
    assert body["team"]["rails"] == []
    text = json.dumps(body["team"])
    for other in editor_view["team"]["steps"]:
        if other["key"] == "agents":
            continue
        assert f'"{other["key"]}"' not in text, other["key"]
        assert other["evidence"] not in text, other["evidence"]
        if other.get("href"):
            assert other["href"] not in text


def test_member_without_steps_sees_none(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    as_member: Any,
) -> None:
    """Acceptance 37: the server sends no step at all."""
    client.put(OUTCOMES, json={"choices": ["team"]})
    as_member(member(db_session, test_user.account_id))
    assert client.get(PLAN).json()["team"]["steps"] == []


# --------------------------------------------------------------------------
# Stop tracking
# --------------------------------------------------------------------------


def stop(client: TestClient, choice: str, revision: str | None = None) -> Any:
    """Stop tracking one outcome with the current or a given revision."""
    if revision is None:
        revision = client.get(OUTCOMES).json()["revision"]
    return client.delete(f"{OUTCOMES}/{choice}", params={"revision": revision})


def snapshot(db: Session, account_id: Any) -> dict[str, Any]:
    """Every setup row stopping must leave alone, by id and update time."""
    db.expire_all()
    tables = {
        "members": models.User,
        "invitations": models.UserInvitation,
        "agents": models.ManagedAgent,
        "flows": models.Flow,
        "trackers": models.Tracker,
        "rules": models.ToolAccessRule,
        "budgets": models.BudgetPolicy,
        "steps": models.ConsolePlanStep,
    }
    return {
        name: sorted(
            (str(row.id), str(getattr(row, "updated_at", None)))
            for row in db.query(model).filter(model.account_id == account_id)
        )
        for name, model in tables.items()
    }


def test_stop_tracking_removes_only_the_choice(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Acceptance 8, 9 and 14."""
    account = test_user.account_id
    client.put(OUTCOMES, json={"choices": ["team"]})
    priya = member(db_session, account, "Priya Example")
    invitation(db_session, test_user)
    tracker(db_session, test_user)
    report_flow(db_session, test_user)
    grant_permission(db_session, priya, "manage_agents")
    hand(client, "agents", priya)
    before = snapshot(db_session, account)
    revision = client.get(OUTCOMES).json()["revision"]
    response = stop(client, "team", revision)
    assert response.status_code == 200, response.text
    assert response.json()["choices"] == []
    assert response.json()["plan"] is False
    assert client.get(PLAN).json()["team"] is None
    assert snapshot(db_session, account) == before
    events = [
        (e.action, e.resource_id, e.user_id)
        for e in audit_events(db_session, account)
        if e.action == "console_outcome_removed"
    ]
    assert events == [("console_outcome_removed", "team", test_user.id)]


def test_stop_tracking_refuses_stale_missing_and_unpermitted(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    as_member: Any,
) -> None:
    """Acceptance 10 and 11; none of them writes an event."""
    client.put(OUTCOMES, json={"choices": ["team"]})
    stale = stop(client, "team", "0" * 64)
    assert stale.status_code == 409
    assert stale.json()["detail"] == "Your plan changed. Review it again."
    assert stop(client, "review").status_code == 404
    revision = client.get(OUTCOMES).json()["revision"]
    as_member(member(db_session, test_user.account_id))
    refused = stop(client, "team", revision)
    assert refused.status_code == 403
    assert refused.json()["detail"] == "Only an admin can change account setup."
    actions = [e.action for e in audit_events(db_session, test_user.account_id)]
    assert "console_outcome_removed" not in actions


def test_stopping_clears_handed_steps_from_the_inbox(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Acceptance 12."""
    client.put(OUTCOMES, json={"choices": ["team"]})
    priya = member(db_session, test_user.account_id, "Priya Example")
    grant_permission(db_session, priya, "create_flows")
    grant_permission(db_session, priya, "view_flows")
    hand(client, "presets", priya)
    assert inbox_count(db_session, priya) == 1
    assert stop(client, "team").status_code == 200
    assert inbox(db_session, priya) == []
    assert inbox_count(db_session, priya) == 0


def test_choosing_again_brings_back_owners_skips_and_history(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Acceptance 13."""
    client.put(OUTCOMES, json={"choices": ["team"]})
    priya = member(db_session, test_user.account_id, "Priya Example")
    grant_permission(db_session, priya, "manage_agents")
    body = hand(client, "agents", priya)
    skipped = client.patch(
        f"{PLAN}/steps/reports",
        json={
            "action": "skip",
            "revision": step(body, "reports")["revision"],
            "reason": "After the pilot",
        },
    ).json()
    before = {s["key"]: s for s in skipped["team"]["steps"]}
    stored = {
        r.step_key: list(r.history)
        for r in db_session.query(models.ConsolePlanStep).filter_by(
            account_id=test_user.account_id
        )
    }
    assert stop(client, "team").status_code == 200
    client.put(OUTCOMES, json={"choices": ["team"]})
    after = {s["key"]: s for s in client.get(PLAN).json()["team"]["steps"]}
    assert after["agents"]["owner"] == before["agents"]["owner"]
    assert after["reports"]["skipped"]["reason"] == "After the pilot"
    assert after["reports"]["state"] == "skipped"
    db_session.expire_all()
    again = {
        r.step_key: list(r.history)
        for r in db_session.query(models.ConsolePlanStep).filter_by(
            account_id=test_user.account_id
        )
    }
    assert again == stored
    assert len(inbox(db_session, priya)) == 1


def test_people_eligibility_resolves_a_page_in_one_query(
    db_session: Session, test_user: models.User
) -> None:
    """The batch holder lookup matches the per-person check in one query."""
    from preloop.models.crud.permission import holds_permission, permission_holders

    def role(name: str) -> models.Role:
        return (
            db_session.query(models.Role)
            .filter_by(name=name, is_system_role=True, account_id=None)
            .one()
        )

    account = test_user.account_id
    direct = member(db_session, account, "Direct Editor")
    db_session.add(models.UserRole(user_id=direct.id, role_id=role("editor").id))
    via_team = member(db_session, account, "Team Editor")
    team = models.Team(account_id=account, name="Example team")
    db_session.add(team)
    db_session.flush()
    db_session.add(models.TeamMembership(team_id=team.id, user_id=via_team.id))
    db_session.add(models.TeamRole(team_id=team.id, role_id=role("editor").id))
    owner = member(db_session, account, "Owner Person")
    db_session.add(models.UserRole(user_id=owner.id, role_id=role("owner").id))
    viewer = member(db_session, account, "Viewer Person")
    db_session.add(models.UserRole(user_id=viewer.id, role_id=role("viewer").id))
    db_session.flush()
    people = [direct, via_team, owner, viewer]
    expected = {
        p.id for p in people if holds_permission(db_session, p, "manage_agents")
    }
    statements: list[str] = []

    def count(*args: Any) -> None:
        statements.append(str(args[2]))

    engine = db_session.get_bind()
    event.listen(engine, "before_cursor_execute", count)
    try:
        held = permission_holders(
            db_session, account, [p.id for p in people], "manage_agents"
        )
    finally:
        event.remove(engine, "before_cursor_execute", count)
    assert held == expected == {direct.id, via_team.id, owner.id}
    assert len(statements) == 1
