"""Best-effort activity observations isolated from MCP authentication and dispatch."""

import logging
from uuid import UUID

from sqlalchemy.exc import SQLAlchemyError

from preloop.models.crud import crud_api_key, oauth_mcp_connection
from preloop.models.db.session import get_session_factory

logger = logging.getLogger(__name__)


def record_client_use(
    account_id: str, user_id: str, client_id: str, *, tool_calls: int = 0
) -> None:
    """Record verified use in its own transaction without failing the MCP request."""
    try:
        with get_session_factory()() as db:
            oauth_mcp_connection.observe(
                db,
                account_id=UUID(account_id),
                user_id=UUID(user_id),
                client_id=client_id,
                tool_calls=tool_calls,
            )
    except (SQLAlchemyError, ValueError, OSError) as exc:
        logger.warning("Could not record MCP client usage: %s", type(exc).__name__)


def record_agent_tool_use(key_id: str) -> None:
    """Mark the authenticated agent credential used on tool calls, not discovery.

    Durable MCP callers can run without a runtime session or metered model
    requests. The setup wizard watches this credential's last use instead.

    Args:
        key_id: API key ID from the authenticated managed agent context.
    """
    try:
        with get_session_factory()() as db:
            crud_api_key.update_last_used(db, key_id=UUID(key_id))
    except (SQLAlchemyError, ValueError, OSError) as exc:
        logger.warning(
            "Could not record agent credential usage: %s", type(exc).__name__
        )
