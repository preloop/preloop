"""
Endpoints for handling MCP (Model Context Protocol) tool calls via HTTP.

This module provides a secure, scalable, and integrated way for MCP clients
to interact with the Preloop platform using FastMCP.
"""

import asyncio
import logging
import re
import uuid
from contextlib import ExitStack, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from functools import wraps
from typing import (
    Any,
    Optional,
    Dict,
    List,
    Literal,
    Awaitable,
    Callable,
    ParamSpec,
    TypeVar,
    Union,
)
from sqlalchemy.orm import Session
from urllib.parse import unquote, urlparse, urlunparse
from sqlalchemy.exc import SQLAlchemyError

from fastapi import HTTPException

from preloop.api.endpoints import mcp_azure_devops, mcp_bitbucket
from preloop.api.common import (
    get_tracker_client,
    load_compliance_prompts_config,
    project_scope_denial,
)

from preloop.api.endpoints.issues import (
    create_issue_unchecked as api_create_issue,
    extract_label_strings,
)
from preloop.api.loop_safety import run_db_off_loop
from preloop.api.endpoints.search import (
    perform_search,
    SearchResponse as ApiSearchResponse,
)
from preloop.api.endpoints.issue_compliance import (
    _calculate_issue_compliance,
    get_compliance_improvement_suggestion as api_get_compliance_suggestion,
)
from preloop.schemas.issue_triage import IssueTriageContext, IssueTriageResult
from preloop.utils.azure_devops_work_items import parse_work_item_url
from preloop.utils.issue_urls import parse_issue_url
from preloop.utils.permissions import ensure_permission_in_oss, require_permission
from preloop.schemas.issue import IssueCreate
from preloop.schemas.tracker_models import IssueUpdate
from preloop.schemas.mcp import (
    GetIssueResponse,
    CreateIssueResponse,
    UpdateIssueResponse,
    EstimateComplianceResponse,
    ImproveComplianceResponse,
    ProcessingMetadata,
    SuggestedUpdate,
    UpdateIssueRequest,
)
from preloop.tools.builtin_defs import GET_ISSUE_SCHEMA, PR_REFERENCE_FORMS

from preloop.services.duplicate_detection import DuplicateDetector
from preloop.services.mcp_oauth_grant import is_refused_machine_key, resolve_oauth_grant
from preloop.config import get_settings
from preloop.models import models
from preloop.models.crud import (
    CRUDIssue,
    CRUDProject,
    CRUDOrganization,
    CRUDIssueComplianceResult,
    crud_flow_execution,
    crud_tracker_scope_rule,
)
from preloop.models.db.session import get_db_session as get_db
from preloop.models.models.issue import Issue
from preloop.models.models.organization import Organization
from preloop.models.models.project import Project
from preloop.models.models.tracker import TrackerType
from preloop.models.models.issue_compliance_result import IssueComplianceResult
from preloop.api.auth.jwt import get_user_from_token_if_valid
from preloop.sync.exceptions import InvalidTrackerIdError, ReviewedCommitMovedError
from preloop.sync.trackers.utils import (
    require_commit_prefix,
    require_number,
    require_token,
)
from fastmcp.server.dependencies import get_http_request


logger = logging.getLogger(__name__)


_ToolParams = ParamSpec("_ToolParams")
_ToolResult = TypeVar("_ToolResult")


@dataclass
class _ToolDatabase:
    stack: ExitStack
    session: Session | None = None


_tool_db: ContextVar[_ToolDatabase | None] = ContextVar(
    "native_mcp_tool_db", default=None
)


_DATABASE_ERRORS: list[type[BaseException]] = [SQLAlchemyError]
try:
    import psycopg2

    _DATABASE_ERRORS.append(psycopg2.Error)
except ImportError:
    # psycopg2 is optional. SQLAlchemyError still classifies database failures.
    pass
try:
    import psycopg

    _DATABASE_ERRORS.append(psycopg.Error)
except ImportError:
    # psycopg v3 is optional. SQLAlchemyError still classifies database failures.
    pass
_DATABASE_ERROR_TYPES = tuple(_DATABASE_ERRORS)

DATABASE_ERROR_DETAIL = "database error, transaction rolled back, retry"


def _is_database_error(exc: BaseException) -> bool:
    """Identify database exception types through wrappers without guessing from text."""
    pending = [exc]
    seen: set[int] = set()
    while pending:
        current = pending.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))
        if isinstance(current, _DATABASE_ERROR_TYPES):
            return True
        for wrapped in (current.__cause__, current.__context__):
            if wrapped is not None:
                pending.append(wrapped)
    return False


def _rollback_tool_session(session: Session) -> bool:
    """Roll back a failed invocation, discarding its connection if recovery fails."""
    try:
        session.rollback()
        return True
    except Exception:
        logger.warning("Database session rollback failed after tool error")
        try:
            session.invalidate()
        except Exception:
            logger.warning("Database session invalidation failed")
        return False


def _database_error_detail(rolled_back: bool) -> str:
    """Do not claim a successful rollback when session recovery itself failed."""
    if rolled_back:
        return DATABASE_ERROR_DETAIL
    return (
        "database error, rollback failed; reconnect and check operation outcome "
        "before retrying"
    )


def _batch_error_detail(exc: Exception, db: Session, prefix: str) -> str:
    """Sanitize DB errors caught inside batch tools and recover before the next item."""
    if _is_database_error(exc):
        logger.error("Database error processing batch tool item")
        return _database_error_detail(_rollback_tool_session(db))
    detail = exc.detail if isinstance(exc, HTTPException) else str(exc)
    return f"{prefix}: {detail}"


def _with_tool_db(
    tool: Callable[_ToolParams, Awaitable[_ToolResult]],
) -> Callable[_ToolParams, Awaitable[_ToolResult]]:
    """Own the lazy database session for one native MCP tool invocation.

    These functions are called by FastMCP, not FastAPI's dependency runner.
    A bare ``next(get_db())`` does not keep the dependency generator alive;
    queries reopen the session after its finalizer and leak the new checkout.
    Scope ownership here guarantees cleanup on errors and cancellation too.

    Commit remaining work on success and roll back on errors. Earlier CRUD
    commits and external provider writes are outside this final transaction.
    Database exceptions are sanitized before returning them to agents.
    """

    @wraps(tool)
    async def wrapped(
        *args: _ToolParams.args, **kwargs: _ToolParams.kwargs
    ) -> _ToolResult:
        stack = ExitStack()
        scope = _ToolDatabase(stack)
        token = _tool_db.set(scope)
        try:
            result = await tool(*args, **kwargs)
            if scope.session is not None:
                if not scope.session.is_active:
                    # A handler may deliberately report a partial provider write
                    # after a cache flush fails. Preserve that result and recover.
                    _rollback_tool_session(scope.session)
                elif scope.session.in_transaction():
                    prev_expire = scope.session.expire_on_commit
                    scope.session.expire_on_commit = False
                    try:
                        scope.session.commit()
                    finally:
                        scope.session.expire_on_commit = prev_expire
            return result
        except BaseException as exc:
            rolled_back = True
            if scope.session is not None:
                rolled_back = _rollback_tool_session(scope.session)
            if isinstance(exc, asyncio.CancelledError):
                raise
            if _is_database_error(exc):
                logger.error("Database error executing tool %s", tool.__name__)
                raise HTTPException(
                    status_code=500,
                    detail=_database_error_detail(rolled_back),
                ) from None
            raise
        finally:
            _tool_db.reset(token)
            stack.close()

    return wrapped


def _get_tool_db() -> Session:
    """Return the session owned by the current native MCP invocation."""
    scope = _tool_db.get()
    if scope is None:
        raise RuntimeError("Native MCP database access requires a tool invocation")
    if scope.session is None:
        scope.session = scope.stack.enter_context(contextmanager(get_db)())
        scope.stack.callback(scope.session.close)
    return scope.session


def _extract_assignee_name(assignee_data: Any) -> Optional[str]:
    """Normalize tracker assignee metadata to a display name string."""
    if assignee_data is None:
        return None
    if isinstance(assignee_data, str):
        return assignee_data
    if isinstance(assignee_data, dict):
        return (
            assignee_data.get("name")
            or assignee_data.get("username")
            or assignee_data.get("title")
            or str(assignee_data)
        )
    return str(assignee_data)


def _detect_platform_from_url(
    url: str,
) -> Literal["github", "gitlab", "bitbucket", "azure_devops"]:
    """
    Detect if URL is GitHub, GitLab or Bitbucket Cloud.

    Args:
        url: The URL to analyze.

    Returns:
        "github", "gitlab" or "bitbucket" based on URL analysis.

    Raises:
        ValueError: If platform cannot be determined.
    """
    from preloop.utils.repo_urls import tracker_host_kind

    host_kind = tracker_host_kind(url)
    if host_kind in ("github", "gitlab", "bitbucket", "azure_devops"):
        return host_kind

    # Path-based fallback for non-standard hosts (parsed path segments only).
    path = (urlparse(url).path or "").lower()
    path_parts = [part for part in path.split("/") if part]
    if "pull" in path_parts:
        return "github"
    if "merge_requests" in path_parts or "-" in path_parts:
        return "gitlab"

    raise ValueError(f"Cannot determine platform from URL: {url}")


crud_issue = CRUDIssue(Issue)
crud_project = CRUDProject(Project)
crud_organization = CRUDOrganization(Organization)
crud_issue_compliance_result = CRUDIssueComplianceResult(IssueComplianceResult)


class IssueProcessingError(Exception):
    """Exception for issue processing errors."""

    pass


class IssueNotFoundError(IssueProcessingError):
    """Exception for when an issue cannot be found."""

    pass


class IssueMissingOnTrackerError(IssueNotFoundError):
    """The issues endpoint returned 404 for a qualified reference."""


class IssueIsPullRequestError(IssueNotFoundError):
    """GitHub returned a pull request through its issues endpoint."""


class IssueAmbiguousError(IssueNotFoundError):
    """A bare issue number names issues in more than one project."""

    def __init__(self, identifier: str, candidates: List[str]) -> None:
        self.candidates = candidates
        super().__init__(
            f"Issue number {identifier} is ambiguous; it matches "
            + ", ".join(candidates)
            + ". Pass one of these keys instead."
        )


class ProcessingResult:
    """Container for processing results."""

    def __init__(
        self, success: bool, data=None, error: str = None, issue_identifier: str = None
    ):
        self.success = success
        self.data = data
        self.error = error
        self.issue_identifier = issue_identifier


async def _authenticate_bearer(db: Session, authorization: str | None) -> Any:
    """Resolve a tool caller from any credential the MCP transport accepts.

    The transport's own principal belongs to a session that has closed, so the
    caller is loaded again on the tool's session. OAuth grants are resolved
    here and not in ``get_user_from_token_if_valid``, which other surfaces
    share and which must keep refusing them.

    Args:
        db: The tool invocation's database session.
        authorization: The request's Authorization header.

    Returns:
        The signed-in member or managed agent.

    Raises:
        HTTPException: 401 when the header holds no live credential.
    """
    scheme, _, token = (authorization or "").partition(" ")
    if scheme.lower() == "bearer" and token:
        user = await get_user_from_token_if_valid(
            token, db, allow_tool_set_key=True, allow_managed_agent=True
        )
        if user:
            return user
        grant = await run_db_off_loop(
            lambda: (
                None
                if is_refused_machine_key(db, token)
                else resolve_oauth_grant(db, token)
            ),
            session=db,
        )
        if grant is not None:
            return grant[1]
    raise HTTPException(status_code=401, detail="Not authenticated")


async def _get_authenticated_user(request_headers):
    """Extract and authenticate user from request headers."""
    db = _get_tool_db()
    return db, await _authenticate_bearer(db, request_headers.get("authorization"))


def _parse_pr_key_from_url(url: str) -> Optional[Dict[str, Any]]:
    """Extract PR/MR components from a tracker URL.

    Supports:
      - GitHub:  https://github.com/org/repo/pull/123
      - GitLab:  https://gitlab.example.com/group/project/-/merge_requests/28
      - Bitbucket Cloud: https://bitbucket.org/workspace/repo/pull-requests/7

    Returns dict with platform, project_path, owner, repo, pr_number, or None.
    """
    from preloop.utils.repo_urls import tracker_host_kind

    parsed = urlparse(url)
    path = parsed.path.rstrip("/")

    # Bitbucket Cloud: /workspace/repo/pull-requests/7[/diff|/commits|...]
    if tracker_host_kind(url) == "bitbucket":
        m = re.match(r"^/([^/]+)/([^/]+)/pull-requests/(\d+)(?:/.*)?$", path)
        if m:
            return {
                "platform": "bitbucket",
                "project_path": f"{m.group(1)}/{m.group(2)}",
                "owner": m.group(1),
                "repo": m.group(2),
                "pr_number": m.group(3),
            }

    # Azure Repos: /org/project/_git/repo/pullrequest/7
    if tracker_host_kind(url) == "azure_devops":
        from preloop.utils.azure_devops import AzureDevOpsConfigError, parse_azure_url

        try:
            azure = parse_azure_url(url)
        except AzureDevOpsConfigError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if azure and azure[3] is not None:
            organization, project, repository, number = azure
            return {
                "platform": "azure_devops",
                "project_path": f"{organization}/{project}/{repository}",
                "owner": f"{organization}/{project}",
                "repo": repository,
                "pr_number": str(number),
            }

    # GitLab: /group/subgroup/project/-/merge_requests/28[/diffs|/commits|...]
    # The /-/ separator is optional (older GitLab and some proxies drop it).
    m = re.match(r"^/(.+?)(?:/-)?/merge_requests/(\d+)(?:/.*)?$", path)
    if m:
        project_path = m.group(1)
        parts = project_path.rsplit("/", 1)
        return {
            "platform": "gitlab",
            "project_path": project_path,
            "owner": parts[0] if len(parts) == 2 else None,
            "repo": parts[-1],
            "pr_number": m.group(2),
        }

    # GitHub: /org/repo/pull/123[/files|/commits|...]
    m = re.match(r"^/([^/]+)/([^/]+)/pull/(\d+)(?:/.*)?$", path)
    if m:
        return {
            "platform": "github",
            "project_path": f"{m.group(1)}/{m.group(2)}",
            "owner": m.group(1),
            "repo": m.group(2),
            "pr_number": m.group(3),
        }

    return None


class PullRequestReferenceError(ValueError):
    """A pull/merge request reference is not in an accepted form."""


def _pr_reference_error(reference: Any) -> PullRequestReferenceError:
    return PullRequestReferenceError(
        f"Cannot read pull/merge request reference {str(reference)!r}. "
        + PR_REFERENCE_FORMS
    )


def _parse_pr_identifier(pr_identifier: Union[str, int]) -> Dict[str, Any]:
    """Parse a PR/MR reference (URL, path reference, or number).

    Handles:
      - Full URLs (GitHub, GitLab, Bitbucket Cloud, Azure Repos); trailing
        pages such as ``/diffs`` and fragments such as ``#note_1`` are ignored
      - GitLab references: ``group/sub/project!123``
      - Path references: ``owner/repo#123`` or ``group/sub/project#123``
      - Bare numbers: ``123``, ``!123``, ``#123`` or the integer ``123``

    Args:
        pr_identifier: The reference as the caller passed it.

    Returns:
        Dict with platform, project_path, owner, repo, pr_number and
        from_url. project_path is None for a bare number (and for a URL whose
        project could not be read).

    Raises:
        PullRequestReferenceError: The reference is in no accepted form.
    """
    if isinstance(pr_identifier, bool) or not isinstance(pr_identifier, (str, int)):
        raise _pr_reference_error(pr_identifier)
    reference = str(pr_identifier).strip()
    result: Dict[str, Any] = {
        "platform": None,
        "project_path": None,
        "owner": None,
        "repo": None,
        "pr_number": None,
        "from_url": False,
    }

    if re.match(r"^https?://", reference, re.IGNORECASE):
        normalized = _normalize_url(reference)
        parsed = _parse_pr_key_from_url(normalized)
        if parsed:
            return {**parsed, "from_url": True}

        # An unrecognised URL shape: keep only its trailing number. The
        # project is resolved like a bare number, never guessed.
        try:
            result["platform"] = _detect_platform_from_url(reference)
        except ValueError:
            # Unknown host; the trailing number alone decides below.
            pass
        m = re.search(r"/(\d+)/?$", urlparse(normalized).path)
        if not m:
            raise _pr_reference_error(pr_identifier)
        result["pr_number"] = m.group(1)
        result["from_url"] = True
        return result

    m = re.match(r"^([!#]?)(\d+)$", reference)
    if m:
        result["pr_number"] = m.group(2)
        if m.group(1) == "!":
            # '!' is GitLab's merge request sigil.
            result["platform"] = "gitlab"
        return result

    m = re.match(r"^(.+?)([!#])(\d+)$", reference)
    if not m or not m.group(1).strip("/"):
        raise _pr_reference_error(pr_identifier)
    project_path = m.group(1).strip("/")
    result["pr_number"] = m.group(3)
    result["project_path"] = project_path
    if m.group(2) == "!":
        result["platform"] = "gitlab"
    repo_parts = project_path.rsplit("/", 1)
    if len(repo_parts) == 2:
        result["owner"] = repo_parts[0]
        result["repo"] = repo_parts[1]
    else:
        result["repo"] = repo_parts[0]
    return result


#: Tracker types whose projects carry pull or merge requests.
_PR_TRACKER_TYPES: Dict[Optional[str], List[str]] = {
    "github": [TrackerType.GITHUB.value],
    "gitlab": [TrackerType.GITLAB.value],
    "bitbucket": [TrackerType.BITBUCKET.value, TrackerType.BITBUCKET_DC.value],
    "azure_devops": [TrackerType.AZURE_DEVOPS.value],
    "bitbucket_dc": [TrackerType.BITBUCKET_DC.value],
}
_ALL_PR_TRACKER_TYPES = sorted({t for ts in _PR_TRACKER_TYPES.values() for t in ts})


def _pr_tracker_types(platform: Optional[str]) -> List[str]:
    return _PR_TRACKER_TYPES.get(platform) or _ALL_PR_TRACKER_TYPES


def _pr_reference_for(project: Project, number: str) -> str:
    """How a pull/merge request in ``project`` is referenced by path."""
    tracker = getattr(project.organization, "tracker", None)
    separator = "!" if getattr(tracker, "tracker_type", None) == "gitlab" else "#"
    return f"{project.slug or project.identifier}{separator}{number}"


def _scope_denial(
    db: Session,
    project: Project,
    rules_by_tracker: Optional[Dict[Any, List[Any]]] = None,
) -> Optional[str]:
    """Why ``project`` is outside tracker scope, or None when it is inside.

    ``rules_by_tracker`` caches scope rules per tracker id across calls.
    """
    organization = project.organization
    tracker = getattr(organization, "tracker", None)
    if organization is None or tracker is None:
        return "Access denied: the project has no tracker."
    rules = None
    if rules_by_tracker is not None:
        rules = rules_by_tracker.get(tracker.id)
        if rules is None:
            rules = crud_tracker_scope_rule.get_by_tracker(
                db, tracker_id=tracker.id, account_id=tracker.account_id
            )
            rules_by_tracker[tracker.id] = rules
    return project_scope_denial(db, tracker, organization, project, rules)


def _relative_url_root(tracker: Any) -> str:
    """The path prefix of a tracker installed under a relative URL root."""
    url = getattr(tracker, "url", None)
    if not isinstance(url, str) or not url:
        return ""
    return (urlparse(url).path or "").strip("/").lower()


def _projects_for_path(
    db: Session, account_id: str, path: str, platform: Optional[str], from_url: bool
) -> List[Project]:
    """Synced projects named by a repository path.

    A URL path can carry the prefix of a GitLab installed under a relative
    URL root (``https://host/gitlab/group/project/-/merge_requests/1``). A
    URL that matches nothing is retried without leading segments, and a
    shorter match counts only when the dropped segments are exactly the path
    of that project's configured tracker URL. Any other prefix is never
    dropped, so an unsynced ``company/team/app`` never becomes ``team/app``.
    """
    types = _pr_tracker_types(platform)
    found = crud_project.list_by_repository_path(
        db, account_id=account_id, path=path, tracker_types=types
    )
    if found or not from_url:
        return found
    segments = path.split("/")
    for cut in range(1, len(segments) - 1):
        prefix = "/".join(segments[:cut]).lower()
        matches = [
            candidate
            for candidate in crud_project.list_by_repository_path(
                db,
                account_id=account_id,
                path="/".join(segments[cut:]),
                tracker_types=types,
            )
            if _relative_url_root(candidate.organization.tracker) == prefix
        ]
        if matches:
            return matches
    return []


