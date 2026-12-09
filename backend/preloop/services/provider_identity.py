"""Resolve stored login identities off the upload and gateway request paths."""

import asyncio
import base64
import json
import logging
from datetime import datetime, timezone
from typing import Any
from uuid import UUID

from sqlalchemy.orm import Session

from preloop.models.crud import provider_subscription as subscriptions
from preloop.models.crud.provider_subscription import ProviderIdentity
from preloop.models.db.session import get_session_factory
from preloop.services import claude_profile
from preloop.services.model_gateway_errors import ModelGatewayAPIError
from preloop.services.secret_service import (
    OPENAI_CODEX_JWT_CLAIM_PATH,
    get_secret_service,
)

logger = logging.getLogger(__name__)


def _label(value: Any, limit: int) -> str | None:
    if (
        isinstance(value, str)
        and 0 < len(value.strip()) <= limit
        and value.strip().isprintable()
    ):
        return value.strip()
    return None


def _claims(token: Any) -> dict[str, Any]:
    """Decode unverified labels, never an authentication or authorization decision."""
    if not isinstance(token, str) or len(token) > 65536:
        return {}
    parts = token.split(".")
    if len(parts) != 3:
        return {}
    try:
        body = json.loads(
            base64.urlsafe_b64decode(parts[1] + "=" * (-len(parts[1]) % 4))
        )
    except (ValueError, RecursionError):
        return {}
    return body if isinstance(body, dict) else {}


def resolve_payload(provider: str, payload: dict[str, Any]) -> ProviderIdentity | None:
    """Read only allowlisted identifiers and a known plan from a current login."""
    if provider == "openai":
        account = _label(payload.get("account_id"), 128)
        if not account:
            return None
        claims = _claims(payload.get("access"))
        auth = claims.get(OPENAI_CODEX_JWT_CLAIM_PATH)
        profile_claim = claims.get("https://api.openai.com/profile")
        member = (
            _label(auth.get("chatgpt_user_id") or auth.get("user_id"), 128)
            if isinstance(auth, dict)
            else None
        )
        member = member or _label(claims.get("sub"), 128) or account
        email = (
            _label(profile_claim.get("email"), 320)
            if isinstance(profile_claim, dict)
            else None
        )
        email = email or _label(claims.get("email"), 320)
        return ProviderIdentity(
            provider, account, member, email.lower() if email else None, "token_claims"
        )
    token = payload.get("access")
    if (
        provider != "anthropic"
        or not isinstance(token, str)
        or not token
        or not token.isascii()
        or not token.isprintable()
    ):
        return None
    profile = claude_profile.fetch_profile(token)
    if not _label(profile.organization_uuid, 128) or not _label(
        profile.account_uuid, 128
    ):
        return None
    return ProviderIdentity(
        provider,
        profile.organization_uuid,
        profile.account_uuid,
        _label(profile.email, 320),
        "provider_profile",
        profile.plan_label,
    )


def resolve_login(db: Session, account_id: UUID, key: UUID, now: datetime) -> bool:
    """Release the credential lock and connection before contacting the provider."""
    secret = subscriptions.claim_identity(db, account_id, key, now)
    if secret is None:
        db.rollback()
        return False
    provider = subscriptions.PROVIDERS[(secret.meta_data or {})["credential_type"]]
    try:
        payload = json.loads(
            get_secret_service().resolve_secret_reference(secret).value
        )
    except (ValueError, RecursionError):
        payload = None
    db.commit()
    identity = None
    if isinstance(payload, dict):
        try:
            identity = resolve_payload(provider, payload)
        except (claude_profile.SeatTokenRejectedError, ModelGatewayAPIError):
            pass
    subscriptions.finish_identity(db, account_id, key, now, identity)
    db.commit()
    return True


async def run_identity_backfill() -> None:
    """Check durable upload and retry work on API instances, outside the event loop."""

    def candidates() -> list[tuple[UUID, UUID]]:
        session_factory = get_session_factory()
        with session_factory() as db:
            return subscriptions.due_logins(db, datetime.now(timezone.utc))

    def resolve(account: UUID, key: UUID) -> None:
        session_factory = get_session_factory()
        with session_factory() as db:
            resolve_login(db, account, key, datetime.now(timezone.utc))

    while True:
        try:
            for account, key in await asyncio.to_thread(candidates):
                try:
                    await asyncio.to_thread(resolve, account, key)
                except Exception as exc:
                    # Credential and provider exceptions can carry sensitive data.
                    logger.warning(
                        "Subscription identity lookup failed (%s)",
                        type(exc).__name__,
                        extra={"secret_reference_id": str(key)},
                    )
        except Exception as exc:
            logger.warning(
                "Could not load subscription identities (%s)", type(exc).__name__
            )
        await asyncio.sleep(30)
