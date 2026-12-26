"""Tracker tools called with an agent's own credential while roles are enforced.

The role checks in ``preloop.api.endpoints.mcp`` are bound when the module is
imported, so core CI, which has no RBAC plugin, never enforces them. These
tests load a second copy of the module with a role plugin active. The plugin
decides with the real resolver against real role rows. When the RBAC plugin is
installed, that plugin is used instead of the stand-in.
"""

import functools
import importlib.util
from collections.abc import Awaitable, Callable, Iterator
from datetime import UTC, datetime
from types import ModuleType, SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, Mock
from uuid import UUID, uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy.orm import Session

from preloop.api.endpoints import mcp
from preloop.api.loop_safety import run_db_off_loop
from preloop.config import settings
from preloop.models import models
from preloop.models.crud import (
    crud_account,
    crud_api_key,
    crud_managed_agent_credential,
    crud_project,
    crud_user,
    managed_agent_auth,
    tool_sets,
)
from preloop.plugins import account_hooks
from preloop.utils import permissions
from tests.permission_helpers import grant_permission

Tool = Callable[..., Awaitable[Any]]


def _role_plugin(permission_name: str) -> Callable[[Tool], Tool]:
    """Stand in for the RBAC plugin: refuse callers whose roles lack a grant."""

    def decorate(func: Tool) -> Tool:
        @functools.wraps(func)
        async def enforce(*args: Any, **kwargs: Any) -> Any:
            held = not permissions._rbac_checks_enabled() or await run_db_off_loop(
                lambda: permissions.user_holds_permission(
                    kwargs["db"], kwargs["current_user"], permission_name
                )
            )
            if not held:
                raise HTTPException(
                    403, f"Insufficient permissions. Required: {permission_name}"
                )
            return await func(*args, **kwargs)

        return enforce

    return decorate


@pytest.fixture
def role_mcp(monkeypatch: pytest.MonkeyPatch, db_session: Session) -> ModuleType:
    """The MCP tools as they are built when a role plugin is installed."""
    monkeypatch.setenv("DISABLE_RBAC", "false")
    monkeypatch.setattr(settings, "disable_rbac", False)
    monkeypatch.setattr(account_hooks, "_authorizer", None)
    monkeypatch.setattr(
        permissions,
        "_plugin_require_permission",
        permissions._plugin_require_permission or _role_plugin,
    )
    spec = importlib.util.spec_from_file_location("role_enforced_mcp", mcp.__file__)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    def get_db() -> Iterator[Session]:
        yield db_session

    monkeypatch.setattr(module, "get_db", get_db)
    return module


def _call_as(monkeypatch: pytest.MonkeyPatch, module: ModuleType, token: str) -> None:
    """Present ``token`` as the bearer credential of the tool call."""
    request = SimpleNamespace(headers={"authorization": f"Bearer {token}"})
    monkeypatch.setattr(module, "get_http_request", lambda: request)


def _agent_token(
    db: Session, owner: models.User, tools: tuple[str, ...]
) -> tuple[models.ManagedAgent, str]:
    """An active agent whose own credential is bound to a selection of tools."""
    selection = models.ToolSet(
        account_id=owner.account_id,
        created_by=owner.id,
        name="Issue tools",
        slug=f"issues-{uuid4().hex[:8]}",
        include_builtins=False,
        members=[models.ToolSetMember(tool_name=name) for name in tools],
    )
    db.add(selection)
    db.flush()
    now = datetime.now(UTC)
    agent = models.ManagedAgent(
        account_id=owner.account_id,
        owner_user_id=owner.id,
        agent_kind="custom",
        session_source_type="custom",
        session_source_id=str(uuid4()),
        display_name="Example agent",
        lifecycle_state="active",
        lifecycle_updated_at=now,
        last_seen_at=now,
        tool_set_id=selection.id,
    )
    db.add(agent)
    db.flush()
    key, token = crud_api_key.create_runtime_key(
        db,
        account_id=owner.account_id,
        user_id=owner.id,
        name="Example agent key",
        scopes=["mcp:read", "mcp:write"],
        context_data={
            "managed_agent_id": str(agent.id),
            "credential_kind": "managed_agent_durable",
        },
    )
    key.tool_set_id = selection.id
    crud_managed_agent_credential.create_for_agent(
        db,
        account_id=owner.account_id,
        agent_id=agent.id,
        api_key_id=key.id,
        created_by_user_id=owner.id,
        name="Example credential",
        scopes=key.scopes,
    )
    db.commit()
    return agent, token


