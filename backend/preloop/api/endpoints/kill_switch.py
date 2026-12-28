"""API endpoints for the account kill switch (org-level emergency halt).

The kill switch is the big red button (#157): one account-scoped control
that blocks new gateway requests, MCP calls and flow starts. Activation and staged re-enable
are role-restricted and fully audited; the status read is deliberately
available to every authenticated user of the account — knowing that agent
activity is halted is not privileged information, and hiding it would
defeat the point of the console banner.
"""

import logging
from datetime import UTC, datetime
from typing import List
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from preloop.models.crud.member_display import member_name
from preloop.api.auth import get_current_active_user
from preloop.api.endpoints.effective_access import (
    DraftCall,
    DraftView,
    draft_call,
    draft_view,
)
from preloop.models import models
from preloop.models.crud import (
    crud_account,
    crud_account_halt,
    crud_role,
    crud_team,
    crud_team_role,
    crud_user_role,
    tool_sets,
)
from preloop.models.db.session import get_db_session
from preloop.models.models.account_halt import HALT_SCOPE_FLOWS, HALT_SCOPE_TOOLS
from preloop.schemas.kill_switch import (
    HaltScope,
    KillSwitchActivateRequest,
    KillSwitchDeactivateRequest,
    KillSwitchScopeState,
    KillSwitchStatus,
)
from preloop.services.draft_access import recovery_examples
from preloop.services.key_reveal import require_person
from preloop.services.kill_switch import invalidate_kill_switch_cache
from preloop.services.runner_sessions import end_sessions_for_kill_switch
from preloop.utils.permissions import (
    _plugin_require_permission,
    _rbac_checks_enabled,
    require_permission,
)

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/account/kill-switch",
    tags=["Kill Switch"],
)

#: Permission required to toggle the kill switch. In EE builds the RBAC
#: plugin enforces it via the decorator below; in OSS builds the explicit
#: role check in :func:`_ensure_toggle_authorized` enforces the equivalent.
MANAGE_KILL_SWITCH_PERMISSION = "manage_kill_switch"


def _user_has_kill_switch_permission(db: Session, current_user: models.User) -> bool:
    """Whether one of the user's roles grants the kill-switch permission.

    Data-driven on the seeded role/permission matrix (owner and admin hold
    ``manage_kill_switch``; viewer, editor, executor do not), with the
    ``owner`` system role additionally treated as all-powerful, matching
    the implicit-owner convention of the RBAC layer.
    """
    roles = crud_user_role.get_user_roles(db, user_id=current_user.id)
    offset = 0
    while True:
        teams = crud_team.get_user_teams(
            db, user_id=current_user.id, skip=offset, limit=100
        )
        for team in teams:
            if team.account_id == current_user.account_id:
                roles.extend(crud_team_role.get_team_roles(db, team_id=team.id))
        if len(teams) < 100:
            break
        offset += len(teams)
    for role in roles:
        if role.account_id is not None and role.account_id != current_user.account_id:
            continue
        if role.name == "owner" and role.is_system_role:
            return True
        if any(
            permission.name == MANAGE_KILL_SWITCH_PERMISSION
            for permission in crud_role.get_permissions(db, role_id=role.id)
        ):
            return True
    return False


def _ensure_toggle_authorized(db: Session, current_user: models.User) -> None:
    """Enforce role restriction for kill-switch toggles.

    Core applies no access control between members of one account, so any
    member may flip it. With the RBAC plugin installed but its checks
    disabled, the kill switch stays role-restricted: it is the one control
    that halts the whole account, so a viewer or editor must not be able to
    flip it, while the account owner, an ``owner``/``admin``-role user, or a
    superuser can always reach it in an emergency.

    Args:
        db: Database session.
        current_user: The authenticated user attempting the toggle.

    Raises:
        HTTPException: 403 when the user may not toggle the kill switch.
    """
    if _plugin_require_permission is not None and _rbac_checks_enabled():
        # EE build: the decorator already enforced the permission.
        return
    if _plugin_require_permission is None:
        # Core build: no access control between members of one account.
        return

    if current_user.is_superuser:
        return
    account = crud_account.get(db, id=current_user.account_id)
    if account is not None and str(account.primary_user_id) == str(current_user.id):
        return
    if _user_has_kill_switch_permission(db, current_user):
        return
    raise HTTPException(
        status_code=403,
        detail=(f"Insufficient permissions. Required: {MANAGE_KILL_SWITCH_PERMISSION}"),
    )


