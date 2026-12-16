"""Revalidate a tool set after a held approval, before performing the operation."""

import logging
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from preloop.api.auth.jwt import _authenticate_with_api_key
from preloop.models.crud import (
    crud_account,
    crud_api_key,
    crud_audit_log,
    crud_tool_configuration,
    tool_sets,
)
from preloop.models.crud.tool_configuration import get_tool_config_for_route
from preloop.models.db.session import get_session_factory
from preloop.services.dynamic_mcp_server import UserContext

logger = logging.getLogger(__name__)


def record_denial(
    db: Session,
    caller: UserContext,
    name: str,
    set_name: str | None = None,
    rule: str | None = None,
) -> None:
    """Record the denied tool and authenticated credential without its arguments."""
    crud_audit_log.log_action(
        db,
        account_id=caller.account_id,
        user_id=UUID(caller.user_id) if caller.user_id else None,
        action="tool_call",
        resource_type="tool",
        resource_id=name[:255],
        status="declined",
        details={
            "decision": "deny",
            "tool_set": set_name,
            "tool_set_rule": rule,
            "runtime_principal_name": caller.runtime_principal_name,
            "managed_agent_id": caller.managed_agent_id,
            "tool_name": name[:255],
            "reason_code": "tool_set_denied",
            "api_key_id": caller.api_key_id,
            "client_id": caller.oauth_client_id,
        },
    )


def builtin_enabled_for_replay(
    db: Session, account_id: str, name: str, caller: UserContext | None, *, scoped: bool
) -> bool:
    """Read current builtin enablement, including aliases and agent-scoped rows."""
    from preloop.services.dynamic_fastmcp import (
        BUILTIN_TOOLS,
        DEPRECATED_ALIAS_NAMES,
        _policy_enables_deprecated_alias,
        flow_allowed_tool_names,
    )
    from preloop.schemas.management_tools import MANAGEMENT_NAMES
    from preloop.services.subject_governance import (
        _tool_enabled_override_names,
        is_tool_enabled_for_subject,
    )

    agent = caller.managed_agent_id if caller else None
    subject = {
        "api_key_id": caller.api_key_id if caller else None,
        "managed_agent_id": agent,
        "flow_id": caller.flow_id if caller else None,
    }
    account = crud_account.get(db, id=account_id)
    if not account or not is_tool_enabled_for_subject(
        account.meta_data, tool_name=name, subject_context=subject
    ):
        return False
    explicit = []
    for spelling in _tool_enabled_override_names(name):
        for agent_id in (None, agent) if agent else (None,):
            row = crud_tool_configuration.get_for_scope(
                db,
                account_id=account_id,
                tool_source="builtin",
                tool_name=spelling,
                mcp_server_id=None,
                managed_agent_id=agent_id,
            )
            if row is not None:
                explicit.append(row.is_enabled)
    if explicit:
        return all(explicit)
    metadata = next((t for t in BUILTIN_TOOLS if t["name"] == name), {})
    if metadata.get("default_enabled", True):
        return True
    if (
        not scoped
        and caller
        and name not in MANAGEMENT_NAMES
        and name in flow_allowed_tool_names(caller.allowed_flow_tools, caller)
    ):
        return True
    if name in DEPRECATED_ALIAS_NAMES:
        return _policy_enables_deprecated_alias(
            account.meta_data, tool_name=name, subject_context=subject
        )
    return False


def recheck_after_approval(
    caller: UserContext,
    name: str,
    source: str,
    server_id: str | None,
    upstream_name: str | None,
    arguments: dict[str, object] | None = None,
) -> bool:
    """Intersect the active binding and endpoint with the specific approved route."""
    with get_session_factory()() as db:
        set_name = rule = None
        try:
            account_id = UUID(caller.account_id)
            bound_id = None
            if caller.api_key_id:
                key = crud_api_key.get(
                    db, id=UUID(caller.api_key_id), account_id=caller.account_id
                )
                principal = _authenticate_with_api_key(
                    db,
                    key,
                    allow_tool_set_key=True,
                    allow_restricted_runtime=True,
                    allow_managed_agent=True,
                )
                if str(principal.id) != str(caller.user_id):
                    raise LookupError("Credential owner changed")
                bound_id = key.tool_set_id
            elif caller.oauth_client_id:
                bound_id = tool_sets.active_client_binding(
                    db,
                    account_id,
                    UUID(caller.user_id) if caller.user_id else None,
                    caller.oauth_client_id,
                    caller.oauth_token_id,
                )
            surface = tool_sets.resolve(
                db,
                account_id,
                bound_id,
                caller.tool_set_slug,
                user_id=UUID(caller.user_id) if caller.user_id else None,
                agent_id=caller.managed_agent_id,
            )
            if surface:
                action, set_name, rule = surface.decision(
                    UUID(server_id) if server_id else None,
                    upstream_name or name,
                    arguments or {},
                )
            if source == "builtin" and server_id is None:
                if (
                    surface is None or surface.allows(None, name)
                ) and builtin_enabled_for_replay(
                    db, caller.account_id, name, caller, scoped=surface is not None
                ):
                    return True
            route_allowed = (
                source == "mcp"
                and server_id
                and upstream_name
                and (surface is None or action != "deny")
            )
            if route_allowed:
                config = get_tool_config_for_route(
                    db,
                    account_id=caller.account_id,
                    tool_name=name,
                    tool_source=source,
                    mcp_server_id=server_id,
                    upstream_name=upstream_name,
                )
                if config is None or config.is_enabled:
                    return True
        except (HTTPException, ValueError, LookupError, SQLAlchemyError):
            db.rollback()
        try:
            record_denial(db, caller, name, set_name, rule)
        except SQLAlchemyError:
            logger.error("Could not record tool-set refusal after approval")
        return False
