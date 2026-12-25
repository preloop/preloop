"""Push notifications for remote Talk sessions.

Two categories, sent to the person who drives the session remotely:

* ``TALK_TURN_FINISHED``: a turn started from a remote client (a Talk
  prompt, so it has a command id) finished. Gated by the user's
  ``notify_talk_turn_finished`` preference.
* ``TALK_WAITING_INPUT``: the agent is blocked on the user outside the
  approval-request flow. Gated by ``notify_when_needed`` like approvals.
"""

from __future__ import annotations

import logging
from typing import Any, Optional

from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import (
    crud_agent_control_command,
    crud_managed_agent,
    crud_runtime_session,
    crud_user,
    notification_preferences,
)

logger = logging.getLogger(__name__)

CATEGORY_TURN_FINISHED = "TALK_TURN_FINISHED"
CATEGORY_WAITING_INPUT = "TALK_WAITING_INPUT"
#: ``session_progress`` kind to push category.
PUSH_KINDS = {
    "turn_completed": CATEGORY_TURN_FINISHED,
    "waiting_input": CATEGORY_WAITING_INPUT,
}
_THREAD_ID = "talk-sessions"


def _recipient(
    db: Session,
    *,
    agent_account_id: str,
    managed_agent_id: Optional[str],
    command_id: Optional[str],
) -> Optional[models.User]:
    """Return who sent the turn, else the agent's owner."""
    user_id: Any = None
    if command_id:
        command = crud_agent_control_command.get_by_command_id(
            db,
            account_id=agent_account_id,
            managed_agent_id=managed_agent_id,
            command_id=command_id,
        )
        user_id = getattr(command, "created_by_user_id", None)
    if user_id is None and managed_agent_id:
        agent = crud_managed_agent.get(db, managed_agent_id)
        user_id = getattr(agent, "owner_user_id", None)
    if user_id is None:
        return None
    return crud_user.get(db, user_id)


def notify_talk_event(
    db: Session,
    *,
    kind: str,
    agent_account_id: str,
    runtime_session_id: str,
    managed_agent_id: Optional[str],
    command_id: Optional[str],
    text: Optional[str] = None,
) -> int:
    """Push one Talk event to the user driving the session.

    Args:
        db: Database session.
        kind: ``turn_completed`` or ``waiting_input``; others are ignored.
        agent_account_id: Account the agent's control connection belongs to.
        runtime_session_id: Session to deep-link into.
        managed_agent_id: Agent that produced the event.
        command_id: Command whose turn this is; None for a turn started at
            the agent's own terminal.
        text: Body text: the final reply for ``turn_completed``, what the
            agent asked for ``waiting_input``. Only its first line is used.

    Returns:
        The number of devices the push reached.
    """
    category = PUSH_KINDS.get(kind)
    if category is None:
        return 0
    if category == CATEGORY_TURN_FINISHED and not command_id:
        # Only turns a remote client started; the terminal user is watching.
        return 0
    user = _recipient(
        db,
        agent_account_id=agent_account_id,
        managed_agent_id=managed_agent_id,
        command_id=command_id,
    )
    if user is None:
        return 0
    prefs = notification_preferences.get_by_user(db, user.id)
    if (
        category == CATEGORY_TURN_FINISHED
        and getattr(prefs, "notify_talk_turn_finished", True) is False
    ):
        return 0
    agent = crud_managed_agent.get(db, managed_agent_id) if managed_agent_id else None
    session = crud_runtime_session.get(
        db, runtime_session_id, account_id=str(user.account_id)
    )
    name = getattr(agent, "display_name", None) or "Your agent"
    session_title = getattr(session, "title", None) or ""
    first_line = next(
        (line.strip() for line in (text or "").splitlines() if line.strip()), ""
    )
    if category == CATEGORY_TURN_FINISHED:
        title = f"{name} finished"
        body = first_line or session_title or "The turn you sent has finished."
    else:
        title = f"{name} needs your input"
        body = first_line or session_title or "The agent is waiting for you."
    from preloop.services.policy_notice_delivery import send_push_to_owners

    return send_push_to_owners(
        db,
        [user],
        title=title,
        body=body,
        data={
            "type": category.lower(),
            "managed_agent_id": str(managed_agent_id or ""),
            "runtime_session_id": str(runtime_session_id),
            "url": f"/console/runtime-sessions/{runtime_session_id}",
            "account_id": str(user.account_id),
        },
        thread_id=_THREAD_ID,
        category=category,
        preference="notify_when_needed"
        if category == CATEGORY_WAITING_INPUT
        else "notify_talk_turn_finished",
    )
