"""Approval scope: approve once, for the rest of the session, or always."""

from datetime import UTC, datetime
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from preloop.models import models
from preloop.models.crud import crud_approval_scope_grant, crud_approval_workflow
from preloop.models.crud.approval_scope_grant import scope_grant_query
from preloop.models.models.approval_request import (
    ApprovalRequest,
    AutoApprovedReason,
)
from preloop.models.models.tool_configuration import ToolConfiguration
from preloop.models.schemas.approval_request import ApprovalDecision
from preloop.models.schemas.tool_configuration import ApprovalWorkflowCreate


def _agent_and_session(db: Any, user: Any) -> tuple[Any, Any]:
    now = datetime.now(UTC).replace(tzinfo=None)
    source_id = f"scope-{uuid4().hex[:8]}"
    session = models.RuntimeSession(
        account_id=user.account_id,
        session_source_type="claude_code",
        session_source_id=source_id,
        started_at=now,
        last_activity_at=now,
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
        display_name="Scope agent",
        enrolled_via="runtime_session_token",
        lifecycle_state="active",
        lifecycle_updated_at=now,
        last_seen_at=now,
    )
    db.add(agent)
    db.flush()
    return agent, session


def _pending(
    db: Any,
    user: Any,
    *,
    tool_name: str = "Bash",
    agent: Any = None,
    session: Any = None,
) -> ApprovalRequest:
    workflow = crud_approval_workflow.create(
        db,
        obj_in=ApprovalWorkflowCreate(name="Scope WF", approval_type="manual"),
        account_id=str(user.account_id),
    )
    db.flush()
    tool_config = ToolConfiguration(
        tool_name=tool_name,
        tool_source="builtin",
        account_id=user.account_id,
        approval_workflow_id=workflow.id,
    )
    db.add(tool_config)
    db.flush()
    row = ApprovalRequest(
        account_id=user.account_id,
        tool_configuration_id=tool_config.id,
        approval_workflow_id=workflow.id,
        execution_id="exec-scope",
        tool_name=tool_name,
        tool_args={},
        status="pending",
        requested_at=datetime.now(UTC),
        managed_agent_id=agent.id if agent is not None else None,
        runtime_session_id=session.id if session is not None else None,
    )
    db.add(row)
    db.flush()
    return row


@pytest.fixture
def service(db_session: Any) -> Any:
    """Run the approve route over HTTP with ApprovalService mocked."""
    base = "preloop.api.endpoints.approval_requests"
    with (
        patch(f"{base}.get_async_db_session") as get_session,
        patch(f"{base}.ApprovalService") as service_cls,
        patch(f"{base}.attributed_async", new=AsyncMock(side_effect=lambda _db, r: r)),
        patch(f"{base}._advance_security_maintenance", new=AsyncMock()),
    ):
        get_session.return_value.__aenter__.return_value = AsyncMock()
        svc = AsyncMock()
        service_cls.return_value = svc
        yield svc


def _approve_returns(row: ApprovalRequest, service: Any) -> None:
    service.get_approval_request.return_value = row

    def _approved(*_a: Any, **kwargs: Any) -> ApprovalRequest:
        row.status = "approved"
        row.approval_scope = kwargs.get("scope")
        row.resolved_at = datetime.now(UTC)
        return row

    service.approve_request.side_effect = _approved


def test_schema_defaults_to_once() -> None:
    assert ApprovalDecision().scope == "once"


@pytest.mark.parametrize("scope", ["session", "always"])
def test_scoped_approval_is_remembered_and_returned(
    client: TestClient, db_session: Any, test_user: Any, service: Any, scope: str
) -> None:
    """The scope reaches the service, the response, and a grant row."""
    agent, session = _agent_and_session(db_session, test_user)
    row = _pending(db_session, test_user, agent=agent, session=session)
    _approve_returns(row, service)

    response = client.post(
        f"/api/v1/approval-requests/{row.id}/approve", json={"scope": scope}
    )

    assert response.status_code == 200, response.text
    assert response.json()["approval_scope"] == scope
    assert service.approve_request.await_args.kwargs["scope"] == scope
    [grant] = crud_approval_scope_grant.list_active_for_agent(
        db_session, account_id=test_user.account_id, managed_agent_id=agent.id
    )
    assert grant.tool_name == "Bash"
    assert grant.scope == scope
    assert grant.runtime_session_id == (session.id if scope == "session" else None)

    listed = client.get(f"/api/v1/agents/{agent.id}/approval-grants")
    assert [item["id"] for item in listed.json()] == [str(grant.id)]
    revoked = client.delete(f"/api/v1/agents/{agent.id}/approval-grants/{grant.id}")
    assert revoked.status_code == 200
    assert client.get(f"/api/v1/agents/{agent.id}/approval-grants").json() == []


