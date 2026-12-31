"""Read-only, account-key Linear GraphQL adapter."""

import asyncio
import hashlib
import hmac
import json
import time
from datetime import datetime, timezone
from typing import Any
from uuid import UUID

import httpx
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.schemas.tracker_models import (
    Issue,
    IssueComment,
    IssueCreate,
    IssueFilter,
    IssueUpdate,
    ProjectMetadata,
    TrackerConnection,
)
from preloop.sync.exceptions import TrackerConnectionError, TrackerRateLimitError

from .base import BaseTracker

_PAGE = "pageInfo { hasNextPage endCursor }"
_CHILDREN = {"labels": "name", "attachments": "url title"}
_FIELDS = """
id identifier title description url createdAt updatedAt startedAt completedAt canceledAt
state { id name type } team { id key name } project { id name } assignee { id name } creator { id name }
""" + " ".join(
    f"{key}(first:10) {{ nodes {{ {fields} }} {_PAGE} }}"
    for key, fields in _CHILDREN.items()
)


def verify_delivery(raw: bytes, signature: str, secret: str) -> bool:
    """Authenticate the original bytes and require a fresh, signed timestamp."""
    expected = hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()
    if not secret or not hmac.compare_digest(expected.encode(), signature.encode()):
        return False
    try:
        sent = json.loads(raw)["webhookTimestamp"]
        return isinstance(sent, int) and abs(time.time() * 1000 - sent) <= 60000
    except (ValueError, KeyError, TypeError):
        return False


def _delay(headers: httpx.Headers) -> float:
    """Linear reports quota resets in Unix milliseconds."""
    delays = [float(headers.get("retry-after", "0"))]
    for key in ("requests", "endpoint-requests", "complexity"):
        prefix = f"x-ratelimit-{key}-"
        if (
            headers.get(prefix + "remaining", "0") == "0"
            and prefix + "reset" in headers
        ):
            delays.append(float(headers[prefix + "reset"]) / 1000 - time.time())
    return max(0.0, *delays)


def _utc(value: datetime) -> datetime:
    """Treat filter dates without a timezone as UTC."""
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _matches(issue: Issue, filters: IssueFilter) -> bool:
    """Match common filters after expanding all pages of issue labels."""
    text = " ".join((issue.key, issue.title, issue.description or ""))
    if (filters.query or "").casefold() not in text.casefold():
        return False
    states = {
        "closed" if issue.resolved_at else "open",
        issue.status.name.casefold(),
        issue.status.category.casefold(),
    }
    if filters.status and states.isdisjoint(s.casefold() for s in filters.status):
        return False
    labels = {label.casefold() for label in issue.labels}
    if any(label.casefold() not in labels for label in filters.labels or []):
        return False
    for person, expected in (
        (issue.assignee, filters.assigned_to),
        (issue.reporter, filters.reported_by),
    ):
        if expected and (
            not person
            or expected.casefold() not in {person.id.casefold(), person.name.casefold()}
        ):
            return False
    for date, after, before in (
        (issue.created_at, filters.created_after, filters.created_before),
        (issue.updated_at, filters.updated_after, filters.updated_before),
    ):
        if after and _utc(date) <= _utc(after):
            return False
        if before and _utc(date) >= _utc(before):
            return False
    return True


