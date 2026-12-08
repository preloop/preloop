"""Org enrollment keys and device identity for Claude organizations (#2864).

The Preloop plugin is force-enabled on every seat by the organization's
managed settings, which also carry the connection's org enrollment key
(``enro_``). On its first session the plugin trades that key for a device
token (``cod_``) at :func:`claim_device`. This module owns both credentials:

* Enrollment keys: at most two active per connection, the current one (no
  expiry) and the previous one, which :func:`rotate_enrollment_key` gives
  seven days so seats can pick up the newly pasted block.
  :func:`revoke_enrollment_keys` kills both.
* Device tokens: one per device row. A repeated claim replaces the token,
  so a copied token dies when the real device next claims.

Identity starts ``claimed``. :func:`verify_from_gateway` moves it to
``verified`` when a routed request with a validated seat token carries the
same Claude Code session id for the same email, and to ``rejected`` when the
email contradicts the claim. Telemetry never verifies: the ingest key rides in
the same block, so any member could post an event naming any email.

Both credentials authenticate against hashed ``api_key`` rows. The admin
composer can retrieve the current enrollment key from its encrypted copy.
"""

from __future__ import annotations

import logging
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from sqlalchemy.orm import Session

from preloop.api.auth.key_scopes import (
    CLAUDE_ORG_DEVICE_SCOPE,
    CLAUDE_ORG_ENROLLMENT_SCOPE,
    TELEMETRY_INGEST_SCOPE,
)
from preloop.models import models
from preloop.models.crud.claude_org_device import OFFBOARD_CONNECTION_RETIRED
from preloop.models.crud import (
    crud_api_key,
    crud_audit_log,
    crud_claude_org_connection,
    crud_claude_org_device,
    crud_discovered_extension,
    crud_gateway_subject,
    crud_user,
)
from preloop.services import extension_decision_set
from preloop.schemas.claude_org_device import (
    BOOTSTRAP_REASONS,
    ClaudeOrgDeviceClaim,
)

logger = logging.getLogger(__name__)

#: ``context_data`` key naming the connection of an enrollment key.
CONNECTION_CONTEXT = "claude_org_connection_id"
#: ``context_data`` key naming the device of a device token.
DEVICE_CONTEXT = "claude_org_device_id"
#: How long a rotated-out enrollment key keeps working.
ROTATION_GRACE = timedelta(days=7)
#: Devices one seat email may hold on a connection.
MAX_DEVICES_PER_EMAIL = 5

ENROLLMENT_KEY_PREFIX = "enro_"
DEVICE_TOKEN_PREFIX = "cod_"
#: Telemetry ingest key minted for a connection (issue #2869).
TELEMETRY_KEY_PREFIX = "otel_"

AUDIT_RESOURCE = "claude_org_device"
AUDIT_CLAIMED = "claude_org_device_claimed"
AUDIT_CLAIM_REFUSED = "claude_org_device_claim_refused"
AUDIT_VERIFIED = "claude_org_device_verified"
AUDIT_REJECTED = "claude_org_device_rejected"
AUDIT_OFFBOARD_REQUESTED = "claude_org_device_offboard_requested"
AUDIT_OFFBOARDED = "claude_org_device_offboarded"
AUDIT_STATUS = "claude_org_device_status"
AUDIT_KEY_MINTED = "claude_org_enrollment_key_minted"
AUDIT_KEY_ROTATED = "claude_org_enrollment_key_rotated"
AUDIT_KEY_REVOKED = "claude_org_enrollment_key_revoked"
AUDIT_TELEMETRY_KEY_MINTED = "claude_org_telemetry_key_minted"
AUDIT_CONNECTION_SUPERSEDED = "claude_org_connection_superseded"


def utcnow() -> datetime:
    """Current UTC time; patched by tests that freeze time."""
    return datetime.now(timezone.utc)


class DeviceRefusedError(Exception):
    """A device request refused with a stable reason code.

    Attributes:
        status_code: HTTP status to return.
        code: Reason code (``org_mismatch``, ``device_limit``, ...).
    """

    def __init__(self, status_code: int, code: str) -> None:
        super().__init__(code)
        self.status_code = status_code
        self.code = code


@dataclass(frozen=True)
class ClaimResult:
    """Outcome of a successful claim.

    Attributes:
        device: The device row.
        token: Plaintext device token, shown once.
    """

    device: models.ClaudeOrgDevice
    token: str


