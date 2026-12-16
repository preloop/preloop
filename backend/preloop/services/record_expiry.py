"""Read-only projections of the retention rules used by the purge and cleanup."""

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from fastapi import Depends, HTTPException
from sqlalchemy.orm import Session

from preloop.api.auth import get_current_active_user
from preloop.api.endpoints.console_navigation import operator_id
from preloop.config import settings
from preloop.models import models
from preloop.models.crud import console_preference
from preloop.models.db.session import get_db_session
from preloop.services import retention_policy as policy
from preloop.services.analytics_history import storage_history_days


def require_console(
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
    operator: UUID | None = Depends(operator_id),
) -> UUID | None:
    """Bind new reads and exports to the signed-in operator's console choice."""
    frame = console_preference.get(db, current_user, operator).frame
    if not frame or frame.new_console is not True:
        raise HTTPException(403, "Switch to the new console to use this action.")
    return operator


def utc(value: datetime) -> datetime:
    """Legacy audit timestamps without offsets are UTC."""
    return value.astimezone(UTC) if value.tzinfo else value.replace(tzinfo=UTC)


def effective(
    db: Session, account: models.Account, values: dict[str, int | None] | None = None
) -> dict[str, policy.RetentionSetting]:
    """Apply deployment and subscription floors without modifying the account."""
    metadata = account.meta_data
    if values is not None:
        metadata = policy.set_retention(metadata, values=values)
    resolved = policy.resolve_all(metadata)
    history = storage_history_days(db, account=account)
    for name in (policy.CLASS_RUNTIME_SESSIONS, policy.CLASS_USAGE):
        if history is None or history > resolved[name].days:
            resolved[name] = policy.RetentionSetting(
                record_class=name,
                days=history if history is not None else -1,
                source="subscription_history",
                floored=True,
            )
    return resolved


def projection(
    rule: policy.RetentionSetting,
    stamp: datetime,
    *,
    held: bool = False,
    pending: bool = False,
) -> dict[str, Any]:
    """Show eligibility separately from scheduling. Holds never restore bytes."""
    eligible = None
    if not held and not pending and rule.days >= 0:
        eligible = (utc(stamp) + timedelta(days=rule.days)).isoformat()
    return {
        "record_class": rule.record_class,
        "days": rule.days,
        "source": rule.source,
        "held": held,
        "eligible_at": eligible,
        "pending": pending,
        "purge_enabled": settings.retention_purge_enabled,
        "dry_run": settings.retention_purge_dry_run,
        "window_utc": settings.retention_purge_window_utc,
    }
