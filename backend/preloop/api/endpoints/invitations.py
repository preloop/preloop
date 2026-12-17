"""User invitation endpoints."""

import logging
from datetime import datetime, timezone
from typing import Any, Annotated, Optional
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from preloop.api.auth.identity import login_membership
from preloop.api.auth.jwt import get_current_active_user, get_password_hash
from preloop.schemas.invitation import (
    InvitationAccept,
    InvitationCreate,
    InvitationCreated,
    InvitationEmailDelivery,
    InvitationJoin,
    InvitationListResponse,
    InvitationPublicInfo,
    InvitationResponse,
    InvitationSsoAccept,
)
from preloop.utils.email import (
    EMAIL_NOT_CONFIGURED,
    EmailError,
    send_invitation_email,
)
from preloop.models.crud import (
    crud_account,
    crud_account_sso_connection,
    crud_account_verified_domain,
    crud_person,
    crud_user,
    crud_user_invitation,
)

from preloop.services.multiuser import email_exists
from preloop.models.db.session import get_db_session
from preloop.models import models
from preloop.plugins.base import get_plugin_manager

from preloop.utils.permissions import require_permission
from preloop.services import multiuser

from preloop.services.multiuser import membership_module
from preloop.services.multiuser import enforce_seat_available
from preloop.services.multiuser import (
    apply_invitation_roles,
    validate_invitation_roles,
)

User = models.User
UserInvitationStatus = models.UserInvitationStatus

logger = logging.getLogger(__name__)

router = APIRouter()
public_router = APIRouter()  # Public endpoints (no auth required)


def _deliver(**kwargs: Any) -> InvitationEmailDelivery:
    """Send an invitation email and report the outcome without raising.

    Args:
        **kwargs: Arguments for ``send_invitation_email``.

    Returns:
        The delivery outcome with configuration guidance or a bounded,
        redacted SMTP data rejection.
    """
    try:
        sent = send_invitation_email(**kwargs)
    except EmailError as error:
        return InvitationEmailDelivery(email_sent=False, email_error=error.reason)
    if not sent:
        return InvitationEmailDelivery(
            email_sent=False, email_error=EMAIL_NOT_CONFIGURED
        )
    return InvitationEmailDelivery()


@router.post(
    "/invitations",
    response_model=InvitationCreated,
    status_code=status.HTTP_201_CREATED,
)
@require_permission("invite_users")
def create_invitation(
    invitation_data: InvitationCreate,
    current_user: Annotated[User, Depends(get_current_active_user)],
    db: Session = Depends(get_db_session),
) -> Any:
    """Create a new user invitation.

    Args:
        invitation_data: Invitation data with email, optional role IDs, and optional team IDs
        current_user: Current authenticated user
        db: Database session

    Returns:
        InvitationResponse: Created invitation data

    Raises:
        HTTPException: If user already exists, invitation already pending, or
            the account has no seat left on its plan (402).
    """
    try:
        return issue_invitation(db, current_user, invitation_data)
    except HTTPException as exc:
        detail = exc.detail
        if exc.status_code != 402 or not isinstance(detail, dict):
            raise
        # The next billing tier after Free still has just one seat.
        seat = detail.get("code") == "seat_limit_reached"
        roles = (
            detail.get("code") == "upgrade_required"
            and detail.get("feature") == "rbac"
            and multiuser.access_control() is not None
        )
        if not (roles or (seat and detail.get("plan_id") in ("free", "pro"))):
            raise
        raise HTTPException(
            status_code=402,
            detail={
                **detail,
                "required_plan": "team",
                "upgrade_plan_id": "team",
                "message": "Inviting teammates needs the Team plan",
            },
        ) from exc