def _naive(value: datetime) -> datetime:
    """``api_key.expires_at`` is naive UTC."""
    return value.astimezone(timezone.utc).replace(tzinfo=None)


# --------------------------------------------------------------------------
# Enrollment keys
# --------------------------------------------------------------------------


def _active_keys(
    db: Session, *, connection: models.ClaudeOrgConnection, scope: str
) -> list[models.ApiKey]:
    rows = crud_api_key.list_active_by_context_value(
        db,
        account_id=connection.account_id,
        context_key=CONNECTION_CONTEXT,
        value=str(connection.id),
        scopes=[scope],
    )
    return [row for row in rows if not row.is_expired]


def active_enrollment_keys(
    db: Session, *, connection: models.ClaudeOrgConnection
) -> list[models.ApiKey]:
    """The connection's usable enrollment keys, newest first.

    Args:
        db: Database session.
        connection: The connection.

    Returns:
        Active, unexpired keys with the enrollment scope (at most two).
    """
    return _active_keys(db, connection=connection, scope=CLAUDE_ORG_ENROLLMENT_SCOPE)


def active_telemetry_keys(
    db: Session, *, connection: models.ClaudeOrgConnection
) -> list[models.ApiKey]:
    """The connection's usable telemetry ingest keys, newest first (#2869).

    Args:
        db: Database session.
        connection: The connection.

    Returns:
        Active, unexpired ``telemetry:ingest`` keys bound to the connection
        (at most two: current and, after a rotation, previous).
    """
    return _active_keys(db, connection=connection, scope=TELEMETRY_INGEST_SCOPE)


def _mint_telemetry_key(
    db: Session, *, connection: models.ClaudeOrgConnection, owner_id: Any
) -> str:
    _key, secret = crud_api_key.create_runtime_key(
        db,
        name=f"Claude organization telemetry: {connection.name}",
        account_id=connection.account_id,
        user_id=owner_id,
        scopes=[TELEMETRY_INGEST_SCOPE],
        context_data={CONNECTION_CONTEXT: str(connection.id)},
        key_value=f"{TELEMETRY_KEY_PREFIX}{secrets.token_urlsafe(32)}",
        commit=False,
    )
    crud_claude_org_connection.store_telemetry_key(db, connection, secret)
    return secret


def ensure_telemetry_key(
    db: Session,
    *,
    connection: models.ClaudeOrgConnection,
    owner_id: Any,
    actor_id: Any,
) -> bool:
    """Mint the connection's telemetry ingest key when it has none.

    The key can only post telemetry, and the receiver accepts from it only
    events stamped with the connection's organization. It is rotated and
    revoked together with the enrollment key.

    Args:
        db: Database session (not committed).
        connection: The connection.
        owner_id: User who owns the key.
        actor_id: Admin who caused it, for the audit row.

    Returns:
        True when a key was minted.
    """
    if active_telemetry_keys(db, connection=connection):
        return False
    _mint_telemetry_key(db, connection=connection, owner_id=owner_id)
    _audit_connection(db, connection, actor_id, AUDIT_TELEMETRY_KEY_MINTED, {})
    return True


def _rotate_rows(rows: list[models.ApiKey], db: Session, now: datetime) -> None:
    for row in rows:
        if row.expires_at is None:
            row.expires_at = _naive(now + ROTATION_GRACE)
        else:
            row.is_active = False
        db.add(row)


def _mint_enrollment_key(
    db: Session, *, connection: models.ClaudeOrgConnection, owner_id: Any
) -> str:
    _key, secret = crud_api_key.create_runtime_key(
        db,
        name=f"Claude organization enrollment: {connection.name}",
        account_id=connection.account_id,
        user_id=owner_id,
        scopes=[CLAUDE_ORG_ENROLLMENT_SCOPE],
        context_data={CONNECTION_CONTEXT: str(connection.id)},
        key_value=f"{ENROLLMENT_KEY_PREFIX}{secrets.token_urlsafe(32)}",
        commit=False,
    )
    # Sealed copy for the composed block (#2868); the key row stays hashed.
    crud_claude_org_connection.store_enrollment_key(db, connection, secret)
    return secret


