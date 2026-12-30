"""User management endpoints."""

import logging
from datetime import datetime, timezone
from typing import Annotated, Any, List, Literal, Optional
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from pydantic import BaseModel
from sqlalchemy.orm import Session

from preloop.api.auth.identity import require_session_profile_edit
from preloop.api.auth.jwt import get_current_active_user
from preloop.api.endpoints import invitations
from preloop.models import models
from preloop.models.crud.capacity import reviewed_membership
from preloop.models.crud import (
    agent_access,
    crud_account,
    crud_audit_log,
    crud_person,
    crud_user,
    crud_user_invitation,
    tool_sets,
)
from preloop.models.crud.billing import billing
from preloop.models.crud.identity_directory import (
    IdentityPresentation,
    identity_directory,
)
from preloop.models.crud.person import IdentityConflictError, IdentityUnavailableError
from preloop.models.db.session import get_db_session
from preloop.route_fields import RouteFields
from preloop.schemas.user import (
    AdminUserCreate,
    AdminUserResponse,
    AdminUserUpdate,
    MemberMachineCredential,
    UserListResponse,
    UserPasswordUpdate,
    UserSummary,
)
from preloop.services import multiuser
from preloop.services.membership_lifecycle import (
    offboard_membership,
    reactivate_membership,
)
from preloop.services.multiuser import (
    email_exists,
    enforce_seat_available,
    ensure_can_remove_member,
)
from preloop.utils.permissions import require_permission

User = models.User


logger = logging.getLogger(__name__)

router = APIRouter()


def _build_admin_user_response(
    db: Session,
    user: User,
    *,
    tool_set_name: str | None = None,
    profile: IdentityPresentation | None = None,
    role_context: tuple[list[dict[str, Any]], list[dict[str, Any]]] | None = None,
) -> AdminUserResponse:
    """Build an admin user response without exposing ORM relationship objects."""
    profile = profile or identity_directory.profile_for_membership(
        db, membership_id=user.id
    )
    # Preserve response fields for commercial clients without advertising
    # stored legacy roles as access controls in the core edition.
    roles, inherited_roles = [], []
    if multiuser.access_control() is not None:
        roles, inherited_roles = (
            role_context
            if role_context is not None
            else identity_directory.role_context(db, membership_id=user.id)
        )

    return AdminUserResponse(
        id=user.id,
        account_id=user.account_id,
        tool_set_name=tool_set_name,
        person_id=profile.person_id,
        username=profile.username,
        email=profile.email,
        email_verified=profile.email_verified,
        full_name=profile.full_name,
        display_name=profile.display_name,
        avatar_url=profile.avatar_url,
        avatar_source=profile.avatar_source,
        identity_status=profile.identity_status,
        is_active=user.is_active,
        user_source=user.user_source,
        oauth_provider=user.oauth_provider,
        last_login=user.last_login,
        created_at=user.created_at,
        updated_at=user.updated_at,
        roles=roles,
        inherited_roles=inherited_roles,
    )


def _build_member_page(db: Session, users: list[User]) -> list[AdminUserResponse]:
    """Keep account pages bounded regardless of their member count."""
    from preloop.models.crud import tool_sets

    names = (
        tool_sets.set_names(
            db, users[0].account_id, {u.tool_set_id for u in users if u.tool_set_id}
        )
        if users
        else {}
    )
    profiles, roles = identity_directory.projections_for_memberships(
        db, membership_ids=[user.id for user in users]
    )
    return [
        _build_admin_user_response(
            db,
            user,
            tool_set_name=names.get(user.tool_set_id),
            profile=profiles[user.id],
            role_context=roles[user.id],
        )
        for user in users
    ]


@router.get("/users/me", response_model=AdminUserResponse)
def get_current_user_info(
    current_user: Annotated[User, Depends(get_current_active_user)],
    db: Session = Depends(get_db_session),
) -> Any:
    """Get current user's information.

    Returns:
        UserResponse: Current user's profile data
    """
    # Re-fetch the user object to ensure it is fully bound to the current
    # session before navigating its lazy-loaded ORM relationships.
    current_user = crud_user.get(db=db, id=current_user.id)

    return _build_admin_user_response(db, current_user)


@router.patch("/users/me", response_model=AdminUserResponse)
def update_current_user(
    update_data: AdminUserUpdate,
    current_user: Annotated[User, Depends(get_current_active_user)],
    db: Session = Depends(get_db_session),
) -> Any:
    """Update current user's profile.

    Args:
        update_data: User update data
        current_user: Current authenticated user
        db: Database session

    Returns:
        UserResponse: Updated user data
    """
    changes = update_data.model_dump(exclude_unset=True, exclude={"seat_confirmation"})
    if "is_active" in changes:
        raise HTTPException(
            status_code=403, detail="Profile edits cannot change membership status"
        )
    _update_shared_profile(db, current_user, changes)
    return _build_admin_user_response(db, current_user)


