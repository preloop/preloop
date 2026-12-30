"""Conditional writes to the shared rollout plan's step metadata.

Only who owns a step and whether it was skipped are stored. Whether a step
is verified is always derived from evidence (see ``console_setup``).
"""

from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from preloop.models.crud.member_display import named_users
from preloop.models import models
from preloop.models.crud import crud_audit_log, crud_role, people_directory
from preloop.plugins.account_hooks import AuthorizationContext, authorize
from preloop.utils.permissions import members_have_full_access, user_holds_permission

STEP_KEYS: tuple[str, ...] = models.PLAN_STEP_KEYS
REASON_LIMIT = 1000
STEP_PERMISSIONS = {
    "team": "invite_users",
    "agents": "manage_agents",
    "review": "create_flows",
    "presets": "create_flows",
    "controls": "manage_policies",
    "reports": "create_flows",
}


def eligible(db: Session, key: str, member: models.User) -> bool:
    """An assignment cannot grant the permission needed to perform its work."""
    return (
        member.is_active
        and key in STEP_PERMISSIONS
        and user_holds_permission(db, member, STEP_PERMISSIONS[key])
        and authorize(
            AuthorizationContext(db=db, user=member, account_id=member.account_id),
            STEP_PERMISSIONS[key],
        ).allowed
    )


def eligible_ids(db: Session, key: str, members: list[models.User]) -> set[UUID]:
    """The batch form of :func:`eligible` for one page of people.

    Resolves the step permission for every member in one query, then applies
    the account policy to each holder.

    Args:
        db: Database session.
        key: The step key.
        members: The people on the page, all in one account.

    Returns:
        The ids of members who could do the step's work.
    """
    if key not in STEP_PERMISSIONS or not members:
        return set()
    permission = STEP_PERMISSIONS[key]
    active = [m for m in members if m.is_active]
    # Through the module, as user_holds_permission does, so the RBAC switch
    # (and tests that flip it) applies here too.
    from preloop.models.crud.permission import permission_holders
    from preloop.utils import permissions

    if permissions.members_have_full_access():
        holders = {m.id for m in active}
    else:
        holders = permission_holders(
            db, members[0].account_id, [m.id for m in active], permission
        )
    return {
        m.id
        for m in active
        if m.id in holders
        and authorize(
            AuthorizationContext(db=db, user=m, account_id=m.account_id), permission
        ).allowed
    }


def _invited_role_fits(
    db: Session, key: str, invitation: models.UserInvitation
) -> bool:
    """Check only roles from this invitation that are valid for its account."""
    if members_have_full_access():
        return True
    ids = set(people_directory.parse_ids(invitation.role_ids))
    roles = people_directory.role_names(db, invitation.account_id, ids)
    return any(
        any(
            permission.name == STEP_PERMISSIONS[key]
            for permission in crud_role.get_permissions(db, role_id=role_id)
        )
        for role_id in roles
    )


class StaleStepError(Exception):
    """The submitted revision is older than the stored one."""

    def __init__(self, current: models.ConsolePlanStep) -> None:
        """Carry the winning row so the caller can show it.

        Args:
            current: The step as stored now.
        """
        super().__init__("This step changed. Review it again.")
        self.current = current


class InvalidStepChangeError(ValueError):
    """The change is not allowed for this step or recipient."""


def _now() -> datetime:
    return datetime.now(UTC)


def list_steps(db: Session, account_id: UUID) -> dict[str, models.ConsolePlanStep]:
    """Return stored step metadata keyed by step.

    Args:
        db: Active session.
        account_id: The account.

    Returns:
        Rows keyed by ``step_key``; a missing key has no metadata yet.
    """
    rows = db.scalars(
        select(models.ConsolePlanStep)
        .where(models.ConsolePlanStep.account_id == account_id)
        .execution_options(populate_existing=True)
    ).all()
    return {row.step_key: row for row in rows}


