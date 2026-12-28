"""Tracker tools called with an agent's own credential while roles are enforced.

The role checks in ``preloop.api.endpoints.mcp`` are bound when the module is
imported, so core CI, which has no RBAC plugin, never enforces them. These
tests load a second copy of the module with a role plugin active. The plugin
decides with the real resolver against real role rows. When the RBAC plugin is
installed, that plugin is used instead of the stand-in.
"""

import functools
import importlib.util
import sys
from collections.abc import Awaitable, Callable, Iterator
from datetime import UTC, datetime
from types import ModuleType, SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, Mock
from uuid import UUID, uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy.orm import Session

from preloop.api import common
from preloop.api.endpoints import issues, mcp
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
from preloop.schemas.issue import IssueCreate
from preloop.schemas.tracker_models import Issue as TrackerIssue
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


def _fresh_copy(module: ModuleType, name: str) -> ModuleType:
    """Execute a second copy of ``module`` so its decorators bind again."""
    assert module.__file__
    spec = importlib.util.spec_from_file_location(name, module.__file__)
    assert spec and spec.loader
    copy = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(copy)
    return copy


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
    # The tools import the REST issue handlers, whose role checks bind the same way.
    monkeypatch.setitem(
        sys.modules, issues.__name__, _fresh_copy(issues, "role_enforced_issues")
    )
    module = _fresh_copy(mcp, "role_enforced_mcp")

    def get_db() -> Iterator[Session]:
        yield db_session

    monkeypatch.setattr(module, "get_db", get_db)
    return module


@pytest.fixture
def role_issues(role_mcp: ModuleType) -> ModuleType:
    """The REST issue handlers behind ``role_mcp``."""
    return sys.modules[issues.__name__]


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


def _principal(
    db: Session, agent: models.ManagedAgent, token: str
) -> managed_agent_auth.ManagedAgentPrincipal:
    """The caller that ``token`` resolves to."""
    key = crud_api_key.get_by_key(db, key=token)
    assert key
    principal = managed_agent_auth.authenticate(
        db, account_id=agent.account_id, key_id=key.id, agent_id=agent.id
    )
    assert principal
    return principal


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


def _session_token(db: Session, person: models.User) -> str:
    """The token of an agent session that acts for a person."""
    agent, _ = _agent_token(db, person, ())
    now = datetime.now(UTC)
    session = models.RuntimeSession(
        account_id=person.account_id,
        session_source_type="custom",
        session_source_id=str(uuid4()),
        runtime_principal_type=agent.session_source_type,
        runtime_principal_id=agent.session_source_id,
        started_at=now,
        last_activity_at=now,
    )
    db.add(session)
    db.flush()
    _, token = crud_api_key.create_runtime_key(
        db,
        account_id=person.account_id,
        user_id=person.id,
        name="Example session",
        context_data={"runtime_session_id": str(session.id)},
    )
    return token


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
    db.add(
        models.TrackerScopeRule(
            tracker_id=tracker.id,
            scope_type="ORGANIZATION",
            rule_type="INCLUDE",
            identifier=organization.identifier,
        )
    )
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


TRIAGE = {"issue": "EXAMPLE-7", "expected_revision": "r", "assessment": "Summary"}
CREATE = {"project": "example/repo", "title": "Update docs", "description": "Text"}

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
    pytest.param("create_issue", CREATE, "create_issues", id="create_issue"),
    pytest.param("update_issue", TRIAGE, "edit_issues", id="triage"),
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
    for crud in (crud_project, module.crud_project):
        monkeypatch.setattr(crud, "get_by_slug_or_identifier", project_lookup)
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
@pytest.mark.parametrize("credential", ["personal-key", "session-token"])
@pytest.mark.parametrize("granted", [False, True], ids=["no-role", "role"])
@pytest.mark.parametrize(("tool", "arguments", "permission"), CASES)
async def test_person_still_needs_the_role(
    monkeypatch: pytest.MonkeyPatch,
    db_session: Session,
    test_user: models.User,
    role_mcp: ModuleType,
    tool: str,
    arguments: dict[str, str],
    permission: str,
    granted: bool,
    credential: str,
) -> None:
    """A person acting through a key or session has their own permissions."""
    member, token = _person(db_session, test_user.account_id)
    if credential == "session-token":
        token = _session_token(db_session, member)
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
    for tool in ("update_issue", "add_comment", "create_pull_request", "create_issue"):
        assert not surface.allows(None, tool)


