"""Health of a model's credential as the upstream provider last judged it.

A stored API key can stop working without anything changing in Preloop: the
key is revoked, its provider account is deleted, or it was pasted from the
wrong provider account. Until now the only trace was a 401 on each request,
so a dead key failed run after run while the model row still read ``active``.

The gateway records the provider's verdict on the credential secret itself:

* an upstream ``401`` or billing ``402`` on an API-key credential stores a small
  authentication or billing rejection object in the secret's ``meta_data``;
* the next request the provider accepts with that credential removes it;
* replacing or rotating the key removes it.

A stored Claude or Codex subscription login is recorded the same way when the
provider no longer accepts it. A login that Claude Code renews on the enrolled
machine gets ten minutes to do so first.

``AIModel`` reads the object back as ``credentials_status == "error"`` with a
summary, so the console's model attention marker, the API and the CLI that
already show a failed OAuth refresh show a rejected API key the same way.

Nothing here reads, stores or logs key material.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any, Optional

from sqlalchemy.orm import Session

from preloop.services.model_gateway_errors import (
    CLAUDE_SUBSCRIPTION_RECONNECT_ERROR,
    SUBSCRIPTION_RECONNECT_ERROR,
    SUBSCRIPTION_RENEWING_ERROR,
    provider_message_from_label,
)
from preloop.models.crud.secret_reference import (
    LOCAL_RENEWAL_GRACE,
    crud_secret_reference,
)
from preloop.models.models.secret_reference import UPSTREAM_AUTH_REJECTION_KEY
from preloop.services.upstream_errors import (
    ERROR_CLASS_UPSTREAM_AUTH,
    ERROR_CLASS_UPSTREAM_QUOTA_EXHAUSTED,
)
from preloop.utils.jsonb_sanitize import sanitize_string
from preloop.utils.secret_scrubbing import scrub_secrets

logger = logging.getLogger(__name__)

#: Error code surfaced as ``credentials_last_error_code`` for a rejected key.
UPSTREAM_AUTH_REJECTED_CODE = "upstream_auth_rejected"
UPSTREAM_BILLING_REJECTED_CODE = "upstream_billing_rejected"

_SUBSCRIPTION_REJECTED_CLASSES = frozenset(
    {
        CLAUDE_SUBSCRIPTION_RECONNECT_ERROR,
        SUBSCRIPTION_RECONNECT_ERROR,
        ERROR_CLASS_UPSTREAM_AUTH,
    }
)

#: Longest provider message kept on the secret row.
_MAX_PROVIDER_MESSAGE_CHARS = 200

__all__ = [
    "UPSTREAM_AUTH_REJECTED_CODE",
    "UPSTREAM_BILLING_REJECTED_CODE",
    "UPSTREAM_AUTH_REJECTION_KEY",
    "credential_rejection",
    "credential_rejection_summary",
    "record_gateway_credential_outcome",
]


def credential_rejection(secret: Any) -> Optional[dict[str, Any]]:
    """Return the stored upstream rejection for a credential secret, if any.

    Args:
        secret: A ``SecretReference`` (or ``None``).

    Returns:
        The rejection object, or ``None`` when the provider has not rejected
        the stored key since it was last accepted, replaced or rotated.
    """
    rejection = getattr(secret, "upstream_credential_rejection", None)
    return rejection if isinstance(rejection, dict) else None


def credential_rejection_summary(rejection: dict[str, Any]) -> str:
    """Describe a stored rejection in one sentence, without key material.

    Args:
        rejection: The object returned by :func:`credential_rejection`.

    Returns:
        A sentence naming the provider, its HTTP status and message, and since
        when the stored key has been rejected.
    """
    provider = str(rejection.get("provider") or "The upstream provider")
    status_code = rejection.get("status_code") or 401
    message = str(rejection.get("message") or "").strip()
    detail = f"HTTP {status_code}"
    if message:
        detail = f"{detail}: {message}"
    subject = (
        "subscription login"
        if rejection.get("credential_kind") == "subscription"
        else "API key"
    )
    summary = f"{provider} rejected the stored {subject} ({detail})."
    first = rejection.get("first_rejected_at")
    if isinstance(first, str) and first:
        summary = f"{summary} Rejected since {first}."
    return summary


def _is_subscription_login(ai_model: Any) -> bool:
    """Whether the model runs on a stored Claude or Codex subscription login."""
    from preloop.services.secret_service import PRINCIPAL_BOUND_OAUTH_CREDENTIAL_TYPES

    return (
        getattr(ai_model, "credential_type", None)
        in PRINCIPAL_BOUND_OAUTH_CREDENTIAL_TYPES
    )


def record_gateway_credential_outcome(
    db: Session,
    *,
    ai_model: Any,
    status_code: int,
    error_class: Optional[str],
    error_detail: Optional[str],
    credential_type: Optional[str],
    hosted: bool = False,
    renewed_locally: bool = False,
) -> None:
    """Record what one gateway request proved about the model's credential.

    Only customer-owned models with an API key or a subscription login are
    tracked. Both share one record, one notice and one episode rule. A
    deployment-provided model's key is the operator's concern and must not
    show up as a customer's credential problem: that covers system models
    (no owning account) and account rows marked ``hosted``.

    Args:
        db: The gateway's own short bookkeeping session. Each write commits.
        ai_model: The model row or gateway snapshot the request used.
        status_code: Status recorded for the request.
        error_class: Recorded error class, if the request failed.
        error_detail: Provider message recorded for the failure.
        credential_type: Credential type the gateway sent upstream.
        hosted: The model is deployment-provided (operator-paid), by the same
            rule billing uses. Its key is never a customer's to rotate.
        renewed_locally: The subscription login is a copy that Claude Code
            renews on the enrolled machine, so one refusal proves nothing yet.
    """
    subscription = _is_subscription_login(ai_model)
    if hosted or not (subscription or credential_type == "api_key"):
        return
    model_id = getattr(ai_model, "id", None)
    if model_id is None or getattr(ai_model, "account_id", None) is None:
        return

    waiting = subscription and error_class == SUBSCRIPTION_RENEWING_ERROR
    if subscription:
        rejected = waiting or (
            # A dead Codex login is answered with a 403, a Claude one with a 401.
            status_code in (401, 403) and error_class in _SUBSCRIPTION_REJECTED_CLASSES
        )
    else:
        rejected = (
            status_code == 401 and error_class == ERROR_CLASS_UPSTREAM_AUTH
        ) or (
            status_code == 402 and error_class == ERROR_CLASS_UPSTREAM_QUOTA_EXHAUSTED
        )
    if rejected:
        # Provider bodies can carry NUL or lone surrogates, which PostgreSQL
        # refuses in JSONB; an unsanitized message would lose the record.
        # The recorded detail is the client-facing message, which names the
        # upstream origin (#2288); the credential keeps the provider's own
        # sentence, as the summary already says who rejected the key.
        message = sanitize_string(
            " ".join(
                str(
                    scrub_secrets(provider_message_from_label(error_detail)) or ""
                ).split()
            ),
            max_chars=_MAX_PROVIDER_MESSAGE_CHARS,
        )
        if subscription:
            # The recorded detail is Preloop's own advice to the agent's user,
            # not the provider's sentence.
            message = "The stored subscription login is no longer valid."
        now = datetime.now(timezone.utc)
        outcome = crud_secret_reference.record_upstream_auth_rejection(
            db,
            ai_model_id=model_id,
            secret_id=getattr(ai_model, "credentials_secret_id", None),
            version=getattr(ai_model, "credentials_version", None),
            provider=str(getattr(ai_model, "provider_name", "") or ""),
            status_code=401 if subscription else status_code,
            message=message,
            now=now,
            commit=False,
            **(
                {
                    "subscription": True,
                    "grace": LOCAL_RENEWAL_GRACE
                    if waiting or renewed_locally
                    else None,
                }
                if subscription
                else {}
            ),
        )
        if outcome.first_rejection is True:
            from preloop.models.crud import crud_audit_log
            from preloop.services.model_credential_alerts import (
                enqueue_credential_rejection_notice,
                rejection_notice_data,
            )
            from preloop.services.event_webhooks.events import (
                EVENT_AI_MODEL_CREDENTIAL_REJECTED,
            )
            from preloop.services.event_webhooks.outbox import enqueue_event

            assert outcome.rejection is not None
            data = rejection_notice_data(ai_model, outcome.rejection)
            # The secret row lock serializes read/claim across replicas, just
            # as the failure-streak alert's lock serializes its audit claim.
            crud_audit_log.log_action(
                db,
                account_id=ai_model.account_id,
                action="ai_model.credential_rejected",
                resource_type="ai_model",
                resource_id=str(model_id),
                status="error",
                details=data,
                commit=False,
            )
            enqueue_event(
                db,
                account_id=ai_model.account_id,
                event_type=EVENT_AI_MODEL_CREDENTIAL_REJECTED,
                data=data,
                occurred_at=now,
                natural_key=(
                    f"credential_rejected:{data['reference_id']}:"
                    f"{data['code']}:{data['first_rejected_at']}"
                ),
                subject_id=model_id,
            )
            db.commit()
            enqueue_credential_rejection_notice(
                account_id=ai_model.account_id, data=data
            )
        elif outcome.written is True:
            db.commit()
        else:
            db.rollback()
        return

    if status_code < 400 and getattr(ai_model, "credentials_rejected", False):
        crud_secret_reference.clear_upstream_auth_rejection(
            db,
            ai_model_id=model_id,
            secret_id=getattr(ai_model, "credentials_secret_id", None),
            version=getattr(ai_model, "credentials_version", None),
            now=datetime.now(timezone.utc),
        )
