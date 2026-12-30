"""Admin API for Claude organizations delivered through org managed settings.

An account admin connects a Claude Team or Enterprise organization by its
UUID. The server mints the connection's binding key, and returns the JSON
the Claude admin pastes into claude.ai managed settings. From then on every
seat of that organization can call ``/anthropic/v1/*`` with its own Claude
subscription token; see :mod:`preloop.services.gateway_claude_seat_auth`.
Account admin only, the same rule as gateway identity providers. Create,
update and delete write audit rows.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Annotated, Any, List, Literal, Optional
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from preloop.api.endpoints.gateway_identity_providers import require_account_admin
from preloop.config import settings
from preloop.models import models
from preloop.models.crud import (
    crud_account,
    crud_api_key,
    crud_audit_log,
    crud_claude_org_connection,
    crud_claude_org_device,
    crud_claude_org_plugin_install,
    crud_discovery_device,
    crud_gateway_subject,
    crud_user,
)
from preloop.models.crud.claude_org_plugin_install import WINDOW as MISSING_WINDOW
from preloop.models.db.session import get_db_session
from preloop.schemas.invitation import InvitationEmailDelivery
from preloop.schemas.claude_org_connection import (
    ClaudeSeatInvite,
    ClaudeSeatPendingInvite,
    ClaudeOrgBlockSection,
    ClaudeOrgComposedSettings,
    ClaudeOrgConnectionCreate,
    ClaudeOrgConnectionRead,
    ClaudeOrgSeat,
    ClaudeOrgConnectionUpdate,
    ClaudeOrgSeatsOnRevision,
)
from preloop.schemas.claude_org_device import (
    ClaudeOrgDevicePage,
    ClaudeOrgDeviceRead,
    ClaudeOrgEnrollmentKey,
    ClaudeOrgEnrollmentKeyRevoked,
    ClaudeOrgOffboardResult,
)
from preloop.services import (
    claude_org_devices,
    extension_decision_set,
    gateway_claude_seat_auth,
)
from preloop.services.extension_policy_render import RenderRefusalError
from preloop.services.claude_org_settings import (
    NOTES,
    REVIEW_ITEMS_AS_OF,
    CompositionError,
    compose_connection_block,
    build_org_hooks_block,
    build_org_managed_settings,
)
from preloop.services.upstream_errors import is_transient_recorded_error

router = APIRouter(
    prefix="/account/claude-org-connections",
    tags=["Claude Organization Connections"],
)

AUDIT_CREATED = "claude_org_connection_created"
AUDIT_UPDATED = "claude_org_connection_updated"
AUDIT_DELETED = "claude_org_connection_deleted"


def _get_owned(
    db: Session, account_id: Any, connection_id: UUID, *, for_update: bool = False
) -> models.ClaudeOrgConnection:
    connection = crud_claude_org_connection.get_in_account(
        db, connection_id=connection_id, account_id=account_id, for_update=for_update
    )
    if connection is None:
        raise HTTPException(status_code=404, detail="Claude organization not found")
    return connection


def _binding_key_owner(db: Session, current_user: models.User) -> Any:
    """The account's primary user when active, otherwise the caller.

    The binding key must outlive the admin who happened to connect the
    organization, so it belongs to the account owner when there is one.
    """
    account = crud_account.get(db, id=current_user.account_id)
    owner_id = getattr(account, "primary_user_id", None)
    if owner_id is not None:
        owner = crud_user.get(db, id=owner_id)
        if owner is not None and owner.is_active:
            return owner.id
    return current_user.id


def _audit(
    db: Session, user: models.User, action: str, connection_id: Any, details: dict
) -> None:
    crud_audit_log.log_action(
        db,
        account_id=user.account_id,
        user_id=user.id,
        action=action,
        resource_type="claude_org_connection",
        resource_id=str(connection_id),
        status="success",
        details=details,
        commit=False,
    )


def _summary(connection: models.ClaudeOrgConnection) -> dict[str, Any]:
    return {
        "name": connection.name,
        "claude_organization_uuid": connection.claude_organization_uuid,
        "allowed_email_domains": list(connection.allowed_email_domains or []),
        "enabled": connection.enabled,
        "discovery_enabled": connection.discovery_enabled,
        "max_devices": connection.max_devices,
        "auto_invite": connection.auto_invite,
        "invite_claimed": connection.invite_claimed,
        "seat_invitation_domains": connection.seat_invitation_domains,
        "seat_invitation_role_id": str(connection.seat_invitation_role_id)
        if connection.seat_invitation_role_id
        else None,
        "bootstrap_mode": connection.bootstrap_mode,
        "hook_fail_mode": connection.hook_fail_mode,
        "allow_device_opt_out": connection.allow_device_opt_out,
        "decision_max_age_seconds": connection.decision_max_age_seconds,
        "block_sections": list(connection.block_sections or []),
        "telemetry_tool_details": connection.telemetry_tool_details,
    }


def _no_store(response: Response) -> None:
    """Keep a response carrying a key out of every cache."""
    response.headers["Cache-Control"] = "no-store"
    response.headers["Pragma"] = "no-cache"


def _utc(value: datetime) -> datetime:
    """Normalize database timestamps to UTC, including timezone-aware values."""
    return (
        value.astimezone(timezone.utc)
        if value.tzinfo
        else value.replace(tzinfo=timezone.utc)
    )


def _read_connection(
    connection: models.ClaudeOrgConnection,
    failure: tuple[int, str | None, datetime, int | None, str | None] | None,
    seats: tuple[int, datetime] | None = None,
    missing: Any = None,
) -> ClaudeOrgConnectionRead:
    """Add the latest routing failure and the seats seen to the admin response.

    The seat count is how an admin learns that the pasted settings took
    effect: a seat is recorded on its first request through the gateway.
    """
    result = ClaudeOrgConnectionRead.model_validate(connection)
    if failure is not None:
        count, detail, timestamp, status_code, error_type = failure
        result.failure_count, result.last_error = count, detail
        result.last_error_at = _utc(timestamp)
        result.last_error_status_code = status_code
        result.last_error_type = error_type
        if status_code is not None:
            result.last_error_transient = is_transient_recorded_error(
                status_code, detail
            )
    if seats is not None:
        result.seat_count, latest = seats
        result.last_seat_at = _utc(latest)
    if missing is not None:
        result.plugin_read_only_seats = missing.read_only
        result.plugin_not_installed_seats = missing.not_installed
        last = missing.last_seen_at
        result.plugin_missing_last_at = _utc(last) if last else None
    return result


#: How far back seats whose plugin could not run are counted.
PLUGIN_MISSING_WINDOW = MISSING_WINDOW


def _missing_summaries(
    db: Session, account_id: Any, connections: list[models.ClaudeOrgConnection]
) -> dict[str, Any]:
    return crud_claude_org_plugin_install.summaries(
        db,
        account_id=account_id,
        connection_ids=[row.id for row in connections],
        since=datetime.now(timezone.utc) - PLUGIN_MISSING_WINDOW,
    )


def _seat_summaries(
    db: Session, account_id: Any, connections: list[models.ClaudeOrgConnection]
) -> dict[str, tuple[int, datetime]]:
    return crud_gateway_subject.summaries_for_keys(
        db, account_id=account_id, api_key_ids=[row.api_key_id for row in connections]
    )


@router.get("", response_model=List[ClaudeOrgConnectionRead])
def list_claude_org_connections(
    current_user: models.User = Depends(require_account_admin),
    db: Session = Depends(get_db_session),
) -> List[ClaudeOrgConnectionRead]:
    """List the account's connected Claude organizations."""
    connections = crud_claude_org_connection.list_for_account(
        db, account_id=current_user.account_id
    )
    failures = crud_audit_log.claude_seat_failure_summaries(
        db,
        account_id=current_user.account_id,
        api_key_ids=[row.api_key_id for row in connections],
    )
    seats = _seat_summaries(db, current_user.account_id, connections)
    missing = _missing_summaries(db, current_user.account_id, connections)
    return [
        _read_connection(
            row,
            failures.get(str(row.api_key_id)),
            seats.get(str(row.api_key_id)),
            missing.get(str(row.id)),
        )
        for row in connections
    ]


