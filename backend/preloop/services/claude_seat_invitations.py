"""Issue invitations only for eligible seats observed on this connection."""

import logging
from datetime import UTC, datetime, timedelta
from uuid import UUID

from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import (
    claude_org_seat,
    crud_account_verified_domain,
    crud_gateway_subject,
    crud_user,
)
from preloop.models.crud.billing import billing
from preloop.models.models.person import normalize_email
from preloop.schemas.invitation import InvitationCreate, InvitationEmailDelivery
from preloop.services.multiuser import validate_invitation_roles
from preloop.utils.permissions import user_holds_permission

logger = logging.getLogger(__name__)
INVITATIONS_PER_HOUR = 10


def validate_inviter(db: Session, actor: models.User, role_id: UUID | None) -> None:
    """Check that the admin may issue invitations and grant the chosen role."""
    from preloop.plugins.account_hooks import AuthorizationContext, authorize

    decision = authorize(
        AuthorizationContext(account_id=actor.account_id, db=db, user=actor),
        "invite_users",
    )
    if (
        not decision.allowed
        or not actor.is_active
        or not user_holds_permission(db, actor, "invite_users")
    ):
        raise HTTPException(403, "Permission to invite users is required")
    validate_invitation_roles(db, actor, [role_id] if role_id else [])


def _prepare_invitation(
    db: Session,
    connection: models.ClaudeOrgConnection,
    email: str,
    *,
    actor: models.User | None = None,
) -> tuple[models.User, InvitationCreate]:
    """Validate the observed seat, inviter, role and hourly invitation allowance."""
    from preloop.api.auth.router import _is_account_admin

    if not connection.enabled:
        raise HTTPException(409, "This connection is disabled")
    if actor is None:
        if not connection.auto_invite or not connection.seat_inviter_id:
            raise HTTPException(409, "Automatic invitations are disabled")
        actor = crud_user.get(db, id=connection.seat_inviter_id)
    if (
        actor is None
        or actor.account_id != connection.account_id
        or not _is_account_admin(db, actor)
    ):
        raise HTTPException(403, "An account admin is required")
    validate_inviter(db, actor, connection.seat_invitation_role_id)
    seats = claude_org_seat.observed_seats(db, connection, email)
    if not seats:
        raise HTTPException(404, "Seat not observed on this connection")
    if not seats[0]["verified"] and not connection.invite_claimed:
        raise HTTPException(
            409, "Verify this seat or enable invitations for claimed seats"
        )
    verified = {
        row.domain
        for row in crud_account_verified_domain.list_for_account(
            db, account_id=connection.account_id
        )
        if row.verified_at
    }
    fallback = connection.seat_invitation_domains
    if fallback is None:
        fallback = connection.allowed_email_domains
    if email.rpartition("@")[2] not in (verified or set(fallback)):
        raise HTTPException(403, "The seat needs a verified or allowed email domain")
    if (
        crud_gateway_subject.find_member_by_email(
            db, account_id=connection.account_id, email=email
        )
        is not None
    ):
        raise HTTPException(409, "This seat already belongs to an account member")
    if claude_org_seat.already_invited(db, connection.account_id, email):
        raise HTTPException(409, "This seat has already been invited")
    since = datetime.now(UTC) - timedelta(hours=1)
    if (
        claude_org_seat.invitations_since(db, connection.id, since)
        >= INVITATIONS_PER_HOUR
    ):
        raise HTTPException(429, "Hourly seat invitation limit reached")
    role = connection.seat_invitation_role_id
    try:
        data = InvitationCreate(email=email, role_ids=[role] if role else [])
    except ValidationError:
        raise HTTPException(422, "Seat email is invalid") from None
    if len(data.email) > 255:
        raise HTTPException(422, "Seat email is too long")
    return actor, data


def invite_seat(
    db: Session,
    connection: models.ClaudeOrgConnection,
    email: str,
    *,
    actor: models.User | None = None,
    seat_confirmation: str | None = None,
) -> InvitationEmailDelivery:
    """Skip ineligible seats before locking, then validate against concurrent writes."""
    from preloop.api.endpoints.invitations import issue_invitation

    email = normalize_email(email)
    _prepare_invitation(db, connection, email, actor=actor)
    billing.lock_account(db, str(connection.account_id))
    db.refresh(connection)
    inviter, data = _prepare_invitation(db, connection, email, actor=actor)
    if actor is not None:
        data.seat_confirmation = seat_confirmation
    created = issue_invitation(db, inviter, data, connection_id=connection.id)
    return InvitationEmailDelivery(
        email_sent=created.email_sent, email_error=created.email_error
    )


def maybe_invite(
    db: Session, connection: models.ClaudeOrgConnection, email: str
) -> None:
    """An invitation refusal never fails a device claim or a routed request."""
    if not connection.auto_invite or claude_org_seat.already_invited(
        db, connection.account_id, normalize_email(email)
    ):
        return
    try:
        outcome = invite_seat(db, connection, email)
        if not outcome.email_sent:
            logger.warning(
                "Claude seat invitation email was not delivered for connection %s",
                connection.id,
            )
    except HTTPException as error:
        db.rollback()
        logger.debug("Claude seat invitation skipped (%s)", error.status_code)