def _person(db: Session, account_id: UUID) -> tuple[models.User, str]:
    """An active member with no role, and their personal API key."""
    name = f"member-{uuid4().hex[:8]}"
    user = crud_user.create(
        db,
        obj_in={
            "account_id": account_id,
            "username": name,
            "email": f"{name}@example.com",
            "is_active": True,
            "email_verified": True,
        },
    )
    db.flush()
    _, token = crud_api_key.issue(
        db,
        obj_in={
            "account_id": account_id,
            "user_id": user.id,
            "name": "Personal",
            "is_active": True,
            "scopes": [],
        },
    )
    db.commit()
    return user, token


def _issue(db: Session, account_id: UUID) -> models.Issue:
    """A stored issue of one account, readable without a tracker call."""
    suffix = uuid4().hex[:8]
    tracker = models.Tracker(
        account_id=account_id,
        name="Example tracker",
        tracker_type="github",
        api_key="synthetic",
        is_active=True,
    )
    db.add(tracker)
    db.flush()
    organization = models.Organization(
        name="example", identifier=f"example-{suffix}", tracker_id=tracker.id
    )
    db.add(organization)
    db.flush()
    project = models.Project(
        name="repo",
        identifier=f"example/repo-{suffix}",
        slug=f"example/repo-{suffix}",
        organization_id=organization.id,
    )
    db.add(project)
    db.flush()
    issue = models.Issue(
        project_id=project.id,
        tracker_id=tracker.id,
        title="Example issue",
        external_id=suffix,
        key=f"example/repo-{suffix}#7",
        external_url=f"https://github.com/example/repo-{suffix}/issues/7",
    )
    db.add(issue)
    db.commit()
    return issue


CASES = [
    pytest.param("get_issue", {"issue": "EXAMPLE-7"}, "view_issues", id="get_issue"),
    pytest.param(
        "update_issue",
        {"issue": "EXAMPLE-7", "title": "Update docs"},
        "edit_issues",
        id="update_issue",
    ),
    pytest.param(
        "add_comment",
        {"target": "EXAMPLE-7", "comment": "Thanks"},
        "edit_issues",
        id="add_comment",
    ),
    pytest.param(
        "add_comment",
        {"target": "example/repo#7", "comment": "Thanks"},
        "edit_issues",
        id="add_comment-qualified",
    ),
    pytest.param(
        "create_pull_request",
        {
            "project": "example/repo",
            "title": "Update docs",
            "source_branch": "docs",
            "target_branch": "main",
        },
        "create_issues",
        id="create_pull_request",
    ),
]


async def _reaches_lookup(
    monkeypatch: pytest.MonkeyPatch,
    module: ModuleType,
    tool: str,
    arguments: dict[str, str],
) -> tuple[HTTPException, bool]:
    """Call a tool whose lookup finds nothing; report whether it was reached."""
    issue_lookup = AsyncMock(side_effect=module.IssueNotFoundError("Issue not found"))
    monkeypatch.setattr(module, "_find_or_sync_issue", issue_lookup)
    monkeypatch.setattr(
        module.crud_project, "list_by_repository_path", Mock(return_value=[object()])
    )
    project_lookup = Mock(return_value=None)
    # The pull request tool imports the shared instance inside the function.
    monkeypatch.setattr(crud_project, "get_by_slug_or_identifier", project_lookup)
    with pytest.raises(HTTPException) as exc:
        await getattr(module, tool)(**arguments)
    return exc.value, bool(issue_lookup.await_count or project_lookup.call_count)


