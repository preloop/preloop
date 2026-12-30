"""User invitation endpoints."""

import logging
from datetime import datetime, timezone
from typing import Annotated, Any, Optional
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from sqlalchemy.orm import Session

from preloop.api.auth.identity import login_membership
from preloop.api.auth.jwt import get_current_active_user, get_password_hash
from preloop.api.endpoints import console_rules
from preloop.models import models
from preloop.models.crud import (
    agent_access,
    crud_account,
    crud_account_sso_connection,
    crud_account_verified_domain,
    crud_approval_workflow,
    crud_audit_log,
    crud_person,
    crud_team,
    crud_user,
    crud_user_invitation,
    tool_sets,
)
from preloop.models.crud.user_invitation import split_ids
from preloop.models.crud import console_plan as crud_console_plan
from preloop.models.db.session import get_db_session
from preloop.plugins.account_hooks import AuthorizationContext, authorize
from preloop.plugins.base import get_plugin_manager
from preloop.schemas.invitation import (
    InvitationAccept,
    InvitationCreate,
    InvitationCreated,
    InvitationEmailDelivery,
    InvitationJoin,
    InvitationLink,
    InvitationListResponse,
    InvitationPublicInfo,
    InvitationResendResult,
    InvitationResponse,
    InvitationSsoAccept,
    ReviewedInvitationCreate,
    ReviewedInvitationCreated,
)
from preloop.services import key_reveal, multiuser
from preloop.services.multiuser import (
    InvitationScopeUnavailableError,
    apply_invitation_roles,
    email_exists,
    enforce_seat_available,
    membership_module,
    validate_invitation_roles,
)
from preloop.utils.audit import log_config_change
from preloop.utils.email import (
    EMAIL_NOT_CONFIGURED,
    EmailError,
    email_is_configured,
    invitation_link,
    send_invitation_email,
)
from preloop.utils.permissions import require_permission

User = models.User
UserInvitationStatus = models.UserInvitationStatus

logger = logging.getLogger(__name__)

router = APIRouter()
public_router = APIRouter()  # Public endpoints (no auth required)

LINK_SHOWN = "invitation_link_shown"
STALE_SCOPE = "The access in this invitation changed; ask for a new invitation"


ConflictDetail = Annotated[
    bool,
    Query(
        description=(
            "Answer a finished invitation with 409 and a structured detail "
            "(code, status, accepted_user_id). Without it the endpoint keeps "
            "its original 400 with a text detail."
        ),
    ),
]


def _not_pending(
    invitation: models.UserInvitation, action: str, structured: bool = False
) -> HTTPException:
    """Build the refusal for acting on an invitation that is no longer pending.

    Existing callers get the original 400 with a text detail that names the
    status. Callers that opt in with ``conflict_detail=true`` get a 409 whose
    detail also carries the member an accepted invitation created, so the
    console can open that person.

    Args:
        invitation: The invitation in its current state.
        action: The refused action, such as ``cancel`` or ``resend``.
        structured: Whether the caller asked for the structured conflict.

    Returns:
        The exception to raise.
    """
    accepted = invitation.status == UserInvitationStatus.ACCEPTED
    text = (
        f"Cannot {action} an accepted invitation"
        if accepted
        else f"Cannot {action} invitation with status: {invitation.status}"
    )
    if not structured:
        return HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=text)
    detail: dict[str, Any] = {
        "code": "invitation_not_pending",
        "status": invitation.status,
        "message": text,
    }
    if accepted:
        detail["accepted_user_id"] = (
            str(invitation.accepted_by) if invitation.accepted_by else None
        )
    return HTTPException(status_code=status.HTTP_409_CONFLICT, detail=detail)


def _stale() -> HTTPException:
    """Report that the reviewed scope no longer matches the database."""
    return HTTPException(
        status_code=status.HTTP_409_CONFLICT,
        detail={"code": "invitation_scope_stale", "message": STALE_SCOPE},
    )