def _update_shared_profile(
    db: Session, user: User, changes: dict[str, Any], *, commit: bool = True
) -> None:
    """Apply own identity edits through the canonical conflict contract."""
    require_session_profile_edit(user, changes)
    if any(changes.get(key) is None for key in ("username", "email") if key in changes):
        raise HTTPException(status_code=422, detail="Username and email cannot be null")
    try:
        crud_person.update_profile(
            db, membership_id=user.id, changes=changes, commit=commit
        )
    except (IdentityConflictError, IdentityUnavailableError) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/users/me/change-password", status_code=status.HTTP_204_NO_CONTENT)
def change_password(
    password_data: UserPasswordUpdate,
    current_user: Annotated[User, Depends(get_current_active_user)],
    db: Session = Depends(get_db_session),
) -> Response:
    """Change current user's password.

    Args:
        password_data: Current and new password
        current_user: Current authenticated user
        db: Database session

    Raises:
        HTTPException: If the identity is inactive or the password is incorrect.
    """
    from preloop.api.auth.identity import require_active_identity
    from preloop.api.auth.jwt import get_password_hash, verify_password
    from preloop.models.crud import crud_person

    holder = require_active_identity(db, current_user, lock=True)
    if not any(
        verify_password(password_data.current_password, password_hash)
        for password_hash in crud_person.list_password_hashes(db, person_id=holder.id)
    ):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Current password is incorrect",
        )
    crud_person.set_password(
        db,
        membership_id=current_user.id,
        hashed_password=get_password_hash(password_data.new_password),
    )

    logger.info(f"Password changed for user {current_user.username}")

    return Response(status_code=status.HTTP_204_NO_CONTENT)


def _invitation_pending(invitation: models.UserInvitation) -> HTTPException:
    """Refuse because a pending invitation already decides the access."""
    return HTTPException(
        status_code=409,
        detail={
            "code": "invitation_pending",
            "invitation_id": str(invitation.id),
            "message": (
                "This address has a pending invitation with its own access. "
                "Create the account with that access, or cancel the invitation."
            ),
        },
    )


def _reviewed_invitation(
    db: Session, current_user: User, data: AdminUserCreate
) -> models.UserInvitation | None:
    """Find the invitation to settle, and hold the caller to what they reviewed.

    The caller holds the account lock, which issuing an invitation also takes,
    so none can appear before the new account is committed.

    Args:
        db: Database session.
        current_user: Administrator creating the account.
        data: Submitted form.

    Returns:
        The pending invitation for this address, or None without one.

    Raises:
        HTTPException: 409 when the named invitation is no longer pending or is
            not for this address, or when the caller reviewed that none is
            pending and there is one.
    """
    if data.invitation_id is None:
        pending = crud_user_invitation.get_by_email(
            db, email=data.email, account_id=current_user.account_id
        )
        if pending is not None and "invitation_id" in data.model_fields_set:
            raise _invitation_pending(pending)
        return pending
    invitation = crud_user_invitation.lock(
        db, invitation_id=data.invitation_id, account_id=current_user.account_id
    )
    state = models.UserInvitationStatus
    if invitation is None:
        reason, message = "not_found", "The invitation is no longer available."
    elif invitation.status == state.ACCEPTED:
        reason, message = "accepted", "The invitation was already accepted."
    elif invitation.status == state.CANCELLED:
        reason, message = "cancelled", "The invitation was cancelled."
    elif invitation.status != state.PENDING or invitation.expires_at <= datetime.now(
        timezone.utc
    ):
        reason, message = "expired", "The invitation has expired."
    elif invitation.email.strip().lower() != data.email.strip().lower():
        reason, message = "other_address", "The invitation is for another address."
    else:
        return invitation
    raise HTTPException(
        status_code=409,
        detail={
            "code": "invitation_not_pending",
            "reason": reason,
            "message": message,
        },
    )