@pytest.mark.asyncio
@pytest.mark.parametrize(("tool", "arguments", "permission"), CASES)
async def test_agent_credential_is_not_asked_for_a_role(
    monkeypatch: pytest.MonkeyPatch,
    db_session: Session,
    test_user: models.User,
    role_mcp: ModuleType,
    tool: str,
    arguments: dict[str, str],
    permission: str,
) -> None:
    """An agent holds no role; its selection has already allowed the call."""
    _, token = _agent_token(db_session, test_user, (tool,))
    _call_as(monkeypatch, role_mcp, token)

    error, reached = await _reaches_lookup(monkeypatch, role_mcp, tool, arguments)

    assert (error.status_code, reached) == (404, True), error.detail


@pytest.mark.asyncio
@pytest.mark.parametrize("granted", [False, True], ids=["no-role", "role"])
@pytest.mark.parametrize(("tool", "arguments", "permission"), CASES)
async def test_personal_key_still_needs_the_role(
    monkeypatch: pytest.MonkeyPatch,
    db_session: Session,
    test_user: models.User,
    role_mcp: ModuleType,
    tool: str,
    arguments: dict[str, str],
    permission: str,
    granted: bool,
) -> None:
    """A person acting through an API key has exactly their own permissions."""
    member, token = _person(db_session, test_user.account_id)
    if granted:
        grant_permission(db_session, member, permission)
        db_session.commit()
    _call_as(monkeypatch, role_mcp, token)

    error, reached = await _reaches_lookup(monkeypatch, role_mcp, tool, arguments)

    if granted:
        assert (error.status_code, reached) == (404, True), error.detail
    else:
        assert (error.status_code, reached) == (403, False)
        assert error.detail == f"Insufficient permissions. Required: {permission}"


@pytest.mark.asyncio
async def test_agent_reads_its_own_account_only(
    monkeypatch: pytest.MonkeyPatch,
    db_session: Session,
    test_user: models.User,
    role_mcp: ModuleType,
) -> None:
    """The credential reads its account's issue and cannot see another's."""
    other = crud_account.create(
        db_session, obj_in={"organization_name": "Other", "is_active": True}
    )
    own = _issue(db_session, test_user.account_id).key
    foreign = _issue(db_session, other.id)
    references = (foreign.key, str(foreign.id), foreign.external_url)
    _, token = _agent_token(db_session, test_user, ("get_issue",))
    _call_as(monkeypatch, role_mcp, token)

    tracker = AsyncMock(side_effect=AssertionError("unexpected tracker call"))
    monkeypatch.setattr(role_mcp, "get_tracker_client", tracker)

    assert (await role_mcp.get_issue(own)).title == "Example issue"
    for reference in references:
        with pytest.raises(HTTPException) as exc:
            await role_mcp.get_issue(reference)
        assert exc.value.status_code == 404


def test_selection_stays_the_ceiling(
    db_session: Session, test_user: models.User
) -> None:
    """Skipping the role check does not add tools to an agent's selection."""
    agent, _ = _agent_token(db_session, test_user, ("get_issue",))
    selection = db_session.get(models.ToolSet, agent.tool_set_id)
    assert selection
    surface = tool_sets.resolve(
        db_session,
        test_user.account_id,
        selection.id,
        selection.slug,
        agent_id=str(agent.id),
    )
    assert surface is not None
    assert surface.allows(None, "get_issue")
    for tool in ("update_issue", "add_comment", "create_pull_request"):
        assert not surface.allows(None, tool)


@pytest.mark.asyncio
async def test_suspended_agent_is_refused(
    monkeypatch: pytest.MonkeyPatch,
    db_session: Session,
    test_user: models.User,
    role_mcp: ModuleType,
) -> None:
    """The exemption needs a live credential, not only the shape of one."""
    agent, token = _agent_token(db_session, test_user, ("get_issue",))
    agent.lifecycle_state = "suspended"
    db_session.commit()
    _call_as(monkeypatch, role_mcp, token)

    error, reached = await _reaches_lookup(
        monkeypatch, role_mcp, "get_issue", {"issue": "EXAMPLE-7"}
    )

    assert (error.status_code, reached) == (401, False)


