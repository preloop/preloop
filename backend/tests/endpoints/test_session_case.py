"""Session case blocks and control history in the Live turn window.

All fixtures are synthetic. Each test names the acceptance line it covers.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import null
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import crud_runtime_session
from preloop.models.models.api_usage import ApiUsage
from preloop.models.models.audit_log import AuditLog
from tests.endpoints.test_agent_sessions import _session
from tests.endpoints.test_work_cases import _request
from tests.services import test_flow_conversations

thread = test_flow_conversations.thread

CASES = "preloop.api.endpoints.work_cases"
CASE = "/api/v1/cases/session/"


@pytest.fixture(autouse=True)
def _no_telemetry(monkeypatch: pytest.MonkeyPatch) -> None:
    """Test traffic never reaches adoption telemetry."""
    monkeypatch.setenv("PRELOOP_DISABLE_TELEMETRY", "true")


def _usage(db: Session, user: models.User, cost: float | None, **ids: Any) -> None:
    db.add(
        ApiUsage(
            user_id=user.id,
            account_id=user.account_id,
            endpoint="/example",
            method="POST",
            status_code=200,
            duration=0.1,
            total_tokens=10,
            estimated_cost=cost,
            **ids,
        )
    )


def test_session_case_names_asked_by_rules_result_cost_and_record(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """In this case: Asked by, Rules evaluated, Result, Cost and Record."""
    runtime = _session(db_session, test_user)
    runtime.summary = "Checked refund retries."
    held = _request(db_session, test_user.account_id)
    held.runtime_session_id = runtime.id
    done = _request(db_session, test_user.account_id, status="approved")
    done.runtime_session_id = runtime.id
    _usage(db_session, test_user, 0.25, runtime_session_id=runtime.id)
    _usage(db_session, test_user, None, runtime_session_id=runtime.id)
    db_session.add(
        AuditLog(
            account_id=test_user.account_id,
            user_id=test_user.id,
            action="runtime_session_ended",
            status="success",
            details={"runtime_session_id": str(runtime.id)},
            timestamp=datetime.now(UTC).replace(tzinfo=None),
        )
    )
    db_session.commit()

    response = client.get(CASE + str(runtime.id))
    assert response.status_code == 200, response.text
    case = response.json()
    assert case["asked_by"]["connection"] == "Codex"
    assert not case["asked_by"]["missing"]
    rules = case["rules"]
    assert rules["total"] == 2 and rules["pending"] == 1 and rules["approved"] == 1
    assert rules["rows"][0]["href"].startswith("/console/approvals/")
    assert rules["rows"][0]["rule_name"] == "Refunds over 100"
    # Held arguments never reach the case.
    assert "cus_example" not in response.text
    assert case["result"]["summary"] == "Checked refund retries."
    cost = case["cost"]
    assert cost["visible"] and cost["requests"] == 2
    assert cost["unpriced_requests"] == 1 and cost["estimated_cost"] == 0.25
    assert cost["currency"] == "USD"
    record = case["record"]
    assert record["can_open"] and not record["missing"]
    assert record["events"][0]["action"] == "runtime_session_ended"


def test_session_case_says_when_an_approved_call_has_not_run(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """The held calls carry what became of them, as the Inbox shows it."""
    runtime = _session(db_session, test_user)
    expected = {}
    for context, state in (
        ({"caller_stopped_at": "2026-12-16T09:00:00Z"}, (True, False)),
        ({"mcp_execution": "poll"}, (False, True)),
    ):
        row = _request(
            db_session, test_user.account_id, status="approved", rule_context=context
        )
        row.runtime_session_id = runtime.id
        row.tool_result = null()
        expected[str(row.id)] = state
    db_session.commit()

    rows = client.get(CASE + str(runtime.id)).json()["rules"]["rows"]
    assert {
        row["id"]: (row["did_not_run"], row["awaiting_poll"]) for row in rows
    } == expected


def test_a_run_session_links_back_to_the_run_that_started_it(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    thread: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The run is named only to a caller who may read runs, and only its own."""
    run = models.FlowExecution(
        flow_id=thread.flow_id,
        status="SUCCEEDED",
        start_time=datetime.now(UTC),
    )
    db_session.add(run)
    db_session.flush()
    runtime = _session(db_session, test_user)
    runtime.session_source_type = "flow_execution"
    runtime.session_source_id = str(run.id)
    db_session.commit()

    result = client.get(CASE + str(runtime.id)).json()["result"]
    assert result["run_href"] == f"/console/runs/{run.id}"
    assert result["run_status"] == "SUCCEEDED"

    with monkeypatch.context() as patch:
        patch.setattr(
            f"{CASES}._may", lambda db, user, permission: permission != "view_flows"
        )
        result = client.get(CASE + str(runtime.id)).json()["result"]
        assert result["run_href"] is None and result["run_status"] is None

    runtime.session_source_id = str(uuid.uuid4())
    db_session.commit()
    response = client.get(CASE + str(runtime.id))
    assert response.status_code == 200
    assert response.json()["result"]["run_href"] is None


