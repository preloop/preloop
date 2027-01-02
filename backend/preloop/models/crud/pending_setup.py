"""One-time credentials for pending local configuration only."""

import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import (
    crud_api_key,
    crud_audit_log,
    crud_managed_agent_credential,
    crud_managed_agent_enrollment,
    discovery_rule,
)
from preloop.models.crud.managed_agent_enrollment import pending_enrollment_expires_at
from preloop.models.crud.membership_lifecycle import require_active_membership
from preloop.models.crud.server_access import signed_in_context
from preloop.schemas.gateway_usage import ManagedAgentCredentialCreateRequest
from preloop.services.managed_agent_onboarding_cleanup import parse_created_resources


@dataclass
class PendingSetup:
    """A safe preview plus the private, transaction-local rows it describes."""

    preview: dict[str, Any]
    agent: models.ManagedAgent
    enrollment: models.ManagedAgentEnrollment
    key: models.ApiKey | None


def read(
    db: Session,
    user: models.User,
    agent_id: UUID,
    enrollment_id: UUID,
    destination: str,
    *,
    lock: bool = False,
) -> PendingSetup:
    """Load a single pending enrollment and its scoped, unused credential.

    Args:
        db: Current transaction.
        user: Installer with agent management permission.
        agent_id: Existing managed agent.
        enrollment_id: Pending enrollment to check.
        destination: Installer's local check. The server cannot probe the file.
        lock: Serialize issuance with cancellation, resume and decommission.

    Raises:
        LookupError: The requested enrollment is outside this agent or account.
        ValueError: The pending setup expired or its credential is ambiguous.
    """
    account = user.account_id
    if lock:
        require_active_membership(db, account_id=account, user_id=user.id)
    a = models.ManagedAgent
    stmt = (
        select(a)
        .where(a.account_id == account, a.id == agent_id)
        .execution_options(populate_existing=True)
    )
    agent = db.scalar(stmt.with_for_update() if lock else stmt)
    enrollment = crud_managed_agent_enrollment.get_for_agent(
        db,
        account_id=str(account),
        agent_id=str(agent_id),
        enrollment_id=str(enrollment_id),
        for_update=lock,
    )
    if agent is None or enrollment is None or enrollment.created_by_user_id != user.id:
        raise LookupError
    expires = pending_enrollment_expires_at(enrollment.status, enrollment.created_at)
    if (
        not expires
        or expires.replace(tzinfo=UTC) <= datetime.now(UTC)
        or agent.lifecycle_state != "active"
    ):
        raise ValueError("Setup is no longer pending")
    resources = parse_created_resources(
        (enrollment.backup_metadata or {}).get("created_resources")
    )
    ids = resources.credential_ids
    raw = (enrollment.backup_metadata or {}).get("created_resources", {})
    if not isinstance(raw, dict) or list(ids) != raw.get("credential_ids", []):
        raise ValueError("Check pending credential references")
    c, k = models.ManagedAgentCredential, models.ApiKey
    # Backup metadata came from a client. It cannot confer authority over a
    # different agent, account, issuer, used credential or application key.
    keys = (
        select(c, k)
        .join(k, c.api_key_id == k.id)
        .where(
            c.account_id == account,
            c.managed_agent_id == agent_id,
            c.id.in_(ids),
            k.account_id == account,
        )
        .execution_options(populate_existing=True)
    )
    rows = db.execute(keys.with_for_update() if lock else keys).all()
    active = [row for row in rows if row[0].status == "active"]
    if len(active) > 1 or len(rows) != len(set(ids)):
        raise ValueError("Check pending credentials separately")
    prior = None
    key = None
    if active:
        prior, key = active[0]
        ctx = key.context_data or {}
        if (
            prior.created_by_user_id != user.id
            or key.user_id != user.id
            or key.last_used_at is not None
            or not key.is_valid()
            or ctx.get("managed_agent_id") != str(agent_id)
            or ctx.get("credential_kind") != "managed_agent_durable"
            or ctx.get("pending_enrollment_id", str(enrollment_id))
            != str(enrollment_id)
            or key.requires_machine_authorization
            or set(ctx)
            - {
                "managed_agent_id",
                "credential_kind",
                "pending_enrollment_id",
                "allowed_mcp_servers",
                "runtime_principal",
            }
            or prior.scopes != key.scopes
        ):
            raise ValueError("Check pending credential ownership and use")
    preview = dict(
        agent_id=agent_id,
        enrollment_id=enrollment_id,
        agent_kind=agent.agent_kind,
        expires_at=expires.replace(tzinfo=UTC),
        destination=destination,
        can_issue=destination in ("manual", "writable"),
        next_action={
            "read_only": "manual",
            "locked": "managed_settings",
            "unknown": "check_destination",
        }.get(destination, "review"),
        credential_id=prior.id if prior else None,
        scopes=key.scopes
        if key
        else ManagedAgentCredentialCreateRequest(name="Manual setup").scopes,
        tool_set_id=key.tool_set_id if key else None,
        instructions=f"/api/v1/agents/{agent_id}/manual-setup",
        status=enrollment.status,
    )
    preview["preview"] = discovery_rule.digest(
        account,
        user.id,
        preview,
        ids,
        agent.managed_mcp_servers,
        agent.tool_set_id,
        agent.owner_user_id,
        key.context_data if key else None,
        key.expires_at if key else None,
    )
    return PendingSetup(preview, agent, enrollment, key)


