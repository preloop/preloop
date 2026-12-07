"""Authenticated, model-free admission of native CI webhook deliveries."""

from __future__ import annotations

import hashlib
import hmac
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode

from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import crud_project
from preloop.models.schemas.flow import CIWebhookConfig
from preloop.services.flow_feedback_provider import feedback_tracker_client


class CIWebhookAuthenticationError(ValueError):
    """The forge signature or project binding did not match."""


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
        or (
            config.github_workflow_paths
            and run.get("path") not in config.github_workflow_paths
        )
    ):
        return None
    workflow = _positive_id(run.get("workflow_id"))
    head_repo = _positive_id(_object(run.get("head_repository")).get("id"))
    branch = run.get("head_branch")
    number = _positive_id(run.get("run_number"))
    commit = run.get("head_sha")
    if not (workflow and head_repo and branch and number and commit):
        return None

    query = urlencode({"branch": branch, "status": "success", "per_page": 100})
    successes = await client._request(
        "GET", f"{repo}/workflows/{workflow}/runs?{query}"
    )
    if any(
        item.get("head_branch") == branch
        and _object(item.get("head_repository")).get("id") == head_repo
        and (_positive_id(item.get("run_number")) or 0) > number
        for item in successes["workflow_runs"]
    ):
        return None
    jobs_path = f"{repo}/runs/{delivery.run_id}/attempts/{delivery.attempt}/jobs"
    jobs = await client._request("GET", f"{jobs_path}?per_page=100")
    failures = [
        {"id": job["id"], "name": job.get("name"), "url": job.get("html_url")}
        for job in jobs["jobs"]
        if job.get("run_id") == delivery.run_id
        and job.get("run_attempt") == delivery.attempt
        and job.get("conclusion") == "failure"
        and _positive_id(job.get("id"))
    ]
    if delivery.job_id and not any(job["id"] == delivery.job_id for job in failures):
        return None
    return {
        "commit": commit,
        "branch": branch,
        "run_url": run.get("html_url"),
        "jobs": failures,
    }


async def _gitlab_failure(client: Any, delivery: Delivery) -> dict[str, Any] | None:
    """Verify that the pipeline is still failed and has no newer green run."""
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
    query = urlencode(
        {
            "ref": branch,
            "status": "success",
            "order_by": "id",
            "sort": "desc",
            "per_page": 1,
        }
    )
    newer = (await client.conditional_get(f"{repo}/pipelines?{query}", None)).body
    if any((_positive_id(item.get("id")) or 0) > delivery.run_id for item in newer):
        return None
    jobs = (
        await client.conditional_get(
            f"{url}/jobs?scope[]=failed&include_retried=false&per_page=100", None
        )
    ).body
    return {
        "commit": commit,
        "branch": branch,
        "run_url": run.get("web_url"),
        "jobs": [
            {"id": job["id"], "name": job.get("name"), "url": job.get("web_url")}
            for job in jobs
            if job.get("status") == "failed"
            and not job.get("allow_failure")
            and _positive_id(job.get("id"))
        ],
    }


async def admit_delivery(
    db: Session, flow: models.Flow, delivery: Delivery, config: CIWebhookConfig
) -> dict[str, Any] | None:
    """Bind the delivery to one configured project and verify current CI state."""
    if delivery.provider == "github" and delivery.attempt < config.github_min_attempt:
        return None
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
        failure = await _gitlab_failure(client, delivery)
    if failure is None:
        return None
    return {
        **failure,
        "provider": delivery.provider,
        "project_id": str(project_id),
        "repository_slug": slug,
        "run_id": delivery.run_id,
        "attempt": delivery.attempt,
        "status": "failure",
    }
