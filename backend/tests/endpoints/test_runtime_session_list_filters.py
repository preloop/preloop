"""Session list filters and row labels for `preloop sessions list` (#1148).

Exercised through the HTTP endpoint against the real query so the filters are
proven server side, account scoped, and not left to the CLI to apply to a
page it happened to receive.
"""

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy.orm import Session

from preloop.models import models


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _agent(db: Session, account_id: Any, name: str, kind: str) -> models.ManagedAgent:
    now = _now()
    agent = models.ManagedAgent(
        account_id=account_id,
        agent_kind=kind,
        session_source_type="managed_agent",
        session_source_id=f"{kind}_{uuid4().hex[:8]}",
        display_name=name,
        enrolled_via="cli",
        lifecycle_state="active",
        lifecycle_updated_at=now,
        last_seen_at=now,
    )
    db.add(agent)
    db.flush()
    return agent


def _session(
    db: Session,
    account_id: Any,
    source_id: str,
    *,
    source_type: str = "claude_code",
    agent: models.ManagedAgent | None = None,
    principal_suffix: str = "",
    started_ago: timedelta = timedelta(hours=1),
    active_ago: timedelta | None = timedelta(minutes=1),
    ended: bool = False,
    parent: models.RuntimeSession | None = None,
    cwd: str | None = None,
) -> models.RuntimeSession:
    now = _now()
    row = models.RuntimeSession(
        account_id=account_id,
        session_source_type=source_type,
        session_source_id=source_id,
        runtime_principal_type=agent.session_source_type if agent else None,
        runtime_principal_id=(
            agent.session_source_id + principal_suffix if agent else None
        ),
        started_at=now - started_ago,
        last_activity_at=now - active_ago if active_ago is not None else None,
        ended_at=now - timedelta(seconds=30) if ended else None,
        parent_session_id=parent.id if parent else None,
        cwd=cwd,
    )
    db.add(row)
    db.flush()
    return row


def _ids(response: Any) -> set[str]:
    assert response.status_code == 200, response.text
    return {item["id"] for item in response.json()["items"]}


@pytest.fixture
def account_id(test_user: models.User) -> Any:
    return test_user.account_id


def test_parent_filter_returns_only_children(
    client: Any, db_session: Session, account_id: Any
) -> None:
    parent = _session(db_session, account_id, "parent")
    child_a = _session(db_session, account_id, "child-a", parent=parent)
    child_b = _session(db_session, account_id, "child-b", parent=parent)
    _session(db_session, account_id, "unrelated")

    ids = _ids(client.get(f"/api/v1/runtime-sessions?parent_session_id={parent.id}"))

    assert ids == {str(child_a.id), str(child_b.id)}


def test_active_window_excludes_quiet_and_ended_sessions(
    client: Any, db_session: Session, account_id: Any
) -> None:
    recent = _session(db_session, account_id, "recent", active_ago=timedelta(minutes=2))
    just_started = _session(
        db_session,
        account_id,
        "just-started",
        started_ago=timedelta(minutes=1),
        active_ago=None,
    )
    _session(db_session, account_id, "quiet", active_ago=timedelta(minutes=11))
    _session(db_session, account_id, "ended", ended=True)

    ids = _ids(client.get("/api/v1/runtime-sessions?active_within_minutes=10"))

    assert ids == {str(recent.id), str(just_started.id)}


def test_agent_filter_accepts_id_or_name_and_includes_per_run_sessions(
    client: Any, db_session: Session, account_id: Any
) -> None:
    worker = _agent(db_session, account_id, "Worker One", "claude_code")
    other = _agent(db_session, account_id, "Worker Two", "claude_code")
    base = _session(db_session, account_id, "w1-base", agent=worker)
    per_run = _session(
        db_session, account_id, "w1-run", agent=worker, principal_suffix=":run-7"
    )
    _session(db_session, account_id, "w2", agent=other)
    expected = {str(base.id), str(per_run.id)}

    assert _ids(client.get(f"/api/v1/runtime-sessions?agent={worker.id}")) == expected
    assert (
        _ids(client.get(f"/api/v1/runtime-sessions?agent_id={worker.id}")) == expected
    )
    assert (
        _ids(
            client.get(
                f"/api/v1/runtime-sessions?agent={other.id}&agent_id={worker.id}"
            )
        )
        == expected
    )
    assert _ids(client.get("/api/v1/runtime-sessions?agent=worker%20one")) == expected


