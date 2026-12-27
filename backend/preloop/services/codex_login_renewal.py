"""Renew stored Codex logins in the background, long before they expire.

A Codex login and Preloop's copy of it share one refresh token, and OpenAI
accepts each refresh token once. A gateway that renews only when a model
request arrives near the expiry loses that race whenever nobody is working at
that moment. This pass needs no traffic: it renews each login once half its
lifetime is left, and the enrolled machine then pulls the new login.

It also says so, once, when a login ended and only a person can restore it.
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any, Literal
from uuid import UUID

from sqlalchemy.orm import Session

from preloop.models.crud import crud_ai_model
from preloop.models.crud.secret_reference import crud_secret_reference
from preloop.models.db.session import get_session_factory
from preloop.services.model_credential_health import (
    record_gateway_credential_outcome,
)
from preloop.services.model_gateway_budget import is_built_in_hosted_model
from preloop.services.model_gateway_errors import SUBSCRIPTION_RECONNECT_ERROR
from preloop.services.secret_service import (
    LOCAL_ENCRYPTED_BACKEND,
    OPENAI_CODEX_OAUTH_CREDENTIAL_TYPE,
    CredentialRefreshError,
    get_secret_service,
)
from preloop.utils.encryption import decrypt_value

logger = logging.getLogger(__name__)

#: Seconds between passes. The attempts themselves have their own window.
POLL_SECONDS = 60

Outcome = Literal[
    "not_due", "waiting", "renewed", "unknown", "refused", "sign_in_required"
]


def _needs_attention(secret: Any) -> bool:
    """Whether a renewal, or the notice that one is impossible, is due now."""
    service = get_secret_service()
    if service.oauth_repair_required(secret):
        return False
    try:
        payload = json.loads(decrypt_value(secret.encrypted_value or ""))
    except (TypeError, ValueError):
        return False
    return (
        isinstance(payload, dict)
        and bool(payload.get("refresh"))
        and service.openai_codex_renewal_due(payload)
        and not service.openai_codex_renewal_waits(secret, payload, early=True)
    )


def due_logins(db: Session) -> list[UUID]:
    """List the Codex logins this pass has to work on.

    Args:
        db: Database session.

    Returns:
        Secret ids, without logins that no model uses or that were handed back.
    """
    return [
        secret.id
        for secret in crud_secret_reference.logins_in_use(
            db, credential_type=OPENAI_CODEX_OAUTH_CREDENTIAL_TYPE
        )
        if _needs_attention(secret)
    ]


def renew_login(db: Session, secret_id: UUID) -> Outcome:
    """Renew one login under its row lock, if it is still due.

    Args:
        db: Session owned by this attempt.
        secret_id: The login.

    Returns:
        What happened. ``unknown`` means OpenAI did not answer; ``refused``
        means it did, and the access token still works for now.
    """
    model = crud_ai_model.first_using_login(db, secret_id=secret_id)
    secret = model.credentials_secret if model is not None else None
    if (
        model is None
        or secret is None
        or secret.subscription_return_started
        or secret.backend_type != LOCAL_ENCRYPTED_BACKEND
        or model.credential_type != OPENAI_CODEX_OAUTH_CREDENTIAL_TYPE
    ):
        return "not_due"
    service = get_secret_service()
    before = (secret.version, (secret.meta_data or {}).get("last_refresh_failed_at"))
    try:
        payload = service.renew_openai_codex_login(model, db=db)
    except CredentialRefreshError:
        db.refresh(secret)
        if not service.oauth_repair_required(secret):
            return "unknown"
        # The record that a refused model request leaves, so one lapse is
        # announced once no matter which of the two notices it first.
        record_gateway_credential_outcome(
            db,
            ai_model=model,
            status_code=401,
            error_class=SUBSCRIPTION_RECONNECT_ERROR,
            error_detail=None,
            credential_type=OPENAI_CODEX_OAUTH_CREDENTIAL_TYPE,
            hosted=is_built_in_hosted_model(model),
        )
        return "sign_in_required"
    if secret.version != before[0]:
        return "renewed"
    if (secret.meta_data or {}).get("last_refresh_failed_at") != before[1]:
        return "refused" if service.refresh_refused(secret) else "unknown"
    return "waiting" if service.openai_codex_renewal_due(payload) else "not_due"


async def run_codex_login_renewal() -> None:
    """Renew due logins on API instances, outside the event loop."""

    def candidates() -> list[UUID]:
        with get_session_factory()() as db:
            return due_logins(db)

    def renew(secret_id: UUID) -> Outcome:
        with get_session_factory()() as db:
            return renew_login(db, secret_id)

    while True:
        try:
            for secret_id in await asyncio.to_thread(candidates):
                try:
                    outcome: str = await asyncio.to_thread(renew, secret_id)
                except Exception as exc:
                    # Credential and provider exceptions can carry sensitive data.
                    outcome = type(exc).__name__
                logger.info(
                    "Codex login renewal: %s",
                    outcome,
                    extra={"secret_reference_id": str(secret_id)},
                )
        except Exception as exc:
            logger.warning("Could not load Codex logins (%s)", type(exc).__name__)
        await asyncio.sleep(POLL_SECONDS)