def ensure_enrollment_key(
    db: Session,
    *,
    connection: models.ClaudeOrgConnection,
    owner_id: Any,
    actor_id: Any,
) -> Optional[str]:
    """Mint the first enrollment key when the connection has none.

    Args:
        db: Database session (not committed).
        connection: The connection.
        owner_id: User who owns the key (the binding key's owner rule).
        actor_id: Admin who caused it, for the audit row.

    Returns:
        The new key, or ``None`` when one is already active.
    """
    if active_enrollment_keys(db, connection=connection):
        return None
    secret = _mint_enrollment_key(db, connection=connection, owner_id=owner_id)
    _audit_connection(db, connection, actor_id, AUDIT_KEY_MINTED, {})
    return secret


def rotate_enrollment_key(
    db: Session,
    *,
    connection: models.ClaudeOrgConnection,
    owner_id: Any,
    actor_id: Any,
) -> tuple[str, Optional[datetime]]:
    """Mint a new current key; the current one gets seven days.

    A key that was already the previous one is deactivated, so at most two
    stay active. A telemetry ingest key, when the connection has one, is
    rotated the same way in the same call; when it has none (after a
    revoke) and the telemetry section is selected, one is minted.

    Args:
        db: Database session (not committed).
        connection: The connection.
        owner_id: Owner for the new key.
        actor_id: Admin, for the audit row.

    Returns:
        The new key and when the replaced key expires (``None`` when there
        was no current key).
    """
    now = utcnow()
    previous_expires_at: Optional[datetime] = None
    for row in active_enrollment_keys(db, connection=connection):
        if row.expires_at is None:
            row.expires_at = _naive(now + ROTATION_GRACE)
            previous_expires_at = (now + ROTATION_GRACE).replace(microsecond=0)
        else:
            row.is_active = False
        db.add(row)
    secret = _mint_enrollment_key(db, connection=connection, owner_id=owner_id)
    telemetry = active_telemetry_keys(db, connection=connection)
    if telemetry:
        _rotate_rows(telemetry, db, now)
    if telemetry or "telemetry" in (connection.block_sections or []):
        _mint_telemetry_key(db, connection=connection, owner_id=owner_id)
    _audit_connection(
        db, connection, actor_id, AUDIT_KEY_ROTATED, {"telemetry": bool(telemetry)}
    )
    return secret, previous_expires_at


def revoke_enrollment_keys(
    db: Session, *, connection: models.ClaudeOrgConnection, actor_id: Any
) -> int:
    """Deactivate every enrollment and telemetry key of the connection.

    Args:
        db: Database session (not committed).
        connection: The connection.
        actor_id: Admin, for the audit row (``None`` for cascades).

    Returns:
        Enrollment keys deactivated.
    """
    rows = active_enrollment_keys(db, connection=connection)
    telemetry = active_telemetry_keys(db, connection=connection)
    for row in [*rows, *telemetry]:
        row.is_active = False
        db.add(row)
    crud_claude_org_connection.store_enrollment_key(db, connection, None)
    crud_claude_org_connection.store_telemetry_key(db, connection, None)
    db.flush()
    _audit_connection(
        db,
        connection,
        actor_id,
        AUDIT_KEY_REVOKED,
        {"count": len(rows), "telemetry_count": len(telemetry)},
    )
    return len(rows)


# --------------------------------------------------------------------------
# Claim
# --------------------------------------------------------------------------


def _deactivate_token(db: Session, api_key_id: Any) -> None:
    # Set on the loaded row (not a bulk update) so this session's identity
    # map cannot hand a stale active key to a later lookup.
    key = crud_api_key.get(db, id=api_key_id) if api_key_id is not None else None
    if key is not None and key.is_active:
        key.is_active = False
        db.add(key)
        db.flush()


def _member_active(db: Session, member_user_id: Any) -> bool:
    if member_user_id is None:
        return True
    user = crud_user.get(db, id=member_user_id)
    return user is None or bool(user.is_active)


