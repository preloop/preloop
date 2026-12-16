"""One scoped plan read shared by Home and the Rollout plan page.

``GET /api/v1/console/plan`` derives every step from live evidence on each
read and joins the stored owner and skip metadata of the team plan. Editors
hand off, skip and restore steps with ``PATCH /plan/steps/{key}``; each
write is conditional on the revision the editor saw.
"""

from functools import cache
from typing import Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from preloop.api.auth import get_current_active_user
from preloop.api.auth.permissions import get_user_permissions, has_permission
from preloop.api.endpoints.console_navigation import operator_id
from preloop.api.endpoints.console_outcomes import (
    can_edit_outcomes,
    can_target,
    has_plan,
)
from preloop.models import models
from preloop.models.crud import console_outcome as outcomes
from preloop.models.crud import console_plan as plan_steps
from preloop.models.crud import console_setup as setup
from preloop.models.crud import console_targets as targets
from preloop.models.crud import people_directory, tool_sets
from preloop.models.crud.identity_directory import identity_directory
from preloop.models.db.session import get_db_session
from preloop.plugins.account_hooks import AuthorizationContext, authorize
from preloop.plugins.base import get_plugin_manager
from preloop.services import multiuser
from preloop.services.effective_access import preview_samples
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
    held = None if members_have_full_access() else set(get_user_permissions(user, db))
    context = AuthorizationContext(db=db, user=user, account_id=user.account_id)
    features = get_plugin_manager().get_enabled_features()["features"]
    people = any(
        features.get(k) is True for k in ("user_management", "team_management")
    )

    @cache
    def allowed(permission: str) -> bool:
        if permission in {"invite_users", "view_users"} and not people:
            return False
        return (held is None or permission in held) and authorize(
            context, permission
        ).allowed

    return allowed


