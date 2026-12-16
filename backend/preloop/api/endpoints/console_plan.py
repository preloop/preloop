"""One scoped plan read shared by Home and the Rollout plan page.

``GET /api/v1/console/plan`` derives every step from live evidence on each
read and joins the stored owner and skip metadata of the team plan. Editors
hand off, skip and restore steps with ``PATCH /plan/steps/{key}``; each
write is conditional on the revision the editor saw.
"""

from typing import Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from preloop.api.auth import get_current_active_user
from preloop.api.auth.permissions import get_user_permissions
from preloop.api.endpoints.console_navigation import operator_id
from preloop.api.endpoints.console_outcomes import can_edit_outcomes, has_plan
from preloop.models import models
from preloop.models.crud import console_outcome as outcomes
from preloop.models.crud import console_plan as plan_steps
from preloop.models.crud import console_setup as setup
from preloop.models.db.session import get_db_session
from preloop.utils.permissions import members_have_full_access

router = APIRouter()
RAIL_ORDER = ("approve", "review", "govern", "automate")
PEOPLE_PAGE = 50


class StepChange(BaseModel):
    """One conditional change to a step's owner or skip state."""

    model_config = ConfigDict(extra="forbid")
    action: Literal["hand_off", "skip", "restore"]
    revision: int = Field(ge=1)
    owner_id: UUID | None = None
    invitation_id: UUID | None = None
    reason: str | None = Field(default=None, max_length=2000)


def _name(user: models.User | None) -> str | None:
    if user is None:
        return None
    return user.full_name or user.username


def _can(db: Session, user: models.User) -> setup.Can:
    """Resolve the caller's permissions once for every evidence read."""
    if members_have_full_access():
        return lambda _permission: True
    held = set(get_user_permissions(user, db))
    return lambda permission: permission in held


def _team_rows(
    db: Session,
    user: models.User,
    can: setup.Can,
    editor: bool,
) -> list[dict[str, Any]]:
    stored = plan_steps.list_steps(db, user.account_id)
    if not stored:
        return []
    people = {
        member.id: member
        for member in db.scalars(
            select(models.User).where(
                models.User.id.in_(
                    [
                        ref
                        for row in stored.values()
                        for ref in (row.owner_id, row.skipped_by_id)
                        if ref is not None
                    ]
                )
            )
        ).all()
    }
    invitations = {
        invite.id: invite
        for invite in db.scalars(
            select(models.UserInvitation).where(
                models.UserInvitation.id.in_(
                    [row.invitation_id for row in stored.values() if row.invitation_id]
                )
            )
        ).all()
    }
    rows = []
    for step in setup.team_plan(db, user.account_id, can):
        meta = stored.get(step.key)
        if meta is None:
            continue
        # A member sees only the work assigned to them.
        if not editor and meta.owner_id != user.id:
            continue
        data = step.to_dict()
        if meta.skipped_reason is not None and step.state != setup.DONE:
            data["state"] = "skipped"
        invite = invitations.get(meta.invitation_id) if meta.invitation_id else None
        data.update(
            revision=meta.revision,
            owner={"id": str(meta.owner_id), "name": _name(people.get(meta.owner_id))}
            if meta.owner_id
            else None,
            invitation={
                "id": str(invite.id),
                "email": invite.email,
                "status": invite.status,
                "expires_at": invite.expires_at.isoformat(),
            }
            if invite
            else None,
            skipped={
                "reason": meta.skipped_reason,
                "by": _name(people.get(meta.skipped_by_id))
                if meta.skipped_by_id
                else None,
                "at": meta.skipped_at.isoformat() if meta.skipped_at else None,
            }
            if meta.skipped_reason is not None
            else None,
        )
        rows.append(data)
    return rows