def _find_pr_project(
    db: Session,
    current_user: Any,
    pr_info: Dict[str, Any],
    reference: Union[str, int],
    project: Optional[str] = None,
    trigger_project_id: Optional[str] = None,
) -> Project:
    """Find the in-scope project a parsed PR/MR reference names.

    A reference with a project path must match a synced project. A bare
    number uses ``project`` when given, else the flow run's trigger project,
    else the only pull-request project in tracker scope. Nothing ever falls
    back to an arbitrary project.

    Args:
        db: Database session.
        current_user: The authenticated principal.
        pr_info: Output of :func:`_parse_pr_identifier`.
        reference: The reference as passed, for error messages.
        project: Optional project path or id passed next to a bare number.
        trigger_project_id: Project that triggered the current flow run.

    Returns:
        The project.

    Raises:
        HTTPException: 404 when nothing matches, 409 when the reference is
            ambiguous. A named project is returned even when it is outside
            tracker scope; :func:`_pull_request_client` refuses it.
    """
    account_id = str(current_user.account_id)
    number = pr_info["pr_number"]
    platform = pr_info.get("platform")
    path = pr_info.get("project_path") or (project.strip() if project else None)
    shown = repr(str(reference).strip())

    if path:
        candidates = _projects_for_path(
            db, account_id, path, platform, bool(pr_info.get("from_url"))
        )
        if not candidates:
            raise HTTPException(
                status_code=404,
                detail=(
                    f"No synced project matches '{path}' (looked up from "
                    f"{shown}). Check the path and that the project is synced. "
                    + PR_REFERENCE_FORMS
                ),
            )
        if len(candidates) > 1:
            raise HTTPException(
                status_code=409,
                detail=(
                    f"Project '{path}' (from {shown}) matches "
                    f"{len(candidates)} synced projects on different trackers; "
                    "pass the full pull/merge request URL instead."
                ),
            )
        # The scope check runs in get_tracker_client (_pull_request_client).
        return candidates[0]

    if trigger_project_id:
        trigger = crud_project.get(db, id=trigger_project_id, account_id=account_id)
        tracker = getattr(getattr(trigger, "organization", None), "tracker", None)
        if (
            trigger is not None
            and getattr(tracker, "tracker_type", None) in _pr_tracker_types(platform)
            and _scope_denial(db, trigger) is None
        ):
            return trigger

    rules_by_tracker: Dict[Any, List[Any]] = {}
    in_scope = [
        candidate
        for candidate in crud_project.list_active_for_tracker_types(
            db, account_id=account_id, tracker_types=_pr_tracker_types(platform)
        )
        if _scope_denial(db, candidate, rules_by_tracker) is None
    ]
    if len(in_scope) == 1:
        return in_scope[0]
    if not in_scope:
        raise HTTPException(
            status_code=404,
            detail=(
                f"Cannot resolve pull/merge request {shown}: no project with pull "
                "or merge requests is in tracker scope. " + PR_REFERENCE_FORMS
            ),
        )
    listed = [_pr_reference_for(candidate, number) for candidate in in_scope[:10]]
    more = f" and {len(in_scope) - 10} more" if len(in_scope) > 10 else ""
    raise HTTPException(
        status_code=409,
        detail=(
            f"Pull/merge request number {shown} is ambiguous: {len(in_scope)} "
            "projects in scope could hold it. Pass one of "
            + ", ".join(listed)
            + more
            + " or the pull/merge request URL."
        ),
    )


def _require_gitlab_write_host(project: Project, target: str) -> None:
    """Allow aliases for lookup but never redirect a GitLab MR write."""
    from preloop.services.issue_lookup import _tracker_host

    if _tracker_host(project.organization.tracker) != urlparse(target).netloc.lower():
        raise HTTPException(404, "GitLab project host does not match.")


def _resolve_pull_request_target(
    db: Session,
    current_user: Any,
    reference: Union[str, int],
    project: Optional[str] = None,
    trigger_project_id: Optional[str] = None,
) -> tuple[Project, Dict[str, Any]]:
    """Parse a PR/MR reference and find its in-scope project.

    Args:
        db: Database session.
        current_user: The authenticated principal.
        reference: URL, path reference or number, as passed by the caller.
        project: Optional project path passed next to a bare number.
        trigger_project_id: Project that triggered the current flow run.

    Returns:
        The project and the parsed reference.

    Raises:
        HTTPException: 400 for a malformed reference, otherwise as
            :func:`_find_pr_project`.
    """
    try:
        pr_info = _parse_pr_identifier(reference)
    except PullRequestReferenceError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    found = _find_pr_project(
        db,
        current_user,
        pr_info,
        reference,
        project=project,
        trigger_project_id=trigger_project_id,
    )
    return found, pr_info


async def _pull_request_client(
    db: Session, current_user: Any, project_obj: Project, reference: Any
) -> Any:
    """The tracker client for a resolved PR/MR, naming the project on denial.

    Args:
        db: Database session.
        current_user: The authenticated principal.
        project_obj: The project the reference resolved to.
        reference: The reference as passed, for error messages.

    Returns:
        The tracker client.

    Raises:
        HTTPException: As get_tracker_client; a 403 names the project.
    """
    try:
        return await get_tracker_client(
            project_obj.organization_id, project_obj.id, db, current_user
        )
    except HTTPException as exc:
        if exc.status_code != 403:
            raise
        name = getattr(project_obj, "slug", None) or getattr(
            project_obj, "identifier", None
        )
        raise HTTPException(
            status_code=403,
            detail=(
                f"Project '{name}' (looked up from {str(reference).strip()!r}) "
                f"is outside this tracker's scope. {exc.detail}"
            ),
        ) from exc


def _resolved_project_path(given: Optional[str], project_obj: Any) -> Optional[str]:
    """The repository path to report for a resolved PR/MR.

    The path is kept as given, except that a missing one (bare number) or one
    carrying a relative URL root prefix is replaced by the project's slug.
    """
    slug = getattr(project_obj, "slug", None)
    if not given:
        return slug
    if isinstance(slug, str) and given.lower().endswith("/" + slug.lower()):
        return slug
    return given


def _trigger_project_from_event(
    db: Session, account_id: Any, event: Any
) -> Optional[str]:
    """The project a flow run's trigger event names, if any.

    Args:
        db: Database session.
        account_id: Account the project must belong to.
        event: The execution's stored trigger event.

    Returns:
        The internal project id, or None for a manual or scheduled run and
        for a repository that is not synced (or synced more than once).
    """
    if not isinstance(event, dict):
        return None
    explicit = event.get("project_id")
    if explicit:
        try:
            project_uuid = uuid.UUID(str(explicit))
        except ValueError:
            project_uuid = None
        found = (
            crud_project.get(db, id=project_uuid, account_id=account_id)
            if project_uuid
            else None
        )
        if found is not None:
            return str(found.id)
    from preloop.services.flow_orchestrator import payload_repository_identity

    identity = payload_repository_identity(event)
    if not identity:
        return None
    source = str(identity.get("source") or "").lower()
    # Match only the provider that sent the event; an unknown source (for
    # example a CI trigger) may match any pull-request tracker.
    types = _PR_TRACKER_TYPES.get(source) or _ALL_PR_TRACKER_TYPES
    for key in ("path", "external_id"):
        value = identity.get(key)
        if not value:
            continue
        matches = crud_project.list_by_repository_path(
            db, account_id=account_id, path=str(value), tracker_types=types
        )
        if len(matches) == 1:
            return str(matches[0].id)
    return None


def _flow_run_trigger_project_id(db: Session, current_user: Any) -> Optional[str]:
    """The trigger project of the flow run behind this call, if any."""
    execution_id = _review_receipt_execution_id(db, current_user)
    if not execution_id:
        return None
    execution = crud_flow_execution.get_without_workspace(
        db, id=execution_id, account_id=current_user.account_id
    )
    if execution is None:
        return None
    return _trigger_project_from_event(
        db, current_user.account_id, execution.trigger_event_details
    )


def _flow_run_reviewed_commit(
    db: Session,
    current_user: Any,
    *,
    execution_id: Optional[str],
    repository: Optional[str],
    pull_request: Any,
) -> Optional[str]:
    """The commit a flow run was started to review, when it is this PR's run.

    Args:
        db: Database session.
        current_user: Authenticated caller.
        execution_id: The flow run behind the call, if any.
        repository: ``owner/repo`` of the pull request in the call.
        pull_request: Number of the pull request in the call.

    Returns:
        The head commit of the trigger event, or None when the run started for
        another reason.
    """
    from preloop.services.checkpoint_runtime import trigger_head_sha
    from preloop.services.review_publication import (
        normalize_repository,
        trigger_pull_request,
    )

    if not execution_id or not repository:
        return None
    execution = crud_flow_execution.get_without_workspace(
        db, id=execution_id, account_id=current_user.account_id
    )
    event = getattr(execution, "trigger_event_details", None)
    if trigger_pull_request(event) != (
        normalize_repository(repository),
        str(pull_request),
    ):
        return None
    return trigger_head_sha(event)


def _moved_commit_refusal(error: ReviewedCommitMovedError) -> HTTPException:
    """Tell the caller how to approve after the pull request got new commits."""
    return HTTPException(
        status_code=409,
        detail=f"{error} Nothing was approved or posted. Review the new commits, "
        "then approve with reviewed_commit set to the commit you reviewed.",
    )


def _normalize_url(url: str) -> str:
    """Normalize a URL by stripping query params, fragments, and trailing slashes."""
    parsed = urlparse(url)
    normalized = urlunparse(
        (parsed.scheme, parsed.netloc, parsed.path.rstrip("/"), "", "", "")
    )
    return normalized


def _tracker_not_found(
    error: Exception, action: str, target: str
) -> Optional[HTTPException]:
    """The refusal for a provider 404, or None for any other failure.

    Providers answer 404 both for something that does not exist and for
    something the connected account may not see, so the caller is told both.

    Args:
        error: The failure of the provider call.
        action: What was attempted, for the log and the error detail.
        target: The repository acted on, and the number if ``action`` has none.

    Returns:
        A 404 to raise, or None when the provider did not answer 404.
    """
    from preloop.sync.exceptions import TrackerResponseError

    if not isinstance(error, TrackerResponseError) or error.status_code != 404:
        return None
    logger.warning(f"Not found on the tracker: could not {action} {target}")
    return HTTPException(
        status_code=404,
        detail=(
            f"Failed to {action} {target}: not found. Check the repository and "
            "number; it may not exist, or the connected account may not have "
            f"access to it. {error}"
        ),
    )


def _tracker_id(check: Callable[[object, str], str], value: object, what: str) -> str:
    """Check an id before it is used in a tracker request.

    Args:
        check: Rule for this kind of id.
        value: Id as the caller passed it.
        what: Name of the object, used in the error.

    Returns:
        The id.

    Raises:
        HTTPException: 400 when the id is not valid.
    """
    try:
        return check(value, what)
    except InvalidTrackerIdError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


async def _run_bitbucket(
    action: str,
    call: Awaitable[_ToolResult],
    provider: str = "Bitbucket",
    *,
    repository: Optional[str] = None,
) -> _ToolResult:
    """Await a Bitbucket MCP handler and map provider errors to HTTP errors.

    Args:
        action: Short description used in logs and error details.
        call: The handler coroutine.
        provider: Name of the provider for logs and error details.
        repository: Repository of the pull request the call reads or updates.
            A provider 404 is then answered as not found.

    Returns:
        The handler result.

    Raises:
        HTTPException: Re-raised as is, 404 for a pull request the provider
            cannot find, or 502 for other provider failures.
    """
    try:
        return await call
    except HTTPException:
        raise
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    except Exception as e:
        if repository and (
            refusal := _tracker_not_found(e, action, f"in {repository} on {provider}")
        ):
            raise refusal from e
        logger.error(f"{provider}: failed to {action}: {type(e).__name__}")
        raise HTTPException(
            status_code=502,
            detail=f"Failed to {action} on {provider}: {str(e)}",
        ) from e


def _azure_work_item_target(db: Any, target: str, account_id: Any) -> bool:
    """True when ``target`` names an Azure Boards work item.

    Work item keys (``org/project#id``) look like pull request slugs
    (``owner/repo#n``); stored issues or an unambiguous synced Azure Boards
    project select the work item path. Work item URLs always qualify.

    Args:
        db: Database session.
        target: Tool target as given.
        account_id: Caller's account.

    Returns:
        Whether to take the issue path.
    """
    if parse_work_item_url(target):
        return True
    if "#" not in target or target.count("/") != 1:
        return False
    issue = crud_issue.get_by_key(db, key=target, account_id=account_id)
    tracker = getattr(issue, "tracker", None) if issue is not None else None
    if tracker is not None:
        return str(getattr(tracker, "tracker_type", "") or "").lower() == "azure_devops"
    from preloop.services.issue_lookup import resolve_synced_issue_project

    try:
        resolved = resolve_synced_issue_project(db, target, account_id)
    except HTTPException:
        return False
    return (
        resolved is not None
        and resolved[0].organization.tracker.tracker_type == "azure_devops"
    )


def _find_issue_by_identifier(db: Session, identifier: str, account_id: str) -> Issue:
    """Find an issue by identifier (URL, key, or ID) with comprehensive lookup logic."""
    if not identifier or not identifier.strip():
        raise IssueNotFoundError(f"Empty or invalid issue identifier: '{identifier}'")

    identifier = identifier.strip()

    # Check if issue is a URL
    if identifier.startswith("http"):
        # 1. Exact URL match
        issue_obj = crud_issue.get_by_external_url(
            db, external_url=identifier, account_id=account_id
        )
        if issue_obj:
            return issue_obj

        # 2. Normalized URL match (strip query params, fragments, trailing slash)
        normalized = _normalize_url(identifier)
        if normalized != identifier:
            issue_obj = crud_issue.get_by_external_url(
                db, external_url=normalized, account_id=account_id
            )
            if issue_obj:
                return issue_obj

        # 3. Parse issue key from URL and fall through to key-based lookups
        parsed_url = parse_issue_url(normalized)
        if not parsed_url:
            pr_words = (
                "/pull/",
                "/merge_requests/",
                "/pull-requests/",
                "/pullrequest/",
            )
            if any(
                word in urlparse(normalized).path for word in pr_words
            ) and _parse_pr_key_from_url(normalized):
                raise IssueIsPullRequestError(
                    "This is a pull or merge request; use get_pull_request."
                )
            raise IssueNotFoundError(f"Issue not found by URL: {identifier}")
        issue_obj = crud_issue.get_by_key(db, key=parsed_url.key, account_id=account_id)
        if issue_obj:
            return issue_obj
        # A URL names one project exactly: never fall back to a suffix match,
        # which could resolve to another project's issue (team/api#12 to
        # acme/team/api#12). GitLab work items also cover epics, objectives
        # and key results, which are never synced as issues.
        hint = (
            " The URL names a GitLab work item; only synced issues can be read."
            if parsed_url.path_word == "work_items"
            else ""
        )
        form = "'group/project#<iid>'" if parsed_url.project else "the issue key"
        raise IssueNotFoundError(
            f"Issue not found by URL: {identifier} (looked up synced issue "
            f"{parsed_url.key}).{hint} If it is an issue, pass it as "
            f"'{parsed_url.key}' ({form}) once its project is synced."
        )

    # Try exact key match first
    issue_obj = crud_issue.get_by_key(db, key=identifier, account_id=account_id)
    if issue_obj:
        return issue_obj

    if identifier.lstrip("#").isdigit():
        # A bare number matches the issue number exactly (12 never matches
        # ...#112) and must name one issue.
        number = identifier.lstrip("#")
        matches = crud_issue.list_by_issue_number(
            db, number=number, account_id=account_id
        )
        if len(matches) > 1:
            raise IssueAmbiguousError(identifier, [m.key for m in matches])
        if matches:
            return matches[0]
        raise IssueNotFoundError(
            f"Issue not found: {identifier}. Pass a key such as "
            "'group/project#<iid>' or 'owner/repo#<number>', or the issue URL."
        )

    # Only partial references may use suffix lookup. A full path or Jira key
    # names one project exactly and must reach live fallback on a local miss.
    from preloop.services.issue_lookup import parse_issue_reference

    if parse_issue_reference(identifier) is None:
        issue_obj = crud_issue.get_by_key_postfix(
            db, key_postfix=identifier, account_id=account_id
        )
        if issue_obj:
            return issue_obj

    # Validate UUID syntax before querying: a non-UUID key must not abort the
    # database transaction needed for the subsequent tracker fallback.
    try:
        issue_id = uuid.UUID(identifier)
    except ValueError:
        issue_id = None
    if issue_id is not None:
        issue_obj = crud_issue.get(db, id=str(issue_id), account_id=account_id)
        if issue_obj:
            return issue_obj

    raise IssueNotFoundError(f"Issue not found: {identifier}")


def _validate_gitlab_issue_target(issue: Issue, target: str) -> None:
    """Check the synced issue against the URL before reading or writing it."""
    from preloop.services.issue_lookup import _tracker_host

    parsed = parse_issue_url(target)
    if (
        not parsed
        or not parsed.project
        or parsed.path_word not in ("issues", "work_items")
    ):
        return
    tracker = issue.project.organization.tracker
    if tracker.tracker_type != "gitlab":
        if "/-/" in unquote(urlparse(target).path):
            raise IssueNotFoundError("Expected a GitLab issue project.")
        return
    root = _relative_url_root(tracker)
    root = f"/{root}".removesuffix("/api/v4").strip("/")
    project = (issue.project.slug or issue.project.identifier).casefold()
    expected = f"{root}/{project}" if root else project
    if (
        parsed.host != _tracker_host(tracker)
        or parsed.project.casefold() != expected
        or not (issue.key or "").endswith(f"#{parsed.number}")
    ):
        raise IssueNotFoundError("GitLab issue URL does not match the synced issue.")


async def _find_or_sync_issue(db: Session, identifier: str, current_user: Any) -> Issue:
    """Read a synced issue, fetching a qualified database miss from its tracker."""
    from preloop.services.issue_lookup import IssueNotFoundOnTracker, sync_missing_issue
    from preloop.sync.exceptions import TrackerIssueIsPullRequestError

    try:
        issue = await run_db_off_loop(
            lambda: _find_issue_by_identifier(db, identifier, current_user.account_id),
            session=db,
        )
    except (IssueAmbiguousError, IssueIsPullRequestError):
        raise
    except IssueNotFoundError as missing:
        try:
            issue = await sync_missing_issue(
                db, identifier, current_user, get_tracker_client
            )
        except TrackerIssueIsPullRequestError:
            raise IssueIsPullRequestError(
                "This is a pull request; use get_pull_request."
            ) from None
        except IssueNotFoundOnTracker as exc:
            raise IssueMissingOnTrackerError(exc.detail) from None
        except HTTPException as exc:
            if exc.status_code == 404:
                raise IssueNotFoundError(exc.detail) from None
            raise
        if issue is None:
            raise missing
    if identifier.strip().startswith("http"):
        _validate_gitlab_issue_target(issue, identifier.strip())
    return issue


def _issue_web_url(issue_obj: Any, preloop_url: str) -> str:
    """The web page of a synced issue.

    Rows synced before the provider page URL was stored have an empty
    ``external_url``; for GitLab and GitHub the page is rebuilt from the
    tracker URL and the issue key. Otherwise the Preloop issue page is used.
    ``preloop_url`` normally carries its scheme already.

    Args:
        issue_obj: The issue row.
        preloop_url: The configured Preloop base URL.

    Returns:
        An absolute URL.
    """
    meta = issue_obj.meta_data if isinstance(issue_obj.meta_data, dict) else {}
    stored = issue_obj.external_url or meta.get("external_url") or meta.get("url")
    if isinstance(stored, str) and stored.startswith(("http://", "https://")):
        return stored
    project = getattr(issue_obj, "project", None)
    tracker = getattr(getattr(project, "organization", None), "tracker", None)
    tracker_type = getattr(tracker, "tracker_type", None)
    key = issue_obj.key or ""
    path, _, number = key.rpartition("#")
    if path and number.isdigit():
        tracker_url = getattr(tracker, "url", None)
        if tracker_type == "gitlab" and isinstance(tracker_url, str) and tracker_url:
            return f"{tracker_url.rstrip('/')}/{path}/-/issues/{number}"
        if tracker_type == "github":
            base = re.sub(
                r"/api/v3$", "", (getattr(tracker, "url", None) or "").rstrip("/")
            )
            if not base or urlparse(base).hostname == "api.github.com":
                base = "https://github.com"
            return f"{base}/{path}/issues/{number}"
    base = preloop_url.rstrip("/")
    if not base.startswith(("http://", "https://")):
        base = f"https://{base}"
    return f"{base}/issues/{issue_obj.id}"