def _chosen_tool_set(
    db: Session,
    current_user: User,
    data: AdminUserCreate,
    invitation: models.UserInvitation | None,
) -> UUID | None:
    """Resolve the tool set chosen for a new person.

    Args:
        db: Database session.
        current_user: Administrator creating the account.
        data: Submitted form.
        invitation: Pending invitation for the same address, if any.

    Returns:
        The set to store, or None for everything the account allows.

    Raises:
        HTTPException: 422 for two choices or one agent's own selection, 403
            without authority, 404 for a set outside the account, 409 when a
            pending invitation already decides the access.
    """
    if data.tool_set_id is None and not data.no_tools:
        return None
    if data.tool_set_id is not None and data.no_tools:
        raise HTTPException(
            status_code=422, detail="Choose either tool_set_id or no_tools"
        )
    if invitation is not None:
        raise _invitation_pending(invitation)
    if not invitations.may_assign_tools(db, current_user):
        raise HTTPException(
            status_code=403, detail="Account administrator required to assign access"
        )
    if data.no_tools:
        return tool_sets.protected_empty(db, current_user).id
    row = tool_sets.get_set(db, current_user.account_id, data.tool_set_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Tool set not found")
    if agent_access.private_owner(db, current_user.account_id, row.id):
        raise HTTPException(
            status_code=422,
            detail="This tool selection belongs to one agent. Choose another tool set.",
        )
    return row.id


@router.post(
    "/users", response_model=AdminUserResponse, status_code=status.HTTP_201_CREATED
)
@require_permission("manage_users")
def create_user(
    user_data: AdminUserCreate,
    current_user: Annotated[User, Depends(get_current_active_user)],
    db: Session = Depends(get_db_session),
) -> Any:
    """Create a new user in the current account.

    A pending invitation for the same address is settled: the person gets the
    tool set, teams and roles they were invited to, and it stops being pending.
    ``invitation_id`` names the invitation the caller reviewed, so that one
    which finished or appeared meanwhile never changes the access unnoticed.

    Args:
        user_data: User creation data
        current_user: Current authenticated user
        db: Database session

    Returns:
        UserResponse: Created user data

    Raises:
        HTTPException: If username or email already exists, or the account has
            no seat left on its plan (402), the caller may not assign the
            tools (403), or a pending invitation carries other access or is
            not the one the caller reviewed (409).
    """
    billing.lock_account(db, str(current_user.account_id))
    invitation = _reviewed_invitation(db, current_user, user_data)
    # Seat cap. No-ops without the billing plugin. A pending invitation
    # already holds the seat its person takes.
    approval = None
    if invitation is None:
        approval = enforce_seat_available(
            db,
            current_user.account_id,
            inviter=current_user,
            membership_subject=f"create:{user_data.email}",
            seat_confirmation=user_data.seat_confirmation,
        )
    tool_set_id = _chosen_tool_set(db, current_user, user_data, invitation)

    # Check if username already exists
    existing_user = crud_user.get_by_username(db=db, username=user_data.username)
    if existing_user:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Username already exists",
        )

    # Check if email already exists in this account. Scoped to the account
    # so the same address in another account is not a collision, and so a
    # shared address does not raise.
    if email_exists(db=db, email=user_data.email, account_id=current_user.account_id):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Email already exists in this account",
        )

    # Create user with password hash
    from preloop.api.auth.jwt import get_password_hash

    user_dict = user_data.model_dump(
        exclude={"tool_set_id", "no_tools", "invitation_id", "seat_confirmation"}
    )
    user_dict["tool_set_id"] = tool_set_id
    user_dict["account_id"] = current_user.account_id
    user_dict["hashed_password"] = get_password_hash(user_data.password)
    user_dict["is_active"] = True
    user_dict["email_verified"] = False
    user_dict["user_source"] = "local"
    # Somebody added to an existing account never chose a plan and is not the
    # person who gets to. Stamping the choice as made here is what keeps the
    # first-login plan choice off a colleague's first console visit, and what
    # stops their console asking the billing plugin about it on every page
    # load for the rest of the account's life.
    user_dict["plan_choice_made_at"] = datetime.now(timezone.utc)

    # Remove password from dict as we already hashed it
    del user_dict["password"]

    if invitation is not None:
        user = invitations.settle_pending(db, current_user, invitation, user_dict)
    else:
        with reviewed_membership(db, str(current_user.account_id), approval):
            user = crud_user.create(db=db, obj_in=user_dict)
        db.commit()
    db.refresh(user)

    logger.info(f"User {user.username} created by {current_user.username}")

    # Update Stripe subscription quantity to reflect new user count
    try:
        from preloop.services.multiuser import sync_subscription_quantity

        sync_subscription_quantity(db, str(current_user.account_id))
    except Exception as e:
        logger.warning(
            f"Failed to update Stripe subscription quantity: {type(e).__name__}"
        )
        # Don't fail user creation if billing update fails

    return _build_admin_user_response(db, user)


@router.get("/users", response_model=UserListResponse)
@require_permission("view_users")
def list_users(
    current_user: Annotated[User, Depends(get_current_active_user)],
    db: Session = Depends(get_db_session),
    skip: int = 0,
    limit: int = 100,
) -> Any:
    """List all users in the current user's account.

    Args:
        current_user: Current authenticated user
        db: Database session
        skip: Number of records to skip
        limit: Maximum number of records to return

    Returns:
        UserListResponse: Paginated list of users
    """
    users, total = identity_directory.account_members(
        db, account_id=current_user.account_id, skip=skip, limit=limit
    )
    return {
        "users": _build_member_page(db, users),
        "total": total,
        "skip": skip,
        "limit": limit,
    }


class MemberSignIn(BaseModel):
    """The same membership facts as Users, only for available profiles."""

    user_source: str
    oauth_provider: str | None
    email_verified: bool | None
    last_login: datetime | None


class PersonRow(RouteFields):
    """One member or invitation on the People page.

    ``key`` is ``m:<member id>`` or ``i:<invitation id>`` and stays stable
    when an invitation is accepted (the accepted member gets its own key).
    An invitation carries planned access, never a live grant.
    """

    key: str
    kind: str
    id: str
    name: str | None
    email: str | None
    state: str
    role: dict[str, Any]
    teams: list[dict[str, str]]
    tool_set_id: str | None = None
    tool_set_name: str | None = None
    last_activity: datetime | None = None
    sign_in: MemberSignIn | None = None
    expires_at: datetime | None = None
    sent_at: datetime | None = None
    accepted_at: datetime | None = None
    invited_by: str | None = None
    accepted_user_id: str | None = None
    workflow_name: str | None = None