class LinearTracker(BaseTracker):
    """Expose teams as organizations and team/project pairs as scoped projects."""

    tracker_type = "linear"
    hosts_issues = True
    _resume_at = 0.0
    defer_retries = False

    async def _record_quota(self, seconds: float) -> None:
        """Share exhausted quota across clients of a saved tracker."""
        from preloop.models.crud import linear_refresh
        from preloop.services.db_executor import run_db_async

        try:
            tracker_id = UUID(str(self.tracker_id))
        except ValueError:
            # Connection tests and scope previews have no persisted tracker.
            return
        await run_db_async(lambda db: linear_refresh.defer(db, tracker_id, seconds))

    async def _query(self, query: str, **variables: Any) -> dict[str, Any]:
        """Read a complete page or fail the scan before its checkpoint advances."""
        if not self.api_key:
            raise TrackerConnectionError("Linear requires a dedicated API key")
        async with httpx.AsyncClient(timeout=20) as client:
            for attempt in range(3):
                delay = self._resume_at - time.monotonic()
                if delay > 5 or (self.defer_retries and delay > 0):
                    raise TrackerRateLimitError(
                        "Linear quota exhausted", retry_after=delay
                    )
                if delay > 0:
                    await asyncio.sleep(delay)
                response = await client.post(
                    "https://api.linear.app/graphql",
                    headers={"Authorization": self.api_key},
                    json={"query": query, "variables": variables},
                )
                wait = _delay(response.headers)
                self._resume_at = time.monotonic() + wait
                body = {} if response.status_code == 429 else response.json()
                errors = body.get("errors", [])
                limited = response.status_code == 429 or any(
                    e.get("extensions", {}).get("code") == "RATELIMITED" for e in errors
                )
                if wait or limited:
                    # Even a successful final page can spend the last request.
                    await self._record_quota(wait or 60)
                if limited:
                    if self.defer_retries or wait > 5 or attempt == 2:
                        raise TrackerRateLimitError(
                            "Linear quota exhausted", retry_after=wait
                        )
                    self._resume_at = time.monotonic() + max(wait, 2**attempt)
                    continue
                if response.is_success and not errors and body.get("data"):
                    return dict(body["data"])
                break
        raise TrackerConnectionError("Linear query failed. Check key and team access.")

    async def _pages(
        self,
        root: str,
        fields: str,
        *,
        parent: str = "",
        entity: str = "",
        first: dict[str, Any] | None = None,
        filters: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        """Follow Relay cursors for top-level lists and nested connections."""
        args = "$after:String"
        variables: dict[str, Any] = {}
        options = "first:20,after:$after"
        if filters is not None:
            args += ",$filter:IssueFilter!"
            options += ",filter:$filter,includeArchived:true"
            variables["filter"] = filters
        selection = f"{root}({options}) {{ nodes {{ {fields} }} {_PAGE} }}"
        if parent:
            args += ",$id:String!"
            variables["id"] = entity
            selection = f"{parent}(id:$id) {{ {selection} }}"
        rows: list[dict[str, Any]] = []
        seen: set[str] = set()
        cursor = None
        page = first
        while True:
            if page is None:
                data = await self._query(
                    f"query({args}) {{ {selection} }}", after=cursor, **variables
                )
                page = (data[parent] if parent else data)[root]
            rows.extend(page["nodes"])
            info = page["pageInfo"]
            if not info["hasNextPage"]:
                return rows
            cursor = info["endCursor"]
            if not cursor or cursor in seen:
                raise TrackerConnectionError("Invalid Linear page cursor")
            seen.add(cursor)
            page = None

    async def test_connection(self) -> TrackerConnection:
        """Check the key separately from any member grant."""
        await self._query("query { viewer { id } }")
        return TrackerConnection(connected=True, message="Linear key verified")

    async def get_organizations(self) -> list[dict[str, Any]]:
        """List accessible teams."""
        return await self._pages("teams", "id name key")

    async def get_projects(self, organization_id: str) -> list[dict[str, Any]]:
        """Qualify shared projects by team to preserve selection boundaries."""
        rows = await self._pages(
            "projects", "id name url", parent="team", entity=organization_id
        )
        rows.append({"id": "none", "name": "Issues without a project"})
        return [
            dict(
                row,
                id=f"{organization_id}:{row['id']}",
                identifier=f"{organization_id}:{row['id']}",
            )
            for row in rows
        ]

    async def _expand(self, row: dict[str, Any]) -> dict[str, Any]:
        """Complete labels and attachments even for unusually large issues."""
        labels = row["labels"]
        if labels["pageInfo"]["hasNextPage"]:
            # Linear's nested label cursor can repeat earlier labels in
            # reverse order and silently omit the tail. Restart at the cap.
            data = await self._query(
                "query($id:String!) { issue(id:$id) { labels(first:250) "
                "{ nodes { name } pageInfo { hasNextPage } } } }",
                id=row["id"],
            )
            labels = data["issue"]["labels"]
            if labels["pageInfo"]["hasNextPage"]:
                raise TrackerConnectionError("Incomplete Linear issue labels")
        row["labels"] = list(
            {label["name"]: label for label in labels["nodes"]}.values()
        )
        row["attachments"] = await self._pages(
            "attachments",
            _CHILDREN["attachments"],
            parent="issue",
            entity=row["id"],
            first=row["attachments"],
        )
        return row

    async def get_issues(
        self, organization_id: str, project_id: str, since: datetime | None = None
    ) -> list[dict[str, Any]]:
        """Scan one selected team and project with an inclusive watermark."""
        self._check_scope(project_id)
        team, project = project_id.split(":", 1)
        if team != organization_id:
            raise ValueError("Project belongs to another team")
        filters: dict[str, Any] = {
            "team": {"id": {"eq": team}},
            "project": {"null": True} if project == "none" else {"id": {"eq": project}},
        }
        if since:
            filters["updatedAt"] = {"gte": _utc(since).isoformat()}
        rows = await self._pages("issues", _FIELDS, filters=filters)
        return [await self._expand(row) for row in rows]

    def transform_issue(
        self, issue_data: dict[str, Any], project: models.Project
    ) -> dict[str, Any]:
        """Keep provider timestamps independent of ingestion time."""
        row = issue_data
        closed = row["completedAt"] or row["canceledAt"]
        data = super().transform_issue(
            dict(
                row,
                key=row["identifier"],
                title=row["title"][:255],
                state="closed" if closed else "open",
                labels=[label["name"] for label in row["labels"]],
                assignees=[row["assignee"]] if row["assignee"] else [],
                created_at=row["createdAt"],
                updated_at=datetime.fromisoformat(row["updatedAt"]),
            ),
            project,
        )
        data["closed_at"] = datetime.fromisoformat(closed) if closed else None
        data["meta_data"]["linear"] = {
            k: row.get(k)
            for k in (
                "team",
                "project",
                "assignee",
                "state",
                "createdAt",
                "startedAt",
                "completedAt",
                "canceledAt",
                "attachments",
            )
        }
        return data

    @staticmethod
    def _issue(row: dict[str, Any]) -> Issue:
        """Convert a provider issue for tracker tools."""
        state = row["state"]
        issue = Issue.model_validate(
            dict(
                id=row["id"],
                key=row["identifier"],
                title=row["title"],
                description=row.get("description"),
                status=dict(id=state["id"], name=state["name"], category=state["type"]),
                created_at=row["createdAt"],
                updated_at=row["updatedAt"],
                resolved_at=row["completedAt"] or row["canceledAt"],
                assignee=row["assignee"],
                reporter=row.get("creator"),
                labels=[label["name"] for label in row["labels"]],
                url=row["url"],
                tracker_type="linear",
                project_key=row["team"]["id"]
                + ":"
                + (row.get("project") or {"id": "none"})["id"],
            )
        )
        issue._sync_data = row
        return issue

    def _check_scope(self, project: str) -> None:
        """Bound tool clients may only read their selected project."""
        bound = self.connection_details.get("linear_project")
        if bound and bound != project:
            raise PermissionError("Issue outside the selected Linear project")

    async def get_issue(self, issue_id: str) -> Issue:
        """Read an issue by provider ID or key."""
        data = await self._query(
            f"query($id:String!) {{ issue(id:$id) {{ {_FIELDS} }} }}", id=issue_id
        )
        row = data["issue"]
        self._check_scope(
            row["team"]["id"] + ":" + (row.get("project") or {"id": "none"})["id"]
        )
        return self._issue(await self._expand(row))

    async def search_issues(
        self,
        project_key: str,
        filter_params: IssueFilter,
        limit: int = 10,
        offset: int = 0,
    ) -> tuple[list[Issue], int]:
        """Search a single project."""
        rows = await self.get_issues(
            project_key.split(":")[0], project_key, filter_params.updated_after
        )
        matches = [
            issue for issue in map(self._issue, rows) if _matches(issue, filter_params)
        ]
        field = (filter_params.sort_by or "updated").removesuffix("_at")
        reverse = (filter_params.sort_direction or "desc").lower() == "desc"
        if field == "created":
            matches.sort(key=lambda issue: issue.created_at, reverse=reverse)
        elif field == "updated":
            matches.sort(key=lambda issue: issue.updated_at, reverse=reverse)
        elif field == "title":
            matches.sort(key=lambda issue: issue.title.casefold(), reverse=reverse)
        elif field == "status":
            matches.sort(
                key=lambda issue: issue.status.name.casefold(), reverse=reverse
            )
        else:
            raise ValueError("Linear can sort by created, updated, title or status")
        return matches[offset : offset + limit], len(matches)

    async def get_project_metadata(self, project_key: str) -> ProjectMetadata:
        """Return metadata for a team-qualified project."""
        for row in await self.get_projects(project_key.split(":")[0]):
            if row["id"] == project_key:
                return ProjectMetadata(
                    key=project_key,
                    name=row["name"],
                    url=row.get("url", "https://linear.app"),
                )
        raise ValueError("Unknown Linear project")

    async def get_comments(self, issue_id: str) -> list[IssueComment]:
        """List issue comments without requesting author emails."""
        if self.connection_details.get("linear_project"):
            await self.get_issue(issue_id)
        rows = await self._pages(
            "comments",
            "id body createdAt user { id name }",
            parent="issue",
            entity=issue_id,
        )
        return [
            IssueComment.model_validate(
                dict(row, created_at=row["createdAt"], author=row["user"])
            )
            for row in rows
            if row["user"]
        ]

    async def create_issue(self, project_key: str, issue_data: IssueCreate) -> Issue:
        """Reject writes even when a key has additional privileges."""
        raise PermissionError("Linear is read-only")

    async def update_issue(self, issue_id: str, issue_data: IssueUpdate) -> Issue:
        """Reject writes even when a key has additional privileges."""
        raise PermissionError("Linear is read-only")

    async def add_comment(self, issue_id: str, comment: str) -> IssueComment:
        """Reject writes even when a key has additional privileges."""
        raise PermissionError("Linear is read-only")

    async def add_relation(
        self, issue_id: str, related_issue_id: str, relation_type: str
    ) -> bool:
        """Reject writes even when a key has additional privileges."""
        raise PermissionError("Linear is read-only")

    async def register_webhook(self, **kwargs: Any) -> bool:
        """Hooks are configured manually with a separate signing secret."""
        return False

    async def unregister_webhook(self, **kwargs: Any) -> bool:
        """Linear hooks are managed in the workspace by an administrator."""
        return False

    async def is_webhook_registered(self, webhook: models.Webhook) -> bool:
        """Linear hooks are managed in the workspace by an administrator."""
        return False

    async def get_webhooks(self) -> list[dict[str, Any]]:
        """Linear hooks are managed in the workspace by an administrator."""
        return []

    async def delete_webhook(self, webhook: dict[str, Any]) -> bool:
        """Linear hooks are managed in the workspace by an administrator."""
        return False

    async def unregister_all_webhooks(
        self, db: Session, webhook_url_pattern: str | None = None
    ) -> dict[str, int]:
        """Linear hooks are managed in the workspace by an administrator."""
        return {"deleted": 0}

    async def is_webhook_registered_for_project(
        self, project: models.Project, webhook_url: str
    ) -> bool:
        """Linear hooks are managed in the workspace by an administrator."""
        return False

    async def is_webhook_registered_for_organization(
        self, organization: models.Organization, webhook_url: str
    ) -> bool:
        """Linear hooks are managed in the workspace by an administrator."""
        return False
