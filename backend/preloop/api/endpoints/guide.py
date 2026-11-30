"""The signed-in user's Overview guide state (``/api/v1/guide/me``).

Each user reads and writes only their own row, so neither route needs an
RBAC permission. ``GET`` never creates a row; the first ``PATCH`` does.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Optional

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from preloop.api.auth import get_current_active_user
from preloop.api.auth.permissions import has_permission
from preloop.models.crud import user_guide_preference as crud_guide
from preloop.models.db.session import get_db_session
from preloop.models.models.user import User
from preloop.models.models.user_guide_preference import UserGuidePreference
from preloop.schemas.guide import GuidePreferenceResponse, GuidePreferenceUpdate

router = APIRouter()


def _response(
    db: Session, user: User, row: Optional[UserGuidePreference]
) -> GuidePreferenceResponse:
    """Build the response, with defaults when the user has no row."""
    report_enabled: Optional[bool] = None
    if has_permission(user, "view_flows", db):
        report_enabled = crud_guide.delivery_report_enabled(
            db, account_id=user.account_id
        )
    if row is None:
        return GuidePreferenceResponse(
            intent=None,
            welcome_dismissed=False,
            next_steps_hidden=False,
            skipped_steps={},
            legacy_migrated=False,
            delivery_report_enabled=report_enabled,
        )
    return GuidePreferenceResponse(
        intent=row.intent,  # type: ignore[arg-type]
        welcome_dismissed=row.welcome_dismissed_at is not None,
        next_steps_hidden=row.next_steps_hidden,
        skipped_steps=dict(row.skipped_steps or {}),
        legacy_migrated=row.legacy_migrated_at is not None,
        delivery_report_enabled=report_enabled,
    )


def _changes(payload: GuidePreferenceUpdate) -> dict[str, Any]:
    """Map the keys the caller sent onto column values."""
    sent = payload.model_dump(exclude_unset=True)
    now = datetime.now(UTC)
    changes: dict[str, Any] = {}
    if "intent" in sent:
        changes["intent"] = sent["intent"]
    if "next_steps_hidden" in sent and sent["next_steps_hidden"] is not None:
        changes["next_steps_hidden"] = sent["next_steps_hidden"]
    if "skipped_steps" in sent and sent["skipped_steps"] is not None:
        changes["skipped_steps"] = sent["skipped_steps"]
    if "welcome_dismissed" in sent and sent["welcome_dismissed"] is not None:
        changes["welcome_dismissed_at"] = now if sent["welcome_dismissed"] else None
    if "legacy_migrated" in sent and sent["legacy_migrated"] is not None:
        changes["legacy_migrated_at"] = now if sent["legacy_migrated"] else None
    return changes


@router.get(
    "/me",
    response_model=GuidePreferenceResponse,
    summary="Read your own Overview guide state",
)
def read_guide_preference(
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> GuidePreferenceResponse:
    """Return the caller's guide state; defaults when nothing is stored."""
    return _response(db, current_user, crud_guide.get(db, user_id=current_user.id))


@router.patch(
    "/me",
    response_model=GuidePreferenceResponse,
    summary="Update your own Overview guide state",
)
def update_guide_preference(
    payload: GuidePreferenceUpdate,
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> GuidePreferenceResponse:
    """Apply only the keys sent; ``skipped_steps`` replaces the whole map."""
    changes = _changes(payload)
    if not changes:
        return _response(db, current_user, crud_guide.get(db, user_id=current_user.id))
    row = crud_guide.upsert(db, user_id=current_user.id, changes=changes)
    return _response(db, current_user, row)