def _validate_issues_input(issues: List[str]) -> List[str]:
    """Validate and sanitize issues input."""
    if not issues:
        raise HTTPException(status_code=400, detail="No issues provided")

    if len(issues) > 100:  # Reasonable batch limit
        raise HTTPException(status_code=400, detail="Too many issues (max 100)")

    # Filter out empty strings and strip whitespace
    validated_issues = []
    for issue in issues:
        if isinstance(issue, str) and issue.strip():
            validated_issues.append(issue.strip())

    if not validated_issues:
        raise HTTPException(status_code=400, detail="No valid issues provided")

    return validated_issues


def _parse_issue_slug(slug: str) -> Dict[str, Optional[str]]:
    """
    Parses a full issue slug into its components.
    Handles formats: org/project#key, project#key, or a standalone key/UUID.
    """
    match = re.match(r"^(?:([^/]+)/)?([^#]+)#(.+)$", slug)
    if match:
        org, proj, key = match.groups()
        return {"organization": org, "project": proj, "key": key}
    elif re.match(r"^(?:([^/]+)/)?([^#]+)$", slug):
        proj, key = match.groups()
        return {"organization": None, "project": proj, "key": key}
    return {"organization": None, "project": None, "key": slug}


def _enrich_compliance_results(db_results):
    """Enrich compliance results with short_name from config."""
    settings = get_settings()
    prompts_config = load_compliance_prompts_config(settings.PROMPTS_FILE)
    enriched_results = []
    for result in db_results:
        prompt_data = prompts_config.get(result.prompt_id)
        if prompt_data:
            result_dict = result.to_dict()
            result_dict["short_name"] = prompt_data.get("short_name")
            enriched_results.append(result_dict)
    return enriched_results


async def _tool_user(db: Session) -> Any:
    """Resolve the principal without accepting account IDs from tool arguments."""
    return await _authenticate_bearer(
        db, get_http_request().headers.get("authorization")
    )


@require_permission("view_issues", agents_use_selection=True)
async def _require_issue_view(*, db: Session, current_user: models.User) -> None:
    """Apply the REST issue read permission to a tracker tool call."""


@require_permission("edit_issues", agents_use_selection=True)
async def _require_issue_edit(*, db: Session, current_user: models.User) -> None:
    """Apply the REST issue write permission to a tracker tool call."""
    await run_db_off_loop(
        lambda: ensure_permission_in_oss(
            db, current_user, "edit_issues", agents_use_selection=True
        ),
        session=db,
    )


@require_permission("create_issues", agents_use_selection=True)
async def _require_issue_create(*, db: Session, current_user: models.User) -> None:
    """Apply the REST issue creation permission; pull requests use it too."""
    await run_db_off_loop(
        lambda: ensure_permission_in_oss(
            db, current_user, "create_issues", agents_use_selection=True
        ),
        session=db,
    )


async def _triage_provider(
    db: Session, current_user: Any, issue: str
) -> tuple[Any, Any]:
    from preloop.services.issue_triage_provider import IssueTriageProvider

    try:
        issue_obj = await _find_or_sync_issue(db, issue, current_user)
    except IssueAmbiguousError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except IssueNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    client = await get_tracker_client(
        issue_obj.project.organization_id, issue_obj.project_id, db, current_user
    )
    number = str(issue_obj.key or issue_obj.external_id).rsplit("#", 1)[-1]
    try:
        provider = IssueTriageProvider(client, number)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return issue_obj, provider


async def _read_triage_context(
    db: Session, current_user: Any, issue: str
) -> "IssueTriageContext":
    """Read authoritative issue content and a complete scoped label catalogue."""
    from preloop.services.issue_triage import get_context
    from preloop.sync.exceptions import TrackerError

    _, provider = await _triage_provider(db, current_user, issue)
    try:
        async with asyncio.timeout(90):
            return await get_context(provider)
    except (ValueError, TrackerError, TimeoutError) as exc:
        reason = (
            str(exc)
            if isinstance(exc, ValueError) and re.fullmatch(r"[a-z_]+", str(exc))
            else "provider_read_failed"
        )
        raise HTTPException(
            status_code=502, detail="Issue triage context unavailable: " + reason
        ) from exc


#: Review actions that deliver a review; reactions and metadata do not.
REVIEW_RECEIPT_ACTIONS = frozenset({"approve", "request_changes", "comment"})


def _review_receipt_execution_id(db: Session, current_user: Any) -> str | None:
    """The flow run behind this credential, for a review receipt (EE #202).

    Read from the authenticated credential and the request context, never
    from tool arguments. A credential and context that name different runs
    record nothing, so the run's publication gate fails closed.
    """
    from preloop.services.dynamic_fastmcp_http import get_current_user_context

    context = get_current_user_context()
    key = getattr(current_user, "_auth_api_key", None)
    credential = getattr(key, "context_data", None)
    from_credential = (
        credential.get("flow_execution_id") if isinstance(credential, dict) else None
    )
    from_context = getattr(context, "flow_execution_id", None)
    if from_credential and from_context and str(from_credential) != str(from_context):
        return None
    execution_id = from_credential or from_context
    if not execution_id:
        return None
    try:
        execution = crud_flow_execution.get_without_workspace(
            db, id=str(execution_id), account_id=current_user.account_id
        )
    except (ValueError, SQLAlchemyError):
        return None
    return str(execution_id) if execution is not None else None


def _review_receipt_repository(
    project_path: Optional[str],
    owner: Optional[str],
    repo: Optional[str],
    project_obj: Any,
) -> Optional[str]:
    """Repository path a review receipt is recorded under (#2208).

    The gate matches receipts against the path in the triggering PR/MR URL.
    A GitLab project named by its numeric id resolves the project (the id is
    its tracker identifier) but never matches that path, so a numeric id (or
    any value equal to the project's tracker identifier) is replaced by the
    resolved project's path (its slug, ``path_with_namespace`` on GitLab).
    A path the agent passed is kept as given.

    Args:
        project_path: Project path or id parsed from the PR identifier.
        owner: Owner parsed from the identifier.
        repo: Repository parsed from the identifier.
        project_obj: The project the identifier resolved to.

    Returns:
        The repository path, or None when none is known.
    """
    slug = getattr(project_obj, "slug", None)
    slug = slug.strip() if isinstance(slug, str) and slug.strip() else None
    identifier = getattr(project_obj, "identifier", None)
    given = project_path.strip() if isinstance(project_path, str) else ""
    if given.isdigit() or (identifier is not None and given == str(identifier)):
        return slug or given
    return given or (f"{owner}/{repo}" if owner and repo else None) or slug


async def _check_approval_summary(
    db: Session,
    user: Any,
    body: str | None,
    repository: str,
    number: Any,
    tracker: Any,
) -> None:
    """Require a matching approval before publishing a marked Approved summary."""
    if (
        not body
        or "<!-- preloop-review:" not in body
        or not re.search(
            r"(?im)^\s*\*\*Review Status\*\*:\s*(?:✅\s*)?Approved\b", body
        )
    ):
        return
    execution_id = _review_receipt_execution_id(db, user)
    if not execution_id and (tracker.tracker_type or "").lower() == "gitlab":
        raise HTTPException(
            status_code=409,
            detail="No verified run for this GitLab approval summary. "
            "Do not claim approval or repeat a submitted review.",
        )
    if not execution_id:
        return

    from preloop.models.crud import crud_flow, crud_review_publication_receipt
    from preloop.services.review_publication import (
        managed_github_reviewer,
        normalize_repository,
    )

    if (tracker.tracker_type or "").lower() == "gitlab":
        # GitLab receipts identify the MR, not the approved head. Never
        # substitute another run's approval for a missing verdict.
        receipts = crud_review_publication_receipt.list_for_execution(
            db, account_id=user.account_id, execution_id=execution_id
        )
        for row in reversed(receipts):
            if (
                row.provider == "gitlab"
                and row.repository == normalize_repository(repository)
                and str(row.pull_request) == str(number)
            ):
                if row.review_action.lower() == "approve":
                    return
                break
        raise HTTPException(
            status_code=409,
            detail="No confirmed GitLab approval for this run and MR. Report the "
            "actual review status without claiming approval or merge readiness. "
            "Do not repeat a submitted review.",
        )

    execution = crud_flow_execution.get_without_workspace(
        db, id=execution_id, account_id=user.account_id
    )
    if execution is None:
        return
    flow = crud_flow.get(db, id=execution.flow_id, account_id=user.account_id)
    if not managed_github_reviewer(flow, execution.trigger_event_details):
        return

    marker = re.search(r"preloop-review:reviewed-sha:([a-fA-F0-9]{40})\s*-->", body)
    receipts = crud_review_publication_receipt.list_for_execution(
        db, account_id=user.account_id, execution_id=execution_id
    )
    if marker and any(
        row.provider == "github"
        and row.repository == normalize_repository(repository)
        and str(row.pull_request) == str(number)
        and row.head_sha == marker[1].lower()
        and row.review_action.lower() == "approve"
        for row in receipts
    ):
        return
    # A deliberate skip can reuse only this flow's still-standing approval.
    # A differing receipt on this run must not fall back to an older review.
    if marker and not receipts:
        sha = marker[1].lower()
        prior = crud_review_publication_receipt.find_for_target(
            db,
            account_id=user.account_id,
            repository=repository,
            pull_request=number,
            head_sha=sha,
            github_approval_flow_id=execution.flow_id,
        )
        if prior is not None and prior.provider_review_id:
            review_id = str(prior.provider_review_id)
            db.close()
            if await tracker.approval_still_stands(str(number), sha, review_id):
                return
    raise HTTPException(
        status_code=409,
        detail="No confirmed GitHub approval for this flow, PR and reviewed SHA. "
        "Check the current head and existing reviews. If your instructions permit approval, you omitted the review "
        "and the head is unchanged, submit it with update_pull_request and "
        "review_action='approve' before retrying the summary. Never duplicate "
        "a submitted review. If delivery is uncertain, report a blocker.",
    )


def _record_review_receipt(
    db: Session,
    *,
    account_id: Any,
    execution_id: str | None,
    provider: str,
    repository: str | None,
    pull_request: Any,
    review_action: str,
    head_sha: Any = None,
    provider_review_id: Any = None,
) -> None:
    """Persist the receipt for a review the code host accepted (EE #202).

    Called only after the provider call returned. A failure is logged at
    error level and not raised: the review is already on the pull request,
    and the run's publication gate fails the run for want of a receipt.
    """
    if execution_id is None or not repository:
        return
    from preloop.models.crud import crud_review_publication_receipt

    try:
        crud_review_publication_receipt.record(
            db,
            account_id=account_id,
            execution_id=execution_id,
            provider=provider,
            repository=repository,
            pull_request=pull_request,
            review_action=review_action,
            head_sha=head_sha if isinstance(head_sha, str) else None,
            provider_review_id=provider_review_id,
        )
    except Exception:
        try:
            db.rollback()
        except Exception:
            pass
        logger.error(
            "Could not record the review publication receipt for execution %s",
            execution_id,
        )


def _delivery_report_execution_id(db: Session, current_user: Any) -> str | None:
    """The Delivery Report run behind this credential, or None.

    Read from the authenticated credential and the request context, never
    from tool arguments, like :func:`_triage_execution_id`.
    """
    from preloop.services.dynamic_fastmcp_http import get_current_user_context

    context = get_current_user_context()
    key = getattr(current_user, "_auth_api_key", None)
    credential = getattr(key, "context_data", None)
    execution_id = (
        credential.get("flow_execution_id") if isinstance(credential, dict) else None
    ) or getattr(context, "flow_execution_id", None)
    if not execution_id:
        return None
    try:
        execution = crud_flow_execution.get_delivery_report(
            db, execution_id=execution_id, account_id=str(current_user.account_id)
        )
    except (ValueError, SQLAlchemyError) as exc:
        raise HTTPException(
            status_code=403, detail="Execution authority unavailable"
        ) from exc
    return str(execution_id) if execution is not None else None


def _guard_delivery_report_write(
    db: Session,
    current_user: Any,
    *,
    tool: str,
    target: str | None,
    status: str | None = None,
    other_fields: tuple[str, ...] = (),
) -> str | None:
    """Apply the report policy to a tracker write made by a report run.

    Returns the run's id when the call comes from a Delivery Report run and
    the policy allows it, None when the call is not from a report run.

    Raises:
        HTTPException: 403 when the policy keeps the write a proposal, and
            always for a close.
    """
    from preloop.services.delivery_report_actions import run_write_decision

    execution_id = _delivery_report_execution_id(db, current_user)
    if execution_id is None:
        return None
    allowed, reason = run_write_decision(
        db,
        account_id=current_user.account_id,
        user_id=getattr(current_user, "id", None),
        execution_id=execution_id,
        tool=tool,
        target=target,
        status=status,
        other_fields=other_fields,
    )
    if not allowed:
        raise HTTPException(
            status_code=403,
            detail=(
                f"The Delivery Report policy refuses this write ({reason}); "
                "record it as a proposal in the report instead."
            ),
        )
    return execution_id


def _triage_execution_id(db: Session, current_user: Any) -> str | None:
    """Resolve triage authority from the authenticated credential, never args."""
    from preloop.services.dynamic_fastmcp_http import get_current_user_context
    from preloop.services.issue_triage_controller import is_triage_execution

    context = get_current_user_context()
    key = getattr(current_user, "_auth_api_key", None)
    credential = getattr(key, "context_data", None)
    execution_id = (
        credential.get("flow_execution_id") if isinstance(credential, dict) else None
    )
    context_execution = getattr(context, "flow_execution_id", None)
    if (
        context_execution
        and execution_id
        and str(context_execution) != str(execution_id)
    ):
        raise HTTPException(
            status_code=403, detail="Triage credential execution mismatch"
        )
    execution_id = execution_id or context_execution
    if not execution_id:
        return None
    if context is not None and str(context.account_id) != str(current_user.account_id):
        raise HTTPException(
            status_code=403, detail="Triage credential account mismatch"
        )
    try:
        controlled = is_triage_execution(
            db, execution_id=execution_id, account_id=current_user.account_id
        )
    except (ValueError, SQLAlchemyError) as exc:
        raise HTTPException(
            status_code=403, detail="Execution authority unavailable"
        ) from exc
    return str(execution_id) if controlled else None


@require_permission("edit_issues", agents_use_selection=True)
async def _apply_authorized_issue_triage(
    *,
    db: Session,
    current_user: Any,
    issue: str,
    expected_revision: str,
    complexity_label: str | None,
    assessment: str,
    title: str | None = None,
    risk_label: str | None = None,
    readiness_label: str | None = None,
) -> "IssueTriageResult":
    from preloop.schemas.issue_triage import IssueTriageApply
    from preloop.services.issue_triage_controller import apply_controlled_triage

    await run_db_off_loop(
        lambda: ensure_permission_in_oss(
            db, current_user, "edit_issues", agents_use_selection=True
        ),
        session=db,
    )
    execution_id = _triage_execution_id(db, current_user)
    issue_obj, provider = await _triage_provider(db, current_user, issue)
    try:
        request = IssueTriageApply(
            expected_revision=expected_revision,
            complexity_label=complexity_label,
            risk_label=risk_label,
            readiness_label=readiness_label,
            assessment=assessment,
            title=title,
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=422, detail="Invalid triage assessment or revision"
        ) from exc
    try:
        async with asyncio.timeout(120):
            return await apply_controlled_triage(
                db,
                issue=issue_obj,
                provider=provider,
                account_id=current_user.account_id,
                request=request,
                execution_id=execution_id,
                current_user=current_user,
            )
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except TimeoutError:
        return IssueTriageResult(
            status="partial",
            reason="provider_timeout_outcome_unknown",
            next_action="Fetch fresh context and inspect the issue before retrying.",
        )


TRIAGE_INCLUDES = tuple(GET_ISSUE_SCHEMA["properties"]["include"]["items"]["enum"])


@_with_tool_db
async def get_issue(
    issue: str,
    include: Optional[List[str]] = None,
) -> GetIssueResponse:
    """
    Handles the 'get_issue' tool call.

    ``include`` asks for extra triage blocks read live from the tracker:
    ``label_catalog`` for the complete project label catalogue and the
    recognized complexity scheme, ``revision`` for the authoritative provider
    snapshot and the ``expected_revision`` that ``update_issue`` verifies.
    """
    db = _get_tool_db()
    current_user = await _tool_user(db)
    await _require_issue_view(db=db, current_user=current_user)
    requested = list(include or [])
    unknown = [name for name in requested if name not in TRIAGE_INCLUDES]
    if unknown:
        raise HTTPException(
            status_code=422,
            detail="Unsupported include values: "
            + ", ".join(sorted(set(unknown)))
            + ". Supported: "
            + ", ".join(TRIAGE_INCLUDES),
        )
    try:
        issue_obj = await _find_or_sync_issue(db, issue, current_user)
    except IssueAmbiguousError as e:
        raise HTTPException(status_code=409, detail=str(e)) from e
    except IssueNotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e))

    triage: Dict[str, Any] = {}
    if requested:
        context = await _read_triage_context(db, current_user, issue)
        triage["triage_limitations"] = context.limitations
        triage["concurrency"] = context.concurrency
        if "label_catalog" in requested:
            triage["label_catalog"] = context.catalogue
            triage["complexity_scheme"] = context.complexity_scheme
            triage["risk_scheme"] = context.risk_scheme
            triage["readiness_scheme"] = context.readiness_scheme
        if "revision" in requested:
            triage["expected_revision"] = context.expected_revision
            triage["provider_issue"] = context.issue

    def build_response() -> GetIssueResponse:
        project_name = issue_obj.project.name
        organization_name = issue_obj.project.organization.name
        project_identifier = issue_obj.project.identifier or issue_obj.project.slug

        # Get compliance results using CRUD layer
        compliance_results = crud_issue_compliance_result.get_for_issue(
            db, issue_id=issue_obj.id, account_id=str(current_user.account_id)
        )
        settings = get_settings()
        meta_data = issue_obj.meta_data or {}
        labels_list = extract_label_strings(meta_data.get("labels", []))
        assignee = _extract_assignee_name(meta_data.get("assignee"))

        return GetIssueResponse(
            id=str(issue_obj.id),
            external_id=issue_obj.external_id,
            key=issue_obj.key,
            title=issue_obj.title,
            description=issue_obj.description,
            status=issue_obj.status,
            priority=issue_obj.priority,
            organization=organization_name,
            project=project_name,
            project_id=str(issue_obj.project_id),
            project_identifier=project_identifier,
            url=_issue_web_url(issue_obj, settings.preloop_url),
            created_at=issue_obj.created_at,
            updated_at=issue_obj.updated_at,
            meta_data=meta_data,
            labels=labels_list,
            assignee=assignee,
            compliance_results=_enrich_compliance_results(compliance_results),
            **triage,
        )

    return await run_db_off_loop(build_response, session=db)


@_with_tool_db
async def create_issue(
    project: str,
    title: str,
    description: str,
    labels: Optional[List[str]] = None,
    assignee: Optional[str] = None,
    priority: Optional[str] = None,
    status: Optional[str] = None,
    prevent_duplicates: bool = True,
) -> CreateIssueResponse:
    """
    Handles the 'create_issue' tool call.
    """
    db = _get_tool_db()
    current_user = await _tool_user(db)
    await _require_issue_create(db=db, current_user=current_user)
    project_obj = crud_project.get_by_slug_or_identifier(
        db, slug_or_identifier=project, account_id=str(current_user.account_id)
    )
    if not project_obj:
        raise HTTPException(status_code=404, detail=f"Project '{project}' not found.")

    report_run = _guard_delivery_report_write(
        db, current_user, tool="create_issue", target=project, status=status
    )
    if report_run is not None:
        # A follow-up the report opens carries its label and the report link.
        from preloop.services.delivery_report_actions import (
            account_policy,
            report_link,
        )

        label = account_policy(
            db, account_id=current_user.account_id
        ).tracker_writes.follow_up_label
        labels = [*(labels or []), *([] if label in (labels or []) else [label])]
        description = (
            f"{description}\n\nProposed by the Delivery Report "
            f"({report_link(report_run)})."
        )

    if prevent_duplicates:
        combined_text = f"{title}\n\n{description}"
        try:
            search_response = await perform_search(
                query=combined_text,
                embedding_type="issue",
                project=project_obj.slug or project_obj.identifier,
                search_type="similarity",
                limit=5,
                db=db,
                current_user=current_user,
            )
            search_results = search_response.results
        except Exception as e:
            logger.error(
                f"Similarity search failed during duplicate check: {type(e).__name__}"
            )
            search_results = []

        if search_results:
            detector = DuplicateDetector()
            potential_duplicates = [r.model_dump() for r in search_results]
            decision = await detector.check_duplicates(
                new_title=title,
                new_description=description,
                potential_duplicates=potential_duplicates,
            )

            if decision.get("status") == "duplicate":
                dup_issue = decision.get("duplicate_issue", {})
                return CreateIssueResponse(
                    issue_id=dup_issue.get("id", "Unknown"),
                    status="existing_duplicate_found",
                    message=f"Duplicate detection found a likely match: {dup_issue.get('key')}",
                    url=dup_issue.get("url"),
                )

    issue_create_schema = IssueCreate(
        project=project_obj.slug or project_obj.identifier,
        title=title,
        description=description,
        project_id=str(project_obj.id),
        labels=labels,
        assignee=assignee,
        priority=priority,
        status=status,
    )

    try:
        created_issue = await api_create_issue(
            issue=issue_create_schema, db=db, current_user=current_user
        )
        return CreateIssueResponse(
            issue_id=created_issue.id,
            status="created",
            message="Successfully created new issue.",
            url=created_issue.url,
        )
    except HTTPException as e:
        raise e
    except Exception as e:
        logger.error(f"Failed to create issue: {type(e).__name__}")
        raise HTTPException(status_code=500, detail="Failed to create issue.")