def issue_invitation(
    db: Session,
    current_user: User,
    invitation_data: InvitationCreate,
    *,
    connection_id: UUID | None = None,
) -> InvitationCreated:
    """Reserve a seat and send its ordinary invitation after the transaction commits."""
    from preloop.models.crud.billing import billing

    billing.lock_account(db, str(current_user.account_id))
    # Seat cap: a pending invitation is a claim on a seat, so this is checked
    # before the row is written (and again on accept, since the cap can move
    # in between). No-ops without the billing plugin.
    enforce_seat_available(
        db, current_user.account_id, invitation_email=invitation_data.email
    )

    # Check if user with this email already exists in the account. Scoped
    # so a shared address in another account can still be invited here.
    if email_exists(
        db=db, email=invitation_data.email, account_id=current_user.account_id
    ):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="User with this email already exists in the account",
        )

    # Check if there's already a pending invitation
    pending_invitation = crud_user_invitation.get_by_email(
        db=db, email=invitation_data.email, account_id=current_user.account_id
    )
    if pending_invitation:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="A pending invitation already exists for this email",
        )

    # Roles are an access control overlay; core rejects them with 402.
    validated_role_ids = [
        str(role_id)
        for role_id in validate_invitation_roles(
            db, current_user, invitation_data.role_ids
        )
    ]

    # Validate that all team_ids belong to the current account
    # Security: Prevent cross-account team assignment
    validated_team_ids = []
    if invitation_data.team_ids:
        from preloop.models.crud import crud_team

        for team_id in invitation_data.team_ids:
            team = crud_team.get(db=db, id=team_id, account_id=current_user.account_id)
            if not team:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail=f"Team {team_id} does not exist or does not belong to your account",
                )
            validated_team_ids.append(str(team_id))

    # Convert role_ids list to comma-separated string
    role_ids_str = ",".join(validated_role_ids) if validated_role_ids else None

    # Convert team_ids list to comma-separated string
    team_ids_str = ",".join(validated_team_ids) if validated_team_ids else None

    # Create invitation
    invitation_dict = {
        "account_id": current_user.account_id,
        "email": invitation_data.email,
        "invited_by": current_user.id,
        "role_ids": role_ids_str,
        "team_ids": team_ids_str,
    }

    if connection_id is not None:
        invitation_dict["claude_org_connection_id"] = connection_id
    invitation = crud_user_invitation.create(
        db=db, obj_in=invitation_dict, commit=False
    )
    if connection_id is not None:
        from preloop.models.crud import crud_audit_log

        crud_audit_log.log_action(
            db,
            account_id=current_user.account_id,
            user_id=current_user.id,
            action="claude_org_seat_invited",
            resource_type="user_invitation",
            resource_id=str(invitation.id),
            status="success",
            details={
                "connection_id": str(connection_id),
                "role_ids": validated_role_ids,
            },
            commit=False,
        )
    db.commit()
    db.refresh(invitation)

    logger.info(
        f"Invitation created for {invitation_data.email} by {current_user.username}"
    )

    # Send invitation email
    account = crud_account.get(db, id=current_user.account_id)
    if account:
        # Get role names (already validated above, but double-check for email)
        role_names = []
        if invitation.role_ids and multiuser.access_control() is not None:
            from preloop.models.crud import crud_role

            role_ids = [
                UUID(rid.strip())
                for rid in invitation.role_ids.split(",")
                if rid.strip()
            ]
            for role_id in role_ids:
                # Try account-specific role first, then system role
                role = crud_role.get(
                    db=db, id=role_id, account_id=current_user.account_id
                )
                if not role:
                    # Check for system role
                    role = crud_role.get(db=db, id=role_id)
                    if role and role.account_id is not None:
                        # Skip roles from other accounts (shouldn't happen due to validation above)
                        logger.warning(
                            f"Skipping role {role_id} in invitation email - belongs to different account"
                        )
                        continue
                if role:
                    role_names.append(role.name)

        # Get team names (already validated above, but double-check for email)
        team_names = []
        if invitation.team_ids:
            from preloop.models.crud import crud_team

            team_ids = [
                UUID(tid.strip())
                for tid in invitation.team_ids.split(",")
                if tid.strip()
            ]
            for team_id in team_ids:
                # Validate team belongs to the same account
                team = crud_team.get(
                    db=db, id=team_id, account_id=current_user.account_id
                )
                if not team:
                    # Shouldn't happen due to validation above
                    logger.warning(
                        f"Skipping team {team_id} in invitation email - not found or belongs to different account"
                    )
                    continue
                team_names.append(team.name)

        delivery = _deliver(
            user_email=invitation.email,
            token=invitation.token,
            organization_name=account.organization_name or "your organization",
            invited_by=current_user.email or current_user.username,
            role_names=role_names if role_names else None,
            team_names=team_names if team_names else None,
        )
    else:
        logger.warning(
            f"Could not send invitation email: account {current_user.account_id} not found"
        )
        delivery = InvitationEmailDelivery(
            email_sent=False,
            email_error="The account for this invitation was not found.",
        )

    return InvitationCreated(
        **InvitationResponse.model_validate(invitation).model_dump(),
        **delivery.model_dump(),
    )