def test_agent_filter_refuses_unknown_and_ambiguous_names(
    client: Any, db_session: Session, account_id: Any
) -> None:
    _agent(db_session, account_id, "Twin", "codex")
    _agent(db_session, account_id, "Twin", "codex")

    missing = client.get("/api/v1/runtime-sessions?agent=nobody")
    ambiguous = client.get("/api/v1/runtime-sessions?agent=Twin")

    assert missing.status_code == 404
    assert ambiguous.status_code == 409
    assert "agent id" in ambiguous.json()["detail"]


def test_kind_filter_matches_managed_agent_kind_and_source(
    client: Any, db_session: Session, account_id: Any
) -> None:
    hermes = _agent(db_session, account_id, "Hermes", "hermes")
    governed = _session(
        db_session, account_id, "h1", source_type="managed_agent", agent=hermes
    )
    pushed = _session(db_session, account_id, "pushed", source_type="hermes")
    _session(db_session, account_id, "cc", source_type="claude_code")

    assert _ids(client.get("/api/v1/runtime-sessions?agent_kind=hermes")) == {
        str(governed.id),
        str(pushed.id),
    }


def test_kind_filter_with_no_matching_agent_matches_nothing_rather_than_all(
    client: Any, db_session: Session, account_id: Any
) -> None:
    _session(db_session, account_id, "cc", source_type="claude_code")
    cursor_agent = _agent(db_session, account_id, "Cursor", "cursor")

    response = client.get(
        f"/api/v1/runtime-sessions?agent={cursor_agent.id}&agent_kind=codex"
    )

    assert _ids(response) == set()


def test_execution_filter_matches_legacy_row_and_usage_link(
    client: Any, db_session: Session, account_id: Any
) -> None:
    flow = models.Flow(
        account_id=account_id, name="Example", prompt_template="x", agent_config={}
    )
    db_session.add(flow)
    db_session.flush()
    execution = models.FlowExecution(flow_id=flow.id)
    db_session.add(execution)
    db_session.flush()
    legacy = _session(
        db_session, account_id, str(execution.id), source_type="flow_execution"
    )
    linked = _session(db_session, account_id, "linked")
    _session(db_session, account_id, "unlinked")
    db_session.add(
        models.ApiUsage(
            account_id=account_id,
            runtime_session_id=linked.id,
            flow_execution_id=execution.id,
            endpoint="/v1/messages",
            method="POST",
            status_code=200,
            duration=0.1,
            action_type="model_gateway",
            timestamp=_now() - timedelta(minutes=1),
        )
    )
    db_session.flush()

    ids = _ids(client.get(f"/api/v1/runtime-sessions?flow_execution_id={execution.id}"))

    assert ids == {str(legacy.id), str(linked.id)}


@pytest.mark.parametrize("param", ["parent_session_id", "flow_execution_id"])
def test_uuid_filters_reject_malformed_values(client: Any, param: str) -> None:
    assert client.get(f"/api/v1/runtime-sessions?{param}=nope").status_code == 422


