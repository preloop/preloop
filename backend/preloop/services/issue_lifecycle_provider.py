"""Live provider authority and idempotent external effects for issue lifecycles."""

import asyncio
import ipaddress
import json
import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from hashlib import sha256
from typing import Any, Protocol
from urllib.parse import urlparse

PUBLICATION_TIMEOUT_SECONDS = 8.0
PUBLICATION_MAX_REQUESTS = 128
# Runtime evidence is bounded so it never starves the audit's own requests.
EVIDENCE_MAX_WORKFLOW_RUNS = 3
EVIDENCE_MAX_DEPLOYMENTS = 5
EVIDENCE_TEXT_LIMIT = 500
# Own deadline inside the publication deadline, so a slow source is recorded
# as unavailable instead of cancelling audit scheduling.
EVIDENCE_TIMEOUT_SECONDS = 3.0
_EVIDENCE_SOURCES = ("checks", "artifacts", "previews")


def preview_url_allowed(url: Any) -> bool:
    """Accept only http(s) URLs whose host is not a local or private literal.

    Hostnames are resolved later in the sandbox, whose prompt applies the
    same rule; this drops what is refusable before it reaches the prompt.
    """
    parsed = urlparse(str(url or ""))
    host = (parsed.hostname or "").lower()
    if parsed.scheme not in {"http", "https"} or not host:
        return False
    if host == "localhost" or host.endswith((".localhost", ".internal")):
        return False
    try:
        return ipaddress.ip_address(host).is_global
    except ValueError:
        return True


@dataclass
class _PublicationBudget:
    remaining_requests: int


_publication_budget: ContextVar[_PublicationBudget | None] = ContextVar(
    "lifecycle_publication_budget", default=None
)


@asynccontextmanager
async def publication_budget() -> AsyncIterator[None]:
    """Bound provider work while retaining serialized, deduplicated effects."""
    token = _publication_budget.set(_PublicationBudget(PUBLICATION_MAX_REQUESTS))
    deadline = asyncio.timeout(PUBLICATION_TIMEOUT_SECONDS)
    try:
        async with deadline:
            yield
    except TimeoutError as exc:
        if not deadline.expired():
            raise
        raise ValueError("lifecycle_publication_deadline_exceeded") from exc
    finally:
        _publication_budget.reset(token)


@dataclass(frozen=True)
class IssueSnapshot:
    """A scope revision excludes labels/comments changed by automation."""

    number: int | str
    title: str
    body: str
    state: str
    url: str
    labels: tuple[str, ...]

    @property
    def revision(self) -> str:
        """Fingerprint implementation scope, not mutable presentation metadata."""
        return sha256(
            json.dumps([self.title, self.body], ensure_ascii=False).encode()
        ).hexdigest()


@dataclass(frozen=True)
class MergeLink:
    """Provider-verified PR association and immutable merged commit."""

    number: int
    sha: str
    url: str


class LifecycleProvider(Protocol):
    """Implementations must re-read authority and use additive label updates."""

    async def issue(self, number: int | str) -> IssueSnapshot:
        """Return the current issue snapshot."""

    async def merged_links(self, number: int | str) -> list[MergeLink]:
        """Return merge links attached to the issue."""

    async def require_ready_label(self, label: str) -> None:
        """Fail closed when the ready label is not available."""

    async def add_ready_label(self, number: int, label: str, revision: str) -> None:
        """Add the ready label without replacing existing labels."""

    async def upsert_comment(self, number: int, marker: str, body: str) -> str:
        """Create or replace the marked comment and return its identity."""

    async def ensure_follow_up(
        self, number: int, marker: str, title: str, body: str
    ) -> str:
        """Create the follow-up issue once and return its identity."""

    async def runtime_evidence(self, sha: str) -> dict[str, Any]:
        """Return CI check runs, artifacts and previews recorded for ``sha``."""

    async def check_evidence(self, sha: str) -> dict[str, Any]:
        """Return only normalized check runs and read failures for a CI wait."""


class GitHubRequests(Protocol):
    """Existing tracker transport handles PAT, installation and OAuth auth."""

    async def _request(
        self,
        method: str,
        endpoint: str,
        data: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
    ) -> Any:
        """Issue an authenticated tracker request."""