def claim_device(
    db: Session,
    *,
    enrollment_key: models.ApiKey,
    payload: ClaudeOrgDeviceClaim,
    client_ip: Optional[str] = None,
) -> ClaimResult:
    """Check a claim and issue the device token.

    Checks, in order, each refused with its own code and audit row: the
    claimed connection is the key's; the connection is enabled with
    discovery on; the Claude organization matches; the email domain is
    allowed; the device was not rejected; the member is active; the caps.

    Args:
        db: Database session (not committed; refusal audit rows are
            committed by the caller too).
        enrollment_key: The authenticated ``enro_`` key.
        payload: The plugin's claim.
        client_ip: Caller address for the audit row.

    Returns:
        The device and its new token.

    Raises:
        DeviceRefusedError: 403 or 409 with a reason code.
    """
    context = enrollment_key.context_data or {}
    connection_id = context.get(CONNECTION_CONTEXT)
    from preloop.models.crud import crud_expected_device

    account_id = enrollment_key.account_id
    crud_expected_device.lock_account(db, account_id=account_id)

    def refuse(
        status_code: int, code: str, device_id: Any = None
    ) -> DeviceRefusedError:
        crud_audit_log.log_action(
            db,
            account_id=account_id,
            action=AUDIT_CLAIM_REFUSED,
            resource_type=AUDIT_RESOURCE,
            resource_id=str(device_id) if device_id else None,
            status="denied",
            ip_address=client_ip,
            details={
                "reason": code,
                "connection_id": str(connection_id),
                "plugin_device_ref": payload.plugin_device_ref,
            },
            commit=False,
        )
        return DeviceRefusedError(status_code, code)

    if str(payload.org) != str(connection_id):
        raise refuse(403, "org_mismatch")
    connection = crud_claude_org_connection.get_in_account(
        db, connection_id=connection_id, account_id=account_id
    )
    if connection is None or not connection.enabled or not connection.discovery_enabled:
        raise refuse(403, "discovery_disabled")
    if (
        str(payload.claude_org_id).lower()
        != connection.claude_organization_uuid.lower()
    ):
        raise refuse(403, "org_mismatch")
    email = payload.seat_email
    domains = [d.lower() for d in (connection.allowed_email_domains or [])]
    if email and domains and email.rpartition("@")[2].lower() not in domains:
        raise refuse(403, "domain_not_allowed")

    existing = crud_claude_org_device.get_by_unique(
        db,
        connection_id=connection.id,
        plugin_device_ref=payload.plugin_device_ref,
        user_ref=payload.user_ref,
        for_update=True,
    )
    if existing is not None and existing.identity_state == "rejected":
        raise refuse(403, "rejected", existing.id)
    if existing is not None and email is None:
        # The hook could not read the email this time; keep the stored one
        # rather than erase it.
        email = existing.seat_email
    if (
        existing is not None
        and existing.identity_state == "verified"
        and existing.seat_email
        and email
        and existing.seat_email.lower() != email.lower()
    ):
        raise refuse(403, "rejected", existing.id)

    member_id = crud_gateway_subject.find_member_by_email(
        db, account_id=account_id, email=email
    )
    if not _member_active(db, member_id):
        raise refuse(403, "member_inactive", existing.id if existing else None)

    exclude = existing.id if existing is not None else None
    if email and (
        crud_claude_org_device.count_active(
            db, connection_id=connection.id, seat_email=email, exclude_id=exclude
        )
        >= MAX_DEVICES_PER_EMAIL
    ):
        raise refuse(409, "device_limit", exclude)
    if (
        crud_claude_org_device.count_active(
            db, connection_id=connection.id, exclude_id=exclude
        )
        >= connection.max_devices
    ):
        raise refuse(409, "device_limit", exclude)

    now = utcnow()
    previous_token = existing.api_key_id if existing is not None else None
    device = crud_claude_org_device.record_claim(
        db,
        device=existing,
        account_id=account_id,
        connection_id=connection.id,
        plugin_device_ref=payload.plugin_device_ref,
        user_ref=payload.user_ref,
        fields={
            "seat_email": email,
            "member_user_id": member_id,
            "os": payload.os,
            "arch": payload.arch,
            "plugin_version": payload.plugin_version,
            "last_session_id": payload.session_id,
        },
        now=now,
    )
    _deactivate_token(db, previous_token)
    retire_superseded_connections(db, connection=connection)
    _key, token = crud_api_key.create_runtime_key(
        db,
        name=f"Claude organization device {str(device.id)[:8]}",
        account_id=account_id,
        user_id=enrollment_key.user_id,
        scopes=[CLAUDE_ORG_DEVICE_SCOPE],
        context_data={DEVICE_CONTEXT: str(device.id)},
        key_value=f"{DEVICE_TOKEN_PREFIX}{secrets.token_urlsafe(32)}",
        commit=False,
    )
    device.api_key_id = _key.id
    db.add(device)
    db.flush()
    crud_audit_log.log_action(
        db,
        account_id=account_id,
        action=AUDIT_CLAIMED,
        resource_type=AUDIT_RESOURCE,
        resource_id=str(device.id),
        status="success",
        ip_address=client_ip,
        details={
            "connection_id": str(connection.id),
            "repeat": existing is not None,
            "member": member_id is not None,
            "seat": bool(email),
        },
        commit=False,
    )
    return ClaimResult(device=device, token=token)