@pytest.mark.asyncio
@pytest.mark.parametrize(("tool", "arguments", "permission"), CASES)
async def test_suspended_agent_is_refused(
    monkeypatch: pytest.MonkeyPatch,
    db_session: Session,
    test_user: models.User,
    role_mcp: ModuleType,
    tool: str,
    arguments: dict[str, str],
    permission: str,
) -> None:
    """The exemption needs a live credential, not only the shape of one."""
    agent, token = _agent_token(db_session, test_user, (tool,))
    agent.lifecycle_state = "suspended"
    db_session.commit()
    _call_as(monkeypatch, role_mcp, token)

    error, reached = await _reaches_lookup(monkeypatch, role_mcp, tool, arguments)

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


class _GitHub:
    """A GitHub client for one repository that records the writes it receives."""

    tracker_type = "github"
    connection_details = {"owner": "example", "repo": "repo"}

    def __init__(self) -> None:
        self.writes: list[tuple[str, str, dict[str, Any]]] = []
        self.content = {"title": "Example issue", "body": "Original text"}
        self.catalogue: list[dict[str, Any]] = []
        self.labels: list[dict[str, str]] = []

    async def create_issue(self, project: str, issue: Any) -> TrackerIssue:
        """Record a new issue and answer as the provider does."""
        self.writes.append(("CREATE", project, {"title": issue.title}))
        now = datetime.now(UTC)
        return TrackerIssue.model_validate(
            {
                "id": uuid4().hex,
                "key": f"{project}#8",
                "title": issue.title,
                "description": issue.description,
                "status": {"id": "open", "name": "open", "category": "todo"},
                "url": f"https://github.com/{project}/issues/8",
                "api_url": f"https://api.github.com/repos/{project}/issues/8",
                "tracker_type": "github",
                "project_key": project,
                "created_at": now,
                "updated_at": now,
            }
        )

    async def _request(
        self,
        method: str,
        path: str,
        data: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
    ) -> Any:
        """Serve the triage reads and apply its writes."""
        data = data or {}
        if method != "GET":
            self.writes.append((method, path, data))
        if path == "/repos/example/repo/labels":
            if method == "POST":
                self.catalogue.append(data)
            return self.catalogue
        if path.endswith("/issues/7/labels"):
            self.labels += [{"name": name} for name in data["labels"]]
            return self.labels
        if method == "PATCH":
            self.content.update(data)
        return {
            **self.content,
            "number": 7,
            "state": "open",
            "html_url": "https://github.com/example/repo/issues/7",
            "updated_at": "2026-01-02T03:04:05Z",
            "labels": self.labels,
        }


@pytest.fixture
def github(monkeypatch: pytest.MonkeyPatch) -> _GitHub:
    """Replace the provider client; project and account checks stay real."""
    client = _GitHub()
    monkeypatch.setattr(common, "create_tracker_client", AsyncMock(return_value=client))
    return client


@pytest.mark.asyncio
async def test_agent_creates_an_issue(
    monkeypatch: pytest.MonkeyPatch,
    db_session: Session,
    test_user: models.User,
    role_mcp: ModuleType,
    github: _GitHub,
) -> None:
    """The write reaches the tracker and the new issue is stored."""
    project = _issue(db_session, test_user.account_id).project.identifier
    _, token = _agent_token(db_session, test_user, ("create_issue",))
    _call_as(monkeypatch, role_mcp, token)

    created = await role_mcp.create_issue(**{**CREATE, "project": project})

    assert created.status == "created"
    assert github.writes == [("CREATE", project, {"title": "Update docs"})]
    stored = db_session.get(models.Issue, UUID(str(created.issue_id)))
    assert stored and stored.key == f"{project}#8"


