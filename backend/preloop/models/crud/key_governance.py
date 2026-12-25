"""Owner-scoped API key writes and single-use grant receipts."""

import hashlib
import json
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import (
    crud_account,
    crud_api_key,
    crud_audit_log,
    crud_managed_agent,
    crud_managed_agent_credential,
    tool_sets,
)
from preloop.services.model_policy_audit import audit_model_policy_change
from preloop.services.subject_governance import (
    SUBJECT_TYPE_API_KEYS,
    get_subject_governance,
    keep_omitted_fields,
    set_subject_governance,
)


def consent_consumed(db: Session, *, user: models.User, nonce: UUID) -> bool:
    """Check a browser review without consuming it."""
    return bool(
        crud_audit_log.get_by_account(
            db,
            account_id=user.account_id,
            action="oauth_consent_reviewed",
            resource_id=str(nonce),
            limit=1,
        )
    )


def claim_consent(db: Session, *, user: models.User, nonce: UUID) -> bool:
    """Claim a browser review before calling the external code issuer."""
    crud_account.lock_for_update(db, account_id=user.account_id)
    if consent_consumed(db, user=user, nonce=nonce):
        return False
    crud_audit_log.log_action(
        db,
        account_id=user.account_id,
        user_id=user.id,
        action="oauth_consent_reviewed",
        resource_type="oauth_consent",
        resource_id=str(nonce),
        status="success",
        commit=False,
    )
    db.commit()
    return True


def update_limits(
    db: Session,
    *,
    user: models.User,
    key_id: UUID,
    config: dict[str, Any],
    sent: set[str] | None = None,
) -> models.Account:
    """Serialize concurrent settings edits and refuse changes to retired keys.

    ``sent`` names the fields the client sent, by default the keys of
    ``config``; see ``keep_omitted_fields``.
    """
    account = crud_account.lock_for_update(db, account_id=user.account_id)
    key = crud_api_key.get_by_id_and_user(
        db, key_id=key_id, username=user.username, account_id=user.account_id
    )
    if key is None or key.user_id != user.id or key.account_id != user.account_id:
        raise LookupError("API key not found")
    if not key.is_valid():
        raise ValueError("Retired keys cannot be edited.")
    subject = {"subject_type": SUBJECT_TYPE_API_KEYS, "subject_id": str(key_id)}
    before = get_subject_governance(account.meta_data or {}, **subject)
    account.meta_data = set_subject_governance(
        account.meta_data or {},
        **subject,
        config=keep_omitted_fields(
            account.meta_data or {},
            **subject,
            config=config,
            sent=set(config) if sent is None else sent,
        ),
    )
    db.commit()
    audit_model_policy_change(
        db,
        user=user,
        **subject,
        before=before,
        after=get_subject_governance(account.meta_data or {}, **subject),
    )
    return account


@dataclass(frozen=True)
class ResolvedScope:
    """The locked caller and the catalog revision bound to one review."""

    agent: models.ManagedAgent | None
    context: dict[str, Any] | None
    version: str


def resolve_scope(
    db: Session,
    *,
    user: models.User,
    name: str,
    scopes: list[str],
    agent_id: UUID | None,
    tool_set_id: UUID | None,
) -> ResolvedScope:
    """Resolve permissions and bind the actual tool membership and rules."""
    if agent_id is not None or tool_set_id is not None:
        crud_account.lock_for_update(db, account_id=user.account_id)
    agent = None
    selected = None
    context: dict[str, Any] | None = (
        {"interactive_member_id": str(user.id)} if scopes else None
    )
    if agent_id is not None:
        if not tool_set_id or not scopes:
            raise PermissionError("An agent needs a tool set and MCP scopes.")
        agent = crud_managed_agent.get_for_account(
            db, account_id=str(user.account_id), agent_id=str(agent_id), for_update=True
        )
        if agent is None or agent.lifecycle_state != "active":
            raise PermissionError("Choose an active agent.")
        if agent.owner_user_id != user.id and not tool_sets.can_manage(db, user):
            raise PermissionError("Choose your own agent.")
        if any(
            item["name"] == name
            for item in crud_managed_agent_credential.list_for_agent(
                db, account_id=str(user.account_id), agent_id=str(agent.id)
            )
        ):
            raise ValueError("Choose a unique name.")
        context = {
            "managed_agent_id": str(agent.id),
            "credential_kind": "managed_agent_durable",
            "allowed_mcp_servers": agent.managed_mcp_servers,
            "runtime_principal": {
                "type": agent.session_source_type,
                "id": agent.session_source_id,
                "name": agent.display_name,
                "user_id": str(user.id),
                "username": user.username,
            },
        }
    if tool_set_id is not None:
        if not scopes or not tool_sets.can_manage(db, user):
            raise PermissionError("Choose an allowed scope.")
        selected = tool_sets.locked_set(db, user.account_id, tool_set_id)
        if not selected.enabled:
            raise PermissionError("Choose an enabled tool set.")
    projection = {
        "context": context,
        "owner": str(agent.owner_user_id) if agent else None,
        "set": None
        if selected is None
        else [
            selected.name,
            selected.include_builtins,
            selected.read_only,
            sorted(
                (str(row.mcp_server_id), row.tool_name or "")
                for row in selected.members
            ),
            sorted(
                (str(row.mcp_server_id), row.tool_name, row.decision)
                for row in selected.rules
            ),
        ],
    }
    version = hashlib.sha256(
        json.dumps(projection, sort_keys=True).encode()
    ).hexdigest()
    return ResolvedScope(agent, context, version)


def issue_reviewed(
    db: Session,
    *,
    user: models.User,
    key_id: UUID,
    name: str,
    days: int | None,
    scopes: list[str],
    tool_set_id: UUID | None,
    resolved: ResolvedScope,
    commit: bool = True,
) -> tuple[models.ApiKey, str]:
    """Consume the grant once, even after key deletion or a lost response.

    The account lock serializes redemption across workers. The durable receipt
    survives revocation. Neither the handle nor the secret goes into the audit.
    """
    crud_account.lock_for_update(db, account_id=user.account_id)
    if crud_audit_log.get_by_account(
        db,
        account_id=user.account_id,
        action="api_key_issued",
        resource_id=str(key_id),
        limit=1,
    ):
        raise ValueError("Already issued. Check your keys before trying again.")
    agent = resolved.agent
    context = resolved.context
    expiry = (
        datetime.now(UTC).replace(tzinfo=None) + timedelta(days=days) if days else None
    )
    key, secret = crud_api_key.issue(
        db,
        commit=False,
        key_value=f"agt_{secrets.token_urlsafe(32)}" if agent else None,
        obj_in={
            "id": key_id,
            "account_id": user.account_id,
            "user_id": user.id,
            "name": name,
            "expires_at": expiry,
            "scopes": scopes,
            "tool_set_id": tool_set_id,
            "context_data": context,
        },
    )
    if agent:
        crud_managed_agent_credential.create_for_agent(
            db,
            account_id=user.account_id,
            agent_id=agent.id,
            api_key_id=key.id,
            created_by_user_id=user.id,
            name=name,
            scopes=scopes,
            key_prefix=key.key_prefix,
            commit=False,
        )
    crud_audit_log.log_action(
        db,
        account_id=user.account_id,
        user_id=user.id,
        action="api_key_issued",
        resource_type="api_key",
        resource_id=str(key_id),
        status="success",
        details={"scopes": scopes},
        commit=False,
    )
    if commit:
        db.commit()
    else:
        db.flush()
    return key, secret
