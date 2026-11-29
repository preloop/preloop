"""Account policy editing and preview; exporting does not install policy."""

from collections.abc import Sequence
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Path
from sqlalchemy.orm import Session

from preloop.api.auth.jwt import get_current_active_user
from preloop.api.common import get_account_for_user
from preloop.models import models
from preloop.models.crud import crud_bundle_revision, crud_extension_approval
from preloop.models.crud import extension_enforcement_policy as policies
from preloop.models.crud import extension_policy_delivery as deliveries
from preloop.models.db.session import get_db_session
from preloop.schemas.extension_policy import (
    DeliveryReport,
    DeliverySummary,
    DeviceDelivery,
    DeviceOverlay,
    EnforcementPolicy,
    ExtensionEnforcement,
    Platform,
    PolicyUpdate,
    RenderedOverlay,
)
from preloop.services.extension_enforcement_status import explain
from preloop.services.extension_policy_render import (
    TARGETS,
    RenderRefusalError,
    render_overlay,
)
from preloop.utils.permissions import ensure_permission_in_oss, require_permission

router = APIRouter(prefix="/agents/extension-policy", tags=["Extension enforcement"])


@router.get("/{agent_kind}", response_model=EnforcementPolicy)
@require_permission("manage_agents")
def get_policy(
    agent_kind: Literal["claude_code"],
    account: Annotated[models.Account, Depends(get_account_for_user)],
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> EnforcementPolicy:
    """Return policy to administrators; marketplace headers may contain secrets."""
    ensure_permission_in_oss(db, current_user, "manage_agents")
    row = policies.get(db, account_id=account.id, agent_kind=agent_kind)
    return EnforcementPolicy.model_validate(row) if row else EnforcementPolicy()


@router.put(
    "/{agent_kind}",
    response_model=EnforcementPolicy,
    responses={409: {"description": "Stale revision"}},
)
@require_permission("manage_agents")
def put_policy(
    agent_kind: Literal["claude_code"],
    payload: PolicyUpdate,
    account: Annotated[models.Account, Depends(get_account_for_user)],
    if_match: Annotated[str, Header(pattern=r"^(0|[1-9][0-9]{0,9})$")],
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> EnforcementPolicy:
    """Replace the whole document only if its revision still matches."""
    ensure_permission_in_oss(db, current_user, "manage_agents")
    try:
        row = policies.upsert(
            db,
            account_id=account.id,
            agent_kind=agent_kind,
            payload=payload,
            expected_revision=int(if_match),
            user_id=current_user.id,
        )
    except ValueError as exc:
        db.rollback()
        raise HTTPException(409, str(exc)) from exc
    result: EnforcementPolicy = EnforcementPolicy.model_validate(row)
    db.commit()
    return result


@router.get(
    "/{agent_kind}/managed-settings",
    response_model=RenderedOverlay,
    responses={
        409: {"description": "Nothing to enforce or hook prerequisite missing"},
        422: {"description": "Unsafe marketplace lockout"},
    },
)
@require_permission("manage_agents")
def preview_policy(
    agent_kind: Literal["claude_code"],
    account: Annotated[models.Account, Depends(get_account_for_user)],
    platform: Platform = "darwin",
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> RenderedOverlay:
    """Render a reviewable drop-in; vendor-console delivery remains unverified."""
    ensure_permission_in_oss(db, current_user, "manage_agents")
    row = policies.get(db, account_id=account.id, agent_kind=agent_kind)
    policy = EnforcementPolicy.model_validate(row) if row else EnforcementPolicy()
    approvals = crud_extension_approval.list_all(db, account_id=account.id)
    try:
        return _render(db, account, policy, approvals, platform)
    except RenderRefusalError as exc:
        raise HTTPException(exc.status_code, str(exc)) from exc


def _policy(db: Session, account: models.Account) -> EnforcementPolicy:
    """Return the saved Claude Code policy or the all-off defaults."""
    row = policies.get(db, account_id=account.id, agent_kind="claude_code")
    return EnforcementPolicy.model_validate(row) if row else EnforcementPolicy()


def _render(
    db: Session,
    account: models.Account,
    policy: EnforcementPolicy,
    approvals: Sequence[models.ExtensionApproval],
    platform: Platform,
) -> RenderedOverlay:
    """Render the overlay exactly as preview and device delivery see it.

    Raises:
        RenderRefusalError: Nothing to enforce or an unsafe policy.
    """
    hook_registered = any(
        b.app_id == "claude-code" and b.platform == platform
        for b in crud_bundle_revision.list_active(db, account_id=account.id)
    )
    return render_overlay(
        policy, approvals, platform=platform, hook_registered=hook_registered
    )


def _current_hashes(
    db: Session, account: models.Account, policy: EnforcementPolicy
) -> dict[str, str]:
    """Return today's overlay hash per platform, skipping refused renders."""
    approvals = list(crud_extension_approval.list_all(db, account_id=account.id))
    hashes: dict[str, str] = {}
    for platform in TARGETS:
        try:
            rendered = _render(db, account, policy, approvals, platform)  # type: ignore[arg-type]
        except RenderRefusalError:
            continue
        hashes[platform] = rendered.policy_revision_hash
    return hashes


@router.get("/{agent_kind}/device-overlay", response_model=DeviceOverlay)
def device_overlay(
    agent_kind: Literal["claude_code"],
    account: Annotated[models.Account, Depends(get_account_for_user)],
    platform: Platform,
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> DeviceOverlay:
    """Tell a governed device what to hold at the managed overlay path.

    Any member's device may ask: the bytes are what Claude Code on that device
    will read anyway. Policies with header-bearing marketplace sources are
    never delivered automatically, because those headers can carry secrets.
    """
    policy = _policy(db, account)
    target = TARGETS[platform]
    if not policy.options.deliver_to_devices:
        return DeviceOverlay(
            action="remove",
            platform=platform,
            target_path=target,
            reason="Enforcement delivery is off for this account",
        )
    if policy.options.restrict_marketplaces and any(
        getattr(m.source, "headers", None) for m in policy.marketplaces
    ):
        return DeviceOverlay(
            action="remove",
            platform=platform,
            target_path=target,
            reason=(
                "A marketplace source carries request headers; export and "
                "install this policy by hand"
            ),
        )
    approvals = list(crud_extension_approval.list_all(db, account_id=account.id))
    try:
        rendered = _render(db, account, policy, approvals, platform)
    except RenderRefusalError as exc:
        return DeviceOverlay(
            action="remove", platform=platform, target_path=target, reason=str(exc)
        )
    return DeviceOverlay(
        action="write",
        platform=platform,
        target_path=rendered.target_path,
        settings_json=rendered.settings_json,
        policy_revision_hash=rendered.policy_revision_hash,
    )


@router.post("/{agent_kind}/deliveries", response_model=DeviceDelivery)
def report_delivery(
    agent_kind: Literal["claude_code"],
    payload: DeliveryReport,
    account: Annotated[models.Account, Depends(get_account_for_user)],
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> DeviceDelivery:
    """Record what a device wrote, removed or could not write."""
    row = deliveries.record(
        db,
        account_id=account.id,
        agent_kind=agent_kind,
        workstation_fingerprint=payload.workstation_fingerprint,
        platform=payload.platform,
        state=payload.state,
        policy_revision_hash=payload.policy_revision_hash,
        reason=payload.reason,
        target_path=payload.target_path,
    )
    result = DeviceDelivery.model_validate(row)
    db.commit()
    return result


@router.get("/{agent_kind}/deliveries", response_model=DeliverySummary)
@require_permission("view_agents")
def delivery_summary(
    agent_kind: Literal["claude_code"],
    account: Annotated[models.Account, Depends(get_account_for_user)],
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> DeliverySummary:
    """Count devices holding today's overlay, an older one, or none."""
    ensure_permission_in_oss(db, current_user, "view_agents")
    policy = _policy(db, account)
    hashes = _current_hashes(db, account, policy)
    devices = []
    for row in deliveries.list_for_account(
        db, account_id=account.id, agent_kind=agent_kind
    ):
        item = DeviceDelivery.model_validate(row)
        item.current = (
            row.state == "delivered"
            and row.policy_revision_hash == hashes.get(row.platform)
        )
        devices.append(item)
    governed = deliveries.devices_with_agent(
        db, account_id=account.id, agent_kind=agent_kind
    ) | {d.workstation_fingerprint for d in devices}
    return DeliverySummary(
        enabled=policy.options.deliver_to_devices,
        devices=devices,
        delivered_current=sum(d.current for d in devices),
        not_delivered=sum(d.state == "not_delivered" for d in devices),
        stale=sum(d.state == "delivered" and not d.current for d in devices),
        governed_devices=len(governed),
    )


@router.get(
    "/status/{agent_kind}/{extension_kind}/{extension_id}",
    response_model=ExtensionEnforcement,
)
@require_permission("view_agents")
def extension_status(
    account: Annotated[models.Account, Depends(get_account_for_user)],
    agent_kind: str = Path(pattern=r"^[a-z0-9][a-z0-9_\-]{0,63}$"),
    extension_kind: Literal[
        "plugin", "skill", "hook", "command", "mcp_server"
    ] = Path(),
    extension_id: str = Path(max_length=128),
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> ExtensionEnforcement:
    """Say whether this identity is blocked, will be, or why it cannot be."""
    ensure_permission_in_oss(db, current_user, "view_agents")
    policy = _policy(db, account)
    approval = crud_extension_approval.get(
        db,
        account_id=account.id,
        agent_kind=agent_kind,
        extension_kind=extension_kind,
        extension_id=extension_id,
    )
    hashes = _current_hashes(db, account, policy)
    current = {
        row.workstation_fingerprint
        for row in deliveries.list_for_account(
            db, account_id=account.id, agent_kind="claude_code"
        )
        if row.state == "delivered"
        and row.policy_revision_hash == hashes.get(row.platform)
    }
    return explain(
        agent_kind=agent_kind,
        extension_kind=extension_kind,
        extension_id=extension_id,
        approval_state=approval.approval_state if approval else "unknown",
        options=policy.options,
        installed_on=deliveries.devices_with_extension(
            db,
            account_id=account.id,
            agent_kind=agent_kind,
            extension_kind=extension_kind,
            extension_id=extension_id,
        ),
        delivered_current=current if agent_kind == "claude_code" else (),
    )