#: 409 code when the organization is connected in another account.
CONNECTED_ELSEWHERE = "connected_in_another_account"


@router.post(
    "",
    response_model=ClaudeOrgConnectionRead,
    status_code=status.HTTP_201_CREATED,
    responses={
        409: {
            "description": (
                "Organization already connected to this account, or connected "
                "in another account and ``transfer`` was not confirmed "
                "(``detail.code`` is ``connected_in_another_account``)"
            )
        }
    },
)
def create_claude_org_connection(
    payload: ClaudeOrgConnectionCreate,
    current_user: models.User = Depends(require_account_admin),
    db: Session = Depends(get_db_session),
) -> ClaudeOrgConnectionRead:
    """Connect a Claude organization to the current account.

    The destination admin confirms when the organization is already connected
    elsewhere. Only an admin of the previous account can retire its connection.
    """
    if crud_claude_org_connection.get_for_account_org(
        db,
        account_id=current_user.account_id,
        claude_organization_uuid=payload.claude_organization_uuid,
    ):
        raise HTTPException(
            status_code=409, detail="This Claude organization is already connected"
        )
    if not payload.transfer and crud_claude_org_connection.enabled_elsewhere(
        db,
        account_id=current_user.account_id,
        claude_organization_uuid=payload.claude_organization_uuid,
    ):
        raise HTTPException(
            status_code=409,
            detail={
                "code": CONNECTED_ELSEWHERE,
                "message": (
                    "This Claude organization is connected in another Preloop "
                    "account. To move seats here, apply this account's managed "
                    "settings in Claude. Ask an admin of the previous account "
                    "to disable its connection when the move is complete."
                ),
            },
        )
    api_key, _secret = crud_api_key.create_runtime_key(
        db,
        name=f"Claude organization: {payload.name}",
        account_id=current_user.account_id,
        user_id=_binding_key_owner(db, current_user),
        scopes=[],
        context_data={"claude_organization_uuid": payload.claude_organization_uuid},
        commit=False,
    )
    try:
        connection = crud_claude_org_connection.create_for_account(
            db,
            account_id=current_user.account_id,
            api_key_id=api_key.id,
            fields=payload.model_dump(),
            commit=False,
        )
        _audit(db, current_user, AUDIT_CREATED, connection.id, _summary(connection))
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(
            status_code=409, detail="This Claude organization is already connected"
        ) from exc
    db.refresh(connection)
    gateway_claude_seat_auth.default_profile_cache.clear()
    return ClaudeOrgConnectionRead.model_validate(connection)


