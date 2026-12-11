"""Bootstrap exchange for Claude organization devices (issue #2866).

A device the organization's plugin enrolled (#2864) runs
``preloop agents bootstrap`` with its device token. The exchange turns that
into an inventory-only runner: ``enrollment_source='claude_org'`` and
``flow_execution_consent='never'``. The lease path never offers such a
runner a job, whatever the runner process does (see
:func:`preloop.services.runner_service.is_inventory_only_runner`).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Optional

from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import (
    crud_account,
    crud_account_discovery_salt,
    crud_audit_log,
    crud_claude_org_connection,
    crud_discovered_extension,
    crud_discovery_device,
    crud_expected_device,
    crud_flow_runner,
    crud_user,
)
from preloop.models.crud.claude_org_seat import device_owner_id
from preloop.models.models.flow_runner import INVENTORY_ONLY_SOURCE
from preloop.plugins.account_hooks import resolve_runner_policy
from preloop.schemas.claude_org_bootstrap import ClaudeOrgBootstrapExchange
from preloop.services import extension_content
from preloop.services.runner_service import hash_runner_token, mint_runner_token
from preloop.utils.agent_name import short_hostname

AUDIT_RESOURCE = "claude_org_device"
AUDIT_EXCHANGE = "claude_org_device_bootstrap"
DEFAULT_INTERVAL_S = 86400


class BootstrapRefusedError(Exception):
    """The exchange is refused; ``status_code`` and ``code`` go to the caller."""

    def __init__(self, status_code: int, code: str) -> None:
        """Store the refusal.

        Args:
            status_code: HTTP status.
            code: Stable reason code.
        """
        super().__init__(code)
        self.status_code = status_code
        self.code = code


@dataclass
class BootstrapContext:
    """Everything the exchange needs about the calling device."""

    device: models.ClaudeOrgDevice
    connection: models.ClaudeOrgConnection
    account: models.Account
    registrant: models.User


@dataclass
class BootstrapExchangeResult:
    """Outcome of the exchange."""

    runner: models.FlowRunner
    token: Optional[str]
    account_slug: Optional[str]


def context_for(db: Session, device: models.ClaudeOrgDevice) -> BootstrapContext:
    """Resolve the connection, account and registrant for a device.

    The registrant is the member whose email the seat claimed (verified or
    still only claimed), else the owner of the connection's binding key
    (see :func:`device_owner_id`).

    Args:
        db: Database session.
        device: The calling device.

    Returns:
        The context.

    Raises:
        BootstrapRefusedError: 403 when the connection is disabled or its
            discovery is off, 410 when the device is being offboarded, 409
            when no active registrant exists.
    """
    if device.bootstrap_state in ("offboarding", "offboarded", "opted_out"):
        raise BootstrapRefusedError(410, "offboard")
    connection = crud_claude_org_connection.get(db, id=device.connection_id)
    if connection is None or not connection.enabled:
        raise BootstrapRefusedError(403, "connection_disabled")
    if not connection.discovery_enabled:
        raise BootstrapRefusedError(403, "discovery_disabled")
    account = crud_account.get(db, id=device.account_id)
    if account is None or not account.is_active:
        raise BootstrapRefusedError(403, "account_inactive")
    registrant_id = device_owner_id(db, device)
    registrant = crud_user.get(db, id=registrant_id) if registrant_id else None
    if registrant is None or not registrant.is_active:
        raise BootstrapRefusedError(409, "no_registrant")
    return BootstrapContext(device, connection, account, registrant)


def bootstrap_policy(db: Session, ctx: BootstrapContext) -> dict[str, Any]:
    """The GET answer: salt, whether a runner is allowed, interval, content.

    Args:
        db: Database session (salt creation is not committed).
        ctx: Device context.

    Returns:
        A dict matching ``ClaudeOrgBootstrapPolicy``.
    """
    policy = resolve_runner_policy(db, ctx.registrant)
    settings = (ctx.account.meta_data or {}).get("runner_discovery", {}) or {}
    interval = settings.get("interval_seconds") or DEFAULT_INTERVAL_S
    salt = crud_account_discovery_salt.get_or_create(db, account_id=ctx.account.id)
    return {
        "salt": salt,
        "runner_allowed": policy.get("requirement") != "forbidden",
        "discovery_interval_s": int(interval),
        "content_upload": bool(extension_content.is_enabled(ctx.account)),
    }


def exchange(
    db: Session, ctx: BootstrapContext, payload: ClaudeOrgBootstrapExchange
) -> BootstrapExchangeResult:
    """Create or reuse the device's inventory-only runner (one transaction).

    Args:
        db: Database session (the caller commits).
        ctx: Device context.
        payload: The CLI's identity and device names.

    Returns:
        The runner and, unless a user's runner covers the workstation, a
        fresh runner token.

    Raises:
        BootstrapRefusedError: 403 ``runner_forbidden`` when the account
            forbids runners.
    """
    if resolve_runner_policy(db, ctx.registrant).get("requirement") == "forbidden":
        raise BootstrapRefusedError(403, "runner_forbidden")
    device = ctx.device
    now = datetime.now(timezone.utc)
    previous_fingerprint = device.workstation_fingerprint
    device.workstation_fingerprint = payload.workstation_fingerprint
    device.cli_version = payload.cli_version
    device.os, device.arch = payload.os[:16], payload.arch[:16]
    device.last_seen_at = now
    from preloop.api.endpoints.agent_discovery import inventory_collection_enabled

    if payload.device and inventory_collection_enabled(ctx.account):
        if host := short_hostname(payload.device.hostname):
            device.enrollment_hostname = host
        if os_user := (payload.device.os_user or "").strip():
            device.enrollment_os_user = os_user
    rows = crud_flow_runner.for_fingerprint(
        db, account_id=ctx.account.id, fingerprint=payload.workstation_fingerprint
    )
    user_runner = next(
        (row for row in rows if row.enrollment_source != INVENTORY_ONLY_SOURCE), None
    )
    token: Optional[str] = None
    if user_runner is not None:
        runner = user_runner
        device.bootstrap_state, device.bootstrap_reason = "skipped", "already_onboarded"
    else:
        runner = next(
            (row for row in rows if row.claude_org_device_id == device.id), None
        )
        token = mint_runner_token()
        names = payload.device
        hostname = (names.hostname if names else None) or None
        if runner is None:
            runner = crud_flow_runner.create(
                db,
                obj_in={
                    "account_id": ctx.account.id,
                    "registered_by_user_id": ctx.registrant.id,
                    "flow_execution_consent": "never",
                    "enrollment_source": INVENTORY_ONLY_SOURCE,
                    "claude_org_device_id": device.id,
                    "name": (hostname or "Organization device")[:200],
                    "hostname": hostname,
                    "workstation_fingerprint": payload.workstation_fingerprint,
                    "os": payload.os,
                    "arch": payload.arch,
                    "labels": [],
                    "ephemeral": False,
                    "status": "offline",
                    "token_hash": hash_runner_token(token),
                    "capabilities": {"inventory_only": True},
                },
                commit=False,
            )
        else:
            # A rerun after a lost response: same runner, new credential,
            # credited to whoever owns the seat now.
            runner = crud_flow_runner.update(
                db,
                db_obj=runner,
                obj_in={
                    "token_hash": hash_runner_token(token),
                    "registered_by_user_id": ctx.registrant.id,
                },
                commit=False,
            )
        device.bootstrap_state, device.bootstrap_reason = "enrolled", None
    device.runner_id = runner.id
    db.add(device)
    retired = crud_discovered_extension.retire_profile(
        db,
        account_id=ctx.account.id,
        fingerprint=device.plugin_device_ref,
        profile_ref=device.user_ref,
        source_ref=device.id,
    )
    # Use the same candidate/directory write lock as discovery reports.
    crud_expected_device.lock_account(db, account_id=ctx.account.id)
    crud_discovery_device.link_plugin_profile(db, device=device)
    db.flush()
    crud_audit_log.log_action(
        db,
        account_id=ctx.account.id,
        action=AUDIT_EXCHANGE,
        resource_type=AUDIT_RESOURCE,
        resource_id=str(device.id),
        status="success",
        details={
            "runner_id": str(runner.id),
            "result": device.bootstrap_state,
            "reason": device.bootstrap_reason,
            "plugin_rows_retired": retired,
            "fingerprint_changed": previous_fingerprint
            not in (None, payload.workstation_fingerprint),
        },
        commit=False,
    )
    return BootstrapExchangeResult(
        runner=runner, token=token, account_slug=getattr(ctx.account, "slug", None)
    )


def retire_runner(db: Session, device: models.ClaudeOrgDevice) -> None:
    """Delete the device's inventory-only runner when it is offboarded.

    The offboarded device no longer runs it, so the row would only linger
    as an offline runner. Its token stops working with the row: every
    runner route and the WebSocket answer 401, which is also what makes a
    device that missed the offboard frame remove itself (three spaced 401s).

    Args:
        db: Database session (not committed).
        device: The offboarded device, before its ``runner_id`` is cleared.
    """
    if device.runner_id is None:
        return
    runner = crud_flow_runner.get(db, id=device.runner_id)
    if runner is None or runner.enrollment_source != INVENTORY_ONLY_SOURCE:
        return
    crud_flow_runner.delete_runner(
        db,
        runner_id=runner.id,
        account_id=runner.account_id,
        force=True,
        reason="The organization device was offboarded",
        commit=False,
    )