class PeopleResponse(BaseModel):
    """A page of people, the next cursor and counts independent of the page."""

    items: list[PersonRow]
    next_cursor: str | None
    counts: dict[str, int]
    role_origins: dict[UUID, bool] | None = None


def _member_rows(db: Session, account_id: UUID, ids: list[UUID]) -> dict[UUID, Any]:
    """Project members with canonical profiles, labels, teams and sets."""
    from preloop.models.crud import people_directory, tool_sets

    users = {
        u.id: u
        for u in crud_user.get_by_ids(db, account_id=str(account_id), user_ids=ids)
    }
    if not users:
        return {}
    profiles, roles = identity_directory.projections_for_memberships(
        db, membership_ids=list(users)
    )
    identities = people_directory.role_identities(
        db,
        account_id,
        {r["id"] for direct, inherited in roles.values() for r in direct + inherited},
    )
    details = people_directory.member_details(db, account_id, list(users))
    names = tool_sets.set_names(
        db, account_id, {u.tool_set_id for u in users.values() if u.tool_set_id}
    )
    controls = multiuser.access_control() is not None
    rows: dict[UUID, Any] = {}
    for member_id, user in users.items():
        profile = profiles[member_id]
        direct, inherited = roles[member_id]
        assigned = [identities[r["id"]] for r in direct if r["id"] in identities]
        via_team = [identities[r["id"]] for r in inherited if r["id"] in identities]
        approver = details[member_id]["approver"]
        visible = profile.identity_status != "quarantined"
        rows[member_id] = PersonRow(
            key=f"m:{member_id}",
            kind="member",
            id=str(member_id),
            name=profile.display_name,
            email=profile.email,
            state="active" if user.is_active else "inactive",
            role={
                **people_directory.role_label(
                    assigned + via_team,
                    approver=approver,
                    role_controls=controls,
                ),
                "assigned": sorted(r.name for r in assigned)
                if controls
                else ["Account default"],
                "inherited": sorted(r.name for r in via_team) if controls else [],
                "approver": approver,
            },
            teams=details[member_id]["teams"],
            tool_set_id=str(user.tool_set_id) if user.tool_set_id else None,
            tool_set_name=names.get(user.tool_set_id) if user.tool_set_id else None,
            last_activity=user.last_login if visible else None,
            sign_in=MemberSignIn(
                user_source=user.user_source,
                oauth_provider=user.oauth_provider
                if user.user_source == "oauth"
                else None,
                email_verified=profile.email_verified if profile.email else None,
                last_login=user.last_login,
            )
            if visible
            else None,
        )
    return rows


def _invitation_rows(
    db: Session, account_id: UUID, ids: list[UUID], now: datetime
) -> dict[UUID, Any]:
    """Project invitations with their planned role, teams and set."""
    from preloop.models.crud import people_directory, tool_sets

    invitations = people_directory.invitations_by_id(db, account_id, ids)
    team_ids: set[UUID] = set()
    role_ids: set[UUID] = set()
    set_ids: set[UUID] = set()
    for row in invitations.values():
        team_ids.update(people_directory.parse_ids(row.team_ids))
        role_ids.update(people_directory.parse_ids(row.role_ids))
        set_id = getattr(row, "tool_set_id", None)
        if set_id:
            set_ids.add(set_id)
    teams = people_directory.team_names(db, account_id, team_ids)
    roles = people_directory.role_identities(db, account_id, role_ids)
    sets = tool_sets.set_names(db, account_id, set_ids)
    controls = multiuser.access_control() is not None
    rows: dict[UUID, Any] = {}
    for invitation_id, row in invitations.items():
        state = row.status
        if state == "pending" and row.expires_at <= now:
            state = "expired"
        set_id = getattr(row, "tool_set_id", None)
        workflow_id = getattr(row, "workflow_id", None)
        rows[invitation_id] = PersonRow(
            key=f"i:{invitation_id}",
            kind="invitation",
            id=str(invitation_id),
            name=None,
            email=row.email,
            state=state,
            role=people_directory.role_label(
                [
                    roles[r]
                    for r in people_directory.parse_ids(row.role_ids)
                    if r in roles
                ],
                approver=workflow_id is not None,
                role_controls=controls,
            ),
            teams=[
                {"id": str(t), "name": teams[t]}
                for t in people_directory.parse_ids(row.team_ids)
                if t in teams
            ],
            tool_set_id=str(set_id) if set_id else None,
            tool_set_name=sets.get(set_id) if set_id else None,
            expires_at=row.expires_at,
            sent_at=row.created_at,
            accepted_at=row.accepted_at,
            invited_by=str(row.invited_by),
            accepted_user_id=str(row.accepted_by) if row.accepted_by else None,
        )
    return rows