@router.get("/invitations", response_model=InvitationListResponse)
@require_permission("view_users")
def list_invitations(
    current_user: Annotated[User, Depends(get_current_active_user)],
    db: Session = Depends(get_db_session),
    skip: int = 0,
    limit: int = 100,
    status_filter: Optional[str] = None,
) -> Any:
    """List all invitations in the current account.

    Args:
        current_user: Current authenticated user
        db: Database session
        skip: Number of records to skip
        limit: Maximum number of records to return
        status_filter: Optional status filter (pending, accepted, expired, cancelled)

    Returns:
        InvitationListResponse: Paginated list of invitations
    """
    invitations = crud_user_invitation.get_by_account(
        db,
        account_id=current_user.account_id,
        status=status_filter,
        skip=skip,
        limit=limit,
    )
    total = crud_user_invitation.count_by_account(
        db, account_id=current_user.account_id, status=status_filter
    )

    return InvitationListResponse(
        invitations=[InvitationResponse.model_validate(inv) for inv in invitations],
        total=total,
        skip=skip,
        limit=limit,
    )


@router.get("/invitations/{invitation_id}", response_model=InvitationResponse)
@require_permission("view_users")
def get_invitation(
    invitation_id: UUID,
    current_user: Annotated[User, Depends(get_current_active_user)],
    db: Session = Depends(get_db_session),
) -> Any:
    """Get a specific invitation by ID.

    Args:
        invitation_id: Invitation ID to retrieve
        current_user: Current authenticated user
        db: Database session

    Returns:
        InvitationResponse: Invitation data

    Raises:
        HTTPException: If invitation not found or not in same account
    """
    invitation = crud_user_invitation.get(db=db, id=invitation_id)

    if not invitation:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Invitation not found",
        )

    # Verify invitation is in the same account
    if invitation.account_id != current_user.account_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Cannot access invitation from different account",
        )

    return InvitationResponse.model_validate(invitation)


@router.delete("/invitations/{invitation_id}", status_code=status.HTTP_204_NO_CONTENT)
@require_permission("invite_users")
def cancel_invitation(
    invitation_id: UUID,
    current_user: Annotated[User, Depends(get_current_active_user)],
    db: Session = Depends(get_db_session),
) -> None:
    """Cancel a pending invitation.

    Args:
        invitation_id: Invitation ID to cancel
        current_user: Current authenticated user
        db: Database session

    Raises:
        HTTPException: If invitation not found, not in same account, or already accepted
    """
    invitation = crud_user_invitation.get(db=db, id=invitation_id)

    if not invitation:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Invitation not found",
        )

    # Verify invitation is in the same account
    if invitation.account_id != current_user.account_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Cannot cancel invitation from different account",
        )

    # Check if invitation is already accepted
    if invitation.status == UserInvitationStatus.ACCEPTED:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Cannot cancel an accepted invitation",
        )

    # Cancel the invitation
    crud_user_invitation.cancel(db=db, invitation_id=invitation_id)
    db.commit()

    logger.info(f"Invitation {invitation_id} cancelled by {current_user.username}")


