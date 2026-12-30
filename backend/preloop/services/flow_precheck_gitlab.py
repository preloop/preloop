"""Read-only flow pre-checks for GitLab.com and self-managed GitLab."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import datetime, timezone
from typing import Any
from urllib.parse import quote, urlencode
from uuid import uuid4

from requests import Timeout
from requests.utils import parse_header_links

from preloop.models import models
from preloop.services.flow_precheck_reader import (
    CAUSE_AUTH_FAILED,
    CAUSE_BAD_RESPONSE,
    CAUSE_NOT_FOUND,
    CAUSE_RATE_LIMITED,
    CAUSE_REQUEST_BUDGET,
    CAUSE_SERVER_ERROR,
    CAUSE_TIMEOUT,
    CAUSE_UNREACHABLE,
    CAUSE_UNSUPPORTED,
    DEFAULT_RATE_LIMIT_FLOOR,
    ETAG_CACHE,
    ETAG_TTL_SECONDS,
    MAX_ISSUE_PAGES,
    MAX_PULL_REQUEST_PAGES,
    MAX_REQUEST_SECONDS,
    RESULT_CACHE,
    BranchCheckState,
    CheckRunState,
    FailedRun,
    IssueState,
    PrecheckBudget,
    PrecheckError,
    OpenFixCandidate,
    PullRequestState,
    ReadPage,
    _parse_time,
    cache_ttl_seconds,
)
from preloop.services.secret_service import LOCAL_ENCRYPTED_BACKEND
from preloop.sync.exceptions import (
    TrackerAuthenticationError,
    TrackerConnectionError,
    TrackerRateLimitError,
    TrackerResponseError,
)
from preloop.sync.trackers.gitlab import GitLabTracker, gitlab_review_wait_reason
from preloop.sync.trackers.utils import ConditionalResponse

_PAGE_SIZE = 100
_MAX_PIPELINE_PAGES = 3
_MAX_JOB_PAGES = 3
_MAX_MERGE_REQUEST_DETAILS = 12
_MAX_DISCUSSION_PAGES = 2
_MAX_LABEL_EVENT_PAGES = 2

_STATUS = {
    "success": "success",
    "failed": "failure",
    "canceled": "neutral",
    "skipped": "neutral",
}
_ROLLUP = {
    "success": "SUCCESS",
    "failure": "FAILURE",
    "pending": "PENDING",
    "neutral": None,
}


def _status(row: dict[str, Any]) -> str:
    """Map a pipeline or job to the shared check states."""
    status = row.get("status")
    if status == "manual" and row.get("allow_failure"):
        return "neutral"
    return _STATUS.get(status, "pending")


def _number(row: dict[str, Any], key: str) -> int:
    """Read a REST numeric identifier."""
    value = row.get(key)
    if type(value) is not int or value <= 0:
        raise PrecheckError(CAUSE_BAD_RESPONSE, "GitLab returned an invalid identifier")
    return value


def _rows(response: ConditionalResponse) -> list[dict[str, Any]]:
    """Return a list response or report a malformed API answer."""
    rows = response.body
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        raise PrecheckError(CAUSE_BAD_RESPONSE, "GitLab returned an invalid list")
    return rows


def _mergeable(row: dict[str, Any]) -> str:
    """Read conflict and mergeability signals from a merge request."""
    status = row.get("detailed_merge_status")
    if row.get("has_conflicts") or status == "conflict":
        return "CONFLICTING"
    if status == "mergeable" or (
        status is None and row.get("merge_status") == "can_be_merged"
    ):
        return "MERGEABLE"
    return "UNKNOWN"


def _draft(row: dict[str, Any]) -> bool:
    """Read the draft flag across GitLab API versions."""
    return bool(row.get("draft") or row.get("work_in_progress"))


def _project_path(repository: str) -> str:
    """Encode a GitLab project path, including any nested subgroup."""
    if any(part in ("", ".", "..") for part in repository.split("/")):
        raise PrecheckError(CAUSE_BAD_RESPONSE, "GitLab project path is invalid")
    return f"/projects/{quote(repository, safe='')}"


class GitLabPrecheckReader:
    """Answer the four built-in checks through the tracker's GET client."""

    def __init__(
        self, client: GitLabTracker, budget: PrecheckBudget, *, credential_scope: str
    ) -> None:
        """Bind the saved tracker and the evaluation's shared request budget."""
        self._client = client
        self._budget = budget
        self._cache_ttl = cache_ttl_seconds()
        self._scope = f"gitlab:{client.tracker_id}:{client.url}:{credential_scope}"

    @classmethod
    def from_tracker(
        cls,
        tracker: models.Tracker,
        token: str,
        tracker_id: str,
        budget: PrecheckBudget,
    ) -> GitLabPrecheckReader:
        """Bind the tracker credential without making a separate auth request."""
        details = dict(tracker.connection_details or {})
        if not details.get("url"):
            details["url"] = getattr(tracker, "url", None)
        client = GitLabTracker(tracker_id, token, details, authenticate=False)
        secret = (
            tracker.credentials_secret if tracker.auth_type == "api_token" else None
        )
        # A locally stored secret's rotation version identifies its cache.
        # Other credentials share reads only within this reader's evaluation.
        credential_scope = (
            f"{secret.id}:{secret.version}"
            if secret is not None and secret.backend_type == LOCAL_ENCRYPTED_BACKEND
            else uuid4().hex
        )
        return cls(client, budget, credential_scope=credential_scope)

    async def _get(
        self,
        path: str,
        *,
        fresh: bool = False,
        request_ceiling: int | None = None,
        **params: Any,
    ) -> ConditionalResponse:
        """GET a fixed API path, preserving pagination metadata on cache hits."""
        if params:
            path = f"{path}?{urlencode(sorted(params.items()))}"
        key = f"{self._scope} GET {path}"
        cached: ConditionalResponse | None = None if fresh else RESULT_CACHE.get(key)
        if cached is not None:
            return cached
        previous: ConditionalResponse | None = ETAG_CACHE.get(key)
        if request_ceiling is not None and self._budget.requests >= request_ceiling:
            raise PrecheckError(
                CAUSE_REQUEST_BUDGET, "GitLab merge request scan reached its limit"
            )
        self._budget.spend()
        try:
            response = await self._client.conditional_get(
                path,
                previous.etag if previous else None,
                request_timeout=min(
                    MAX_REQUEST_SECONDS, self._budget.remaining_seconds()
                ),
            )
        except TrackerRateLimitError as exc:
            raise PrecheckError(
                CAUSE_RATE_LIMITED, "GitLab rate limited the read"
            ) from exc
        except TrackerAuthenticationError as exc:
            raise PrecheckError(
                CAUSE_AUTH_FAILED, "GitLab refused the credential"
            ) from exc
        except Timeout as exc:
            raise PrecheckError(CAUSE_TIMEOUT, "GitLab did not answer in time") from exc
        except TrackerConnectionError as exc:
            raise PrecheckError(CAUSE_UNREACHABLE, "GitLab is unreachable") from exc
        except TrackerResponseError as exc:
            status = exc.status_code
            if status == 403:
                cause = CAUSE_AUTH_FAILED
            elif status == 404:
                cause = CAUSE_NOT_FOUND
            elif status is not None and status >= 500:
                cause = CAUSE_SERVER_ERROR
            else:
                cause = CAUSE_BAD_RESPONSE
            raise PrecheckError(cause, f"GitLab returned HTTP {status}") from exc
        except ValueError as exc:
            raise PrecheckError(
                CAUSE_BAD_RESPONSE, "GitLab returned invalid JSON"
            ) from exc
        remaining = response.headers.get("RateLimit-Remaining") or response.headers.get(
            "X-RateLimit-Remaining", ""
        )
        if remaining.isdecimal() and int(remaining) < DEFAULT_RATE_LIMIT_FLOOR:
            raise PrecheckError(
                CAUSE_RATE_LIMITED, "GitLab quota is below the pre-check floor"
            )
        if response.not_modified and previous is not None:
            response = previous
        elif response.status != 200:
            raise PrecheckError(CAUSE_BAD_RESPONSE, "GitLab returned no representation")
        elif response.etag:
            ETAG_CACHE.put(key, response, ETAG_TTL_SECONDS)
        RESULT_CACHE.put(key, response, self._cache_ttl)
        return response

    async def _object(
        self, path: str, *, request_ceiling: int | None = None
    ) -> dict[str, Any]:
        """GET an object or report a malformed response."""
        body = (await self._get(path, request_ceiling=request_ceiling)).body
        if not isinstance(body, dict):
            raise PrecheckError(CAUSE_BAD_RESPONSE, "GitLab returned an invalid object")
        return body

    async def _default_branch(self, path: str) -> str:
        """Read the default branch name from project metadata."""
        branch = (await self._object(path)).get("default_branch")
        if not isinstance(branch, str) or not branch:
            raise PrecheckError(CAUSE_BAD_RESPONSE, "GitLab named no default branch")
        return branch

    async def _pages(
        self,
        path: str,
        *,
        max_pages: int,
        per_page: int = _PAGE_SIZE,
        fresh: bool = False,
        max_items: int | None = None,
        keep: Callable[[dict[str, Any]], bool] | None = None,
        request_ceiling: int | None = None,
        **params: Any,
    ) -> tuple[list[dict[str, Any]], bool]:
        """Follow pagination hints using only a locally generated page number."""
        items: list[dict[str, Any]] = []
        for page in range(1, max_pages + 1):
            response = await self._get(
                path,
                fresh=fresh,
                per_page=per_page,
                page=page,
                request_ceiling=request_ceiling,
                **params,
            )
            rows = _rows(response)
            items.extend(row for row in rows if keep is None or keep(row))
            next_page = response.headers.get("X-Next-Page")
            link = response.headers.get("Link")
            if next_page is not None:
                has_more = bool(next_page)
            elif link is not None:
                has_more = any(
                    part.get("rel") == "next" for part in parse_header_links(link)
                )
            else:
                has_more = len(rows) >= per_page
            if max_items is not None and len(items) >= max_items:
                return items[:max_items], has_more or len(items) > max_items
            if not has_more:
                return items, False
        return items, True

    async def list_open_pull_requests_with_state(
        self,
        repository: str,
        *,
        include_drafts: bool,
        claim_labels: Sequence[str] = (),
    ) -> ReadPage:
        """Read the oldest updated open merge requests and enrich their state."""
        path = f"{_project_path(repository)}/merge_requests"
        # Leave some room for other checks in this evaluation.
        ceiling = self._budget.max_requests - min(5, self._budget.max_requests // 4)
        items: list[PullRequestState] = []
        try:
            rows, truncated = await self._pages(
                path,
                max_pages=MAX_PULL_REQUEST_PAGES,
                per_page=_MAX_MERGE_REQUEST_DETAILS,
                max_items=_MAX_MERGE_REQUEST_DETAILS,
                keep=lambda row: include_drafts or not _draft(row),
                request_ceiling=ceiling,
                state="opened",
                scope="all",
                order_by="updated_at",
                sort="asc",
            )
            for row in rows:
                number = _number(row, "iid")
                details_path = f"{path}/{number}"
                detail = await self._object(details_path, request_ceiling=ceiling)
                if detail.get("state", "opened") != "opened":
                    continue
                if not include_drafts and _draft(detail):
                    continue
                item, partial = await self._merge_request(
                    repository, details_path, number, detail, claim_labels, ceiling
                )
                items.append(item)
                truncated = truncated or partial
        except PrecheckError as exc:
            if exc.cause != CAUSE_REQUEST_BUDGET:
                raise
            truncated = True
        return ReadPage(items=tuple(items), truncated=truncated)

    async def _merge_request(
        self,
        repository: str,
        path: str,
        number: int,
        row: dict[str, Any],
        claim_labels: Sequence[str],
        request_ceiling: int,
    ) -> tuple[PullRequestState, bool]:
        """Map one merge request and the review metadata GitLab serves separately."""
        mergeable = _mergeable(row)
        labels = tuple(row.get("labels") or ())
        review = row.get("detailed_merge_status") == "requested_changes"
        if not review and row.get("reviewers"):
            reviewers = _rows(
                await self._get(f"{path}/reviewers", request_ceiling=request_ceiling)
            )
            review = any(
                entry.get("state") == "requested_changes" for entry in reviewers
            )
        decision = "CHANGES_REQUESTED" if review else None
        if decision is None and mergeable == "MERGEABLE":
            approvals = await self._object(
                f"{path}/approvals", request_ceiling=request_ceiling
            )
            if gitlab_review_wait_reason(row, approvals, minimum=1) is None:
                decision = "APPROVED"

        unresolved = 0
        truncated = False
        if (
            row.get("user_notes_count")
            or row.get("blocking_discussions_resolved") is False
        ):
            discussions, truncated = await self._pages(
                f"{path}/discussions",
                max_pages=_MAX_DISCUSSION_PAGES,
                request_ceiling=request_ceiling,
            )
            unresolved = sum(
                any(
                    note.get("resolvable") and note.get("resolved") is False
                    for note in discussion.get("notes") or ()
                )
                for discussion in discussions
            )
        if row.get("blocking_discussions_resolved") is False:
            unresolved = max(1, unresolved)

        applied: dict[str, datetime] = {}
        wanted = {label.casefold() for label in claim_labels}
        if wanted.intersection(label.casefold() for label in labels):
            events, more = await self._pages(
                f"{path}/resource_label_events",
                max_pages=_MAX_LABEL_EVENT_PAGES,
                request_ceiling=request_ceiling,
            )
            truncated = truncated or more
            for event in events:
                name = (event.get("label") or {}).get("name")
                when = _parse_time(event.get("created_at"))
                if (
                    event.get("action") == "add"
                    and name
                    and when
                    and (name not in applied or when > applied[name])
                ):
                    applied[name] = when

        pipeline = row.get("head_pipeline") or {}
        sha = row.get("sha")
        item = PullRequestState(
            repository=repository,
            number=number,
            url=str(row.get("web_url") or ""),
            title=str(row.get("title") or ""),
            author=(row.get("author") or {}).get("username"),
            head_sha=sha,
            base_branch=row.get("target_branch"),
            updated_at=_parse_time(row.get("updated_at")),
            is_draft=_draft(row),
            labels=labels,
            label_applied_at=applied,
            review_decision=decision,
            mergeable=mergeable,
            checks_state=(
                _ROLLUP[_status(pipeline)]
                if sha and pipeline.get("sha") == sha
                else None
            ),
            unresolved_threads=unresolved,
        )
        return item, truncated

    async def list_open_fix_candidates(self, repository: str, *, base: str) -> ReadPage:
        """Read fresh same-project merge requests without enrichment."""
        rows, truncated = await self._pages(
            f"{_project_path(repository)}/merge_requests",
            max_pages=MAX_PULL_REQUEST_PAGES,
            fresh=True,
            state="opened",
            scope="all",
            target_branch=base,
        )
        return ReadPage(
            items=tuple(
                OpenFixCandidate(
                    _number(row, "iid"),
                    row["web_url"],
                    row["source_branch"],
                    row["title"],
                )
                for row in rows
                if row.get("source_project_id") is not None
                and row["source_project_id"] == row.get("target_project_id")
            ),
            truncated=truncated,
        )

    async def default_branch_check_state(
        self, repository: str, *, branch: str, required_only: bool
    ) -> BranchCheckState:
        """Read the latest pipeline on the branch head and its job states."""
        path = _project_path(repository)
        branch = branch or await self._default_branch(path)
        if branch in (".", ".."):
            raise PrecheckError(CAUSE_BAD_RESPONSE, "GitLab branch name is unavailable")
        head = await self._object(
            f"{path}/repository/branches/{quote(branch, safe='')}"
        )
        sha = (head.get("commit") or {}).get("id")
        if not sha:
            raise PrecheckError(CAUSE_BAD_RESPONSE, "GitLab returned no branch head")
        pipelines = _rows(
            await self._get(
                f"{path}/pipelines",
                ref=branch,
                sha=sha,
                per_page=1,
                order_by="id",
                sort="desc",
            )
        )
        pipeline = next((row for row in pipelines if row.get("sha") == sha), None)
        if pipeline is None:
            return BranchCheckState(repository, branch, sha, ())
        pipeline_id = _number(pipeline, "id")
        jobs, truncated = await self._pages(
            f"{path}/pipelines/{pipeline_id}/jobs", max_pages=_MAX_JOB_PAGES
        )
        checks = [
            CheckRunState(job["name"], _status(job), job.get("web_url"))
            for job in jobs
            if job.get("name") and (not required_only or not job.get("allow_failure"))
        ]
        pipeline_status = _status(pipeline)
        # Bridge jobs or failures before jobs are created can appear only in
        # the aggregate pipeline status.
        if not checks or (
            pipeline_status in ("pending", "failure")
            and not any(check.state == pipeline_status for check in checks)
        ):
            checks.append(
                CheckRunState(
                    pipeline.get("name") or "pipeline",
                    pipeline_status,
                    pipeline.get("web_url"),
                )
            )
        if truncated:
            checks.append(CheckRunState("pipeline jobs", "pending"))
        return BranchCheckState(repository, branch, sha, tuple(checks))

    async def list_queued_ci_runs(self, repository: str) -> ReadPage:
        """Not available on GitLab yet: ``ci_queue`` reads GitHub only.

        Raises:
            PrecheckError: Always, with cause ``unsupported``.
        """
        raise PrecheckError(
            CAUSE_UNSUPPORTED, "ci_queue is not available for GitLab yet"
        )

    async def list_failed_ci_runs(
        self,
        repository: str,
        *,
        since: datetime,
        branches: Sequence[str],
        limit: int,
        default_branch_and_pull_requests: bool = False,
    ) -> ReadPage:
        """Read failed branch and merge-request pipelines created in the window."""
        path = _project_path(repository)
        filters = [{"ref": branch} for branch in dict.fromkeys(branches)] or [{}]
        if default_branch_and_pull_requests:
            filters = [
                {"ref": await self._default_branch(path)},
                {"source": "merge_request_event"},
            ]
        since = since.astimezone(timezone.utc)
        items: dict[int, FailedRun] = {}
        truncated = False
        for selection in filters:
            rows, more = await self._pages(
                f"{path}/pipelines",
                max_pages=_MAX_PIPELINE_PAGES,
                per_page=max(1, min(limit, _PAGE_SIZE)),
                status="failed",
                updated_after=since.isoformat(),
                order_by="id",
                sort="desc",
                **selection,
            )
            matching: list[FailedRun] = []
            for row in rows:
                created = _parse_time(row.get("created_at"))
                if created is None or created < since:
                    continue
                matching.append(
                    FailedRun(
                        repository=repository,
                        id=_number(row, "id"),
                        url=str(row.get("web_url") or ""),
                        workflow=str(
                            row.get("name") or row.get("source") or "pipeline"
                        ),
                        branch=row.get("ref"),
                        head_sha=row.get("sha"),
                        event=row.get("source") or selection.get("source"),
                        created_at=created,
                    )
                )
            truncated = truncated or more or len(matching) > limit
            for run in matching[:limit]:
                items[run.id] = run
        ordered = sorted(
            items.values(), key=lambda run: run.created_at or since, reverse=True
        )
        return ReadPage(items=tuple(ordered), truncated=truncated)

    async def list_issues(
        self,
        repository: str,
        *,
        labels_all: Sequence[str],
        milestone: str | None,
        unassigned: bool,
    ) -> ReadPage:
        """Read open issues, oldest first, using GitLab's project issue filters."""
        params = dict(state="opened", scope="all", order_by="created_at", sort="asc")
        if labels_all:
            params["labels"] = ",".join(labels_all)
        if milestone:
            params["milestone"] = milestone
        if unassigned:
            params["assignee_id"] = "None"
        rows, truncated = await self._pages(
            f"{_project_path(repository)}/issues",
            max_pages=MAX_ISSUE_PAGES,
            **params,
        )
        return ReadPage(
            items=tuple(
                IssueState(
                    repository=repository,
                    number=_number(row, "iid"),
                    url=str(row.get("web_url") or ""),
                    title=str(row.get("title") or ""),
                    labels=tuple(row.get("labels") or ()),
                    assignees=tuple(
                        user["username"]
                        for user in row.get("assignees") or ()
                        if user.get("username")
                    ),
                    milestone=(row.get("milestone") or {}).get("title"),
                    created_at=_parse_time(row.get("created_at")),
                    updated_at=_parse_time(row.get("updated_at")),
                )
                for row in rows
            ),
            truncated=truncated,
        )
