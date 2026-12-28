"""Selection and cancellation regression tests for large console reads."""

from datetime import UTC, datetime, timedelta
from uuid import uuid4
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import audit_events, console_read


def test_count_timeout(db_session: Session) -> None:
    """A cancelled count leaves the connection usable for a retry."""
    with pytest.raises(TimeoutError), console_read.bounded(db_session, 10):
        db_session.execute(text("SELECT pg_sleep(0.1)"))
    assert db_session.scalar(text("SELECT 1")) == 1


def test_event_cursor(
    db_session: Session, test_viewer_user: models.User, test_user: models.User
) -> None:
    """An older child cannot reappear after a standalone event on page two."""
    now = datetime.now(UTC)
    correlation = str(uuid4())
    rows = []
    for i, user in enumerate(
        [test_user, test_viewer_user, test_viewer_user, test_viewer_user]
    ):
        row = models.AuditLog(
            account_id=user.account_id,
            user_id=user.id,
            timestamp=now.replace(tzinfo=None) - timedelta(seconds=i),
            action="tool_call",
            resource_type="tool",
            resource_id="example",
            status="success",
            details={
                "agent_name": "example",
                **({"correlation_id": correlation} if i != 2 else {}),
            },
        )
        db_session.add(row)
        rows.append(row)
    db_session.flush()
    filters = dict(
        start=now - timedelta(minutes=1),
        end=now + timedelta(seconds=1),
        agent="example",
    )
    account = test_viewer_user.account_id
    assert audit_events.read(db_session, account, filters, count=True) == 2
    first = audit_events.read(db_session, account, filters, limit=1)[0][0]
    assert first.id == rows[1].id
    rest = audit_events.read(
        db_session, account, filters, before=(first.stamp, first.id)
    )
    assert [r[0].id for r in rest] == [rows[2].id]


def test_spend_scope(
    db_session: Session, test_viewer_user: models.User, test_user: models.User
) -> None:
    """Foreign receipts and denied links cannot identify work for a viewer."""
    from preloop.models.crud import spend_groups, work_item_cost

    now = datetime.now(UTC)
    sessions = []
    for user in [test_user, test_viewer_user]:
        session = models.RuntimeSession(
            account_id=user.account_id,
            session_source_type="cli",
            session_source_id=str(uuid4()),
            started_at=now,
            last_activity_at=now,
        )
        db_session.add(session)
        db_session.flush()
        sessions.append(session.id)
        db_session.add(
            models.ApiUsage(
                user_id=user.id,
                account_id=user.account_id,
                runtime_session_id=session.id,
                endpoint="/example",
                status_code=200,
                duration=1,
                method="POST",
                action_type="model_gateway",
                timestamp=now.replace(tzinfo=None),
                estimated_cost=1,
                runtime_principal_type="flow_execution",
                runtime_principal_id="malformed",
                runtime_principal_name="private",
            )
        )
    db_session.flush()
    start, end = now - timedelta(hours=1), now + timedelta(seconds=1)
    account = test_viewer_user.account_id
    for dimension in ("person", "agent", "flow", "model"):
        kwargs: dict[str, Any] = dict(
            account_id=str(account), dimension=dimension, start=start, end=end
        )
        groups = spend_groups.spend_groups(
            db_session, prior_start=start - timedelta(hours=1), **kwargs
        )
        assert [row["requests"] for row in groups] == [1]
        if dimension in ("agent", "flow"):
            assert groups[0]["key"] is None and groups[0]["label"] is None
        assert spend_groups.group_labels(db_session, **kwargs) == [
            (groups[0]["key"], groups[0]["label"])
        ]
    slices = work_item_cost.contributor_usage(
        db_session,
        account_id=account,
        execution_ids=[],
        session_ids=sessions,
        since=start,
        until=end,
        limit=10,
    )
    assert [row["runtime_session_id"] for row in slices] == [sessions[1]]
    assert slices[0]["principal_name"] is None