@_with_tool_db
async def update_issue(
    issue: str,
    title: Optional[str] = None,
    description: Optional[str] = None,
    status: Optional[str] = None,
    priority: Optional[str] = None,
    assignee: Optional[str] = None,
    labels: Optional[List[str]] = None,
    add_reaction: Optional[str] = None,
    remove_reaction: Optional[str] = None,
    expected_revision: Optional[str] = None,
    assessment: Optional[str] = None,
    complexity_label: Optional[str] = None,
    risk_label: Optional[str] = None,
    readiness_label: Optional[str] = None,
) -> UpdateIssueResponse | IssueTriageResult:
    """
    Handles the 'update_issue' tool call.

    ``expected_revision`` plus ``assessment`` switch the call to the managed
    triage write: the assessment replaces one managed section and preserves
    the human text around it, ``complexity_label``, ``risk_label`` and
    ``readiness_label`` each move only labels in their recognized family, and the return value is a triage receipt
    instead of the plain update response. Take ``expected_revision`` from
    ``get_issue(issue, include=["revision"])``.
    """
    db = _get_tool_db()
    current_user = await _tool_user(db)
    edits = {
        "title": title,
        "description": description,
        "priority": priority,
        "assignee": assignee,
        "labels": labels,
        "add_reaction": add_reaction,
        "remove_reaction": remove_reaction,
        "expected_revision": expected_revision,
        "assessment": assessment,
        "complexity_label": complexity_label,
        "risk_label": risk_label,
        "readiness_label": readiness_label,
    }
    _guard_delivery_report_write(
        db,
        current_user,
        tool="update_issue",
        target=issue,
        status=status,
        other_fields=tuple(name for name, value in edits.items() if value is not None),
    )

    triage_requested = any(
        value is not None
        for value in (
            expected_revision,
            assessment,
            complexity_label,
            risk_label,
            readiness_label,
        )
    )
    if _triage_execution_id(db, current_user) is not None and not triage_requested:
        raise HTTPException(
            status_code=403,
            detail="Triage executions may only apply a revision-bound managed assessment",
        )
    if triage_requested:
        if expected_revision is None or assessment is None:
            raise HTTPException(
                status_code=422,
                detail=(
                    "A triage write needs both expected_revision and "
                    "assessment. Read them with get_issue(issue, "
                    'include=["revision"]).'
                ),
            )
        conflicting = sorted(
            name
            for name, value in (
                ("description", description),
                ("status", status),
                ("priority", priority),
                ("assignee", assignee),
                ("labels", labels),
                ("add_reaction", add_reaction),
                ("remove_reaction", remove_reaction),
            )
            if value is not None
        )
        if conflicting:
            raise HTTPException(
                status_code=422,
                detail=(
                    "A triage write manages issue content and triage "
                    "labels only. Remove " + ", ".join(conflicting) + " or "
                    "make that change in a separate update_issue call."
                ),
            )
        return await _apply_authorized_issue_triage(
            db=db,
            current_user=current_user,
            issue=issue,
            expected_revision=expected_revision,
            complexity_label=complexity_label,
            risk_label=risk_label,
            readiness_label=readiness_label,
            assessment=assessment,
            title=title,
        )

    await _require_issue_edit(db=db, current_user=current_user)
    try:
        issue_obj = await _find_or_sync_issue(db, issue, current_user)
    except IssueAmbiguousError as e:
        raise HTTPException(status_code=409, detail=str(e)) from e
    except IssueNotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e))

    # --- Prepare Update Payload for Tracker ---
    # Use the base IssueUpdate schema expected by the tracker client
    issue_update = IssueUpdate()
    if title:
        issue_update.title = title
    if description:
        issue_update.description = description
    if status:
        issue_update.status = status
    if priority:
        issue_update.priority = priority
    if labels:
        issue_update.labels = labels
    if assignee:
        issue_update.assignee = assignee
    # Filter out None values, as tracker clients might interpret None as "clear this field"
    update_data_for_tracker = issue_update.model_dump(exclude_unset=True)

    has_reactions = bool(add_reaction or remove_reaction)
    if not update_data_for_tracker and not has_reactions:
        logger.info(
            f"No fields provided to update for issue {issue_obj.id}. Skipping tracker update."
        )
    else:
        # --- Call Tracker Client ---
        tracker_client = await get_tracker_client(
            issue_obj.project.organization_id, issue_obj.project_id, db, current_user
        )

        if not issue_obj.external_id:
            logger.error(
                f"Cannot update issue {issue_obj.id} in tracker: Missing external_id."
            )
            raise HTTPException(
                status_code=400,
                detail="Cannot update issue in tracker: Missing external identifier.",
            )

        if tracker_client.tracker_type == "gitlab" and not issue_obj.key:
            raise HTTPException(400, "Missing GitLab issue key.")
        issue_repo_id = issue_obj.key if issue_obj.key else issue_obj.external_id
        issue_number = (
            issue_obj.key.split("#")[-1]
            if issue_obj.key and "#" in str(issue_obj.key)
            else issue_obj.external_id
        )

        if has_reactions:
            try:
                platform = (tracker_client.tracker_type or "").lower()
                if platform == "github":
                    if add_reaction:
                        await tracker_client.add_issue_reaction(
                            issue_number=str(issue_number),
                            reaction=add_reaction,
                        )
                    if remove_reaction:
                        await tracker_client.remove_issue_reaction(
                            issue_number=str(issue_number),
                            reaction=remove_reaction,
                        )
                elif platform == "gitlab":
                    raise HTTPException(
                        status_code=400,
                        detail="Issue reactions are not supported on GitLab. Use update_pull_request on the merge request instead.",
                    )
                else:
                    raise HTTPException(
                        status_code=400,
                        detail=f"Issue reactions are not supported on {platform}.",
                    )
            except HTTPException:
                raise
            except Exception as e:
                logger.error(
                    f"Error updating issue reaction on {issue_obj.external_id}: {type(e).__name__}"
                )
                raise HTTPException(
                    status_code=502,
                    detail=f"Failed to update issue reaction: {str(e)}",
                )

        if update_data_for_tracker:
            try:
                logger.info(
                    "Updating tracker issue: field_keys=%s",
                    sorted(update_data_for_tracker),
                )
                await tracker_client.update_issue(
                    issue_repo_id, IssueUpdate(**update_data_for_tracker)
                )
                logger.info(
                    f"Successfully updated issue {issue_obj.external_id} via tracker client."
                )
            except NotImplementedError:
                logger.warning(
                    f"Tracker type {tracker_client.tracker_type} does not support updating issues."
                )
            except Exception as e:
                logger.error(
                    f"Error updating issue {issue_obj.external_id} via tracker client: {type(e).__name__}"
                )
                raise HTTPException(
                    status_code=502,
                    detail=f"Failed to update issue in the external tracker: {str(e)}",
                )

        # --- Update Local DB ---
        # Prepare data for local DB update using the IssueUpdate model
        update_data_for_db = issue_update.model_dump(exclude_unset=True)

        if not update_data_for_db:
            logger.info(
                f"No fields provided to update for issue {issue_obj.id} in local DB."
            )
            # If we skipped tracker update due to no data, we might skip DB update too,
            # or just proceed to return the current state.
        else:
            try:
                logger.info(
                    "Updating local issue: field_keys=%s", sorted(update_data_for_db)
                )
                # Update the local database record
                # Note: crud_issue.update expects the db object, the existing db_obj, and the update obj (Pydantic model or dict)
                updated_issue_db = crud_issue.update(
                    db=db, db_obj=issue_obj, obj_in=update_data_for_db
                )
                db.commit()
                db.refresh(
                    updated_issue_db
                )  # Ensure we have the latest data including timestamps
                issue_obj = updated_issue_db  # Use the updated object going forward
                logger.info(f"Successfully updated issue {issue_obj.id} in local DB.")
            except SQLAlchemyError as e:
                db.rollback()
                logger.error(
                    f"Database error updating issue {issue_obj.id}: {type(e).__name__}"
                )
                raise HTTPException(
                    status_code=500, detail="Database error during issue update."
                )

        # --- Format Response ---
        # Fetch potentially updated metadata or related objects if necessary
        # Re-fetch project/org in case their names changed (unlikely but possible)
        # Use a joined load to potentially optimize if project/org were frequently changing,
        # but simple re-fetch is fine for now.
        db.refresh(
            issue_obj
        )  # Refresh again after potential commit/refresh inside update block
        project = crud_project.get(
            db, id=issue_obj.project_id, account_id=str(current_user.account_id)
        )  # Re-fetch
        organization = (
            crud_organization.get(
                db, id=project.organization_id, account_id=str(current_user.account_id)
            )
            if project
            else None
        )  # Re-fetch safely

        if not project or not organization:
            logger.error(
                f"Data inconsistency after update: Project or Organization missing for issue {issue.id}"
            )
            # Fallback response data
            project_name, org_name, project_slug = (
                "Error: Missing Project",
                "Error: Missing Organization",
                "error",
            )
        else:
            project_name, org_name, project_slug = (
                project.name,
                organization.name,
                project.slug,
            )

        meta_data = issue_obj.meta_data or {}
        labels_list = (
            extract_label_strings(meta_data.get("labels", []))
            if isinstance(meta_data, dict)
            else []
        )
        assignee = (
            _extract_assignee_name(meta_data.get("assignee"))
            if isinstance(meta_data, dict)
            else None
        )

    # Get compliance results using CRUD layer
    compliance_results = crud_issue_compliance_result.get_for_issue(
        db, issue_id=issue_obj.id, account_id=str(current_user.account_id)
    )
    project_name = issue_obj.project.name
    organization_name = issue_obj.project.organization.name
    project_identifier = issue_obj.project.identifier or issue_obj.project.slug
    settings = get_settings()
    return GetIssueResponse(
        id=str(issue_obj.id),
        external_id=issue_obj.external_id,
        key=issue_obj.key,
        title=issue_obj.title,
        description=issue_obj.description,
        status=issue_obj.status,
        priority=issue_obj.priority,
        organization=organization_name,
        project=project_name,
        project_id=str(issue_obj.project_id),
        project_identifier=project_identifier,
        url=_issue_web_url(issue_obj, settings.preloop_url),
        created_at=issue_obj.created_at,
        updated_at=issue_obj.updated_at,
        meta_data=meta_data,
        labels=labels_list,
        assignee=assignee,
        compliance_results=_enrich_compliance_results(compliance_results),
    )


@_with_tool_db
async def search_issues(
    query: str,
    project: Optional[str] = None,
    target_type: Literal["issue", "comment", "all"] = "all",
    search_type: Literal["similarity", "fulltext"] = "similarity",
    limit: int = 10,
) -> ApiSearchResponse:
    """
    Handles the 'search_issues' tool call.
    """
    db = _get_tool_db()
    current_user = await _tool_user(db)
    project_obj = await run_db_off_loop(
        lambda: crud_project.get_by_slug_or_identifier(
            db, slug_or_identifier=project, account_id=str(current_user.account_id)
        ),
        session=db,
    )
    if project_obj:
        project = project_obj.slug or project_obj.identifier
    else:
        project = None
    if target_type == "all":
        target_type = None
    try:
        return await perform_search(
            query=query,
            project=project,
            embedding_type=target_type,
            limit=limit,
            search_type=search_type,
            db=db,
            current_user=current_user,
        )
    except HTTPException as e:
        raise e
    except Exception as e:
        logger.error("Search failed: error_type=%s", type(e).__name__)
        raise HTTPException(status_code=500, detail="Failed to perform search.")


@_with_tool_db
async def search(
    query: str,
    project: Optional[str] = None,
    target_type: Literal["issue", "comment", "all"] = "all",
    search_type: Literal["similarity", "fulltext"] = "similarity",
    limit: int = 10,
) -> ApiSearchResponse:
    """Deprecated alias for search_issues. Removed in 0.18.0."""
    return await search_issues(
        query=query,
        project=project,
        target_type=target_type,
        search_type=search_type,
        limit=limit,
    )


@_with_tool_db
async def estimate_compliance(
    issues: List[str],
    compliance_metric: str = "DoR",
) -> EstimateComplianceResponse:
    """
    Handles the 'estimate_compliance' tool call with enhanced parallel processing and error reporting.

    Args:
        issues: List of issue slugs/IDs/URLs to process
        compliance_metric: Name of the compliance metric to use (default: "DoR")

    Returns:
        Enhanced response with compliance results and processing metadata
    """
    # Validate input
    validated_issues = _validate_issues_input(issues)

    # Authenticate user
    db, current_user = await _get_authenticated_user(get_http_request().headers)
    settings = get_settings()

    # Process issues with controlled parallelism (max 10 concurrent)
    semaphore = asyncio.Semaphore(10)

    async def process_with_semaphore(issue_identifier: str) -> ProcessingResult:
        async with semaphore:
            return await _process_single_issue_estimate(
                issue_identifier,
                db,
                current_user,
                compliance_metric,
                settings=settings,
            )

    # Execute all tasks in parallel
    logger.info(f"Processing {len(validated_issues)} issues for compliance estimation")
    results = await asyncio.gather(
        *[
            process_with_semaphore(issue_identifier)
            for issue_identifier in validated_issues
        ],
        return_exceptions=True,
    )

    # Separate successful and failed results
    compliance_results = []
    failed_issues = []
    errors = []

    for i, result in enumerate(results):
        if isinstance(result, Exception):
            # Handle unexpected exceptions from gather
            issue_identifier = validated_issues[i]
            error_msg = _batch_error_detail(result, db, "Processing exception")
            failed_issues.append(issue_identifier)
            errors.append(f"{issue_identifier}: {error_msg}")
            logger.error(
                "Issue processing failed: issue_id=%s error_type=%s",
                issue_identifier,
                type(result).__name__,
            )
        elif result.success:
            compliance_results.append(result.data)
        else:
            failed_issues.append(result.issue_identifier)
            errors.append(f"{result.issue_identifier}: {result.error}")

    # Create processing metadata
    metadata = ProcessingMetadata(
        total_requested=len(validated_issues),
        successfully_processed=len(compliance_results),
        failed_count=len(failed_issues),
        failed_issues=failed_issues,
        errors=errors,
    )

    logger.info(
        f"Compliance estimation processing completed: "
        f"{metadata.successfully_processed}/{metadata.total_requested} successful, "
        f"{metadata.failed_count} failed"
    )

    return EstimateComplianceResponse(results=compliance_results, metadata=metadata)


async def _process_single_issue_estimate(
    issue_identifier: str,
    db,
    current_user,
    compliance_metric: str,
    settings=None,
) -> ProcessingResult:
    """Process compliance estimation for a single issue."""
    try:
        # Find the issue using our enhanced lookup
        issue_obj = _find_issue_by_identifier(
            db, issue_identifier, current_user.account_id
        )

        # Get compliance estimate
        prompt_name = (
            "dor_compliance_v1" if compliance_metric == "DoR" else compliance_metric
        )
        compliance_result = _calculate_issue_compliance(
            issue_id=issue_obj.id,
            prompt_name=prompt_name,
            db=db,
            current_user=current_user,
            settings=settings,
        )

        return ProcessingResult(
            success=True, data=compliance_result, issue_identifier=issue_identifier
        )

    except IssueNotFoundError as e:
        logger.warning(f"Issue not found: '{issue_identifier}': {type(e).__name__}")
        return ProcessingResult(
            success=False,
            error=f"Issue not found: {str(e)}",
            issue_identifier=issue_identifier,
        )
    except HTTPException as e:
        logger.warning(
            f"Could not get compliance estimate for issue '{issue_identifier}': {type(e).__name__}"
        )
        return ProcessingResult(
            success=False,
            error=_batch_error_detail(e, db, "API error"),
            issue_identifier=issue_identifier,
        )
    except Exception as e:
        logger.error(
            f"Unexpected error processing issue '{issue_identifier}': {type(e).__name__}"
        )
        return ProcessingResult(
            success=False,
            error=_batch_error_detail(e, db, "Unexpected error"),
            issue_identifier=issue_identifier,
        )


async def _process_single_issue_compliance(
    issue_identifier: str,
    db,
    current_user,
    prompt_name: str = "default",
    settings=None,
) -> ProcessingResult:
    """Process compliance improvement for a single issue."""
    try:
        # Find the issue using our enhanced lookup
        issue = _find_issue_by_identifier(db, issue_identifier, current_user.account_id)

        # Get compliance suggestion
        suggestion = api_get_compliance_suggestion(
            issue_id=issue.id,
            prompt_name=prompt_name,
            db=db,
            current_user=current_user,
            settings=settings,
        )

        # Create suggested update
        update_args = UpdateIssueRequest(
            issue=issue_identifier,
            title=suggestion.title,
            description=suggestion.description,
        )
        suggested_update = SuggestedUpdate(arguments=update_args)

        return ProcessingResult(
            success=True, data=suggested_update, issue_identifier=issue_identifier
        )

    except IssueNotFoundError as e:
        logger.warning(f"Issue not found: '{issue_identifier}': {type(e).__name__}")
        return ProcessingResult(
            success=False,
            error=f"Issue not found: {str(e)}",
            issue_identifier=issue_identifier,
        )
    except HTTPException as e:
        logger.warning(
            f"Could not get compliance suggestion for issue '{issue_identifier}': {type(e).__name__}"
        )
        return ProcessingResult(
            success=False,
            error=_batch_error_detail(e, db, "API error"),
            issue_identifier=issue_identifier,
        )
    except Exception as e:
        logger.error(
            f"Unexpected error processing issue '{issue_identifier}': {type(e).__name__}"
        )
        return ProcessingResult(
            success=False,
            error=_batch_error_detail(e, db, "Unexpected error"),
            issue_identifier=issue_identifier,
        )


@_with_tool_db
async def improve_compliance(
    issues: List[str],
    compliance_metric: str = "DoR",
) -> ImproveComplianceResponse:
    """
    Handles the 'improve_compliance' tool call with enhanced error handling and parallel processing.

    Args:
        issues: List of issue slugs/IDs/URLs to process
        compliance_metric: Name of the compliance metric to use (default: "DoR")

    Returns:
        Enhanced response with suggested updates and processing metadata
    """
    # Validate input
    validated_issues = _validate_issues_input(issues)

    # Authenticate user
    db, current_user = await _get_authenticated_user(get_http_request().headers)
    settings = get_settings()

    # Process issues with controlled parallelism (max 10 concurrent)
    semaphore = asyncio.Semaphore(10)
    prompt_name = (
        "dor_compliance_v1" if compliance_metric == "DoR" else compliance_metric
    )

    async def process_with_semaphore(issue_identifier: str) -> ProcessingResult:
        async with semaphore:
            return await _process_single_issue_compliance(
                issue_identifier,
                db,
                current_user,
                prompt_name,
                settings=settings,
            )

    # Execute all tasks in parallel
    logger.info(
        f"Processing {len(validated_issues)} issues for compliance improvements"
    )
    results = await asyncio.gather(
        *[
            process_with_semaphore(issue_identifier)
            for issue_identifier in validated_issues
        ],
        return_exceptions=True,
    )

    # Separate successful and failed results
    suggested_updates = []
    failed_issues = []
    errors = []

    for i, result in enumerate(results):
        if isinstance(result, Exception):
            # Handle unexpected exceptions from gather
            issue_identifier = validated_issues[i]
            error_msg = _batch_error_detail(result, db, "Processing exception")
            failed_issues.append(issue_identifier)
            errors.append(f"{issue_identifier}: {error_msg}")
            logger.error(
                "Issue processing failed: issue_id=%s error_type=%s",
                issue_identifier,
                type(result).__name__,
            )
        elif result.success:
            suggested_updates.append(result.data)
        else:
            failed_issues.append(result.issue_identifier)
            errors.append(f"{result.issue_identifier}: {result.error}")

    # Create processing metadata
    metadata = ProcessingMetadata(
        total_requested=len(validated_issues),
        successfully_processed=len(suggested_updates),
        failed_count=len(failed_issues),
        failed_issues=failed_issues,
        errors=errors,
    )

    logger.info(
        f"Compliance improvement processing completed: "
        f"{metadata.successfully_processed}/{metadata.total_requested} successful, "
        f"{metadata.failed_count} failed"
    )

    return ImproveComplianceResponse(
        suggested_updates=suggested_updates, metadata=metadata
    )


