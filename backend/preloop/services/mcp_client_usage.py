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
    """Record successful tool calls by the authenticated agent credential.

    Durable MCP callers can run without a runtime session or metered model
    requests. The setup wizard watches this credential's last use instead.

    Args:
        key_id: API key ID from the authenticated managed agent context.
    """
    try:
        with get_session_factory()() as db:
            crud_api_key.update_last_used(db, key_id=UUID(key_id))
            db.commit()
    except (SQLAlchemyError, ValueError, OSError) as exc:
        logger.warning(
            "Could not record agent credential usage: %s", type(exc).__name__
        )


def record_agent_connection(account_id: str, key_id: str) -> None:
    """Record that an agent's setup key reached the tool endpoint.

    Any authenticated request counts, listing tools included; the add-agent
    check shows it as Connected. It never completes setup: that still takes
    a read that runs. Written on its own, at most once a minute per key.

    Args:
        account_id: Account the key belongs to.
        key_id: API key ID from the authenticated managed agent.
    """
    try:
        with get_session_factory()() as db:
            crud_api_key.mark_connected(
                db, account_id=UUID(account_id), key_id=UUID(key_id)
            )
            db.commit()
    except (SQLAlchemyError, ValueError, OSError) as exc:
        logger.warning("Could not record agent connection: %s", type(exc).__name__)