def test_rows_carry_agent_cwd_tool_and_approval_labels(
    client: Any, db_session: Session, account_id: Any
) -> None:
    worker = _agent(db_session, account_id, "Builder", "claude_code")
    recorded = _session(
        db_session,
        account_id,
        "recorded",
        agent=worker,
        principal_suffix=":run-1",
        cwd="/work/alpha",
    )
    reported = _session(db_session, account_id, "reported")
    for _ in range(3):
        db_session.add(
            models.RuntimeSessionActivity(
                account_id=account_id,
                runtime_session_id=recorded.id,
                activity_type="tool_call",
                tool_name="Bash",
                status="allow",
                timestamp=_now(),
            )
        )
    for count in (2, 9, 5):
        db_session.add(
            models.ApiUsage(
                account_id=account_id,
                runtime_session_id=reported.id,
                endpoint="/usage/ingest",
                method="POST",
                status_code=200,
                duration=0.0,
                action_type="usage_import",
                tool_call_count=count,
                timestamp=_now(),
            )
        )
    workflow = models.ApprovalWorkflow(account_id=account_id, name="labels")
    tool = models.ToolConfiguration(
        account_id=account_id, tool_name="Bash", tool_source="builtin"
    )
    db_session.add_all([workflow, tool])
    db_session.flush()
    gone = {"caller_stopped_at": "2026-01-01T00:00:00+00:00"}
    for status, rule_context, item_kind in (
        ("pending", None, None),
        ("pending", {"rule_name": "Example"}, None),
        ("approved", None, None),
        # The agent has gone, so this call holds nothing up any more.
        ("pending", gone, None),
        # The agent still collects the answer to this question later.
        ("pending", gone, "decide"),
    ):
        db_session.add(
            models.ApprovalRequest(
                account_id=account_id,
                tool_configuration_id=tool.id,
                approval_workflow_id=workflow.id,
                runtime_session_id=recorded.id,
                tool_name="Bash",
                tool_args={},
                status=status,
                rule_context=rule_context,
                item_kind=item_kind,
            )
        )
    db_session.flush()

    response = client.get("/api/v1/runtime-sessions?limit=100")
    assert response.status_code == 200, response.text
    rows = {item["id"]: item for item in response.json()["items"]}

    first = rows[str(recorded.id)]
    assert first["managed_agent_id"] == str(worker.id)
    assert first["managed_agent_name"] == "Builder"
    assert first["agent_kind"] == "claude_code"
    assert first["cwd"] == "/work/alpha"
    assert first["tool_call_count"] == 3
    assert first["pending_approval_count"] == 3

    second = rows[str(reported.id)]
    assert second["tool_call_count"] == 9
    assert second["managed_agent_id"] is None
    assert second["cwd"] is None
    assert second["pending_approval_count"] == 0


def test_codex_native_events_count_on_linked_runtime_session(
    client: Any, db_session: Session, account_id: Any
) -> None:
    """A Codex command in a flow log belongs in its linked session total."""
    import json

    from preloop.services.flow_execution_logger import FlowExecutionLogger

    flow = models.Flow(
        account_id=account_id, name="Example", prompt_template="x", agent_config={}
    )
    db_session.add(flow)
    db_session.flush()
    execution = models.FlowExecution(flow_id=flow.id)
    db_session.add(execution)
    db_session.flush()
    session = _session(db_session, account_id, "codex-run", source_type="codex")
    logger = FlowExecutionLogger()
    command = {
        "id": "item_3",
        "type": "command_execution",
        "command": "/bin/bash -lc 'python -m unittest'",
        "aggregated_output": "OK",
        "exit_code": 0,
        "status": "completed",
    }
    lines = [
        json.dumps(
            {"type": "item.started", "item": {**command, "status": "in_progress"}}
        ),
        json.dumps({"type": "item.completed", "item": command}),
    ]
    logger.parse_agent_logs(lines + lines)
    assert len(logger.mcp_usage_logs) == 1
    assert logger.mcp_usage_logs[0]["server_name"] == "native"
    execution.mcp_usage_logs = logger.mcp_usage_logs
    db_session.add(
        models.ApiUsage(
            account_id=account_id,
            runtime_session_id=session.id,
            flow_execution_id=execution.id,
            endpoint="/v1/messages",
            method="POST",
            status_code=200,
            duration=0.1,
            action_type="model_gateway",
            timestamp=_now(),
        )
    )
    db_session.add(
        models.ApiUsage(
            account_id=account_id,
            runtime_session_id=session.id,
            flow_execution_id=execution.id,
            endpoint="/v1/messages",
            method="POST",
            status_code=200,
            duration=0.1,
            action_type="model_gateway",
            timestamp=_now(),
        )
    )
    db_session.flush()

    response = client.get("/api/v1/runtime-sessions?limit=100")
    assert response.status_code == 200, response.text
    rows = {item["id"]: item for item in response.json()["items"]}
    assert rows[str(session.id)]["tool_call_count"] == 1
    detail = client.get(f"/api/v1/runtime-sessions/{session.id}")
    assert detail.status_code == 200, detail.text
    assert detail.json()["session"]["tool_call_count"] == 1


