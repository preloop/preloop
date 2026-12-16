"""Account policy editing and preview; exporting does not install policy."""

import base64
import logging
from collections.abc import Sequence
from datetime import datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Body, Depends, Header, HTTPException, Query
from sqlalchemy.orm import Session

from preloop.api.auth.jwt import get_current_active_user
from preloop.api.common import get_account_for_user
from preloop.api.endpoints.agent_discovery import _runner_report_context
from preloop.models import models
from preloop.models.crud import (
    crud_bundle_revision,
    crud_claude_org_device,
    crud_extension_approval,
)
from preloop.models.crud import extension_enforcement_policy as policies
from preloop.models.crud import extension_policy_delivery as deliveries
from preloop.models.crud import extension_receipt as receipts
from preloop.models.db.session import get_db_session
from preloop.schemas.extension_policy import (
    DeliverySubmission,
    DeliverySummary,
    DeviceDelivery,
    DeviceOverlay,
    EnforcementPolicy,
    ExtensionEnforcement,
    ExtensionIdentity,
    Platform,
    PolicyUpdate,
    ReceiptPage,
    DeviceReceipt,
    RenderedOverlay,
)
from preloop.services.extension_enforcement_status import explain
from preloop.services.extension_policy_render import (
    NOTHING_TO_ENFORCE,
    TARGETS,
    RenderRefusalError,
    render_overlay,
)
from preloop.utils.audit import log_config_change
from preloop.utils.permissions import ensure_permission_in_oss, require_permission

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/agents/extension-policy", tags=["Extension enforcement"])
runner_router = APIRouter(tags=["Runner discovery"])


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
    before = policies.get(db, account_id=account.id, agent_kind=agent_kind)
    old_options = dict(before.options or {}) if before else {}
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
    _audit_policy_change(db, current_user, agent_kind, old_options, result)
    return result


def _audit_policy_change(
    db: Session,
    user: models.User,
    agent_kind: str,
    old_options: dict[str, Any],
    saved: EnforcementPolicy,
) -> None:
    """Record who changed the enforcement options; a failure never fails the call.

    Only the options and revision are logged. Marketplace sources can carry
    credentials in their headers, so they stay out of the audit row.

    Args:
        db: Active database session.
        user: The administrator who saved the policy.
        agent_kind: The agent the policy applies to.
        old_options: The options before the save; empty before the first save.
        saved: The policy as stored.
    """
    try:
        log_config_change(
            db,
            user=user,
            config_type="extension_enforcement_policy",
            action="updated",
            old_value={"agent_kind": agent_kind, "options": old_options},
            new_value={
                "agent_kind": agent_kind,
                "options": saved.options.model_dump(),
                "revision": saved.revision,
            },
        )
    except Exception as exc:
        logger.warning(
            "Enforcement policy audit row was not written: %s", type(exc).__name__
        )


