"""One scoped plan read shared by Home and the Rollout plan page.

``GET /api/v1/console/plan`` derives every step from live evidence on each
read and joins the stored owner and skip metadata of the team plan. Editors
hand off, skip and restore steps with ``PATCH /plan/steps/{key}``; each
write is conditional on the revision the editor saw.
"""

from collections.abc import Callable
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
    action: Literal["hand_off", "skip", "restore", "hand_back"]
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


RailFor = Callable[[str], list[setup.Step]]


def optional_step(choices: list[str], key: str) -> bool:
    """Whether a step counts for nothing in this selection.

    Args:
        choices: The chosen outcomes.
        key: The step.

    Returns:
        True when the team choice is absent and no chosen outcome maps to
        the step.
    """
    if "team" in choices:
        return False
    return key not in {
        setup.OUTCOME_STEPS[c] for c in choices if c in setup.OUTCOME_STEPS
    }


def _user_name(
    people: dict[UUID, models.User], ref: UUID | None, visible: bool
) -> str | None:
    if ref is None or not visible:
        return None
    return _name(people.get(ref))


def derive_team(
    db: Session,
    user: models.User,
    can: setup.Can,
    choices: list[str],
    refs: dict[str, dict[str, str]],
    rail_for: RailFor,
    keys: set[str] | None = None,
) -> list[dict[str, Any]]:
    """Derive the team steps with their number, optional mark and rail state.

    Shared by the plan read, the read-only preview and the Inbox, so all
    three say the same about a step.

    Args:
        db: Active session.
        user: The caller; reads use their permissions.
        can: The caller's resolved permissions.
        choices: The chosen outcomes (the preview passes ``["team"]``).
        refs: Saved targets per choice.
        rail_for: The derived rail of one chosen outcome.
        keys: Derive only these steps; ``None`` derives all six.

    Returns:
        Serialized steps in plan order.
    """
    review_refs = refs.get("review", {})
    review = (
        targets.lookup(db, user, "review", review_refs)
        if review_refs and can("view_flows")
        else None
    )
    team = "team" in choices
    mapped = {
        setup.OUTCOME_STEPS[choice]: choice
        for choice in choices
        if choice in setup.OUTCOME_STEPS
    }
    rows = []
    for step in setup.team_plan(
        db,
        user.account_id,
        can,
        review,
        bool(review_refs) and review is None,
        keys,
    ):
        data = step.to_dict()
        data["number"] = plan_steps.STEP_KEYS.index(step.key) + 1
        data["optional"] = not team and step.key not in mapped
        if not team and step.key in mapped:
            choice = mapped[step.key]
            rail = rail_for(choice)
            state, next_key = setup.rail_state(rail)
            verified = sum(1 for s in rail if s.state == setup.DONE)
            data.update(
                state=state,
                evidence=f"{verified} of {len(rail)} steps complete.",
                href=f"/console?outcome={choice}",
            )
            data["facts"]["rail"] = {
                "outcome": choice,
                "verified": verified,
                "total": len(rail),
                "next": next_key,
            }
        rows.append(data)
    return rows


def _assigned(
    meta: models.ConsolePlanStep,
    people: dict[UUID, models.User],
    user: models.User,
    names: bool,
) -> dict[str, Any] | None:
    """How the step came to its owner: the last hand-off, acceptance or return."""
    entry = plan_steps.last_assignment(meta)
    if entry is None or meta.assigned_by_id is None:
        return None
    back = entry.get("action") == "handed_back"
    return {
        "by": _user_name(
            people,
            meta.assigned_by_id,
            names or meta.assigned_by_id == user.id or meta.owner_id == user.id,
        ),
        "by_you": meta.assigned_by_id == user.id,
        "to_you": meta.owner_id == user.id,
        "at": entry.get("at"),
        "back": back,
        "reason": entry.get("reason") if back else None,
    }