@router.patch("/{connection_id}", response_model=ClaudeOrgConnectionRead)
def update_claude_org_connection(
    connection_id: UUID,
    payload: ClaudeOrgConnectionUpdate,
    response: Response,
    current_user: models.User = Depends(require_account_admin),
    db: Session = Depends(get_db_session),
) -> ClaudeOrgConnectionRead:
    """Rename, change domains or policy, or enable and disable a connection.

    Turning ``discovery_enabled`` on (or re-enabling a connection that has
    it on) when there is no active org enrollment key mints one; the
    response carries it once. Disabling the
    connection revokes its enrollment keys and every device token, and asks
    its devices to offboard.
    """
    from preloop.models.crud.billing import billing

    billing.lock_account(db, str(current_user.account_id))
    connection = _get_owned(db, current_user.account_id, connection_id, for_update=True)
    changes = {k: v for k, v in payload.model_dump(exclude_unset=True).items()}
    if any(
        value is None
        for key, value in changes.items()
        if key != "seat_invitation_role_id"
    ):
        raise HTTPException(status_code=422, detail="Fields cannot be null")
    invitation_settings = {
        "auto_invite",
        "invite_claimed",
        "seat_invitation_domains",
        "seat_invitation_role_id",
    }
    if connection.auto_invite and connection.seat_invitation_domains is None:
        invitation_settings.add("allowed_email_domains")
    if invitation_settings & changes.keys() and changes != {"auto_invite": False}:
        from preloop.services.claude_seat_invitations import validate_inviter

        validate_inviter(
            db,
            current_user,
            changes.get("seat_invitation_role_id", connection.seat_invitation_role_id),
        )
        changes["seat_inviter_id"] = current_user.id
    was_enabled = connection.enabled
    crud_claude_org_connection.update_connection(
        db, connection=connection, fields=changes, commit=False
    )
    enrollment_key = None
    if was_enabled and not connection.enabled:
        claude_org_devices.retire_connection_credentials(
            db, connection=connection, actor_id=current_user.id
        )
    elif (
        connection.enabled
        and connection.discovery_enabled
        and (changes.get("discovery_enabled") is True or not was_enabled)
    ):
        enrollment_key = claude_org_devices.ensure_enrollment_key(
            db,
            connection=connection,
            owner_id=_binding_key_owner(db, current_user),
            actor_id=current_user.id,
        )
    if connection.enabled and "telemetry" in (connection.block_sections or []):
        # The ingest key is minted when the admin first picks the telemetry
        # section; it only reaches seats inside the composed block.
        claude_org_devices.ensure_telemetry_key(
            db,
            connection=connection,
            owner_id=_binding_key_owner(db, current_user),
            actor_id=current_user.id,
        )
    _audit(db, current_user, AUDIT_UPDATED, connection.id, _summary(connection))
    db.commit()
    db.refresh(connection)
    failures = crud_audit_log.claude_seat_failure_summaries(
        db, account_id=current_user.account_id, api_key_ids=[connection.api_key_id]
    )
    seats = _seat_summaries(db, current_user.account_id, [connection])
    missing = _missing_summaries(db, current_user.account_id, [connection])
    result = _read_connection(
        connection,
        failures.get(str(connection.api_key_id)),
        seats.get(str(connection.api_key_id)),
        missing.get(str(connection.id)),
    )
    if enrollment_key is not None:
        result.enrollment_key = enrollment_key
        _no_store(response)
    return result


