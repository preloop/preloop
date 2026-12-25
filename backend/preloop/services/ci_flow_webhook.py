"""Authenticated, model-free admission of native CI webhook deliveries."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
from collections import Counter, OrderedDict
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import datetime, timedelta
from threading import Lock
from typing import Any, Literal
from urllib.parse import urlencode

from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import crud_project
from preloop.models.schemas.flow import CIWebhookConfig
from preloop.services.flow_feedback_provider import feedback_tracker_client
from preloop.sync.exceptions import TrackerResponseError

_GITLAB_SCHEDULE_CACHE_SIZE = 1024
_gitlab_schedule_cache: OrderedDict[tuple[str, str, str, int], int] = OrderedDict()
_gitlab_schedule_cache_lock = Lock()


class CIWebhookAuthenticationError(ValueError):
    """The forge signature or project binding did not match."""


CIWebhookFilterReason = Literal[
    "github_branch",
    "github_event",
    "github_head_repository",
    "github_min_attempt",
    "github_workflow_path",
    "gitlab_ref",
    "gitlab_schedule",
    "gitlab_schedule_excluded",
    "gitlab_schedule_unverified",
    "gitlab_source",
]


class CIWebhookFilterError(ValueError):
    """Verified forge metadata did not match a native CI filter."""

    def __init__(self, reason: CIWebhookFilterReason) -> None:
        """Store the public filter code separately from the exception text."""
        self.reason = reason
        super().__init__(reason)


@dataclass(frozen=True)
class Delivery:
    """Identity and retry state advertised by a completed CI delivery."""

    provider: str
    project_id: int
    run_id: int
    attempt: int
    job_id: int | None = None


def _object(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _positive_id(value: Any) -> int | None:
    return value if type(value) is int and value > 0 else None


def parse_delivery(
    payload: dict[str, Any], headers: Any, body: bytes, secret: str
) -> Delivery | None:
    """Verify forge ingress and extract only supported, failed deliveries."""
    github_event = headers.get("x-github-event")
    if github_event in {"workflow_run", "workflow_job", "ping"}:
        expected = (
            "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
        )
        if not hmac.compare_digest(
            expected.encode(), headers.get("x-hub-signature-256", "").encode()
        ):
            raise CIWebhookAuthenticationError("Invalid GitHub webhook signature")
        run = _object(payload.get(github_event))
        if (
            payload.get("action") != "completed"
            or run.get("status") != "completed"
            or run.get("conclusion") != "failure"
        ):
            return None
        project_id = _positive_id(_object(payload.get("repository")).get("id"))
        run_id = _positive_id(
            run.get("run_id" if github_event == "workflow_job" else "id")
        )
        attempt = _positive_id(run.get("run_attempt"))
        job_id = _positive_id(run.get("id")) if github_event == "workflow_job" else None
        if (
            project_id
            and run_id
            and attempt
            and (job_id or github_event == "workflow_run")
        ):
            return Delivery("github", project_id, run_id, attempt, job_id)
        return None

    if headers.get("x-gitlab-event") == "Pipeline Hook":
        if not hmac.compare_digest(
            secret.encode(), headers.get("x-gitlab-token", "").encode()
        ):
            raise CIWebhookAuthenticationError("Invalid GitLab webhook token")
        run = _object(payload.get("object_attributes"))
        if payload.get("object_kind") != "pipeline" or run.get("status") != "failed":
            return None
        project_id = _positive_id(_object(payload.get("project")).get("id"))
        run_id = _positive_id(run.get("id"))
        if project_id and run_id:
            return Delivery("gitlab", project_id, run_id, 1)
    return None


async def _github_failure(
    client: Any, delivery: Delivery, config: CIWebhookConfig
) -> dict[str, Any] | None:
    """Read the current run and suppress stale attempts or newer green runs."""
    repo = f"/repositories/{delivery.project_id}/actions"
    run = await client._request("GET", f"{repo}/runs/{delivery.run_id}")
    if (
        run.get("id") != delivery.run_id
        or _object(run.get("repository")).get("id") != delivery.project_id
        or run.get("run_attempt") != delivery.attempt
        or run.get("status") != "completed"
        or run.get("conclusion") != "failure"
    ):
        return None
    workflow = _positive_id(run.get("workflow_id"))
    head_repository = _object(run.get("head_repository"))
    head_repo = _positive_id(head_repository.get("id"))
    head_repo_name = head_repository.get("full_name")
    branch = run.get("head_branch")
    event = run.get("event")
    path = run.get("path")
    number = _positive_id(run.get("run_number"))
    commit = run.get("head_sha")
    _require_allowed(path, config.github_workflow_paths, "github_workflow_path")
    _require_allowed(branch, config.github_branches, "github_branch")
    _require_allowed(
        head_repo_name.casefold() if isinstance(head_repo_name, str) else None,
        [name.casefold() for name in config.github_head_repositories],
        "github_head_repository",
    )
    _require_allowed(event, config.github_events, "github_event")
    if not (workflow and head_repo and branch and number and commit):
        return None

    failures, paged = await _github_jobs(
        client, repo, delivery.run_id, delivery.attempt, "failure"
    )
    if delivery.job_id and not any(job["id"] == delivery.job_id for job in failures):
        return None
    if event and failures:
        async for item in _github_items(
            client,
            f"{repo}/workflows/{workflow}/runs",
            "workflow_runs",
            branch=branch,
            event=event,
            status="success",
        ):
            if (_positive_id(item.get("run_number")) or 0) <= number:
                break
            candidate_id = _positive_id(item.get("id"))
            attempt = _positive_id(item.get("run_attempt"))
            if (
                candidate_id
                and attempt
                and item.get("workflow_id") == workflow
                and item.get("head_branch") == branch
                and _object(item.get("head_repository")).get("id") == head_repo
                and item.get("event") == event
                and item.get("conclusion") == "success"
            ):
                passed, _ = await _github_jobs(
                    client, repo, candidate_id, attempt, "success"
                )
                if _covers_failures(failures, passed):
                    return None
    if paged:
        # A rerun may have started while reading the completed attempt.
        latest = await client._request("GET", f"{repo}/runs/{delivery.run_id}")
        if (
            any(
                latest.get(k) != run[k]
                for k in ("id", "run_attempt", "head_sha", "status", "conclusion")
            )
            or _object(latest.get("repository")).get("id") != delivery.project_id
        ):
            return None
    return {
        "commit": commit,
        "branch": branch,
        "workflow_path": path,
        "head_repository": head_repo_name,
        "event": event,
        "run_url": run.get("html_url"),
        "jobs": [
            {"id": job["id"], "name": job.get("name"), "url": job.get("html_url")}
            for job in failures
        ],
    }


def _require_allowed(
    value: Any, allowed: list[str], reason: CIWebhookFilterReason
) -> None:
    if allowed and value not in allowed:
        raise CIWebhookFilterError(reason)


def _covers_failures(
    failed: list[dict[str, Any]], passed: list[dict[str, Any]]
) -> bool:
    """Require evidence that every failed job actually ran and passed."""
    if not failed or any(not job.get("name") for job in failed):
        return False

    def identities(jobs: list[dict[str, Any]]) -> Counter[tuple[Any, Any]]:
        return Counter((job.get("stage"), job.get("name")) for job in jobs)

    return identities(failed) <= identities(passed)


async def _github_items(
    client: Any, path: str, key: str, **filters: Any
) -> AsyncIterator[dict[str, Any]]:
    page = 1
    while True:
        params = urlencode({**filters, "per_page": 100, "page": page})
        items = (await client._request("GET", f"{path}?{params}"))[key]
        for item in items:
            yield item
        if len(items) < 100:
            return
        page += 1


_JOB_PAGE_SIZE = 20
_JOB_BATCH = 8


async def _github_jobs(
    client: Any, repo: str, run_id: int, attempt: int, conclusion: str
) -> tuple[list[dict[str, Any]], bool]:
    """Read one completed attempt in small pages and flag multi-page reads."""
    path = f"{repo}/runs/{run_id}/attempts/{attempt}/jobs"

    async def fetch(page: int) -> dict[str, Any]:
        params = urlencode({"per_page": _JOB_PAGE_SIZE, "page": page})
        return await client._request("GET", f"{path}?{params}")

    # Full job records include every step. Large pages can exceed the
    # tracker timeout. Use the first page's count to avoid empty probes.
    first = await fetch(1)
    jobs = list(first["jobs"])
    total = first.get("total_count")
    if type(total) is not int or total < 0:
        raise RuntimeError("Missing GitHub attempt job count")
    pages = (total + _JOB_PAGE_SIZE - 1) // _JOB_PAGE_SIZE
    for start in range(2, pages + 1, _JOB_BATCH):
        async with asyncio.TaskGroup() as group:
            requests = [
                group.create_task(fetch(page))
                for page in range(start, min(start + _JOB_BATCH, pages + 1))
            ]
        for task in requests:
            result = task.result()
            if result["total_count"] != total:
                raise RuntimeError("GitHub attempt changed during pagination")
            jobs.extend(result["jobs"])

    if len(jobs) != total or len({job.get("id") for job in jobs}) != total:
        raise RuntimeError("Incomplete GitHub attempt job list")
    return [
        job
        for job in jobs
        if job.get("run_id") == run_id
        and job.get("run_attempt") == attempt
        and job.get("conclusion") == conclusion
        and _positive_id(job.get("id"))
    ], pages > 1


async def _gitlab_items(
    client: Any, path: str, **filters: Any
) -> AsyncIterator[dict[str, Any]]:
    page = 1
    while True:
        params = urlencode({**filters, "per_page": 100, "page": page})
        result = await client.conditional_get(f"{path}?{params}", None)
        for item in result.body:
            yield item
        if len(result.body) < 100:
            return
        page += 1


async def _gitlab_schedule(
    client: Any, project_path: str, pipeline: dict[str, Any]
) -> dict[str, Any] | None:
    """Find a pipeline in the schedule's history, even after newer runs start."""
    pipeline_id = pipeline["id"]
    server, tracker_id = (
        getattr(client, "url", None),
        getattr(client, "tracker_id", None),
    )
    cache_key = (
        (server, tracker_id, project_path, pipeline_id)
        if isinstance(server, str) and isinstance(tracker_id, str)
        else None
    )
    cached_schedule = None
    if cache_key is not None:
        with _gitlab_schedule_cache_lock:
            cached_schedule = _gitlab_schedule_cache.get(cache_key)
            if cached_schedule is not None:
                _gitlab_schedule_cache.move_to_end(cache_key)
    created = pipeline.get("created_at")
    # Pipeline records have no schedule id. Narrow each schedule history to
    # the creation time while retaining an exact id membership check.
    window: dict[str, str] = {}
    if isinstance(created, str):
        timestamp = datetime.fromisoformat(created)
        delta = timedelta(seconds=1)
        window = {
            "created_after": (timestamp - delta).isoformat(),
            "created_before": (timestamp + delta).isoformat(),
        }
    schedules_path = f"{project_path}/pipeline_schedules"
    try:
        async for schedule in _gitlab_items(client, schedules_path):
            schedule_id = _positive_id(schedule.get("id"))
            if schedule_id is None:
                continue
            if cached_schedule is not None:
                # Cache only the verified membership. Read the current
                # description and permissions from GitLab on every delivery.
                if schedule_id == cached_schedule:
                    return schedule
                continue
            async for item in _gitlab_items(
                client,
                f"{schedules_path}/{schedule_id}/pipelines",
                sort="desc",
                **window,
            ):
                if item.get("id") == pipeline_id:
                    if cache_key is not None:
                        with _gitlab_schedule_cache_lock:
                            _gitlab_schedule_cache[cache_key] = schedule_id
                            _gitlab_schedule_cache.move_to_end(cache_key)
                            if (
                                len(_gitlab_schedule_cache)
                                > _GITLAB_SCHEDULE_CACHE_SIZE
                            ):
                                _gitlab_schedule_cache.popitem(last=False)
                    return schedule
                if (_positive_id(item.get("id")) or 0) < pipeline_id:
                    break
    except TrackerResponseError as exc:
        if exc.status_code not in {403, 404}:
            raise
    return None