def _invitation_view(
    db: Session, invitation: models.UserInvitation
) -> InvitationResponse:
    """Serialize an invitation with labels for its planned scope.

    Args:
        db: Database session.
        invitation: Invitation to describe.

    Returns:
        The response with team, set and workflow names resolved within the
        invitation's own account. Missing references are left unnamed.
    """
    view = InvitationResponse.model_validate(invitation)
    for team_id in split_ids(invitation.team_ids):
        team = crud_team.get(db=db, id=team_id, account_id=str(invitation.account_id))
        if team:
            view.team_names.append(team.name)
    if invitation.tool_set_id:
        row = tool_sets.get_set(db, invitation.account_id, invitation.tool_set_id)
        view.tool_set_name = row.name if row else None
    if invitation.workflow_id:
        workflow = crud_approval_workflow.get(
            db, id=invitation.workflow_id, account_id=str(invitation.account_id)
        )
        view.workflow_name = workflow.name if workflow else None
    return view


def _no_tools_set(db: Session, current_user: User) -> models.ToolSet:
    """Return the account's empty deny-all set, creating it when absent.

    Args:
        db: Database session; a new set is flushed, not committed.
        current_user: Administrator issuing the invitation.

    Returns:
        A set with no members, no rules and no built-in tools.
    """
    return tool_sets.protected_empty(db, current_user)


def _unique_role_ids(role_ids: list[UUID]) -> list[str]:
    """Keep the first occurrence of each role, matching the scope digest's set."""
    return [str(role_id) for role_id in dict.fromkeys(role_ids)]


def _plan_exact_scope(
    db: Session,
    current_user: User,
    invitation_data: InvitationCreate,
    role_ids: list[UUID],
    team_ids: list[UUID],
) -> dict[str, Any]:
    """Validate the reviewed set and workflow and hash the whole scope.

    Args:
        db: Database session.
        current_user: Inviter; must be allowed to assign tool sets.
        invitation_data: Request body.
        role_ids: Roles already validated for the account.
        team_ids: Teams already validated for the account.

    Returns:
        Column values for ``tool_set_id``, ``workflow_id`` and
        ``scope_digest``, or an empty dict for a legacy invitation.

    Raises:
        HTTPException: 422 for inconsistent choices, 403 without authority
            to assign access, 404 for unavailable scope references.
    """
    data = invitation_data
    if data.tool_set_id is None and not data.no_tools:
        if data.workflow_id is not None:
            raise HTTPException(
                status_code=422,
                detail="workflow_id requires tool_set_id or no_tools",
            )
        return {}
    if data.tool_set_id is not None and data.no_tools:
        raise HTTPException(
            status_code=422, detail="Choose either tool_set_id or no_tools"
        )
    if not tool_sets.can_manage(db, current_user):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Account administrator required to assign access",
        )
    if data.tool_set_id is not None:
        row = tool_sets.get_set(db, current_user.account_id, data.tool_set_id)
        if row is None:
            raise HTTPException(status_code=404, detail="Tool set not found")
        if agent_access.private_owner(db, current_user.account_id, row.id):
            raise HTTPException(
                status_code=422,
                detail="This tool selection belongs to one agent. Choose another tool set.",
            )
    else:
        row = _no_tools_set(db, current_user)
    if data.workflow_id is not None:
        workflow = crud_approval_workflow.get(
            db, id=data.workflow_id, account_id=str(current_user.account_id)
        )
        if workflow is None:
            raise HTTPException(status_code=404, detail="Approval route not found")
    try:
        digest = crud_user_invitation.scope_digest(
            db,
            account_id=current_user.account_id,
            role_ids=role_ids,
            team_ids=team_ids,
            tool_set_id=row.id,
            workflow_id=data.workflow_id,
            lock=True,
        )
    except LookupError as exc:
        raise HTTPException(404, "Invitation access unavailable") from exc
    return {
        "tool_set_id": row.id,
        "workflow_id": data.workflow_id,
        "scope_digest": digest,
    }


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

    When an extra person would increase the subscription, HTTP 402 with
    ``seat_confirmation_required`` gives the recurring cost and confirmation.
    Show the message to a billing manager and retry only with their approval.
    A pending invitation reserves capacity. Billing begins on acceptance,
    or at trial end if later.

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
    return _create_invitation(db, current_user, invitation_data)


