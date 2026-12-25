"""Prompts queued for a managed agent: list and cancel.

A line typed into Talk is always a prompt. When it cannot start a turn now
(a turn is running, or the agent is offline) it waits here and runs in
order once the turn ends or the agent reconnects.
"""

import uuid
from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from preloop.api.auth import get_current_active_user
from preloop.models import models
from preloop.models.crud import (
    crud_agent_control_command,
    crud_managed_agent,
    crud_runtime_session,
)
from preloop.plugins.account_hooks import VISIBLE_MANAGED_AGENT, filter_viewable
from preloop.services.member_scope import ensure_session_visible, own_work_user_id
from preloop.models.db.session import get_db_session
from preloop.services.agent_control_dispatch import publish_queue_event
from preloop.utils.permissions import ensure_permission_in_oss, require_permission

router = APIRouter()

#: Characters of a queued prompt's text shown in the list.
_TEXT_PREVIEW_LIMIT = 2000


class QueuedPrompt(BaseModel):
    """One prompt waiting to run."""

    command_id: str
    runtime_session_id: Optional[uuid.UUID] = None
    text: str
    created_at: Optional[datetime] = None
    position: int


class QueuedPromptList(BaseModel):
    """Prompts waiting to run, in the order they will run."""

    items: list[QueuedPrompt] = Field(default_factory=list)


def _agent_uuid(agent_id: str) -> uuid.UUID:
    """Parse an agent id, answering 404 for a malformed one."""
    try:
        return uuid.UUID(agent_id)
    except ValueError:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Managed agent not found"
        ) from None


def _require_visible(
    db: Session, user: models.User, agent_id: uuid.UUID, target: uuid.UUID | None
) -> None:
    """A queue read or cancellation requires current access to the target."""
    agent = crud_managed_agent.get_visible_target(
        db, account_id=user.account_id, agent_id=agent_id
    )
    if agent is None or not filter_viewable(db, user, VISIBLE_MANAGED_AGENT, [agent]):
        raise HTTPException(404, "Managed agent not found")
    if target:
        ensure_session_visible(db, user, target)


@router.get(
    "/agents/{agent_id}/control/queue",
    response_model=QueuedPromptList,
)
@require_permission("control_managed_agent")
def list_queued_prompts(
    agent_id: str,
    runtime_session_id: Optional[uuid.UUID] = Query(default=None),
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> QueuedPromptList:
    """List prompts queued for an agent, optionally for one session.

    Args:
        agent_id: Managed agent id.
        runtime_session_id: Restrict to one session when set.
        current_user: Authenticated caller.
        db: Database session.

    Returns:
        The queued prompts, oldest first.
    """
    ensure_permission_in_oss(db, current_user, "control_managed_agent")
    _require_visible(db, current_user, _agent_uuid(agent_id), runtime_session_id)
    rows = crud_agent_control_command.list_queued_prompts(
        db,
        account_id=current_user.account_id,
        managed_agent_id=_agent_uuid(agent_id),
        runtime_session_id=runtime_session_id,
        sender_id=current_user.id,
    )
    # A caller can omit the session filter. Do not let that expose previews
    # after their visibility narrows to just their own sessions.
    if rows and runtime_session_id is None:
        owner = own_work_user_id(db, current_user)
        if owner is not None:
            owners = crud_runtime_session.owner_user_ids_for(
                db,
                account_id=current_user.account_id,
                session_ids=[
                    row.runtime_session_id for row in rows if row.runtime_session_id
                ],
            )
            rows = [
                row for row in rows if owners.get(str(row.runtime_session_id)) == owner
            ]
    items = []
    for position, row in enumerate(rows, start=1):
        payload = (row.envelope or {}).get("payload") or {}
        text = payload.get("text") if isinstance(payload, dict) else None
        items.append(
            QueuedPrompt(
                command_id=row.command_id,
                runtime_session_id=row.runtime_session_id,
                text=str(text or "")[:_TEXT_PREVIEW_LIMIT],
                created_at=getattr(row, "created_at", None),
                position=position,
            )
        )
    return QueuedPromptList(items=items)


@router.delete(
    "/agents/{agent_id}/control/queue/{command_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
@require_permission("control_managed_agent")
def cancel_queued_prompt(
    agent_id: str,
    command_id: str,
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> None:
    """Cancel a queued prompt that has not been sent yet.

    Args:
        agent_id: Managed agent id.
        command_id: The queued prompt's command id.
        current_user: Authenticated caller.
        db: Database session.

    Raises:
        HTTPException: 404 when no such prompt exists, 409 when it was
            already sent.
    """
    ensure_permission_in_oss(db, current_user, "control_managed_agent")
    agent_uuid = _agent_uuid(agent_id)
    existing = crud_agent_control_command.get_for_consumer(
        db,
        account_id=current_user.account_id,
        managed_agent_id=agent_uuid,
        command_id=command_id.strip(),
        for_update=True,
    )
    if existing is None or (
        "_client_request" in existing.envelope
        and (
            existing.created_by_user_id != current_user.id
            or (
                existing.kind == "command"
                and existing.envelope.get("name") != "send_message"
            )
        )
    ):
        raise HTTPException(404, "Queued prompt not found")
    _require_visible(db, current_user, agent_uuid, existing.runtime_session_id)
    if existing.status != "pending" or existing.envelope.get("_write_started"):
        raise HTTPException(409, "The prompt already left the queue")
    record = crud_agent_control_command.cancel_queued_prompt(
        db,
        account_id=current_user.account_id,
        managed_agent_id=agent_uuid,
        command_id=command_id.strip(),
        cancelled_by_user_id=current_user.id,
    )
    if record is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Queued prompt not found"
        )
    publish_queue_event(
        account_id=current_user.account_id,
        runtime_session_id=record.runtime_session_id,
        kind="prompt_dequeued",
        command_id=record.command_id,
        reason="cancelled",
    )
