"""The number on a Home or Inbox item is the number of rows its link opens."""

from datetime import timedelta
from uuid import uuid4

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import console_inbox as crud
from tests.api.test_agent_directory import inventory
from tests.api.test_console_advisories import fail, flow
from tests.api.test_console_preferences import _save

ACCESS = crud.InboxAccess(view_flows=True)


def test_failed_runs_link_opens_the_counted_runs(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Another cause, another flow and older runs stay out of the list."""
    target = flow(db_session, test_user)
    counted = {
        str(fail(db_session, target, "tool_error", ago=timedelta(days=day)).id)
        for day in (1, 3, 6)
    }
    fail(db_session, target, "tool_error", ago=timedelta(days=8))
    fail(db_session, target, "runner_error")
    fail(db_session, flow(db_session, test_user), "tool_error")
    rows, _ = crud.read_page(db_session, test_user, ACCESS, kind="failures")
    [row] = [
        r["evidence"]
        for r in rows
        if r["evidence"]["flow_id"] == str(target.id)
        and r["evidence"]["cause"] == "tool_error"
    ]
    since = crud.datetime.now(crud.UTC) - crud.FAILURE_WINDOW
    page = client.get(
        f"/api/v1/runs/groups/cause/{row['cause']}/runs",
        params={
            "status": "failed",
            "flow_id": row["flow_id"],
            "cause": row["cause"],
            "started_after": since.isoformat(),
        },
    )
    assert page.status_code == 200, page.text
    assert {item["id"] for item in page.json()["items"]} == counted
    assert row["count"] == len(counted)
    assert row["builtin"] is False


def test_built_in_agent_failures_say_so(
    db_session: Session, test_user: models.User
) -> None:
    """Runs hides the built-in agents, so their item links to the run itself."""
    target = flow(db_session, test_user, "Built-in helper")
    target.builtin_agent = True
    run = fail(db_session, target, "tool_error")
    rows, _ = crud.read_page(db_session, test_user, ACCESS, kind="failures")
    [row] = [r["evidence"] for r in rows if r["evidence"]["flow_id"] == str(target.id)]
    assert (row["builtin"], row["execution_id"]) == (True, str(run.id))


def test_onboard_opens_the_counted_agents(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """An agent that enrolled once, or was ignored, does not wait for anybody."""
    inventory(db_session, test_user, 4)
    waiting = (
        db_session.query(models.DiscoveredAgentCandidate)
        .filter_by(account_id=test_user.account_id, managed_agent_id=None)
        .count()
    )
    now = crud.datetime.now(crud.UTC).replace(tzinfo=None)
    for index, status in enumerate(("onboarded", "ignored")):
        db_session.add(
            models.DiscoveredAgentCandidate(
                account_id=test_user.account_id,
                workstation_fingerprint=uuid4().hex * 2,
                agent_kind="custom",
                config_path_hash=str(index) * 64,
                display_name=f"Build helper {index}",
                status=status,
                first_seen_at=now,
                last_seen_at=now,
            )
        )
    db_session.flush()
    _save(client, new_console=True)
    checks = client.get("/api/v1/console/briefing/compliance?range=7d").json()
    [check] = [row for row in checks["items"] if row["id"] == "not-onboarded"]
    listed = client.get("/api/v1/agents/directory?count=true&state=discovered").json()
    assert check["value"] == listed["matched"] == waiting
