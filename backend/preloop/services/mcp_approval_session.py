"""Bind a call and its status checks to a conversation of the enrolled agent."""

import logging
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from preloop.models.crud import (
    crud_managed_agent,
    crud_runtime_session,
    crud_runtime_session_activity,
)
from preloop.services.agent_session_headers import normalize_session_id
from preloop.services.agent_session_lineage import session_source_id_for
from preloop.services.approval_attribution import call_digest
from preloop.services.builtin_tool_optimizer import expand_tool_name_match_keys

logger = logging.getLogger(__name__)


def resolve_session(
    db: Session,
    *,
    account_id: str,
    managed_agent_id: UUID,
    meta: dict[str, Any],
    tool_name: str,
    arguments: dict[str, Any],
    justification: str | None = None,
) -> UUID | None:
    """Resolve harness metadata only within the authenticated agent's sessions.

    Codex supplies the thread id. Claude supplies the same tool use id to
    PreToolUse and MCP. The time bound limits the hook lookup, it cannot
    identify a call on its own.
    """
    agent = crud_managed_agent.get_for_account(
        db, account_id=account_id, agent_id=str(managed_agent_id)
    )
    if agent is None or agent.lifecycle_state != "active":
        return None
    kind = agent.agent_kind or agent.session_source_type
    thread = normalize_session_id(meta.get("threadId"))
    use = normalize_session_id(meta.get("claudecode/toolUseId"))
    if not isinstance(arguments, dict):
        return None
    if kind in {"codex", "codex_cli"} and thread and not use:
        session = crud_runtime_session.get_by_source(
            db,
            account_id=account_id,
            session_source_type=agent.session_source_type,
            session_source_id=session_source_id_for(agent.session_source_id, thread),
        )
    elif kind == "claude_code" and use and not thread:
        sent = [arguments]
        if justification:
            sent.append({**arguments, "justification": justification})
        found = crud_runtime_session_activity.session_of_hooked_call(
            db,
            account_id=account_id,
            managed_agent_id=managed_agent_id,
            tool_names=sorted(expand_tool_name_match_keys(tool_name)),
            tool_use_id=use,
            call_digests=[call_digest(account_id, value) for value in sent],
            since=datetime.now(UTC) - timedelta(minutes=2),
        )
        if found is None:
            return None
        session = crud_runtime_session.get_account_session(
            db, account_id=account_id, runtime_session_id=str(found)
        )
    else:
        return None
    if (
        session is None
        or session.ended_at is not None
        or session.session_source_type != agent.session_source_type
        or not session.session_source_id.startswith(f"{agent.session_source_id}:")
        or session.runtime_principal_type != agent.session_source_type
        or session.runtime_principal_id
        not in (agent.session_source_id, session.session_source_id)
    ):
        return None
    return session.id


async def asking_session(
    db: AsyncSession,
    *,
    account_id: str,
    managed_agent_id: UUID,
    ctx: Any,
    tool_name: str,
    arguments: dict[str, Any],
    justification: str | None = None,
) -> UUID | None:
    """Read the current tool call's metadata, never model-supplied arguments."""
    from fastmcp.server.dependencies import get_context

    try:
        meta = getattr((ctx or get_context()).request_context, "meta", None)
    except (AttributeError, RuntimeError):
        return None
    fields = meta if isinstance(meta, dict) else getattr(meta, "model_extra", None)
    if not isinstance(fields, dict) or not fields:
        return None

    def lookup(session: Session) -> UUID | None:
        """Keep an attribution error from aborting the enclosing approval."""
        with session.begin_nested():
            return resolve_session(
                session,
                account_id=account_id,
                managed_agent_id=managed_agent_id,
                meta=fields,
                tool_name=tool_name,
                arguments=arguments,
                justification=justification,
            )

    try:
        return await db.run_sync(lookup)
    except Exception as error:  # noqa: BLE001 - optional identity evidence
        # An unknown session can still ask for approval, but cannot collect
        # a result bound to another session. Never log the arguments.
        logger.warning("Approval session lookup failed: %s", type(error).__name__)
        return None