@_with_tool_db
async def add_comment(
    target: str,
    comment: str,
    # New parameters for inline comments
    path: Optional[str] = None,
    line: Optional[int] = None,
    side: Optional[str] = None,  # "LEFT" or "RIGHT", defaults to "RIGHT"
    in_reply_to: Optional[str] = None,
) -> "AddCommentResponse":
    """
    Handles the 'add_comment' tool call.

    Adds a comment to an issue, pull request, or merge request.
    Supports inline diff comments when path and line are provided.

    Args:
        target: Issue/PR/MR identifier (URL, key, or ID).
        comment: Comment text to add.
        path: File path for inline diff comments.
        line: Line number for inline diff comments.
        side: Side of diff for inline comments - "LEFT" (old) or "RIGHT" (new).
        in_reply_to: Comment ID to reply to (for threaded replies).

    Returns:
        AddCommentResponse with comment details.
    """
    from preloop.schemas.mcp import AddCommentResponse

    db = _get_tool_db()
    current_user = await _tool_user(db)
    _guard_delivery_report_write(
        db, current_user, tool="add_comment", target=target.strip()
    )

    target = target.strip()

    # Validate that path and line must be provided together for inline comments
    if (path is not None and line is None) or (path is None and line is not None):
        raise HTTPException(
            status_code=400,
            detail="For inline comments, both 'path' and 'line' must be provided together. "
            "Received only one of them.",
        )

    # Validate side parameter only for inline comments (when path and line provided)
    # For non-inline comments, the side parameter is ignored
    if path is not None and line is not None:
        # This is an inline comment - validate/default the side parameter
        if side is None:
            side = "RIGHT"
        elif side not in ("LEFT", "RIGHT"):
            raise HTTPException(
                status_code=400,
                detail="Invalid side parameter. Must be 'LEFT' or 'RIGHT'.",
            )

    # Detect if target is a PR/MR URL and handle separately
    is_pull_request = False
    is_merge_request = False
    project_path = None
    pr_mr_number = None
    platform: Optional[Literal["github", "gitlab", "bitbucket", "azure_devops"]] = None

    if target.startswith("http"):
        # Detect platform from URL
        try:
            platform = _detect_platform_from_url(target)
        except ValueError:
            # Unrecognized tracker URL; continue with path-based heuristics below.
            pass

        # GitHub PR URL: https://github.com/owner/repo/pull/123
        # Use hostname-derived platform (not substring match) to avoid host confusion.
        if platform == "github" and "/pull/" in target:
            is_pull_request = True
            gh = _parse_pr_key_from_url(_normalize_url(target))
            if gh:
                pr_mr_number = gh["pr_number"]
                project_path = gh["project_path"]
                logger.info(f"Detected GitHub PR: {project_path}#{pr_mr_number}")
        # GitLab MR URL: https://gitlab.com/owner/repo/-/merge_requests/1
        # Also handles self-hosted GitLab where platform was detected via URL patterns
        # (e.g., https://git.example.com/owner/repo/-/merge_requests/123)
        # platform is set from _detect_platform_from_url which checks for /merge_requests/ pattern
        elif platform == "azure_devops" and "/pullrequest/" in target.lower():
            is_pull_request = True
            azure = _parse_pr_key_from_url(_normalize_url(target))
            if azure:
                pr_mr_number = azure["pr_number"]
                project_path = azure["project_path"]
                logger.info(f"Detected Azure DevOps PR: {project_path}!{pr_mr_number}")
        elif platform == "bitbucket" and "/pull-requests/" in target:
            is_pull_request = True
            bb = _parse_pr_key_from_url(_normalize_url(target))
            if bb:
                pr_mr_number = bb["pr_number"]
                project_path = bb["project_path"]
                logger.info(f"Detected Bitbucket PR: {project_path}#{pr_mr_number}")
        elif (
            platform == "gitlab"
            and "/merge_requests/" in urlparse(target).path
            and not parse_issue_url(target)
        ):
            is_merge_request = True
            # Ignores trailing pages (/diffs) and fragments (#note_1).
            mr = _parse_pr_key_from_url(_normalize_url(target))
            if mr:
                pr_mr_number = mr["pr_number"]
                project_path = mr["project_path"]
                logger.info(f"Detected GitLab MR: {project_path}!{pr_mr_number}")
    # GitLab's own merge request reference: group/sub/project!123 or !123.
    elif re.fullmatch(r"[^\s!#]*![1-9][0-9]*", target):
        is_merge_request = True
        platform = "gitlab"
        project_path, pr_mr_number = target.rsplit("!", 1)
    # Parse slug format for PRs/MRs: owner/repo#123 or repo#123. An Azure
    # Boards key has the same shape and takes the issue path below.
    elif "#" in target and not _azure_work_item_target(
        db, target, current_user.account_id
    ):
        slug_parts = target.split("#")
        pr_mr_number = slug_parts[1]
        project_path = slug_parts[0]
        logger.info(f"Detected PR/MR slug format: {project_path}#{pr_mr_number}")

    # General # references may name an issue or a PR. Explicit review comments
    # and ! references retain PR/MR routing; GitHub's issues API distinguishes
    # pull requests with its pull_request field.
    resolved_issue = None
    if (
        not target.startswith("http")
        and re.fullmatch(r"[^#\s]+/[^#]+#[1-9][0-9]*", target)
        and path is None
        and in_reply_to is None
    ):
        candidates = crud_project.list_by_repository_path(
            db,
            account_id=current_user.account_id,
            path=target.rsplit("#", 1)[0],
            tracker_types=["github", "gitlab"],
        )
        if candidates or _azure_work_item_target(db, target, current_user.account_id):
            await _require_issue_edit(db=db, current_user=current_user)
            if len(candidates) > 1:
                raise HTTPException(
                    409, "Issue project is ambiguous; pass an issue URL."
                )
            try:
                resolved_issue = await _find_or_sync_issue(db, target, current_user)
                project_path = pr_mr_number = None
            except IssueIsPullRequestError:
                pass  # Continue through the PR comment path below.
            except IssueAmbiguousError as exc:
                raise HTTPException(409, str(exc)) from exc
            except IssueNotFoundError as exc:
                raise HTTPException(404, str(exc)) from exc

    if pr_mr_number:
        _tracker_id(require_number, pr_mr_number, "pull or merge request")

    # Handle PR/MR comments separately
    if is_pull_request or is_merge_request or (project_path and pr_mr_number):
        # Find the project
        if is_merge_request:
            if not pr_mr_number:
                raise HTTPException(400, "Invalid GitLab merge request reference.")
            project_obj = _find_pr_project(
                db, current_user, _parse_pr_identifier(target), target
            )
            if target.startswith("http"):
                _require_gitlab_write_host(project_obj, target)
        elif project_path:
            project_obj = crud_project.get_by_slug_or_identifier(
                db,
                slug_or_identifier=project_path,
                account_id=str(current_user.account_id),
            )
            if not project_obj:
                # Case-insensitive path, or a URL under a relative URL root.
                matches = _projects_for_path(
                    db,
                    str(current_user.account_id),
                    project_path,
                    platform,
                    target.startswith("http"),
                )
                project_obj = matches[0] if len(matches) == 1 else None
            if not project_obj:
                raise HTTPException(
                    status_code=404,
                    detail=f"Project {project_path!r} is not synced in this account.",
                )
        else:
            raise HTTPException(
                status_code=400,
                detail="Could not parse project path from PR/MR identifier",
            )

        # Get tracker client
        tracker_client = await get_tracker_client(
            project_obj.organization_id, project_obj.id, db, current_user
        )
        if is_merge_request and tracker_client.tracker_type != "gitlab":
            raise HTTPException(400, "Expected a GitLab merge request project.")
        if tracker_client.tracker_type == "gitlab" and not is_merge_request:
            # Short project#IID references and review arguments must never
            # convert an issue into a merge request.
            if not pr_mr_number or not re.fullmatch(r"[1-9][0-9]*", pr_mr_number):
                raise HTTPException(400, "Invalid GitLab issue reference.")
            await _require_issue_edit(db=db, current_user=current_user)
            if path is not None or in_reply_to is not None:
                raise HTTPException(400, "Use a GitLab !IID for review comments.")
        if is_merge_request or (tracker_client.tracker_type or "").lower() == "github":
            await _check_approval_summary(
                db,
                current_user,
                comment,
                _review_receipt_repository(
                    _resolved_project_path(project_path, project_obj),
                    None,
                    None,
                    project_obj,
                )
                or "",
                pr_mr_number,
                tracker_client,
            )
        # Release the read transaction before the external tracker request.
        db.close()

        if (tracker_client.tracker_type or "").lower() == "azure_devops":
            return await _run_bitbucket(
                f"add comment to {pr_mr_number}",
                mcp_azure_devops.add_comment(
                    tracker_client,
                    pr_mr_number,
                    comment,
                    path=path,
                    line=line,
                    side=side,
                    in_reply_to=in_reply_to,
                ),
                "Azure DevOps",
            )
        if (tracker_client.tracker_type or "").lower() == "bitbucket":
            return await _run_bitbucket(
                f"add comment to {pr_mr_number}",
                mcp_bitbucket.add_comment(
                    tracker_client,
                    pr_mr_number,
                    comment,
                    path=path,
                    line=line,
                    side=side,
                    in_reply_to=in_reply_to,
                ),
            )

        # Determine platform from tracker if not yet known
        if platform is None:
            if tracker_client.tracker_type.lower() == "github":
                platform = "github"
            elif tracker_client.tracker_type.lower() == "gitlab":
                platform = "gitlab"

        if in_reply_to:
            in_reply_to = _tracker_id(
                require_number if platform == "github" else require_token,
                in_reply_to,
                "comment",
            )
        target_id = pr_mr_number

        try:
            # Handle inline comments (path and line provided)
            if path and line is not None:
                # Inline comments are only supported on GitHub and GitLab PRs/MRs
                if platform not in ("github", "gitlab"):
                    raise HTTPException(
                        status_code=400,
                        detail=f"Inline comments (path/line) are only supported for "
                        f"GitHub and GitLab pull/merge requests. "
                        f"Tracker type '{tracker_client.tracker_type}' does not support this feature.",
                    )

                if platform == "github":
                    # If replying to an existing review comment, use threaded reply
                    if in_reply_to:
                        logger.info(
                            f"Replying to review comment {in_reply_to} on GitHub PR {target_id}"
                        )
                        reply_result = await tracker_client.reply_to_review_comment(
                            pr_number=target_id,
                            comment_id=in_reply_to,
                            body=comment,
                        )
                        return AddCommentResponse(
                            comment_id=str(reply_result.get("id", "")),
                            status="created",
                            message=f"Successfully replied to comment {in_reply_to} on PR {target_id}",
                            url=reply_result.get("html_url"),
                        )

                    # Otherwise, create a new inline comment
                    logger.info(
                        f"Adding inline comment to GitHub PR {target_id} "
                        f"at {path}:{line}"
                    )
                    inline_comment = {
                        "path": path,
                        "line": line,
                        "body": comment,
                        "side": side,
                    }

                    review_result = await tracker_client.submit_pull_request_review(
                        pr_number=target_id,
                        body="Inline comment",  # GitHub requires non-empty body for COMMENT reviews
                        event="COMMENT",
                        comments=[inline_comment],
                    )

                    # Fetch the actual comment ID from the review
                    # The review response contains the review ID, not the comment ID
                    # We need to fetch the review's comments to get the actual comment ID
                    review_id = str(review_result.get("id", ""))
                    comment_id = (
                        review_id  # Fallback to review ID if we can't get comment
                    )
                    comment_url = review_result.get("html_url")

                    try:
                        review_comments = await tracker_client.get_review_comments(
                            pr_number=target_id,
                            review_id=review_id,
                        )
                        if review_comments:
                            # Get the first (and should be only) comment from this review
                            comment_id = review_comments[0].get("id", review_id)
                            comment_url = review_comments[0].get(
                                "html_url", comment_url
                            )
                    except Exception as e:
                        logger.warning(
                            f"Could not fetch review comment ID, using review ID: {type(e).__name__}"
                        )

                    return AddCommentResponse(
                        comment_id=str(comment_id),
                        status="created",
                        message=f"Successfully added inline comment to PR {target_id} at {path}:{line}",
                        url=comment_url,
                    )

                else:  # GitLab (explicitly checked above)
                    # If replying to an existing discussion, add a note to it
                    if in_reply_to:
                        logger.info(
                            f"Replying to discussion {in_reply_to} on GitLab MR {target_id}"
                        )
                        reply_result = await tracker_client.reply_to_mr_discussion(
                            mr_iid=target_id,
                            discussion_id=in_reply_to,
                            body=comment,
                        )
                        return AddCommentResponse(
                            comment_id=str(reply_result.get("id", "")),
                            status="created",
                            message=f"Successfully replied to discussion {in_reply_to} on MR {target_id}",
                            url=None,
                        )

                    # GitLab inline diff comments require position data (base_sha,
                    # start_sha, head_sha, new_path, new_line) which is not available
                    # in this context. Degrade gracefully: create a general discussion
                    # that references the file/line in the body text (same fallback
                    # update_pull_request uses for review_comments).
                    logger.info(
                        f"GitLab inline comment on MR {target_id} at {path}:{line} "
                        "falling back to general discussion (no diff position data)"
                    )
                    discussion_result = await tracker_client.create_mr_discussion(
                        mr_iid=target_id,
                        body=f"**{path}:{line}**\n\n{comment}",
                    )
                    return AddCommentResponse(
                        comment_id=str(discussion_result.get("id", "")),
                        status="created",
                        message=(
                            f"Added comment to MR {target_id} as a general discussion "
                            f"referencing {path}:{line} (GitLab inline diff positioning "
                            "requires diff position data which is not available)"
                        ),
                        url=None,
                    )

            # Regular PR/MR comment (not inline)
            else:
                # Handle threaded replies
                if in_reply_to:
                    # Threaded replies are only supported on GitHub and GitLab
                    if platform not in ("github", "gitlab"):
                        raise HTTPException(
                            status_code=400,
                            detail=f"Threaded replies (in_reply_to) are only supported for "
                            f"GitHub and GitLab pull/merge requests. "
                            f"Tracker type '{tracker_client.tracker_type}' does not support this feature.",
                        )

                    if platform == "github":
                        # GitHub: reply to a review comment
                        logger.info(
                            f"Replying to comment {in_reply_to} on GitHub PR {target_id}"
                        )
                        reply_result = await tracker_client.reply_to_review_comment(
                            pr_number=target_id,
                            comment_id=in_reply_to,
                            body=comment,
                        )
                        return AddCommentResponse(
                            comment_id=str(reply_result.get("id", "")),
                            status="created",
                            message=f"Successfully replied to comment {in_reply_to} on PR {target_id}",
                            url=reply_result.get("html_url"),
                        )
                    else:  # GitLab (explicitly checked above)
                        # GitLab: reply to a discussion
                        logger.info(
                            f"Replying to discussion {in_reply_to} on GitLab MR {target_id}"
                        )
                        reply_result = await tracker_client.reply_to_mr_discussion(
                            mr_iid=target_id,
                            discussion_id=in_reply_to,
                            body=comment,
                        )
                        return AddCommentResponse(
                            comment_id=str(reply_result.get("id", "")),
                            status="created",
                            message=f"Successfully replied to discussion {in_reply_to} on MR {target_id}",
                            url=None,
                        )

                logger.info(f"Adding comment to {target_id} via tracker client")
                reference = target_id
                if platform == "gitlab":
                    reference = f"!{target_id}" if is_merge_request else f"#{target_id}"
                created_comment = await tracker_client.add_comment(reference, comment)
                logger.info(f"Successfully added comment to {target_id}")

                return AddCommentResponse(
                    comment_id=str(created_comment.id),
                    status="created",
                    message=f"Successfully added comment to {target_id}",
                    url=created_comment.meta_data.get("url")
                    if hasattr(created_comment, "meta_data")
                    else None,
                )

        except NotImplementedError:
            logger.warning(
                f"Tracker type {tracker_client.tracker_type} does not support "
                "adding comments."
            )
            raise HTTPException(
                status_code=501,
                detail="Adding comments not supported by this tracker type.",
            )
        except HTTPException:
            # Re-raise HTTPException without wrapping
            raise
        except Exception as e:
            logger.error(
                f"Error adding comment to {target_id} via tracker client: {type(e).__name__}"
            )
            raise HTTPException(
                status_code=502,
                detail=f"Failed to add comment to the external tracker: {str(e)}",
            )

    else:
        # This is a regular issue. The lookup parses tracker URLs (GitHub,
        # GitLab /-/issues/ and /-/work_items/, Jira) to an exact key itself.
        issue_obj = resolved_issue
        if issue_obj is None:
            await _require_issue_edit(db=db, current_user=current_user)
            try:
                issue_obj = await _find_or_sync_issue(db, target, current_user)
            except IssueAmbiguousError as e:
                raise HTTPException(status_code=409, detail=str(e)) from e
            except IssueNotFoundError as e:
                raise HTTPException(status_code=404, detail=str(e)) from e

        # Get tracker client
        tracker_client = await get_tracker_client(
            issue_obj.project.organization_id, issue_obj.project_id, db, current_user
        )

        if tracker_client.tracker_type == "gitlab":
            if path is not None or in_reply_to is not None:
                raise HTTPException(400, "Use a GitLab !IID for review comments.")
            if not issue_obj.key or "#" not in issue_obj.key:
                raise HTTPException(400, "Missing GitLab issue key.")
        if not issue_obj.external_id and not issue_obj.key:
            logger.error(
                f"Cannot add comment to {target}: Missing external_id and key."
            )
            raise HTTPException(
                status_code=400,
                detail="Cannot add comment: Missing external identifier.",
            )

        target_id = issue_obj.key if issue_obj.key else issue_obj.external_id
        db.close()

        try:
            logger.info(f"Adding comment to issue {target_id} via tracker client")
            created_comment = await tracker_client.add_comment(target_id, comment)
            logger.info(f"Successfully added comment to issue {target_id}")

            return AddCommentResponse(
                comment_id=str(created_comment.id),
                status="created",
                message=f"Successfully added comment to {target_id}",
                url=created_comment.meta_data.get("url")
                if hasattr(created_comment, "meta_data")
                else None,
            )
        except NotImplementedError:
            logger.warning(
                f"Tracker type {tracker_client.tracker_type} does not support "
                "adding comments."
            )
            raise HTTPException(
                status_code=501,
                detail="Adding comments not supported by this tracker type.",
            )
        except HTTPException:
            # Re-raise HTTPException without wrapping
            raise
        except Exception as e:
            logger.error(
                f"Error adding comment to {target_id} via tracker client: {type(e).__name__}"
            )
            raise HTTPException(
                status_code=502,
                detail=f"Failed to add comment to the external tracker: {str(e)}",
            )