def test_once_remembers_nothing(
    client: TestClient, db_session: Any, test_user: Any, service: Any
) -> None:
    agent, session = _agent_and_session(db_session, test_user)
    row = _pending(db_session, test_user, agent=agent, session=session)
    _approve_returns(row, service)
    response = client.post(f"/api/v1/approval-requests/{row.id}/approve", json={})
    assert response.status_code == 200
    assert service.approve_request.await_args.kwargs["scope"] == "once"
    assert (
        crud_approval_scope_grant.list_active_for_agent(
            db_session, account_id=test_user.account_id, managed_agent_id=agent.id
        )
        == []
    )


def test_unresolved_quorum_vote_remembers_nothing(
    client: TestClient, db_session: Any, test_user: Any, service: Any
) -> None:
    """A vote that leaves the request pending does not create a grant."""
    agent, session = _agent_and_session(db_session, test_user)
    row = _pending(db_session, test_user, agent=agent, session=session)
    service.get_approval_request.return_value = row
    service.approve_request.side_effect = lambda *a, **k: row
    response = client.post(
        f"/api/v1/approval-requests/{row.id}/approve", json={"scope": "always"}
    )
    assert response.status_code == 200
    assert (
        crud_approval_scope_grant.list_active_for_agent(
            db_session, account_id=test_user.account_id, managed_agent_id=agent.id
        )
        == []
    )


@pytest.mark.parametrize(
    ("tool_name", "with_agent", "with_session", "scope"),
    [
        ("ask_user", True, True, "always"),
        ("Bash", False, False, "always"),
        ("Bash", True, False, "session"),
    ],
    ids=["question", "no-agent", "session-without-session"],
)
def test_scope_refused_where_it_cannot_apply(
    client: TestClient,
    db_session: Any,
    test_user: Any,
    service: Any,
    tool_name: str,
    with_agent: bool,
    with_session: bool,
    scope: str,
) -> None:
    agent, session = _agent_and_session(db_session, test_user)
    row = _pending(
        db_session,
        test_user,
        tool_name=tool_name,
        agent=agent if with_agent else None,
        session=session if with_session else None,
    )
    _approve_returns(row, service)
    response = client.post(
        f"/api/v1/approval-requests/{row.id}/approve", json={"scope": scope}
    )
    assert response.status_code == 400
    service.approve_request.assert_not_awaited()


def test_decline_with_scope_is_refused(
    client: TestClient, db_session: Any, test_user: Any, service: Any
) -> None:
    row = _pending(db_session, test_user)
    service.get_approval_request.return_value = row
    response = client.post(
        f"/api/v1/approval-requests/{row.id}/decline", json={"scope": "always"}
    )
    assert response.status_code == 400


def test_grant_query_matches_scope(db_session: Any, test_user: Any) -> None:
    """Session grants cover only their session; always grants cover all."""
    agent, session = _agent_and_session(db_session, test_user)
    _other_agent, other_session = _agent_and_session(db_session, test_user)
    crud_approval_scope_grant.create_grant(
        db_session,
        account_id=test_user.account_id,
        managed_agent_id=agent.id,
        tool_name="Bash",
        scope="session",
        runtime_session_id=session.id,
    )

    def found(**overrides: Any) -> Any:
        args = {
            "account_id": test_user.account_id,
            "managed_agent_id": agent.id,
            "runtime_session_id": session.id,
            "tool_name": "Bash",
            **overrides,
        }
        query = scope_grant_query(**args)
        return None if query is None else db_session.execute(query).scalars().first()

    assert found() is not None
    assert found(runtime_session_id=other_session.id) is None
    assert found(runtime_session_id=None) is None
    assert found(tool_name="Write") is None
    assert found(managed_agent_id=_other_agent.id) is None
    assert (
        scope_grant_query(
            account_id=test_user.account_id,
            managed_agent_id=agent.id,
            runtime_session_id=session.id,
            tool_name="ask_user",
        )
        is None
    )

    always = crud_approval_scope_grant.create_grant(
        db_session,
        account_id=test_user.account_id,
        managed_agent_id=agent.id,
        tool_name="Bash",
        scope="always",
        runtime_session_id=session.id,
    )
    assert always.runtime_session_id is None
    assert found(runtime_session_id=other_session.id).id == always.id
    crud_approval_scope_grant.revoke(
        db_session,
        account_id=test_user.account_id,
        managed_agent_id=agent.id,
        grant_id=always.id,
    )
    assert found(runtime_session_id=other_session.id) is None