@router.get("/people", response_model=PeopleResponse)
@require_permission("view_users")
def list_people(
    current_user: Annotated[User, Depends(get_current_active_user)],
    db: Session = Depends(get_db_session),
    q: str | None = None,
    state: Annotated[list[str] | None, Query()] = None,
    team_id: UUID | None = None,
    tool_set_id: UUID | None = None,
    role: str | None = None,
    role_origin: Annotated[list[UUID] | None, Query(max_length=50)] = None,
    part: Literal["page", "count", "both"] = "both",
    descending: bool = False,
    cursor: str | None = None,
    limit: int = 50,
) -> Any:
    """Members and invitations in one sorted list with separate counts.

    Args:
        current_user: Current authenticated user.
        db: Database session.
        q: Search names and email addresses.
        state: Any of active, inactive, pending, expired, accepted, cancelled,
            or ``history`` for accepted and cancelled invitations. Defaults to
            active, inactive, pending and expired.
        team_id: Members of, or invitations planned for, this team.
        tool_set_id: Members assigned, or invitations planned with, this set.
        role: ``admin``, ``member`` or ``approver``.
        role_origin: Check stored origins for IDs from the installed role
            catalogue. Returns no members, permissions or additional IDs.
        part: Page or count only. Defaults to both for existing readers.
        descending: List names in reverse alphabetical order.
        cursor: ``next_cursor`` of the previous page.
        limit: Page size, at most 200.

    Returns:
        PeopleResponse: Rows, the next cursor and independent counts.

    Raises:
        HTTPException: 422 for an unknown state, role or a bad cursor.
    """
    from preloop.models.crud import people_directory

    controls = multiuser.access_control() is not None
    if role_origin:
        origins = None
        if controls:
            identities = people_directory.role_identities(
                db, current_user.account_id, set(role_origin)
            )
            origins = {key: role.system for key, role in identities.items()}
        return PeopleResponse(
            items=[], next_cursor=None, counts={}, role_origins=origins
        )
    states: list[str] = []
    for value in state or []:
        states.extend(
            people_directory.HISTORY_STATES if value == "history" else [value]
        )
    allowed = people_directory.MEMBER_STATES | people_directory.INVITATION_STATES
    if any(s not in allowed for s in states):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Unknown state")
    if role is not None and role not in {"admin", "member", "approver"}:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Unknown role")
    flt = people_directory.PeopleFilter(
        search=(q or "").strip() or None,
        states=tuple(states) or people_directory.DEFAULT_STATES,  # type: ignore[arg-type]
        team_id=team_id,
        tool_set_id=tool_set_id,
        role=role,  # type: ignore[arg-type]
        role_controls=controls,
    )
    now = datetime.now(timezone.utc)
    try:
        page = people_directory.list_people(
            db,
            account_id=current_user.account_id,
            flt=flt,
            part=part,
            descending=descending,
            cursor=cursor,
            limit=limit,
            now=now,
        )
    except people_directory.CursorError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(exc)) from exc
    if part == "count":
        return PeopleResponse(items=[], next_cursor=None, counts=page.counts)
    account_id = current_user.account_id
    members = _member_rows(
        db, account_id, [i for kind, i in page.keys if kind == "member"]
    )
    invitations = _invitation_rows(
        db, account_id, [i for kind, i in page.keys if kind == "invitation"], now
    )
    items = [
        (members if kind == "member" else invitations).get(i) for kind, i in page.keys
    ]
    return PeopleResponse(
        items=[item for item in items if item is not None],
        next_cursor=page.next_cursor,
        counts=page.counts,
    )


@router.get("/users/{user_id}", response_model=AdminUserResponse)
@require_permission("view_users")
def get_user(
    user_id: UUID,
    current_user: Annotated[User, Depends(get_current_active_user)],
    db: Session = Depends(get_db_session),
) -> Any:
    """Get a specific user by ID.

    Args:
        user_id: User ID to retrieve
        current_user: Current authenticated user
        db: Database session

    Returns:
        UserResponse: User data

    Raises:
        HTTPException: If user not found or not in same account
    """
    user = crud_user.get(db=db, id=user_id)

    if not user:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="User not found",
        )

    # Verify user is in the same account
    if user.account_id != current_user.account_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Cannot access user from different account",
        )

    return _build_admin_user_response(db, user)


@router.patch("/users/{user_id}", response_model=AdminUserResponse)
@require_permission("manage_users")
def update_user(
    user_id: UUID,
    update_data: AdminUserUpdate,
    current_user: Annotated[User, Depends(get_current_active_user)],
    db: Session = Depends(get_db_session),
) -> Any:
    """Update a user's membership, or the caller's own profile.

    Args:
        user_id: User ID to update
        update_data: User update data
        current_user: Current authenticated user
        db: Database session

    Returns:
        UserResponse: Updated user data

    Raises:
        HTTPException: If user not found or not in same account
    """

    user = crud_user.get(db=db, id=user_id)

    if not user:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="User not found",
        )

    # Verify user is in the same account
    if user.account_id != current_user.account_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Cannot update user from different account",
        )

    # Reactivating a deactivated user claims a seat just like creating one,
    # so it goes through the same gate. Edits that do not flip is_active to
    # True (including re-saving an already-active user) are not seat events.
    update_fields = update_data.model_dump(
        exclude_unset=True, exclude={"seat_confirmation"}
    )
    if "is_active" in update_fields and update_fields["is_active"] is None:
        raise HTTPException(status_code=422, detail="Membership status cannot be null")
    identity_fields = {
        key: value for key, value in update_fields.items() if key != "is_active"
    }
    if identity_fields:
        if user.id != current_user.id:
            raise HTTPException(
                status_code=403,
                detail="Account administrators cannot edit another person's global identity; manage their membership instead",
            )
        _update_shared_profile(db, user, identity_fields, commit=False)
        update_fields = {
            key: value for key, value in update_fields.items() if key == "is_active"
        }
    if update_fields.get("is_active") is True and not user.is_active:
        try:
            reactivate_membership(
                db,
                account_id=user.account_id,
                user_id=user.id,
                actor=current_user,
                seat_confirmation=update_data.seat_confirmation,
                commit=False,
            )
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
    # Switching a membership off is a removal and offboards the membership,
    # as deactivate does.
    if update_fields.get("is_active") is False:
        if user.id == current_user.id:
            raise HTTPException(400, "Cannot deactivate your own account")
        ensure_can_remove_member(db, current_user, user)
        offboard_membership(
            db,
            account_id=user.account_id,
            user_id=user.id,
            reason="Console membership deactivation",
            actor=current_user,
            commit=False,
        )

    updated_user = crud_user.update(db=db, db_obj=user, obj_in=update_fields)
    db.commit()
    db.refresh(updated_user)

    return _build_admin_user_response(db, updated_user)