def test_kind_filter_uses_the_stored_kind_fold_and_rejects_bad_shapes(
    client: Any, db_session: Session, account_id: Any
) -> None:
    gemini = _agent(db_session, account_id, "Gemini", "gemini_cli")
    governed = _session(
        db_session, account_id, "g1", source_type="managed_agent", agent=gemini
    )

    for spelling in ("gemini_cli", "Gemini CLI", "gemini-cli"):
        response = client.get(
            "/api/v1/runtime-sessions", params={"agent_kind": spelling}
        )
        assert _ids(response) == {str(governed.id)}, spelling
    refused = client.get(
        "/api/v1/runtime-sessions", params={"agent_kind": "gemini/cli"}
    )
    assert refused.status_code == 422


def test_agent_id_matches_in_any_case(
    client: Any, db_session: Session, account_id: Any
) -> None:
    worker = _agent(db_session, account_id, "Upper", "codex")
    owned = _session(db_session, account_id, "up", agent=worker)

    response = client.get(f"/api/v1/runtime-sessions?agent={str(worker.id).upper()}")

    assert _ids(response) == {str(owned.id)}


def test_owner_filter_returns_sessions_of_agents_the_user_owns(
    client: Any, db_session: Session, account_id: Any, test_user: models.User
) -> None:
    mine = _agent(db_session, account_id, "Mine", "codex")
    mine.owner_user_id = test_user.id
    theirs = _agent(db_session, account_id, "Theirs", "codex")
    db_session.flush()
    base = _session(db_session, account_id, "mine-base", agent=mine)
    per_run = _session(
        db_session, account_id, "mine-run", agent=mine, principal_suffix=":run-2"
    )
    _session(db_session, account_id, "theirs", agent=theirs)
    _session(db_session, account_id, "unowned")

    response = client.get(f"/api/v1/runtime-sessions?owner_user_id={test_user.id}")

    assert _ids(response) == {str(base.id), str(per_run.id)}


def test_owner_filter_with_no_agents_matches_nothing_rather_than_all(
    client: Any, db_session: Session, account_id: Any
) -> None:
    _session(db_session, account_id, "cc", source_type="claude_code")
    _agent(db_session, account_id, "Unowned", "codex")

    response = client.get(f"/api/v1/runtime-sessions?owner_user_id={uuid4()}")

    assert _ids(response) == set()


def test_owner_filter_rejects_malformed_ids(client: Any) -> None:
    response = client.get("/api/v1/runtime-sessions?owner_user_id=nope")

    assert response.status_code == 422


@pytest.mark.parametrize("sort", ["last_activity", "started", "cost", "requests"])
def test_session_sort_is_validated_and_applied_before_paging(
    client: Any, db_session: Session, account_id: Any, sort: str
) -> None:
    """The list endpoint forwards the selected order and keeps the matched total."""
    older = _session(db_session, account_id, "older", started_ago=timedelta(hours=3))
    newer = _session(db_session, account_id, "newer", started_ago=timedelta(hours=1))
    response = client.get(f"/api/v1/runtime-sessions?sort={sort}&limit=1")
    assert response.status_code == 200, response.text
    assert response.json()["total"] == 2
    assert response.json()["has_more"] is True
    if sort == "started":
        assert response.json()["items"][0]["id"] == str(newer.id)
    elif sort in {"cost", "requests"}:
        assert response.json()["items"][0]["id"] == max(str(older.id), str(newer.id))
    assert client.get("/api/v1/runtime-sessions?sort=invalid").status_code == 422


def test_device_identity_is_not_a_conversation(
    client: Any,
    db_session: Session,
    account_id: Any,
) -> None:
    """Authentication timestamps do not establish a live harness session."""
    device = _session(db_session, account_id, "example-device")
    device.runtime_principal_id = device.session_source_id
    device.runtime_principal_type = device.session_source_type
    db_session.flush()
    row = client.get("/api/v1/runtime-sessions").json()["items"][0]
    assert row["activity_status"] == "device"
    assert not row["is_active_now"]


