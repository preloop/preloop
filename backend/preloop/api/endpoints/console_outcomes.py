"""Read and merge the outcomes an account chose on Start.

``GET /api/v1/console/outcomes`` also decides where a first visit lands:
Start for a new owner with nothing set up, chosen or dismissed; the personal
Home for an invited member; Briefing for everyone else.
"""

from datetime import UTC, datetime
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from preloop.api.auth import get_current_active_user
from preloop.api.auth.permissions import has_permission
from preloop.api.endpoints.console_navigation import operator_id
from preloop.models import models
from preloop.models.crud import console_outcome as outcomes
from preloop.models.crud import crud_audit_log
from preloop.models.crud import console_plan as plan_steps
from preloop.models.crud import console_targets as targets
from preloop.models.crud import user_guide_preference as guide
from preloop.models.db.session import get_db_session
from preloop.plugins.account_hooks import AuthorizationContext, authorize

router = APIRouter()
Choice = Literal["approve", "review", "govern", "automate", "team"]
Landing = Literal["start", "member", "briefing"]
EDIT_PERMISSION = "manage_account"


class ChosenOutcome(BaseModel):
    """One chosen outcome. Choosing it changed no access and no setup."""

    choice: Choice
    chosen_at: datetime
    chosen_by_you: bool


class ConsoleOutcomes(BaseModel):
    """The account's selection and where this person's Home starts."""

    revision: str
    choices: list[ChosenOutcome]
    can_edit: bool
    landing: Landing
    welcome_dismissed: bool
    legacy_intent: str | None
    plan: bool


class OutcomeMerge(BaseModel):
    """Choices to add. Omitted choices are kept, never removed."""

    model_config = ConfigDict(extra="forbid")
    revision: str | None = Field(default=None, max_length=64)
    choices: list[Choice] = Field(min_length=1, max_length=5)
    targets: dict[Choice, dict[str, str]] = Field(default_factory=dict)


def has_plan(rows: list[models.ConsoleOutcome]) -> bool:
    """A team choice alone, or any multi-selection, opens the rollout plan.

    Args:
        rows: The chosen outcomes.

    Returns:
        Whether the shared six-step plan applies.
    """
    return len(rows) > 1 or any(row.choice == "team" for row in rows)


def can_edit_outcomes(db: Session, user: models.User) -> bool:
    """Outcome editors hold ``manage_account``.

    Args:
        db: Active session.
        user: The caller.

    Returns:
        Whether the caller may change the account's outcomes and plan.
    """
    context = AuthorizationContext(db=db, user=user, account_id=user.account_id)
    return (
        has_permission(user, EDIT_PERMISSION, db)
        and authorize(context, EDIT_PERMISSION).allowed
    )


def can_target(db: Session, user: models.User, choice: str) -> bool:
    """Check both the membership and the account authorizer before lookup."""
    permission = targets.TARGETS[choice][2]
    context = AuthorizationContext(db=db, user=user, account_id=user.account_id)
    return (
        has_permission(user, permission, db) and authorize(context, permission).allowed
    )


def landing_for(
    db: Session,
    user: models.User,
    rows: list[models.ConsoleOutcome],
    preference: models.UserGuidePreference | None,
    editor: bool,
) -> Landing:
    """Decide the first page of Home for this membership.

    Never infers a first run from an empty filtered list: only owned setup
    objects, a saved choice, an old intent or a dismissal count.

    Args:
        db: Active session.
        user: The caller.
        rows: The account's chosen outcomes.
        preference: The caller's guide row, if any.
        editor: Whether the caller can edit outcomes.

    Returns:
        ``start``, ``member`` or ``briefing``.
    """
    if not editor or outcomes.was_invited(db, user):
        return "member"
    if rows or (preference and (preference.welcome_dismissed_at or preference.intent)):
        return "briefing"
    return "briefing" if outcomes.has_setup(db, user.account_id) else "start"


def _read(db: Session, user: models.User) -> ConsoleOutcomes:
    rows = outcomes.list_outcomes(db, user.account_id)
    preference = guide.get(db, user_id=user.id)
    editor = can_edit_outcomes(db, user)
    return ConsoleOutcomes(
        revision=outcomes.revision(rows, user.account_id),
        choices=[
            ChosenOutcome(
                choice=row.choice,  # type: ignore[arg-type]
                chosen_at=row.chosen_at,
                chosen_by_you=row.chosen_by_id == user.id,
            )
            for row in rows
        ],
        can_edit=editor,
        landing=landing_for(db, user, rows, preference, editor),
        welcome_dismissed=bool(preference and preference.welcome_dismissed_at),
        legacy_intent=preference.intent if preference else None,
        plan=has_plan(rows),
    )


