"""Scope checks for realtime delivery, independent of persistence."""

import logging
from uuid import UUID

from preloop.models.crud import realtime_visibility as visibility
from preloop.services import db_executor
from preloop.services.execution_realtime import LIFECYCLE_TYPES

logger = logging.getLogger(__name__)


async def execution_scope(execution_id: str) -> tuple[str, str] | None:
    """Resolve the current account and flow off the event loop, failing closed."""
    try:
        run_id = UUID(execution_id)
        return await db_executor.run_db_async(
            lambda db: visibility.execution_scope(db, run_id)
        )
    except Exception as exc:
        logger.warning("Cannot scope execution event: %s", type(exc).__name__)
        return None


def _event_links(event: dict) -> visibility.EventLinks:
    """Inspect routing projections only, never prompts, tool arguments or output."""
    links = visibility.EventLinks()
    payload = event.get("payload")
    payload = payload if isinstance(payload, dict) else {}
    for fields in (event, payload):
        links.add(fields)
        for key in ("details", "metadata", "fleet_context", "gateway_subject"):
            nested = fields.get(key)
            if isinstance(nested, dict):
                links.add(nested)
        principal = fields.get("runtime_principal")
        if isinstance(principal, dict):
            links.add(
                {
                    "runtime_principal_type": principal.get("type"),
                    "runtime_principal_id": principal.get("id"),
                }
            )

    topic = (event.get("topic") or "").strip()
    kind = event.get("type") or ""
    if topic == "agent_control":
        # Replies can identify a command without repeating its runtime id.
        if payload.get("command_id") is not None and not links.sessions:
            links.commands.add(str(payload["command_id"]))
        reply = payload.get("agent_payload")
        if isinstance(reply, dict):
            links.add(reply)
            if reply.get("command_id") is not None:
                links.commands.add(str(reply["command_id"]))
        command = payload.get("payload")
        if isinstance(command, dict):
            links.add(command)
    if (
        topic == "runtime_sessions"
        or kind.startswith("runtime_session_")
        or str(payload.get("action")).startswith("runtime_session_")
    ):
        if payload.get("id") is not None:
            links.sessions.add(UUID(str(payload["id"])))
        if not links:
            raise ValueError("Unscoped runtime notice")
    if (
        topic == "flow_executions"
        or kind in LIFECYCLE_TYPES
        or kind == "agent_log_line"
        or event.get("sequence_domain") == "execution"
        or "fleet_context" in payload
    ) and not any(
        fields.get(key) is not None
        for fields in (event, payload)
        for key in ("execution_id", "flow_execution_id")
    ):
        raise ValueError("Unscoped execution notice")
    return links


async def can_share_event(event: dict, account_id: str | None) -> bool:
    """Check one account copy or execution copy before any shared delivery."""
    return await shareable_event_links(event, account_id) is not None


async def shareable_event_links(
    event: dict, account_id: str | None
) -> visibility.EventLinks | None:
    """Return the checked links including references resolved by CRUD, or deny."""
    try:
        if event.get("type") == "agent_log_line" and not all(
            event.get(k) for k in ("account_id", "execution_id", "flow_id")
        ):
            return None
        links = _event_links(event)
        if not links:
            return links
        if not account_id or event.get("account_id", account_id) != account_id:
            return None
        account = UUID(account_id)
        allowed = await db_executor.run_db_async(
            lambda db: visibility.can_share(db, account, links)
        )
        return links if allowed else None
    except (ValueError, TypeError, AttributeError):
        return None
    except Exception as exc:
        logger.warning("Cannot scope realtime event: %s", type(exc).__name__)
        return None