@pytest.mark.asyncio
async def test_service_auto_approves_covered_request() -> None:
    """A covering grant approves without review and is labelled as such."""
    from preloop.services.approval_service import ApprovalService

    service = ApprovalService(AsyncMock(), "https://app.example.com")
    grant = MagicMock(id=uuid4(), scope="always")
    request = MagicMock(id=uuid4(), account_id=uuid4())
    service._auto_approve_without_review = AsyncMock(return_value="approved-row")
    with patch(
        "preloop.services.approval_service.find_scope_grant_async",
        AsyncMock(return_value=grant),
    ):
        result = await service._auto_approve_via_scope_grant(
            request, managed_agent_id=uuid4(), runtime_session_id=None, tool_name="Bash"
        )
    assert result == "approved-row"
    kwargs = service._auto_approve_without_review.await_args.kwargs
    assert kwargs["reason_code"] == AutoApprovedReason.APPROVAL_SCOPE

    with patch(
        "preloop.services.approval_service.find_scope_grant_async",
        AsyncMock(return_value=None),
    ):
        assert (
            await service._auto_approve_via_scope_grant(
                request,
                managed_agent_id=uuid4(),
                runtime_session_id=None,
                tool_name="Bash",
            )
            is None
        )


ARGUMENT_RULES = [
    "args.command.contains('rm -rf')",
    "!sql.strict_read_only",
    "sql.writes",
    "!code.writes",
    '!(sql["read_only"])',
    "false || (code.read_only)",
]


@pytest.mark.parametrize("expression", ARGUMENT_RULES)
def test_scope_refused_for_a_request_raised_by_an_argument_rule(
    expression: str, client: TestClient, db_session: Any, test_user: Any, service: Any
) -> None:
    """A rule on the arguments must not become a tool-wide remembered grant."""
    agent, session = _agent_and_session(db_session, test_user)
    row = _pending(db_session, test_user, agent=agent, session=session)
    row.rule_context = {
        "source": "approval_rule",
        "expression": expression,
    }
    db_session.commit()
    _approve_returns(row, service)
    for scope in ("session", "always"):
        response = client.post(
            f"/api/v1/approval-requests/{row.id}/approve", json={"scope": scope}
        )
        assert response.status_code == 400, response.text
    service.approve_request.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("expression", ARGUMENT_RULES)
async def test_grant_is_not_applied_to_a_request_raised_by_an_argument_rule(
    expression: str,
) -> None:
    """A tool-wide grant never waves through a call an argument rule flagged."""
    from preloop.services.approval_service import ApprovalService

    service = ApprovalService(AsyncMock(), "https://app.example.com")
    request = MagicMock(
        id=uuid4(),
        account_id=uuid4(),
        rule_context={"expression": expression},
    )
    lookup = AsyncMock(return_value=MagicMock(id=uuid4(), scope="always"))
    with patch("preloop.services.approval_service.find_scope_grant_async", lookup):
        result = await service._auto_approve_via_scope_grant(
            request, managed_agent_id=uuid4(), runtime_session_id=None, tool_name="Bash"
        )
    assert result is None
    lookup.assert_not_awaited()


def test_asked_by_argument_rule() -> None:
    from preloop.services.approval_rule_context import asked_by_argument_rule

    assert asked_by_argument_rule({"referenced_args": ["command"]})
    assert asked_by_argument_rule({"expression": "args.path.startsWith('/etc')"})
    assert not asked_by_argument_rule({"expression": "true"})
    assert not asked_by_argument_rule({"expression": "tool.name == 'Bash'"})
    assert not asked_by_argument_rule(None)


@pytest.mark.asyncio
async def test_every_call_refuses_grant_creation_and_reuse() -> None:
    """A whole-tool rule can require one fresh approval per call."""
    from fastapi import HTTPException
    from preloop.api.endpoints.approval_requests import _require_scopable
    from preloop.services.approval_service import ApprovalService

    request = MagicMock(
        rule_context={"expression": "true", "approval_behavior": "every_call"}
    )
    _require_scopable(request, "once")
    for scope in ("session", "always"):
        with pytest.raises(HTTPException) as error:
            _require_scopable(request, scope)
        assert error.value.status_code == 400
    service = ApprovalService(AsyncMock(), "https://app.example.com")
    with patch(
        "preloop.services.approval_service.find_scope_grant_async", AsyncMock()
    ) as lookup:
        assert (
            await service._auto_approve_via_scope_grant(
                request,
                managed_agent_id=uuid4(),
                runtime_session_id=uuid4(),
                tool_name="Bash",
            )
            is None
        )
        lookup.assert_not_awaited()