@router.get(
    "/{agent_kind}/managed-settings",
    response_model=RenderedOverlay,
    responses={
        409: {"description": "Nothing to enforce or hook prerequisite missing"},
        422: {"description": "Unsafe marketplace lockout"},
    },
)
@require_permission("manage_own_agents")
def preview_policy(
    agent_kind: Literal["claude_code"],
    account: Annotated[models.Account, Depends(get_account_for_user)],
    platform: Platform = "darwin",
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> RenderedOverlay:
    """Render a reviewable drop-in; vendor-console delivery remains unverified.

    Read-only: members who onboard their own agents render it to apply the
    account's extension policy on their machine.
    """
    ensure_permission_in_oss(db, current_user, "manage_own_agents")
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
    will read anyway. ``remove`` only removes a file the device itself wrote;
    ``keep`` leaves whatever is there, because today's policy cannot be
    delivered automatically (for example header-bearing marketplace sources,
    which can carry secrets, or a policy the renderer refuses).
    """
    return _device_overlay(db, account, platform)


def _device_overlay(
    db: Session, account: models.Account, platform: Platform
) -> DeviceOverlay:
    """Build the overlay answer for one account and platform.

    Args:
        db: Database session.
        account: The account whose enforcement policy applies.
        platform: The device platform.

    Returns:
        What the device should hold at the managed overlay path.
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
            action="keep",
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
        if str(exc) == NOTHING_TO_ENFORCE:
            # An empty policy is not unsafe: devices clear the file they wrote,
            # or Claude Code would keep denying what was since approved.
            return DeviceOverlay(
                action="remove",
                platform=platform,
                target_path=target,
                reason="No extension restrictions are in effect",
            )
        return DeviceOverlay(
            action="keep", platform=platform, target_path=target, reason=str(exc)
        )
    return DeviceOverlay(
        action="write",
        platform=platform,
        target_path=rendered.target_path,
        settings_json=rendered.settings_json,
        policy_revision_hash=rendered.policy_revision_hash,
    )


def _record(
    db: Session,
    account: models.Account,
    agent_kind: str,
    payload: DeliverySubmission,
    source: UUID,
    *,
    runner: bool = False,
) -> DeviceDelivery:
    """Store one device report and return it."""
    from preloop.models.crud import (
        crud_expected_device,
        device_evidence,
        discovery_rule,
    )

    crud_expected_device.lock_account(db, account_id=account.id)
    current = None
    revision = None
    fp = payload.workstation_fingerprint
    if device_evidence.has_repair(db, account.id, fp):
        policy = _policy(db, account)
        revision = policy.revision
        if (
            policy.options.deliver_to_devices
            and fp
            not in crud_claude_org_device.verified_block_fingerprints(
                db, account_id=account.id
            )
        ):
            current = _current_hashes(db, account, policy).get(payload.platform)
    # Legacy reports retain the existing latest-only behavior until opt-in.
    rule = discovery_rule.get(db, account.id)
    history = bool(payload.event_id or revision is not None or (rule and rule.enabled))
    try:
        _, advanced = receipts.append(
            db,
            account_id=account.id,
            source_ref=source if history else None,
            runner=runner,
            event_id=payload.event_id,
            observed_at=payload.observed_at,
            current=current,
            revision=revision,
            agent_kind=agent_kind,
            workstation_fingerprint=payload.workstation_fingerprint,
            platform=payload.platform,
            state=payload.state,
            policy_revision_hash=payload.policy_revision_hash,
            reason=payload.reason,
            target_path=payload.target_path,
        )
        row = deliveries.latest(
            db, account_id=account.id, agent_kind=agent_kind, workstation_fingerprint=fp
        )
        if row is None:
            raise ValueError("Delivery is no longer available.")
        if advanced and runner and revision is not None:
            device_evidence.received(
                db,
                account.id,
                fp,
                receipt=row,
                current=current,
                revision=revision,
            )
    except ValueError as exc:
        db.rollback()
        raise HTTPException(409, str(exc)) from exc
    result = DeviceDelivery.model_validate(row)
    db.commit()
    return result


@router.post("/{agent_kind}/deliveries", response_model=DeviceDelivery)
@require_permission("manage_agents")
def report_delivery(
    agent_kind: Literal["claude_code"],
    payload: DeliverySubmission,
    account: Annotated[models.Account, Depends(get_account_for_user)],
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> DeviceDelivery:
    """Record an administrator's manual sync on a device.

    This report is self-asserted by an administrator. Resident runners report
    through ``/runners/{runner_id}/extension-enforcement/deliveries``, which
    binds the report to the runner's own device.
    """
    ensure_permission_in_oss(db, current_user, "manage_agents")
    return _record(db, account, agent_kind, payload, current_user.id)


@runner_router.get(
    "/runners/{runner_id}/extension-enforcement/device-overlay",
    response_model=DeviceOverlay,
)
def runner_device_overlay(
    platform: Platform,
    context: Annotated[
        tuple[models.FlowRunner, models.Account, models.User],
        Depends(_runner_report_context),
    ],
    db: Session = Depends(get_db_session),
) -> DeviceOverlay:
    """The managed overlay for a resident runner's device.

    The runner authenticates with its own credential, as for its delivery
    report, so a runner an organization bootstrap installed (it has no user
    session) also receives the overlay.

    Args:
        platform: The device platform.
        context: The runner, its account and registering user.
        db: Database session.

    Returns:
        What the device should hold at the managed overlay path.
    """
    _, account, _ = context
    return _device_overlay(db, account, platform)


@runner_router.post(
    "/runners/{runner_id}/extension-enforcement/deliveries",
    response_model=DeviceDelivery,
)
def report_runner_delivery(
    payload: DeliverySubmission,
    context: Annotated[
        tuple[models.FlowRunner, models.Account, models.User],
        Depends(_runner_report_context),
    ],
    db: Session = Depends(get_db_session),
) -> DeviceDelivery:
    """Record a runner's result for its own device only."""
    runner, account, _ = context
    if payload.workstation_fingerprint != runner.workstation_fingerprint:
        raise HTTPException(
            status_code=403, detail="A runner may only report its own device"
        )
    return _record(db, account, "claude_code", payload, runner.id, runner=True)


def _delivered_current(
    db: Session, account: models.Account, policy: EnforcementPolicy
) -> tuple[list[DeviceDelivery], set[str]]:
    """Return every device report and the fingerprints holding today's bytes."""
    hashes = _current_hashes(db, account, policy)
    org_devices = crud_claude_org_device.verified_block_fingerprints(
        db, account_id=account.id
    )
    devices = []
    for row in deliveries.list_for_account(
        db, account_id=account.id, agent_kind="claude_code"
    ):
        item = DeviceDelivery.model_validate(row)
        item.organization_block_reported = row.workstation_fingerprint in org_devices
        item.current = (
            not item.organization_block_reported
            and hashes.get(row.platform) is not None
            and row.state == "delivered"
            and row.policy_revision_hash == hashes.get(row.platform)
        )
        devices.append(item)
    return devices, {d.workstation_fingerprint for d in devices if d.current}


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
    devices, _ = _delivered_current(db, account, policy)
    governed = deliveries.devices_with_agent(
        db, account_id=account.id, agent_kind=agent_kind
    ) | {d.workstation_fingerprint for d in devices}
    return DeliverySummary(
        enabled=policy.options.deliver_to_devices,
        devices=devices,
        delivered_current=sum(d.current for d in devices),
        not_delivered=sum(d.state == "not_delivered" for d in devices),
        stale=sum(
            d.state == "delivered"
            and not d.current
            and not d.organization_block_reported
            for d in devices
        ),
        organization_source_unverified=sum(
            d.state == "delivered" and d.organization_block_reported for d in devices
        ),
        governed_devices=len(governed),
    )


def _cursor(row: models.ExtensionReceipt) -> str:
    """Encode the keyset position of one receipt."""
    raw = f"{row.observed_at.isoformat()}|{row.id}".encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _decode_cursor(value: str) -> tuple[datetime, UUID]:
    """Decode a cursor from ``_cursor`` or refuse it as a bad request."""
    try:
        padded = value + "=" * (-len(value) % 4)
        at, ident = base64.urlsafe_b64decode(padded).decode().split("|", 1)
        return datetime.fromisoformat(at), UUID(ident)
    except (ValueError, UnicodeDecodeError) as exc:
        raise HTTPException(status_code=400, detail="Invalid cursor") from exc


@router.get("/{agent_kind}/receipts", response_model=ReceiptPage)
@require_permission("view_agents")
def receipt_page(
    agent_kind: Literal["claude_code"],
    account: Annotated[models.Account, Depends(get_account_for_user)],
    fingerprint: Annotated[str | None, Query(max_length=128)] = None,
    cursor: Annotated[str | None, Query(max_length=200)] = None,
    limit: Annotated[int, Query(ge=1, le=receipts.MAX_PAGE)] = 50,
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> ReceiptPage:
    """Page the kept delivery receipts of this account, newest observed first.

    A receipt says what a device wrote, and ``source`` says whether the
    device's own runner credential or an administrator reported it. It never
    says that an extension was loaded or used.
    """
    ensure_permission_in_oss(db, current_user, "view_agents")
    rows = receipts.page(
        db,
        account_id=account.id,
        agent_kind=agent_kind,
        workstation_fingerprint=fingerprint,
        before=_decode_cursor(cursor) if cursor else None,
        limit=limit,
    )
    more = len(rows) > limit
    rows = rows[:limit]
    hashes = _current_hashes(db, account, _policy(db, account))
    items = []
    for row in rows:
        item = DeviceReceipt.model_validate(row)
        item.reason = receipts.safe_reason(row.reason)
        item.current = (
            row.result == "delivered"
            and row.policy_revision_hash is not None
            and row.policy_revision_hash == hashes.get(row.platform)
        )
        items.append(item)
    return ReceiptPage(
        items=items,
        total=receipts.count(
            db,
            account_id=account.id,
            agent_kind=agent_kind,
            workstation_fingerprint=fingerprint,
        ),
        next_cursor=_cursor(rows[-1]) if more and rows else None,
    )


@router.post("/status", response_model=list[ExtensionEnforcement])
@require_permission("view_agents")
def extension_statuses(
    identities: Annotated[list[ExtensionIdentity], Body(max_length=200)],
    account: Annotated[models.Account, Depends(get_account_for_user)],
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> list[ExtensionEnforcement]:
    """Say, for each identity, whether it is blocked, will be, or why not.

    Overlay hashes are rendered once per request, and only when a Claude Code
    identity needs them.
    """
    ensure_permission_in_oss(db, current_user, "view_agents")
    policy = _policy(db, account)
    current: set[str] = set()
    if any(i.agent_kind == "claude_code" for i in identities):
        _, current = _delivered_current(db, account, policy)
    states = {
        (a.agent_kind, a.extension_kind, a.extension_id): a.approval_state
        for a in crud_extension_approval.list_all(db, account_id=account.id)
    }
    return [
        explain(
            agent_kind=i.agent_kind,
            extension_kind=i.extension_kind,
            extension_id=i.extension_id,
            approval_state=states.get(
                (i.agent_kind, i.extension_kind, i.extension_id), "unknown"
            ),
            options=policy.options,
            installed_on=deliveries.devices_with_extension(
                db,
                account_id=account.id,
                agent_kind=i.agent_kind,
                extension_kind=i.extension_kind,
                extension_id=i.extension_id,
            ),
            delivered_current=current if i.agent_kind == "claude_code" else (),
        )
        for i in identities
    ]
