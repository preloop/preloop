"""Bitbucket Cloud tracker.

A Bitbucket tracker is bound to one workspace and, optionally, one repository.
Repositories become Preloop projects. Issues are not synced: teams on
Bitbucket Cloud keep issues in Jira, so the issue methods report that they are
unsupported and the tracker focuses on pull request review and webhooks.

Authentication (``Tracker.auth_type``):

* ``api_token``: an Atlassian API token for Bitbucket, or a repository access
  token (``connection_details["token_kind"] = "access_token"``, bound to one
  repository). REST calls send ``Authorization: Bearer <token>``. When a
  personal API token gets a 401 and the account email is configured, the
  client retries with HTTP Basic ``<email>:<token>`` and keeps using it.
* ``oauth_token``: a stored OAuth access token, sent as Bearer.
* ``managed_oauth``: no token is stored. A ``credential_source`` (see
  ``preloop.services.managed_credentials``) is asked for a fresh access
  token before every request, a 401 forces exactly one refresh, the API
  origin is pinned to ``https://api.bitbucket.org/2.0``. GET redirects are
  validated at every hop and bounded; write redirects are refused. There is
  no Basic fallback and no stale-token fallback.

App passwords are rejected up front (see ``preloop.utils.bitbucket``).

The client never merges or declines a pull request. ``_request`` refuses any
path ending in ``/merge`` or ``/decline`` so a future caller cannot add one by
accident.
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any, Dict, Iterable, List, Optional, Tuple
from urllib.parse import quote, unquote, urljoin, urlsplit

import httpx
from sqlalchemy.orm import Session

from preloop.models.crud import crud_webhook
from preloop.models.models.organization import Organization
from preloop.models.models.project import Project
from preloop.models.models.webhook import Webhook
from preloop.schemas.tracker_models import (
    Issue,
    IssueComment,
    IssueCreate,
    IssueFilter,
    IssueUpdate,
    ProjectMetadata,
    TrackerConnection,
)
from preloop.services.managed_credentials import (
    MANAGED_AUTH_TYPE,
    CredentialSource,
    ManagedCredential,
    ManagedCredentialError,
    ManagedCredentialUnavailableError,
)
from preloop.utils.bitbucket import (
    APP_PASSWORD_MESSAGE,
    BITBUCKET_API_BASE_URL,
    BITBUCKET_AUTH_API_TOKEN,
    BITBUCKET_WEBHOOK_EVENTS,
    COMMIT_STATUS_STATES,
    TOKEN_KIND_API_TOKEN,
    BitbucketConfigError,
    build_object_attributes,
    looks_like_uuid,
    normalize_uuid,
    pull_request_web_url,
    user_name,
)

from ..exceptions import (
    TrackerAuthenticationError,
    TrackerConnectionError,
    TrackerPermissionError,
    TrackerRateLimitError,
    TrackerResponseError,
)
from preloop.services.tracker_probe import probe_httpx_timeout

from .base import BaseTracker
from .utils import (
    HTTP_STATUS_NOT_MODIFIED,
    ConditionalResponse,
    check_request_path,
    parse_retry_after,
)

logger = logging.getLogger(__name__)

HTTP_TIMEOUT_SECONDS = 30.0
PAGE_LENGTH = 100
MAX_PAGES = 50
#: What Bitbucket calls the project it creates with every workspace.
DEFAULT_PROJECT_NAME = "Untitled project"
_FORBIDDEN_SUFFIXES = ("/merge", "/decline")
_ISSUES_UNSUPPORTED = (
    "Bitbucket trackers sync repositories and pull requests only. "
    "Keep issues in Jira and bind the Jira project to the repository."
)


class BitbucketTracker(BaseTracker):
    """Bitbucket Cloud client for repositories, pull requests and webhooks."""

    tracker_type = "bitbucket"
    readiness_supported_scopes: frozenset[str] = frozenset({"configured_policy"})
    # A Bitbucket tracker is a code host: an issue-only trigger (Jira) may
    # bind its repository for clone and publication.
    hosts_repositories: bool = True

    def __init__(
        self,
        tracker_id: str,
        api_key: str,
        connection_details: Dict[str, Any],
        *,
        transport: Optional[httpx.AsyncBaseTransport] = None,
        credential_source: Optional[CredentialSource] = None,
    ) -> None:
        """Initialize the client.

        Args:
            tracker_id: ID of the tracker in the database.
            api_key: API token, repository access token or OAuth access token.
                Empty for managed trackers.
            connection_details: ``workspace`` (required), ``repository``,
                ``email``, ``username``, ``token_kind``, ``auth_type``,
                ``token_expires_at`` and, for bound clients,
                ``repo_full_name``.
            transport: Optional httpx transport, for tests.
            credential_source: Managed grants only: an async callable
                (``force_refresh=`` keyword) returning a
                :class:`~preloop.services.managed_credentials.ManagedCredential`.
                Resolved before every request, never cached on the tracker.

        Raises:
            BitbucketConfigError: A managed client configured a custom API
                origin, or a pasted token together with a credential source.
        """
        super().__init__(tracker_id, api_key, connection_details or {})
        details = self.connection_details
        self.workspace: str = str(details.get("workspace") or "").strip()
        self.repository: Optional[str] = (
            str(details.get("repository")).strip()
            if details.get("repository")
            else None
        )
        self.email: Optional[str] = details.get("email") or None
        self.auth_type: str = str(
            details.get("auth_type") or BITBUCKET_AUTH_API_TOKEN
        ).lower()
        self.token_kind: str = str(
            details.get("token_kind") or TOKEN_KIND_API_TOKEN
        ).lower()
        self.managed: bool = (
            credential_source is not None or self.auth_type == MANAGED_AUTH_TYPE
        )
        self._credential_source = credential_source
        configured_api = str(details.get("api_url") or "").rstrip("/")
        if self.managed:
            # A managed grant is bound to Bitbucket Cloud. The access token
            # must never travel to another origin, however the row was edited.
            if configured_api and configured_api != BITBUCKET_API_BASE_URL:
                raise BitbucketConfigError(
                    "Managed Bitbucket Cloud connections are pinned to "
                    f"{BITBUCKET_API_BASE_URL}; a custom API origin is not allowed."
                )
            if api_key:
                raise BitbucketConfigError(
                    "A managed Bitbucket connection does not accept a pasted token."
                )
            self.api_base_url: str = BITBUCKET_API_BASE_URL
        else:
            self.api_base_url = configured_api or BITBUCKET_API_BASE_URL
        repo_full_name = details.get("repo_full_name")
        if not repo_full_name and self.workspace and self.repository:
            repo_full_name = f"{self.workspace}/{self.repository}"
        self.repo_full_name: Optional[str] = repo_full_name or None
        self._transport = transport
        self._use_basic = False
        self._last_credential: Optional[ManagedCredential] = None

    # ------------------------------------------------------------------
    # Transport
    # ------------------------------------------------------------------

    def _can_fall_back_to_basic(self) -> bool:
        return bool(
            not self.managed
            and self.email
            and self.auth_type == BITBUCKET_AUTH_API_TOKEN
            and self.token_kind == TOKEN_KIND_API_TOKEN
        )

    def _auth(
        self, token: Optional[str] = None
    ) -> Tuple[Dict[str, str], Optional[httpx.BasicAuth]]:
        headers = {"Accept": "application/json"}
        if token is not None:
            headers["Authorization"] = f"Bearer {token}"
            return headers, None
        if self._use_basic and self.email:
            return headers, httpx.BasicAuth(self.email, self.api_key or "")
        headers["Authorization"] = f"Bearer {self.api_key}"
        return headers, None

    async def _managed_token(self, *, force_refresh: bool = False) -> str:
        """Resolve the current managed access token before a request.

        Raises:
            TrackerAuthenticationError: No resolver is installed, the grant
                needs reconnect, or the provider refused.
        """
        if self._credential_source is None:
            error = ManagedCredentialUnavailableError(
                "resolver_missing", provider=self.tracker_type
            )
            raise TrackerAuthenticationError(error.actionable_message())
        try:
            credential = await self._credential_source(force_refresh=force_refresh)
        except ManagedCredentialError as exc:
            if exc.provider is None:
                exc.provider = self.tracker_type
            raise TrackerAuthenticationError(exc.actionable_message()) from exc
        self._last_credential = credential
        return credential.access_token

    @property
    def managed_credential(self) -> Optional[ManagedCredential]:
        """The credential used by the most recent managed request, if any."""
        return self._last_credential

    def _url(self, path: str) -> str:
        """Resolve an API path, or check an absolute ``next`` link.

        Pagination links are absolute. They are only followed when they
        point at the configured API host, so the token is never sent
        elsewhere.

        Raises:
            TrackerResponseError: When an absolute URL leaves the API host.
        """
        if path.startswith("http://") or path.startswith("https://"):
            base = urlsplit(self.api_base_url)
            target = urlsplit(path)
            if (target.scheme, target.netloc) != (base.scheme, base.netloc):
                raise TrackerResponseError(
                    "Refusing to follow a Bitbucket link to another host."
                )
            return path
        return f"{self.api_base_url}/{path.lstrip('/')}"

    async def _send(
        self,
        method: str,
        url: str,
        *,
        params: Optional[Dict[str, Any]] = None,
        json: Optional[Any] = None,
        token: Optional[str] = None,
        extra_headers: Optional[Dict[str, str]] = None,
    ) -> httpx.Response:
        headers, auth = self._auth(token)
        if extra_headers:
            headers = {**headers, **extra_headers}
        async with httpx.AsyncClient(
            timeout=probe_httpx_timeout(HTTP_TIMEOUT_SECONDS),
            # Managed redirects are validated explicitly before sending a
            # credential to each destination; never let httpx follow them.
            follow_redirects=not self.managed,
            transport=self._transport,
        ) as client:
            return await client.request(
                method, url, params=params, json=json, headers=headers, auth=auth
            )

    async def _request(
        self,
        method: str,
        path: str,
        *,
        params: Optional[Dict[str, Any]] = None,
        json: Optional[Any] = None,
        allow_status: Iterable[int] = (),
        headers: Optional[Dict[str, str]] = None,
    ) -> httpx.Response:
        """Send one API request with Bearer auth and a Basic fallback.

        Args:
            method: HTTP method.
            path: Path under the API base URL, or an absolute ``next`` URL.
            params: Query parameters.
            json: JSON body.
            allow_status: Error statuses the caller handles itself.
            headers: Extra request headers, such as ``If-None-Match``.

        Returns:
            The response.

        Raises:
            TrackerAuthenticationError: On 401.
            TrackerPermissionError: On 403.
            TrackerRateLimitError: On 429.
            TrackerResponseError: On other error statuses.
            TrackerConnectionError: On network failure.
            ValueError: When asked to merge or decline a pull request.
        """
        check_request_path(path)
        bare_path = path.split("?", 1)[0].rstrip("/")
        if bare_path.endswith(_FORBIDDEN_SUFFIXES):
            raise ValueError(
                "Preloop never merges or declines Bitbucket pull requests."
            )
        url = self._url(path)
        try:
            if self.managed:
                # Refresh at most once across the entire redirect chain.
                refreshed = False
                for redirect_count in range(4):
                    token = await self._managed_token()
                    response = await self._send(
                        method,
                        url,
                        params=params,
                        json=json,
                        token=token,
                        extra_headers=headers,
                    )
                    if response.status_code == 401 and not refreshed:
                        token = await self._managed_token(force_refresh=True)
                        refreshed = True
                        response = await self._send(
                            method,
                            url,
                            params=params,
                            json=json,
                            token=token,
                            extra_headers=headers,
                        )
                    if (
                        not 300 <= response.status_code < 400
                        or response.status_code == HTTP_STATUS_NOT_MODIFIED
                    ):
                        # A 304 answers a conditional read; it is no redirect.
                        break
                    location = response.headers.get("Location", "")
                    if (
                        method.upper() != "GET"
                        or response.status_code not in {301, 302, 303, 307, 308}
                        or redirect_count == 3
                        or not location
                        or any(ord(char) < 32 for char in location)
                    ):
                        raise TrackerResponseError(
                            "Refusing unsafe or excessive Bitbucket redirect.",
                            status_code=response.status_code,
                        )
                    destination = urljoin(str(response.url), location)
                    target = urlsplit(destination)
                    # Keep credentials on the pinned API origin and namespace.
                    # Decode only to inspect traversal: encoded CR in Bitbucket's
                    # commit-range path is valid and stays encoded on the wire.
                    decoded_path = unquote(target.path)
                    if (
                        (target.scheme, target.netloc) != ("https", "api.bitbucket.org")
                        or target.fragment
                        or not target.path.startswith("/2.0/")
                        or "\\" in decoded_path
                        or any(part in {".", ".."} for part in decoded_path.split("/"))
                        or decoded_path.rstrip("/").endswith(_FORBIDDEN_SUFFIXES)
                    ):
                        raise TrackerResponseError(
                            "Refusing unsafe Bitbucket redirect destination.",
                            status_code=response.status_code,
                        )
                    url = self._url(destination)
                    # The Location query replaces the original request params.
                    params = None
            else:
                response = await self._send(
                    method, url, params=params, json=json, extra_headers=headers
                )
                if (
                    response.status_code == 401
                    and not self._use_basic
                    and self._can_fall_back_to_basic()
                ):
                    self._use_basic = True
                    response = await self._send(
                        method, url, params=params, json=json, extra_headers=headers
                    )
                    if response.status_code == 401:
                        self._use_basic = False
        except httpx.HTTPError as exc:
            raise TrackerConnectionError(
                f"Could not reach Bitbucket: {type(exc).__name__}"
            ) from exc

        status_code = response.status_code
        if status_code < 400 or status_code in set(allow_status):
            return response
        detail = _error_detail(response)
        if status_code == 401 and self.managed:
            raise TrackerAuthenticationError(
                "Bitbucket rejected the managed access token (401) even after a "
                "refresh. Reconnect the Bitbucket connection from the tracker page."
            )
        if status_code == 401:
            raise TrackerAuthenticationError(
                "Bitbucket rejected the token (401). Check that it is an API "
                "token or access token with the required scopes and that it "
                f"has not expired. {APP_PASSWORD_MESSAGE}"
            )
        if status_code == 403:
            raise TrackerPermissionError(
                f"Bitbucket denied the request (403): {detail}", status_code=403
            )
        if status_code == 429:
            raise TrackerRateLimitError(
                "Bitbucket rate limit reached (429).",
                retry_after=parse_retry_after(response.headers),
            )
        raise TrackerResponseError(
            f"Bitbucket API error {status_code}: {detail}", status_code=status_code
        )

    async def conditional_get(
        self, path: str, etag: Optional[str]
    ) -> ConditionalResponse:
        """GET with a server-provided ETag when available; otherwise read plainly.

        Bitbucket Cloud's PR endpoint documents no ETag/Last-Modified contract:
        https://developer.atlassian.com/cloud/bitbucket/rest/api-group-pullrequests/
        We use an ETag only if a response supplies it. Without one the next
        request is a plain GET. Never manufacture a validator from updated_on
        or send If-None-Match: * (which tests existence, not content changes).
        See docs/guide/forge-reconciliation.md for the capability audit.

        Args:
            path: Path under the API base URL.
            etag: Validator from the previous read, or None for a plain GET.

        Returns:
            The status, the body on 200, and the validator for next time.

        Raises:
            TrackerRateLimitError: On 429, with the advised wait.
            TrackerResponseError: On any other error status.
        """
        response = await self._request(
            "GET",
            path,
            allow_status=(HTTP_STATUS_NOT_MODIFIED,),
            headers={"If-None-Match": etag} if etag else None,
        )
        if response.status_code == HTTP_STATUS_NOT_MODIFIED:
            return ConditionalResponse(
                HTTP_STATUS_NOT_MODIFIED, None, response.headers.get("ETag") or etag
            )
        return ConditionalResponse(
            response.status_code, response.json(), response.headers.get("ETag")
        )

    async def _get_json(
        self, path: str, params: Optional[Dict[str, Any]] = None
    ) -> Dict[str, Any]:
        response = await self._request("GET", path, params=params)
        return response.json()

    async def _paginate(
        self, path: str, params: Optional[Dict[str, Any]] = None
    ) -> List[Dict[str, Any]]:
        """Collect ``values`` across pages by following ``next``."""
        values: List[Dict[str, Any]] = []
        next_url: Optional[str] = path
        query = dict(params or {})
        query.setdefault("pagelen", PAGE_LENGTH)
        pages = 0
        while next_url and pages < MAX_PAGES:
            data = await self._get_json(next_url, params=query)
            query = None  # The next link already carries the query.
            values.extend(data.get("values") or [])
            next_url = data.get("next")
            pages += 1
        return values

    # ------------------------------------------------------------------
    # Paths
    # ------------------------------------------------------------------

    def _repo(self, repo_full_name: Optional[str] = None) -> str:
        full_name = repo_full_name or self.repo_full_name
        if not full_name or "/" not in full_name:
            raise TrackerResponseError(
                "No Bitbucket repository selected. Pass a repository "
                "('workspace/repo') or bind the tracker to one."
            )
        workspace, slug = full_name.split("/", 1)
        return f"repositories/{quote(workspace, safe='')}/{quote(slug, safe='')}"

    def _pr(self, pr_id: int | str, repo_full_name: Optional[str] = None) -> str:
        return f"{self._repo(repo_full_name)}/pullrequests/{int(pr_id)}"

    # ------------------------------------------------------------------
    # Connection, organizations and projects
    # ------------------------------------------------------------------

    async def test_connection(self) -> TrackerConnection:
        """Check the token against the bound repository or the workspace.

        For a managed grant this proves discovery (the workspace or repository
        can be read). It does not prove push, approval or webhook capability;
        those are reported as unknown until exercised.
        """
        if not self.workspace:
            return TrackerConnection(
                connected=False, message="Bitbucket workspace is not configured."
            )
        try:
            if self.repository:
                data = await self._get_json(
                    f"repositories/{quote(self.workspace, safe='')}/"
                    f"{quote(self.repository, safe='')}"
                )
                name = data.get("full_name") or self.repository
                message = f"Connected to Bitbucket repository {name}"
            else:
                await self._get_json(
                    f"repositories/{quote(self.workspace, safe='')}",
                    params={"pagelen": 1},
                )
                message = f"Connected to Bitbucket workspace {self.workspace}"
        except (
            TrackerAuthenticationError,
            TrackerResponseError,
            TrackerConnectionError,
            TrackerRateLimitError,
        ) as exc:
            return TrackerConnection(connected=False, message=str(exc))
        server_info: Dict[str, Any] = {
            "workspace": self.workspace,
            "auth": "managed"
            if self.managed
            else ("basic" if self._use_basic else "bearer"),
        }
        if self.managed:
            server_info["capabilities_verified"] = False
            credential = self._last_credential
            if credential is not None:
                server_info["expires_at"] = credential.expires_at.isoformat()
                server_info["rotation_version"] = credential.rotation_version
        return TrackerConnection(
            connected=True,
            message=message,
            server_info=server_info,
        )

    async def get_organizations(self) -> List[Dict[str, Any]]:
        """Return the configured workspace as the only organization."""
        name = self.workspace
        try:
            data = await self._get_json(f"workspaces/{quote(self.workspace, safe='')}")
            name = data.get("name") or name
        except (TrackerResponseError, TrackerAuthenticationError) as exc:
            # Access tokens bound to a repository cannot read the workspace.
            logger.info("Bitbucket workspace lookup skipped: %s", type(exc).__name__)
        return [{"id": self.workspace, "name": name}]

    def _group_name(self, repo: Dict[str, Any], project: Dict[str, Any]) -> str:
        """Name the group of a repository the way its owner would.

        Bitbucket creates a project called "Untitled project" with every
        workspace and puts repositories in it until someone makes another. That
        name says nothing, so the workspace's name stands in for it.
        """
        name = str(project.get("name") or project.get("key") or "").strip()
        if name and name.casefold() != DEFAULT_PROJECT_NAME.casefold():
            return name
        workspace = repo.get("workspace") or {}
        return str(workspace.get("name") or workspace.get("slug") or self.workspace)

    def _repository_to_project(self, repo: Dict[str, Any]) -> Dict[str, Any]:
        project = repo.get("project") or {}
        group = self._group_name(repo, project)
        uuid = normalize_uuid(repo.get("uuid")) or repo.get("full_name")
        return {
            "id": uuid,
            "identifier": uuid,
            "name": repo.get("name") or repo.get("slug") or uuid,
            "description": repo.get("description") or "",
            "url": ((repo.get("links") or {}).get("html") or {}).get("href", ""),
            "group": group,
            "meta_data": {
                "full_name": repo.get("full_name"),
                "slug": repo.get("slug"),
                "uuid": repo.get("uuid"),
                "project_key": project.get("key"),
                "project_name": group,
                "default_branch": (repo.get("mainbranch") or {}).get("name"),
                "is_private": repo.get("is_private"),
            },
        }

    async def get_projects(self, organization_id: str) -> List[Dict[str, Any]]:
        """List repositories in the workspace, or the bound repository.

        Each entry carries ``group``, the Bitbucket project the repository
        belongs to, so the UI can group repositories.
        """
        workspace = organization_id or self.workspace
        if self.repository:
            repo = await self._get_json(
                f"repositories/{quote(workspace, safe='')}/"
                f"{quote(self.repository, safe='')}"
            )
            return [self._repository_to_project(repo)]
        repos = await self._paginate(f"repositories/{quote(workspace, safe='')}")
        return [self._repository_to_project(repo) for repo in repos]

    def transform_project(
        self, proj_data: Dict[str, Any], organization_id: str
    ) -> Dict[str, Any]:
        """Transform a repository entry into a Preloop project."""
        meta = proj_data.get("meta_data") or {}
        return {
            "identifier": str(proj_data["id"]),
            "name": proj_data["name"],
            "description": proj_data.get("description"),
            "organization_id": organization_id,
            "slug": meta.get("full_name") or "",
            "meta_data": {**meta, "url": proj_data.get("url", "")},
        }

    async def get_issues(
        self, organization_id: str, project_id: str, since: Optional[datetime] = None
    ) -> List[Dict[str, Any]]:
        """Return no issues: Bitbucket trackers do not sync issues."""
        return []

    async def get_project_metadata(self, project_key: str) -> ProjectMetadata:
        """Return basic metadata for a repository (``workspace/repo``)."""
        repo = await self._get_json(self._repo(project_key))
        return ProjectMetadata(
            key=repo.get("full_name") or project_key,
            name=repo.get("name") or project_key,
            description=repo.get("description") or None,
            url=((repo.get("links") or {}).get("html") or {}).get("href", ""),
        )

    async def search_issues(
        self,
        project_key: str,
        filter_params: IssueFilter,
        limit: int = 10,
        offset: int = 0,
    ) -> Tuple[List[Issue], int]:
        """Return no issues: Bitbucket trackers do not sync issues."""
        return [], 0

    async def get_issue(self, issue_id: str) -> Issue:
        """Unsupported for Bitbucket."""
        raise NotImplementedError(_ISSUES_UNSUPPORTED)

    async def create_issue(self, project_key: str, issue_data: IssueCreate) -> Issue:
        """Unsupported for Bitbucket."""
        raise NotImplementedError(_ISSUES_UNSUPPORTED)

    async def update_issue(self, issue_id: str, issue_data: IssueUpdate) -> Issue:
        """Unsupported for Bitbucket."""
        raise NotImplementedError(_ISSUES_UNSUPPORTED)

    async def get_comments(self, issue_id: str) -> List[IssueComment]:
        """Unsupported for Bitbucket issues; use pull request comments."""
        raise NotImplementedError(_ISSUES_UNSUPPORTED)

    async def add_comment(self, issue_id: str, comment: str) -> IssueComment:
        """Unsupported for Bitbucket issues; use ``add_pr_comment``."""
        raise NotImplementedError(_ISSUES_UNSUPPORTED)

    async def add_relation(
        self, issue_id: str, related_issue_id: str, relation_type: str
    ) -> bool:
        """Unsupported for Bitbucket."""
        raise NotImplementedError(_ISSUES_UNSUPPORTED)

    # ------------------------------------------------------------------
    # Pull requests
    # ------------------------------------------------------------------

    async def get_pull_request(
        self, pr_id: int | str, repo_full_name: Optional[str] = None
    ) -> Dict[str, Any]:
        """Return the raw pull request object."""
        return await self._get_json(self._pr(pr_id, repo_full_name))

    async def _readiness_pages(self, path: str) -> List[Dict[str, Any]]:
        """Read every evidence page; truncation cannot count as complete."""
        values: List[Dict[str, Any]] = []
        seen: set[str] = set()
        next_url: Optional[str] = path
        while next_url:
            if next_url in seen or len(seen) >= MAX_PAGES:
                raise TrackerResponseError("Readiness evidence pagination incomplete")
            seen.add(next_url)
            data = await self._get_json(next_url)
            page = data.get("values")
            if not isinstance(page, list) or any(not isinstance(v, dict) for v in page):
                raise TrackerResponseError("Malformed readiness evidence page")
            values.extend(page)
            next_url = data.get("next")
            if next_url is not None and not isinstance(next_url, str):
                raise TrackerResponseError("Malformed readiness next link")
        return values

    async def get_readiness_statuses(
        self, sha: str, repo_full_name: str
    ) -> List[Dict[str, Any]]:
        """Commit statuses for the exact observed source commit."""
        return await self._readiness_pages(
            f"{self._repo(repo_full_name)}/commit/{quote(sha, safe='')}/statuses"
        )

    async def get_readiness_tasks(
        self, pr_id: int, repo_full_name: str
    ) -> List[Dict[str, Any]]:
        """All PR tasks, not just the first provider page."""
        return await self._readiness_pages(f"{self._pr(pr_id, repo_full_name)}/tasks")

    async def list_pull_requests(
        self,
        state: str = "open",
        limit: int = 20,
        page: int = 1,
        repo_full_name: Optional[str] = None,
        source_branch: Optional[str] = None,
    ) -> Dict[str, Any]:
        """List pull requests in the shared PR list shape.

        Args:
            state: ``open`` (Bitbucket ``OPEN``) or another Bitbucket state.
            limit: Page size (``pagelen``, at most 50 on Bitbucket).
            page: 1-based page number.
            repo_full_name: ``workspace/repo``; defaults to the bound one.
            source_branch: Only pull requests from this source branch
                (a Bitbucket ``q`` filter on ``source.branch.name``).

        Returns:
            ``{"items": [...], "has_more": bool}``.
        """
        params: Dict[str, Any] = {
            "state": state.upper(),
            "pagelen": max(1, min(int(limit), 50)),
            "page": max(1, int(page)),
            "sort": "-updated_on",
        }
        if source_branch:
            escaped = str(source_branch).replace("\\", "\\\\").replace('"', '\\"')
            params["q"] = f'source.branch.name = "{escaped}"'
        data = await self._get_json(
            f"{self._repo(repo_full_name)}/pullrequests", params=params
        )
        items = [
            self._normalize_listed_pull_request(pr) for pr in data.get("values") or []
        ]
        return {"items": items, "has_more": bool(data.get("next"))}

    async def list_open_pull_requests_by_source_branch(
        self, branch: str
    ) -> Dict[str, Any]:
        """Open pull requests whose source is ``branch``, in the shared shape."""
        return await self.list_pull_requests(
            state="open", limit=5, page=1, source_branch=branch
        )

    async def create_pull_request(
        self,
        title: str,
        source_branch: str,
        target_branch: str,
        description: Optional[str] = None,
        draft: bool = False,
        assignees: Optional[List[str]] = None,
        reviewers: Optional[List[str]] = None,
        labels: Optional[List[str]] = None,
        milestone: Optional[str] = None,
        close_source_branch: bool = False,
        repo_full_name: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Create a pull request and return the shared normalized PR object.

        Reviewers are applied with a follow-up update so an unknown reviewer
        cannot fail a creation that already succeeded; a failure is logged.
        Assignees, labels and milestones have no Bitbucket Cloud equivalent
        and are ignored with a log line.

        Args:
            title: Pull request title.
            source_branch: Branch containing the changes.
            target_branch: Branch to merge into.
            description: Markdown description.
            draft: Create as a draft pull request.
            assignees: Ignored on Bitbucket Cloud.
            reviewers: Reviewer UUIDs or Atlassian account ids.
            labels: Ignored on Bitbucket Cloud.
            milestone: Ignored on Bitbucket Cloud.
            close_source_branch: Delete the source branch after the merge.
            repo_full_name: ``workspace/repo``; defaults to the bound one.

        Returns:
            Dict with ``id``, ``number``, ``title``, ``description``,
            ``state``, ``url``, ``is_draft``, ``source_branch`` and
            ``target_branch``, like the other trackers.
        """
        payload: Dict[str, Any] = {
            "title": title,
            "description": description or "",
            "source": {"branch": {"name": source_branch}},
            "destination": {"branch": {"name": target_branch}},
            "close_source_branch": bool(close_source_branch),
        }
        if draft:
            payload["draft"] = True
        response = await self._request(
            "POST", f"{self._repo(repo_full_name)}/pullrequests", json=payload
        )
        pr = response.json()
        pr_id = int(pr.get("id") or 0)
        logger.info("Created Bitbucket pull request #%s", pr_id)

        for name, value in (("assignees", assignees), ("labels", labels)):
            if value:
                logger.info(
                    "Bitbucket pull requests have no %s; ignoring %s entries",
                    name,
                    len(value),
                )
        if milestone:
            logger.info("Bitbucket pull requests have no milestones; ignoring")

        if reviewers:
            entries = [
                {"uuid": "{" + normalize_uuid(reviewer) + "}"}
                if looks_like_uuid(reviewer)
                else {"account_id": str(reviewer)}
                for reviewer in reviewers
            ]
            try:
                response = await self._request(
                    "PUT",
                    self._pr(pr_id, repo_full_name),
                    json={"title": title, "reviewers": entries},
                )
                pr = response.json()
            except (TrackerResponseError, TrackerPermissionError) as exc:
                logger.warning(
                    "Failed to add reviewers to Bitbucket PR #%s: %s",
                    pr_id,
                    type(exc).__name__,
                )

        return self._normalize_created_pull_request(pr)

    def _normalize_created_pull_request(self, pr: Dict[str, Any]) -> Dict[str, Any]:
        """Map a created or updated PR onto the shape GitHub creation returns."""
        attributes = build_object_attributes(pr)
        return {
            "id": str(pr.get("id") or 0),
            "number": int(pr.get("id") or 0),
            "title": attributes["title"] or "",
            "description": attributes["description"],
            "state": attributes["state"] or "open",
            "url": attributes["url"] or "",
            "is_draft": attributes["draft"],
            "source_branch": attributes["source_branch"] or "",
            "target_branch": attributes["target_branch"] or "",
        }

    async def branch_exists(
        self, branch: str, repo_full_name: Optional[str] = None
    ) -> bool:
        """Whether ``branch`` exists on the repository.

        Raises on anything other than a clean found / not-found answer so a
        caller can tell "absent" from "could not check".
        """
        response = await self._request(
            "GET",
            f"{self._repo(repo_full_name)}/refs/branches/{quote(branch, safe='')}",
            allow_status=(404,),
        )
        return response.status_code == 200

    async def create_commit_status(
        self,
        sha: str,
        state: str,
        context: str = "preloop",
        description: Optional[str] = None,
        target_url: Optional[str] = None,
        repo_full_name: Optional[str] = None,
        refname: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Create or refresh a commit build status.

        Maps the shared ``pending``/``success``/``failure``/``error`` states
        onto Bitbucket build states. A second post with the same key updates
        the existing status in place (Bitbucket answers the duplicate POST
        with an error, which is retried as a PUT on the keyed status).

        Args:
            sha: Commit hash.
            state: ``pending``, ``success``, ``failure`` or ``error``.
            context: Status key (Bitbucket ``key``, at most 40 characters).
            description: Short description.
            target_url: Absolute link shown next to the status. Bitbucket
                requires one; the repository web page is used when missing.
            repo_full_name: ``workspace/repo``; defaults to the bound one.
            refname: Source branch of the pull request. Bitbucket shows the
                status on a pull request only when ``refname`` names its
                source branch; without it the status is on the commit only.

        Returns:
            Dict with ``key``, ``state``, ``description`` and ``url``.
        """
        bitbucket_state = COMMIT_STATUS_STATES.get(str(state).lower())
        if bitbucket_state is None:
            raise ValueError(f"Unsupported commit status state: {state}")
        key = (context or "preloop")[:40]
        full_name = repo_full_name or self.repo_full_name or ""
        url = target_url
        if not url or not str(url).startswith(("http://", "https://")):
            # Bitbucket rejects a build status without an absolute URL.
            url = f"https://bitbucket.org/{full_name}"
        payload: Dict[str, Any] = {
            "key": key,
            "state": bitbucket_state,
            "url": url,
        }
        if description:
            payload["description"] = description[:140]
        if refname:
            payload["refname"] = refname
        base = f"{self._repo(repo_full_name)}/commit/{quote(sha, safe='')}/statuses"
        response = await self._request(
            "POST", f"{base}/build", json=payload, allow_status=(400, 409)
        )
        if response.status_code in (400, 409):
            # The key already has a status on this commit: update it.
            response = await self._request(
                "PUT", f"{base}/build/{quote(key, safe='')}", json=payload
            )
        data = response.json()
        logger.info(
            "Posted Bitbucket build status '%s' (%s) on %s", key, state, sha[:8]
        )
        return {
            "key": data.get("key") or key,
            "state": data.get("state") or bitbucket_state,
            "description": data.get("description"),
            "url": data.get("url") or url,
        }

    @staticmethod
    def _normalize_listed_pull_request(pr: Dict[str, Any]) -> Dict[str, Any]:
        """Map a Bitbucket pull request onto the shared PR list shape."""
        attributes = build_object_attributes(pr)
        return {
            "number": int(pr.get("id") or 0),
            "iid": int(pr.get("id") or 0),
            "title": attributes["title"] or "",
            "description": attributes["description"],
            "url": attributes["url"] or "",
            "author": attributes["author"] or "",
            "source_branch": attributes["source_branch"] or "",
            "target_branch": attributes["target_branch"] or "",
            "head_sha": attributes["last_commit"]["id"],
            "state": attributes["state"] or "open",
            "draft": attributes["draft"],
            "created_at": pr.get("created_on"),
            "updated_at": pr.get("updated_on"),
        }

    async def get_pull_request_diff(
        self, pr_id: int | str, repo_full_name: Optional[str] = None
    ) -> str:
        """Return the unified diff (the API answers with a redirect)."""
        response = await self._request("GET", f"{self._pr(pr_id, repo_full_name)}/diff")
        return response.text

    async def get_pull_request_diffstat(
        self, pr_id: int | str, repo_full_name: Optional[str] = None
    ) -> List[Dict[str, Any]]:
        """Return per-file change statistics."""
        return await self._paginate(f"{self._pr(pr_id, repo_full_name)}/diffstat")

    async def get_pull_request_commits(
        self, pr_id: int | str, repo_full_name: Optional[str] = None
    ) -> List[Dict[str, Any]]:
        """Return the commits on the pull request."""
        return await self._paginate(f"{self._pr(pr_id, repo_full_name)}/commits")

    async def get_pull_request_comments(
        self, pr_id: int | str, repo_full_name: Optional[str] = None
    ) -> List[Dict[str, Any]]:
        """Return all comments (general and inline) on the pull request."""
        return await self._paginate(f"{self._pr(pr_id, repo_full_name)}/comments")

    async def add_pull_request_comment(
        self,
        pr_id: int | str,
        body: str,
        *,
        repo_full_name: Optional[str] = None,
        path: Optional[str] = None,
        line: Optional[int] = None,
        old_line: Optional[int] = None,
        parent_id: Optional[int | str] = None,
    ) -> Dict[str, Any]:
        """Post a general, inline or reply comment.

        Args:
            pr_id: Pull request id.
            body: Markdown body.
            repo_full_name: ``workspace/repo``; defaults to the bound one.
            path: File path for an inline comment.
            line: New-file line for an inline comment (Bitbucket ``to``).
            old_line: Old-file line for a comment on a removed line
                (Bitbucket ``from``).
            parent_id: Comment id to reply to.

        Returns:
            The created comment object.
        """
        payload: Dict[str, Any] = {"content": {"raw": body}}
        if path:
            inline: Dict[str, Any] = {"path": path}
            if line is not None:
                inline["to"] = int(line)
            if old_line is not None:
                inline["from"] = int(old_line)
            payload["inline"] = inline
        if parent_id is not None:
            payload["parent"] = {"id": int(parent_id)}
        response = await self._request(
            "POST", f"{self._pr(pr_id, repo_full_name)}/comments", json=payload
        )
        return response.json()

    async def update_pull_request_comment(
        self,
        pr_id: int | str,
        comment_id: int | str,
        body: str,
        *,
        repo_full_name: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Replace the body of a comment."""
        response = await self._request(
            "PUT",
            f"{self._pr(pr_id, repo_full_name)}/comments/{int(comment_id)}",
            json={"content": {"raw": body}},
        )
        return response.json()

    async def delete_pull_request_comment(
        self,
        pr_id: int | str,
        comment_id: int | str,
        *,
        repo_full_name: Optional[str] = None,
    ) -> bool:
        """Delete a comment."""
        await self._request(
            "DELETE",
            f"{self._pr(pr_id, repo_full_name)}/comments/{int(comment_id)}",
        )
        return True

    async def set_comment_resolved(
        self,
        pr_id: int | str,
        comment_id: int | str,
        resolved: bool,
        *,
        repo_full_name: Optional[str] = None,
    ) -> bool:
        """Resolve or reopen a comment thread.

        A 409 means the thread is already in the requested state and is
        treated as success.
        """
        await self._request(
            "POST" if resolved else "DELETE",
            f"{self._pr(pr_id, repo_full_name)}/comments/{int(comment_id)}/resolve",
            allow_status=(409,),
        )
        return True

    async def set_approval(
        self,
        pr_id: int | str,
        approved: bool,
        *,
        repo_full_name: Optional[str] = None,
    ) -> bool:
        """Approve the pull request, or withdraw the approval."""
        await self._request(
            "POST" if approved else "DELETE",
            f"{self._pr(pr_id, repo_full_name)}/approve",
            allow_status=(409,) if approved else (404,),
        )
        return True

    async def set_changes_requested(
        self,
        pr_id: int | str,
        requested: bool,
        *,
        repo_full_name: Optional[str] = None,
    ) -> bool:
        """Request changes on the pull request, or remove the request."""
        await self._request(
            "POST" if requested else "DELETE",
            f"{self._pr(pr_id, repo_full_name)}/request-changes",
            allow_status=(409,) if requested else (404,),
        )
        return True

    async def create_pull_request_task(
        self,
        pr_id: int | str,
        content: str,
        *,
        repo_full_name: Optional[str] = None,
        comment_id: Optional[int | str] = None,
    ) -> Optional[Dict[str, Any]]:
        """Create a pull request task, if the token may.

        Tasks are optional. A 403 (for example a token without the pull
        request write scope, or a plan without tasks) is logged and skipped.

        Returns:
            The task object, or None when skipped.
        """
        payload: Dict[str, Any] = {"content": {"raw": content}}
        if comment_id is not None:
            payload["comment"] = {"id": int(comment_id)}
        try:
            response = await self._request(
                "POST", f"{self._pr(pr_id, repo_full_name)}/tasks", json=payload
            )
        except TrackerPermissionError:
            logger.info(
                "Skipping Bitbucket pull request task on PR %s: token lacks "
                "permission (403)",
                pr_id,
            )
            return None
        return response.json()

    async def update_pull_request(
        self,
        pr_id: int | str,
        *,
        repo_full_name: Optional[str] = None,
        title: Optional[str] = None,
        description: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Update the title or description of a pull request."""
        payload: Dict[str, Any] = {}
        if title is not None:
            payload["title"] = title
        if description is not None:
            payload["description"] = description
        if not payload:
            return await self.get_pull_request(pr_id, repo_full_name)
        response = await self._request(
            "PUT", self._pr(pr_id, repo_full_name), json=payload
        )
        return response.json()

    def pull_request_url(
        self, pr_id: int | str, repo_full_name: Optional[str] = None
    ) -> str:
        """Return the web URL of a pull request."""
        full_name = repo_full_name or self.repo_full_name or ""
        workspace, _, slug = full_name.partition("/")
        return pull_request_web_url(workspace, slug, int(pr_id))

    @staticmethod
    def normalize_comment(comment: Dict[str, Any]) -> Dict[str, Any]:
        """Map a Bitbucket comment onto the shape GitHub comments use."""
        inline = comment.get("inline") or {}
        parent = comment.get("parent") or {}
        resolution = comment.get("resolution")
        return {
            "id": comment.get("id"),
            "author": user_name(comment.get("user")),
            "body": (comment.get("content") or {}).get("raw", ""),
            "created_at": comment.get("created_on"),
            "updated_at": comment.get("updated_on"),
            "type": "review_comment" if inline else "issue_comment",
            "path": inline.get("path"),
            "line": inline.get("to") if inline.get("to") is not None else None,
            "old_line": inline.get("from"),
            "side": (
                "LEFT"
                if inline and inline.get("to") is None and inline.get("from")
                else ("RIGHT" if inline else None)
            ),
            "in_reply_to_id": parent.get("id"),
            "html_url": ((comment.get("links") or {}).get("html") or {}).get("href"),
            "thread_id": parent.get("id") or comment.get("id"),
            "resolved": bool(resolution),
            "deleted": bool(comment.get("deleted", False)),
        }

    @staticmethod
    def object_attributes(pr: Dict[str, Any]) -> Dict[str, Any]:
        """Map a pull request onto the shared trigger ``object_attributes``."""
        return build_object_attributes(pr)

    # ------------------------------------------------------------------
    # Webhooks (repository hooks)
    # ------------------------------------------------------------------

    @staticmethod
    def _project_full_name(project: Project) -> Optional[str]:
        meta = getattr(project, "meta_data", None) or {}
        return getattr(project, "slug", None) or meta.get("full_name")

    async def _list_hooks(self, repo_full_name: str) -> List[Dict[str, Any]]:
        return await self._paginate(f"{self._repo(repo_full_name)}/hooks")

    def _stored_hook(self, db: Session, hook_uuid: str) -> Optional[Webhook]:
        return crud_webhook.get_by_external_id(
            db, external_id=hook_uuid, tracker_id=str(self.tracker_id)
        )

    def _pick_managed_hook(
        self, db: Session, matching: List[Dict[str, Any]]
    ) -> Tuple[Optional[Dict[str, Any]], List[Dict[str, Any]]]:
        """Choose the hook to keep among hooks sharing one callback URL.

        Args:
            db: Database session.
            matching: Remote hooks whose URL equals the callback URL.

        Returns:
            The hook to keep (preferring one already stored in the database)
            and the remaining duplicates to delete.
        """
        if not matching:
            return None, []
        keep = next(
            (h for h in matching if self._stored_hook(db, str(h["uuid"]))),
            matching[0],
        )
        return keep, [h for h in matching if h is not keep]

    def _hook_needs_update(
        self, db: Session, hook: Dict[str, Any], secret: str
    ) -> bool:
        """Return True when the remote hook drifted from the desired state."""
        if sorted(hook.get("events") or []) != sorted(BITBUCKET_WEBHOOK_EVENTS):
            return True
        if hook.get("active") is False:
            return True
        # Bitbucket never returns the secret; resync unless our record matches.
        stored = self._stored_hook(db, str(hook["uuid"]))
        return getattr(stored, "secret", None) != secret

    async def _remove_duplicate_hook(
        self, db: Session, full_name: str, hook: Dict[str, Any]
    ) -> None:
        """Delete a duplicate same-URL hook remotely and its stored record."""
        hook_uuid = str(hook["uuid"])
        await self.delete_webhook({"uuid": hook_uuid, "repo_full_name": full_name})
        stored = self._stored_hook(db, hook_uuid)
        if stored is not None:
            crud_webhook.remove(db, id=stored.id)
            db.commit()
        logger.info("Removed duplicate Bitbucket hook %s on %s", hook_uuid, full_name)

    async def _matching_hooks(
        self, full_name: str, webhook_url: str
    ) -> List[Dict[str, Any]]:
        return [
            hook
            for hook in await self._list_hooks(full_name)
            if hook.get("url") == webhook_url and hook.get("uuid")
        ]

    async def _converge_after_create(
        self, db: Session, full_name: str, webhook_url: str, created: Dict[str, Any]
    ) -> Dict[str, Any]:
        """Collapse same-URL hooks left by overlapping registrations.

        Every racer keeps the hook with the lowest uuid, so concurrent
        registrations converge on the same hook and delete the others.
        """
        matching = await self._matching_hooks(full_name, webhook_url)
        if len(matching) <= 1:
            return matching[0] if matching else created
        winner = min(matching, key=lambda h: str(h["uuid"]))
        for hook in matching:
            if hook is not winner:
                try:
                    await self._remove_duplicate_hook(db, full_name, hook)
                except TrackerResponseError as exc:
                    # Another racer may already have deleted it.
                    logger.info(
                        "Duplicate hook %s already gone: %s", hook, type(exc).__name__
                    )
        return winner

    def _upsert_stored_hook(
        self,
        db: Session,
        project: Project,
        external_id: str,
        webhook_url: str,
        secret: str,
    ) -> None:
        """Record the kept hook, refreshing a stale row after reconciliation."""
        desired = {
            "url": webhook_url,
            "secret": secret,
            "events": list(BITBUCKET_WEBHOOK_EVENTS),
        }
        stored = self._stored_hook(db, external_id)
        if stored is None:
            crud_webhook.create(
                db,
                obj_in={
                    "external_id": external_id,
                    "project_id": project.id,
                    **desired,
                },
            )
        elif any(getattr(stored, key, None) != value for key, value in desired.items()):
            crud_webhook.update(db, db_obj=stored, obj_in=desired)

    async def register_webhook(self, **kwargs: Any) -> bool:
        """Idempotently create or reconcile the repository hook for a project.

        Hooks are matched by callback URL: one is reused (and updated only
        when its events, state or secret drifted), extra same-URL duplicates
        are deleted, and hooks with other URLs are never touched.

        Keyword Args:
            db: Database session.
            project: The Preloop project (repository).
            webhook_url: Target URL.
            secret: Shared secret; Bitbucket signs deliveries with it.

        Returns:
            True when the hook exists afterwards.
        """
        db: Session = kwargs["db"]
        project: Project = kwargs["project"]
        webhook_url: str = kwargs["webhook_url"]
        secret: str = kwargs["secret"]
        full_name = self._project_full_name(project)
        if not full_name:
            logger.error("Bitbucket project %s has no repository name", project.id)
            return False
        body = {
            "description": "Preloop",
            "url": webhook_url,
            "active": True,
            "secret": secret,
            "events": list(BITBUCKET_WEBHOOK_EVENTS),
        }
        try:
            matching = await self._matching_hooks(full_name, webhook_url)
            keep, duplicates = self._pick_managed_hook(db, matching)
            for duplicate in duplicates:
                await self._remove_duplicate_hook(db, full_name, duplicate)
            if keep is None:
                response = await self._request(
                    "POST", f"{self._repo(full_name)}/hooks", json=body
                )
                hook = await self._converge_after_create(
                    db, full_name, webhook_url, response.json()
                )
            elif self._hook_needs_update(db, keep, secret):
                hook_uuid = keep.get("uuid")
                response = await self._request(
                    "PUT",
                    f"{self._repo(full_name)}/hooks/{quote(str(hook_uuid), safe='')}",
                    json=body,
                )
                hook = response.json() or keep
            else:
                hook = keep
        except (TrackerResponseError, TrackerAuthenticationError) as exc:
            logger.error(
                "Failed to register Bitbucket webhook for %s: %s",
                full_name,
                type(exc).__name__,
            )
            return False

        external_id = str(hook.get("uuid") or "")
        self._upsert_stored_hook(db, project, external_id, webhook_url, secret)
        return True

    async def register_project_webhook(
        self, db: Session, project: Project, webhook_url: str, secret: str
    ) -> bool:
        """Alias matching the GitLab client."""
        return await self.register_webhook(
            db=db, project=project, webhook_url=webhook_url, secret=secret
        )

    async def is_webhook_registered_for_project(
        self, project: Project, webhook_url: str
    ) -> bool:
        """Return True when the repository has a hook for ``webhook_url``."""
        full_name = self._project_full_name(project)
        if not full_name:
            return False
        try:
            hooks = await self._list_hooks(full_name)
        except (TrackerResponseError, TrackerAuthenticationError) as exc:
            logger.error(
                "Failed to list Bitbucket hooks for %s: %s",
                full_name,
                type(exc).__name__,
            )
            return False
        return any(hook.get("url") == webhook_url for hook in hooks)

    async def is_webhook_registered_for_organization(
        self, organization: Organization, webhook_url: str
    ) -> bool:
        """Workspace hooks are not used; hooks are per repository."""
        return False

    async def is_webhook_registered(self, webhook: Webhook) -> bool:
        """Return True when the stored hook still exists in Bitbucket."""
        project = getattr(webhook, "project", None)
        full_name = self._project_full_name(project) if project else None
        if not webhook.external_id or not full_name:
            return False
        try:
            response = await self._request(
                "GET",
                f"{self._repo(full_name)}/hooks/"
                f"{quote(str(webhook.external_id), safe='')}",
                allow_status=(404,),
            )
        except TrackerResponseError as exc:
            logger.error("Failed to check Bitbucket hook: %s", type(exc).__name__)
            return False
        return response.status_code == 200

    async def get_webhooks(self) -> List[Dict[str, Any]]:
        """List hooks on the bound repository, if any."""
        if not self.repo_full_name:
            return []
        return await self._list_hooks(self.repo_full_name)

    async def delete_webhook(self, webhook: Dict[str, Any]) -> bool:
        """Delete a hook given ``{"uuid", "repo_full_name"}``."""
        full_name = webhook.get("repo_full_name") or self.repo_full_name
        hook_uuid = webhook.get("uuid") or webhook.get("id")
        if not full_name or not hook_uuid:
            return False
        await self._request(
            "DELETE",
            f"{self._repo(full_name)}/hooks/{quote(str(hook_uuid), safe='')}",
            allow_status=(404,),
        )
        return True

    async def unregister_webhook(self, **kwargs: Any) -> bool:
        """Delete one stored hook in Bitbucket and in the database."""
        db: Optional[Session] = kwargs.get("db")
        webhook: Optional[Webhook] = kwargs.get("webhook")
        if db is None or webhook is None:
            return False
        project = getattr(webhook, "project", None)
        full_name = self._project_full_name(project) if project else None
        try:
            if full_name and webhook.external_id:
                await self.delete_webhook(
                    {"uuid": webhook.external_id, "repo_full_name": full_name}
                )
        except (TrackerResponseError, TrackerAuthenticationError) as exc:
            logger.error("Failed to delete Bitbucket hook: %s", type(exc).__name__)
            return False
        crud_webhook.remove(db, id=webhook.id)
        return True

    async def unregister_all_webhooks(
        self, db: Session, webhook_url_pattern: Optional[str] = None
    ) -> Dict[str, int]:
        """Delete every stored hook for this tracker's repositories."""
        from preloop.models.crud import crud_project

        results = {"unregistered": 0, "failed": 0, "not_found": 0}
        for project in crud_project.get_for_tracker(db, tracker_id=self.tracker_id):
            for webhook in crud_webhook.get_all_by_project(db, project_id=project.id):
                if webhook_url_pattern and webhook_url_pattern not in (
                    webhook.url or ""
                ):
                    continue
                if await self.unregister_webhook(db=db, webhook=webhook):
                    results["unregistered"] += 1
                else:
                    results["failed"] += 1
        return results


def _error_detail(response: httpx.Response) -> str:
    try:
        data = response.json()
    except ValueError:
        return (response.text or "")[:300]
    if isinstance(data, dict):
        error = data.get("error")
        if isinstance(error, dict):
            return str(error.get("message") or error)[:300]
    return str(data)[:300]


__all__ = ["BitbucketTracker"]
