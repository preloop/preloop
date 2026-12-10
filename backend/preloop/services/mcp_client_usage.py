"""Best-effort activity observations isolated from MCP authentication and dispatch."""

import logging
from uuid import UUID

from sqlalchemy.exc import SQLAlchemyError

from preloop.models.crud import oauth_mcp_connection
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
