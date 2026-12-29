"""Browser sign-ins (OAuth) can call the native MCP tools they can list."""

import json
import time
from collections.abc import Awaitable, Callable, Iterator
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from preloop.api.endpoints import issues as issues_api
from preloop.api.endpoints import mcp
from preloop.models import models
from preloop.models.crud import (
    crud_api_key,
    crud_issue,
    crud_organization,
    crud_project,
    crud_user,
)
from preloop.models.crud.oauth_mcp_token import crud_oauth_mcp_access_token
from preloop.models.db import session as db_session_module
from preloop.plugins import account_hooks
from preloop.services import dynamic_fastmcp, mcp_client_usage, mcp_http

UNKNOWN_ISSUE = "example/absent#7"
UNKNOWN_PULL = "https://github.com/example/absent/pull/7"

TOOL_CALLS: list[tuple[Callable[..., Awaitable[Any]], dict[str, Any]]] = [
    (mcp.get_issue, {"issue": UNKNOWN_ISSUE}),
    (
        mcp.create_issue,
        {"project": "example/absent", "title": "Example", "description": "Example"},
    ),
    (mcp.update_issue, {"issue": UNKNOWN_ISSUE, "title": "Example"}),
    (mcp.search_issues, {"query": "example"}),
    (mcp.estimate_compliance, {"issues": [UNKNOWN_ISSUE]}),
    (mcp.improve_compliance, {"issues": [UNKNOWN_ISSUE]}),
    (mcp.add_comment, {"target": UNKNOWN_ISSUE, "comment": "Example"}),
    (
        mcp.update_comment,
        {"target": UNKNOWN_PULL, "comment_id": "7", "body": "Example"},
    ),
    (mcp.get_pull_request, {"pull_request": UNKNOWN_PULL}),
    (mcp.update_pull_request, {"pull_request": UNKNOWN_PULL, "title": "Example"}),
    (
        mcp.create_pull_request,
        {
            "project": "example/absent",
            "title": "Example",
            "source_branch": "topic",
            "target_branch": "main",
        },
    ),
]


def sign_in(db: Session, user: models.User, **overrides: Any) -> str:
    """Store the access token a browser sign-in would have issued."""
    token = uuid4().hex
    crud_oauth_mcp_access_token.create(
        db,
        **{
            "token": token,
            "client_id": "example-client",
            "user_id": user.id,
            "account_id": user.account_id,
            "scopes": [],
            "auth_generation": user.auth_generation or 0,
            "expires_at": int(time.time()) + 600,
            **overrides,
        },
    )
    return token


def add_issue(db: Session, tracker: models.Tracker) -> models.Issue:
    """Store one synced issue in the tracker's account."""
    organization = crud_organization.create(
        db,
        obj_in={
            "name": "example",
            "identifier": f"example-{uuid4().hex}",
            "tracker_id": tracker.id,
            "is_active": True,
        },
    )
    project = crud_project.create(
        db,
        obj_in={
            "name": "widgets",
            "identifier": "example/widgets",
            "slug": "example/widgets",
            "organization_id": organization.id,
            "is_active": True,
        },
    )
    issue = crud_issue.create(
        db,
        obj_in={
            "title": "Synced issue",
            "description": "Example",
            "status": "opened",
            "external_id": "7",
            "key": "example/widgets#7",
            "external_url": "https://github.com/example/widgets/issues/7",
            "project_id": project.id,
            "tracker_id": tracker.id,
            "meta_data": {},
        },
    )
    db.flush()
    return issue


