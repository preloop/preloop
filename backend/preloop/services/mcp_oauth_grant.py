"""Resolve the person behind an OAuth MCP access token.

The MCP transport and the native tool handlers each authenticate the bearer
they are given. Both use these functions, so a browser sign-in that can connect
can also call tools, and one that has ended can do neither.
"""

import logging
import time

from fastapi import HTTPException
from sqlalchemy.orm import Session

from preloop.api.auth import identity
from preloop.models import models
from preloop.models.crud import crud_api_key
from preloop.models.crud.oauth_mcp_token import crud_oauth_mcp_access_token
from preloop.services import authentication_policy

logger = logging.getLogger(__name__)


def is_refused_machine_key(db: Session, token: str) -> bool:
    """Tell whether a refused bearer is a machine key.

    Check this before ``resolve_oauth_grant``. A refused machine key cannot
    fall through to another credential namespace or owner identity.

    Args:
        db: Database session.
        token: A bearer token that did not authenticate as an API key.

    Returns:
        True when the token names a stored machine key.
    """
    if "." in token:  # A JWT is never an API key.
        return False
    # Inspect markers only.
    key = crud_api_key.get_by_key(db, key=token, include_restricted=True)
    return key is not None and key.requires_machine_authorization is True


def resolve_oauth_grant(
    db: Session, token: str
) -> tuple[models.OAuthMCPAccessToken, models.User] | None:
    """Look up a live OAuth grant and the member who made it.

    Call this only after the token was refused as an API key and as a JWT, and
    ``is_refused_machine_key`` is false.

    Args:
        db: Database session. The returned rows belong to it.
        token: The bearer token presented by the client.

    Returns:
        The stored grant and its member, or None when the token is unknown,
        revoked or expired, or the member's session has ended.
    """
    grant = crud_oauth_mcp_access_token.get_by_token(db, token=token)
    if not grant:
        return None

    if grant.is_revoked:
        logger.warning("OAuth MCP access token is revoked")
        return None

    if grant.expires_at and grant.expires_at < int(time.time()):
        logger.warning("OAuth MCP access token is expired")
        return None

    # Apply the same human-session gates as the OAuth provider.
    try:
        user = identity.require_session_membership(db, str(grant.user_id))
        authentication_policy.authorize_session_record(
            db, user, grant, purpose="access"
        )
    except HTTPException:
        return None
    return grant, user