@router.post("/users/{user_id}/sessions/revoke-all")
@require_permission("manage_users")
def revoke_member_sessions(
    user_id: UUID,
    current_user: Annotated[User, Depends(get_current_active_user)],
    db: Session = Depends(get_db_session),
) -> dict[str, int]:
    """Sign a member out of this account without changing other memberships.

    JWT generations, CLI session revocation and the audit record commit
    together. API keys and runner credentials remain independently managed.
    """
    from preloop.models.crud import crud_cli_session
    from preloop.services.auth_audit import record_auth_event

    user = crud_user.get(db, id=user_id, account_id=str(current_user.account_id))
    if user is None:
        raise HTTPException(status_code=404, detail="User not found")
    try:
        generation = crud_user.bump_auth_generation(
            db, user_id, fanout=False, commit=False
        )
        crud_cli_session.revoke_all(db, user_id=user_id, commit=False)
        record_auth_event(
            db,
            action="auth.sessions.revoked",
            user=current_user,
            resource_type="user",
            resource_id=user_id,
            details={"reason_code": "admin_member_sign_out"},
            commit=False,
        )
        db.commit()
    except Exception:
        db.rollback()
        raise
    return {"auth_generation": generation}


@router.post("/users/{user_id}/deactivate", status_code=status.HTTP_204_NO_CONTENT)
@require_permission("manage_users")
def deactivate_user(
    user_id: UUID,
    current_user: Annotated[User, Depends(get_current_active_user)],
    db: Session = Depends(get_db_session),
) -> Response:
    """Deactivate another user in the account.

    Args:
        user_id: User ID to deactivate
        current_user: Current authenticated user
        db: Database session

    Raises:
        HTTPException: If user not found, not in same account, or trying to deactivate self
    """
    if user_id == current_user.id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Cannot deactivate your own account",
        )

    user = crud_user.get(db=db, id=user_id)

    if not user:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="User not found",
        )

    # Verify user is in the same account
    if user.account_id != current_user.account_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Cannot deactivate user from different account",
        )

    ensure_can_remove_member(db, current_user, user)
    offboard_membership(
        db,
        account_id=user.account_id,
        user_id=user_id,
        reason="Console membership removal",
        actor=current_user,
        commit=True,
    )

    logger.info(f"User {user_id} deactivated by {current_user.username}")

    # Update Stripe subscription quantity to reflect reduced user count
    try:
        from preloop.services.multiuser import sync_subscription_quantity

        sync_subscription_quantity(db, str(current_user.account_id))
    except Exception as e:
        logger.warning(
            f"Failed to update Stripe subscription quantity: {type(e).__name__}"
        )
        # Don't fail user deactivation if billing update fails

    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get(
    "/users/{user_id}/machine-credentials",
    response_model=List[MemberMachineCredential],
)
@require_permission("manage_users")
def list_user_machine_credentials(
    user_id: UUID,
    current_user: Annotated[User, Depends(get_current_active_user)],
    db: Session = Depends(get_db_session),
) -> List[MemberMachineCredential]:
    """List account-owned machine credentials a member created.

    Removing the member leaves these credentials working, because the account
    owns them. Admins use this list to review or rotate them.

    Args:
        user_id: Membership whose machine credentials to list.
        current_user: Current authenticated user.
        db: Database session.

    Returns:
        CI identity and managed-agent credentials created by the member.

    Raises:
        HTTPException: 404 if the member is not in the caller's account.
    """
    from preloop.models.crud.membership_lifecycle import (
        list_member_machine_credentials,
    )

    user = crud_user.get(db=db, id=user_id)
    if user is None or user.account_id != current_user.account_id:
        raise HTTPException(status_code=404, detail="User not found")
    return [
        MemberMachineCredential.model_validate(item, from_attributes=True)
        for item in list_member_machine_credentials(
            db, account_id=user.account_id, user_id=user.id
        )
    ]


class BulkDeleteUsersRequest(BaseModel):
    """Request body for bulk user deletion."""

    user_ids: List[UUID]
    hard_delete: bool = False


