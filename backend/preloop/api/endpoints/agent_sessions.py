"""Sessions across agents and resumable live progress for remote clients."""

from __future__ import annotations

import uuid
from typing import Any, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.orm import Session

from preloop.api.auth import get_current_active_user
from preloop.models import models
from preloop.models.crud import (
    crud_managed_agent,
    crud_runtime_session,
    crud_runtime_session_activity,
)
from preloop.models.db.session import get_db_session
from preloop.schemas.agent_sessions import (
    AgentSessionItem,
    AgentSessionListResponse,
    AgentSessionStatus,
    SessionProgressReplayResponse,
)
from preloop.schemas.session_reader import TurnWindow
from preloop.services import session_progress_log, session_reader
from preloop.services.analytics_history import history_cutoff
from preloop.services.agent_control_dispatch import (
    control_offline_reason,
    native_control_session,
    native_session_id,
    is_ended_subagent,
    session_managed_agent,
)
from preloop.services.member_scope import own_work_user_id
from preloop.utils.permissions import require_permission

router = APIRouter()

_MAX_LIMIT = 100


#: Longest title derived from a session's first prompt.
_PROMPT_TITLE_LEN = 120


def _session_status(session: Any, agent: Any = None) -> AgentSessionStatus:
    """Map a runtime session's turn state to the list status.

    ``ended`` means the session cannot take another prompt. A Claude Code or
    Codex session whose process exited is resumed by the next prompt, so it
    is ``idle``.
    """
    if session.ended_at is not None or session.turn_state == "ended":
        if native_control_session(agent, session) and (
            session.session_source_type != "custom"
            or (not is_ended_subagent(session) and native_session_id(session, agent))
        ):
            return "idle"
        return "ended"
    if session.turn_state == "working":
        return "running"
    if session.turn_state == "waiting_for_approval":
        return "waiting_input"
    return "idle"


def _prompt_title(prompt: Optional[str]) -> Optional[str]:
    """First line of a prompt, shortened to a list title."""
    line = next(
        (part.strip() for part in (prompt or "").splitlines() if part.strip()), ""
    )
    if not line:
        return None
    if len(line) <= _PROMPT_TITLE_LEN:
        return line
    return line[: _PROMPT_TITLE_LEN - 1].rstrip() + "…"


def _decode_cursor(cursor: Optional[str]) -> int:
    if not cursor:
        return 0
    try:
        offset = int(cursor)
    except ValueError:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid cursor"
        ) from None
    if offset < 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid cursor"
        )
    return offset


@router.get("/agent-sessions", response_model=AgentSessionListResponse)
@require_permission("view_runtime_sessions")
def list_agent_sessions(
    session_status: Literal["live", "recent", "all"] = Query("all", alias="status"),
    limit: int = Query(50, ge=1, le=_MAX_LIMIT),
    cursor: Optional[str] = Query(None),
    managed_agent_id: Optional[uuid.UUID] = Query(None),
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> AgentSessionListResponse:
    """List live and recent sessions of every controllable agent.

    The sessions-first home of the web console and mobile apps. Live
    sessions come first, then the rest by last activity. A sync handler:
    FastAPI runs it in the threadpool, off the event loop.

    Args:
        session_status: ``live``, ``recent`` or ``all``.
        limit: Page size.
        cursor: ``next_cursor`` from the previous page.
        managed_agent_id: Only this agent's sessions; ``all`` then reaches
            past the recent window, so ``limit=1`` is its latest conversation.
        current_user: Caller.
        db: Database session.

    Returns:
        One page of sessions.

    Raises:
        HTTPException: 404 when ``managed_agent_id`` is not the caller's.
    """
    account_id = str(current_user.account_id)
    own_only = own_work_user_id(db, current_user)
    offset = _decode_cursor(cursor)
    agent_source: Optional[tuple[str, str]] = None
    if managed_agent_id is not None:
        filter_agent = crud_managed_agent.get_for_account(
            db, account_id=account_id, agent_id=str(managed_agent_id)
        )
        if filter_agent is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="Agent not found"
            )
        agent_source = (
            str(filter_agent.session_source_type),
            str(filter_agent.session_source_id),
        )
    rows = crud_runtime_session.list_agent_sessions_page(
        db,
        account_id=account_id,
        status=session_status,
        limit=limit,
        offset=offset,
        agent_source=agent_source,
    )
    untitled = [session.id for session, _, _, _ in rows if not session.title]
    prompts = crud_runtime_session_activity.first_prompts(
        db, account_id=account_id, runtime_session_ids=untitled
    )
    agents: dict[tuple[str, str], Any] = {}
    reasons: dict[str, Optional[str]] = {}
    items: list[AgentSessionItem] = []
    for session, live, queued, last_exchange in rows:
        key = (
            str(session.runtime_principal_type or session.session_source_type),
            str(session.runtime_principal_id or session.session_source_id),
        )
        if key not in agents:
            agents[key] = session_managed_agent(
                db, account_id=account_id, session=session
            )
        agent = agents[key]
        if own_only is not None and (
            agent is None or str(agent.owner_user_id) != str(own_only)
        ):
            # Another member's session, and this account keeps work private.
            continue
        reason: Optional[str] = "not_installed"
        if agent is not None:
            agent_key = str(agent.id)
            if agent_key not in reasons:
                reasons[agent_key] = control_offline_reason(db, agent)
            reason = reasons[agent_key]
        items.append(
            AgentSessionItem(
                runtime_session_id=session.id,
                managed_agent_id=agent.id if agent is not None else None,
                agent_kind=str(
                    (agent.agent_kind if agent is not None else None)
                    or session.session_source_type
                ),
                agent_name=agent.display_name if agent is not None else None,
                title=session.title or _prompt_title(prompts.get(str(session.id))),
                status=_session_status(session, agent),
                live=live,
                last_activity_at=session.last_activity_at or session.started_at,
                last_exchange_at=last_exchange,
                latest_seq=session_progress_log.latest_seq(str(session.id)),
                queued_prompts=queued,
                control_online=agent is not None and reason is None,
                control_offline_reason=reason,
            )
        )
    next_cursor = str(offset + len(rows)) if len(rows) == limit else None
    return AgentSessionListResponse(items=items, next_cursor=next_cursor)


