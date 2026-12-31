"""Mixed activity, scoped case evidence and separate delivery attribution."""

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import false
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
    _audit(
        db_session,
        test_user.account_id,
        "approval_approved",
        "approved",
        stamp - timedelta(seconds=5),
        {"approval_id": str(decision.id), "tool_name": "sensitive"},
    )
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
    assert (
        next(item for item in data["items"] if item["kind"] == "audit")["object_name"]
        == "example"
    )
    lean = client.get(
        path + "?limit=1", headers={"X-Preloop-Lean-Activity": "1"}
    ).json()
    assert lean["details"]["totals_deferred"] is True
    assert lean["details"]["counts"] == {
        "work": 3,
        "calls": 4,
        "errors": 1,
        "failed_runs": 1,
    }
    assert set(lean["details"]["histogram"]) == {
        "work",
        "calls",
        "errors",
        "failed_runs",
        "sessions",
    }
    bars = lean["details"]["histogram"]
    assert 0 in bars["sessions"] and None in bars["sessions"]
    assert all(
        sessions == 0
        for calls, sessions in zip(bars["calls"], bars["sessions"], strict=True)
        if calls
    )
    assert lean["items"] == data["items"][:1]
    # The presentation option does not change membership or invalidate cursors.
    assert client.get(path, params={"cursor": lean["next_cursor"]}).status_code == 200
    filtered = client.get(
        path + "?kind=tool", headers={"X-Preloop-Lean-Activity": "1"}
    ).json()
    assert filtered["details"]["counts"]["total"] == 4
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