def _team_rows(
    db: Session,
    user: models.User,
    can: setup.Can,
    editor: bool,
    review_refs: dict[str, str],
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
    review = (
        targets.lookup(db, user, "review", review_refs)
        if review_refs and can("view_flows")
        else None
    )
    for step in setup.team_plan(
        db, user.account_id, can, review, bool(review_refs) and review is None
    ):
        meta = stored.get(step.key)
        if meta is None:
            continue
        # A member sees only the work assigned to them.
        if not editor and meta.owner_id != user.id:
            continue
        data = step.to_dict()
        if editor:
            data["facts"]["handoff_permission"] = plan_steps.STEP_PERMISSIONS[step.key]
            data["facts"]["can_invite"] = can("invite_users")
            data["facts"]["can_search"] = can("view_users")
        if meta.skipped_reason is not None and step.state != setup.DONE:
            data["state"] = "skipped"
        invite = invitations.get(meta.invitation_id) if meta.invitation_id else None
        data.update(
            revision=meta.revision,
            owner={"id": str(meta.owner_id), "name": _name(people.get(meta.owner_id))}
            if meta.owner_id and (meta.owner_id == user.id or can("view_users"))
            else None,
            invitation={
                "id": str(invite.id),
                "email": invite.email,
                "status": invite.status,
                "expires_at": invite.expires_at.isoformat(),
            }
            if invite and editor and can("invite_users")
            else None,
            skipped={
                "reason": meta.skipped_reason,
                "by": _name(people.get(meta.skipped_by_id))
                if meta.skipped_by_id
                and (meta.skipped_by_id == user.id or can("view_users"))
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


def _personal_samples(
    db: Session,
    user: models.User,
    surface: tool_sets.ToolSurface | None,
    can: setup.Can,
) -> list[dict[str, Any]]:
    """Use the gateway evaluator for this membership only, never an arbitrary subject."""
    samples = preview_samples(
        db, account_id=user.account_id, subject_kind="member", subject_id=str(user.id)
    )
    visible = setup.visible_servers(
        db, user, {UUID(s.tool_id.split("/")[0]) for s in samples}
    )
    rows = []
    show_rules = can("view_policies")
    for sample in samples:
        sid = UUID(sample.tool_id.split("/")[0])
        if sid not in visible:
            continue
        if surface and not surface.allows(sid, sample.tool_name):
            # Do not advertise tool or server names outside the assigned sets.
            continue
        result = sample.preview
        controlling = result.controlling
        upstream = result.credential.get("upstream", {})
        missing = upstream.get("missing") == "own_sign_in"
        rows.append(
            {
                "tool_name": sample.tool_name,
                "server_name": sample.server_name,
                "outcome": "indeterminate"
                if missing and controlling and controlling.key == "credential"
                else result.outcome,
                "identity": "pending_signin" if missing else upstream.get("mode"),
                "rule": controlling.detail
                if show_rules
                and controlling
                and controlling.key in {"policy", "tool_set"}
                and controlling.outcome in {"approval", "block"}
                else None,
                "workflow": (result.approval_route or {}).get("workflow_name")
                if show_rules
                else None,
            }
        )
    return rows


def _personal(
    db: Session, user: models.User, offset: int, can: setup.Can
) -> dict[str, Any]:
    """Project the same effective role as People and only this member's assignments."""
    direct, inherited = identity_directory.role_context(db, membership_id=user.id)
    names = people_directory.role_identities(
        db, user.account_id, {role["id"] for role in direct + inherited}
    )
    details = people_directory.member_details(db, user.account_id, [user.id])
    role = people_directory.role_label(
        names.values(),
        approver=details[user.id]["approver"],
        role_controls=multiuser.access_control() is not None,
    )
    surface = tool_sets.resolve(db, user.account_id, None, None, user_id=user.id)
    body = setup.personal_plan(db, user, surface, offset)
    if can("view_approvals"):
        body["first_call"] = setup.personal_call(db, user)
    body["role"] = role
    body["sets"] = [s.name for s in (surface, *surface.inherited)] if surface else []
    try:
        with db.begin_nested():
            body["samples"] = _personal_samples(db, user, surface, can)
    except (LookupError, ValueError, SQLAlchemyError):
        body["samples"] = None
    return body


def read(db: Session, user: models.User, provider_offset: int = 0) -> dict[str, Any]:
    """Build the plan read for this caller.

    Args:
        db: Active session.
        user: The caller.
        provider_offset: First personal sign-in on this page.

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
        body["personal"] = _personal(db, user, provider_offset, can)
        body["kind"] = "personal"
    if has_plan(chosen):
        rows = _team_rows(
            db,
            user,
            can,
            editor,
            next((row.targets for row in chosen if row.choice == "review"), {}),
        )
        body["kind"] = "team" if editor or rows else body["kind"]
        counted = [setup.Step(r["key"], r["state"], r["evidence"]) for r in rows]
        body["team"] = {
            "steps": rows,
            "progress": setup.progress(counted),
            "next": _next(rows),
            "rails": [
                choice
                for choice in choices
                if choice != "team" and can_target(db, user, choice)
            ]
            if editor
            else [],
        }
    elif editor and choices:
        body["kind"] = "rail"
    if editor:
        revision = outcomes.revision(chosen, user.account_id)
        for choice in RAIL_ORDER:
            if choice in choices:
                refs = next(row.targets for row in chosen if row.choice == choice)
                allowed = can_target(db, user, choice)
                key, label, _ = targets.TARGETS[choice]
                target: dict[str, Any] | None = (
                    dict(key=key, label=label, revision=revision) if allowed else None
                )
                resource = None
                needs_choice = False
                if allowed and not refs:
                    resource, needs_choice = targets.initial_resource(db, user, choice)
                    if resource is not None and target is not None:
                        # The only readable candidate: name it, offer no picker.
                        target.update(targets.describe(resource), only=True)
                if refs and target is not None:
                    resource = targets.lookup(db, user, choice, refs)
                    if resource is not None:
                        target.update(targets.describe(resource))
                if not allowed or (refs and resource is None):
                    steps = [
                        setup.Step(
                            k,
                            setup.UNKNOWN,
                            "The selected resource is unavailable.",
                            facts={"reason": "unavailable"},
                        )
                        for k, _ in setup.RAILS[choice]
                    ]
                elif needs_choice:
                    steps = [
                        setup.Step(
                            k,
                            setup.WAITING,
                            f"Choose a {label.lower()} to check progress.",
                            facts={"reason": "choose"},
                        )
                        for k, _ in setup.RAILS[choice]
                    ]
                else:
                    steps = setup.rail(
                        db, user.account_id, choice, can, resource, user.id
                    )
                body["rails"].append(
                    {
                        "outcome": choice,
                        "target": target,
                        "steps": [step.to_dict() for step in steps],
                        "progress": setup.progress(steps),
                    }
                )
    return body


@router.get("/plan")
def read_plan(
    provider_offset: int = Query(default=0, ge=0),
    user: models.User = Depends(get_current_active_user),
    _operator: Any = Depends(operator_id),
    db: Session = Depends(get_db_session),
) -> dict[str, Any]:
    """Return derived rails, the team plan and the personal plan as allowed."""
    return read(db, user, provider_offset)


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
    if change.action == "hand_off":
        permission = "invite_users" if change.invitation_id else "view_users"
        if not has_permission(user, permission, db) or not _can(db, user)(permission):
            raise HTTPException(403, "Cannot assign this step.")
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
    if (
        not can_edit_outcomes(db, user)
        or not has_permission(user, "view_users", db)
        or not _can(db, user)("view_users")
    ):
        raise HTTPException(403, "Only a plan editor can hand off steps.")
    rows = plan_steps.find_people(db, user.account_id, q, offset, PEOPLE_PAGE + 1)
    ids = [row.id for row in rows[:PEOPLE_PAGE]]
    roles = identity_directory.role_contexts(db, membership_ids=ids)
    details = people_directory.member_details(db, user.account_id, ids)
    controls = multiuser.access_control() is not None
    permitted = people_directory.role_identities(
        db,
        user.account_id,
        {r["id"] for direct, inherited in roles.values() for r in direct + inherited},
    )
    return {
        "people": [
            {
                "id": str(row.id),
                "name": _name(row),
                "email": row.email,
                "role": people_directory.role_label(
                    [
                        permitted[r["id"]]
                        for group in roles[row.id]
                        for r in group
                        if r["id"] in permitted
                    ],
                    approver=details[row.id]["approver"],
                    role_controls=controls,
                )["label"],
            }
            for row in rows[:PEOPLE_PAGE]
        ],
        "next_offset": offset + PEOPLE_PAGE if len(rows) > PEOPLE_PAGE else None,
    }


@router.get("/plan/targets/{choice}")
def find_targets(
    choice: Literal["approve", "review", "govern", "automate"],
    q: str = Query(default="", max_length=200),
    offset: int = Query(default=0, ge=0),
    user: models.User = Depends(get_current_active_user),
    _operator: Any = Depends(operator_id),
    db: Session = Depends(get_db_session),
) -> dict[str, Any]:
    """Page permitted setup resources without reading the full plan or secrets."""
    if not can_edit_outcomes(db, user) or not can_target(db, user, choice):
        raise HTTPException(403, "You cannot choose this resource.")
    return targets.page(db, user, choice, q, offset)