@pytest.mark.parametrize(
    "kind,key",
    [
        ("approval", "approval_id"),
        ("run", "flow_execution_id"),
        ("session", "runtime_session_id"),
    ],
)
def test_case_links(
    db_session: Session,
    test_viewer_user: models.User,
    test_user: models.User,
    kind: str,
    key: str,
) -> None:
    """Matching a second identifier never duplicates or imports another tenant's row."""
    from preloop.models.crud.work_case import crud_work_case

    subject = uuid4()
    for user in [test_user, test_viewer_user]:
        db_session.add(
            models.AuditLog(
                account_id=user.account_id,
                user_id=user.id,
                action="tool_call",
                resource_type={
                    "run": "flow_execution",
                    "session": "runtime_session",
                    "approval": "approval",
                }[kind],
                resource_id=str(subject),
                status="success",
                details={key: str(subject)},
            )
        )
    db_session.flush()
    records = crud_work_case.records(
        db_session,
        account_id=test_viewer_user.account_id,
        kind=kind,
        subject_id=subject,
    )
    assert [r.user_id for r in records] == [test_viewer_user.id]


def test_recent_calls_find_every_recorded_connection(
    db_session: Session, test_viewer_user: models.User, test_user: models.User
) -> None:
    """Shared and personal connections name their server differently."""
    from preloop.models.crud import tool_inventory

    account = test_viewer_user.account_id
    server, other = (
        models.MCPServer(
            account_id=account, name=name, url=f"https://{name}.example.com/mcp"
        )
        for name in ("shop", "other")
    )
    db_session.add_all([server, other])
    db_session.flush()
    link = models.UpstreamConnection(server_id=server.id, user_id=test_viewer_user.id)
    db_session.add(link)
    db_session.flush()
    shared = {
        "mode": "shared",
        "source": "shared",
        "owner_kind": "server",
    }
    personal = {
        "mode": "member",
        "source": "member",
        "owner_kind": "member",
        "owner_id": str(test_viewer_user.id),
        "connection_id": str(link.id),
    }
    now = datetime.now(UTC).replace(tzinfo=None)
    calls = [
        ("shared", {"upstream_identity": {**shared, "owner_id": str(server.id)}}),
        ("personal", {"upstream_identity": personal}),
        ("named", {"mcp_server_id": str(server.id)}),
        ("other", {"upstream_identity": {**shared, "owner_id": str(other.id)}}),
        ("member", {"upstream_identity": {"owner_kind": "member", "owner_id": "x"}}),
        ("unlinked", {"tool_name": "shared"}),
    ]
    for index, (name, details) in enumerate(calls):
        db_session.add(
            models.AuditLog(
                account_id=account,
                user_id=test_viewer_user.id,
                action="tool_call",
                resource_type="tool",
                resource_id=name,
                status="success",
                timestamp=now - timedelta(minutes=index),
                details=details,
            )
        )
    db_session.flush()
    found = tool_inventory.recent_calls(db_session, test_viewer_user, server.id)
    assert [row["resource_id"] for row in found] == ["shared", "personal", "named"]
    assert found[0]["actor"] == test_viewer_user.full_name
    assert not tool_inventory.recent_calls(db_session, test_user, server.id)


def test_server_cases_and_activity(
    db_session: Session, test_viewer_user: models.User, test_user: models.User
) -> None:
    """A matching principal string alone cannot authorize an agent's activity."""
    from preloop.models.crud import agent_activity, session_collection, tool_inventory

    account = test_viewer_user.account_id
    agent_id = uuid4()
    server = models.MCPServer(
        account_id=account, name="Example", url="https://example.com/tools"
    )
    db_session.add(server)
    db_session.flush()
    for user in [test_viewer_user, test_user]:
        db_session.add(
            models.AuditLog(
                account_id=user.account_id,
                user_id=user.id,
                action="tool_call",
                resource_type="tool",
                resource_id="example",
                status="success",
                details={
                    "grant": {"server_id": str(server.id)},
                    "runtime_principal_type": "managed_agent",
                    "runtime_principal_id": str(agent_id),
                },
            )
        )
    db_session.flush()
    assert (
        len(tool_inventory.recent_calls(db_session, test_viewer_user, server.id)) == 1
    )
    assert not tool_inventory.recent_calls(db_session, test_user, server.id)
    scope = session_collection.ReaderScope(
        account, test_viewer_user.id, True, [], [], [], False, False, False, False
    )
    now = datetime.now(UTC)
    facts = agent_activity.range_facts(
        db_session,
        account_id=account,
        agent_id=agent_id,
        scope=scope,
        cases_visible=False,
        since=now - timedelta(days=1),
        until=now + timedelta(seconds=1),
        include_key_calls=True,
    )
    assert facts.tool_calls == 0
    assert facts.held is None