class GitHubLifecycleProvider:
    """GitHub adapter. Unknown/truncated authority fails closed."""

    _CHECK_RUN_PAGE_SIZE = 100
    _CHECK_RUN_MAX_PAGES = 10

    def __init__(self, client: GitHubRequests, repository: str) -> None:
        if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repository):
            raise ValueError("invalid_lifecycle_repository")
        self.client = client
        self.repository = repository
        self.root = f"/repos/{repository}"

    async def _request(
        self,
        method: str,
        endpoint: str,
        data: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
    ) -> Any:
        budget = _publication_budget.get()
        if budget is not None:
            if budget.remaining_requests <= 0:
                raise ValueError("lifecycle_publication_request_budget_exhausted")
            budget.remaining_requests -= 1
        return await self.client._request(method, endpoint, data=data, params=params)

    async def _rows(
        self, endpoint: str, params: dict[str, Any] | None = None
    ) -> AsyncIterator[dict[str, Any]]:
        # Page 101 is an exhaustion probe. Exactly 10,000 results are complete;
        # anything beyond the bound fails closed before a new remote effect.
        for page in range(1, 102):
            batch = await self._request(
                "GET",
                endpoint,
                params={**(params or {}), "per_page": 100, "page": page},
            )
            if not isinstance(batch, list):
                raise ValueError("invalid_lifecycle_provider_response")
            if page == 101 and batch:
                raise ValueError("lifecycle_provider_results_truncated")
            for row in batch:
                yield row
            if len(batch) < 100:
                return

    async def _pages(
        self, endpoint: str, params: dict[str, Any] | None = None
    ) -> list[dict[str, Any]]:
        return [row async for row in self._rows(endpoint, params)]

    async def issue(self, number: int | str) -> IssueSnapshot:
        """Read authoritative scope and preserve project-owned label names."""
        if not isinstance(number, int):
            raise ValueError("invalid_github_issue_number")
        raw = await self._request("GET", f"{self.root}/issues/{number}")
        if raw.get("pull_request"):
            raise ValueError("lifecycle_target_is_pull_request")
        return IssueSnapshot(
            number,
            raw["title"],
            raw.get("body") or "",
            raw["state"],
            raw["html_url"],
            tuple(label["name"] for label in raw.get("labels", [])),
        )

    async def merged_links(self, number: int | str) -> list[MergeLink]:
        """Require a closing commit tied to a provider-linked merged PR.

        A completed/manual close with no closing commit never qualifies.
        Linked PRs are reloaded rather than trusting webhook body text.
        """
        snapshot = await self.issue(number)
        if snapshot.state != "closed":
            return []
        timeline = await self._pages(f"{self.root}/issues/{number}/timeline")
        closes = [item for item in timeline if item.get("event") == "closed"]
        if not closes:
            return []
        closing_sha = closes[-1].get("commit_id", "")
        if closing_sha is None:
            return await self._merged_closer(number, timeline)
        if not closing_sha:
            return []
        numbers = set()
        for item in timeline:
            source = (item.get("source") or {}).get("issue") or {}
            pull_request = source.get("pull_request") or {}
            source_repo = source.get("repository", {}).get("full_name")
            pr_path = urlparse(pull_request.get("url", "")).path
            if pull_request and (
                source_repo == self.repository
                or pr_path == f"{self.root}/pulls/{source.get('number')}"
            ):
                numbers.add(source["number"])
        # The closing commit's associated PRs also cover auto-close timelines
        # where GitHub omitted a separate cross-reference event.
        associated = await self._pages(f"{self.root}/commits/{closing_sha}/pulls")
        numbers.update(
            pr["number"]
            for pr in associated
            if pr.get("base", {}).get("repo", {}).get("full_name") == self.repository
        )
        links = []
        for pr_number in sorted(numbers):
            pr = await self._request("GET", f"{self.root}/pulls/{pr_number}")
            sha = pr.get("merge_commit_sha") or ""
            if (
                pr.get("merged")
                and re.fullmatch(r"[0-9a-f]{40}", sha)
                and pr.get("base", {}).get("repo", {}).get("full_name")
                == self.repository
            ):
                links.append(MergeLink(pr_number, sha, pr["html_url"]))
        if not any(link.sha == closing_sha for link in links):
            return []
        # Audit the final closing revision once, retaining all linked merged
        # contributions in its evidence envelope.
        return sorted(links, key=lambda link: link.sha == closing_sha)

    async def _merged_closer(
        self, number: int, timeline: list[dict[str, Any]]
    ) -> list[MergeLink]:
        """Verify the PR explicitly recorded by the latest issue close."""
        state_changes = [
            item for item in timeline if item.get("event") in {"closed", "reopened"}
        ]
        latest = state_changes[-1]
        closed_at = latest.get("created_at")
        # Both APIs return UTC timestamps in the same format. A tied state
        # change leaves the fallback without an unambiguous close.
        if (
            latest["event"] != "closed"
            or not isinstance(closed_at, str)
            or not closed_at
            or any(
                not isinstance(timestamp, str) or timestamp >= closed_at
                for timestamp in (item.get("created_at") for item in state_changes[:-1])
            )
        ):
            return []

        owner, repository = self.repository.split("/")
        result = await self._request(
            "POST",
            "/graphql",
            data={
                "query": """
                    query IssueCloser(
                      $owner: String!, $repository: String!, $number: Int!
                    ) {
                      repository(owner: $owner, name: $repository) {
                        nameWithOwner
                        issue(number: $number) {
                          number
                          state
                          closedAt
                          timelineItems(
                            last: 2, itemTypes: [CLOSED_EVENT, REOPENED_EVENT]
                          ) {
                            nodes {
                              __typename
                              ... on ReopenedEvent { createdAt }
                              ... on ClosedEvent {
                                id
                                createdAt
                                closer {
                                  __typename
                                  ... on PullRequest {
                                    number
                                    repository { nameWithOwner }
                                    merged
                                    mergedAt
                                    mergeCommit { oid }
                                  }
                                }
                              }
                            }
                          }
                        }
                      }
                    }
                """,
                "variables": {
                    "owner": owner,
                    "repository": repository,
                    "number": number,
                },
            },
        )
        if not isinstance(result, dict) or result.get("errors"):
            return []
        repo_name = self.repository.casefold()
        try:
            repo = result["data"]["repository"]
            issue = repo["issue"]
            nodes = issue["timelineItems"]["nodes"]
            if (
                str(repo["nameWithOwner"]).casefold() != repo_name
                or issue["number"] != number
                or issue["state"] != "CLOSED"
                or issue["closedAt"] != closed_at
                or not isinstance(nodes, list)
                or not 1 <= len(nodes) <= 2
                or (len(nodes) == 2 and nodes[0]["createdAt"] >= closed_at)
            ):
                return []
            event = nodes[-1]
            if (
                event["__typename"] != "ClosedEvent"
                or event["createdAt"] != closed_at
                or (latest.get("node_id") and latest["node_id"] != event["id"])
            ):
                return []
            closer = event["closer"]
            pr_number = closer["number"]
            sha = closer["mergeCommit"]["oid"]
            merged_at = closer["mergedAt"]
            if (
                closer["__typename"] != "PullRequest"
                or str(closer["repository"]["nameWithOwner"]).casefold() != repo_name
                or type(pr_number) is not int
                or pr_number <= 0
                or closer["merged"] is not True
                or not isinstance(merged_at, str)
                or not merged_at
                or merged_at > closed_at
                or not isinstance(sha, str)
                or not re.fullmatch(r"[0-9a-f]{40}", sha)
            ):
                return []
        except (KeyError, TypeError):
            return []

        pr = await self._request("GET", f"{self.root}/pulls/{pr_number}")
        try:
            if (
                pr["number"] == pr_number
                and pr["merged"] is True
                and pr["merged_at"] == merged_at
                and pr["merge_commit_sha"] == sha
                and str(pr["base"]["repo"]["full_name"]).casefold() == repo_name
                and isinstance(pr["html_url"], str)
                and pr["html_url"]
            ):
                return [MergeLink(pr_number, sha, pr["html_url"])]
        except (KeyError, TypeError):
            return []
        return []

    async def require_ready_label(self, label: str) -> None:
        """Require an existing repository label; never create project vocabulary."""
        async for row in self._rows(f"{self.root}/labels"):
            if row.get("name") == label:
                return
        raise ValueError("ready_label_not_found")

    async def add_ready_label(self, number: int, label: str, revision: str) -> None:
        """Apply the ready label after `_ready` already required it exists.

        Scope is re-read here because the issue can change between the two
        advisory locks; the repository label list is not enumerated again.
        """
        current = await self.issue(number)
        if current.revision != revision or current.state != "open":
            raise ValueError("issue_scope_changed")
        if label not in current.labels:
            await self._request(
                "POST", f"{self.root}/issues/{number}/labels", {"labels": [label]}
            )

    async def upsert_comment(self, number: int, marker: str, body: str) -> str:
        """Recover a previous provider-success/local-rollback by durable marker."""
        existing = None
        async for item in self._rows(f"{self.root}/issues/{number}/comments"):
            if marker in (item.get("body") or ""):
                existing = item
                break
        payload = {"body": f"{body}\n\n{marker}"}
        if existing:
            result = await self._request(
                "PATCH", f"{self.root}/issues/comments/{existing['id']}", payload
            )
        else:
            result = await self._request(
                "POST", f"{self.root}/issues/{number}/comments", payload
            )
        return result["html_url"]

    async def ensure_follow_up(
        self, number: int, marker: str, title: str, body: str
    ) -> str:
        """Search linked work before creating; omit all readiness labels.

        List instead of search avoids GitHub search-index lag after a timeout.
        Markers intentionally survive across subsequent merges of the issue.
        """
        async for issue in self._rows(
            f"{self.root}/issues",
            {"state": "all", "sort": "created", "direction": "desc"},
        ):
            existing_body = issue.get("body") or ""
            # Human-created linked follow-ups need not know our marker. An
            # exact criterion reference or matching title plus source link is
            # sufficient to reuse them instead of filing parallel work.
            source = next(
                (
                    line.removeprefix("Source: ")
                    for line in body.splitlines()
                    if line.startswith("Source: ")
                ),
                "",
            )
            criterion = next(
                (
                    line
                    for line in body.splitlines()
                    if line.startswith("Acceptance criterion: ")
                ),
                "",
            )
            linked = (
                bool(source)
                and source in existing_body
                and (
                    issue.get("title") == title
                    or (criterion and criterion in existing_body.splitlines())
                )
            )
            if not issue.get("pull_request") and (marker in existing_body or linked):
                return issue["html_url"]
        result = await self._request(
            "POST",
            f"{self.root}/issues",
            {"title": title, "body": f"{body}\n\n{marker}", "labels": []},
        )
        return result["html_url"]

    async def _check_runs(self, sha: str) -> list[dict[str, Any]]:
        """Normalize a complete, bounded check-run list at the pinned SHA."""
        page_size = self._CHECK_RUN_PAGE_SIZE
        total = None
        listed: dict[int, dict[str, Any]] = {}
        for page in range(1, self._CHECK_RUN_MAX_PAGES + 1):
            raw = await self._request(
                "GET",
                f"{self.root}/commits/{sha}/check-runs",
                params={"per_page": page_size, "page": page},
            )
            count = raw.get("total_count")
            batch = raw.get("check_runs")
            if (
                type(count) is not int
                or not 0 <= count <= self._CHECK_RUN_MAX_PAGES * page_size
                or (total is not None and count != total)
                or not isinstance(batch, list)
                or len(batch) != min(page_size, count - len(listed))
            ):
                raise ValueError("check_runs_truncated")
            total = count
            for run in batch:
                run_id = run["id"]
                if type(run_id) is not int or run_id in listed:
                    raise ValueError("check_runs_truncated")
                listed[run_id] = run
            if len(listed) == total:
                break
        else:
            raise ValueError("check_runs_truncated")

        checks: list[dict[str, Any]] = []
        for run_id, run in listed.items():
            output = run.get("output") or {}
            checks.append(
                {
                    "id": f"check:{run_id}",
                    "name": str(run.get("name") or "")[:EVIDENCE_TEXT_LIMIT],
                    "status": run.get("status"),
                    "conclusion": run.get("conclusion"),
                    "url": run.get("html_url"),
                    "summary": str(output.get("title") or output.get("summary") or "")[
                        :EVIDENCE_TEXT_LIMIT
                    ],
                }
            )
        return checks

    async def check_evidence(self, sha: str) -> dict[str, Any]:
        """Poll only GitHub checks; a failed read remains explicitly unknown."""
        result: dict[str, Any] = {"revision": sha, "checks": [], "unavailable": []}
        try:
            async with asyncio.timeout(EVIDENCE_TIMEOUT_SECONDS):
                result["checks"] = await self._check_runs(sha)
        except Exception as exc:  # noqa: BLE001 - best-effort evidence read
            result["unavailable"].append({"source": "checks", "reason": repr(exc)})
        return result

    async def runtime_evidence(self, sha: str) -> dict[str, Any]:
        """Collect the runtime evidence GitHub already holds for one commit.

        Check runs, workflow-run artifacts and the newest successful status
        of each deployment of ``sha`` (its environment URL is the preview or
        staging address). Every item gets a stable ``id`` the audit cites.
        A source that cannot be read is listed under ``unavailable`` with
        the reason instead of failing the audit; nothing here is probed.

        Args:
            sha: The merge commit the audit is pinned to.

        Returns:
            The evidence bundle for the audit envelope.
        """
        bundle: dict[str, Any] = {
            "revision": sha,
            "checks": [],
            "artifacts": [],
            "previews": [],
            "unavailable": [],
        }

        def text(value: Any) -> str:
            return str(value or "")[:EVIDENCE_TEXT_LIMIT]

        async def checks() -> None:
            bundle["checks"] = await self._check_runs(sha)

        async def artifacts() -> None:
            raw = await self._request(
                "GET",
                f"{self.root}/actions/runs",
                params={"head_sha": sha, "per_page": EVIDENCE_MAX_WORKFLOW_RUNS},
            )
            runs = (raw.get("workflow_runs") or [])[:EVIDENCE_MAX_WORKFLOW_RUNS]
            for run in runs:
                listed = await self._request(
                    "GET",
                    f"{self.root}/actions/runs/{run['id']}/artifacts",
                    params={"per_page": 100},
                )
                for artifact in listed.get("artifacts") or []:
                    bundle["artifacts"].append(
                        {
                            "id": f"artifact:{artifact['id']}",
                            "name": text(artifact.get("name")),
                            "workflow": text(run.get("name")),
                            "workflow_conclusion": run.get("conclusion"),
                            "size_in_bytes": artifact.get("size_in_bytes"),
                            "expired": bool(artifact.get("expired")),
                            "url": artifact.get("archive_download_url"),
                        }
                    )

        async def previews() -> None:
            deployments = await self._request(
                "GET",
                f"{self.root}/deployments",
                params={"sha": sha, "per_page": EVIDENCE_MAX_DEPLOYMENTS},
            )
            for deployment in list(deployments or [])[:EVIDENCE_MAX_DEPLOYMENTS]:
                statuses = await self._request(
                    "GET", f"{self.root}/deployments/{deployment['id']}/statuses"
                )
                # GitHub lists statuses newest first.
                status = next(
                    (
                        item
                        for item in statuses or []
                        if item.get("state") == "success"
                        and item.get("environment_url")
                    ),
                    None,
                )
                if status is None:
                    continue
                if not preview_url_allowed(status["environment_url"]):
                    bundle["unavailable"].append(
                        {
                            "source": "previews",
                            "reason": f"refused preview:{deployment['id']}: "
                            "not a public http(s) URL",
                        }
                    )
                    continue
                bundle["previews"].append(
                    {
                        "id": f"preview:{deployment['id']}",
                        "environment": text(deployment.get("environment")),
                        "url": status["environment_url"],
                        "log_url": status.get("log_url"),
                    }
                )

        pending = dict(
            zip(_EVIDENCE_SOURCES, (checks, artifacts, previews), strict=False)
        )
        deadline = asyncio.timeout(EVIDENCE_TIMEOUT_SECONDS)
        try:
            async with deadline:
                for source, collect in list(pending.items()):
                    try:
                        await collect()
                    except Exception as exc:  # noqa: BLE001 - best-effort
                        bundle["unavailable"].append(
                            {"source": source, "reason": repr(exc)}
                        )
                    del pending[source]
        except TimeoutError:
            if not deadline.expired():
                raise
            bundle["unavailable"].extend(
                {"source": source, "reason": "timed out"} for source in pending
            )
        return bundle