class BulkDeleteUserResult(BaseModel):
    """Outcome of one user in a bulk deletion request."""

    user_id: UUID
    status: str  # "deleted" | "deactivated" | "account_purged" | "skipped" | "error"
    reason: Optional[str] = None


class BulkDeleteUsersResponse(BaseModel):
    """Per-user results of a bulk deletion request."""

    results: List[BulkDeleteUserResult]


def _get_billing_service(db: Session) -> Any:
    """Return the optional billing service registered by the commercial overlay."""
    from preloop.services.multiuser import get_billing_service

    return get_billing_service(db)


def _purge_account(db: Session, account_id: str, deleted_by: str) -> None:
    """Hard-delete an account, cleaning up Stripe when billing is available.

    With the billing plugin installed this cancels active Stripe
    subscriptions and deletes the Stripe customer before purging; without it
    the account is purged from the database only.
    """
    billing_service = _get_billing_service(db)
    if billing_service is not None:
        billing_service.delete_account(
            account_id=account_id,
            cancel_stripe=True,
            hard_delete=True,
            deleted_by=deleted_by,
        )
    else:
        crud_account.purge(db, account_id=account_id)


@router.post("/users/bulk-delete", response_model=BulkDeleteUsersResponse)
@require_permission("manage_users")
def bulk_delete_users(
    request: BulkDeleteUsersRequest,
    current_user: Annotated[User, Depends(get_current_active_user)],
    db: Session = Depends(get_db_session),
) -> Any:
    """Delete or deactivate several users at once.

    With ``hard_delete=false`` each user is deactivated (soft delete). With
    ``hard_delete=true`` each user is permanently deleted, including their
    SSO identity records (``oauth_*``/``external_id`` fields, provider
    tokens, identity links).

    Primary users are handled specially:
    - Primary user of a multi-user account: skipped (transfer ownership or
      delete the whole account instead).
    - Primary user of a solo account (the SSO-signup shape): the entire
      account is purged, including cancelling Stripe subscriptions and
      deleting the Stripe customer when the billing plugin is installed.

    Targets must belong to the caller's account unless the caller is a
    superuser. The caller can never delete themselves.

    Returns a per-user results array; the endpoint always returns 200 with
    individual ``skipped``/``error`` statuses rather than failing the batch.
    """
    deleted_by = current_user.email or current_user.username
    results: List[BulkDeleteUserResult] = []
    touched_account_ids: set[str] = set()

    seen: set[UUID] = set()
    for user_id in request.user_ids:
        if user_id in seen:
            continue
        seen.add(user_id)

        if user_id == current_user.id:
            results.append(
                BulkDeleteUserResult(
                    user_id=user_id,
                    status="skipped",
                    reason="Cannot delete your own user",
                )
            )
            continue

        user = crud_user.get(db=db, id=user_id)
        if not user:
            results.append(
                BulkDeleteUserResult(
                    user_id=user_id, status="skipped", reason="User not found"
                )
            )
            continue

        if user.account_id != current_user.account_id and not current_user.is_superuser:
            results.append(
                BulkDeleteUserResult(
                    user_id=user_id,
                    status="skipped",
                    reason="User belongs to a different account",
                )
            )
            continue

        account_id = str(user.account_id)
        try:
            try:
                ensure_can_remove_member(db, current_user, user)
            except HTTPException as exc:
                results.append(
                    BulkDeleteUserResult(
                        user_id=user_id, status="skipped", reason=str(exc.detail)
                    )
                )
                continue
            if not request.hard_delete:
                offboard_membership(
                    db,
                    account_id=user.account_id,
                    user_id=user.id,
                    reason="Console bulk membership removal",
                    actor=current_user,
                    commit=True,
                )
                touched_account_ids.add(account_id)
                results.append(
                    BulkDeleteUserResult(user_id=user_id, status="deactivated")
                )
                logger.info(
                    f"User {user_id} deactivated (bulk) by {current_user.username}"
                )
                continue

            account = crud_account.get(db=db, id=account_id)
            is_primary = account is not None and account.primary_user_id == user.id
            if is_primary:
                member_count = crud_user.count_by_account(db, account_id=account_id)
                if member_count > 1:
                    results.append(
                        BulkDeleteUserResult(
                            user_id=user_id,
                            status="skipped",
                            reason=(
                                "Primary user of a multi-user account ; "
                                "transfer ownership or delete the account "
                                "instead"
                            ),
                        )
                    )
                    continue
                _purge_account(db, account_id, deleted_by)
                results.append(
                    BulkDeleteUserResult(user_id=user_id, status="account_purged")
                )
                logger.info(
                    f"Account {account_id} purged (bulk, solo primary user "
                    f"{user_id}) by {current_user.username}"
                )
                continue

            offboard_membership(
                db,
                account_id=user.account_id,
                user_id=user.id,
                reason="Console permanent membership removal",
                actor=current_user,
                commit=False,
            )
            crud_user.hard_delete(db, user_id=user.id)
            touched_account_ids.add(account_id)
            results.append(BulkDeleteUserResult(user_id=user_id, status="deleted"))
            logger.info(
                f"User {user_id} hard-deleted (bulk) by {current_user.username}"
            )
        except Exception as e:
            logger.error(f"Bulk delete failed for user {user_id}: {type(e).__name__}")
            db.rollback()
            results.append(
                BulkDeleteUserResult(user_id=user_id, status="error", reason=str(e))
            )

    # Best-effort Stripe seat-quantity update for accounts that lost members
    # (purged accounts are gone ; their Stripe customer was deleted above).
    billing_service = _get_billing_service(db)
    if billing_service is not None:
        for account_id in touched_account_ids:
            try:
                billing_service.update_subscription_quantity(account_id)
            except Exception as e:
                logger.warning(
                    f"Failed to update Stripe subscription quantity for account {account_id}: {type(e).__name__}"
                )

    return BulkDeleteUsersResponse(results=results)