def test_digest_puts_exceptions_first_and_folds_routine(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Refusals and failures lead. Allowed calls fold into one line per agent."""
    _save(client, new_console=True)
    agent = _seed(db_session, test_user, "agent")
    stamp = datetime.now(UTC)
    who = {"managed_agent_id": str(agent.id)}

    def log(action: str, status: str, seconds: int, tool: str) -> None:
        _audit(
            db_session,
            test_user.account_id,
            action,
            status,
            stamp - timedelta(seconds=seconds),
            who,
            tool,
        )

    # Twelve routine calls are newer than the one that was refused.
    for seconds in range(1, 13):
        log("tool_call", "executed", seconds, "Bash" if seconds % 2 else "Read")
    log("tool_call", "denied", 20, "drop_table")
    log("policy_deny", "success", 20, "drop_table")
    log("tool_call", "failed", 21, "Bash")
    log("tool_call", "failed", 22, "Bash")
    db_session.flush()
    path = ROOT + "activity"
    lean = {"X-Preloop-Lean-Activity": "1"}
    digest = client.get(path, headers=lean).json()["details"]["digest"]
    assert [
        (row["subject"], row["status"], row["count"], len(row["ids"]))
        for row in digest["exceptions"]
        if row["subject"] == "Bash"
    ] == [("Bash", "failed", 2, 2)]
    # The refused call and the rule that refused it are one event.
    assert sum(row["status"] == "denied" for row in digest["exceptions"]) == 1
    assert len(digest["exceptions"]) == 2 and digest["more"] == 0
    line = next(row for row in digest["routine"] if row["agent_id"] == str(agent.id))
    assert line["agent_name"] == agent.display_name
    assert (line["calls"], line["allowed"]) == (12, 0)
    # A filter or a later page is the list itself, never a digest.
    assert "digest" not in client.get(path + "?kind=tool").json()["details"]
    assert "digest" not in client.get(path + "?filter=errors").json()["details"]


def test_digest_counts_one_refusal_once(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Two calls a person denied and three a rule refused count two and three."""
    _save(client, new_console=True)
    agent = _seed(db_session, test_user, "agent")
    workflow = _seed(db_session, test_user, "workflow")
    stamp = datetime.now(UTC)
    who = {
        "runtime_principal_type": "managed_agent",
        "runtime_principal_id": str(agent.id),
    }

    def log(action: str, status: str, seconds: int, **details: Any) -> None:
        _audit(
            db_session,
            test_user.account_id,
            action,
            status,
            stamp - timedelta(seconds=seconds),
            details,
            "create_refund",
        )

    # An approved call whose notification could not be sent was not refused.
    for number, state in enumerate(("declined", "declined", "approved")):
        request = models.ApprovalRequest(
            account_id=test_user.account_id,
            approval_workflow_id=workflow.id,
            managed_agent_id=agent.id,
            status=state,
            tool_name="create_refund",
            tool_args={"amount": 140 + number},
            correlation_id=f"held-{number}",
            requested_at=(stamp - timedelta(seconds=60)).replace(tzinfo=None),
            resolved_at=(stamp - timedelta(seconds=31)).replace(tzinfo=None),
        )
        db_session.add(request)
        db_session.flush()
        link = {"approval_id": str(request.id), "correlation_id": f"held-{number}"}
        log("approval_created", "created", 60, **link)
        log("approval_notification_sent", "failed", 59, **link)
        if state == "declined":
            log("approval_denied", "denied", 31, **link)
        log(
            "tool_call",
            "executed" if state == "approved" else "declined",
            30,
            correlation_id=f"held-{number}",
            **who,
        )
    for number in range(3):
        log("policy_deny", "deny", 10 + number, correlation_id=f"rule-{number}", **who)
        log(
            "tool_call", "declined", 10 + number, correlation_id=f"rule-{number}", **who
        )
    db_session.flush()
    digest = client.get(ROOT + "activity").json()["details"]["digest"]
    assert [
        (row["status"], row["count"])
        for row in digest["exceptions"]
        if row["object_name"] == "create_refund" or row["subject"] == "create_refund"
    ] == [("declined", 3), ("declined", 2)]
    # Only calls are named: opening a refusal never leads to a notification.
    assert [len(row["ids"]) for row in digest["exceptions"]] == [3, 2]


def test_digest_says_what_became_of_each_held_call(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """One approved, one denied and one waiting call are not three blocked calls."""
    _save(client, new_console=True)
    workflow = _seed(db_session, test_user, "workflow")
    stamp = datetime.now(UTC)
    requests = {}
    for state in ("approved", "declined", "pending"):
        request = models.ApprovalRequest(
            account_id=test_user.account_id,
            approval_workflow_id=workflow.id,
            status=state,
            tool_name="send_report",
            tool_args={},
            correlation_id=f"call-{state}",
        )
        db_session.add(request)
        db_session.flush()
        requests[state] = str(request.id)
        # The caller stopped waiting, twice, before anybody decided.
        for seconds in (5, 6):
            _audit(
                db_session,
                test_user.account_id,
                "tool_call",
                "declined",
                stamp - timedelta(seconds=seconds),
                {"correlation_id": f"call-{state}"},
                "send_report",
            )
    db_session.flush()
    data = client.get(ROOT + "activity").json()
    found = {
        row["approval_id"]: (row["status"], row["count"])
        for row in data["details"]["digest"]["exceptions"]
    }
    assert found == {
        requests["declined"]: ("declined", 1),
        requests["pending"]: ("pending", 1),
    }
    assert {
        (row["approval_id"], row["status"])
        for row in data["items"]
        if row["kind"] == "tool"
    } == {(uid, state) for state, uid in requests.items()}

    # Only the denied call is an error: in the first paint, in the full count,
    # and in the list the number opens. Its caller tried twice.
    def errors(read: dict[str, Any]) -> tuple[int, int]:
        details = read["details"]
        return (
            details["counts"]["errors"],
            sum(n or 0 for n in details["histogram"]["errors"]),
        )

    lean = client.get(ROOT + "activity", headers={"X-Preloop-Lean-Activity": "1"})
    assert lean.json()["details"]["totals_deferred"]
    listed = client.get(ROOT + "activity?filter=errors").json()
    assert errors(data) == errors(lean.json()) == errors(listed) == (2, 2)
    assert [
        (row["approval_id"], row["status"], row["count"])
        for row in listed["items"]
        if row["kind"] == "tool"
    ] == [(requests["declined"], "declined", 2)]


def test_digest_never_names_a_hidden_agent(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Folded activity follows the same visibility as the list."""
    from preloop.models.crud import console_briefing as reads

    _save(client, new_console=True)
    agent = _seed(db_session, test_user, "agent")
    agent.display_name = "Secret agent"
    for status in ("executed", "failed"):
        _audit(
            db_session,
            test_user.account_id,
            "tool_call",
            status,
            datetime.now(UTC) - timedelta(seconds=5),
            {"managed_agent_id": str(agent.id)},
            "Bash",
        )
    db_session.flush()
    assert "Secret agent" in client.get(ROOT + "activity").text
    monkeypatch.setattr(reads.Read, "agents", lambda self: false())
    response = client.get(ROOT + "activity")
    digest = response.json()["details"]["digest"]
    assert digest["exceptions"] and digest["routine"]
    assert "Secret agent" not in response.text


def test_ambiguous_activity_links(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
) -> None:
    """Only explicit or uniquely correlated visible approvals identify a tool."""
    _save(client, new_console=True)
    workflow = _seed(db_session, test_user, "workflow")
    stamp = datetime.now(UTC)
    for name in ("submit", "read", "review"):
        decision = models.ApprovalRequest(
            account_id=test_user.account_id,
            approval_workflow_id=workflow.id,
            status="approved",
            tool_name=name,
            tool_args={},
            correlation_id="shared" if name != "review" else "unique",
        )
        db_session.add(decision)
        db_session.flush()
        if name == "submit":
            explicit = str(decision.id)
    for index, details in enumerate(
        (
            {"correlation_id": "shared"},
            {"correlation_id": "shared", "approval_id": explicit},
            {"correlation_id": "unique"},
            {"correlation_id": "unique", "approval_id": str(uuid4())},
        )
    ):
        _audit(
            db_session,
            test_user.account_id,
            "approval_approved",
            "approved",
            stamp - timedelta(seconds=index),
            details,
        )
    db_session.flush()
    items = client.get(ROOT + "activity?kind=audit").json()["items"]
    assert [row["object_name"] for row in items] == [None, "submit", "review", None]
    assert items[0]["approval_id"] is None
    assert items[1]["approval_id"] == explicit


def test_activity_labels() -> None:
    """Keep opaque identifiers, URLs, credentials and addresses off Home."""
    for label in (
        str(uuid4()),
        "https://example.com",
        "member@example.com",
        "sk-" + "x" * 36,
    ):
        row = {"kind": "audit", "object_name": label}
        console_briefing._labels(row)
        assert label not in str(row)


def test_activity_audit_facts(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    test_viewer_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Return bounded event labels only for the current authorized audience."""
    _save(client, new_console=True)
    peer = _member(db_session, test_user.account_id)
    monkeypatch.setattr(
        console_navigation.get_plugin_manager(),
        "get_enabled_features",
        lambda: {"features": {"user_management": True}},
    )
    peer.full_name = "Review operator"
    agent = _seed(db_session, test_user, "agent")
    now = datetime.now(UTC).replace(tzinfo=None)
    rows = [
        ("policy_deny", "deny", "policy", "publish_change", peer),
        ("runtime_session_created", "created", "runtime_session", "private", test_user),
        ("model_gateway_request", "failed", "model_gateway", "small-model", peer),
        ("configuration_change", "success", "configuration", "tool_rule", test_user),
        ("private.action", "success", "private", "private", test_user),
        ("policy_allow", "allow", "policy", "https://example.com/private", peer),
        ("session_content_search", "success", "session_search", "private", test_user),
        ("tool_call", "executed", "tool", "list_changes", peer),
        ("user.login", "success", "user", "private", test_viewer_user),
    ]
    for index, (action, status, kind, target, actor) in enumerate(rows):
        db_session.add(
            models.AuditLog(
                account_id=test_user.account_id,
                user_id=actor.id,
                action=action,
                status=status,
                resource_type=kind,
                resource_id=target,
                timestamp=now - timedelta(seconds=index),
                details={
                    "args": "private",
                    "username": "private",
                    "query_text": "private",
                    "runtime_principal_name": "Notebook, signed in as old"
                    if index == 7
                    else "private",
                    "runtime_principal_type": "mcp_oauth" if index == 7 else "user",
                    "tool_name": "private",
                    "new_value": {"name": "private"},
                    **({"managed_agent_id": str(agent.id)} if index == 0 else {}),
                },
            )
        )
    for index, (action, resource) in enumerate(
        (
            ("query", "runtime_session_artifact"),
            ("query", "session_search"),
            ("read", "runtime_session_artifact"),
        ),
        start=10,
    ):
        db_session.add(
            models.AuditLog(
                account_id=test_user.account_id,
                action=action,
                resource_type=resource,
                resource_id="private",
                status="denied",
                details={"actor_managed_agent_id": str(agent.id), "query": "private"},
                timestamp=now - timedelta(seconds=index),
            )
        )
    db_session.flush()
    path = ROOT + "activity?limit=12"
    response = client.get(path)
    assert response.status_code == 200 and "private" not in response.text
    items = response.json()["items"]
    assert items[0]["object_name"] == "publish_change"
    assert items[0]["agent_name"] == agent.display_name
    assert items[1]["subject"] == "runtime_session_created"
    assert items[1]["actor_name"] == "You"
    assert items[2]["actor_name"] == "Review operator"
    assert items[2]["object_name"] == "small-model"
    assert items[3]["object_name"] == "tool_rule"
    assert items[4].get("object_name") is None
    assert items[5].get("object_name") is None
    assert items[6]["subject"] == "session_content_search"
    assert items[7]["actor_name"] == "Notebook, signed in as Review operator"
    assert items[8].get("actor_name") is None
    assert [row["subject"] for row in items[9:]] == [
        "artifact_search",
        "session_content_search",
        "artifact_read",
    ]
    assert items[10]["agent_name"] == agent.display_name

    filtered = client.get(path + "&agent_id=" + str(agent.id)).json()
    assert filtered["details"]["counts"]["total"] == 4

    monkeypatch.setattr(console_navigation, "members_have_full_access", lambda: False)
    monkeypatch.setattr(
        console_navigation, "get_user_permissions", lambda *_: ["view_audit_logs"]
    )
    limited = client.get(path)
    assert limited.status_code == 200
    assert "Review operator" not in limited.text and "small-model" not in limited.text
    assert "Notebook" not in limited.text
    assert limited.json()["items"][0]["agent_name"] is None
    monkeypatch.setattr(console_navigation, "get_user_permissions", lambda *_: [])
    mine = client.get(path)
    assert mine.json()["details"]["personal"]
    assert "publish_change" not in mine.text and "Review operator" not in mine.text
    assert all(item["audit_id"] is None for item in mine.json()["items"])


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
    # A call that failed before it used a token does not hide the known cost.
    empty = _seed(db_session, test_user, "paid")
    empty.runtime_session_id = session.id
    empty.estimated_cost, empty.total_tokens, empty.status_code = None, 0, 500
    db_session.flush()
    assert client.get(path).json()["details"]["attributed"] == 3
    empty.total_tokens = 10
    db_session.flush()
    assert client.get(path).json()["details"]["attributed"] == 1
    db_session.delete(empty)
    db_session.flush()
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


def test_activity_held_call_resolution(
    db_session: Session, test_user: models.User, test_viewer_user: models.User
) -> None:
    """Merge each call's matches once, preserving time and tenant boundaries."""
    from preloop.models.crud.briefing_activity import activity
    from preloop.models.crud.console_briefing import Read
    from preloop.models.crud.console_inbox import InboxAccess

    now = datetime.now(UTC)
    account = test_user.account_id
    for seconds, action, status, cid, aid in (
        (90000, "approval_created", "success", "old", "bridge"),
        (89000, "approval_created", "success", "old", "bridge"),
        # A non-creation carrying both keys cannot bridge a held call.
        (88500, "approval_notification_sent", "success", "future", "bridge"),
        (88000, "approval_created", "success", "future", ""),
        (0, "approval_created", "success", "future", "bridge"),
        (50, "approval_expired", "success", "future", "direct"),
        (40, "tool_call", "pending_approval", "old", ""),
        (39, "tool_call", "pending_approval", "same", "direct"),
        (38, "tool_call", "pending_approval", "future", ""),
        (37, "tool_call", "pending_approval", "", ""),
        (30, "approval_denied", "success", "same", "direct"),
        (20, "approval_tool_executed", "executed", "", "direct"),
        (10, "approval_denied", "success", "", "bridge"),
        (5, "approval_expired", "success", "", ""),
        (0, "approval_expired", "success", "future", ""),
    ):
        _audit(
            db_session,
            account,
            action,
            status,
            now - timedelta(seconds=seconds),
            {"correlation_id": cid, "approval_id": aid},
            cid or "empty",
        )
    _audit(
        db_session,
        test_viewer_user.account_id,
        "approval_created",
        "success",
        now - timedelta(seconds=45),
        {"correlation_id": "future", "approval_id": "bridge"},
    )
    _audit(
        db_session,
        test_viewer_user.account_id,
        "approval_denied",
        "success",
        now - timedelta(seconds=1),
        {"correlation_id": "future"},
    )
    db_session.flush()
    read = Read(
        db_session, test_user, "scope", None, {"audit"}, InboxAccess(), "24h", now
    )
    result = activity(read, "tool", None, "all")
    assert "sessions" not in result.details["histogram"]
    assert result.headline == 4
    assert result.details["counts"]["errors"] == 1
    assert {row["subject"]: row["status"] for row in result.items} == {
        "old": "declined",
        "same": "executed",
        "future": "pending_approval",
        "empty": "pending_approval",
    }


def test_activity_session_ancestry(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    test_viewer_user: models.User,
) -> None:
    """Old vetoes and foreign ancestors stay out of both histogram and preview."""
    _save(client, new_console=True)
    now = datetime.now(UTC)
    at = now.replace(tzinfo=None) - timedelta(days=1)
    account = test_user.account_id
    visible = _session(db_session, account, "ordinary")
    parent = _session(db_session, account, "outside window")
    child = _session(db_session, account, "old veto")
    foreign = _session(db_session, test_viewer_user.account_id, "foreign")
    orphan = _session(db_session, account, "foreign root")
    visible.started_at = child.started_at = foreign.started_at = orphan.started_at = at
    parent.started_at = at - timedelta(days=60)
    child.parent_session_id = parent.id
    orphan.root_session_id = foreign.id
    receipt = _seed(db_session, test_user, "paid")
    receipt.runtime_session_id = parent.id
    receipt.timestamp = now - timedelta(days=60)
    receipt.runtime_principal_type = "flow_execution"
    receipt.runtime_principal_id = "malformed"
    db_session.flush()

    fallback = client.get(
        ROOT + "activity?range=30d", headers={"X-Preloop-Lean-Activity": "1"}
    ).json()
    assert fallback["unit"] == "cases"
    assert fallback["details"]["counts"]["sessions"] == 1
    assert "totals_deferred" not in fallback["details"]
    response = client.get(ROOT + "activity?range=30d&kind=session")
    assert response.status_code == 200
    data = response.json()
    assert data["details"]["counts"]["sessions"] == 1
    assert sum(value or 0 for value in data["details"]["histogram"]["total"]) == 1
    assert [item["id"] for item in data["items"]] == [str(visible.id)]
    _audit(db_session, account, "tool_call", "executed", now, {}, "example")
    db_session.flush()
    lean = client.get(
        ROOT + "activity?range=30d", headers={"X-Preloop-Lean-Activity": "1"}
    ).json()
    assert lean["details"]["totals_deferred"]
    assert sum(n or 0 for n in lean["details"]["histogram"]["sessions"]) == 1


def test_activity_preview_keeps_ties_and_full_counts(
    db_session: Session, test_user: models.User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The preview cutoff never truncates the histogram or filtered history."""
    from preloop.models.crud import briefing_activity
    from preloop.models.crud.console_briefing import Read
    from preloop.models.crud.console_inbox import InboxAccess

    monkeypatch.setattr(briefing_activity, "MAX_EVENTS", 2)
    now = datetime.now(UTC)
    for seconds in (1, 2, 2, 2, 50):
        _audit(
            db_session,
            test_user.account_id,
            "tool_call",
            "failed" if seconds == 50 else "executed",
            now - timedelta(seconds=seconds),
            {},
            "same",
        )
    db_session.flush()
    read = Read(
        db_session, test_user, "scope", None, {"audit"}, InboxAccess(), "24h", now
    )
    first = briefing_activity.activity(read, None, None, "all")
    unbounded = briefing_activity.activity(read, "tool", None, "all")
    assert first.items == unbounded.items
    assert first.details["counts"]["calls"] == 5
    assert first.details["counts"]["errors"] == 1
    assert first.coverage["fold_capped"]
    assert first.next_cursor is not None
    errors = briefing_activity.activity(read, None, None, "errors")
    assert [row["status"] for row in errors.items] == ["failed"]


def test_error_activity_keeps_effective_failures_across_pages(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    test_viewer_user: models.User,
) -> None:
    """Early source filters retain denials, resolved calls and decision times."""
    _save(client, new_console=True)
    workflow = _seed(db_session, test_user, "workflow")
    stamp = datetime.now(UTC) - timedelta(minutes=1)
    for offset, (action, status, key) in enumerate(
        (
            ("tool_call", "pending_approval", "refused"),
            ("tool_call", "pending_approval", "allowed"),
            ("approval_denied", "success", "refused"),
            ("approval_tool_executed", "executed", "allowed"),
            ("policy_deny", "success", ""),
            ("tool_call", "FAILED", ""),
            ("tool_call", "executed", ""),
        )
    ):
        _audit(
            db_session,
            test_user.account_id,
            action,
            status,
            stamp + timedelta(seconds=offset),
            {"correlation_id": key},
            "example",
        )
    _audit(db_session, test_viewer_user.account_id, "tool_call", "failed", stamp)
    for status in ("expired", "declined", "approved"):
        db_session.add(
            models.ApprovalRequest(
                account_id=test_user.account_id,
                approval_workflow_id=workflow.id,
                tool_name="example",
                status=status,
                requested_at=(stamp - timedelta(days=31)).replace(tzinfo=None),
                resolved_at=stamp.replace(tzinfo=None),
            )
        )
    db_session.flush()
    path = ROOT + "activity"
    params = {"range": "30d", "filter": "errors"}
    whole = client.get(path, params=params).json()
    assert whole["details"]["counts"] == {
        "total": 6,
        "calls": 2,
        "errors": 2,
        "work": 0,
        "sessions": 0,
        "decided": 2,
        "audit": 4,
        "failed_runs": 0,
    }
    assert sorted(row["status"] for row in whole["items"]) == [
        "FAILED",
        "declined",
        "declined",
        "denied",
        "denied",
        "expired",
    ]
    first = client.get(path, params={**params, "limit": 3}).json()
    second = client.get(path, params={**params, "cursor": first["next_cursor"]}).json()
    assert first["details"] == second["details"]
    assert first["items"] + second["items"] == whole["items"]
    assert client.get(path, params={"cursor": first["next_cursor"]}).status_code == 409


def test_a_page_not_permitted_is_not_a_failure(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """A refused page read stays listed but is no failed or refused call."""
    _save(client, new_console=True)
    stamp = datetime.now(UTC) - timedelta(minutes=1)
    for seconds in range(3):
        _audit(
            db_session,
            test_user.account_id,
            "permission_check",
            "denied",
            stamp - timedelta(seconds=seconds),
        )
    db_session.flush()
    path = ROOT + "activity"
    data = client.get(path).json()
    assert data["details"]["counts"]["errors"] == 0
    assert data["details"]["digest"]["exceptions"] == []
    assert data["details"]["digest"]["events"] == 3
    assert {(row["subject"], row["status"]) for row in data["items"]} == {
        ("permission_check", "not_permitted")
    }
    errors = client.get(path, params={"filter": "errors"}).json()
    assert errors["items"] == [] and errors["details"]["counts"]["total"] == 0


def test_failed_runs_count_as_errors(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    test_viewer_user: models.User,
) -> None:
    """The totals and the Errors list agree when only runs failed."""
    _save(client, new_console=True)
    for _ in range(2):
        _seed(db_session, test_user, "failed")
    _seed(db_session, test_viewer_user, "failed")
    now = datetime.now(UTC)
    _audit(db_session, test_user.account_id, "tool_call", "executed", now, {}, "a")
    db_session.flush()
    path = ROOT + "activity"
    first = client.get(path, params={"range": "24h"}).json()["details"]
    assert first["counts"]["failed_runs"] == 2
    assert sum(n or 0 for n in first["histogram"]["failed_runs"]) == 2
    for params in ({"kind": "run"}, {"filter": "errors"}):
        read = client.get(path, params={"range": "24h", **params}).json()
        assert read["details"]["counts"]["failed_runs"] == 2
        assert sum(n or 0 for n in read["details"]["histogram"]["failed_runs"]) == 2
        assert [row["kind"] for row in read["items"]].count("run") == 2


def test_account_tool_buckets(
    db_session: Session, test_user: models.User, test_viewer_user: models.User
) -> None:
    """Count each event once, classifying held outcomes at the call's time."""
    from preloop.models.crud.briefing_activity import activity
    from preloop.models.crud.briefing_traffic import gateway
    from preloop.models.crud.console_briefing import Read
    from preloop.models.crud.console_inbox import InboxAccess

    now = datetime(2026, 12, 1, tzinfo=UTC)
    for hours, action, status, key in (
        (96, "tool_call", "pending_approval", "ok"),
        (96, "tool_call", "pending_approval", "deny"),
        (96, "tool_call", "pending_approval", "open"),
        (72, "approval_tool_executed", "success", "ok"),
        (72, "approval_denied", "success", "deny"),
        (24, "tool_call", "FAILED", ""),
        (24, "tool_call", "succeeded", ""),
        (0, "tool_call", "failed", ""),
    ):
        _audit(
            db_session,
            test_user.account_id,
            action,
            status,
            now - timedelta(hours=hours),
            {"correlation_id": key},
            "create_issue",
        )
    _audit(
        db_session,
        test_viewer_user.account_id,
        "tool_call",
        "failed",
        now - timedelta(hours=12),
    )
    db_session.flush()
    read = Read(
        db_session,
        test_user,
        "scope",
        None,
        {"audit"},
        InboxAccess(),
        "30d",
        now,
        limit=1,
    )
    result = activity(read, None, None, "all")
    assert result.details["counts"]["audit"] == 7
    histogram = result.details["histogram"]
    assert histogram["calls"][-4:] == [3, 0, None, 2]
    assert histogram["errors"][-4:] == [1, 0, None, 1]
    assert histogram["work"][-4:] == [1, 0, None, 1]
    assert histogram["total"][-4:] == [3, 2, None, 2]
    assert result.next_cursor
    page = Read(
        db_session,
        test_user,
        "scope",
        None,
        {"audit"},
        InboxAccess(),
        "30d",
        now,
        limit=1,
        cursor=result.next_cursor,
    )
    following = activity(page, None, None, "all")
    # The digest introduces the newest events, so only the first page has it.
    assert result.details.pop("digest")["exceptions"]
    assert following.details == result.details
    assert following.items[0]["id"] != result.items[0]["id"]
    plane = gateway(read).details["planes"]["tool"]
    assert plane["requests_series"][-4:] == [3, None, None, 2]
    assert plane["requests"] == 5
    # Gateway counts the declined call but does not classify uppercase FAILED.
    assert plane["failed"] == 1


def test_delivery_unit_costs(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Both delivery measures gate the average and hide incomplete session spend."""
    from unittest.mock import patch

    _save(client, new_console=True)
    data = dict(
        per_pull_request=dict(mean=1.84, counted=8, of=10),
        per_review=dict(mean=0.06),
        sessions="counted",
    )
    with patch("preloop.services.pull_request_cost.summary", return_value=data) as cost:
        for measure in ("recorded", "definition"):
            path = ROOT + "delivery?measure=" + measure
            data["sessions"] = "counted"
            details = client.get(path).json()["details"]
            assert (
                details["per_pull_request_usd"] == 1.84
                and details["counted"] == 8
                and details["merged"] == 10
            )
            data["sessions"] = "left_out"
            details = client.get(path).json()["details"]
            assert details["per_pull_request_usd"] is details["counted"] is None
            assert details["per_review_usd"] == 0.06
        cost.reset_mock()
        monkeypatch.setattr(
            console_navigation, "members_have_full_access", lambda: False
        )
        monkeypatch.setattr(
            console_navigation, "get_user_permissions", lambda *_: ["view_flows"]
        )
        assert "per_review_usd" not in client.get(ROOT + "delivery").text
        cost.assert_not_called()


def test_refused_call_names_its_tool_set(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """A call outside the tool set says which set refused it, and to whom."""
    _save(client, new_console=True)
    now = datetime.now(UTC)
    refusal = {"reason_code": "tool_set_denied", "tool_set": "Lookup only"}
    _audit(
        db_session,
        test_user.account_id,
        "tool_call",
        "declined",
        now - timedelta(seconds=1),
        refusal,
        "db_delete_table",
    )
    # A set recorded on any other outcome is not a reason for it.
    _audit(
        db_session,
        test_user.account_id,
        "tool_call",
        "failed",
        now - timedelta(seconds=2),
        {"tool_set": "Lookup only"},
        "db_read_table",
    )
    db_session.flush()
    items = client.get(ROOT + "activity?kind=tool").json()["items"]
    named = {item["subject"]: item.get("tool_set") for item in items}
    assert named == {"db_delete_table": "Lookup only", "db_read_table": None}