@router.post(
    "/invitations/reviewed/create",
    response_model=ReviewedInvitationCreated,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(console_rules.enabled)],
)
@require_permission("invite_users")
def create_reviewed_invitation(
    request: Request,
    invitation_data: ReviewedInvitationCreate,
    current_user: Annotated[User, Depends(get_current_active_user)],
    db: Session = Depends(get_db_session),
) -> ReviewedInvitationCreated:
    """Issue an invitation with a required tool set or explicit No tools."""
    key_reveal.require_person(request, current_user)
    created = _create_invitation(db, current_user, invitation_data)
    return ReviewedInvitationCreated(
        **created.model_dump(), no_tools=invitation_data.no_tools
    )


def _create_invitation(
    db: Session, current_user: User, invitation_data: InvitationCreate
) -> InvitationCreated:
    """Apply the same plan gates and delivery contract to both create routes."""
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
    approval = enforce_seat_available(
        db,
        current_user.account_id,
        invitation_email=invitation_data.email,
        inviter=current_user,
        seat_confirmation=invitation_data.seat_confirmation,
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
    validated_role_ids = _unique_role_ids(
        validate_invitation_roles(db, current_user, invitation_data.role_ids)
    )

    # Validate that all team_ids belong to the current account
    # Security: Prevent cross-account team assignment
    validated_team_ids = []
    if invitation_data.team_ids:
        from preloop.models.crud import crud_team

        for team_id in invitation_data.team_ids:
            team = crud_team.get(
                db=db, id=team_id, account_id=str(current_user.account_id)
            )
            if not team:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail=f"Team {team_id} does not exist or does not belong to your account",
                )
            validated_team_ids.append(str(team_id))

    exact_scope = _plan_exact_scope(
        db,
        current_user,
        invitation_data,
        [UUID(role_id) for role_id in validated_role_ids],
        [UUID(team_id) for team_id in validated_team_ids],
    )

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
        **exact_scope,
    }

    if connection_id is not None:
        invitation_dict["claude_org_connection_id"] = connection_id
    invitation = crud_user_invitation.create(
        db=db, obj_in=invitation_dict, commit=False
    )
    if approval:
        billing.record_invitation_consent(db, invitation, approval)

    if exact_scope:
        # Receipt of the planned scope; never the token or the link.
        crud_audit_log.log_action(
            db,
            account_id=current_user.account_id,
            user_id=current_user.id,
            action="invitation_scope_planned",
            resource_type="user_invitation",
            resource_id=str(invitation.id),
            status="success",
            details={
                "role_ids": validated_role_ids,
                "team_ids": validated_team_ids,
                "tool_set_id": str(exact_scope["tool_set_id"]),
                "workflow_id": (
                    str(exact_scope["workflow_id"])
                    if exact_scope["workflow_id"]
                    else None
                ),
                "scope_digest": exact_scope["scope_digest"],
            },
            commit=False,
        )
    if connection_id is not None:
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
    # Never the token, the link or the address.
    log_config_change(
        db,
        user=current_user,
        config_type="invitation",
        action="created",
        new_value={"id": str(invitation.id)},
    )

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
                    db=db, id=role_id, account_id=str(current_user.account_id)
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
                    db=db, id=team_id, account_id=str(current_user.account_id)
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
        **_invitation_view(db, invitation).model_dump(),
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
        invitations=[_invitation_view(db, inv) for inv in invitations],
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

    return _invitation_view(db, invitation)