@pytest.mark.asyncio
async def test_agent_applies_a_triage_assessment(
    monkeypatch: pytest.MonkeyPatch,
    db_session: Session,
    test_user: models.User,
    role_mcp: ModuleType,
    github: _GitHub,
) -> None:
    """An agent reads a revision and writes its assessment against it."""
    key = _issue(db_session, test_user.account_id).key
    _, token = _agent_token(db_session, test_user, ("get_issue", "update_issue"))
    _call_as(monkeypatch, role_mcp, token)
    revision = (await role_mcp.get_issue(key, include=["revision"])).expected_revision

    receipt = await role_mcp.update_issue(
        key,
        expected_revision=revision,
        assessment="Small and clear.",
        complexity_label="complexity:low",
    )

    assert (receipt.status, receipt.cache_updated) == ("updated", True), receipt.reason
    assert ("PATCH", "/repos/example/repo/issues/7") in [
        (method, path) for method, path, _ in github.writes
    ]
    assert github.content["body"].startswith("Original text")
    assert "Small and clear." in github.content["body"]
    assert github.labels == [{"name": "complexity:low"}]


@pytest.mark.asyncio
async def test_agent_writes_to_its_own_account_only(
    monkeypatch: pytest.MonkeyPatch,
    db_session: Session,
    test_user: models.User,
    role_mcp: ModuleType,
    github: _GitHub,
) -> None:
    """Another account's project and issue do not exist for the agent."""
    other = crud_account.create(
        db_session, obj_in={"organization_name": "Other", "is_active": True}
    )
    foreign = _issue(db_session, other.id)
    calls = [
        ("create_issue", {**CREATE, "project": foreign.project.identifier}),
        ("update_issue", {**TRIAGE, "issue": str(foreign.id)}),
    ]
    _, token = _agent_token(db_session, test_user, ("create_issue", "update_issue"))
    _call_as(monkeypatch, role_mcp, token)

    for tool, arguments in calls:
        with pytest.raises(HTTPException) as exc:
            await getattr(role_mcp, tool)(**arguments)
        assert exc.value.status_code == 404
    assert github.writes == []


@pytest.mark.asyncio
@pytest.mark.parametrize("caller", ["agent", "no-role", "role"])
async def test_rest_create_issue_still_needs_the_role(
    monkeypatch: pytest.MonkeyPatch,
    db_session: Session,
    test_user: models.User,
    role_issues: ModuleType,
    github: _GitHub,
    caller: str,
) -> None:
    """The REST route is not behind a tool selection, so everyone needs the role."""
    project = _issue(db_session, test_user.account_id).project.identifier
    account = crud_account.get(db_session, id=test_user.account_id)
    assert account
    account.primary_user_id = test_user.id
    user: Any
    if caller == "agent":
        user = _principal(
            db_session, *_agent_token(db_session, test_user, ("create_issue",))
        )
    else:
        user, _ = _person(db_session, test_user.account_id)
    if caller == "role":
        grant_permission(db_session, user, "create_issues")
        db_session.commit()

    async def create() -> Any:
        return await role_issues.create_issue(
            issue=IssueCreate.model_validate({**CREATE, "project": project}),
            db=db_session,
            current_user=user,
        )

    if caller == "role":
        assert (await create()).key == f"{project}#8"
        assert len(github.writes) == 1
        return
    for disabled in ("false", "true"):
        monkeypatch.setenv("DISABLE_RBAC", disabled)
        with pytest.raises(HTTPException) as exc:
            await create()
        assert exc.value.status_code == 403
        assert exc.value.detail == ("Insufficient permissions. Required: create_issues")
    assert github.writes == []


@pytest.mark.asyncio
@pytest.mark.parametrize("agent", [True, False], ids=["agent", "person"])
@pytest.mark.parametrize(("tool", "arguments", "permission"), CASES[1:])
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
    principal = _principal(db_session, agent, token)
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