def _audit(db: Session, user: models.User, key: models.ApiKey, action: str) -> None:
    """Record only safe identifiers in the same transaction."""
    crud_audit_log.create(
        db,
        obj_in=dict(
            account_id=user.account_id,
            user_id=user.id,
            action=action,
            resource_type="api_key",
            resource_id=str(key.id),
            status="success",
        ),
        commit=False,
    )


def apply(
    db: Session,
    user: models.User,
    setup: PendingSetup,
    *,
    action: str,
    preview: str,
    credential_id: UUID | None,
) -> dict[str, Any]:
    """Apply one reviewed operation under the locks taken by read(lock=True)."""
    facts = setup.preview
    if (
        action not in ("issue", "replace", "cancel")
        or preview != facts["preview"]
        or credential_id != facts["credential_id"]
        or (action == "issue") != (credential_id is None)
        or (action != "cancel" and not facts["can_issue"])
    ):
        raise ValueError("Review this setup again")
    old = setup.key
    agent = setup.agent
    enrollment = setup.enrollment
    if old:
        revoked = crud_managed_agent_credential.revoke_for_agent(
            db,
            account_id=str(user.account_id),
            agent_id=str(agent.id),
            credential_id=str(credential_id),
            reason="Pending setup cancelled or replaced",
            commit=False,
        )
        if revoked is None or old.is_active:
            raise ValueError("Check pending credential revocation")
        _audit(db, user, old, "pending_setup_key_revoked")
        if action == "cancel":
            return dict(status="cancelled", credential_id=credential_id)
    name = f"Manual setup {uuid4().hex}"
    request = ManagedAgentCredentialCreateRequest(name=name)
    expires = datetime.now(UTC).replace(tzinfo=None) + timedelta(
        days=request.expires_in_days or 365
    )
    key, token = crud_api_key.create_runtime_key(
        db,
        name=name,
        account_id=user.account_id,
        user_id=user.id,
        scopes=facts["scopes"],
        expires_at=old.expires_at if old else expires,
        key_value=f"agt_{secrets.token_urlsafe(32)}",
        context_data={
            "managed_agent_id": str(agent.id),
            "credential_kind": "managed_agent_durable",
            "pending_enrollment_id": str(enrollment.id),
            "allowed_mcp_servers": (old.context_data or {}).get(
                "allowed_mcp_servers", []
            )
            if old
            else agent.managed_mcp_servers,
            "runtime_principal": {
                "type": agent.session_source_type,
                "id": agent.session_source_id,
                "name": agent.display_name,
                "user_id": str(user.id),
                "username": user.username,
            },
            **signed_in_context(user),
        },
        commit=False,
    )
    if old:
        key.tool_set_id = old.tool_set_id
    credential = crud_managed_agent_credential.create_for_agent(
        db,
        account_id=user.account_id,
        agent_id=agent.id,
        api_key_id=key.id,
        created_by_user_id=user.id,
        name=name,
        scopes=facts["scopes"],
        key_prefix=key.key_prefix,
        commit=False,
    )
    metadata = dict(enrollment.backup_metadata or {})
    created = dict(metadata.get("created_resources") or {})
    # Cleanup only needs the active replacement. Revoked keys retain their audit.
    created["credential_ids"] = [str(credential.id)]
    enrollment.backup_metadata = {**metadata, "created_resources": created}
    _audit(db, user, key, "pending_setup_key_issued")
    db.flush()
    return dict(status="issued", credential_id=credential.id, token=token)