def _team_rows(
    db: Session,
    user: models.User,
    can: setup.Can,
    editor: bool,
    choices: list[str],
    refs: dict[str, dict[str, str]],
    rail_for: RailFor,
) -> list[dict[str, Any]]:
    stored = plan_steps.list_steps(db, user.account_id)
    if not stored:
        return []
    # A member is sent only the work assigned to them, nothing of the rest.
    keys = (
        None
        if editor
        else {key for key, meta in stored.items() if meta.owner_id == user.id}
    )
    if keys is not None and not keys:
        return []
    people, invitations = plan_steps.recipients(db, user.account_id, stored)
    names = can("view_users")
    rows = []
    for data in derive_team(db, user, can, choices, refs, rail_for, keys):
        meta = stored.get(data["key"])
        if meta is None:
            continue
        if editor:
            data["facts"]["handoff_permission"] = plan_steps.STEP_PERMISSIONS[
                data["key"]
            ]
            data["facts"]["can_invite"] = can("invite_users")
            data["facts"]["can_search"] = names
        if meta.skipped_reason is not None and data["state"] != setup.DONE:
            data["state"] = "skipped"
        invite = invitations.get(meta.invitation_id) if meta.invitation_id else None
        owner = people.get(meta.owner_id) if meta.owner_id else None
        owner_left = meta.owner_id is not None and (
            owner is None or not owner.is_active
        )
        data.update(
            revision=meta.revision,
            owner={"id": str(meta.owner_id), "name": _name(owner)}
            if meta.owner_id and not owner_left and (meta.owner_id == user.id or names)
            else None,
            owner_left=owner_left,
            unowned=meta.owner_id is None,
            assigned=_assigned(meta, people, user, names),
            can_hand_back=plan_steps.can_hand_back(meta, user),
            invitation={
                "id": str(invite.id),
                "email": invite.email,
                "status": "expired"
                if invite.status == "pending" and invite.is_expired
                else invite.status,
                "expires_at": invite.expires_at.isoformat(),
            }
            if invite and editor and can("invite_users")
            else None,
            skipped={
                "reason": meta.skipped_reason,
                "by": _user_name(
                    people,
                    meta.skipped_by_id,
                    meta.skipped_by_id == user.id or names,
                ),
                "at": meta.skipped_at.isoformat() if meta.skipped_at else None,
            }
            if meta.skipped_reason is not None
            else None,
        )
        rows.append(data)
    return rows


