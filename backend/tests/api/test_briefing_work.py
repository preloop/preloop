"""Mixed activity, scoped case evidence and separate delivery attribution."""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from preloop.api.endpoints import console_briefing, console_navigation
from preloop.models import models
from tests.api.test_briefing_traffic import ROOT
from tests.api.test_console_navigation import _seed
from tests.api.test_console_preferences import _member, _save
from tests.models.crud.test_overview_pulse import _audit, _call, _pr, _session


def test_activity(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    test_viewer_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Preview length is folded. Histogram and record counts describe raw facts."""
    _save(client, new_console=True)
    agent = _seed(db_session, test_user, "agent")
    run = _seed(db_session, test_user, "failed")
    flow = _seed(db_session, test_user, "workflow")
    stamp = datetime.now(UTC)
    decision = models.ApprovalRequest(
        account_id=test_user.account_id,
        approval_workflow_id=flow.id,
        status="approved",
        tool_name="example",
        tool_args={"private": "sensitive"},
        resolved_at=stamp.replace(tzinfo=None),
        managed_agent_id=agent.id,
    )
    db_session.add(decision)
    db_session.flush()
    for seconds in (1, 2, 3):
        _audit(
            db_session,
            test_user.account_id,
            "tool_call",
            "executed",
            stamp - timedelta(seconds=seconds),
            {
                "managed_agent_id": str(agent.id),
                "approval_id": str(decision.id),
                "args": "sensitive",
            },
            "create_issue",
        )
    _audit(
        db_session,
        test_user.account_id,
        "tool_call",
        "failed",
        stamp - timedelta(seconds=4),
        {"flow_execution_id": str(run.id)},
        "example",
    )
    _audit(db_session, test_viewer_user.account_id, "tool_call", "failed", stamp)
    db_session.flush()
    path = ROOT + "activity"
    response = client.get(path)
    assert response.status_code == 200 and "sensitive" not in response.text
    data = response.json()
    assert data["headline"] == 4 and data["unit"] == "calls"
    assert data["details"]["counts"]["decided"] == 1
    assert data["details"]["counts"]["work"] == 3
    assert data["details"]["counts"]["errors"] == 1
    first = client.get(path + "?limit=1&kind=tool").json()
    item = first["items"][0]
    assert item["count"] == 3 and item["case_id"] == str(decision.id)
    assert len(item["ids"]) == 3
    assert item["agent_id"] == str(agent.id)
    assert item["agent_name"] == agent.display_name
    cursor = first["next_cursor"]
    following = client.get(path + "?kind=tool&cursor=" + cursor).json()
    assert following["items"][0]["execution_id"] == str(run.id)
    assert client.get(path + "?kind=run&cursor=" + cursor).status_code == 409
    assert client.get(path + "?filter=errors&kind=tool").json()["headline"] == 1
    assert client.get(path + "?filter=work").json()["headline"] == 3
    assert client.get(path + "?agent_id=" + str(agent.id)).json()["headline"] == 3
    assert client.get(path + "?agent_id=" + str(uuid4())).status_code == 403
    monkeypatch.setattr(console_navigation, "members_have_full_access", lambda: False)
    monkeypatch.setattr(
        console_navigation, "get_user_permissions", lambda *_: ["view_agents"]
    )
    monkeypatch.setattr(console_briefing, "own_work_user_id", lambda *_: test_user.id)
    mine = client.get(path).json()
    assert mine["headline"] == 3 and mine["details"]["personal"]
    assert mine["items"][0]["audit_id"] is None
    assert client.get(path + "?kind=tool&cursor=" + cursor).status_code == 409


def test_own_cases(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No calls uses case buckets. Peers' activity is filtered before counting."""
    _save(client, new_console=True)
    peer = _member(db_session, test_user.account_id)
    for user in [peer, test_user]:
        _seed(db_session, user, "run")
        db_session.add(
            models.AuditLog(
                account_id=user.account_id,
                user_id=user.id,
                action="user.login",
                status="success",
                details={"payload": "sensitive"},
            )
        )
    db_session.flush()
    monkeypatch.setattr(console_briefing, "own_work_user_id", lambda *_: test_user.id)
    result = client.get(ROOT + "activity").json()
    assert result["unit"] == "cases" and result["headline"] == 2
    assert {item["kind"] for item in result["items"]} == {"run", "audit"}


def test_distinct_outputs(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Several receipts on one run are one review, two runs are two reviews."""
    _save(client, new_console=True)
    peer = _member(db_session, test_user.account_id)
    session = _session(db_session, test_user.account_id, "sample")
    now = datetime.now(UTC)
    _call(db_session, session, _pr("example/project", 1, "opened"), now)
    _call(db_session, session, _pr("example/project", 1, "merged"), now)
    _call(db_session, session, _pr("example/project", 2, "opened"), now, "failed")
    _call(db_session, session, _pr("example/project", 3, "opened"), now)
    spend = _seed(db_session, test_user, "paid")
    spend.runtime_session_id = session.id
    spend.estimated_cost = 2
    fail = _seed(db_session, test_user, "failed")
    fail.result = {"pr_url": "https://example.com/example/project/pull/9"}
    for index, user in enumerate((test_user, test_user, peer)):
        run = _seed(db_session, user, "run")
        run.result = {"summary": "private"}
        for _ in range(2):
            db_session.add(
                models.ReviewPublicationReceipt(
                    account_id=user.account_id,
                    execution_id=run.id,
                    provider="github",
                    repository="example/project",
                    pull_request="1",
                    review_action="approve",
                )
            )
        usage = _seed(db_session, user, "paid")
        usage.flow_execution_id = run.id
        usage.estimated_cost = 2 if index == 0 else None
    db_session.flush()
    path = ROOT + "delivery"
    response = client.get(path)
    assert "private" not in response.text and "https://" not in response.text
    data = response.json()
    assert data["details"]["counts"] == {"pull_request": 2, "review": 3}
    assert data["headline"] == 5 and data["prior"] is None
    assert data["details"]["per_output_usd"] is None
    assert data["details"]["attributed"] == 3
    first = client.get(path + "?kind=pull_request&limit=1").json()
    assert first["details"]["per_output_usd"] == 1 and first["headline"] == 2
    second = client.get(
        path + "?kind=pull_request&cursor=" + first["next_cursor"]
    ).json()
    assert second["items"][0]["id"] != first["items"][0]["id"]
    monkeypatch.setattr(console_briefing, "own_work_user_id", lambda *_: test_user.id)
    reviews = client.get(path).json()
    assert reviews["headline"] == 2 and reviews["details"]["counts"] == {"review": 2}
    monkeypatch.setattr(console_navigation, "members_have_full_access", lambda: False)
    monkeypatch.setattr(
        console_navigation, "get_user_permissions", lambda *_: ["view_flows"]
    )
    hidden = client.get(path).json()
    assert "attributed" not in hidden["details"]
    assert all("estimated_cost" not in item for item in hidden["items"])


def test_outcome_scope_and_cost(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The selected definition keeps its share of each producer's spend."""
    from tests.models.crud.test_overview_pulse import _definition, _event

    _save(client, new_console=True)
    now = datetime.now(UTC)
    run = _seed(db_session, test_user, "run")
    spend = _seed(db_session, test_user, "paid")
    spend.flow_execution_id = run.id
    spend.estimated_cost = 4
    first = _definition(db_session, test_user.account_id, name="Posts")
    second = _definition(db_session, test_user.account_id, name="Tickets")
    disabled = _definition(db_session, test_user.account_id, is_enabled=False)
    for definition in (first, first, second, disabled):
        _event(db_session, definition, "private-text", now, flow_execution_id=run.id)
    _event(db_session, first, "another", now - timedelta(days=9))
    db_session.flush()
    path = ROOT + "delivery?range=7d&outcome_id=" + str(first.id)
    response = client.get(path)
    assert "private-text" not in response.text
    data = response.json()
    assert data["headline"] == data["prior"] == 1
    assert data["details"]["outcomes"] == {str(first.id): 1, str(second.id): 1}
    assert data["items"][0]["estimated_cost"] == 2
    assert data["items"][0]["flow_id"] == str(run.flow_id)
    activity = client.get(ROOT + "activity?kind=run").json()
    assert activity["items"][0]["estimated_cost"] == 4
    assert client.get(path + "&kind=issue").status_code == 422
    monkeypatch.setattr(console_briefing, "own_work_user_id", lambda *_: test_user.id)
    assert client.get(path).json()["prior"] is None


def test_bounded_activity_and_delivery(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A folded preview continues after the cap. Sampled outputs omit comparisons."""
    from preloop.models.crud import briefing_activity, briefing_delivery

    _save(client, new_console=True)
    monkeypatch.setattr(briefing_activity, "MAX_EVENTS", 2)
    monkeypatch.setattr(briefing_delivery, "LIMIT", 2)
    now = datetime.now(UTC)
    for index in range(3):
        at = now - timedelta(seconds=index)
        _audit(
            db_session, test_user.account_id, "tool_call", "executed", at, {}, "example"
        )
        run = _seed(db_session, test_user, "run")
        run.result = {
            "pr_url": "https://example.com/example/project/pull/" + str(index + 1)
        }
    db_session.flush()
    activity = client.get(ROOT + "activity").json()
    calls = client.get(ROOT + "activity?kind=tool").json()
    assert activity["headline"] == 3
    assert calls["items"][0]["count"] == 2 and calls["coverage"]["fold_capped"]
    page = client.get(ROOT + "activity?kind=tool&cursor=" + calls["next_cursor"]).json()
    assert page["items"][0]["count"] == 1 and page["next_cursor"] is None
    outputs = client.get(ROOT + "delivery").json()
    assert outputs["coverage"]["floor"] and outputs["headline"] == 2
    assert outputs["prior"] is None and outputs["details"]["per_output_usd"] is None