@router.post(
    "/invitations/{invitation_id}/resend", response_model=InvitationEmailDelivery
)
@require_permission("invite_users")
def resend_invitation(
    invitation_id: UUID,
    current_user: Annotated[User, Depends(get_current_active_user)],
    db: Session = Depends(get_db_session),
) -> InvitationEmailDelivery:
    """Resend an invitation email and report whether it reached the mail server.

    Args:
        invitation_id: Invitation ID to resend
        current_user: Current authenticated user
        db: Database session

    Returns:
        Whether the email reached the mail server, and why not.

    Raises:
        HTTPException: If invitation not found, not in same account, or not pending
    """
    invitation = crud_user_invitation.get(db=db, id=invitation_id)

    if not invitation:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Invitation not found",
        )

    # Verify invitation is in the same account
    if invitation.account_id != current_user.account_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Cannot resend invitation from different account",
        )

    # Check if invitation is pending
    if invitation.status != UserInvitationStatus.PENDING:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Cannot resend invitation with status: {invitation.status}",
        )

    # Check if invitation is expired
    if invitation.expires_at < datetime.now(timezone.utc):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Cannot resend expired invitation. Please create a new one.",
        )

    logger.info(f"Invitation {invitation_id} resent by {current_user.username}")

    # Send invitation email
    account = crud_account.get(db, id=current_user.account_id)
    if account:
        # Get role names (with account validation for defense in depth)
        role_names = []
        if invitation.role_ids and multiuser.access_control() is not None:
            from preloop.models.crud import crud_role

            role_ids = [
                UUID(rid.strip())
                for rid in invitation.role_ids.split(",")
                if rid.strip()
            ]
            for role_id in role_ids:
                # Try account-specific role first, then system role
                role = crud_role.get(
                    db=db, id=role_id, account_id=current_user.account_id
                )
                if not role:
                    # Check for system role
                    role = crud_role.get(db=db, id=role_id)
                    if role and role.account_id is not None:
                        # Skip roles from other accounts
                        logger.warning(
                            f"Skipping role {role_id} in invitation {invitation_id} - belongs to different account"
                        )
                        continue
                if role:
                    role_names.append(role.name)

        # Get team names (with account validation for defense in depth)
        team_names = []
        if invitation.team_ids:
            from preloop.models.crud import crud_team

            team_ids = [
                UUID(tid.strip())
                for tid in invitation.team_ids.split(",")
                if tid.strip()
            ]
            for team_id in team_ids:
                # Validate team belongs to the same account
                team = crud_team.get(
                    db=db, id=team_id, account_id=current_user.account_id
                )
                if not team:
                    logger.warning(
                        f"Skipping team {team_id} in invitation {invitation_id} - not found or belongs to different account"
                    )
                    continue
                team_names.append(team.name)

        delivery = _deliver(
            user_email=invitation.email,
            token=invitation.token,
            organization_name=account.organization_name or "your organization",
            invited_by=current_user.email or current_user.username,
            role_names=role_names if role_names else None,
            team_names=team_names if team_names else None,
        )
    else:
        logger.warning(
            f"Could not send invitation email: account {current_user.account_id} not found"
        )
        delivery = InvitationEmailDelivery(
            email_sent=False,
            email_error="The account for this invitation was not found.",
        )
    return delivery


def _sso_available(db: Session, invitation: models.UserInvitation) -> bool:
    """Check that the invitation's own account can route this email to SSO."""
    features = get_plugin_manager().get_enabled_features()["features"]
    if features.get("enterprise_sso") is not True:
        return False

    domain = invitation.email.rpartition("@")[2]
    claim = crud_account_verified_domain.get_verified(db, domain=domain)
    if not claim or claim.account_id != invitation.account_id:
        return False
    return any(
        connection.enabled and connection.protocol in ("oidc", "saml")
        for connection in crud_account_sso_connection.list_for_account(
            db, account_id=invitation.account_id
        )
    )


@public_router.get("/invitations/public/{token}", response_model=InvitationPublicInfo)
def get_invitation_info(
    token: str,
    db: Session = Depends(get_db_session),
) -> Any:
    """Get public information about an invitation (for the accept page).

    This endpoint is public and doesn't require authentication.

    Args:
        token: Invitation token
        db: Database session

    Returns:
        InvitationPublicInfo: Public invitation information
    """
    invitation = crud_user_invitation.get_by_token(db=db, token=token)

    if not invitation:
        return InvitationPublicInfo(
            email=None,
            organization_name=None,
            expires_at=datetime.now(timezone.utc),
            is_valid=False,
            error_message="Invalid invitation token",
        )

    # Check if invitation is expired
    if invitation.expires_at < datetime.now(timezone.utc):
        return InvitationPublicInfo(
            email=invitation.email,
            organization_name=None,
            expires_at=invitation.expires_at,
            is_valid=False,
            error_message="This invitation has expired",
        )

    # Check if invitation is already accepted
    if invitation.status == UserInvitationStatus.ACCEPTED:
        return InvitationPublicInfo(
            email=invitation.email,
            organization_name=None,
            expires_at=invitation.expires_at,
            is_valid=False,
            error_message="This invitation has already been accepted",
        )

    # Check if invitation is cancelled
    if invitation.status == UserInvitationStatus.CANCELLED:
        return InvitationPublicInfo(
            email=invitation.email,
            organization_name=None,
            expires_at=invitation.expires_at,
            is_valid=False,
            error_message="This invitation has been cancelled",
        )

    # Get account info for organization name
    account = crud_account.get(db=db, id=invitation.account_id)

    # Get role names
    role_names = []
    if invitation.role_ids and multiuser.access_control() is not None:
        from preloop.models.crud import crud_role

        role_ids = [
            UUID(rid.strip()) for rid in invitation.role_ids.split(",") if rid.strip()
        ]
        for role_id in role_ids:
            role = crud_role.get(db=db, id=role_id, account_id=invitation.account_id)
            if not role:
                role = crud_role.get(db=db, id=role_id)
                if role and role.account_id is not None:
                    role = None
            if role:
                role_names.append(role.name)

    # Get team names
    team_names = []
    if invitation.team_ids:
        from preloop.models.crud import crud_team

        team_ids = [
            UUID(tid.strip()) for tid in invitation.team_ids.split(",") if tid.strip()
        ]
        for team_id in team_ids:
            team = crud_team.get(db=db, id=team_id, account_id=invitation.account_id)
            if team:
                team_names.append(team.name)

    return InvitationPublicInfo(
        email=invitation.email,
        organization_name=account.organization_name if account else None,
        expires_at=invitation.expires_at,
        is_valid=True,
        existing_account=membership_module() is not None
        and any(
            person.email_verified_at is not None
            and login_membership(db, person) is not None
            for person in crud_person.list_by_email(db, email=invitation.email)
        ),
        sso_available=_sso_available(db, invitation),
        role_names=role_names,
        team_names=team_names,
    )