def _next(rows: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The earliest actionable required step; ready steps open even if earlier wait."""
    for state in (setup.NEEDS_YOU, setup.TODO, setup.WAITING, setup.UNKNOWN):
        for row in rows:
            if row["state"] == state and not row.get("optional"):
                return {"key": row["key"], "owner": row.get("owner")}
    return None


def _team_progress(rows: list[dict[str, Any]]) -> dict[str, int]:
    """Progress over required rows only."""
    return setup.progress(
        [
            setup.Step(r["key"], r["state"], r["evidence"])
            for r in rows
            if not r.get("optional")
        ]
    )


def _personal_samples(
    db: Session,
    user: models.User,
    surface: tool_sets.ToolSurface | None,
    can: setup.Can,
) -> list[dict[str, Any]]:
    """Use the gateway evaluator for this membership only, never an arbitrary subject."""
    show_rules = can("view_policies")
    samples = preview_samples(
        db,
        account_id=user.account_id,
        subject_kind="member",
        subject_id=str(user.id),
        show_conditions=show_rules,
    )
    visible = setup.visible_servers(
        db, user, {UUID(s.tool_id.split("/")[0]) for s in samples}
    )
    rows = []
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
                and controlling.key in {"policy", "tool_set", "private_selection"}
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


def _rail(
    db: Session,
    user: models.User,
    can: setup.Can,
    choice: str,
    refs: dict[str, str],
    revision: str,
) -> tuple[dict[str, Any], list[setup.Step]]:
    """Derive one chosen outcome's rail against its saved or only target."""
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
        steps = setup.rail(db, user.account_id, choice, can, resource, user.id)
    return (
        {
            "outcome": choice,
            "target": target,
            "steps": [step.to_dict() for step in steps],
            "progress": setup.progress(steps),
        },
        steps,
    )


def _rails(
    db: Session,
    user: models.User,
    can: setup.Can,
    chosen: list[models.ConsoleOutcome],
) -> Callable[[str], tuple[dict[str, Any], list[setup.Step]]]:
    """Derive each chosen rail at most once per request."""
    revision = outcomes.revision(chosen, user.account_id)
    refs = {row.choice: row.targets for row in chosen}
    derived: dict[str, tuple[dict[str, Any], list[setup.Step]]] = {}

    def rail_for(choice: str) -> tuple[dict[str, Any], list[setup.Step]]:
        if choice not in derived:
            derived[choice] = _rail(
                db, user, can, choice, refs.get(choice, {}), revision
            )
        return derived[choice]

    return rail_for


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
    refs = {row.choice: row.targets for row in chosen}
    rail_for = _rails(db, user, can, chosen)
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
    if plan_steps.plan_active(db, user.account_id, chosen):
        rows = _team_rows(
            db, user, can, editor, choices, refs, lambda c: rail_for(c)[1]
        )
        body["kind"] = "team" if editor or rows else body["kind"]
        body["team"] = {
            "steps": rows,
            "progress": _team_progress(rows),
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
        for choice in RAIL_ORDER:
            if choice in choices:
                body["rails"].append(rail_for(choice)[0])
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


@router.get("/plan/preview")
def preview_plan(
    user: models.User = Depends(get_current_active_user),
    _operator: Any = Depends(operator_id),
    db: Session = Depends(get_db_session),
) -> dict[str, Any]:
    """What Start can say before anything is chosen. Writes nothing.

    The six team steps are derived as the plan read would derive them once
    the team choice is saved, every step required. Each single outcome the
    caller may target is counted account-wide, or against its saved target
    when it is already chosen, so both reads agree.
    """
    if not can_edit_outcomes(db, user):
        raise HTTPException(403, "Only an admin can change account setup.")
    chosen = outcomes.list_outcomes(db, user.account_id)
    can = _can(db, user)
    refs = {row.choice: row.targets for row in chosen}
    rail_for = _rails(db, user, can, chosen)
    steps = [
        {k: v for k, v in row.items() if k != "optional"}
        for row in derive_team(db, user, can, ["team"], refs, lambda c: rail_for(c)[1])
    ]
    rails = []
    for choice in RAIL_ORDER:
        if not can_target(db, user, choice):
            continue
        derived = (
            rail_for(choice)[1]
            if choice in refs
            else setup.rail(db, user.account_id, choice, can, None, user.id)
        )
        rails.append({"outcome": choice, "progress": setup.progress(derived)})
    return {
        "team": {"steps": steps, "progress": _team_progress(steps)},
        "rails": rails,
    }


@router.patch("/plan/steps/{key}")
def change_step(
    key: str,
    change: StepChange,
    user: models.User = Depends(get_current_active_user),
    _operator: Any = Depends(operator_id),
    db: Session = Depends(get_db_session),
) -> dict[str, Any]:
    """Hand off, skip, restore or hand back one step, conditional on its revision.

    Hand back is the one change a step's owner may make without being a
    plan editor: it returns that one step to the member who gave it.
    """
    if change.action == "hand_back":
        return _hand_back(db, user, key, change)
    if not can_edit_outcomes(db, user):
        raise HTTPException(403, "Only a plan editor can change this step.")
    if change.action == "hand_off":
        permission = "invite_users" if change.invitation_id else "view_users"
        if not has_permission(user, permission, db) or not _can(db, user)(permission):
            raise HTTPException(403, "Cannot assign this step.")
    if change.action == "skip" and optional_step(
        [row.choice for row in outcomes.list_outcomes(db, user.account_id)], key
    ):
        raise HTTPException(422, "This step is optional.")
    try:
        if change.action == "skip":
            plan_steps.skip(
                db, user, key, revision=change.revision, reason=change.reason or ""
            )
        elif change.action == "restore":
            plan_steps.restore(db, user, key, revision=change.revision)
        else:
            plan_steps.assign_recipient(
                db,
                user,
                key,
                revision=change.revision,
                owner_id=change.owner_id,
                invitation_id=change.invitation_id,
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


def _hand_back(
    db: Session, user: models.User, key: str, change: StepChange
) -> dict[str, Any]:
    """Return one owned step to its giver; nothing else may change."""
    if change.owner_id is not None or change.invitation_id is not None:
        raise HTTPException(422, "Hand back takes only a reason.")
    try:
        plan_steps.hand_back(
            db, user, key, revision=change.revision, reason=change.reason or ""
        )
    except plan_steps.NotYoursError as exc:
        db.rollback()
        raise HTTPException(403, str(exc)) from exc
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
    step: str = Query(..., max_length=32),
    q: str = Query(default="", max_length=200),
    offset: int = Query(default=0, ge=0),
    user: models.User = Depends(get_current_active_user),
    _operator: Any = Depends(operator_id),
    db: Session = Depends(get_db_session),
) -> dict[str, Any]:
    """Search active members, 50 at a time, marking who can take the step.

    People who lack the step's permission stay listed with ``eligible``
    false, so a colleague never looks absent; the hand-off still refuses
    them on the server.
    """
    if step not in plan_steps.STEP_KEYS:
        raise HTTPException(422, "Unknown step.")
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
    eligible = plan_steps.eligible_ids(db, step, rows[:PEOPLE_PAGE])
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
                "eligible": row.id in eligible,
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