def _status_response(db: Session, account_id: UUID) -> KillSwitchStatus:
    """Build the banner-facing status payload for an account."""
    from preloop.models.crud import crud_user

    checked_at = datetime.now(UTC)
    snapshot = crud_account_halt.snapshot_for_account(db, account_id=account_id)
    account = crud_account.get(db, id=account_id)
    scopes = []
    for scope, entry in snapshot["scopes"].items():
        username = name = None
        user_id = entry.get("activated_by_user_id")
        if user_id is not None:
            user = crud_user.get(db, id=user_id)
            if user and user.account_id == account_id:
                username, name = user.username, member_name(user)
        requested = confirmed = None
        if scope == HALT_SCOPE_FLOWS and entry.get("activated_at"):
            requested, confirmed = crud_account_halt.stop_receipts(
                db,
                account_id=account_id,
                activated_at=datetime.fromisoformat(entry["activated_at"]),
            )
        scopes.append(
            KillSwitchScopeState(
                scope=scope,
                operation_id=entry.get("operation_id"),
                checked_at=checked_at,
                stop_requested=requested,
                stop_confirmed=confirmed,
                activated_by_user_id=user_id,
                activated_by_username=username,
                activated_by_display_name=name,
                activated_at=entry.get("activated_at"),
                reason=entry.get("reason"),
            )
        )
    return KillSwitchStatus(
        active=bool(scopes),
        scopes=scopes,
        account_id=account_id,
        account_name=account.organization_name if account else None,
        checked_at=checked_at,
    )