async def _gitlab_jobs(client: Any, path: str, status: str) -> list[dict[str, Any]]:
    return [
        job
        async for job in _gitlab_items(
            client, f"{path}/jobs", **{"scope[]": status, "include_retried": "false"}
        )
        if job.get("status") == status
        and (status != "failed" or not job.get("allow_failure"))
        and _positive_id(job.get("id"))
    ]


async def _gitlab_failure(
    client: Any, delivery: Delivery, config: CIWebhookConfig
) -> dict[str, Any] | None:
    """Compare passes within the same source and, when scheduled, schedule."""
    repo = f"/projects/{delivery.project_id}"
    url = f"{repo}/pipelines/{delivery.run_id}"
    run = (await client.conditional_get(url, None)).body
    branch = run.get("ref")
    commit = run.get("sha")
    if (
        run.get("id") != delivery.run_id
        or run.get("project_id") != delivery.project_id
        or run.get("status") != "failed"
        or not branch
        or not commit
    ):
        return None

    ref = f"refs/tags/{branch}" if run.get("tag") else branch
    source = run.get("source")
    _require_allowed(ref, config.gitlab_refs, "gitlab_ref")
    _require_allowed(source, config.gitlab_sources, "gitlab_source")
    schedule_id = None
    schedule_name = None
    has_schedule_filter = (
        config.gitlab_schedule_names or config.gitlab_excluded_schedule_names
    )
    if not source and has_schedule_filter:
        raise CIWebhookFilterError("gitlab_source")
    if source == "schedule":
        schedule = await _gitlab_schedule(client, repo, run)
        if schedule is not None:
            schedule_id, schedule_name = schedule["id"], schedule.get("description")
        if has_schedule_filter and not isinstance(schedule_name, str):
            raise CIWebhookFilterError("gitlab_schedule_unverified")
        if schedule_name in config.gitlab_excluded_schedule_names:
            raise CIWebhookFilterError("gitlab_schedule_excluded")
        _require_allowed(schedule_name, config.gitlab_schedule_names, "gitlab_schedule")

    failed = await _gitlab_jobs(client, url, "failed")
    if failed and source and (source != "schedule" or schedule_id is not None):
        search_path = (
            f"{repo}/pipeline_schedules/{schedule_id}/pipelines"
            if schedule_id is not None
            else f"{repo}/pipelines"
        )
        filters = (
            {}
            if schedule_id is not None
            else {
                "ref": branch,
                "source": source,
                "order_by": "id",
            }
        )
        async for item in _gitlab_items(
            client, search_path, status="success", sort="desc", **filters
        ):
            candidate_id = _positive_id(item.get("id"))
            if candidate_id is None or candidate_id <= delivery.run_id:
                break
            if (
                item.get("ref") == branch
                and item.get("source") == source
                and item.get("status") == "success"
            ):
                passed = await _gitlab_jobs(
                    client, f"{repo}/pipelines/{candidate_id}", "success"
                )
                if _covers_failures(failed, passed):
                    # The history response omits the tag flag. Read the
                    # candidate before comparing a branch and same-named tag.
                    candidate = (
                        await client.conditional_get(
                            f"{repo}/pipelines/{candidate_id}", None
                        )
                    ).body
                    if (
                        candidate.get("id") == candidate_id
                        and candidate.get("status") == "success"
                        and bool(candidate.get("tag")) == bool(run.get("tag"))
                    ):
                        return None
    return {
        "commit": commit,
        "branch": branch,
        "ref": ref,
        "source": source,
        "schedule_id": schedule_id,
        "schedule_name": schedule_name,
        "run_url": run.get("web_url"),
        "jobs": [
            {"id": job["id"], "name": job.get("name"), "url": job.get("web_url")}
            for job in failed
        ],
    }