@_with_tool_db
async def get_pull_request(
    pull_request: Union[str, int],
    include_comments: bool = True,
    include_diff: bool = True,
    project: Optional[str] = None,
) -> "PullRequestResponse":
    """
    Handles the 'get_pull_request' tool call.

    Gets details of a GitHub pull request or GitLab merge request.
    Auto-detects the platform from the URL.

    Args:
        pull_request: PR/MR reference; see ``PR_REFERENCE_FORMS``.
        include_comments: Whether to include comments in the response.
        include_diff: Whether to include diff/changes in the response.
        project: Optional project path that a bare number belongs to.

    Returns:
        PullRequestResponse with PR/MR details.
    """
    from preloop.schemas.mcp import PullRequestResponse

    db, current_user = await _get_authenticated_user(get_http_request().headers)

    project_obj, pr_info = await run_db_off_loop(
        lambda: _resolve_pull_request_target(
            db,
            current_user,
            pull_request,
            project=project,
            trigger_project_id=_flow_run_trigger_project_id(db, current_user),
        ),
        session=db,
    )
    pr_number = pr_info["pr_number"]
    project_path = _resolved_project_path(pr_info["project_path"], project_obj)
    owner = pr_info["owner"]
    repo = pr_info["repo"]
    platform: Optional[Literal["github", "gitlab", "bitbucket", "azure_devops"]] = (
        pr_info["platform"]
    )

    # Get tracker client
    tracker_client = await _pull_request_client(
        db, current_user, project_obj, pull_request
    )
    # Client configuration is materialized; provider I/O needs no DB checkout.
    db.close()

    if (tracker_client.tracker_type or "").lower() == "azure_devops":
        return await _run_bitbucket(
            f"get pull request {pr_number}",
            mcp_azure_devops.get_pull_request(
                tracker_client,
                pr_number,
                include_comments=include_comments,
                include_diff=include_diff,
            ),
            "Azure DevOps",
            repository=project_path,
        )
    if (tracker_client.tracker_type or "").lower() == "bitbucket":
        return await _run_bitbucket(
            f"get pull request {pr_number}",
            mcp_bitbucket.get_pull_request(
                tracker_client,
                pr_number,
                include_comments=include_comments,
                include_diff=include_diff,
            ),
            repository=project_path,
        )

    # Determine platform from tracker if not yet known
    if platform is None:
        platform = (
            "github" if tracker_client.tracker_type.lower() == "github" else "gitlab"
        )

    try:
        if platform == "github":
            logger.info(f"Getting GitHub pull request {pr_number}")
            pr_data = await tracker_client.get_pull_request(pr_number)

            # The tracker method already fetches comments by default.
            # Strip them if not requested to avoid unnecessary data transfer.
            if not include_comments:
                pr_data["comments"] = []
            else:
                # Optionally fetch additional comments via dedicated method
                # (tracker.get_pull_request already includes comments, but this
                # could be used for more detailed filtering in the future)
                pass

            # Include diff if already in pr_data or requested
            if not include_diff and "changes" in pr_data:
                pr_data["changes"] = None

            logger.info(f"Successfully retrieved pull request {pr_number}")
            return PullRequestResponse(**pr_data)

        else:  # GitLab
            logger.info(f"Getting GitLab merge request {pr_number}")
            mr_data = await tracker_client.get_merge_request(pr_number)

            # The tracker method already fetches comments/discussions by default.
            # Strip them if not requested to avoid unnecessary data transfer.
            if not include_comments:
                mr_data["comments"] = []
            else:
                # Optionally fetch additional discussions via dedicated method
                pass

            # Include diff if already in mr_data or requested
            if not include_diff and "changes" in mr_data:
                mr_data["changes"] = None

            logger.info(f"Successfully retrieved merge request {pr_number}")

            # Map GitLab MR fields to PullRequestResponse format for consistency
            return PullRequestResponse(
                id=mr_data.get("id", ""),
                number=mr_data.get("iid", 0),
                title=mr_data.get("title", ""),
                description=mr_data.get("description"),
                state=mr_data.get("state", ""),
                author=mr_data.get("author"),
                gitlab_independent_reviewer=mr_data.get("gitlab_independent_reviewer"),
                assignees=mr_data.get("assignees", []),
                reviewers=mr_data.get("reviewers", []),
                labels=mr_data.get("labels", []),
                url=mr_data.get("url", ""),
                source_branch=mr_data.get("source_branch"),
                target_branch=mr_data.get("target_branch"),
                created_at=mr_data.get("created_at"),
                updated_at=mr_data.get("updated_at"),
                merged_at=mr_data.get("merged_at"),
                head_sha=mr_data.get("head_sha"),
                merge_commit_sha=mr_data.get("merge_commit_sha"),
                checks=mr_data.get("checks", []),
                is_draft=mr_data.get("work_in_progress", False),
                comments=mr_data.get("comments", []),
                changes=mr_data.get("changes"),
            )

    except Exception as e:
        if refusal := _tracker_not_found(
            e, "get pull request/merge request", f"{project_path}#{pr_number}"
        ):
            raise refusal from e
        logger.error(
            f"Error getting pull request/merge request {pr_number}: {type(e).__name__}"
        )
        raise HTTPException(
            status_code=502,
            detail=f"Failed to get pull request/merge request: {str(e)}",
        )


class GitLabApprovalDenied(HTTPException):
    """The upstream integration cannot apply this approval change."""

    def __init__(self, detail: str | None = None, status_code: int = 403) -> None:
        super().__init__(
            status_code=status_code,
            detail=detail
            or (
                "GitLab denied the approval change. Check the connected account's "
                "API permissions, approval eligibility and any reauthentication "
                "requirement before retrying."
            ),
        )


async def _change_gitlab_approval(
    tracker: Any,
    pr_number: str,
    *,
    approve: bool,
    reviewed_commit: Optional[str] = None,
) -> dict[str, Any]:
    """Stop the review before publishing comments or a receipt on denial."""
    from preloop.sync.exceptions import (
        TrackerAuthenticationError,
        TrackerPermissionError,
        TrackerResponseError,
    )
    from preloop.sync.trackers.gitlab import GitLabApprovalIndependenceError

    try:
        if approve and reviewed_commit:
            return await tracker.approve_merge_request(
                pr_number, reviewed_commit=reviewed_commit
            )
        if approve:
            return await tracker.approve_merge_request(pr_number)
        return await tracker.unapprove_merge_request(pr_number)
    except GitLabApprovalIndependenceError as exc:
        raise GitLabApprovalDenied(
            f"{exc} No approval or comments were posted. Do not retry approval. "
            "Submit findings separately with review_action='comment' and a neutral "
            "body. Report comment only. An independent GitLab approval is required.",
            status_code=409,
        ) from None
    except ReviewedCommitMovedError as exc:
        raise _moved_commit_refusal(exc) from None
    except (TrackerAuthenticationError, TrackerPermissionError):
        raise GitLabApprovalDenied() from None
    except TrackerResponseError:
        raise GitLabApprovalDenied(
            "GitLab approval change was not confirmed. Check the MR before "
            "taking further action. Do not replay this review.",
            status_code=502,
        ) from None


def _gitlab_review_notice(body: str) -> bool:
    """Recognize standalone progress and legacy pre-summary announcements."""
    from preloop.services.review_publication import is_review_start_notice

    text = re.sub(r"<!-- preloop-review:reviewed-sha:[a-fA-F0-9]{40} -->", "", body)
    text = " ".join(text.replace("*", "").casefold().split())
    return is_review_start_notice(text) or bool(
        re.match(
            r"^(?:💬 )?(?:(?:preloop )?(?:code )?review complete\b|"
            r"preloop (?:has reviewed|has suggestions for) this (?:pr|mr)\b"
            r".*see the (?:pinned )?summary comment\b)",
            text,
        )
    )


async def _post_gitlab_review_note(
    tracker: Any, mr_iid: str, body: str, *, discussion: bool = False
) -> dict[str, Any]:
    """Post ordinary notices or resolvable findings without replaying the vote."""
    from preloop.sync.exceptions import (
        TrackerAuthenticationError,
        TrackerError,
        TrackerPermissionError,
    )

    kind = "discussion" if discussion else "review note"
    post = tracker.create_mr_discussion if discussion else tracker.create_mr_note
    try:
        return await post(mr_iid=mr_iid, body=body)
    except (TrackerAuthenticationError, TrackerPermissionError):
        raise GitLabApprovalDenied(
            f"GitLab denied the {kind}. Check the connected account's API "
            "permissions and inspect the MR for earlier writes. Do not replay "
            "the whole review."
        ) from None
    except TrackerError:
        raise GitLabApprovalDenied(
            f"GitLab {kind} delivery was not confirmed. Check the MR for "
            "partial publication and permissions. Do not replay this review.",
            status_code=502,
        ) from None


@_with_tool_db
async def update_pull_request(
    pull_request: Union[str, int],
    title: Optional[str] = None,
    description: Optional[str] = None,
    state: Optional[str] = None,
    assignees: Optional[List[str]] = None,
    reviewers: Optional[List[str]] = None,
    labels: Optional[List[str]] = None,
    draft: Optional[bool] = None,
    # Review parameters
    review_action: Optional[str] = None,  # "approve", "request_changes", "comment"
    review_body: Optional[str] = None,
    review_comments: Optional[List[Dict]] = None,  # [{path, line, body, side}]
    # Reaction parameters
    add_reaction: Optional[
        str
    ] = None,  # Emoji name to add (e.g., "eyes", "+1", "rocket")
    remove_reaction: Optional[str] = None,  # Emoji name to remove
    project: Optional[str] = None,
    reviewed_commit: Optional[str] = None,
) -> "UpdatePullRequestResponse":
    """
    Handles the 'update_pull_request' tool call.

    Updates a GitHub pull request or GitLab merge request.
    Auto-detects the platform from the URL.

    Args:
        pull_request: PR/MR reference; see ``PR_REFERENCE_FORMS``.
        title: New title for the PR/MR.
        description: New description for the PR/MR.
        state: New state ("open"/"closed" for GitHub, "close"/"reopen" for GitLab).
        assignees: List of assignee usernames.
        reviewers: List of reviewer usernames.
        labels: List of label names.
        draft: Whether to mark as draft.
        review_action: Review action - "approve", "request_changes", or "comment".
        review_body: Review summary/body text.
        review_comments: List of inline review comments, each with:
            - path: file path
            - line: line number
            - body: comment text
            - side: "LEFT" (old) or "RIGHT" (new), default "RIGHT"
        add_reaction: Emoji name to add as a reaction (e.g., "eyes", "+1", "rocket", "heart").
            GitHub uses: +1, -1, laugh, confused, heart, hooray, rocket, eyes
            GitLab uses: thumbsup, thumbsdown, smile, grinning, eyes, rocket, etc.
        remove_reaction: Emoji name to remove from reactions.
        project: Optional project path that a bare number belongs to.
        reviewed_commit: The commit an approval covers. GitHub and GitLab refuse
            the approval when the pull request has a newer one. A flow run
            started by a GitHub pull request event uses that event's commit
            when this is left out.

    Returns:
        UpdatePullRequestResponse with update status.
    """
    from preloop.schemas.mcp import UpdatePullRequestResponse
    from preloop.services.review_publication import is_review_start_notice

    approving = (review_action or "").strip().lower() == "approve"
    if (reviewed_commit or "").strip().casefold() in {"", "null"}:
        reviewed_commit = None
    if reviewed_commit and approving:
        try:
            reviewed_commit = require_commit_prefix(reviewed_commit)
        except InvalidTrackerIdError as exc:
            raise HTTPException(400, str(exc)) from exc

    db, current_user = await _get_authenticated_user(get_http_request().headers)

    project_obj, pr_info = await run_db_off_loop(
        lambda: _resolve_pull_request_target(
            db,
            current_user,
            pull_request,
            project=project,
            trigger_project_id=_flow_run_trigger_project_id(db, current_user),
        ),
        session=db,
    )
    pr_number = pr_info["pr_number"]
    project_path = _resolved_project_path(pr_info["project_path"], project_obj)
    owner = pr_info["owner"]
    repo = pr_info["repo"]
    platform: Optional[Literal["github", "gitlab", "bitbucket", "azure_devops"]] = (
        pr_info["platform"]
    )

    if platform == "gitlab" and pr_info.get("from_url"):
        _require_gitlab_write_host(project_obj, str(pull_request).strip())

    # Get tracker client
    tracker_client = await _pull_request_client(
        db, current_user, project_obj, pull_request
    )
    receipt_execution_id = _review_receipt_execution_id(db, current_user)
    # Some agents serialize an omitted optional field as the literal "null".
    # Never rename the PR to that placeholder during a flow. Preserve any
    # actual review, reaction or other field in the same call.
    if (
        receipt_execution_id
        and title is not None
        and title.strip().casefold() in {"", "null"}
    ):
        title = None
    receipt_repository = _review_receipt_repository(
        project_path, owner, repo, project_obj
    )
    provider = (tracker_client.tracker_type or "").lower()
    named_commit = reviewed_commit is not None
    if approving and named_commit and provider not in {"github", "gitlab"}:
        raise HTTPException(
            400, "reviewed_commit works with GitHub and GitLab approvals only."
        )
    if approving and not named_commit and provider == "github":
        reviewed_commit = _flow_run_reviewed_commit(
            db,
            current_user,
            execution_id=receipt_execution_id,
            repository=receipt_repository,
            pull_request=pr_number,
        )
    # Client configuration is materialized; provider I/O needs no DB checkout.
    db.close()

    def unchanged() -> UpdatePullRequestResponse:
        return UpdatePullRequestResponse(
            pull_request_id=pr_number,
            status="unchanged",
            message="No change needed. Do not repeat this call. No review was submitted. "
            "Read with get_pull_request and use review_action only for the final review. "
            "On GitHub and GitLab, use add_reaction or remove_reaction without metadata.",
        )

    # GitHub and GitLab already load current metadata when updating.
    # Bitbucket and Azure write directly, so compare only for flow edits.
    requested_state = (state or "").strip().lower()
    if (
        receipt_execution_id
        and provider in {"bitbucket", "azure_devops"}
        and (
            title is not None
            or description is not None
            or requested_state in {"open", "active"}
        )
    ):
        current = await _run_bitbucket(
            f"read pull request {pr_number}",
            tracker_client.get_pull_request(pr_number),
            "Azure DevOps" if provider == "azure_devops" else "Bitbucket",
            repository=project_path,
        )
        if title == current.get("title"):
            title = None
        if description == (current.get("description") or ""):
            description = None
        # Never suppress a refused close, merge or abandon operation.
        current_state = current.get("status" if provider == "azure_devops" else "state")
        if requested_state in {"open", "active"} and str(current_state).lower() in {
            "open",
            "active",
        }:
            state = None

    if (
        receipt_execution_id
        and not (review_action or review_comments or add_reaction or remove_reaction)
        and all(
            value is None
            for value in (
                title,
                description,
                state,
                labels,
                assignees,
                reviewers,
                draft,
            )
        )
    ):
        return unchanged()

    def record_receipt(
        provider: str,
        head_sha: Any,
        review_id: Any,
        submitted_action: Optional[str] = None,
    ) -> None:
        if not review_action:
            return
        _record_review_receipt(
            db,
            account_id=current_user.account_id,
            execution_id=receipt_execution_id,
            provider=provider,
            repository=receipt_repository,
            pull_request=pr_number,
            review_action=submitted_action or review_action,
            head_sha=head_sha,
            provider_review_id=review_id,
        )

    if provider == "azure_devops":
        azure_result = await _run_bitbucket(
            f"update pull request {pr_number}",
            mcp_azure_devops.update_pull_request(
                tracker_client,
                pr_number,
                title=title,
                description=description,
                state=state,
                assignees=assignees,
                reviewers=reviewers,
                labels=labels,
                draft=draft,
                review_action=review_action,
                review_body=review_body,
                review_comments=review_comments,
                add_reaction=add_reaction,
                remove_reaction=remove_reaction,
            ),
            "Azure DevOps",
            repository=project_path,
        )
        if (review_action or "").lower() in REVIEW_RECEIPT_ACTIONS:
            posted_id = getattr(azure_result, "pull_request_id", None)
            record_receipt(
                "azure_devops",
                None,
                posted_id if str(posted_id) != str(pr_number) else None,
            )
        return azure_result

    if provider == "bitbucket":
        bitbucket_result = await _run_bitbucket(
            f"update pull request {pr_number}",
            mcp_bitbucket.update_pull_request(
                tracker_client,
                pr_number,
                title=title,
                description=description,
                state=state,
                assignees=assignees,
                reviewers=reviewers,
                labels=labels,
                draft=draft,
                review_action=review_action,
                review_body=review_body,
                review_comments=review_comments,
                add_reaction=add_reaction,
                remove_reaction=remove_reaction,
            ),
            repository=project_path,
        )
        if (review_action or "").lower() in REVIEW_RECEIPT_ACTIONS:
            # ``pull_request_id`` carries the summary comment id when one was
            # posted, else the PR number itself, which is not a review id.
            posted_id = getattr(bitbucket_result, "pull_request_id", None)
            record_receipt(
                "bitbucket",
                None,
                posted_id if str(posted_id) != str(pr_number) else None,
            )
        return bitbucket_result

    # Determine platform from tracker if not yet known
    if platform is None:
        platform = "github" if provider == "github" else "gitlab"

    try:
        result_url = None
        result_id = None

        # Validate that review_comments requires review_action
        if review_comments and not review_action:
            raise HTTPException(
                status_code=400,
                detail="review_comments requires review_action to be set. "
                "Provide review_action='comment' (or 'approve'/'request_changes') "
                "along with review_comments.",
            )

        # Track GitLab-specific limitations encountered during the request
        gitlab_warnings: list[str] = []
        # What GitHub accepted differently from the requested review.
        github_review_warning: Optional[str] = None
        submitted_review_action = review_action
        approved_commit: Optional[str] = None

        # Handle review action if provided
        if review_action:
            review_action_lower = review_action.lower()

            # Older reviewer prompts advertise a later summary in a separate
            # GitLab note. That write can outlive a denied or timed-out summary.
            if (
                receipt_execution_id
                and platform == "gitlab"
                and review_body
                and _gitlab_review_notice(review_body)
            ):
                raise HTTPException(
                    status_code=400,
                    detail="No review was submitted. Omit the announcement. "
                    "Submit the verdict with findings or a factual assessment. "
                    "Publish the summary separately.",
                )

            # Validate every finding before a GitLab vote or discussion can land.
            for idx, comment in enumerate(review_comments or []):
                if not isinstance(comment, dict):
                    raise HTTPException(
                        status_code=400,
                        detail=f"review_comments[{idx}] must be an object, "
                        f"got {type(comment).__name__}",
                    )
                missing = [
                    key for key in ("path", "body", "line") if key not in comment
                ]
                if missing:
                    raise HTTPException(
                        status_code=400,
                        detail=f"review_comments[{idx}] is missing required "
                        f"field(s): {', '.join(missing)}. "
                        "Each comment must have 'path', 'line', and 'body'.",
                    )

            if platform == "github":
                # Map review_action to GitHub event
                event_map = {
                    "approve": "APPROVE",
                    "request_changes": "REQUEST_CHANGES",
                    "comment": "COMMENT",
                }
                event = event_map.get(review_action_lower)
                if not event:
                    raise HTTPException(
                        status_code=400,
                        detail=f"Invalid review_action: {review_action}. "
                        "Must be 'approve', 'request_changes', or 'comment'.",
                    )

                # A progress message must never create a publication receipt or
                # wake a second flow. Reject the entire write before any mutation.
                if (
                    receipt_execution_id
                    and event == "COMMENT"
                    and not review_comments
                    and is_review_start_notice(review_body)
                ):
                    raise HTTPException(
                        status_code=400,
                        detail="Do not submit a progress review. Skip the announcement "
                        "and continue with get_pull_request. Submit findings only after review.",
                    )

                # Validate that comment reviews have content
                if event == "COMMENT" and not review_body and not review_comments:
                    raise HTTPException(
                        status_code=400,
                        detail="review_action='comment' requires either review_body "
                        "or review_comments to be provided.",
                    )

                # GitHub COMMENT reviews require a non-empty body
                # If review_comments are provided without a body, use a default
                effective_body = review_body or ""
                if event == "COMMENT" and not effective_body and review_comments:
                    effective_body = "Inline comments"

                logger.info(
                    f"Submitting GitHub review for PR {pr_number} with action {event}"
                )
                review_result = await tracker_client.submit_pull_request_review(
                    pr_number=pr_number,
                    body=effective_body,
                    event=event,
                    comments=review_comments,
                    **(
                        {"reviewed_commit": reviewed_commit}
                        if event == "APPROVE" and reviewed_commit
                        else {}
                    ),
                )
                result_id = review_result.get("id")
                result_url = review_result.get("html_url")
                github_review_warning = review_result.get("warning")
                if review_result.get("downgraded_from"):
                    submitted_review_action = "comment"
                elif event == "APPROVE" and review_result.get("commit_id"):
                    approved_commit = str(review_result["commit_id"])
                logger.info(f"Successfully submitted review for PR {pr_number}")
                record_receipt(
                    "github",
                    review_result.get("commit_id"),
                    result_id,
                    submitted_review_action,
                )

            else:  # GitLab
                if review_action_lower == "approve":
                    logger.info(f"Approving GitLab MR {pr_number}")
                    approval_result = await _change_gitlab_approval(
                        tracker_client,
                        pr_number,
                        approve=True,
                        reviewed_commit=reviewed_commit,
                    )
                    result_id = approval_result.get("id")
                    if review_body:
                        await _post_gitlab_review_note(
                            tracker_client, mr_iid=pr_number, body=review_body
                        )
                    logger.info(f"Successfully approved MR {pr_number}")

                elif review_action_lower == "request_changes":
                    # GitLab doesn't have request_changes, so unapprove and add note
                    logger.info(f"Unapproving GitLab MR {pr_number} (request changes)")
                    await _change_gitlab_approval(
                        tracker_client, pr_number, approve=False
                    )

                    # Add a comment explaining the change request
                    if review_body:
                        await _post_gitlab_review_note(
                            tracker_client,
                            discussion=True,
                            mr_iid=pr_number,
                            body=f"**Changes Requested**\n\n{review_body}",
                        )
                    logger.info(f"Successfully requested changes on MR {pr_number}")

                elif review_action_lower == "comment":
                    # Validate that comment reviews have content
                    if not review_body and not review_comments:
                        raise HTTPException(
                            status_code=400,
                            detail="review_action='comment' requires either review_body "
                            "or review_comments to be provided.",
                        )
                    # Findings in review_comments get their own threads below.
                    if review_body:
                        note = await _post_gitlab_review_note(
                            tracker_client, mr_iid=pr_number, body=review_body
                        )
                        result_id = note.get("id")
                else:
                    raise HTTPException(
                        status_code=400,
                        detail=f"Invalid review_action: {review_action}. "
                        "Must be 'approve', 'request_changes', or 'comment'.",
                    )

                # Handle inline review comments for GitLab
                gitlab_review_id = result_id
                if review_comments:
                    # GitLab inline diff comments require position data (base_sha, start_sha,
                    # head_sha) which we don't have access to. Instead, create general
                    # discussions that reference the file/line in the body text.
                    gitlab_warnings.append(
                        "GitLab review_comments created as general discussions "
                        "(inline diff positioning not available)"
                    )
                    for comment in review_comments:
                        discussion = await _post_gitlab_review_note(
                            tracker_client,
                            discussion=True,
                            mr_iid=pr_number,
                            body=f"**{comment['path']}:{comment['line']}**\n\n"
                            f"{comment['body']}",
                        )
                        # Findings-only reviews have no separate verdict note.
                        gitlab_review_id = gitlab_review_id or discussion.get("id")
                record_receipt("gitlab", None, gitlab_review_id)

        # Handle PR/MR metadata updates
        # Use 'is not None' checks to allow clearing fields with empty values
        # (e.g., labels=[] to remove all labels, description="" to clear description)
        has_updates = any(
            x is not None
            for x in [title, description, state, assignees, reviewers, labels, draft]
        )

        if has_updates:
            if platform == "github":
                logger.info(f"Updating GitHub pull request {pr_number}")
                pr_data = await tracker_client.update_pull_request(
                    pr_identifier=pr_number,
                    title=title,
                    description=description,
                    state=state,
                    assignees=assignees,
                    reviewers=reviewers,
                    labels=labels,
                    draft=draft,
                )
                metadata_unchanged = pr_data.get("metadata_unchanged") is True
                result_id = result_id or pr_data.get("id")
                result_url = result_url or pr_data.get("url")

            else:  # GitLab
                logger.info(f"Updating GitLab merge request {pr_number}")
                # Convert state to state_event for GitLab
                state_event = None
                if state:
                    state_lower = state.lower()
                    if state_lower in ("closed", "close"):
                        state_event = "close"
                    elif state_lower in ("open", "reopen"):
                        state_event = "reopen"

                # Look up user IDs for assignees/reviewers
                # Note: assignees/reviewers being None means "don't change"
                # Empty list [] means "clear all assignees/reviewers"
                assignee_ids = None
                reviewer_ids = None

                if assignees is not None:
                    if len(assignees) == 0:
                        # Explicitly clear assignees by passing empty list
                        assignee_ids = []
                        logger.info("Clearing all assignees from MR")
                    else:
                        try:
                            assignee_ids = (
                                await tracker_client.get_user_ids_by_usernames(
                                    assignees
                                )
                            )
                            if len(assignee_ids) < len(assignees):
                                not_found = len(assignees) - len(assignee_ids)
                                gitlab_warnings.append(
                                    f"{not_found} assignee(s) not found in GitLab"
                                )
                            logger.info(
                                f"Resolved {len(assignee_ids)}/{len(assignees)} assignee IDs"
                            )
                        except Exception as e:
                            logger.warning(
                                f"Failed to resolve assignee IDs: {type(e).__name__}"
                            )
                            gitlab_warnings.append(
                                f"assignees not applied (lookup failed: {e})"
                            )

                if reviewers is not None:
                    if len(reviewers) == 0:
                        # Explicitly clear reviewers by passing empty list
                        reviewer_ids = []
                        logger.info("Clearing all reviewers from MR")
                    else:
                        try:
                            reviewer_ids = (
                                await tracker_client.get_user_ids_by_usernames(
                                    reviewers
                                )
                            )
                            if len(reviewer_ids) < len(reviewers):
                                not_found = len(reviewers) - len(reviewer_ids)
                                gitlab_warnings.append(
                                    f"{not_found} reviewer(s) not found in GitLab"
                                )
                            logger.info(
                                f"Resolved {len(reviewer_ids)}/{len(reviewers)} reviewer IDs"
                            )
                        except Exception as e:
                            logger.warning(
                                f"Failed to resolve reviewer IDs: {type(e).__name__}"
                            )
                            gitlab_warnings.append(
                                f"reviewers not applied (lookup failed: {e})"
                            )

                mr_data = await tracker_client.update_merge_request(
                    mr_identifier=pr_number,
                    title=title,
                    description=description,
                    state_event=state_event,
                    assignee_ids=assignee_ids,
                    reviewer_ids=reviewer_ids,
                    labels=labels,
                    draft=draft,
                )
                metadata_unchanged = mr_data.get("metadata_unchanged") is True
                result_id = result_id or mr_data.get("id")
                result_url = result_url or mr_data.get("url")

            logger.info(
                "PR %s metadata %s",
                pr_number,
                "unchanged" if metadata_unchanged else "updated",
            )
            if receipt_execution_id and metadata_unchanged:
                has_updates = False
                if not (review_action or add_reaction or remove_reaction):
                    return unchanged()

        # Handle reactions
        reaction_added = False
        reaction_removed = False
        # True when the reaction we were asked to remove was already absent.
        # Removal is idempotent: "not there" is the desired end state, so we
        # must NOT report it as a failure or the agent will retry forever.
        reaction_already_absent = False
        reaction_errors = []

        if add_reaction or remove_reaction:
            if platform == "github":
                # GitHub uses issue reactions API (PRs are issues)
                # Reaction names: +1, -1, laugh, confused, heart, hooray, rocket, eyes
                if add_reaction:
                    logger.info(
                        f"Adding reaction '{add_reaction}' to GitHub PR {pr_number} "
                        f"(owner={tracker_client.connection_details.get('owner')}, "
                        f"repo={tracker_client.connection_details.get('repo')})"
                    )
                    try:
                        await tracker_client.add_issue_reaction(
                            issue_number=pr_number,
                            reaction=add_reaction,
                        )
                        logger.info(f"Successfully added reaction to PR {pr_number}")
                        reaction_added = True
                    except Exception as e:
                        error_msg = f"Failed to add reaction '{add_reaction}': {e}"
                        logger.error(
                            "Reaction update failed: error_type=%s", type(e).__name__
                        )
                        reaction_errors.append(error_msg)

                if remove_reaction:
                    logger.info(
                        f"Removing reaction '{remove_reaction}' from GitHub PR {pr_number}"
                    )
                    try:
                        removed = await tracker_client.remove_issue_reaction(
                            issue_number=pr_number,
                            reaction=remove_reaction,
                        )
                        if removed:
                            logger.info(
                                f"Successfully removed reaction from PR {pr_number}"
                            )
                            reaction_removed = True
                        else:
                            # Reaction not found - not an error. Removal is
                            # idempotent, so treat "already absent" as success.
                            reaction_already_absent = True
                            logger.info(
                                f"Reaction '{remove_reaction}' not found on PR {pr_number} "
                                "(may have been already removed or never added)"
                            )
                    except Exception as e:
                        error_msg = (
                            f"Failed to remove reaction '{remove_reaction}': {e}"
                        )
                        logger.error(
                            "Reaction update failed: error_type=%s", type(e).__name__
                        )
                        reaction_errors.append(error_msg)

            else:  # GitLab
                # GitLab uses award emoji API
                # Emoji names: thumbsup, thumbsdown, smile, grinning, eyes, rocket, etc.
                if add_reaction:
                    logger.info(
                        f"Adding emoji '{add_reaction}' to GitLab MR {pr_number}"
                    )
                    try:
                        await tracker_client.add_mr_award_emoji(
                            mr_iid=pr_number,
                            emoji_name=add_reaction,
                        )
                        logger.info(f"Successfully added emoji to MR {pr_number}")
                        reaction_added = True
                    except Exception as e:
                        error_msg = f"Failed to add emoji '{add_reaction}': {e}"
                        logger.error(
                            "Reaction update failed: error_type=%s", type(e).__name__
                        )
                        reaction_errors.append(error_msg)

                if remove_reaction:
                    logger.info(
                        f"Removing emoji '{remove_reaction}' from GitLab MR {pr_number}"
                    )
                    try:
                        await tracker_client.remove_mr_award_emoji(
                            mr_iid=pr_number,
                            emoji_name=remove_reaction,
                        )
                        logger.info(f"Successfully removed emoji from MR {pr_number}")
                        reaction_removed = True
                    except Exception as e:
                        error_msg = f"Failed to remove emoji '{remove_reaction}': {e}"
                        logger.error(
                            "Reaction update failed: error_type=%s", type(e).__name__
                        )
                        reaction_errors.append(error_msg)

        # Build response message
        actions_taken = []
        actions_failed = []

        if review_action:
            actions_taken.append(f"review ({submitted_review_action})")
        if has_updates:
            actions_taken.append("metadata update")
        if add_reaction:
            if reaction_added:
                actions_taken.append(f"added reaction ({add_reaction})")
            else:
                actions_failed.append(f"add reaction ({add_reaction})")
        if remove_reaction:
            if reaction_removed:
                actions_taken.append(f"removed reaction ({remove_reaction})")
            elif reaction_already_absent:
                # Idempotent no-op: the end state the caller asked for already
                # holds. Reporting this as a failure made agents retry the
                # same call until the loop guard killed the execution.
                actions_taken.append(f"reaction already absent ({remove_reaction})")
            else:
                actions_failed.append(f"remove reaction ({remove_reaction})")

        # Build message based on what succeeded/failed
        if actions_taken:
            message = (
                f"Successfully performed {', '.join(actions_taken)} on "
                f"{'PR' if platform == 'github' else 'MR'} {pr_number}"
            )
        else:
            message = f"No actions completed on {'PR' if platform == 'github' else 'MR'} {pr_number}"

        if actions_failed:
            message += f". FAILED: {', '.join(actions_failed)}"

        if reaction_errors:
            message += f". Errors: {'; '.join(reaction_errors)}"

        # Add warnings for GitLab limitations
        if gitlab_warnings:
            message += f". Note: {'; '.join(gitlab_warnings)}"

        if approved_commit:
            message += f". The approval covers commit {approved_commit}"
            if not reviewed_commit:
                message += (
                    ", the newest one. Pass reviewed_commit to have an approval "
                    "refused when newer commits arrive during a review"
                )

        if github_review_warning:
            message += f". Note: {github_review_warning}"

        return UpdatePullRequestResponse(
            pull_request_id=str(result_id) if result_id else pr_number,
            status="updated" if actions_taken else "failed",
            message=message,
            url=result_url,
        )

    except HTTPException:
        raise
    except ReviewedCommitMovedError as e:
        raise _moved_commit_refusal(e) from e
    except Exception as e:
        if refusal := _tracker_not_found(
            e, "update pull request/merge request", f"{project_path}#{pr_number}"
        ):
            raise refusal from e
        logger.error(
            f"Error updating pull request/merge request {pr_number}: {type(e).__name__}"
        )
        raise HTTPException(
            status_code=502,
            detail=f"Failed to update pull request/merge request: {str(e)}",
        )