@router.get("/users/search/{username}", response_model=List[UserSummary])
@require_permission("view_users")
def search_users_by_username(
    username: str,
    current_user: Annotated[User, Depends(get_current_active_user)],
    db: Session = Depends(get_db_session),
    limit: int = 10,
) -> Any:
    """Search users by username within the current account.

    Args:
        username: Username search string
        current_user: Current authenticated user
        db: Database session
        limit: Maximum number of results

    Returns:
        List[UserSummary]: List of matching users
    """
    users, _ = identity_directory.account_members(
        db,
        account_id=current_user.account_id,
        search=username,
        active_only=True,
        limit=limit,
    )
    return [
        UserSummary.model_validate(response.model_dump())
        for response in _build_member_page(db, users)
    ]


class OwnAsks(BaseModel, extra="forbid"):
    """Whether an owner wants a member to review their own calls."""

    enabled: bool


class OwnAsksState(OwnAsks):
    """Expose the saved preference separately from current eligibility."""

    can_edit: bool
    eligible: bool


def _owns_asks_setting(db: Session, account: models.Account, actor: User) -> bool:
    """Require a signed-in owner even when role enforcement is disabled."""
    from preloop.models.crud import crud_user_role

    flags = vars(actor)
    if (
        not flags.get("_auth_session_digest")
        or flags.get("_auth_api_key") is not None
        or any(
            flags.get(key)
            for key in (
                "_auth_cli_session",
                "_auth_bound_channel_action",
                "_auth_impersonated",
                "_auth_oauth_client_id",
                "_auth_managed_agent_id",
            )
        )
    ):
        return False
    return account.primary_user_id == actor.id or any(
        role.is_system_role
        and role.name == "owner"
        and role.account_id in (None, account.id)
        for role in crud_user_role.get_user_roles(db, user_id=actor.id)
    )


def _own_asks_state(
    db: Session,
    account: models.Account,
    actor: User,
    user_id: UUID,
    *,
    write: bool,
) -> OwnAsksState:
    """Scope access to this membership and the account that owns it."""
    from preloop.services import member_asks

    owner = _owns_asks_setting(db, account, actor)
    if not owner and (write or actor.id != user_id):
        raise HTTPException(403, "Sign in as an account owner to manage this setting.")
    member = crud_user.get(db, id=user_id)
    if not member or member.account_id != account.id:
        raise HTTPException(404, "Member not found")
    return OwnAsksState(
        enabled=member_asks.enabled(account.meta_data, user_id),
        eligible=member_asks.eligible(db, account.id, user_id),
        can_edit=owner,
    )


@router.get("/users/{user_id}/own-asks")
def get_own_asks(
    user_id: UUID,
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> OwnAsksState:
    """Show a member or owner who will receive the member's Ask calls."""
    account = crud_account.get(db, id=current_user.account_id)
    if account is None:
        raise HTTPException(404, "Account not found")
    return _own_asks_state(db, account, current_user, user_id, write=False)


@router.put("/users/{user_id}/own-asks")
def update_own_asks(
    user_id: UUID,
    payload: OwnAsks,
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> OwnAsksState:
    """Change one owner-only switch under the account governance write lock."""
    from copy import deepcopy

    from preloop.models.crud.approval_workflow import stage_member_route
    from preloop.services.account_governance_cache import (
        invalidate_account_governance_cache,
    )
    from preloop.services.member_asks import SETTING

    account = crud_account.lock_for_update(db, account_id=current_user.account_id)
    state = _own_asks_state(db, account, current_user, user_id, write=True)
    if state.enabled == payload.enabled:
        return state
    meta = deepcopy(account.meta_data or {})
    members = meta.setdefault("subject_governance", {}).setdefault("members", {})
    key = str(user_id)
    if payload.enabled:
        stage_member_route(db, account.id, user_id)
        members.setdefault(key, {})[SETTING] = True
    else:
        members[key].pop(SETTING)
        if not members[key]:
            del members[key]
    crud_account.save_metadata(db, account=account, meta_data=meta)
    crud_audit_log.log_action(
        db,
        account_id=account.id,
        user_id=current_user.id,
        action="member_approval_updated",
        resource_type="user",
        resource_id=key,
        status="success",
        details={SETTING: {"from": state.enabled, "to": payload.enabled}},
        commit=False,
    )
    db.commit()
    invalidate_account_governance_cache(str(account.id))
    state.enabled = payload.enabled
    return state