@router.delete("/invitations/{invitation_id}", status_code=status.HTTP_204_NO_CONTENT)
@require_permission("invite_users")
def cancel_invitation(
    invitation_id: UUID,
    current_user: Annotated[User, Depends(get_current_active_user)],
    db: Session = Depends(get_db_session),
    conflict_detail: ConflictDetail = False,
) -> None:
    """Cancel a pending invitation.

    Args:
        invitation_id: Invitation ID to cancel
        current_user: Current authenticated user
        db: Database session
        conflict_detail: Answer a finished invitation with the structured 409.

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

    # Serialize with acceptance: whichever takes the row lock first wins.
    locked = crud_user_invitation.lock(
        db, invitation_id=invitation_id, account_id=current_user.account_id
    )
    if locked is None:
        raise HTTPException(status_code=404, detail="Invitation not found")
    if locked.status != UserInvitationStatus.PENDING:
        db.rollback()
        raise _not_pending(locked, "cancel", conflict_detail)

    crud_user_invitation.cancel_locked(db, invitation=locked)
    db.commit()

    logger.info(f"Invitation {invitation_id} cancelled by {current_user.username}")


@router.post(
    "/invitations/{invitation_id}/resend",
    response_model=InvitationResendResult,
    response_model_exclude_unset=True,
)
@require_permission("invite_users")
def resend_invitation(
    invitation_id: UUID,
    current_user: Annotated[User, Depends(get_current_active_user)],
    db: Session = Depends(get_db_session),
    conflict_detail: ConflictDetail = False,
) -> InvitationResendResult:
    """Resend an invitation email and report whether it reached the mail server.

    Args:
        invitation_id: Invitation ID to resend
        current_user: Current authenticated user
        db: Database session
        conflict_detail: Answer a finished invitation with the structured 409.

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

    # Resend never changes scope; it only re-delivers the same invitation.
    if invitation.status != UserInvitationStatus.PENDING:
        raise _not_pending(invitation, "resend", conflict_detail)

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
                    db=db, id=role_id, account_id=str(current_user.account_id)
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
                    db=db, id=team_id, account_id=str(current_user.account_id)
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
    crud_audit_log.log_action(
        db,
        account_id=current_user.account_id,
        user_id=current_user.id,
        action="invitation_resent",
        resource_type="user_invitation",
        resource_id=str(invitation.id),
        status="success" if delivery.email_sent else "failure",
        details={"email_sent": delivery.email_sent},
    )
    if invitation.scope_digest is None:
        # Keep the original delivery-only response for legacy invitations.
        return InvitationResendResult(**delivery.model_dump())
    return InvitationResendResult(id=invitation.id, **delivery.model_dump())


@router.post("/invitations/{invitation_id}/link", response_model=InvitationLink)
@require_permission("invite_users")
def show_invitation_link(
    invitation_id: UUID,
    request: Request,
    response: Response,
    current_user: Annotated[User, Depends(get_current_active_user)],
    db: Session = Depends(get_db_session),
) -> InvitationLink:
    """Show the join link of a pending invitation on a server without email.

    Where email works the link proves the inbox, so it only travels by email.
    Without email there is no other way to deliver it. The person asking must
    be allowed to give the whole access the invitation carries, because they
    could open the link themselves.

    Args:
        invitation_id: Invitation to share.
        request: Current request; only a person in a browser may ask.
        response: Marked as not cacheable.
        current_user: Current authenticated user.
        db: Database session.

    Returns:
        The link and when it stops working.

    Raises:
        HTTPException: 404 outside the account, 409 when email works or the
            invitation is finished, 403 without authority over its access.
    """
    key_reveal.require_person(request, current_user)
    invitation = crud_user_invitation.lock(
        db, invitation_id=invitation_id, account_id=current_user.account_id
    )
    if invitation is None:
        raise HTTPException(status_code=404, detail="Invitation not found")
    if email_is_configured():
        raise HTTPException(
            status_code=409,
            detail="This server sends invitations by email. Resend it instead.",
        )
    if invitation.status != UserInvitationStatus.PENDING:
        raise _not_pending(invitation, "share", structured=True)
    if invitation.expires_at <= datetime.now(timezone.utc):
        raise HTTPException(
            status_code=409, detail="This invitation has expired. Invite them again."
        )
    _require_scope_authority(db, current_user, invitation)
    # Before the link leaves, so redemption knows the inbox was not proven.
    crud_audit_log.log_action(
        db,
        account_id=current_user.account_id,
        user_id=current_user.id,
        action=LINK_SHOWN,
        resource_type="user_invitation",
        resource_id=str(invitation.id),
        status="success",
        details={"email": invitation.email},
        commit=False,
    )
    db.commit()
    response.headers["Cache-Control"] = "no-store"
    return InvitationLink(
        url=invitation_link(invitation.token), expires_at=invitation.expires_at
    )