@router.delete("/{connection_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_claude_org_connection(
    connection_id: UUID,
    current_user: models.User = Depends(require_account_admin),
    db: Session = Depends(get_db_session),
) -> None:
    """Disconnect; seats get 401 on their next request.

    The binding key is deactivated, not deleted, so usage and gateway
    subjects recorded under it stay readable.
    """
    connection = _get_owned(db, current_user.account_id, connection_id, for_update=True)
    api_key = crud_api_key.get(db, id=connection.api_key_id)
    summary = _summary(connection)
    claude_org_devices.retire_connection_credentials(
        db, connection=connection, actor_id=current_user.id
    )
    crud_claude_org_connection.delete_connection(
        db, connection=connection, commit=False
    )
    if api_key is not None:
        api_key.is_active = False
        db.add(api_key)
    _audit(db, current_user, AUDIT_DELETED, connection_id, summary)
    db.commit()


@router.get(
    "/{connection_id}/seats",
    response_model=List[ClaudeOrgSeat] | dict[str, int],
    response_model_exclude_unset=True,
)
def list_claude_org_seats(
    connection_id: UUID,
    current_user: models.User = Depends(require_account_admin),
    db: Session = Depends(get_db_session),
    cursor: Annotated[str | None, Query(pattern="^[0-9a-f]{64}$")] = None,
    limit: Annotated[int | None, Query(ge=1, le=200)] = None,
    count_only: bool = False,
) -> List[ClaudeOrgSeat] | dict[str, int]:
    """List observed plugin and routed seats, newest first."""
    from preloop.models.crud.claude_org_seat import observed_count, observed_seats

    connection = _get_owned(db, current_user.account_id, connection_id)
    if count_only:
        total = observed_count(db, connection)
        return {"matched": total, "total": total}
    return [
        ClaudeOrgSeat(
            email=row["email"],
            linked_user_id=row["linked_user_id"],
            first_seen_at=_utc(row["first_seen_at"]),
            last_seen_at=_utc(row["last_seen_at"]),
            identity_state="verified" if row["verified"] else "claimed",
            has_claimed_devices=row["has_claimed_devices"],
            **({"id": row["id"]} if limit or cursor else {}),
        )
        for row in observed_seats(db, connection, cursor=cursor, limit=limit or 200)
    ]