# --------------------------------------------------------------------------
# Device calls
# --------------------------------------------------------------------------


def authorize_device_token(
    db: Session, *, api_key: models.ApiKey, for_update: bool = False
) -> models.ClaudeOrgDevice:
    """Resolve a device token to its device, applying the device rules.

    Args:
        db: Database session.
        api_key: An authenticated key whose scopes are exactly the device scope.
        for_update: Hold the device lock until the write request commits.

    Returns:
        The device row.

    Raises:
        DeviceRefusedError: 401 when the token is not the device's current one or
            the device's 30-day offboarding ran out; 403 ``member_inactive``
            when the linked member was deactivated.
    """
    device = crud_claude_org_device.get_by_api_key(
        db, api_key_id=api_key.id, for_update=for_update
    )
    if device is None or str(device.account_id) != str(api_key.account_id):
        raise DeviceRefusedError(401, "invalid_token")
    if device.bootstrap_state == "offboarding" and device.offboard_requested_at:
        requested = device.offboard_requested_at
        if requested.tzinfo is None:
            requested = requested.replace(tzinfo=timezone.utc)
        if utcnow() - requested >= timedelta(days=30):
            _finish_offboard(db, device, actor_id=None, forced=True)
            db.commit()
            raise DeviceRefusedError(401, "offboarded")
    if not _member_active(db, device.member_user_id):
        raise DeviceRefusedError(403, "member_inactive")
    return device


def record_status(
    db: Session,
    *,
    device: models.ClaudeOrgDevice,
    state: str,
    reason: Optional[str],
    cli_version: Optional[str],
) -> models.ClaudeOrgDevice:
    """Store a bootstrap state the device reported.

    Args:
        db: Database session (not committed).
        device: The calling device.
        state: Reported state.
        reason: Reported reason; unknown reasons are stored as ``other``.
        cli_version: CLI version, when the device has one.

    Returns:
        The device row.

    Raises:
        DeviceRefusedError: 422 ``enrolled_via_exchange`` for ``enrolled``.

    ``offboarded`` completes an admin's offboarding, or records a removal
    the developer started on the device; either way the token is retired.
    """
    if state == "enrolled":
        raise DeviceRefusedError(422, "enrolled_via_exchange")
    stored_reason = None
    if reason:
        stored_reason = reason if reason in BOOTSTRAP_REASONS else "other"
    if state == "offboarded":
        if cli_version:
            device.cli_version = cli_version
        _finish_offboard(db, device, actor_id=None, forced=False)
        return device
    fields: dict[str, Any] = {}
    if device.bootstrap_state not in ("offboarding", "offboarded"):
        # An admin's offboarding wins over whatever the device was doing.
        fields = {"bootstrap_state": state, "bootstrap_reason": stored_reason}
        if state != device.bootstrap_state:
            fields["bootstrap_changed_at"] = utcnow()
    if cli_version:
        fields["cli_version"] = cli_version
    crud_claude_org_device.touch(db, device=device, now=utcnow(), fields=fields)
    crud_audit_log.log_action(
        db,
        account_id=device.account_id,
        action=AUDIT_STATUS,
        resource_type=AUDIT_RESOURCE,
        resource_id=str(device.id),
        status="success",
        details={"state": state, "reason": stored_reason},
        commit=False,
    )
    return device


# --------------------------------------------------------------------------
# Verification
# --------------------------------------------------------------------------