@pytest.fixture
def present(
    db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> Callable[[str], None]:
    """Run tool handlers on the test session, as the bearer of a given token."""

    def get_db() -> Iterator[Session]:
        yield db_session

    def bearer(token: str) -> None:
        monkeypatch.setattr(
            mcp,
            "get_http_request",
            lambda: SimpleNamespace(headers={"authorization": f"Bearer {token}"}),
        )

    monkeypatch.setattr(mcp, "get_db", get_db)
    # The handler owns its session in production; here it borrows the fixture's.
    monkeypatch.setattr(db_session, "close", lambda: None)
    return bearer


async def refusal(token: str, present: Callable[[str], None]) -> tuple[int, str]:
    """Return how ``get_issue`` refuses this token."""
    present(token)
    with pytest.raises(HTTPException) as caught:
        await mcp.get_issue(UNKNOWN_ISSUE)
    return caught.value.status_code, str(caught.value.detail)


def test_oauth_sign_in_calls_tools_over_the_mcp_endpoint(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    test_tracker: models.Tracker,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The mounted transport and the handler must accept the same credential."""
    connection = db_session.connection()

    def factory() -> Session:
        """Share the test transaction while each layer owns its checkout."""
        return Session(bind=connection, join_transaction_mode="create_savepoint")

    def get_db() -> Iterator[Session]:
        with factory() as db:
            yield db

    for module in (mcp, mcp_http, dynamic_fastmcp):
        monkeypatch.setattr(module, "get_db", get_db)
    monkeypatch.setattr(db_session_module, "get_session_factory", lambda: factory)
    monkeypatch.setattr(mcp_client_usage, "get_session_factory", lambda: factory)
    monkeypatch.setattr(mcp_http, "record_client_use", lambda *a, **kw: None)
    monkeypatch.setattr(
        "preloop.services.audit.service.schedule_audit_write", lambda *a, **kw: None
    )
    monkeypatch.setattr(
        "preloop.services.policy_evaluator.evaluate_policy_async",
        AsyncMock(return_value=("allow", None, None)),
    )
    create = AsyncMock(
        return_value=SimpleNamespace(
            id="8",
            key="example/widgets#8",
            url="https://github.com/example/widgets/issues/8",
            title="New issue",
            description="Example",
            status=SimpleNamespace(id="opened", name="opened"),
            priority=None,
            assignee=None,
            labels=[],
            custom_fields={},
            created_at=datetime.now(UTC),
            updated_at=datetime.now(UTC),
        )
    )
    monkeypatch.setattr(
        issues_api,
        "get_tracker_client",
        AsyncMock(return_value=SimpleNamespace(create_issue=create)),
    )
    monkeypatch.setattr(
        mcp, "perform_search", AsyncMock(return_value=SimpleNamespace(results=[]))
    )
    issue = add_issue(db_session, test_tracker)
    token = sign_in(db_session, test_user)
    db_session.commit()

    def call(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        response = client.post(
            "/mcp/v1",
            headers={
                "Host": "localhost",
                "Authorization": f"Bearer {token}",
                "Accept": "application/json, text/event-stream",
                "MCP-Protocol-Version": "2025-11-25",
            },
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": name, "arguments": arguments},
            },
        )
        assert response.status_code == 200, response.text
        return next(
            json.loads(line[5:])["result"]
            for line in response.text.splitlines()
            if line.startswith("data:") and '"result"' in line
        )

    assert client.portal is not None
    with client.portal.wrap_async_context_manager(mcp_http.get_mcp_lifespan_manager()):
        read = call("get_issue", {"issue": issue.key})
        created = call(
            "create_issue",
            {
                "project": "example/widgets",
                "title": "New issue",
                "description": "Example",
            },
        )
    assert not read.get("isError"), read
    assert json.loads(read["content"][0]["text"])["title"] == "Synced issue"
    assert not created.get("isError"), created
    assert json.loads(created["content"][0]["text"])["status"] == "created"
    create.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("tool", "arguments"), TOOL_CALLS, ids=[tool.__name__ for tool, _ in TOOL_CALLS]
)
async def test_every_native_tool_accepts_an_oauth_sign_in(
    db_session: Session,
    test_user: models.User,
    present: Callable[[str], None],
    monkeypatch: pytest.MonkeyPatch,
    tool: Callable[..., Awaitable[Any]],
    arguments: dict[str, Any],
) -> None:
    """Each handler reaches its own lookup instead of refusing the caller."""
    monkeypatch.setattr(
        mcp, "perform_search", AsyncMock(return_value=SimpleNamespace(results=[]))
    )
    present(sign_in(db_session, test_user))
    try:
        await tool(**arguments)
    except HTTPException as exc:
        assert exc.status_code != 401, exc.detail


@pytest.mark.asyncio
async def test_bearer_scheme_is_case_insensitive_like_the_transport(
    db_session: Session,
    test_user: models.User,
    present: Callable[[str], None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The transport accepts ``bearer``, so the handler must too."""
    present("unused")
    token = sign_in(db_session, test_user)
    monkeypatch.setattr(
        mcp,
        "get_http_request",
        lambda: SimpleNamespace(headers={"authorization": f"bearer {token}"}),
    )
    with pytest.raises(HTTPException) as caught:
        await mcp.get_issue(UNKNOWN_ISSUE)
    assert caught.value.status_code == 404


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "ended", ["revoked", "expired", "signed_out", "deactivated", "unknown"]
)
async def test_ended_oauth_sign_in_is_refused(
    db_session: Session,
    test_user: models.User,
    present: Callable[[str], None],
    ended: str,
) -> None:
    """A tool call re-checks the grant, not only that the token exists."""
    token = sign_in(db_session, test_user)
    assert (await refusal(token, present))[0] == 404
    row = crud_oauth_mcp_access_token.get_by_token(db_session, token=token)
    assert row is not None
    if ended == "revoked":
        crud_oauth_mcp_access_token.revoke(db_session, obj=row)
    elif ended == "expired":
        row.expires_at = int(time.time()) - 1
    elif ended == "signed_out":
        crud_user.bump_auth_generation(db_session, user_id=test_user.id)
        db_session.expire_all()
    elif ended == "deactivated":
        test_user.is_active = False
    else:
        token = uuid4().hex
    db_session.flush()
    assert await refusal(token, present) == (401, "Not authenticated")


@pytest.mark.asyncio
async def test_refused_machine_key_never_becomes_an_oauth_caller(
    db_session: Session, test_user: models.User, present: Callable[[str], None]
) -> None:
    """A machine key keeps its own namespace even beside a matching grant."""
    _, secret = crud_api_key.create_runtime_key(
        db_session,
        name="Machine key",
        account_id=test_user.account_id,
        user_id=test_user.id,
        restricted_runtime=True,
    )
    sign_in(db_session, test_user, token=secret)
    assert await refusal(secret, present) == (401, "Not authenticated")


@pytest.mark.asyncio
async def test_oauth_caller_keeps_their_own_permissions(
    db_session: Session,
    test_user: models.User,
    present: Callable[[str], None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Signing in through the browser grants nothing the member lacks."""
    checked: list[tuple[Any, str]] = []

    def deny(
        context: account_hooks.AuthorizationContext, action: str, resource: object
    ) -> account_hooks.Decision:
        checked.append((context.user.id, action))
        return account_hooks.Decision("deny")

    monkeypatch.setattr(account_hooks, "_authorizer", deny)
    present(sign_in(db_session, test_user))
    with pytest.raises(HTTPException) as caught:
        await mcp.create_issue(
            project="example/absent", title="Example", description="Example"
        )
    assert caught.value.status_code == 403
    assert checked == [(test_user.id, "create_issues")]


@pytest.mark.asyncio
async def test_oauth_caller_cannot_read_another_accounts_issue(
    db_session: Session,
    test_tracker: models.Tracker,
    test_viewer_user: models.User,
    present: Callable[[str], None],
) -> None:
    """The account comes from the grant, never from the arguments."""
    issue = add_issue(db_session, test_tracker)
    present(sign_in(db_session, test_viewer_user))
    for reference in (str(issue.id), issue.key):
        with pytest.raises(HTTPException) as caught:
            await mcp.get_issue(reference)
        assert caught.value.status_code == 404
