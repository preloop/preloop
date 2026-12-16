"""Reconcile subscriptions only for projects selected by the account."""

import os
from typing import Any
from urllib.parse import urljoin

from preloop.models import models
from preloop.models.crud import crud_organization, crud_webhook
from preloop.models.crud.tracker_hook_receipt import record_subscription
from preloop.sync.exceptions import (
    TrackerAuthenticationError,
    TrackerError,
    TrackerPermissionError,
)
from sqlalchemy.orm import Session

GITHUB_EVENTS = [
    "pull_request",
    "pull_request_review",
    "pull_request_review_comment",
    "push",
    "issues",
    "issue_comment",
    "check_run",
    "check_suite",
    "workflow_run",
]


async def github_repository_hook(
    db: Session, client: Any, project: models.Project, url: str, secret: str
) -> bool:
    """Reuse a matching hook, repairing missing events without an org grant."""
    path = f"repos/{project.slug}/hooks"
    hooks = await client._make_request(path)
    existing = next(
        (h for h in hooks if (h.get("config") or {}).get("url") == url), None
    )
    events = set(existing.get("events", [])) if existing else set()
    if (
        existing
        and existing.get("active")
        and ("*" in events or set(GITHUB_EVENTS) <= events)
    ):
        return True
    payload = {
        "active": True,
        "events": sorted(events.union(GITHUB_EVENTS)),
        "config": {
            "url": url,
            "secret": secret,
            "content_type": "json",
            "insecure_ssl": "0",
        },
    }
    if existing:
        result = await client._request("PATCH", f"{path}/{existing['id']}", payload)
    else:
        result = await client._request("POST", path, {"name": "web", **payload})
        if result.get("id"):
            crud_webhook.create(
                db,
                obj_in=dict(
                    project_id=project.id,
                    external_id=str(result["id"]),
                    url=url,
                    secret=secret,
                    events=GITHUB_EVENTS,
                ),
            )
    return bool(
        result.get("active") and set(GITHUB_EVENTS) <= set(result.get("events", []))
    )


async def reconcile_project(db: Session, client: Any, project: models.Project) -> str:
    """Check subscription rights separately from read, post and delivery."""
    org = project.organization
    tracker = org.tracker
    base = os.getenv("PRELOOP_URL")
    result = "manual"
    if tracker.auth_type in {"github_app", "oauth_app"}:
        result = "provider"
    elif base:
        url = urljoin(base, f"/api/v1/private/webhooks/{tracker.tracker_type}/{org.id}")
        secret = org.webhook_secret or crud_organization.ensure_webhook_secret(
            db, organization_id=org.id
        )
        try:
            if tracker.tracker_type == "github":
                ok = await github_repository_hook(db, client, project, url, secret)
            elif tracker.tracker_type == "gitlab":
                ok = await client.register_project_webhook(
                    db=db, project=project, webhook_url=url, secret=secret
                )
            elif tracker.tracker_type == "bitbucket":
                ok = await client.register_webhook(
                    db=db, project=project, webhook_url=url, secret=secret
                )
            elif tracker.tracker_type == "jira":
                if tracker.auth_type == "managed_oauth":
                    result = "provider"
                    ok = False
                else:
                    ok = client.is_webhook_registered_for_project(
                        project, url
                    ) or client.register_webhook(
                        db=db, project=project, webhook_url=url, secret=secret
                    )
            else:
                ok = False
            if ok:
                result = "registered"
        except (TrackerPermissionError, TrackerAuthenticationError):
            result = "denied"
        except TrackerError as exc:
            result = (
                "denied"
                if getattr(exc, "status_code", None) in (401, 403)
                else "pending"
            )
    record_subscription(db, tracker.id, project.id, result)
    return result
