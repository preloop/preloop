"""Atomic updates of independent registration and delivery evidence."""

from datetime import UTC, datetime
from hashlib import sha256
from uuid import UUID

from sqlalchemy import func
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from preloop.models import models

from .tracker import visible_projects


def record_subscription(
    db: Session, tracker_id: UUID, project_id: UUID, state: str
) -> None:
    """Update registration without overwriting a concurrent delivery."""
    receipt = models.TrackerHookReceipt
    values = {
        "subscription": state,
        "checked_at": datetime.now(UTC).replace(tzinfo=None),
    }
    db.execute(
        insert(receipt)
        .values(tracker_id=tracker_id, project_id=project_id, **values)
        .on_conflict_do_update(
            index_elements=[receipt.tracker_id, receipt.project_id],
            set_={**values, "updated_at": func.now()},
        )
    )
    db.commit()


def record_delivery(
    db: Session,
    tracker: models.Tracker,
    identifier: str,
    event: str,
    reference: str,
    organization_id: UUID | None = None,
) -> None:
    """Record a subscribed, authenticated event only for one visible target.

    The provider reference is opaque. Hash it so no request headers or payloads
    are stored. Redelivery of the current event cannot advance its timestamp.
    """
    if not identifier or not event or not reference:
        return
    project = models.Project
    query = visible_projects(db, tracker.account_id).filter(
        models.Tracker.id == tracker.id
    )
    if organization_id:
        query = query.filter(project.organization_id == organization_id)
    matches = (
        query.filter((project.identifier == identifier) | (project.slug == identifier))
        .limit(2)
        .all()
    )
    if len(matches) != 1:
        return
    receipt = models.TrackerHookReceipt
    digest = sha256(reference.encode()).hexdigest()
    values = dict(
        delivery_ref=digest,
        event=event[:100],
        delivered_at=datetime.now(UTC).replace(tzinfo=None),
    )
    db.execute(
        insert(receipt)
        .values(tracker_id=tracker.id, project_id=matches[0].id, **values)
        .on_conflict_do_update(
            index_elements=[receipt.tracker_id, receipt.project_id],
            set_={**values, "updated_at": func.now()},
            where=receipt.delivery_ref.is_distinct_from(digest),
        )
    )
    db.commit()


def record_task_delivery(db: Session, task: dict[str, object]) -> None:
    """Resolve the repository from an authenticated, accepted webhook task."""
    payload = task.get("payload")
    if (
        not isinstance(payload, dict)
        or not payload
        or not task.get("tracker_id")
        or not task.get("event_type")
        or not task.get("delivery_id")
    ):
        return
    from .tracker import CRUDTracker

    tracker = CRUDTracker(models.Tracker).get_by_id(db, id=str(task["tracker_id"]))
    if not tracker:
        return
    repository = payload.get("repository") or payload.get("project") or {}
    if tracker.tracker_type == "jira":
        repository = ((payload.get("issue") or {}).get("fields") or {}).get(
            "project"
        ) or {}
    if not isinstance(repository, dict):
        return
    identifier = repository.get("uuid") or repository.get("id") or repository.get("key")
    if tracker.tracker_type == "bitbucket" and identifier:
        identifier = str(identifier).strip("{}")
    if tracker.tracker_type in {"bitbucket_dc", "azure_devops"}:
        identifier = payload.get("repository_id") or identifier
    if tracker.tracker_type == "azure_devops" and payload.get("project_id"):
        project = (
            visible_projects(db, tracker.account_id)
            .filter(
                models.Tracker.id == tracker.id,
                models.Project.id == payload["project_id"],
            )
            .first()
        )
        identifier = project.identifier if project else None
    if identifier:
        record_delivery(
            db,
            tracker,
            str(identifier),
            str(task.get("event_type") or ""),
            str(task.get("delivery_id") or ""),
            task.get("organization_id"),
        )