def ensure_steps(
    db: Session, account_id: UUID, creator_id: UUID, scope: dict[str, Any]
) -> dict[str, models.ConsolePlanStep]:
    """Create the six rows once, owned by the creator. Idempotent.

    Args:
        db: Active session.
        account_id: The account.
        creator_id: The editor who started the plan.
        scope: Intended scope, for example the selected rails.

    Returns:
        All six rows keyed by step.
    """
    for key in STEP_KEYS:
        db.execute(
            insert(models.ConsolePlanStep)
            .values(
                id=models.ConsolePlanStep.generate_id(),
                account_id=account_id,
                step_key=key,
                scope=scope,
                owner_id=creator_id,
                history=[
                    {
                        "action": "created",
                        "actor": str(creator_id),
                        "at": _now().isoformat(),
                    }
                ],
                revision=1,
            )
            .on_conflict_do_nothing(constraint="uq_console_plan_step")
        )
    db.flush()
    return list_steps(db, account_id)


def _locked(
    db: Session, account_id: UUID, key: str, revision: int
) -> models.ConsolePlanStep:
    if key not in STEP_KEYS:
        raise InvalidStepChangeError("Unknown step")
    row = db.scalar(
        select(models.ConsolePlanStep)
        .where(
            models.ConsolePlanStep.account_id == account_id,
            models.ConsolePlanStep.step_key == key,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if row is None:
        raise InvalidStepChangeError("This plan has not started.")
    if row.revision != revision:
        raise StaleStepError(row)
    return row


def _record(row: models.ConsolePlanStep, entry: dict[str, Any]) -> None:
    row.history = [*row.history, {**entry, "at": _now().isoformat()}]
    row.revision += 1


def _audit(
    db: Session,
    user: models.User,
    action: str,
    row: models.ConsolePlanStep,
    details: dict[str, Any] | None = None,
) -> None:
    """One Audit log event per recorded change, in the same transaction."""
    if (
        row.owner_id
        and not row.invitation_id
        and action in {"plan_step_handed_off", "plan_step_handed_back"}
    ):
        from .notification_delivery import publish

        publish(
            db,
            row.account_id,
            f"assignment:{row.step_key}",
            "step",
            recipient=row.owner_id,
            phase=f"step:{row.step_key}:{row.revision}",
        )
    crud_audit_log.log_action(
        db,
        account_id=user.account_id,
        user_id=user.id,
        action=action,
        resource_type="console_plan_step",
        resource_id=row.step_key,
        status="success",
        details=details or {},
        commit=False,
    )


def hand_off(
    db: Session,
    user: models.User,
    key: str,
    *,
    revision: int,
    owner: models.User | None = None,
    invitation: models.UserInvitation | None = None,
) -> models.ConsolePlanStep:
    """Assign a step to a member, or bind it to a pending invitation.

    A pending invitation keeps the current owner until it is accepted, so
    the step is never left without someone responsible. Assignment alone
    confers no rights.

    Args:
        db: Active session.
        user: The plan editor making the change.
        key: Step key.
        revision: The revision the editor saw.
        owner: An active member of the same account.
        invitation: A pending invitation of the same account.

    Returns:
        The updated row.

    Raises:
        StaleStepError: When the step changed since ``revision``.
        InvalidStepChangeError: On a recipient outside the account or inactive.
    """
    if (owner is None) == (invitation is None):
        raise InvalidStepChangeError("Choose one person or one invitation.")
    try:
        row = _locked(db, user.account_id, key, revision)
    except StaleStepError as exc:
        # A dropped PATCH response may be retried. Only the exact immediately
        # preceding assignment by this editor is an idempotent replay.
        current = exc.current
        if (
            invitation is not None
            and invitation.is_valid
            and current.revision == revision + 1
            and current.assigned_by_id == user.id
            and current.invitation_id == invitation.id
            and current.history
            and current.history[-1].get("action") == "invited"
        ):
            return current
        raise
    if owner is not None:
        if owner.account_id != user.account_id or not eligible(db, key, owner):
            raise InvalidStepChangeError("Choose someone in this account.")
        if row.owner_id == owner.id and row.invitation_id is None:
            return row
        previous = row.owner_id
        row.owner_id = owner.id
        row.invitation_id = None
        row.assigned_by_id = user.id
        _record(
            row, {"action": "assigned", "actor": str(user.id), "owner": str(owner.id)}
        )
        _audit(
            db,
            user,
            "plan_step_handed_off",
            row,
            {
                "from_owner": str(previous) if previous else None,
                "to_owner": str(owner.id),
            },
        )
    else:
        assert invitation is not None
        if invitation.account_id != user.account_id or not invitation.is_valid:
            raise InvalidStepChangeError("This invitation is no longer pending.")
        if invitation.invited_by != user.id or not _invited_role_fits(
            db, key, invitation
        ):
            raise InvalidStepChangeError("This invitation cannot receive the step.")
        if row.invitation_id == invitation.id:
            return row
        row.invitation_id = invitation.id
        row.assigned_by_id = user.id
        _record(
            row,
            {
                "action": "invited",
                "actor": str(user.id),
                "invitation": str(invitation.id),
            },
        )
        from .notification_delivery import publish

        publish(
            db,
            row.account_id,
            f"plan-invite:{row.step_key}",
            "handoff",
            phase=f"step:{row.step_key}:{row.revision}",
            recipient=user.id,
            due=invitation.expires_at.astimezone(UTC).replace(tzinfo=None),
        )
        _audit(
            db,
            user,
            "plan_step_handed_off",
            row,
            {
                "from_owner": str(row.owner_id) if row.owner_id else None,
                "to_invitation": str(invitation.id),
            },
        )
    db.flush()
    return row


def skip(
    db: Session, user: models.User, key: str, *, revision: int, reason: str
) -> models.ConsolePlanStep:
    """Record why a step can wait. It never counts as verified.

    Args:
        db: Active session.
        user: The plan editor.
        key: Step key.
        revision: The revision the editor saw.
        reason: Free text; surrounding whitespace is trimmed.

    Returns:
        The updated row.

    Raises:
        StaleStepError: When the step changed since ``revision``.
        InvalidStepChangeError: On a blank or overlong reason.
    """
    text = reason.strip()
    if not text:
        raise InvalidStepChangeError("Enter a reason.")
    if len(text) > REASON_LIMIT:
        raise InvalidStepChangeError("Keep the reason under 1000 characters.")
    row = _locked(db, user.account_id, key, revision)
    row.skipped_reason = text
    row.skipped_by_id = user.id
    row.skipped_at = _now()
    _record(row, {"action": "skipped", "actor": str(user.id), "reason": text})
    _audit(db, user, "plan_step_skipped", row, {"reason": text})
    db.flush()
    return row


def restore(
    db: Session, user: models.User, key: str, *, revision: int
) -> models.ConsolePlanStep:
    """Undo a skip; the next read checks live evidence again.

    Args:
        db: Active session.
        user: The plan editor.
        key: Step key.
        revision: The revision the editor saw.

    Returns:
        The updated row.

    Raises:
        StaleStepError: When the step changed since ``revision``.
    """
    row = _locked(db, user.account_id, key, revision)
    if row.skipped_reason is None:
        return row
    row.skipped_reason = None
    row.skipped_by_id = None
    row.skipped_at = None
    _record(row, {"action": "restored", "actor": str(user.id)})
    _audit(db, user, "plan_step_restored", row)
    db.flush()
    return row


class NotYoursError(Exception):
    """Only the owner of a step another member gave them may hand it back."""


def hand_back(
    db: Session, user: models.User, key: str, *, revision: int, reason: str
) -> models.ConsolePlanStep:
    """Return one step to the member who gave it, with a reason.

    Allowed to the step's owner when another member gave it to them, it is
    not skipped and it did not just come back. It changes the owner and
    nothing else, and needs no plan-editor permission. The step goes to the
    giver when they are still an active member, otherwise to nobody.

    Args:
        db: Active session.
        user: The step's owner.
        key: Step key.
        revision: The revision the owner saw.
        reason: Free text; surrounding whitespace is trimmed.

    Returns:
        The updated row.

    Raises:
        NotYoursError: When the caller may not hand this step back.
        StaleStepError: When the step changed since ``revision``.
        InvalidStepChangeError: On a blank or overlong reason.
    """
    if key not in STEP_KEYS:
        raise InvalidStepChangeError("Unknown step")
    row = db.scalar(
        select(models.ConsolePlanStep)
        .where(
            models.ConsolePlanStep.account_id == user.account_id,
            models.ConsolePlanStep.step_key == key,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if row is None or not can_hand_back(row, user):
        raise NotYoursError("This step is no longer yours.")
    if row.revision != revision:
        raise StaleStepError(row)
    text = reason.strip()
    if not text:
        raise InvalidStepChangeError("Enter a reason.")
    if len(text) > REASON_LIMIT:
        raise InvalidStepChangeError("Keep the reason under 1000 characters.")
    giver = db.scalar(
        select(models.User).where(
            models.User.account_id == user.account_id,
            models.User.id == row.assigned_by_id,
            models.User.is_active.is_(True),
        )
    )
    previous = row.assigned_by_id
    row.owner_id = giver.id if giver is not None else None
    row.assigned_by_id = user.id
    _record(row, {"action": "handed_back", "actor": str(user.id), "reason": text})
    _audit(
        db,
        user,
        "plan_step_handed_back",
        row,
        {
            "from_owner": str(user.id),
            "to_owner": str(giver.id) if giver is not None else None,
            "giver": str(previous) if previous else None,
            "reason": text,
        },
    )
    db.flush()
    return row


def route_accepted_invitation(
    db: Session, invitation: models.UserInvitation, member: models.User
) -> list[models.ConsolePlanStep]:
    """Hand bound steps to the person who accepted, exactly once.

    Only the intended invitation moves a step, and only to a member of the
    same account. A second call finds nothing bound and changes nothing.

    Args:
        db: Active session.
        invitation: The accepted invitation.
        member: The membership created or joined by accepting.

    Returns:
        The steps that moved.
    """
    if (
        member.account_id != invitation.account_id
        or invitation.status != models.UserInvitationStatus.ACCEPTED
        or invitation.accepted_by != member.id
        or not member.is_active
    ):
        return []
    rows = db.scalars(
        select(models.ConsolePlanStep)
        .where(
            models.ConsolePlanStep.account_id == member.account_id,
            models.ConsolePlanStep.invitation_id == invitation.id,
        )
        .with_for_update()
    ).all()
    moved = []
    for row in rows:
        if not eligible(db, row.step_key, member):
            row.invitation_id = None
            _record(
                row, {"action": "insufficient_access", "invitation": str(invitation.id)}
            )
            from .notification_delivery import publish

            publish(
                db,
                row.account_id,
                f"plan-access:{row.step_key}",
                "handoff",
                phase=f"step:{row.step_key}:{row.revision}",
                recipient=row.assigned_by_id,
            )
            continue
        moved.append(row)
        row.owner_id = member.id
        row.invitation_id = None
        _record(
            row,
            {
                "action": "accepted",
                "actor": str(member.id),
                "invitation": str(invitation.id),
            },
        )
        from .notification_delivery import publish

        publish(
            db,
            row.account_id,
            f"assignment:{row.step_key}",
            "step",
            recipient=member.id,
            phase=f"step:{row.step_key}:{row.revision}",
        )
    db.flush()
    return moved


def owned_by(db: Session, user: models.User) -> list[str]:
    """Keys of the steps this member owns, in no particular order.

    Args:
        db: Active session.
        user: The member.

    Returns:
        Step keys.
    """
    step = models.ConsolePlanStep
    return list(
        db.scalars(
            select(step.step_key).where(
                step.account_id == user.account_id, step.owner_id == user.id
            )
        ).all()
    )


def plan_active(
    db: Session, account_id: UUID, rows: list[models.ConsoleOutcome]
) -> bool:
    """The team choice, or two choices in an account with other people.

    One person with two outcomes keeps two short lists: the six rollout steps
    are about bringing people in, so they wait until somebody asks for a team,
    joins, is invited or is handed a step.

    Args:
        db: Active session.
        account_id: The account.
        rows: The account's chosen outcomes.

    Returns:
        Whether the plan applies; stopped plans route nothing.
    """
    if any(row.choice == "team" for row in rows):
        return True
    return len(rows) > 1 and _shared_account(db, account_id)


def _shared_account(db: Session, account_id: UUID) -> bool:
    """Whether anyone besides one member is, or was asked to be, involved."""
    user, invite, step = (
        models.User,
        models.UserInvitation,
        models.ConsolePlanStep,
    )
    members = select(user.id).where(
        user.account_id == account_id, user.is_active.is_(True)
    )
    invited = select(invite.id).where(
        invite.account_id == account_id,
        invite.status == "pending",
        invite.expires_at > _now(),
    )
    handed = select(step.id).where(
        step.account_id == account_id, step.assigned_by_id.is_not(None)
    )
    return bool(
        db.scalar(
            select(or_(members.offset(1).exists(), invited.exists(), handed.exists()))
        )
    )


def assigned_to(db: Session, user: models.User) -> list[models.ConsolePlanStep]:
    """Steps someone else handed to this member and that are not skipped.

    Nothing is routed while the account has no plan, for example after it
    stopped tracking the team choice.

    Args:
        db: Active session.
        user: The member.

    Returns:
        Their assigned steps.
    """
    from preloop.models.crud import console_outcome

    chosen = console_outcome.list_outcomes(db, user.account_id)
    if not plan_active(db, user.account_id, chosen):
        return []
    step = models.ConsolePlanStep
    return list(
        db.scalars(
            select(step).where(
                step.account_id == user.account_id,
                step.owner_id == user.id,
                step.assigned_by_id.is_not(None),
                step.assigned_by_id != user.id,
                step.skipped_reason.is_(None),
            )
        ).all()
    )


ASSIGNMENTS = ("assigned", "accepted", "handed_back")


def last_assignment(row: models.ConsolePlanStep) -> dict[str, Any] | None:
    """The newest history entry that moved the step to its owner.

    Args:
        row: The stored step.

    Returns:
        The last ``assigned``, ``accepted`` or ``handed_back`` entry, if any.
    """
    for entry in reversed(row.history or []):
        if entry.get("action") in ASSIGNMENTS:
            return dict(entry)
    return None


def can_hand_back(row: models.ConsolePlanStep, user: models.User) -> bool:
    """Whether this owner may return the step to the member who gave it.

    A step that already came back cannot be bounced again: the editor hands
    it off instead.

    Args:
        row: The stored step.
        user: The caller.

    Returns:
        True when the caller owns a step another member gave them, it is
        not skipped, it is not waiting on an invitation the editor bound
        to it, and its last change was not a hand-back.
    """
    history = row.history or []
    return (
        row.owner_id == user.id
        and row.invitation_id is None
        and row.assigned_by_id is not None
        and row.assigned_by_id != user.id
        and row.skipped_reason is None
        and not (history and history[-1].get("action") == "handed_back")
    )


def failed_handoffs(
    db: Session, user: models.User
) -> list[tuple[models.ConsolePlanStep, models.UserInvitation, str]]:
    """Hand-offs this editor bound to an invitation that did not land.

    ``expired``: the bound invitation expired or was cancelled.
    ``access``: the invited person joined without the step's permission.

    Args:
        db: Active session.
        user: The editor who bound the invitation.

    Returns:
        ``(step, invitation, kind)`` tuples.
    """
    from preloop.models.crud import console_outcome

    chosen = console_outcome.list_outcomes(db, user.account_id)
    if not plan_active(db, user.account_id, chosen):
        return []
    step, invite = models.ConsolePlanStep, models.UserInvitation
    rows = db.scalars(
        select(step).where(
            step.account_id == user.account_id,
            step.assigned_by_id == user.id,
            step.skipped_reason.is_(None),
        )
    ).all()
    wanted: dict[UUID, tuple[models.ConsolePlanStep, str]] = {}
    for row in rows:
        last = (row.history or [{}])[-1]
        if row.invitation_id is not None:
            wanted[row.invitation_id] = (row, "expired")
        elif last.get("action") == "insufficient_access" and last.get("invitation"):
            wanted[UUID(last["invitation"])] = (row, "access")
    if not wanted:
        return []
    invitations = {
        row.id: row
        for row in db.scalars(
            select(invite).where(
                invite.account_id == user.account_id, invite.id.in_(list(wanted))
            )
        ).all()
    }
    found = []
    for ref, (row, kind) in wanted.items():
        invitation = invitations.get(ref)
        if invitation is None:
            continue
        if kind == "expired" and not (
            invitation.status == "cancelled"
            or (invitation.status == "pending" and invitation.is_expired)
            or invitation.status == "expired"
        ):
            continue
        found.append((row, invitation, kind))
    return found


def recipients(
    db: Session, account_id: UUID, stored: dict[str, models.ConsolePlanStep]
) -> tuple[dict[UUID, models.User], dict[UUID, models.UserInvitation]]:
    """Resolve plan references within the account, even after membership changes."""
    people = {
        member.id: member
        for member in db.scalars(
            named_users([account_id]).where(
                models.User.account_id == account_id,
                models.User.id.in_(
                    [
                        ref
                        for row in stored.values()
                        for ref in (
                            row.owner_id,
                            row.skipped_by_id,
                            row.assigned_by_id,
                        )
                        if ref is not None
                    ]
                ),
            )
        ).all()
    }
    invitations = {
        invite.id: invite
        for invite in db.scalars(
            select(models.UserInvitation).where(
                models.UserInvitation.account_id == account_id,
                models.UserInvitation.id.in_(
                    [row.invitation_id for row in stored.values() if row.invitation_id]
                ),
            )
        ).all()
    }
    return people, invitations


def find_people(
    db: Session, account_id: UUID, q: str, offset: int, limit: int
) -> list[models.User]:
    """Page active members of this account in stable name order."""
    query = named_users([account_id], search=q).where(models.User.is_active.is_(True))
    return list(db.scalars(query.offset(offset).limit(limit)))


def assign_recipient(
    db: Session,
    user: models.User,
    key: str,
    *,
    revision: int,
    owner_id: UUID | None,
    invitation_id: UUID | None,
) -> None:
    """Lock the recipient before the step, in the same order as redemption."""
    if (owner_id is None) == (invitation_id is None):
        raise InvalidStepChangeError("Choose one person or one invitation.")
    owner = None
    invite = None
    if owner_id is not None:
        owner = db.scalar(
            select(models.User)
            .where(
                models.User.account_id == user.account_id, models.User.id == owner_id
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    else:
        invite = db.scalar(
            select(models.UserInvitation)
            .where(
                models.UserInvitation.account_id == user.account_id,
                models.UserInvitation.id == invitation_id,
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    if owner is None and invite is None:
        raise InvalidStepChangeError("Choose someone in this account.")
    hand_off(db, user, key, revision=revision, owner=owner, invitation=invite)
