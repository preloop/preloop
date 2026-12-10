"""Revalidate a tool set after a held approval, before performing the operation."""

import logging
from uuid import UUID

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from preloop.models.crud import crud_audit_log, tool_sets
from preloop.models.crud.tool_configuration import get_tool_config_for_route
from preloop.models.db.session import get_session_factory
from preloop.services.dynamic_mcp_server import UserContext

logger = logging.getLogger(__name__)


def record_denial(db: Session, caller: UserContext, name: str) -> None:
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
            "reason_code": "tool_set_denied",
            "api_key_id": caller.api_key_id,
            "client_id": caller.oauth_client_id,
        },
    )


def recheck_after_approval(
    caller: UserContext,
    name: str,
    source: str,
    server_id: str | None,
    upstream_name: str | None,
) -> bool:
    """Intersect the active binding and endpoint with the specific approved route."""
    with get_session_factory()() as db:
        try:
            surface = tool_sets.current_surface(
                db,
                UUID(caller.account_id),
                UUID(caller.api_key_id) if caller.api_key_id else None,
                UUID(caller.user_id) if caller.user_id else None,
                caller.oauth_client_id,
                caller.oauth_token_id,
                caller.tool_set_slug,
            )
            if surface is None:
                return True
            route_allowed = (
                source == "builtin" and server_id is None and surface.allows(None, name)
            ) or (
                source == "mcp"
                and server_id
                and upstream_name
                and surface.allows(UUID(server_id), upstream_name)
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
        except (ValueError, LookupError, SQLAlchemyError):
            db.rollback()
        try:
            record_denial(db, caller, name)
        except SQLAlchemyError:
            logger.error("Could not record tool-set refusal after approval")
        return False