def test_list_query_bounds_opening_prompt_reads(
    client: Any,
    db_session: Session,
    account_id: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Identity matches remain available outside the opening-prompt scan."""
    from preloop.models.crud import session_discovery

    monkeypatch.setattr(
        session_discovery, "OPENING_PROMPT_SEARCH_LIMIT", 1, raising=False
    )
    older = _session(
        db_session, account_id, "older-example", started_ago=timedelta(days=1)
    )
    recent = _session(db_session, account_id, "recent-example")
    for row in (older, recent):
        db_session.add(
            models.RuntimeSessionActivity(
                account_id=account_id,
                runtime_session_id=row.id,
                activity_type="transcript_message",
                summary="Example milestone",
                metadata_={"role": "user"},
                timestamp=_now(),
            )
        )
    db_session.flush()
    assert _ids(client.get("/api/v1/runtime-sessions?query=milestone")) == {
        str(recent.id)
    }
    assert _ids(client.get("/api/v1/runtime-sessions?query=older-example")) == {
        str(older.id)
    }


@pytest.mark.parametrize(
    "status,detail,expected",
    [
        (500, "error", "Internal server error"),
        (
            500,
            "Could not verify the GitHub App installation. Please try again.",
            "Could not verify the GitHub App installation. Please try again.",
        ),
        (
            409,
            "User is already a member of this team",
            "User is already a member of this team",
        ),
        (422, "statement", "Database request failed"),
        (400, "error", "Database request failed"),
        (409, "driver", "Database request failed"),
    ],
)
def test_database_error_wrapped_in_http_exception_is_generic(
    client: Any,
    status: int,
    detail: str,
    expected: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Endpoint wrappers must not serialize database statements or parameters."""
    from fastapi import HTTPException
    from sqlalchemy.exc import StatementError
    from preloop.services.runtime_session_explorer import RuntimeSessionExplorerService

    def fail(*args: Any, **kwargs: Any) -> None:
        try:
            raise StatementError(
                "failure",
                "SELECT private_column",
                {"key": "example"},
                ValueError("driver failed at private_column"),
            )
        except StatementError as exc:
            body = {
                "error": str(exc),
                "statement": exc.statement,
                "driver": str(exc.orig),
            }.get(detail, detail)
            raise HTTPException(status, body) from exc

    monkeypatch.setattr(RuntimeSessionExplorerService, "list_account_sessions", fail)
    response = client.get("/api/v1/runtime-sessions")
    assert response.status_code == status
    assert response.json() == {"detail": expected}


def test_find_session_title_before_paging(
    client: Any, db_session: Session, account_id: Any, test_viewer_user: models.User
) -> None:
    """Find ranks exact titles in scope while ordinary search keeps activity order."""
    exact = _session(db_session, account_id, "old", active_ago=timedelta(minutes=30))
    exact.title = "Review"
    _session(db_session, test_viewer_user.account_id, "other").title = "Review"
    recent = _session(db_session, account_id, "recent")
    recent.title = "Review changes"
    _session(db_session, account_id, "review-hidden").title = "Unrelated"
    path = "/api/v1/runtime-sessions?limit=1"
    body = {"query": "review"}
    found = client.post(path + "&name_only=true", json=body)
    assert _ids(found) == {str(exact.id)}
    assert found.json()["total"] == 2
    assert _ids(client.post(path + "&name_only=true&offset=1", json=body)) == {
        str(recent.id)
    }
    assert str(exact.id) not in _ids(client.post(path, json=body))


def test_find_agent_name_before_paging(
    client: Any, db_session: Session, account_id: Any, test_viewer_user: models.User
) -> None:
    """Exact display names precede recently active agents only in Find."""
    exact = _agent(db_session, account_id, "Review", "custom")
    exact.last_seen_at = _now() - timedelta(hours=2)
    _agent(db_session, test_viewer_user.account_id, "Review", "custom")
    recent = _agent(db_session, account_id, "Review changes", "custom")
    _agent(db_session, account_id, "Unrelated", "review")
    path = "/api/v1/agents?limit=1&query=review"
    found = client.get(path + "&name_only=true")
    assert _ids(found) == {str(exact.id)}
    assert found.json()["total"] == 2
    assert _ids(client.get(path + "&name_only=true&offset=1")) == {str(recent.id)}
    assert str(exact.id) not in _ids(client.get(path))