@router.post(
    "/{connection_id}/seat-invitations",
    response_model=InvitationEmailDelivery,
    responses={
        400: {"description": "A member or a pending invitation already uses the email"},
        402: {"description": "The seat limit or plan does not permit the invitation"},
        403: {"description": "The admin, selected role or email domain is not allowed"},
        404: {"description": "The connection or observed seat was not found"},
        409: {"description": "The connection or seat is ineligible or already invited"},
        429: {"description": "The hourly seat invitation limit was reached"},
    },
)
def invite_claude_org_seat(
    connection_id: UUID,
    payload: ClaudeSeatInvite,
    current_user: models.User = Depends(require_account_admin),
    db: Session = Depends(get_db_session),
) -> InvitationEmailDelivery:
    """Invite an observed seat using the connection's role and identity guards."""
    from preloop.services.claude_seat_invitations import invite_seat

    connection = _get_owned(db, current_user.account_id, connection_id)
    return invite_seat(
        db,
        connection,
        payload.email,
        actor=current_user,
        seat_confirmation=payload.seat_confirmation,
    )


@router.get(
    "/{connection_id}/seat-invitations", response_model=list[ClaudeSeatPendingInvite]
)
def pending_seat_invitations(
    connection_id: UUID,
    current_user: models.User = Depends(require_account_admin),
    db: Session = Depends(get_db_session),
) -> list[ClaudeSeatPendingInvite]:
    """List pending seat invitations, including seats outside the visible seat page."""
    from preloop.models.crud.claude_org_seat import pending_invitations

    connection = _get_owned(db, current_user.account_id, connection_id)
    return [
        ClaudeSeatPendingInvite.model_validate(row)
        for row in pending_invitations(db, connection)
    ]


@router.get(
    "/{connection_id}/managed-settings",
    response_model=ClaudeOrgComposedSettings,
    responses={409: {"description": "The extension policy cannot be composed"}},
)
def get_claude_org_managed_settings(
    connection_id: UUID,
    request: Request,
    response: Response,
    tools: Optional[bool] = None,
    routing: Optional[bool] = None,
    discovery: Optional[bool] = None,
    overlay: Optional[bool] = None,
    telemetry: Optional[bool] = None,
    current_user: models.User = Depends(require_account_admin),
    db: Session = Depends(get_db_session),
) -> ClaudeOrgComposedSettings:
    """The JSON for claude.ai > Claude Code > Managed settings.

    ``composed_settings`` is the one block to paste. A section flag that is
    omitted takes the connection's saved ``block_sections``. The block
    carries the org enrollment key, so the response is never cached.
    """
    connection = _get_owned(db, current_user.account_id, connection_id)
    base_url = (settings.preloop_url or "").strip().rstrip("/") or str(
        request.base_url
    ).rstrip("/")
    stored = set(connection.block_sections or [])
    chosen = [
        name
        for name, value in (
            ("tools", tools),
            ("routing", routing),
            ("discovery", discovery),
            ("overlay", overlay),
            ("telemetry", telemetry),
        )
        if (name in stored if value is None else value)
    ]
    if "local_setup" in stored and connection.bootstrap_mode == "auto":
        chosen.append("local_setup")
    connection_header = gateway_claude_seat_auth.connection_header_value(connection.id)
    try:
        block, created_at = compose_connection_block(db, connection, base_url, chosen)
    except (CompositionError, RenderRefusalError) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    counts = crud_claude_org_device.revision_counts(
        db, connection_id=connection.id, revision=block.revision
    )
    _no_store(response)
    return ClaudeOrgComposedSettings(
        tool_governance_settings=build_org_managed_settings(base_url),
        managed_settings=build_org_managed_settings(base_url, connection_header),
        hooks_block=build_org_hooks_block(),
        notes=list(NOTES),
        composed_settings=block.settings,
        revision=block.revision,
        sections=[
            ClaudeOrgBlockSection(
                id=row.id,
                enabled=row.enabled,
                keys=row.keys,
                review_items=row.review_items,
            )
            for row in block.sections
        ],
        warnings=block.warnings,
        seats_on_revision=ClaudeOrgSeatsOnRevision(**counts),
        block_copied_revision=connection.block_copied_revision,
        enrollment_key_created_at=_utc(created_at) if created_at else None,
        review_items_as_of=REVIEW_ITEMS_AS_OF,
        initial_bootstrap_mode=(
            "auto"
            if settings.claude_org_auto_bootstrap_pilot.strip().lower()
            == connection.claude_organization_uuid
            else "offer"
        ),
    )


