"""Verify native MCP tracker authorization with mocked tracker operations."""

from collections.abc import Awaitable, Callable, Iterator
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy.orm import Session

from preloop.api.endpoints import mcp
from preloop.models.crud import crud_account, crud_project
from preloop.plugins import account_hooks
from preloop.utils import permissions


@pytest.fixture
def tracker_member(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """Authenticate a synthetic account member without a database or forge."""
    user = SimpleNamespace(id=uuid4(), account_id=uuid4(), is_active=True)
    db = Mock(spec=Session, is_active=True)
    db.in_transaction.return_value = False
    # No owner or reviewer shortcut. The member holds the requested grant so
    # the account authorizer can independently allow or deny it.
    db.query.return_value.filter.return_value.first.return_value = None
    db.scalar.return_value = True

    def get_db() -> Iterator[Session]:
        yield db

    monkeypatch.setattr(mcp, "get_db", get_db)
    monkeypatch.setattr(
        mcp,
        "get_http_request",
        lambda: SimpleNamespace(headers={"authorization": "Bearer test-token"}),
    )
    monkeypatch.setattr(
        mcp, "get_user_from_token_if_valid", AsyncMock(return_value=user)
    )
    return user


def set_permission_policy(
    monkeypatch: pytest.MonkeyPatch,
    user: SimpleNamespace,
    permission: str,
    allowed: bool | None,
) -> None:
    """Install a synthetic permission policy, or use the OSS default."""

    def authorize(
        context: account_hooks.AuthorizationContext, action: str, resource: object
    ) -> account_hooks.Decision:
        assert context.user is user
        assert action == permission
        assert resource is None
        return account_hooks.Decision("allow" if allowed else "deny")

    monkeypatch.setattr(
        account_hooks, "_authorizer", authorize if allowed is not None else None
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "allowed", [False, True, None], ids=["refused", "allowed", "oss"]
)
async def test_create_pull_request_requires_create_issues(
    monkeypatch: pytest.MonkeyPatch,
    tracker_member: SimpleNamespace,
    allowed: bool | None,
) -> None:
    """Check the role before resolving the project or calling the tracker."""
    set_permission_policy(monkeypatch, tracker_member, "create_issues", allowed)
    project_lookup = Mock(
        return_value=SimpleNamespace(organization_id="org", id="repo")
    )
    monkeypatch.setattr(crud_project, "get_by_slug_or_identifier", project_lookup)
    create = AsyncMock(
        return_value={"id": 7, "number": 7, "url": "https://example.com/pull/7"}
    )
    tracker = SimpleNamespace(tracker_type="github", create_pull_request=create)
    monkeypatch.setattr(mcp, "get_tracker_client", AsyncMock(return_value=tracker))

    request = dict(
        project="example/repo",
        title="Update docs",
        source_branch="docs",
        target_branch="main",
    )
    if allowed is False:
        with pytest.raises(HTTPException) as exc:
            await mcp.create_pull_request(**request)
        assert exc.value.status_code == 403
        project_lookup.assert_not_called()
        create.assert_not_awaited()
    else:
        result = await mcp.create_pull_request(**request)
        assert result.number == 7
        create.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "allowed", [False, True, None], ids=["refused", "allowed", "oss"]
)
@pytest.mark.parametrize(
    ("tool", "arguments", "permission"),
    [
        (mcp.get_issue, {"issue": "EXAMPLE-7"}, "view_issues"),
        (
            mcp.update_issue,
            {"issue": "EXAMPLE-7", "title": "Update docs"},
            "edit_issues",
        ),
        (mcp.add_comment, {"target": "EXAMPLE-7", "comment": "Thanks"}, "edit_issues"),
        (
            mcp.add_comment,
            {"target": "example/repo#7", "comment": "Thanks"},
            "edit_issues",
        ),
    ],
)
async def test_issue_tool_permission_before_lookup(
    monkeypatch: pytest.MonkeyPatch,
    tracker_member: SimpleNamespace,
    allowed: bool | None,
    tool: Callable[..., Awaitable[object]],
    arguments: dict[str, str],
    permission: str,
) -> None:
    """Check REST permission parity before the issue lookup or provider I/O."""
    set_permission_policy(monkeypatch, tracker_member, permission, allowed)
    lookup = AsyncMock(side_effect=mcp.IssueNotFoundError("Issue not found"))
    monkeypatch.setattr(mcp, "_find_or_sync_issue", lookup)
    monkeypatch.setattr(mcp, "_guard_delivery_report_write", Mock(return_value=None))
    monkeypatch.setattr(mcp, "_triage_execution_id", Mock(return_value=None))
    monkeypatch.setattr(mcp, "_azure_work_item_target", Mock(return_value=False))
    monkeypatch.setattr(
        mcp.crud_project, "list_by_repository_path", Mock(return_value=[object()])
    )

    with pytest.raises(HTTPException) as exc:
        await tool(**arguments)
    if allowed is False:
        assert exc.value.status_code == 403
        lookup.assert_not_awaited()
    else:
        assert exc.value.status_code == 404
        lookup.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("allowed", [False, True], ids=["refused", "allowed"])
async def test_triage_checks_edit_permission_with_rbac_disabled(
    monkeypatch: pytest.MonkeyPatch, tracker_member: SimpleNamespace, allowed: bool
) -> None:
    """Apply the REST write fallback when the installed role checker is disabled."""
    monkeypatch.setattr(permissions, "_plugin_require_permission", Mock())
    monkeypatch.setenv("DISABLE_RBAC", "true")
    monkeypatch.setattr(crud_account, "get", Mock(return_value=None))
    holds_permission = Mock(return_value=allowed)
    monkeypatch.setattr(permissions, "user_holds_permission", holds_permission)
    lookup = AsyncMock(side_effect=mcp.IssueNotFoundError("Issue not found"))
    monkeypatch.setattr(mcp, "_find_or_sync_issue", lookup)

    with pytest.raises(HTTPException) as exc:
        await mcp.update_issue(
            issue="EXAMPLE-7", expected_revision="test-revision", assessment="Summary"
        )

    holds_permission.assert_called_once()
    assert holds_permission.call_args.args[1:] == (tracker_member, "edit_issues")
    if allowed:
        assert exc.value.status_code == 404
        lookup.assert_awaited_once()
    else:
        assert exc.value.status_code == 403
        lookup.assert_not_awaited()


@pytest.mark.asyncio
async def test_explicit_pull_request_comment_uses_pull_request_route(
    monkeypatch: pytest.MonkeyPatch, tracker_member: SimpleNamespace
) -> None:
    """Route an explicit pull request URL without applying the issue comment grant."""
    authorize = Mock(return_value=account_hooks.Decision("deny"))
    monkeypatch.setattr(account_hooks, "_authorizer", authorize)
    monkeypatch.setattr(
        mcp.crud_project,
        "get_by_slug_or_identifier",
        Mock(return_value=SimpleNamespace(organization_id="org", id="repo")),
    )
    add_comment = AsyncMock(return_value=SimpleNamespace(id=12))
    tracker = SimpleNamespace(tracker_type="github", add_comment=add_comment)
    monkeypatch.setattr(mcp, "get_tracker_client", AsyncMock(return_value=tracker))

    result = await mcp.add_comment("https://github.com/example/repo/pull/7", "Thanks")

    assert result.comment_id == "12"
    add_comment.assert_awaited_once_with("7", "Thanks")
    authorize.assert_not_called()
