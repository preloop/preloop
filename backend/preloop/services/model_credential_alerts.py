"""Best-effort owner email for a serialized credential rejection claim.

The caller persists the claim with the rejection under the secret row lock
before enqueueing. A queue or email failure consumes that episode, matching
flow failure alerts: delivery failures must never produce notification storms.
"""

from __future__ import annotations

import atexit
import html
import logging
import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Any
from urllib.parse import urljoin

from sqlalchemy.orm import Session

from preloop.models.db import get_session_factory
from preloop.services.flow_failure_alerts import _send_emails
from preloop.services.policy_notice_delivery import (
    _base_url,
    policy_owners,
    send_push_to_owners,
)
from preloop.utils.secret_scrubbing import scrub_secrets

logger = logging.getLogger(__name__)
_PENDING = threading.BoundedSemaphore(32)
_EXECUTOR = ThreadPoolExecutor(max_workers=1, thread_name_prefix="credential-alert")
atexit.register(_EXECUTOR.shutdown, wait=False, cancel_futures=True)


def subscription_sign_in_remedy(provider: str) -> str:
    """Say how to sign in again, on the machine that owns the login.

    Args:
        provider: The model's provider name.

    Returns:
        An instruction that reads after "Remedy:".
    """
    if provider.strip().lower() != "anthropic":
        return (
            "run `codex login` on the enrolled machine; the next Codex prompt "
            "sends the new login to Preloop"
        )
    return (
        "on the enrolled machine, sign in with `claude auth login`, then run "
        '`preloop agents reconnect "Claude Code" --from-local`'
    )


def rejection_notice_data(model: Any, rejection: dict[str, Any]) -> dict[str, Any]:
    """Build an allowlisted notice payload without credential material.

    Args:
        model: Model snapshot used by the rejected request.
        rejection: Sanitized provider verdict stored under the row lock.

    Returns:
        Fields suitable for audit, webhook and owner email.
    """
    billing = rejection.get("status_code") == 402
    subscription = rejection.get("credential_kind") == "subscription"
    if subscription:
        remedy = subscription_sign_in_remedy(str(rejection.get("provider") or ""))
    elif billing:
        remedy = "add credits or replace the key"
    else:
        remedy = "replace or rotate the API key for this model"
    return {
        "ai_model_id": str(model.id),
        "model_name": scrub_secrets(str(model.name)) or "Model",
        "reference_id": str(model.credentials_secret_id),
        "provider": scrub_secrets(str(rejection.get("provider") or "Provider")),
        "code": "upstream_billing_rejected" if billing else "upstream_auth_rejected",
        "message": rejection.get("message") or "No provider detail was returned.",
        "first_rejected_at": rejection["first_rejected_at"],
        "remedy": remedy,
        "credential_kind": "subscription" if subscription else "api_key",
    }


def is_codex_sign_in(data: dict[str, Any]) -> bool:
    """Whether the notice is about a Codex login, which the console can renew."""
    return (
        data.get("credential_kind") == "subscription"
        and str(data.get("provider") or "").strip().lower() != "anthropic"
    )


def codex_sign_in_title(waiting: int) -> str:
    """Say that the sign-in expired and how many flows it holds up."""
    title = "Codex sign-in expired."
    if waiting:
        title += f" {waiting} flow{'s are' if waiting != 1 else ' is'} waiting"
    return title


def codex_sign_in_url() -> str:
    """Console page with the "Sign in again" button."""
    return urljoin(_base_url(), "console/settings/subscriptions")


def _codex_sign_in_message(data: dict[str, Any], waiting: int) -> dict[str, str]:
    """Render the one notice of a lapsed Codex login."""
    subject = codex_sign_in_title(waiting)
    url = codex_sign_in_url()
    lines = [
        subject,
        f"Codex model '{data['model_name']}' cannot run until somebody signs in "
        "to ChatGPT again.",
        f"Sign in again: {url}",
        f"Or {data['remedy']}.",
        "Waiting runs start by themselves after the sign-in. This notice is sent "
        "once per lapse.",
    ]
    return {
        "subject": subject,
        "text": "\n\n".join(lines),
        "html": "".join(
            f'<p><a href="{html.escape(url)}">Sign in again</a></p>'
            if line.startswith("Sign in again: ")
            else f"<p>{html.escape(line)}</p>"
            for line in lines
        ),
    }


def build_credential_rejection_message(
    data: dict[str, Any], *, waiting: int = 0
) -> dict[str, str]:
    """Render the provider verdict and remedy for an account owner.

    Args:
        data: The payload from :func:`rejection_notice_data`.
        waiting: Flows held up by a lapsed Codex login.

    Returns:
        ``subject``, ``text`` and ``html``.
    """
    if is_codex_sign_in(data):
        return _codex_sign_in_message(data, waiting)
    subscription = data.get("credential_kind") == "subscription"
    subject = (
        f"Subscription login expired for model '{data['model_name']}'"
        if subscription
        else f"API key rejected for model '{data['model_name']}'"
    )
    what = "subscription login" if subscription else "API key"
    lines = [
        subject,
        f"Provider: {data['provider']}",
        data["message"] if subscription else f"Provider message: {data['message']}",
        f"First rejected at: {data['first_rejected_at']}",
        f"Remedy: {data['remedy']}.",
        f"This rejection came from the provider about the model's {what}; "
        "it does not concern your Preloop login.",
        "One notice is sent per rejection episode. Acceptance or "
        f"{'a new sign-in' if subscription else 'key replacement'} clears the mark.",
    ]
    return {
        "subject": subject,
        "text": "\n\n".join(lines),
        "html": "".join(f"<p>{html.escape(line)}</p>" for line in lines),
    }


def deliver_rejection_notice(
    db: Session, *, account_id: Any, data: dict[str, Any]
) -> None:
    """Email the owners, and push a lapsed Codex login to their phones.

    Args:
        db: Session owned by the delivery worker.
        account_id: Account of the credential.
        data: The payload from :func:`rejection_notice_data`.
    """
    owners = policy_owners(db, account_id)
    if not is_codex_sign_in(data):
        _send_emails(db, owners, build_credential_rejection_message(data))
        return
    from preloop.models.crud import crud_flow_execution

    waiting = crud_flow_execution.flows_waiting_for_sign_in(
        db, account_id=account_id, agent_type="codex"
    )
    _send_emails(db, owners, build_credential_rejection_message(data, waiting=waiting))
    send_push_to_owners(
        db,
        owners,
        title=codex_sign_in_title(waiting),
        body="Sign in again to continue.",
        data={
            "type": "codex_sign_in",
            "url": "/console/settings/subscriptions",
            "account_id": str(account_id),
        },
        thread_id="codex-sign-in",
    )


def enqueue_credential_rejection_notice(
    *, account_id: Any, data: dict[str, Any]
) -> None:
    """Defer owner lookup and email without delaying the gateway response."""
    if not _PENDING.acquire(blocking=False):
        logger.warning("Credential notice queue is full; dropping claimed notice")
        return

    def deliver() -> None:
        """Use a worker-owned session; the gateway session may already be closed."""
        try:
            with get_session_factory()() as db:
                deliver_rejection_notice(db, account_id=account_id, data=data)
        except Exception:
            logger.warning("Credential rejection notice failed")
        finally:
            _PENDING.release()

    try:
        _EXECUTOR.submit(deliver)
    except Exception:
        _PENDING.release()
        logger.warning("Could not enqueue credential rejection notice")
