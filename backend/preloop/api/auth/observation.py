"""Successful browser authentication boundaries for optional security middleware."""

from dataclasses import dataclass
from typing import Any, Mapping
from uuid import UUID

from starlette.requests import Request


@dataclass(frozen=True)
class AuthObservation:
    """Server-owned identifiers only. Never copy credentials or claims into state."""

    user_id: UUID
    login_session_id: UUID | None
    registration: bool


def mark_auth_success(
    request: Request,
    user_id: UUID,
    context: Mapping[str, Any] | None = None,
    *,
    registration: bool = False,
) -> None:
    """Expose the completed login or signup to middleware on this request only."""
    if not isinstance(request, Request):
        return
    try:
        session_id = UUID(str(context["login_session_id"])) if context else None
        if session_id is None and not registration:
            return
        observation = AuthObservation(UUID(str(user_id)), session_id, registration)
    except (ValueError, KeyError, TypeError):
        # Earlier session formats do not carry a login ID.
        return
    request.state.auth_observation = observation