# --------------------------------------------------------------------------
# Devices enrolled through the Preloop plugin (issue #2864)
# --------------------------------------------------------------------------


def _get_device(
    db: Session,
    connection: models.ClaudeOrgConnection,
    device_id: UUID,
    *,
    for_update: bool = False,
) -> models.ClaudeOrgDevice:
    device = crud_claude_org_device.get_in_connection(
        db, device_id=device_id, connection_id=connection.id, for_update=for_update
    )
    if device is None:
        raise HTTPException(status_code=404, detail="Device not found")
    return device


def _device_read(device: models.ClaudeOrgDevice) -> ClaudeOrgDeviceRead:
    result = ClaudeOrgDeviceRead.model_validate(device)
    result.member = device.member_user_id is not None
    result.has_runner = device.runner_id is not None
    return result


def _device_refused(exc: claude_org_devices.DeviceRefusedError) -> HTTPException:
    return HTTPException(status_code=exc.status_code, detail={"code": exc.code})


@router.get("/{connection_id}/devices", response_model=ClaudeOrgDevicePage)
def list_claude_org_devices(
    connection_id: UUID,
    identity_state: Optional[Literal["claimed", "verified", "rejected"]] = None,
    bootstrap_state: Optional[str] = Query(default=None, max_length=24),
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    current_user: models.User = Depends(require_account_admin),
    db: Session = Depends(get_db_session),
) -> ClaudeOrgDevicePage:
    """Devices that claimed a token through this connection, last seen first.

    Devices asked to offboard more than 30 days ago are completed first.
    """
    connection = _get_owned(db, current_user.account_id, connection_id)
    if claude_org_devices.force_stale_offboards(db, connection_id=connection.id):
        db.commit()
    rows, total = crud_claude_org_device.list_for_connection(
        db,
        connection_id=connection.id,
        identity_state=identity_state,
        bootstrap_state=bootstrap_state,
        limit=limit,
        offset=offset,
    )
    inventory_keys = [extension_decision_set.device_fingerprint(row) for row in rows]
    labels = crud_discovery_device.labels(
        db, account_id=current_user.account_id, fingerprints=inventory_keys
    )
    items = [_device_read(row) for row in rows]
    for item, inventory_key in zip(items, inventory_keys, strict=True):
        item.device_label = labels.get(inventory_key)
    return ClaudeOrgDevicePage(
        items=items,
        capacity=claude_org_devices.device_capacity(db, connection=connection),
        bootstrap_counts=crud_claude_org_device.bootstrap_counts(
            db, connection_id=connection.id
        ),
        total=total,
        limit=limit,
        offset=offset,
    )


@router.post(
    "/{connection_id}/devices/{device_id}/verify", response_model=ClaudeOrgDeviceRead
)
def verify_claude_org_device(
    connection_id: UUID,
    device_id: UUID,
    current_user: models.User = Depends(require_account_admin),
    db: Session = Depends(get_db_session),
) -> ClaudeOrgDeviceRead:
    """Confirm a claimed device's seat."""
    connection = _get_owned(db, current_user.account_id, connection_id)
    device = _get_device(db, connection, device_id)
    try:
        claude_org_devices.verify_by_admin(db, device=device, actor_id=current_user.id)
    except claude_org_devices.DeviceRefusedError as exc:
        raise _device_refused(exc) from None
    db.commit()
    db.refresh(device)
    if device.member_user_id is None and device.seat_email:
        from preloop.services.claude_seat_invitations import maybe_invite

        maybe_invite(db, connection, device.seat_email)
    return _device_read(device)