@router.get(
    "/runtime-sessions/{runtime_session_id}/progress",
    response_model=SessionProgressReplayResponse,
)
@require_permission("view_runtime_sessions")
def get_session_progress(
    runtime_session_id: str,
    after_seq: int = Query(0, ge=0),
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> SessionProgressReplayResponse:
    """Return the ``session_progress`` events a client missed.

    A client keeps the last ``seq`` it saw per session and calls this after
    reconnecting or on a gap. ``reset`` means the events are gone; reload the
    thread from the activity stream.

    Args:
        runtime_session_id: Session to read.
        after_seq: Last ``seq`` the client saw.
        current_user: Caller.
        db: Database session.

    Returns:
        The missed events, the latest ``seq`` and the reset flag.

    Raises:
        HTTPException: 404 when the session is not in the caller's account.
    """
    try:
        uuid.UUID(runtime_session_id)
    except ValueError:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Runtime session not found"
        ) from None
    session = crud_runtime_session.get_account_session(
        db,
        account_id=str(current_user.account_id),
        runtime_session_id=runtime_session_id,
    )
    if session is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Runtime session not found"
        )
    replay = session_progress_log.events_after(str(session.id), after_seq)
    return SessionProgressReplayResponse(
        runtime_session_id=session.id,
        events=replay.events,
        latest_seq=replay.latest_seq,
        reset=replay.reset,
    )


@router.get("/runtime-sessions/{runtime_session_id}/turns")
@require_permission("view_runtime_sessions")
def runtime_turns(
    runtime_session_id: uuid.UUID,
    limit: int = Query(50, ge=1, le=50),
    before: str | None = Query(None, min_length=1, max_length=255),
    after: str | None = Query(None, min_length=1, max_length=255),
    around: str | None = Query(None, min_length=1, max_length=255),
    changed_since: int | None = Query(None, ge=0),
    count_only: bool = False,
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> TurnWindow:
    """Load bounded durable turns and a replay position for live progress."""
    if sum(value is not None for value in (before, after, around, changed_since)) > 1:
        raise HTTPException(422, "Choose one turn position")
    scope = session_reader.reader_scope(db, current_user)
    summary = session_reader.resolve(
        db, current_user, str(runtime_session_id), scope=scope
    )
    seq = session_progress_log.latest_seq(str(runtime_session_id))
    try:
        page = crud_runtime_session_activity.turn_window(
            db,
            account_id=current_user.account_id,
            runtime_session_id=runtime_session_id,
            before=before,
            after=after,
            around=around,
            limit=limit,
            count_only=count_only,
            changed_since=changed_since,
            costs=scope.costs,
            captured_since=history_cutoff(db, account=current_user.account),
        )
    except LookupError as exc:
        raise HTTPException(404, "Turn not found") from exc
    return TurnWindow.model_validate(
        {
            **page,
            "latest_seq": seq,
            "control": summary.control,
            "cost_withheld": not scope.costs,
        }
    )