# Public endpoint (no authentication required)
@public_router.post("/invitations/accept", status_code=status.HTTP_201_CREATED)
def accept_invitation(
    accept_data: InvitationAccept,
    db: Session = Depends(get_db_session),
) -> Any:
    """Accept an invitation and create a new user account.

    This endpoint is public and doesn't require authentication.

    Args:
        accept_data: Invitation acceptance data (token, username, password, full_name)
        db: Database session

    Returns:
        dict: Success message with user ID

    Raises:
        HTTPException: If invitation invalid, expired, or username already exists
    """
    return _accept_invitation(db, accept_data.token, accept_data)


@public_router.post("/invitations/accept/sso", status_code=status.HTTP_201_CREATED)
def accept_sso_invitation(
    accept_data: InvitationSsoAccept,
    db: Session = Depends(get_db_session),
) -> dict[str, Any]:
    """Join without adding a password. SSO sign-in is a separate step."""
    return _accept_invitation(db, accept_data.token, None)


@router.post("/invitations/accept/existing", status_code=status.HTTP_201_CREATED)
def join_with_existing_account(
    invitation: InvitationJoin,
    current_user: Annotated[User, Depends(get_current_active_user)],
    db: Session = Depends(get_db_session),
) -> dict[str, Any]:
    """Join as the signed-in person without creating another login.

    Args:
        invitation: Token received by the invited address.
        current_user: Authenticated membership in the original workspace.
        db: Request database session.

    Returns:
        The new membership and the workspace to switch to.

    Raises:
        HTTPException: The invitation is invalid or belongs to another person.
    """
    return _accept_invitation(db, invitation.token, None, current_user=current_user)