def _record_opened_pr_on_execution(
    db, *, url: Optional[str], source_branch: Optional[str]
) -> None:
    """Persist the opened PR on the in-flight execution for later resume."""

    if not url:
        return
    try:
        from preloop.services.dynamic_fastmcp_http import get_current_user_context
        from preloop.services.flow_pr_binding import record_opened_pr

        user_context = get_current_user_context()
        if not user_context or not user_context.flow_execution_id:
            return
        record_opened_pr(
            db,
            user_context.flow_execution_id,
            url,
            source_branch,
        )
    except Exception:
        logger.warning("Failed to record opened PR URL on the current flow execution")


@_with_tool_db
async def create_pull_request(
    project: str,
    title: str,
    source_branch: str,
    target_branch: str,
    description: Optional[str] = None,
    draft: bool = False,
    assignees: Optional[List[str]] = None,
    reviewers: Optional[List[str]] = None,
    labels: Optional[List[str]] = None,
    milestone: Optional[str] = None,
    extra_options: Optional[Dict] = None,
) -> "CreatePullRequestResponse":
    """
    Handles the 'create_pull_request' tool call.

    Creates a GitHub pull request, GitLab merge request or Bitbucket pull
    request. Auto-detects the platform from the project configuration.

    Args:
        project: Project identifier (slug like "owner/repo", full path, or URL).
        title: PR/MR title.
        source_branch: Branch containing the changes (head branch).
        target_branch: Branch to merge into (base branch).
        description: PR/MR description/body.
        draft: Whether to create as draft.
        assignees: List of assignee usernames.
        reviewers: List of reviewer usernames.
        labels: List of label names.
        milestone: Milestone number or title.
        extra_options: Additional options (e.g., squash, remove_source_branch for GitLab).

    Returns:
        CreatePullRequestResponse with created PR/MR details.
    """
    from preloop.schemas.mcp import CreatePullRequestResponse

    db, current_user = await _get_authenticated_user(get_http_request().headers)
    await _require_issue_create(db=db, current_user=current_user)

    # Parse project identifier
    project_path = project
    platform = None

    # Detect platform from URL hostname (not substring match).
    if project.startswith("http"):
        try:
            platform = _detect_platform_from_url(project)
        except ValueError:
            platform = None
        parsed_project = urlparse(project)
        path_parts = [p for p in parsed_project.path.split("/") if p]
        if platform in {"github", "bitbucket"} and len(path_parts) >= 2:
            project_path = f"{path_parts[0]}/{path_parts[1]}"
        elif platform == "gitlab" and path_parts:
            project_path = "/".join(path_parts).rstrip("/")

    # Find the project in database
    from preloop.models.crud import crud_project

    # Try full project path first (handles GitLab nested groups)
    project_obj = crud_project.get_by_slug_or_identifier(
        db,
        slug_or_identifier=project_path,
        account_id=str(current_user.account_id),
    )

    # Fall back to simpler matching if not found
    if not project_obj and "/" in project_path:
        parts = project_path.split("/")
        if len(parts) >= 2:
            simple_path = f"{parts[-2]}/{parts[-1]}"
            project_obj = crud_project.get_by_slug_or_identifier(
                db,
                slug_or_identifier=simple_path,
                account_id=str(current_user.account_id),
            )

    if not project_obj:
        raise HTTPException(
            status_code=404,
            detail=(
                f"Project not found: {project}. No local checkout is required. "
                "Provide the repository URL or its synced project slug "
                "(for example, owner/repo). Ask the user for that URL or slug, "
                "or sync the repository in Trackers first. The source and target "
                "branches must already exist on the remote. Azure DevOps "
                "trackers currently support review, not opening pull requests."
            ),
        )

    # Get tracker client
    tracker_client = await get_tracker_client(
        project_obj.organization_id, project_obj.id, db, current_user
    )
    # Client configuration is materialized; provider I/O needs no DB checkout.
    db.close()

    # Determine platform from tracker if not already known
    if platform is None:
        platform = tracker_client.tracker_type.lower()

    if platform == "azure_devops":
        raise HTTPException(
            status_code=400,
            detail="Opening pull requests on Azure DevOps is not supported yet; "
            "Azure DevOps trackers support pull request review only.",
        )
    if platform == "bitbucket":
        logger.info(
            "Creating pull request: source_branch=%s target_branch=%s",
            source_branch,
            target_branch,
        )
        response = await _run_bitbucket(
            "create pull request",
            mcp_bitbucket.create_pull_request(
                tracker_client,
                title=title,
                source_branch=source_branch,
                target_branch=target_branch,
                description=description,
                draft=draft,
                assignees=assignees,
                reviewers=reviewers,
                labels=labels,
                milestone=milestone,
                extra_options=extra_options,
            ),
        )
        _record_opened_pr_on_execution(
            db, url=response.url, source_branch=source_branch
        )
        return response

    try:
        if platform == "github":
            logger.info(
                "Creating pull request: source_branch=%s target_branch=%s",
                source_branch,
                target_branch,
            )
            result = await tracker_client.create_pull_request(
                title=title,
                source_branch=source_branch,
                target_branch=target_branch,
                description=description,
                draft=draft,
                assignees=assignees,
                reviewers=reviewers,
                labels=labels,
                milestone=milestone,
            )

            response = CreatePullRequestResponse(
                pull_request_id=str(result["id"]),
                number=result["number"],
                status="created",
                message=f"Successfully created pull request #{result['number']}",
                url=result["url"],
                source_branch=source_branch,
                target_branch=target_branch,
                is_draft=result.get("is_draft", False),
            )
            _record_opened_pr_on_execution(
                db, url=result["url"], source_branch=source_branch
            )
            return response

        else:  # GitLab
            logger.info(
                "Creating pull request: source_branch=%s target_branch=%s",
                source_branch,
                target_branch,
            )

            # Parse extra options for GitLab
            squash = None
            remove_source_branch = None
            allow_collaboration = None

            if extra_options:
                squash = extra_options.get("squash")
                remove_source_branch = extra_options.get("remove_source_branch")
                allow_collaboration = extra_options.get("allow_collaboration")

            # GitLab requires user IDs, not usernames, for assignees/reviewers
            # Look up IDs from usernames, with fallback to extra_options
            assignee_ids = None
            reviewer_ids = None
            warnings = []

            if extra_options and "assignee_ids" in extra_options:
                assignee_ids = extra_options["assignee_ids"]
            elif assignees:
                try:
                    assignee_ids = await tracker_client.get_user_ids_by_usernames(
                        assignees
                    )
                    if len(assignee_ids) < len(assignees):
                        not_found = len(assignees) - len(assignee_ids)
                        warnings.append(f"{not_found} assignee(s) not found in GitLab")
                    logger.info(
                        f"Resolved {len(assignee_ids)}/{len(assignees)} assignee IDs for MR creation"
                    )
                except Exception as e:
                    logger.warning(
                        f"Failed to resolve assignee IDs: {type(e).__name__}"
                    )
                    warnings.append("assignees not applied (lookup failed)")

            if extra_options and "reviewer_ids" in extra_options:
                reviewer_ids = extra_options["reviewer_ids"]
            elif reviewers:
                try:
                    reviewer_ids = await tracker_client.get_user_ids_by_usernames(
                        reviewers
                    )
                    if len(reviewer_ids) < len(reviewers):
                        not_found = len(reviewers) - len(reviewer_ids)
                        warnings.append(f"{not_found} reviewer(s) not found in GitLab")
                    logger.info(
                        f"Resolved {len(reviewer_ids)}/{len(reviewers)} reviewer IDs for MR creation"
                    )
                except Exception as e:
                    logger.warning(
                        f"Failed to resolve reviewer IDs: {type(e).__name__}"
                    )
                    warnings.append("reviewers not applied (lookup failed)")

            milestone_id = None
            if milestone:
                if milestone.isdigit():
                    milestone_id = int(milestone)
                elif extra_options and "milestone_id" in extra_options:
                    milestone_id = extra_options["milestone_id"]
                else:
                    # Non-numeric milestone title provided but can't be resolved to ID
                    # GitLab API requires milestone_id, not title
                    warnings.append(
                        f"milestone '{milestone}' ignored (use numeric ID or set "
                        "extra_options.milestone_id for non-numeric milestones)"
                    )
                    logger.warning(
                        f"Non-numeric milestone '{milestone}' provided for GitLab MR but "
                        "milestone_id not in extra_options. Milestone will not be set."
                    )
            elif extra_options and "milestone_id" in extra_options:
                milestone_id = extra_options["milestone_id"]

            result = await tracker_client.create_merge_request(
                title=title,
                source_branch=source_branch,
                target_branch=target_branch,
                description=description,
                draft=draft,
                assignee_ids=assignee_ids,
                reviewer_ids=reviewer_ids,
                labels=labels,
                milestone_id=milestone_id,
                squash=squash,
                remove_source_branch=remove_source_branch,
                allow_collaboration=allow_collaboration,
            )

            message = f"Successfully created merge request !{result['iid']}"
            if warnings:
                message += f". Note: {' '.join(warnings)}"

            response = CreatePullRequestResponse(
                pull_request_id=str(result["id"]),
                number=result["iid"],
                status="created",
                message=message,
                url=result["url"],
                source_branch=source_branch,
                target_branch=target_branch,
                is_draft=result.get("work_in_progress", False),
            )
            _record_opened_pr_on_execution(
                db, url=result["url"], source_branch=source_branch
            )
            return response

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error creating pull request/merge request: {type(e).__name__}")
        raise HTTPException(
            status_code=502,
            detail=f"Failed to create pull request/merge request: {str(e)}",
        )