@pytest.mark.asyncio
@pytest.mark.parametrize(("tool", "arguments", "permission"), CASES)
async def test_account_authorizer_still_decides_for_agents(
    monkeypatch: pytest.MonkeyPatch,
    db_session: Session,
    test_user: models.User,
    role_mcp: ModuleType,
    tool: str,
    arguments: dict[str, str],
    permission: str,
) -> None:
    """Only the role step is skipped; an account-level refusal still holds."""
    _, token = _agent_token(db_session, test_user, (tool,))
    _call_as(monkeypatch, role_mcp, token)
    authorize = Mock(return_value=account_hooks.Decision("deny"))
    monkeypatch.setattr(account_hooks, "_authorizer", authorize)

    error, reached = await _reaches_lookup(monkeypatch, role_mcp, tool, arguments)

    assert (error.status_code, reached) == (403, False)
    assert authorize.call_args.args[1] == permission


TRIAGE = {"issue": "EXAMPLE-7", "expected_revision": "r", "assessment": "Summary"}


@pytest.mark.asyncio
async def test_triage_write_keeps_asking_agents_for_the_role(
    monkeypatch: pytest.MonkeyPatch,
    db_session: Session,
    test_user: models.User,
    role_mcp: ModuleType,
) -> None:
    """The exemption does not reach the managed triage write."""
    _, token = _agent_token(db_session, test_user, ("update_issue",))
    _call_as(monkeypatch, role_mcp, token)

    error, reached = await _reaches_lookup(
        monkeypatch, role_mcp, "update_issue", TRIAGE
    )

    assert (error.status_code, reached) == (403, False)


@pytest.mark.asyncio
@pytest.mark.parametrize("agent", [True, False], ids=["agent", "person"])
@pytest.mark.parametrize(
    ("tool", "arguments", "permission"),
    [
        *CASES[1:],
        pytest.param("update_issue", TRIAGE, "edit_issues", id="triage"),
    ],
)
async def test_fallback_with_role_checks_disabled(
    monkeypatch: pytest.MonkeyPatch,
    db_session: Session,
    test_user: models.User,
    role_mcp: ModuleType,
    tool: str,
    arguments: dict[str, str],
    permission: str,
    agent: bool,
) -> None:
    """The fallback for a switched-off plugin draws the same line."""
    account = crud_account.get(db_session, id=test_user.account_id)
    assert account
    account.primary_user_id = test_user.id
    if agent:
        _, token = _agent_token(db_session, test_user, (tool,))
    else:
        _, token = _person(db_session, test_user.account_id)
    _call_as(monkeypatch, role_mcp, token)
    monkeypatch.setenv("DISABLE_RBAC", "true")

    error, reached = await _reaches_lookup(monkeypatch, role_mcp, tool, arguments)

    assert (error.status_code, reached) == ((404, True) if agent else (403, False))


@pytest.mark.parametrize("marked", [True, False])
def test_only_marked_handlers_skip_the_role(
    monkeypatch: pytest.MonkeyPatch,
    db_session: Session,
    test_user: models.User,
    marked: bool,
) -> None:
    """A handler that does not opt in keeps refusing agents, sync ones too."""
    agent, token = _agent_token(db_session, test_user, ("get_issue",))
    key = crud_api_key.get_by_key(db_session, key=token)
    assert key
    principal = managed_agent_auth.authenticate(
        db_session, account_id=test_user.account_id, key_id=key.id, agent_id=agent.id
    )
    monkeypatch.setenv("DISABLE_RBAC", "false")
    monkeypatch.setattr(settings, "disable_rbac", False)
    monkeypatch.setattr(account_hooks, "_authorizer", None)
    monkeypatch.setattr(permissions, "_plugin_require_permission", _role_plugin)

    @permissions.require_permission("view_issues", agents_use_selection=marked)
    def handler(*, db: Session, current_user: object) -> str:
        return "ran"

    if marked:
        assert handler(db=db_session, current_user=principal) == "ran"
    else:
        with pytest.raises(HTTPException) as exc:
            handler(db=db_session, current_user=principal)
        assert exc.value.status_code == 403