def _accept_invitation(
    db: Session,
    token: str,
    credentials: InvitationAccept | None,
    *,
    current_user: User | None = None,
) -> dict[str, Any]:
    """Redeem inbox proof once, applying the same seats, roles and teams for SSO."""
    invitation = crud_user_invitation.get_by_token(db=db, token=token)

    if not invitation:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Invalid invitation token",
        )

    # Validate invitation
    # Check if invitation is expired
    if invitation.expires_at < datetime.now(timezone.utc):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="This invitation has expired",
        )

    # Check if invitation is not pending
    if invitation.status != UserInvitationStatus.PENDING:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"This invitation has status: {invitation.status}",
        )

    if current_user is not None:
        # A membership needs a distinct internal name. Login stays on the Person.
        username = f"member-{uuid4().hex}"
        source = current_user.user_source
    elif credentials is not None:
        username = credentials.username
        source = "local"
        if crud_user.get_by_username(db=db, username=username):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Username already exists",
            )
    else:
        if not _sso_available(db, invitation):
            raise HTTPException(status_code=400, detail="Single sign-on is unavailable")
        username = f"sso-{uuid4().hex}"
        source = "sso"

    # Seat cap, re-checked at accept time: the cap can be hit between send and
    # accept (plan downgrade, other invites accepted first). This invitation
    # is itself pending and therefore already counted, so the seat it holds is
    # not double-charged against the cap.
    enforce_seat_available(
        db, invitation.account_id, additional_seats=0, include_details=False
    )

    # An address that already belongs to a verified person gets a membership
    # row of that person, without credentials of its own: the person signs in
    # with the credentials they have and switches accounts. The token proves
    # the inbox, as a password reset link would.
    membership = membership_module()
    person = (
        membership.link_invited_person(db, invitation.email, invitation.account_id)
        if membership is not None
        else None
    )

    if current_user is not None and (
        person is None or person.id != current_user.person_id
    ):
        raise HTTPException(
            status_code=403, detail="Sign in with the invited email address."
        )

    if person is not None and (
        person.identity_status == "quarantined"
        or not person.username
        or not person.email
    ):
        raise HTTPException(
            status_code=409,
            detail="Identity is unavailable; contact a platform administrator",
        )

    user_dict = {
        "account_id": invitation.account_id,
        "username": username,
        "email": invitation.email,
        "email_verified": True,  # Email is verified through invitation
        "full_name": credentials.full_name if credentials else None,
        "hashed_password": (
            get_password_hash(credentials.password)
            if person is None and credentials is not None
            else None
        ),
        "is_active": True,
        "user_source": source,
        # Accepting an invitation is joining an account somebody else already
        # chose a plan for. Stamping it here keeps the first-login plan choice
        # off a colleague's first console visit, and stops their console
        # asking the billing plugin about it on every page load thereafter.
        "plan_choice_made_at": datetime.now(timezone.utc),
    }

    if person is not None:
        user_dict["person_id"] = person.id

    from preloop.models.crud.billing import billing as crud_billing

    try:
        user = crud_billing.accept_invitation(db, invitation.id, user_dict)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    # Stored roles are granted by the access control overlay, if any.
    apply_invitation_roles(db, user, invitation)

    # Assign teams if specified (with strict account validation)
    # Security: Prevent cross-account team assignment during invitation acceptance
    if invitation.team_ids:
        from preloop.models.crud import crud_team

        team_ids = [
            UUID(tid.strip()) for tid in invitation.team_ids.split(",") if tid.strip()
        ]
        for team_id in team_ids:
            # Validate team belongs to the invitation's account
            team = crud_team.get(db=db, id=team_id, account_id=invitation.account_id)
            if not team:
                # Team doesn't exist or belongs to a different account - skip it
                logger.error(
                    f"Security: Skipping team {team_id} during invitation acceptance - "
                    f"not found or belongs to different account. Invitation ID: {invitation.id}"
                )
                continue

            crud_team.add_member(
                db=db,
                team_id=team_id,
                user_id=user.id,
                role="member",
                added_by=invitation.invited_by,
            )

    db.commit()
    db.refresh(user)

    profile = crud_person.profile_for_membership(db, membership_id=user.id)
    logger.info(
        f"User {profile.username} created by accepting invitation {invitation.id}"
    )

    # Update Stripe subscription quantity to reflect new user count
    try:
        from preloop.services.multiuser import sync_subscription_quantity

        sync_subscription_quantity(db, str(invitation.account_id))
    except Exception as e:
        logger.warning(
            f"Failed to update Stripe subscription quantity: {type(e).__name__}"
        )
        # Don't fail user creation if billing update fails

    # Notify admins about new user joining organization
    try:
        from preloop.services.account_setup_service import (
            notify_admins_user_joined_organization,
        )

        # Get account for organization name
        account = crud_account.get(db=db, id=invitation.account_id)
        org_name = account.organization_name if account else None

        # Get inviter info
        inviter = crud_user.get(db=db, id=invitation.invited_by)
        invited_by_str = inviter.email if inviter else str(invitation.invited_by)

        notify_admins_user_joined_organization(
            username=profile.username,
            email=profile.email,
            organization_name=org_name,
            account_id=invitation.account_id,
            invited_by=invited_by_str,
        )
    except Exception as e:
        logger.warning(f"Failed to notify admins about new user: {type(e).__name__}")
        # Don't fail user creation if notification fails

    if current_user is not None:
        return {"user_id": str(user.id), "account_id": str(invitation.account_id)}
    if person is not None:
        return {
            "message": (
                "You joined the account. Sign in with your existing Preloop "
                "credentials and switch to it."
            ),
            "user_id": str(user.id),
            "username": profile.username,
            "person_id": str(profile.person_id),
            "identity_status": profile.identity_status,
            "linked": True,
        }
    return {
        "message": "Account created successfully",
        "user_id": str(user.id),
        "username": profile.username,
        "person_id": str(profile.person_id),
        "identity_status": profile.identity_status,
    }
