"""Tenant ownership checks for configurable budget subjects."""

from typing import Any
from sqlalchemy import select, or_
from sqlalchemy.orm import Session
from preloop.models import models
from preloop.models.models.access_values import (
    BUDGET_SUBJECT_TEAM,
    ESTIMATE_BUDGET_SUBJECTS,
    RESERVED_BUDGET_SUBJECTS,
)


def validate_budget_subject(
    db: Session, *, account_id: Any, subject_type: str, subject_id: Any
) -> Any:
    if subject_type in RESERVED_BUDGET_SUBJECTS:
        # Owned by a plugin (team budgets, account hierarchy), which validates
        # and enforces the subject behind its own endpoints.
        raise ValueError(
            f"Budget subject '{subject_type}' is available with the plugin "
            "that provides it, not on this endpoint"
        )
    if subject_type == "account":
        if subject_id is not None:
            raise ValueError("Account policies must not specify a subject id")
        return None
    subjects = {
        "api_key": models.ApiKey,
        "managed_agent": models.ManagedAgent,
        "ai_model": models.AIModel,
        "user": models.User,
        "gateway_subject": models.GatewaySubject,
    }
    model = subjects.get(subject_type)
    if model is None or subject_id is None:
        raise ValueError("A supported budget subject and its id are required")
    account_filter = model.account_id == account_id
    if subject_type == "ai_model":
        account_filter = or_(account_filter, model.account_id.is_(None))
    subject = db.execute(
        select(model).where(model.id == subject_id, account_filter)
    ).scalar_one_or_none()
    if subject is None and subject_type in {"ai_model", "managed_agent"}:
        from preloop.models.crud.resource_share import crud_resource_share

        subject = crud_resource_share.visible_resource(
            db,
            account_id=account_id,
            resource_type=subject_type,
            resource_id=subject_id,
        )
    if subject is None:
        raise ValueError("Budget subject was not found in this account")
    return subject


def estimate_budget_subject(
    db: Session, *, account_id: Any, subject_type: str, subject_id: Any
) -> str:
    """Check the subject of an estimate budget and return its stored type.

    Core sums a team's estimate over its members, so a team needs no plugin
    here. Metered team budgets still do.

    Raises:
        ValueError: The subject is not a user or team of this account.
    """
    if subject_type not in ESTIMATE_BUDGET_SUBJECTS:
        raise ValueError("A budget on estimated usage applies to a user or a team")
    if subject_type != BUDGET_SUBJECT_TEAM:
        validate_budget_subject(
            db, account_id=account_id, subject_type=subject_type, subject_id=subject_id
        )
    elif (
        db.scalar(
            select(models.Team.id).where(
                models.Team.id == subject_id, models.Team.account_id == account_id
            )
        )
        is None
    ):
        raise ValueError("Budget subject was not found in this account")
    return ESTIMATE_BUDGET_SUBJECTS[subject_type]


def validate_budget_recipients(
    db: Session, *, account_id: Any, data: dict[str, Any]
) -> None:
    for field, model in (
        ("notification_user_ids", models.User),
        ("notification_team_ids", models.Team),
    ):
        ids = set(data.get(field) or [])
        if ids:
            found = {
                str(row[0])
                for row in db.execute(
                    select(model.id).where(
                        model.id.in_(ids), model.account_id == account_id
                    )
                ).all()
            }
            if found != set(map(str, ids)):
                raise ValueError("Notification recipients must belong to this account")