async def admit_delivery(
    db: Session, flow: models.Flow, delivery: Delivery, config: CIWebhookConfig
) -> dict[str, Any] | None:
    """Bind the delivery to one configured project and verify current CI state."""
    if delivery.provider == "github" and delivery.attempt < config.github_min_attempt:
        raise CIWebhookFilterError("github_min_attempt")
    matches = []
    for project_id in flow.trigger_project_ids or ():
        project = crud_project.get(db, id=project_id)
        if (
            not project
            or not project.is_active
            or project.identifier != str(delivery.project_id)
        ):
            continue
        tracker = project.organization.tracker
        if (
            tracker.account_id == flow.account_id
            and tracker.tracker_type == delivery.provider
        ):
            matches.append((project.id, project.slug, tracker))
    if len(matches) != 1:
        raise CIWebhookAuthenticationError(
            "CI project is not uniquely bound to this flow"
        )
    project_id, slug, tracker = matches[0]
    client = await feedback_tracker_client(db, tracker)
    if client is None:
        raise RuntimeError("CI tracker credentials unavailable")
    if delivery.provider == "github":
        failure = await _github_failure(client, delivery, config)
    else:
        failure = await _gitlab_failure(client, delivery, config)
    if failure is None:
        return None
    return {
        **failure,
        "provider": delivery.provider,
        "forge_project_id": delivery.project_id,
        "project_id": str(project_id),
        "repository_slug": slug,
        "run_id": delivery.run_id,
        "attempt": delivery.attempt,
        "status": "failure",
    }


def ci_trigger_event(account_id: Any, failure: dict[str, Any]) -> dict[str, Any]:
    """Build the same trigger event for a delivery and a deferred start."""
    return {
        "account_id": str(account_id),
        "source": "webhook",
        "type": "ci_failure",
        "_native_ci": True,
        "project_id": failure["project_id"],
        "payload": failure,
    }
