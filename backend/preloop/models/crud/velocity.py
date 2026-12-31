"""Account-scoped velocity inputs, independent of flow executions."""

from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import or_
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud.tracker import visible_projects

MAX_ISSUES = 10000


def projects(db: Session, account_id: UUID) -> list[models.Project]:
    """Resolve enabled projects through the same include/exclude gate as Trackers."""
    return visible_projects(db, account_id).order_by(models.Project.id).all()


def issues(
    db: Session, account_id: UUID, project_id: UUID, end: datetime
) -> list[dict[str, Any]]:
    """Read the open backlog and up to a year of closed issues for linking.

    A sentinel beyond the cap lets the caller reject incomplete volumes.
    """
    t, p, i = models.Tracker, models.Project, models.Issue
    rows = (
        visible_projects(db, account_id)
        .join(i, (i.project_id == p.id) & (i.tracker_id == t.id))
        .filter(
            p.id == project_id,
            t.tracker_type == "linear",
            i.status != "removed",
            or_(
                i.closed_at.is_(None),
                i.closed_at >= end.replace(tzinfo=None) - timedelta(days=365),
            ),
        )
        .with_entities(i.external_id, i.key, i.external_url, i.meta_data, i.updated_at)
        .limit(MAX_ISSUES + 1)
    )
    return [
        dict(
            (meta or {}).get("linear") or {},
            id=external,
            key=key,
            url=url,
            updated=updated,
        )
        for external, key, url, meta, updated in rows
    ]


def people_enabled(db: Session, account_id: UUID) -> bool:
    """Check current consent again after potentially long forge reads."""
    account = models.Account
    return (
        db.query(account.velocity_by_person).filter(account.id == account_id).scalar()
        is True
    )
