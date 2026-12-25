"""Audit edits of the rules that decide which models a subject may use."""

from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from preloop.models import models
from preloop.utils.audit import log_config_change

MODEL_POLICY_FIELDS = (
    "allowed_models",
    "denied_models",
    "follow_new_releases",
)


def audit_model_policy_change(
    db: Session,
    *,
    user: models.User,
    subject_type: str,
    subject_id: str,
    before: dict[str, Any],
    after: dict[str, Any],
) -> None:
    """Record an edit of a model list, block or newer-release switch.

    Args:
        db: Active database session.
        user: The person who saved the change.
        subject_type: Governance bucket, or ``account_defaults``.
        subject_id: Subject within the bucket.
        before: Stored config before the save.
        after: Stored config after the save.
    """
    changed = [
        field
        for field in MODEL_POLICY_FIELDS
        if (before.get(field) or None) != (after.get(field) or None)
        or (before.get(field) is False) != (after.get(field) is False)
    ]
    if not changed:
        return
    subject = {"subject_type": subject_type, "subject_id": subject_id}
    log_config_change(
        db,
        user=user,
        config_type="model_policy",
        action="agent_model_policy_changed",
        old_value={**subject, **{field: before.get(field) for field in changed}},
        new_value={**subject, **{field: after.get(field) for field in changed}},
    )