def verify_by_admin(
    db: Session, *, device: models.ClaudeOrgDevice, actor_id: Any
) -> models.ClaudeOrgDevice:
    """An admin confirms a device.

    Args:
        db: Database session (not committed).
        device: Device to verify.
        actor_id: Admin.

    Returns:
        The device.

    Raises:
        DeviceRefusedError: 409 ``rejected`` for a rejected device (it must claim
            again after the admin removes it).
    """
    if device.identity_state == "rejected":
        raise DeviceRefusedError(409, "rejected")
    member_id = crud_gateway_subject.find_member_by_email(
        db, account_id=device.account_id, email=device.seat_email
    )
    crud_claude_org_device.mark_verified(
        db, device=device, via="admin", now=utcnow(), member_user_id=member_id
    )
    _audit_device(db, device, actor_id, AUDIT_VERIFIED, {"via": "admin"})
    return device


def reject_device(
    db: Session,
    *,
    device: models.ClaudeOrgDevice,
    actor_id: Any,
    reason: str = "admin",
) -> models.ClaudeOrgDevice:
    """Reject a device and kill its token.

    Args:
        db: Database session (not committed).
        device: Device to reject.
        actor_id: Admin, or ``None`` for the gateway contradiction path.
        reason: ``admin`` or ``gateway_email_mismatch``.

    Returns:
        The device.
    """
    _deactivate_token(db, device.api_key_id)
    crud_claude_org_device.mark_rejected(db, device=device)
    # The plugin layer's rows for a rejected device are no longer shown. They
    # are stored under the CLI fingerprint once linked and under the plugin
    # reference before, so both are retired.
    for fingerprint in dict.fromkeys(
        (extension_decision_set.device_fingerprint(device), device.plugin_device_ref)
    ):
        crud_discovered_extension.retire_profile(
            db,
            account_id=device.account_id,
            fingerprint=fingerprint,
            profile_ref=device.user_ref,
        )
    _audit_device(db, device, actor_id, AUDIT_REJECTED, {"reason": reason})
    return device


def verify_from_gateway(
    db: Session, *, connection_id: Any, session_id: Optional[str], email: Optional[str]
) -> Optional[str]:
    """Verify or reject a claimed device from a routed seat request.

    Called after a seat token was validated against Anthropic. The session
    id is the ``X-Claude-Code-Session-Id`` header of that request.

    Args:
        db: Database session (committed here when something changed).
        connection_id: The seat's connection.
        session_id: Claude Code session id, if the request carried one.
        email: The seat's email from Anthropic's profile.

    Returns:
        ``verified``, ``rejected`` or ``None`` when no device matched.
    """
    if not session_id or len(session_id) > 64:
        return None
    devices = crud_claude_org_device.find_claimed_by_session(
        db, connection_id=connection_id, session_id=session_id
    )
    outcome: Optional[str] = None
    for device in devices:
        if not email or not device.seat_email:
            # A missing email on either side is unknown, not a contradiction:
            # the device stays claimed.
            continue
        if device.seat_email.lower() == email.lower():
            member_id = crud_gateway_subject.find_member_by_email(
                db, account_id=device.account_id, email=email
            )
            crud_claude_org_device.mark_verified(
                db, device=device, via="gateway", now=utcnow(), member_user_id=member_id
            )
            _audit_device(db, device, None, AUDIT_VERIFIED, {"via": "gateway"})
            outcome = outcome or "verified"
        else:
            reject_device(
                db, device=device, actor_id=None, reason="gateway_email_mismatch"
            )
            outcome = "rejected"
    if outcome is not None:
        db.commit()
    return outcome


# --------------------------------------------------------------------------
# Offboarding and cascades
# --------------------------------------------------------------------------


def request_offboard(
    db: Session,
    *,
    devices: list[models.ClaudeOrgDevice],
    actor_id: Any,
    reason: Optional[str] = None,
) -> int:
    """Ask devices to remove themselves.

    Args:
        db: Database session (not committed).
        devices: Devices to offboard.
        actor_id: Admin, or ``None`` for cascades.
        reason: Stored as the bootstrap reason; ``connection_retired`` lets
            a later claim on the re-enabled connection start over.

    Returns:
        How many offboard requests were started or updated.
    """
    targets = [
        device
        for device in devices
        if crud_claude_org_device.can_request_offboard(device, reason=reason)
    ]
    changed = crud_claude_org_device.request_offboard(
        db, devices=targets, now=utcnow(), reason=reason
    )
    for device in targets:
        _audit_device(db, device, actor_id, AUDIT_OFFBOARD_REQUESTED, {})
    return changed