@router.get("/outcomes")
def read_outcomes(
    user: models.User = Depends(get_current_active_user),
    _operator: Any = Depends(operator_id),
    db: Session = Depends(get_db_session),
) -> ConsoleOutcomes:
    """Return the selection, the caller's rights and their landing page."""
    return _read(db, user)


@router.put("/outcomes")
def merge_outcomes(
    payload: OutcomeMerge,
    user: models.User = Depends(get_current_active_user),
    _operator: Any = Depends(operator_id),
    db: Session = Depends(get_db_session),
) -> ConsoleOutcomes:
    """Add choices idempotently. Writes no setup and grants nothing.

    Choices always merge. Replacing a resource requires the current revision
    since two different resources cannot be merged into one target.
    """
    if not can_edit_outcomes(db, user):
        raise HTTPException(403, "Only an admin can change account setup.")
    if payload.targets:
        current = outcomes.lock_selection(db, user.account_id)
        if payload.revision != outcomes.revision(current, user.account_id):
            raise HTTPException(409, "Your plan changed. Review it again.")
        chosen = {row.choice for row in current}
        for choice, refs in payload.targets.items():
            if (
                choice not in targets.TARGETS
                or choice not in chosen
                or choice not in payload.choices
            ):
                raise HTTPException(422, "Choose an outcome first.")
            if not can_target(db, user, choice):
                raise HTTPException(403, "You cannot choose this resource.")
            if targets.lookup(db, user, choice, refs) is None:
                raise HTTPException(422, "This resource is unavailable.")
    before = {row.choice for row in outcomes.list_outcomes(db, user.account_id)}
    try:
        rows = outcomes.merge(
            db,
            user,
            payload.choices,
            {str(k): dict(v) for k, v in payload.targets.items()},
        )
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    if has_plan(rows):
        plan_steps.ensure_steps(
            db, user.account_id, user.id, {"outcomes": [row.choice for row in rows]}
        )
    # A repeated save adds nothing and writes no event.
    for row in rows:
        if row.choice not in before:
            crud_audit_log.log_action(
                db,
                account_id=user.account_id,
                user_id=user.id,
                action="console_outcome_chosen",
                resource_type="console_outcome",
                resource_id=row.choice,
                status="success",
                details={
                    "choices_added": [r.choice for r in rows if r.choice not in before]
                },
                commit=False,
            )
    db.commit()
    return _read(db, user)


@router.delete("/outcomes/{choice}")
def stop_tracking(
    choice: Choice,
    revision: str = Query(..., max_length=64),
    user: models.User = Depends(get_current_active_user),
    _operator: Any = Depends(operator_id),
    db: Session = Depends(get_db_session),
) -> ConsoleOutcomes:
    """Remove one chosen outcome. Nothing that was set up changes.

    Conditional on the selection revision the editor saw. The plan's step
    rows stay, so choosing the outcome again brings back owners, skip
    reasons and history.
    """
    if not can_edit_outcomes(db, user):
        raise HTTPException(403, "Only an admin can change account setup.")
    current = outcomes.lock_selection(db, user.account_id)
    if revision != outcomes.revision(current, user.account_id):
        raise HTTPException(409, "Your plan changed. Review it again.")
    removed = outcomes.remove(db, user.account_id, choice)
    if removed is None:
        raise HTTPException(404, "This outcome is not chosen.")
    crud_audit_log.log_action(
        db,
        account_id=user.account_id,
        user_id=user.id,
        action="console_outcome_removed",
        resource_type="console_outcome",
        resource_id=choice,
        status="success",
        details={"targets": dict(removed.targets or {})},
        commit=False,
    )
    db.commit()
    return _read(db, user)


@router.post("/outcomes/dismiss")
def look_around_first(
    user: models.User = Depends(get_current_active_user),
    _operator: Any = Depends(operator_id),
    db: Session = Depends(get_db_session),
) -> ConsoleOutcomes:
    """Record "Look around first" for this membership only. Start stays open."""
    guide.upsert(
        db, user_id=user.id, changes={"welcome_dismissed_at": datetime.now(UTC)}
    )
    return _read(db, user)