@router.get("/status", response_model=KillSwitchStatus)
def get_kill_switch_status(
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> KillSwitchStatus:
    """Report the account's current kill-switch state.

    Readable by any authenticated user of the account: the console banner
    polls this, and a halted account must be visible to everyone governing
    it, not only to whoever flipped the switch.
    """
    return _status_response(db, current_user.account_id)


@router.post("/activate", response_model=KillSwitchStatus)
@require_permission("manage_kill_switch")
def activate_kill_switch(
    payload: KillSwitchActivateRequest,
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> KillSwitchStatus:
    """Activate the kill switch for one or more traffic scopes.

    Defaults to a full halt (gateway, tools, flows). Activation is
    idempotent per scope and audited: the actor, timestamp, and reason are
    recorded on the halt row and in the audit log, and every process
    enforces the halt within seconds (the serving process immediately).
    """
    _ensure_toggle_authorized(db, current_user)
    if (
        payload.expected_account_id
        and payload.expected_account_id != current_user.account_id
    ):
        raise HTTPException(409, "The account changed. Review the stop again.")
    scopes: List[str] = list(dict.fromkeys(payload.scopes))
    crud_account_halt.transition_scopes(
        db,
        account_id=current_user.account_id,
        scopes=scopes,
        active=True,
        user_id=current_user.id,
        reason=payload.reason,
    )
    invalidate_kill_switch_cache(current_user.account_id)
    if HALT_SCOPE_FLOWS in scopes or HALT_SCOPE_TOOLS in scopes:
        # Remote sessions on personal runners end with killed_by_kill_switch
        # (#1485 T10); runners see the stop on their next heartbeat.
        end_sessions_for_kill_switch(db, current_user.account_id)

    logger.warning(
        "Kill switch activated: account_id=%s scopes=%s user_id=%s",
        current_user.account_id,
        scopes,
        current_user.id,
    )
    return _status_response(db, current_user.account_id)


class RecoveryPreview(BaseModel):
    """Compare a selection with the complete stop snapshot on screen."""

    model_config = ConfigDict(extra="forbid")
    expected_account_id: UUID
    expected_user_id: UUID
    expected_activation: dict[HaltScope, datetime]
    scopes: list[HaltScope] = Field(min_length=1, max_length=3)
    call: DraftCall | None = None


@router.post("/preview")
@require_permission("manage_kill_switch")
def preview_recovery(
    payload: RecoveryPreview,
    request: Request,
    response: Response,
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> DraftView:
    """Evaluate new work under a proposed recovery without lifting any stop."""
    require_person(request, current_user)
    _ensure_toggle_authorized(db, current_user)
    if (
        payload.expected_account_id != current_user.account_id
        or payload.expected_user_id != current_user.id
    ):
        raise HTTPException(409, "The account changed. Review recovery again.")
    if len(set(payload.scopes)) != len(payload.scopes):
        raise HTTPException(422, "Choose each area once.")
    halted = crud_account_halt.snapshot_for_account(
        db, account_id=current_user.account_id
    )["scopes"]
    if (
        halted.keys() != payload.expected_activation.keys()
        or not set(payload.scopes).issubset(halted)
        or any(
            not row["activated_at"]
            or datetime.fromisoformat(row["activated_at"])
            != payload.expected_activation[area]
            for area, row in halted.items()
        )
    ):
        raise HTTPException(409, "The stop changed. Review recovery again.")
    response.headers["Cache-Control"] = "no-store"
    can_test = tool_sets.can_manage(db, current_user)
    custom = draft_call(db, current_user, payload.call, can_test)
    from preloop.api.auth.router import _resolve_user_permissions

    permissions = _resolve_user_permissions(current_user, db) if not custom else None
    try:
        rows = recovery_examples(
            db,
            current_user,
            active=set(halted),
            can_start_flow=permissions is None or "execute_flows" in permissions,
            selected=set(payload.scopes),
            can_test_tools=can_test,
            custom=custom,
        )
    except LookupError as exc:
        raise HTTPException(404, "Example unavailable") from exc
    return draft_view(db, current_user, rows, can_test)


@router.post("/deactivate", response_model=KillSwitchStatus)
@require_permission("manage_kill_switch")
def deactivate_kill_switch(
    payload: KillSwitchDeactivateRequest,
    request: Request,
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> KillSwitchStatus:
    """Re-enable one or more traffic scopes (staged recovery).

    Each scope lifts independently, so an operator can restore the gateway
    first, verify behavior, then tools, then flows — instead of one
    all-at-once un-halt. Deactivating a scope that is not halted is a
    no-op. Like activation, every transition is audited.
    """
    require_person(request, current_user)
    _ensure_toggle_authorized(db, current_user)
    scopes: List[str] = list(dict.fromkeys(payload.scopes))
    if not scopes:
        raise HTTPException(422, "Choose an area to resume.")
    if (
        payload.expected_account_id
        and payload.expected_account_id != current_user.account_id
    ):
        raise HTTPException(409, "The account changed. Review recovery again.")
    if payload.expected_activation is not None:
        # Keep the comparison and transition under the same account lock.
        crud_account_halt.lock_account(db, account_id=current_user.account_id)
        halted = crud_account_halt.snapshot_for_account(
            db, account_id=current_user.account_id
        )["scopes"]
        for scope in scopes:
            activated_at = halted.get(scope, {}).get("activated_at")
            if not activated_at or datetime.fromisoformat(
                activated_at
            ) != payload.expected_activation.get(scope):
                raise HTTPException(409, "The stop changed. Review recovery again.")
    crud_account_halt.transition_scopes(
        db,
        account_id=current_user.account_id,
        scopes=scopes,
        active=False,
        user_id=current_user.id,
        reason=payload.reason,
    )
    invalidate_kill_switch_cache(current_user.account_id)

    logger.warning(
        "KILL SWITCH DEACTIVATED: account=%s scopes=%s by=%s",
        current_user.account_id,
        scopes,
        current_user.id,
    )
    return _status_response(db, current_user.account_id)
