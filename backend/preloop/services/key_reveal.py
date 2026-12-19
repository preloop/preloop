"""Short-lived console grants. A review never generates or stores a raw key."""

import hashlib
import hmac
import json
import time
from typing import Literal
from uuid import UUID, uuid4

from fastapi import HTTPException, Request
from preloop.config import settings
from preloop.models import models
from preloop.utils import permissions
from pydantic import BaseModel, ConfigDict, Field


def require_person(request: Request, user: models.User) -> str:
    """Accept only a verified browser session outside management dispatch."""
    auth = vars(user)
    session = auth.get("_auth_session_digest")
    if (
        not session
        or auth.get("_auth_cli_session")
        or auth.get("_auth_bound_channel_action")
        or auth.get("_auth_api_key") is not None
        or getattr(request.state, "impersonated_by", None)
        or permissions.current_mutation.get() is not None
    ):
        raise HTTPException(403, "Sign in to the console to make this change.")
    return str(session)


class KeyDraft(BaseModel):
    """Only supported purposes are selectable, never arbitrary decision scopes."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: str = Field(min_length=1, max_length=100)
    days: int | None = Field(default=30, ge=1, le=365)
    access: Literal["read", "write", "personal"] = "read"
    tool_set_id: UUID | None = None
    agent_id: UUID | None = None

    @property
    def scopes(self) -> list[str]:
        """Match MCP enforcement. A personal integration retains full API access."""
        if self.access == "personal":
            return []
        return ["mcp:read", "mcp:write"] if self.access == "write" else ["mcp:read"]


class Review(BaseModel):
    """A session-bound handle, never used in a URL."""

    handle: str = Field(min_length=1, max_length=160)


class KeyGrant(KeyDraft, Review):
    """Submit the reviewed choices with the handle and fresh step-up."""


def _signature(
    purpose: str, user: models.User, session: str, draft: BaseModel, nonce: str
) -> str:
    body = json.dumps(
        [
            purpose,
            str(user.account_id),
            str(user.id),
            session,
            nonce,
            draft.model_dump(mode="json", exclude={"handle"}),
        ],
        sort_keys=True,
    )
    return hmac.new(
        settings.security.secret_key.encode(), body.encode(), hashlib.sha256
    ).hexdigest()


def review(purpose: str, user: models.User, session: str, draft: BaseModel) -> str:
    """Bind all choices to the verified account, person and current browser."""
    nonce = f"{uuid4().hex}.{int(time.time()) + 300}"
    return f"{nonce}.{_signature(purpose, user, session, draft, nonce)}"


def verify(
    purpose: str, user: models.User, session: str, draft: BaseModel, handle: str
) -> UUID:
    """Reject expired reviews or any change to the authorized request."""
    nonce, _, mac = handle.rpartition(".")
    if hmac.compare_digest(
        mac.encode(), _signature(purpose, user, session, draft, nonce).encode()
    ):
        identifier, _, expires = nonce.partition(".")
        if int(expires) > time.time():
            return UUID(identifier)
    raise HTTPException(409, "Review the change again.")