def _next(rows: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The earliest actionable step; ready steps open even if earlier wait."""
    for state in (setup.NEEDS_YOU, setup.TODO, setup.WAITING, setup.UNKNOWN):
        for row in rows:
            if row["state"] == state:
                return {"key": row["key"], "owner": row.get("owner")}
    return None


def read(db: Session, user: models.User) -> dict[str, Any]:
    """Build the plan read for this caller.

    Args:
        db: Active session.
        user: The caller.

    Returns:
        The serialized plan.
    """
    chosen = outcomes.list_outcomes(db, user.account_id)
    editor = can_edit_outcomes(db, user)
    can = _can(db, user)
    choices = [row.choice for row in chosen]
    body: dict[str, Any] = {
        "outcomes": choices,
        "can_edit": editor,
        "kind": "none",
        "rails": [],
        "team": None,
        "personal": None,
    }
    # An invited member's Home is personal even when they may edit setup.
    if not editor or outcomes.was_invited(db, user):
        personal = setup.personal_plan(db, user)
        body["personal"] = {
            "steps": [step.to_dict() for step in personal],
            "progress": setup.progress(personal),
        }
        body["kind"] = "personal"
    if has_plan(chosen):
        rows = _team_rows(db, user, can, editor)
        body["kind"] = "team" if editor or rows else body["kind"]
        counted = [setup.Step(r["key"], r["state"], r["evidence"]) for r in rows]
        body["team"] = {
            "steps": rows,
            "progress": setup.progress(counted),
            "next": _next(rows),
            "rails": [choice for choice in choices if choice != "team"],
        }
    elif editor and choices:
        body["kind"] = "rail"
    if editor:
        for choice in RAIL_ORDER:
            if choice in choices:
                steps = setup.rail(db, user.account_id, choice, can)
                body["rails"].append(
                    {
                        "outcome": choice,
                        "steps": [step.to_dict() for step in steps],
                        "progress": setup.progress(steps),
                    }
                )
    return body


@router.get("/plan")
def read_plan(
    user: models.User = Depends(get_current_active_user),
    _operator: Any = Depends(operator_id),
    db: Session = Depends(get_db_session),
) -> dict[str, Any]:
    """Return derived rails, the team plan and the personal plan as allowed."""
    return read(db, user)


@router.patch("/plan/steps/{key}")
def change_step(
    key: str,
    change: StepChange,
    user: models.User = Depends(get_current_active_user),
    _operator: Any = Depends(operator_id),
    db: Session = Depends(get_db_session),
) -> dict[str, Any]:
    """Hand off, skip or restore one step, conditional on its revision."""
    if not can_edit_outcomes(db, user):
        raise HTTPException(403, "Only a plan editor can change this step.")
    try:
        if change.action == "skip":
            plan_steps.skip(
                db, user, key, revision=change.revision, reason=change.reason or ""
            )
        elif change.action == "restore":
            plan_steps.restore(db, user, key, revision=change.revision)
        else:
            owner = db.get(models.User, change.owner_id) if change.owner_id else None
            invitation = (
                db.get(models.UserInvitation, change.invitation_id)
                if change.invitation_id
                else None
            )
            if (change.owner_id and owner is None) or (
                change.invitation_id and invitation is None
            ):
                raise plan_steps.InvalidStepChangeError(
                    "Choose someone in this account."
                )
            plan_steps.hand_off(
                db,
                user,
                key,
                revision=change.revision,
                owner=owner,
                invitation=invitation,
            )
    except plan_steps.StaleStepError as exc:
        db.rollback()
        raise HTTPException(
            409,
            {
                "message": "This step changed. Review it again.",
                "revision": exc.current.revision,
            },
        ) from exc
    except plan_steps.InvalidStepChangeError as exc:
        db.rollback()
        raise HTTPException(422, str(exc)) from exc
    db.commit()
    return read(db, user)


@router.get("/plan/people")
def find_people(
    q: str = Query(default="", max_length=200),
    offset: int = Query(default=0, ge=0),
    user: models.User = Depends(get_current_active_user),
    _operator: Any = Depends(operator_id),
    db: Session = Depends(get_db_session),
) -> dict[str, Any]:
    """Search active members a step can be handed to, 50 at a time."""
    if not can_edit_outcomes(db, user):
        raise HTTPException(403, "Only a plan editor can hand off steps.")
    member = models.User
    query = select(member).where(
        member.account_id == user.account_id, member.is_active.is_(True)
    )
    needle = q.strip()
    if needle:
        pattern = f"%{needle}%"
        query = query.where(
            or_(
                member.full_name.ilike(pattern),
                member.username.ilike(pattern),
                member.email.ilike(pattern),
            )
        )
    rows = db.scalars(
        query.order_by(member.full_name, member.username)
        .offset(offset)
        .limit(PEOPLE_PAGE + 1)
    ).all()
    return {
        "people": [
            {"id": str(row.id), "name": _name(row), "email": row.email}
            for row in rows[:PEOPLE_PAGE]
        ],
        "next_offset": offset + PEOPLE_PAGE if len(rows) > PEOPLE_PAGE else None,
    }