def _finish_offboard(
    db: Session, device: models.ClaudeOrgDevice, *, actor_id: Any, forced: bool
) -> None:
    # The runner (issue #2866) removes itself through the runner channel;
    # once the device is offboarded its inventory runner's credential stops
    # working too.
    from preloop.services.claude_org_bootstrap import retire_runner

    retire_runner(db, device)
    _deactivate_token(db, device.api_key_id)
    crud_claude_org_device.complete_offboard(db, device=device)
    _audit_device(db, device, actor_id, AUDIT_OFFBOARDED, {"forced": forced})


def force_stale_offboards(db: Session, *, connection_id: Any) -> int:
    """Complete offboarding for devices that never confirmed in 30 days.

    Args:
        db: Database session (not committed).
        connection_id: Connection id.

    Returns:
        Devices forced to ``offboarded``.
    """
    rows = crud_claude_org_device.stale_offboarding(
        db, connection_id=connection_id, now=utcnow()
    )
    for device in rows:
        _finish_offboard(db, device, actor_id=None, forced=True)
    return len(rows)


def retire_connection_credentials(
    db: Session, *, connection: models.ClaudeOrgConnection, actor_id: Any
) -> None:
    """On delete or disable: kill the enrollment keys and every device token.

    Devices offboarding due to retirement can start over on claim if the
    connection comes back. Pending admin offboards still apply.

    Args:
        db: Database session (not committed).
        connection: The connection being deleted or disabled.
        actor_id: Admin.
    """
    revoke_enrollment_keys(db, connection=connection, actor_id=actor_id)
    devices = crud_claude_org_device.all_for_connection(
        db, connection_id=connection.id, for_update=True
    )
    for device in devices:
        _deactivate_token(db, device.api_key_id)
    request_offboard(
        db, devices=devices, actor_id=actor_id, reason=OFFBOARD_CONNECTION_RETIRED
    )


def retire_superseded_connections(
    db: Session, *, connection: models.ClaudeOrgConnection
) -> int:
    """Disable older connections of the same Claude organization elsewhere.

    The organization UUID alone proves nothing, so connecting it in a second
    account does not touch the first. A device claim does: the enrollment
    key reaches a seat only inside the managed settings the Claude
    organization's own admin pasted. Once a seat claims through this
    connection, older enabled connections of the same organization in other
    accounts are disabled, their keys and device tokens retired and their
    devices asked to offboard, with an audit row in each of those accounts.
    A newer connection is never disabled by an older one, so a seat still
    running a cached copy of the previous block cannot take it back.

    Args:
        db: Database session (not committed).
        connection: The connection a device just claimed through.

    Returns:
        How many connections were disabled.
    """
    older = crud_claude_org_connection.enabled_elsewhere(
        db,
        account_id=connection.account_id,
        claude_organization_uuid=connection.claude_organization_uuid,
        created_before=connection.created_at,
    )
    for other in older:
        crud_claude_org_connection.update_connection(
            db, connection=other, fields={"enabled": False}, commit=False
        )
        retire_connection_credentials(db, connection=other, actor_id=None)
        _audit_connection(
            db,
            other,
            None,
            AUDIT_CONNECTION_SUPERSEDED,
            {"reason": "connected_in_another_account"},
        )
    if older:
        from preloop.services import gateway_claude_seat_auth

        # Seat requests resolve the connection through this cache.
        gateway_claude_seat_auth.default_profile_cache.clear()
    return len(older)


# --------------------------------------------------------------------------
# Audit
# --------------------------------------------------------------------------


def _audit_device(
    db: Session,
    device: models.ClaudeOrgDevice,
    actor_id: Any,
    action: str,
    details: dict[str, Any],
) -> None:
    crud_audit_log.log_action(
        db,
        account_id=device.account_id,
        user_id=actor_id,
        action=action,
        resource_type=AUDIT_RESOURCE,
        resource_id=str(device.id),
        status="success",
        details={"connection_id": str(device.connection_id), **details},
        commit=False,
    )


def _audit_connection(
    db: Session,
    connection: models.ClaudeOrgConnection,
    actor_id: Any,
    action: str,
    details: dict[str, Any],
) -> None:
    crud_audit_log.log_action(
        db,
        account_id=connection.account_id,
        user_id=actor_id,
        action=action,
        resource_type="claude_org_connection",
        resource_id=str(connection.id),
        status="success",
        details=details,
        commit=False,
    )
