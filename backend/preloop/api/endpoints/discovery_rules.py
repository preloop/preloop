"""Opt-in discovery routing and independent device follow-up."""

from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Path, Query
from sqlalchemy.orm import Session

from preloop.api.auth.jwt import get_current_active_user
from preloop.api.common import get_account_for_user
from preloop.api.endpoints.console_navigation import operator_id
from preloop.api.endpoints import extension_policy
from preloop.models import models
from preloop.models.crud import (
    console_preference,
    crud_expected_device,
    device_evidence,
    discovery_rule,
)
from preloop.models.db.session import get_db_session
from preloop.schemas.agent_discovery import AGENT_KIND_PATTERN, HEX_SHA256_PATTERN
from preloop.schemas.discovery_rule import (
    Assignment,
    DiscoveryRuleChange,
    DiscoveryRuleDraft,
)
from preloop.utils.permissions import ensure_permission_in_oss, require_permission


def _frame(
    user: models.User = Depends(get_current_active_user),
    operator: UUID | None = Depends(operator_id),
    db: Session = Depends(get_db_session),
) -> None:
    """Require the active operator's opt-in and a personal console session."""
    frame = console_preference.get(db, user, operator).frame
    if not frame or not frame.new_console:
        raise HTTPException(403, "Open the new console to review discovery.")


router = APIRouter(prefix="/agents", tags=["Discovery"], dependencies=[Depends(_frame)])
Fingerprint = Annotated[str, Path(pattern=HEX_SHA256_PATTERN)]


@router.get("/discovery-rule")
@require_permission("manage_agents")
def read_discovery_rule(
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> dict[str, Any]:
    """Get the saved rule, workflow choices and open count."""
    ensure_permission_in_oss(db, current_user, "manage_agents")
    return discovery_rule.read(db, current_user)


@router.post("/discovery-rule/preview")
@require_permission("manage_agents")
def preview_discovery_rule(
    payload: DiscoveryRuleDraft,
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> dict[str, Any]:
    """Preview only safe counts and settings without running a check."""
    ensure_permission_in_oss(db, current_user, "manage_agents")
    try:
        return discovery_rule.preview(db, current_user, payload)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.put("/discovery-rule")
@require_permission("manage_agents")
def save_discovery_rule(
    payload: DiscoveryRuleChange,
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> dict[str, Any]:
    """Recheck the preview and atomically route the selected backlog."""
    ensure_permission_in_oss(db, current_user, "manage_agents")
    try:
        discovery_rule.save(db, current_user, payload.draft, payload.token)
        result = discovery_rule.read(db, current_user)
        db.commit()
        return result
    except ValueError as exc:
        db.rollback()
        raise HTTPException(409, str(exc)) from exc


@router.get("/discovery-types/{agent_kind}")
@require_permission("view_agents")
def discovery_type(
    agent_kind: Annotated[str, Path(pattern=AGENT_KIND_PATTERN)],
    count: bool = False,
    cursor: UUID | None = None,
    review_id: UUID | None = None,
    limit: int = Query(default=10, ge=1, le=50),
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> dict[str, Any]:
    """Read an independent scope summary or one keyset page of installations."""
    from preloop.models.crud import crud_agent_approval, discovery_review

    ensure_permission_in_oss(db, current_user, "view_agents")
    if not discovery_rule.eligible(db, current_user, "view_agents"):
        raise HTTPException(403, "Cannot read this inventory.")
    try:
        if count:
            return crud_agent_approval.type_scope(
                db,
                account_id=current_user.account_id,
                actor=current_user.id,
                agent_kind=agent_kind,
                review_id=review_id,
            )
        if review_id:
            discovery_review.require_waiting(
                db,
                current_user.account_id,
                current_user.id,
                review_id,
                (agent_kind, "agent", ""),
            )
        return crud_agent_approval.type_page(
            db,
            viewer=current_user,
            account_id=current_user.account_id,
            agent_kind=agent_kind,
            cursor=cursor,
            limit=limit,
        )
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


def _device(
    db: Session, user: models.User, account: models.Account, fingerprint: str
) -> dict[str, Any]:
    """Compare only renderable platform settings, never return the settings."""
    if user.account_id != account.id or not discovery_rule.eligible(
        db, user, "view_agents"
    ):
        raise HTTPException(403, "You cannot check this device.")
    policy = extension_policy._policy(db, account)
    hashes = (
        extension_policy._current_hashes(db, account, policy)
        if policy.options.deliver_to_devices
        else {}
    )
    from preloop.services.discovery_coverage import fleet_coverage

    try:
        return device_evidence.read(
            db,
            user,
            fingerprint,
            hashes=hashes,
            revision=policy.revision,
            manage=discovery_rule.eligible(db, user),
            roster=discovery_rule.can_view_roster(db, user)
            and not fleet_coverage(db, user).unavailable,
        )
    except LookupError as exc:
        raise HTTPException(404, "Device not found") from exc


@router.get("/discovery-devices/{fingerprint}/evidence")
@require_permission("view_agents")
def device_proof(
    fingerprint: Fingerprint,
    account: models.Account = Depends(get_account_for_user),
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> dict[str, Any]:
    """Read evidence and a scoped repair preview."""
    ensure_permission_in_oss(db, current_user, "view_agents")
    return _device(db, current_user, account, fingerprint)


@router.put("/discovery-devices/{fingerprint}/follow-up")
@require_permission("manage_agents")
def assign_device(
    fingerprint: Fingerprint,
    payload: Assignment,
    account: models.Account = Depends(get_account_for_user),
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> dict[str, Any]:
    """Recheck the recipient and unresolved revision, then verify the Inbox row."""
    ensure_permission_in_oss(db, current_user, "manage_agents")
    crud_expected_device.lock_account(db, account_id=current_user.account_id)
    try:
        facts = _device(db, current_user, account, fingerprint)
        row = device_evidence.assign(db, current_user, payload, facts)
        result = dict(
            id=row.id,
            state=row.state,
            fingerprint=row.subject,
            reason=row.facts["reason"],
            recipient_id=row.recipient_id,
        )
        db.commit()
        return result
    except ValueError as exc:
        db.rollback()
        raise HTTPException(409, str(exc)) from exc