@router.post(
    "/{connection_id}/devices/{device_id}/reject", response_model=ClaudeOrgDeviceRead
)
def reject_claude_org_device(
    connection_id: UUID,
    device_id: UUID,
    current_user: models.User = Depends(require_account_admin),
    db: Session = Depends(get_db_session),
) -> ClaudeOrgDeviceRead:
    """Reject a device: its token stops working and it cannot claim again."""
    connection = _get_owned(db, current_user.account_id, connection_id)
    device = _get_device(db, connection, device_id)
    claude_org_devices.reject_device(db, device=device, actor_id=current_user.id)
    db.commit()
    db.refresh(device)
    return _device_read(device)


@router.post(
    "/{connection_id}/devices/offboard-all", response_model=ClaudeOrgOffboardResult
)
def offboard_all_claude_org_devices(
    connection_id: UUID,
    current_user: models.User = Depends(require_account_admin),
    db: Session = Depends(get_db_session),
) -> ClaudeOrgOffboardResult:
    """Ask every device of the connection to remove itself."""
    connection = _get_owned(db, current_user.account_id, connection_id)
    rows = crud_claude_org_device.all_for_connection(
        db, connection_id=connection.id, for_update=True
    )
    changed = claude_org_devices.request_offboard(
        db, devices=rows, actor_id=current_user.id
    )
    db.commit()
    return ClaudeOrgOffboardResult(offboarding=changed)


@router.post(
    "/{connection_id}/devices/{device_id}/offboard",
    response_model=ClaudeOrgDeviceRead,
)
def offboard_claude_org_device(
    connection_id: UUID,
    device_id: UUID,
    current_user: models.User = Depends(require_account_admin),
    db: Session = Depends(get_db_session),
) -> ClaudeOrgDeviceRead:
    """Ask one device to remove itself at its next contact.

    It confirms with a status post of ``offboarded``; a device that never
    confirms is completed after 30 days.
    """
    connection = _get_owned(db, current_user.account_id, connection_id)
    device = _get_device(db, connection, device_id, for_update=True)
    claude_org_devices.request_offboard(db, devices=[device], actor_id=current_user.id)
    db.commit()
    db.refresh(device)
    return _device_read(device)


@router.post(
    "/{connection_id}/enrollment-key/rotate", response_model=ClaudeOrgEnrollmentKey
)
def rotate_claude_org_enrollment_key(
    connection_id: UUID,
    response: Response,
    current_user: models.User = Depends(require_account_admin),
    db: Session = Depends(get_db_session),
) -> ClaudeOrgEnrollmentKey:
    """Mint a new org enrollment key; the replaced key works for 7 more days.

    The admin can copy the new key in the composed managed settings block.
    """
    connection = _get_owned(db, current_user.account_id, connection_id, for_update=True)
    if not connection.enabled:
        raise HTTPException(status_code=409, detail="Connection is disabled")
    secret, previous_expires_at = claude_org_devices.rotate_enrollment_key(
        db,
        connection=connection,
        owner_id=_binding_key_owner(db, current_user),
        actor_id=current_user.id,
    )
    db.commit()
    _no_store(response)
    return ClaudeOrgEnrollmentKey(
        enrollment_key=secret, previous_expires_at=previous_expires_at
    )


@router.post(
    "/{connection_id}/enrollment-key/revoke",
    response_model=ClaudeOrgEnrollmentKeyRevoked,
)
def revoke_claude_org_enrollment_key(
    connection_id: UUID,
    current_user: models.User = Depends(require_account_admin),
    db: Session = Depends(get_db_session),
) -> ClaudeOrgEnrollmentKeyRevoked:
    """Deactivate the current and the previous org enrollment key at once.

    Devices that already hold a token keep it; new devices cannot claim.
    """
    connection = _get_owned(db, current_user.account_id, connection_id, for_update=True)
    revoked = claude_org_devices.revoke_enrollment_keys(
        db, connection=connection, actor_id=current_user.id
    )
    db.commit()
    return ClaudeOrgEnrollmentKeyRevoked(revoked=revoked)
