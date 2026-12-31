"""Linear issue identity spans projects, including the no-project backlog."""

from datetime import datetime
from hashlib import sha256
from typing import Any
from uuid import UUID

from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import flag_modified

from preloop.models import models
from preloop.models.crud import crud_issue


def store(
    db: Session, values: dict[str, Any], observed: datetime
) -> tuple[models.Issue, bool]:
    """Move an existing issue in place, keeping its local id and references.

    Args:
        db: Session committed before embedding or network work.
        values: Normalized issue fields from the authenticated Linear read.
        observed: UTC start of the project read, without timezone information.

    Returns:
        The canonical issue and whether its content changed.
    """
    tracker_id = values["tracker_id"]
    external_id = str(values["external_id"])
    # Like repository registration, serialize even the absent-row case.
    digest = sha256(f"linear-issue:{tracker_id}:{external_id}".encode()).digest()
    db.execute(
        select(
            func.pg_advisory_xact_lock(int.from_bytes(digest[:8], "big", signed=True))
        )
    )
    i, p, o = models.Issue, models.Project, models.Organization
    # Look up the provider id through the unique (project_id, external_id)
    # index for each project, including projects no longer selected.
    project_ids = (
        select(p.id)
        .join(o, p.organization_id == o.id)
        .where(o.tracker_id == tracker_id)
    )
    matches = db.scalars(
        select(i)
        .where(
            i.tracker_id == tracker_id,
            i.project_id.in_(project_ids),
            i.external_id == external_id,
        )
        .order_by(i.created_at, i.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).all()
    values["last_synced"] = observed
    if not matches:
        return crud_issue.upsert(db, obj_in=values)

    current = matches[0]
    if current.last_synced and current.last_synced > observed:
        # A concurrent scan started later and already reconciled this issue.
        db.commit()
        return current, False

    # Repair copies left by older project-scoped imports. Keep the oldest
    # identity, as in the issue external-id deduplication migration.
    if len(matches) > 1:
        db.execute(delete(i).where(i.id.in_([row.id for row in matches[1:]])))
    provider_time = values["last_updated_external"]
    previous = current.last_updated_external
    changed = (
        previous is None
        or provider_time > previous
        or (
            provider_time == previous
            and (
                current.project_id != values["project_id"]
                or current.status != values["status"]
                or any(
                    (current.meta_data or {}).get(k) != values["meta_data"].get(k)
                    for k in ("labels", "linear")
                )
            )
        )
    )
    if changed:
        # Even when the provider timestamp is identical, prevent onupdate
        # from replacing it with the local clock during a move.
        flag_modified(current, "updated_at")
        crud_issue.update(db, db_obj=current, obj_in=values)
    else:
        db.execute(
            update(i)
            .where(i.id == current.id)
            .values(last_synced=observed, updated_at=i.updated_at)
        )
        db.commit()
    return current, changed


def mark_missing(
    db: Session, tracker_id: UUID, project_id: UUID, observed: datetime
) -> None:
    """Retire only rows unseen by this or a newer complete project read.

    The caller commits with the scan checkpoint. Keep the original issue
    and its links without inventing a provider completion date.
    """
    i = models.Issue
    db.execute(
        update(i)
        .where(
            i.project_id == project_id,
            i.tracker_id == tracker_id,
            or_(i.last_synced.is_(None), i.last_synced < observed),
            i.status != "removed",
        )
        .values(status="removed", last_synced=observed, updated_at=i.updated_at)
        .execution_options(synchronize_session=False)
    )
