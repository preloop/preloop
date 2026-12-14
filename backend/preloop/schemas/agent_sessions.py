"""Schemas for the cross-agent sessions list and the progress resume read."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal, Optional
from uuid import UUID

from pydantic import BaseModel

AgentSessionStatus = Literal["running", "waiting_input", "idle", "ended"]


class AgentSessionItem(BaseModel):
    """One live or recent session of a controllable agent."""

    runtime_session_id: UUID
    managed_agent_id: Optional[UUID] = None
    agent_kind: str
    agent_name: Optional[str] = None
    title: Optional[str] = None
    status: AgentSessionStatus
    live: bool
    last_activity_at: Optional[datetime] = None
    last_exchange_at: Optional[datetime] = None
    latest_seq: int = 0
    queued_prompts: int = 0
    control_online: bool = False
    control_offline_reason: Optional[str] = None


class AgentSessionListResponse(BaseModel):
    """A page of agent sessions, live first, then by last activity."""

    items: list[AgentSessionItem]
    next_cursor: Optional[str] = None


class SessionProgressReplayResponse(BaseModel):
    """``session_progress`` events after a client's last seen ``seq``."""

    runtime_session_id: UUID
    events: list[dict[str, Any]]
    latest_seq: int
    #: The requested position is no longer kept; reload the thread.
    reset: bool