def test_session_case_masks_what_the_caller_may_not_read(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Missing permissions mark a block as unavailable instead of leaking."""
    runtime = _session(db_session, test_user)
    held = _request(db_session, test_user.account_id)
    held.runtime_session_id = runtime.id
    db_session.commit()
    monkeypatch.setattr(
        f"{CASES}._may", lambda db, user, permission: permission == "nothing"
    )
    case = client.get(CASE + str(runtime.id)).json()
    assert case["rules"]["total"] == 1 and case["rules"]["rows"] == []
    assert not case["rules"]["can_open"]
    assert not case["record"]["can_open"] and case["record"]["events"] == []


def test_session_case_is_404_for_unknown_or_other_accounts(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """A session the reader cannot resolve is not a case either."""
    assert client.get(CASE + str(uuid.uuid4())).status_code == 404
    assert client.get(CASE + "not-a-session").status_code == 404
    assert client.get(CASE + "thread-" + str(uuid.uuid4())).status_code == 404


def test_hosted_thread_case_names_the_owner_and_conversation_record(
    client: TestClient, db_session: Session, thread: models.FlowConversation
) -> None:
    """A thread- alias reads the same blocks under its hosted identity."""
    db_session.add(
        AuditLog(
            account_id=thread.account_id,
            user_id=thread.owner_user_id,
            action="flow_conversation_started",
            status="success",
            # Every writer of a conversation name also sets the column.
            conversation_id=thread.id,
            details={"conversation_id": str(thread.id)},
            timestamp=datetime.now(UTC).replace(tzinfo=None),
        )
    )
    db_session.commit()
    response = client.get(CASE + f"thread-{thread.id}")
    assert response.status_code == 200, response.text
    case = response.json()
    assert case["id"] == f"thread-{thread.id}"
    assert case["asked_by"]["connection"] == "Hosted flow"
    assert case["asked_by"]["person"]
    assert case["record"]["events"][0]["action"] == "flow_conversation_started"
    assert f"conversation_id={thread.id}" in case["record"]["href"]


def _message(
    db: Session,
    user: models.User,
    runtime: models.RuntimeSession,
    at: datetime,
    text: str,
    **meta: Any,
) -> models.RuntimeSessionActivity:
    row = models.RuntimeSessionActivity(
        account_id=user.account_id,
        runtime_session_id=runtime.id,
        activity_type="agent_control_message",
        timestamp=at,
        summary=text,
        metadata_=meta,
    )
    db.add(row)
    return row


def test_control_only_history_stays_reachable_in_live(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """No control-only message disappears from Live, and every page is reachable."""
    runtime = _session(db_session, test_user, prompt=None)
    now = datetime.now(UTC)
    rows = [
        _message(
            db_session,
            test_user,
            runtime,
            now + timedelta(seconds=i),
            f"Progress {i}",
            role="assistant",
            kind="progress",
        )
        for i in range(5)
    ]
    db_session.commit()
    url = f"/api/v1/runtime-sessions/{runtime.id}/turns"
    page = client.get(url, params={"limit": 2}).json()
    assert page["total"] == 5
    assert [item["answer"] for item in page["items"]] == ["Progress 3", "Progress 4"]
    assert all(item["prompt"] is None for item in page["items"])
    seen = [item["id"] for item in page["items"]]
    cursor = page["next_before"]
    while cursor:
        older = client.get(url, params={"limit": 2, "before": cursor}).json()
        seen = [item["id"] for item in older["items"]] + seen
        cursor = older["next_before"]
    assert seen == [str(row.id) for row in rows]


def test_control_reply_before_the_first_prompt_opens_a_leading_turn(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """History recorded before the first prompt keeps its own turn."""
    runtime = _session(db_session, test_user, prompt=None)
    now = datetime.now(UTC)
    lead = _message(db_session, test_user, runtime, now, "Ready.", role="assistant")
    prompt = _message(
        db_session,
        test_user,
        runtime,
        now + timedelta(seconds=1),
        "Check retries",
        role="user",
        kind="operator_command",
    )
    _message(
        db_session,
        test_user,
        runtime,
        now + timedelta(seconds=2),
        "Retries are fine.",
        role="assistant",
    )
    db_session.commit()
    page = client.get(f"/api/v1/runtime-sessions/{runtime.id}/turns").json()
    assert page["total"] == 2
    first, second = page["items"]
    assert first["id"] == str(lead.id)
    assert first["prompt"] is None and first["answer"] == "Ready."
    assert second["id"] == str(prompt.id)
    assert second["prompt"] == "Check retries"
    assert second["answer"] == "Retries are fine."


def test_sessions_that_open_on_a_prompt_keep_their_turns(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Ordinary sessions are unchanged: no leading turn without leading history."""
    runtime = _session(db_session, test_user)
    db_session.commit()
    page = client.get(f"/api/v1/runtime-sessions/{runtime.id}/turns").json()
    assert page["total"] == 1
    assert crud_runtime_session.get(db_session, runtime.id) is not None


def test_a_call_whose_agent_has_gone_is_not_counted_as_waiting(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """The case says so per call; an unanswered question still waits."""
    runtime = _session(db_session, test_user)
    gone = {"caller_stopped_at": "2026-01-01T00:00:00+00:00"}
    for rule_context, item_kind in ((None, None), (gone, None), (gone, "decide")):
        row = _request(db_session, test_user.account_id)
        row.runtime_session_id = runtime.id
        row.rule_context = rule_context
        row.item_kind = item_kind
    db_session.commit()

    rules = client.get(CASE + str(runtime.id)).json()["rules"]

    assert (rules["total"], rules["pending"]) == (3, 2)
    assert (rules["agent_gone"], rules["other"]) == (1, 0)
    assert sorted(row["agent_gone"] for row in rules["rows"]) == [False, False, True]


def test_a_call_its_agent_asked_about_again_is_told_apart(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Nobody answered in Preloop, so the agent asked at its own prompt."""
    runtime = _session(db_session, test_user)
    handed = {"asked_locally_on_expiry": True, "asked_locally_by": "cursor"}
    expected = {}
    for status, context, outcome in (
        ("expired", handed, "unknown"),
        ("expired", {**handed, "local_run": {"at": "2026-01-01"}}, "ran"),
        ("expired", None, None),
        ("declined", handed, None),
    ):
        row = _request(db_session, test_user.account_id)
        row.runtime_session_id = runtime.id
        row.status, row.rule_context = status, context
        db_session.flush()
        expected[str(row.id)] = outcome
    db_session.commit()

    rules = client.get(CASE + str(runtime.id)).json()["rules"]

    assert {row["id"]: row["local_prompt"] for row in rules["rows"]} == expected


def test_private_consent_filtered_before_session_counts(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Only the current owner sees a bound consent among this session's calls."""
    from preloop.models import crud
    from tests.api.test_private_approval_reads import _consent
    from tests.endpoints.test_work_cases import _member

    runtime = _session(db_session, test_user)
    peer = _member(db_session, test_user.account_id)
    for owner in (peer, test_user):
        row = _consent(db_session, owner, test_user)
        crud.crud_approval_request.update(
            db_session,
            db_obj=row,
            obj_in={"tool_name": "other_label", "runtime_session_id": runtime.id},
        )
    rules = client.get(CASE + str(runtime.id)).json()["rules"]
    assert rules["pending"] == rules["total"] == 1
    assert [r["href"] for r in rules["rows"]] == [f"/console/approvals/{row.id}"]