def may_assign_tools(db: Session, user: User) -> bool:
    """Whether the user may choose the tools of another person now."""
    context = AuthorizationContext(account_id=user.account_id, db=db, user=user)
    return (
        tool_sets.can_manage(db, user) and authorize(context, "manage_account").allowed
    )


def _require_scope_authority(
    db: Session, user: User, invitation: models.UserInvitation
) -> None:
    """Refuse to hand out an invitation the user could not issue themselves."""
    if invitation.scope_digest is not None and not may_assign_tools(db, user):
        raise HTTPException(
            status_code=403,
            detail="Account administrator required to give this access",
        )
    validate_invitation_roles(db, user, split_ids(invitation.role_ids))


def _link_was_shown(db: Session, invitation: models.UserInvitation) -> bool:
    """Whether the token left the server other than to the invited inbox."""
    return bool(
        crud_audit_log.get_by_account(
            db,
            account_id=invitation.account_id,
            action=LINK_SHOWN,
            resource_type="user_invitation",
            resource_id=str(invitation.id),
            limit=1,
        )
    )


def settle_pending(
    db: Session,
    current_user: User,
    invitation: models.UserInvitation,
    user_dict: dict[str, Any],
) -> User:
    """Create the invited person directly, with the access they were invited to.

    Args:
        db: Database session.
        current_user: Administrator creating the account.
        invitation: Pending invitation for the same address.
        user_dict: Column values for the new user.

    Returns:
        The committed user.

    Raises:
        HTTPException: 403 without authority over the invited access, 409 when
            the invitation finished or its access changed.
    """
    try:
        _require_scope_authority(db, current_user, invitation)
        user, receipt = _redeem(db, invitation, user_dict, created_by=current_user)
    except BaseException:
        db.rollback()
        raise
    logger.info("Invitation %s settled by direct creation: %s", invitation.id, receipt)
    return user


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
            role = crud_role.get(
                db=db, id=role_id, account_id=str(invitation.account_id)
            )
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
            team = crud_team.get(
                db=db, id=team_id, account_id=str(invitation.account_id)
            )
            if team:
                team_names.append(team.name)

    planned = _invitation_view(db, invitation) if invitation.scope_digest else None
    return InvitationPublicInfo(
        tool_set_name=planned.tool_set_name if planned else None,
        workflow_name=planned.workflow_name if planned else None,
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


def _redeem(
    db: Session,
    invitation: models.UserInvitation,
    user_dict: dict[str, Any],
    *,
    created_by: User | None = None,
) -> tuple[models.User, dict[str, Any]]:
    """Apply the invitation's whole scope and commit exactly once.

    Locks the account and the invitation, rechecks that it is pending and
    unexpired, and for an exact-scope invitation recomputes the digest from
    the current set, teams, roles and workflow. Then the seat, the user
    (with its tool set at insert), roles, teams, approver membership and one
    audit receipt are written in the same transaction. Who issued the
    invitation is not consulted: an inviter deactivated since then does not
    widen or shrink the scope, which is validated on its own terms.

    Args:
        db: Database session; the caller rolls back on any exception.
        invitation: Invitation found by token.
        user_dict: Column values for the new user.
        created_by: Administrator who created the account instead of the
            invited person joining; named in the audit receipt.

    Returns:
        The committed user and the receipt details.

    Raises:
        HTTPException: 409 when the invitation stopped being pending or its
            scope changed, 400 when it expired.
    """
    from preloop.models.crud.billing import billing as crud_billing

    crud_billing.lock_account(db, str(invitation.account_id))
    locked = crud_user_invitation.lock(
        db, invitation_id=invitation.id, account_id=invitation.account_id
    )
    if locked is None:
        raise HTTPException(status_code=404, detail="Invalid invitation token")
    if locked.status != UserInvitationStatus.PENDING:
        raise _not_pending(locked, "accept", structured=True)
    if locked.expires_at <= datetime.now(timezone.utc):
        raise HTTPException(status_code=400, detail="This invitation has expired")

    # Also covers redemption by administrators creating a member directly.
    # This pending invitation already holds one place.
    enforce_seat_available(
        db,
        locked.account_id,
        additional_seats=0,
        include_details=False,
        invitation=locked,
    )

    exact = locked.scope_digest is not None
    if exact:
        if crud_user_invitation.current_digest(db, locked) != locked.scope_digest:
            raise _stale()
        user_dict = {**user_dict, "tool_set_id": locked.tool_set_id}

    # Older invitations may repeat a role. Keep the provider and receipt in sync.
    stored_roles = split_ids(locked.role_ids)
    role_ids = _unique_role_ids(stored_roles)
    if len(role_ids) < len(stored_roles):
        crud_user_invitation.update(
            db, db_obj=locked, obj_in={"role_ids": ",".join(role_ids)}, commit=False
        )
    receipt: dict[str, Any] = {
        "role_ids": role_ids,
        "team_ids": [str(t) for t in split_ids(locked.team_ids)],
        "tool_set_id": str(locked.tool_set_id) if locked.tool_set_id else None,
        "workflow_id": str(locked.workflow_id) if locked.workflow_id else None,
        "scope_digest": locked.scope_digest,
    }

    try:
        user = crud_billing.accept_invitation_flush(db, locked.id, user_dict)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    try:
        apply_invitation_roles(db, user, locked)
    except InvitationScopeUnavailableError as exc:
        raise _stale() from exc

    for team_id in split_ids(locked.team_ids):
        try:
            crud_team.add_member_flush(
                db,
                team_id=team_id,
                user_id=user.id,
                account_id=locked.account_id,
                role="member",
                added_by=locked.invited_by,
            )
        except LookupError as exc:
            if exact:
                raise _stale() from exc
            # Legacy: skip a team that is gone or in another account.
            logger.error(
                "Security: Skipping team %s during invitation acceptance - "
                "not found or belongs to different account. Invitation ID: %s",
                team_id,
                locked.id,
            )

    if exact and locked.workflow_id is not None:
        try:
            crud_user_invitation.add_workflow_approver(
                db,
                workflow_id=locked.workflow_id,
                account_id=locked.account_id,
                user_id=user.id,
            )
        except LookupError as exc:
            raise _stale() from exc

    # Rollout steps handed to this invitation move to the new member in the
    # same commit, once; the step's rights come only from the roles above.
    crud_console_plan.route_accepted_invitation(db, locked, user)

    if created_by is not None:
        receipt["created_user_id"] = str(user.id)
    crud_audit_log.log_action(
        db,
        account_id=locked.account_id,
        user_id=created_by.id if created_by is not None else user.id,
        action="invitation_accepted",
        resource_type="user_invitation",
        resource_id=str(locked.id),
        status="success",
        details=receipt,
        commit=False,
    )
    db.commit()
    return user, receipt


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

    # A link an administrator copied does not prove the inbox.
    inbox_proven = not _link_was_shown(db, invitation)
    if person is not None and current_user is None and not inbox_proven:
        raise HTTPException(
            status_code=409,
            detail="Sign in with the invited email address, then open the link again.",
        )

    if current_user is not None and (
        person is None
        or person.id != current_user.person_id
        or person.email_verified_at is None
        or person.identity_status != "active"
        or not person.email
        or person.email.casefold() != invitation.email.casefold()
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
        "email_verified": inbox_proven,  # The emailed token proves the inbox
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

    try:
        user, receipt = _redeem(db, invitation, user_dict)
    except BaseException:
        # No active user may remain without its reviewed scope.
        db.rollback()
        raise
    db.refresh(user)
    # The receipt is emitted only once the single commit succeeded.
    logger.info("Invitation %s accepted: %s", invitation.id, receipt)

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
            "tool_set_id": str(user.tool_set_id) if user.tool_set_id else None,
            "linked": True,
        }
    return {
        "message": "Account created successfully",
        "user_id": str(user.id),
        "username": profile.username,
        "person_id": str(profile.person_id),
        "identity_status": profile.identity_status,
        "tool_set_id": str(user.tool_set_id) if user.tool_set_id else None,
    }