# Markers indicating an expected client-class failure (comment/thread does not
# exist or its GraphQL node could not be resolved) rather than a tracker/API
# failure. Matched case-insensitively against exception messages.
_EXPECTED_NOT_FOUND_MARKERS = (
    "not found",
    "could not resolve",
)

# HTTP-status-style token matched with word boundaries so embedded numeric ids
# or echoed response bodies containing "404" as a substring are never misread
# as an HTTP 404 status.
_HTTP_404_TOKEN_RE = re.compile(r"\b404\b")


@_with_tool_db
async def update_comment(
    target: str,
    comment_id: str,
    body: Optional[str] = None,
    resolved: Optional[bool] = None,
    thread_id: Optional[str] = None,
    comment_type: Optional[Literal["review_comment", "issue_comment"]] = None,
) -> "UpdateCommentResponse":
    """
    Handles the 'update_comment' tool call.

    Updates or resolves a comment on a pull request or merge request.
    Works with both GitHub review comments and GitLab MR notes.

    Supports two types of GitHub comments:
    - review_comment: Inline code review comments (on specific lines of code)
    - issue_comment: PR conversation comments (general discussion)

    For GitLab, this updates MR discussion notes (both inline and general).

    Args:
        target: PR/MR identifier (URL, slug, or number). Issue URLs are not
            supported, except Azure Boards work item URLs and keys.
        comment_id: The comment ID to update.
        body: New body text for the comment (optional).
        resolved: Whether to resolve/unresolve the comment thread (optional).
            Note: Thread resolution only works for review_comment types on GitHub.
        thread_id: The thread/discussion ID for resolution (optional).
            For GitHub: The review thread node_id (e.g., "PRRT_...").
            For GitLab: The discussion ID.
            If not provided, comment_id is used for resolution (may fail if wrong ID type).
        comment_type: Type of comment being updated (optional).
            For GitHub: "review_comment" for inline code comments,
                       "issue_comment" for PR conversation comments.
            If not provided, attempts review_comment first, then issue_comment.
            Tip: The get_pull_request response includes a "type" field for each comment.

    Returns:
        UpdateCommentResponse with update status.
    """
    from preloop.schemas.mcp import UpdateCommentResponse

    db, current_user = await _get_authenticated_user(get_http_request().headers)
    if _azure_work_item_target(db, target.strip(), current_user.account_id):
        # Azure Boards work item comment (URL or org/project#id key).
        try:
            issue_obj = await _find_or_sync_issue(db, target.strip(), current_user)
        except IssueAmbiguousError as e:
            raise HTTPException(status_code=409, detail=str(e)) from e
        except IssueNotFoundError as e:
            raise HTTPException(status_code=404, detail=str(e)) from e
        if body is None:
            raise HTTPException(
                status_code=400,
                detail="Work item comments cannot be resolved; pass 'body'.",
            )
        tracker_client = await get_tracker_client(
            issue_obj.project.organization_id, issue_obj.project_id, db, current_user
        )
        key = issue_obj.key or issue_obj.external_id
        db.close()
        return await _run_bitbucket(
            f"update work item comment {comment_id}",
            mcp_azure_devops.update_work_item_comment(
                tracker_client, key, comment_id.strip(), body
            ),
            "Azure DevOps",
        )

    # Validate that at least one update is requested
    if body is None and resolved is None:
        raise HTTPException(
            status_code=400,
            detail="At least one of 'body' or 'resolved' must be provided.",
        )

    target = target.strip()
    comment_id = comment_id.strip()

    # Detect platform and parse target
    project_path = None
    gitlab_target = None
    pr_mr_number = None
    platform: Optional[Literal["github", "gitlab", "bitbucket", "azure_devops"]] = None

    if target.startswith("http"):
        try:
            platform = _detect_platform_from_url(target)
        except ValueError:
            # Unrecognized tracker URL; continue with path-based heuristics below.
            pass

        # GitHub PR URL: https://github.com/owner/repo/pull/123
        if platform == "github" and "/pull/" in target:
            parts = target.split("/")
            if len(parts) >= 7:
                owner = parts[3]
                repo = parts[4]
                pr_mr_number = parts[6].rstrip("/").split("?")[0].split("#")[0]
                project_path = f"{owner}/{repo}"
                logger.info(f"Detected GitHub PR: {project_path}#{pr_mr_number}")
        # GitLab MR URL: https://gitlab.com/owner/repo/-/merge_requests/1
        # Also handles self-hosted GitLab where platform was detected via URL patterns
        # (e.g., https://git.example.com/owner/repo/-/merge_requests/123)
        # platform is set from _detect_platform_from_url which checks for /merge_requests/ pattern
        elif platform == "azure_devops" and "/pullrequest/" in target.lower():
            is_pull_request = True
            azure = _parse_pr_key_from_url(_normalize_url(target))
            if azure:
                pr_mr_number = azure["pr_number"]
                project_path = azure["project_path"]
                logger.info(f"Detected Azure DevOps PR: {project_path}!{pr_mr_number}")
        elif platform == "bitbucket" and "/pull-requests/" in target:
            bb = _parse_pr_key_from_url(_normalize_url(target))
            if bb:
                pr_mr_number = bb["pr_number"]
                project_path = bb["project_path"]
                logger.info(f"Detected Bitbucket PR: {project_path}#{pr_mr_number}")
        elif platform == "gitlab" and "/merge_requests/" in target:
            gitlab_target = _parse_pr_key_from_url(target)
            if not gitlab_target:
                raise HTTPException(400, "Invalid GitLab merge request reference.")
            gitlab_target["from_url"] = True
            pr_mr_number = gitlab_target["pr_number"]
            project_path = gitlab_target["project_path"]
    # Parse slug format: owner/repo#123
    elif "/" in target and "#" in target:
        slug_parts = target.split("#")
        pr_mr_number = slug_parts[1]
        project_path = slug_parts[0]
        logger.info(f"Detected PR/MR slug format: {project_path}#{pr_mr_number}")
    # Handle numeric-only target (just the PR/MR number)
    elif target.isdigit():
        raise HTTPException(
            status_code=400,
            detail=f"Numeric target '{target}' requires project context. "
            "Use URL format (e.g., https://github.com/owner/repo/pull/123) or "
            "slug format (e.g., owner/repo#123) to specify the project.",
        )
    else:
        raise HTTPException(
            status_code=400,
            detail="Invalid target format. Use URL (e.g., https://github.com/owner/repo/pull/123) "
            "or slug format (e.g., owner/repo#123).",
        )

    if not project_path:
        raise HTTPException(
            status_code=400,
            detail="Could not parse project path from target identifier.",
        )
    _tracker_id(require_number, pr_mr_number, "pull or merge request")

    if gitlab_target:
        project_obj = _find_pr_project(db, current_user, gitlab_target, target)
        _require_gitlab_write_host(project_obj, target)
    else:
        project_obj = crud_project.get_by_slug_or_identifier(
            db,
            slug_or_identifier=project_path,
            account_id=str(current_user.account_id),
        )
    if not project_obj:
        raise HTTPException(
            status_code=404,
            detail=f"Project not found for {project_path}",
        )

    # Get tracker client
    tracker_client = await get_tracker_client(
        project_obj.organization_id, project_obj.id, db, current_user
    )
    if (tracker_client.tracker_type or "").lower() in {"github", "gitlab"}:
        await _check_approval_summary(
            db,
            current_user,
            body,
            _review_receipt_repository(
                _resolved_project_path(project_path, project_obj),
                None,
                None,
                project_obj,
            )
            or "",
            pr_mr_number,
            tracker_client,
        )
    # Client configuration is materialized; provider I/O needs no DB checkout.
    db.close()

    if (tracker_client.tracker_type or "").lower() == "azure_devops":
        return await _run_bitbucket(
            f"update comment {comment_id}",
            mcp_azure_devops.update_comment(
                tracker_client,
                pr_mr_number,
                comment_id,
                body=body,
                resolved=resolved,
                thread_id=thread_id,
            ),
            "Azure DevOps",
        )
    if (tracker_client.tracker_type or "").lower() == "bitbucket":
        return await _run_bitbucket(
            f"update comment {comment_id}",
            mcp_bitbucket.update_comment(
                tracker_client,
                pr_mr_number,
                comment_id,
                body=body,
                resolved=resolved,
                thread_id=thread_id,
            ),
        )

    # A GitHub node id is enough to find a thread, so only an edit needs the
    # number. Check before the first write, to avoid doing half of a request.
    if body is not None:
        comment_id = _tracker_id(require_number, comment_id, "comment")
    if thread_id and platform != "github":
        thread_id = _tracker_id(require_token, thread_id, "thread")

    # Determine platform from tracker if not yet known
    if platform is None:
        platform = (
            "github" if tracker_client.tracker_type.lower() == "github" else "gitlab"
        )

    # Upfront validation: GitHub issue comments cannot be resolved
    # Check this before any updates to avoid partial success states
    # Note: GitLab discussions CAN be resolved regardless of type, so only block GitHub
    if (
        platform == "github"
        and comment_type == "issue_comment"
        and resolved is not None
    ):
        raise HTTPException(
            status_code=400,
            detail="Thread resolution is not supported for GitHub issue comments "
            "(PR conversation comments). Only inline review comments can be resolved. "
            "Remove the 'resolved' parameter or use comment_type='review_comment'.",
        )

    try:
        result_url = None
        actions_taken = []

        if platform == "github":
            # Track which comment type was actually used for logging
            updated_comment_type = None

            # Pre-check: If resolved is requested with body but no comment_type,
            # we need to determine the type upfront to avoid partial success
            # (updating body then failing on resolution).
            if resolved is not None and body is not None and comment_type is None:
                logger.info(
                    f"Pre-checking comment type for {comment_id} since both body "
                    "and resolved are requested without explicit comment_type"
                )
                # Try to get the review comment - if it 404s, it's an issue comment
                try:
                    # Use a lightweight check - try to get the comment
                    owner = tracker_client.connection_details.get("owner")
                    repo = tracker_client.connection_details.get("repo")
                    if owner and repo:
                        import httpx

                        headers = await tracker_client._get_auth_headers()
                        async with httpx.AsyncClient() as client:
                            check_url = (
                                f"https://api.github.com/repos/{owner}/{repo}"
                                f"/pulls/comments/{comment_id}"
                            )
                            response = await client.get(
                                check_url, headers=headers, timeout=10.0
                            )
                            if response.status_code == 404:
                                # It's an issue comment - fail upfront
                                raise HTTPException(
                                    status_code=400,
                                    detail=(
                                        "Thread resolution is not supported for GitHub "
                                        "issue comments. The comment appears to be a PR "
                                        "conversation comment, not an inline review comment. "
                                        "Remove the 'resolved' parameter or set "
                                        "comment_type='review_comment' if this is actually "
                                        "an inline comment."
                                    ),
                                )
                            elif response.status_code == 200:
                                # It's a review comment - proceed
                                logger.info(
                                    f"Pre-check: comment {comment_id} is a review_comment"
                                )
                except HTTPException:
                    raise
                except Exception as e:
                    logger.warning(
                        f"Pre-check failed, proceeding with auto-detect: {type(e).__name__}"
                    )

            # Update comment body if provided
            if body is not None:
                # If comment_type is specified, use only that API
                # If not specified, try review_comment first, then issue_comment
                if comment_type == "issue_comment":
                    # Directly use issue comment API
                    logger.info(f"Updating GitHub issue comment {comment_id}")
                    try:
                        update_result = await tracker_client.update_issue_comment(
                            comment_id=comment_id,
                            body=body,
                        )
                        result_url = update_result.get("html_url")
                        actions_taken.append("body updated")
                        updated_comment_type = "issue_comment"
                        logger.info(f"Successfully updated issue comment {comment_id}")
                    except Exception as e:
                        error_msg = str(e)
                        if "404" in error_msg or "Not Found" in error_msg:
                            raise HTTPException(
                                status_code=404,
                                detail=f"Issue comment {comment_id} not found.",
                            )
                        raise
                else:
                    # Try review_comment first
                    logger.info(f"Updating GitHub review comment {comment_id}")
                    detected_comment_type = "review_comment"
                    try:
                        update_result = await tracker_client.update_review_comment(
                            comment_id=comment_id,
                            body=body,
                        )
                        result_url = update_result.get("html_url")
                        actions_taken.append("body updated")
                        logger.info(f"Successfully updated review comment {comment_id}")
                    except Exception as e:
                        error_msg = str(e)
                        # Check if this is a 404 - might be an issue comment
                        if "404" in error_msg or "Not Found" in error_msg:
                            if comment_type == "review_comment":
                                # User explicitly specified review_comment, don't try fallback
                                raise HTTPException(
                                    status_code=404,
                                    detail=f"Review comment {comment_id} not found.",
                                )
                            # Try issue_comment as fallback
                            logger.info(
                                f"Review comment {comment_id} not found, "
                                "trying as issue comment"
                            )
                            try:
                                update_result = (
                                    await tracker_client.update_issue_comment(
                                        comment_id=comment_id,
                                        body=body,
                                    )
                                )
                                result_url = update_result.get("html_url")
                                actions_taken.append("body updated")
                                detected_comment_type = "issue_comment"
                                logger.info(
                                    f"Successfully updated issue comment {comment_id}"
                                )
                            except Exception as e2:
                                error_msg2 = str(e2)
                                if "404" in error_msg2 or "Not Found" in error_msg2:
                                    raise HTTPException(
                                        status_code=404,
                                        detail=f"Comment {comment_id} not found as either "
                                        "a review comment or issue comment.",
                                    )
                                raise
                        else:
                            raise
                    updated_comment_type = detected_comment_type

            # Resolve/unresolve thread if requested
            if resolved is not None:
                # Thread resolution only works for review comments, not issue comments.
                # Note: explicit comment_type="issue_comment" + resolved is validated upfront.
                # This check handles the auto-detect fallback case where we updated an
                # issue comment but the caller also requested resolution.
                if body is not None and updated_comment_type == "issue_comment":
                    raise HTTPException(
                        status_code=400,
                        detail="Thread resolution is not supported for issue comments "
                        "(PR conversation comments). The comment was updated but cannot "
                        "be resolved. Only inline review comments can be resolved.",
                    )

                # GitHub's resolve_review_thread requires the thread's GraphQL node_id
                # (format: "PRRT_..."), not a comment ID. Numeric REST comment ids
                # (or comment node ids) must be mapped to their containing thread
                # node id first, otherwise GraphQL fails with "Could not resolve to
                # a node with the global id of '<numeric-id>'".
                if not (thread_id and thread_id.startswith("PRRT_")):
                    candidate_comment_id = thread_id or comment_id
                    if candidate_comment_id.startswith("PRRT_"):
                        # User passed the thread node id as comment_id, use it
                        thread_id = candidate_comment_id
                        logger.info(
                            "Using comment_id as thread_id since it has PRRT_ prefix"
                        )
                    else:
                        # Look up the thread node id from the comment id
                        logger.info(
                            f"Attempting to look up thread_id for comment "
                            f"{candidate_comment_id}"
                        )
                        try:
                            looked_up_thread_id = (
                                await tracker_client.get_thread_id_for_comment(
                                    pr_number=pr_mr_number,
                                    comment_id=candidate_comment_id,
                                )
                            )
                            if looked_up_thread_id:
                                thread_id = looked_up_thread_id
                                logger.info(
                                    f"Found thread_id {thread_id} for comment "
                                    f"{candidate_comment_id}"
                                )
                            else:
                                raise HTTPException(
                                    status_code=400,
                                    detail=(
                                        "Could not find thread_id for the given comment_id. "
                                        f"The comment_id '{candidate_comment_id}' may not be a review comment. "
                                        "Thread resolution only works for review comments (inline diff comments). "
                                        "For issue comments, resolution is not supported."
                                    ),
                                )
                        except HTTPException:
                            raise
                        except Exception as e:
                            logger.warning(f"Thread lookup failed: {type(e).__name__}")
                            raise HTTPException(
                                status_code=400,
                                detail=(
                                    "GitHub thread resolution requires a thread_id parameter "
                                    "(format: 'PRRT_...'). Automatic lookup failed. "
                                    "To resolve a thread, provide the thread's GraphQL "
                                    "node_id in the thread_id parameter."
                                ),
                            )
                logger.info(
                    f"{'Resolving' if resolved else 'Unresolving'} GitHub review "
                    f"thread {thread_id}"
                )
                await tracker_client.resolve_review_thread(
                    thread_id=thread_id,
                    resolved=resolved,
                )
                actions_taken.append("resolved" if resolved else "unresolved")
                logger.info(
                    f"Successfully {'resolved' if resolved else 'unresolved'} "
                    f"review thread {thread_id}"
                )

        else:  # GitLab
            # Update note body if provided
            if body is not None:
                logger.info(
                    f"Updating GitLab MR note {comment_id} for MR {pr_mr_number}"
                )
                await tracker_client.update_mr_note(
                    mr_iid=pr_mr_number,
                    note_id=comment_id,
                    body=body,
                )
                actions_taken.append("body updated")
                logger.info(f"Successfully updated MR note {comment_id}")

            # Resolve/unresolve discussion if requested
            if resolved is not None:
                # GitLab's resolve_mr_discussion requires the discussion ID, not a note ID.
                # If thread_id is not provided, auto-lookup the discussion containing
                # this note ID.
                if not thread_id:
                    logger.info(
                        f"Auto-looking up discussion ID for GitLab note {comment_id} "
                        f"in MR {pr_mr_number}"
                    )
                    try:
                        discussions = await tracker_client.get_mr_discussions(
                            mr_iid=pr_mr_number
                        )
                        for discussion in discussions:
                            for note in discussion.get("notes", []):
                                if str(note.get("id")) == str(comment_id):
                                    thread_id = discussion["id"]
                                    logger.info(
                                        f"Found discussion ID {thread_id} for "
                                        f"note {comment_id}"
                                    )
                                    break
                            if thread_id:
                                break
                    except Exception as e:
                        logger.warning(
                            f"Failed to auto-lookup discussion ID: {type(e).__name__}"
                        )

                    if not thread_id:
                        raise HTTPException(
                            status_code=400,
                            detail=(
                                "Could not find the discussion containing "
                                f"note '{comment_id}'. Please provide the "
                                "discussion ID via the thread_id parameter."
                            ),
                        )
                logger.info(
                    f"{'Resolving' if resolved else 'Unresolving'} GitLab MR "
                    f"discussion {thread_id}"
                )
                await tracker_client.resolve_mr_discussion(
                    mr_iid=pr_mr_number,
                    discussion_id=thread_id,
                    resolved=resolved,
                )
                actions_taken.append("resolved" if resolved else "unresolved")
                logger.info(
                    f"Successfully {'resolved' if resolved else 'unresolved'} "
                    f"MR discussion {thread_id}"
                )

        message = (
            f"Successfully performed {', '.join(actions_taken)} on comment {comment_id}"
        )

        return UpdateCommentResponse(
            comment_id=comment_id,
            status="updated",
            message=message,
            url=result_url,
        )

    except HTTPException:
        raise
    except Exception as e:
        error_msg = str(e).lower()
        is_expected_not_found = (
            any(marker in error_msg for marker in _EXPECTED_NOT_FOUND_MARKERS)
            or _HTTP_404_TOKEN_RE.search(error_msg) is not None
        )
        if is_expected_not_found:
            # Expected client-class failure (stale/wrong comment id, unresolvable
            # GraphQL node): log at warning without exc_info so Sentry/GlitchTip
            # does not promote it to an exception event.
            logger.warning(
                f"Comment {comment_id} not found for {target}: {type(e).__name__}"
            )
            raise HTTPException(
                status_code=404,
                detail=f"Comment {comment_id} not found: {str(e)}",
            ) from e
        logger.error(
            f"Error updating comment {comment_id} for {target}: {type(e).__name__}"
        )
        raise HTTPException(
            status_code=502,
            detail=f"Failed to update comment: {str(e)}",
        )
