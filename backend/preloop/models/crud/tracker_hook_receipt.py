"""Atomic updates of independent registration and delivery evidence."""

from collections.abc import Iterator
from datetime import UTC, datetime
from hashlib import sha256
from typing import NamedTuple
from uuid import UUID

from sqlalchemy import and_, func, or_, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Query, Session, contains_eager

from preloop.models import models

from .tracker import visible_projects


class MissingHookTarget(NamedTuple):
    """Immutable provider address and revisions, independent of ORM expiration."""

    id: UUID
    identifier: str
    slug: str | None
    name: str
    updated: datetime
    organization_id: UUID
    organization: str
    receipt_id: UUID | None
    receipt_updated: datetime | None
    checked_at: datetime | None


def _missing(db: Session, account_id: UUID, tracker_id: UUID) -> Query:
    """Keep the original visibility and registration exclusions on every read."""
    p, h, t = models.Project, models.TrackerHookReceipt, models.Tracker
    return (
        visible_projects(db, account_id)
        .filter(t.id == tracker_id)
        .outerjoin(h, and_(h.project_id == p.id, h.tracker_id == t.id))
        .filter(
            h.delivered_at.is_(None),
            or_(h.subscription.is_(None), h.subscription == "pending"),
        )
    )


def missing_hook_projects(
    db: Session, account_id: UUID, tracker_id: UUID, *, after: UUID | None
) -> Iterator[MissingHookTarget]:
    """Stream ordered identities in bounded chunks from one statement snapshot.

    Args:
        db: Database session.
        account_id: Owner of the tracker.
        tracker_id: Installation to inspect.
        after: Last ID from the signed continuation, or None for a preview.

    Yields:
        Only the fields needed to compare eligible repositories and receipts.
    """
    p, h = models.Project, models.TrackerHookReceipt
    query = _missing(db, account_id, tracker_id).with_entities(
        p.id,
        p.identifier,
        p.slug,
        p.name,
        p.updated_at,
        p.organization_id,
        models.Organization.identifier,
        h.id,
        h.updated_at,
        h.checked_at,
    )
    if after is not None:
        query = query.filter(p.id > after)
    for row in query.order_by(p.id).yield_per(50):
        yield MissingHookTarget(*row)


def claim_missing_hook(
    db: Session,
    account_id: UUID,
    tracker_id: UUID,
    target: MissingHookTarget,
    tracker_revision: datetime,
) -> models.Project | None:
    """Consume the exact pending revision before making a provider request.

    Args:
        db: Database session.
        account_id: Owner of the tracker.
        tracker_id: Confirmed tracker.
        target: Frozen address and receipt from the verified batch.
        tracker_revision: Tracker revision that passed the grant check.

    Returns:
        The still eligible project, or None on concurrent receipt or scope drift.
        A lost provider reply leaves a new pending revision, never a successful
        check or a delivery. Replaying the same confirmation cannot claim it.
    """
    p, o, h = models.Project, models.Organization, models.TrackerHookReceipt
    query = _missing(db, account_id, tracker_id).filter(
        models.Tracker.last_updated == tracker_revision,
        p.id == target.id,
        p.updated_at == target.updated,
        p.identifier == target.identifier,
        p.slug == target.slug,
        p.name == target.name,
        o.id == target.organization_id,
        o.identifier == target.organization,
    )
    if (
        not query.with_entities(p.id)
        .filter(h.id == target.receipt_id, h.updated_at == target.receipt_updated)
        .first()
    ):
        return None

    now = datetime.now(UTC).replace(tzinfo=None)
    if target.receipt_id is None:
        claimed = db.scalar(
            insert(h)
            .values(tracker_id=tracker_id, project_id=target.id, updated_at=now)
            .on_conflict_do_nothing(index_elements=[h.tracker_id, h.project_id])
            .returning(h.id)
        )
    else:
        claimed = db.scalar(
            update(h)
            .where(
                h.id == target.receipt_id,
                h.tracker_id == tracker_id,
                h.project_id == target.id,
                h.updated_at == target.receipt_updated,
                h.checked_at == target.checked_at,
                h.delivered_at.is_(None),
                h.subscription == "pending",
            )
            .values(updated_at=now)
            .returning(h.id)
        )
    db.commit()
    if not claimed:
        return None
    # The commit can expire ORM objects. Resolve only the original address.
    project = (
        query.filter(h.id == claimed, h.updated_at == now)
        .options(contains_eager(p.organization).contains_eager(o.tracker))
        .populate_existing()
        .first()
    )
    if project is not None:
        # A provider helper may commit while preparing its client. Do not let
        # expiration reload a different slug or identifier into this attempt.
        db.expunge(project)
    return project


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
