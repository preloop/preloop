"""Review-only policy cards through the configured approval channels."""

import logging
from html import escape
from datetime import UTC
from typing import Any

from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import (
    crud_approval_workflow,
    notification_preferences,
    policy_proposal,
)
from preloop.services.event_webhooks import outbox
from preloop.services.event_webhooks.approval_shim import (
    resolve_webhook_target,
    sync_shim_endpoint,
)
from preloop.services.policy_notice_delivery import policy_owners
from preloop.services.teams_webhook import approval_card
from preloop.utils.email import send_email

logger = logging.getLogger(__name__)


def message(summary: dict[str, Any]) -> tuple[str, str]:
    """Describe impact without including agent-supplied policy text."""
    title = "Rule proposal for review"
    warning = "May loosen access" if summary["loosens"] else "No loosening detected"
    if summary.get("impact_unknown"):
        warning = "Impact unknown · check before applying"
    noun = "rule" if summary["added"] == 1 else "rules"
    return (
        f"{warning} · {title}",
        f"{summary['added']} {noun} added, {summary['changed']} changed, {summary['removed']} removed",
    )


def notify(db: Session, row: models.PolicyProposal, url: str) -> None:
    """Deliver links only. No chat or email action carries decision authority."""
    title, body = message(row.review["summary"])
    text = f"{title}\n{body}\nReview in the console {url}"
    try:
        workflow = crud_approval_workflow.get_default(
            db, account_id=str(row.account_id)
        )
        if workflow and (target := resolve_webhook_target(workflow)):
            endpoint = sync_shim_endpoint(db, workflow)
            if endpoint:
                payload: dict[str, Any] = {"text": text}
                if target[0] == "teams":
                    payload = approval_card(
                        title, "Rule change", "pending", url, rows=[("Diff", body)]
                    )
                elif target[0] == "slack":
                    payload["blocks"] = [
                        {
                            "type": "section",
                            "text": {
                                "type": "mrkdwn",
                                "text": f"*{title}*\n{body}\n<{url}|Review in the console>",
                            },
                        }
                    ]
                outbox.enqueue_raw_delivery(
                    db,
                    endpoint=endpoint,
                    event_type="policy.proposed",
                    payload=payload,
                    natural_key=f"policy_proposal:{row.id}",
                    occurred_at=row.created_at.replace(tzinfo=UTC),
                    subject_id=None,
                )
        policy_proposal.audit(db, row, "notification_requested")
        db.commit()
    except Exception:
        db.rollback()
        logger.warning("Policy proposal chat delivery unavailable")
    try:
        for owner in policy_owners(db, row.account_id):
            prefs = notification_preferences.get_by_user(db, owner.id)
            if owner.email and (prefs is None or prefs.enable_email):
                try:
                    send_email(
                        owner.email,
                        title,
                        text,
                        f'<strong>{title}</strong><p>{body}</p><a href="{escape(url)}">Review in the console</a>',
                    )
                except Exception:
                    logger.warning("Policy proposal email failed")
    except Exception:
        logger.warning("Policy proposal email recipients unavailable")


def notify_decline(db: Session, row: models.PolicyProposal) -> None:
    """Send private feedback only to the active proposer in this account."""
    from uuid import UUID
    from preloop.models.crud import crud_user

    try:
        user = crud_user.get(db, id=UUID(row.proposer["user_id"]))
        if (
            not user
            or not user.is_active
            or user.account_id != row.account_id
            or not user.email
        ):
            return
        prefs = notification_preferences.get_by_user(db, user.id)
        if prefs and not prefs.enable_email:
            return
        title = f"Rule proposal #{str(row.id)[:8]} declined"
        reason = row.review["reason"]
        send_email(
            user.email,
            title,
            f"{title}\n{reason}",
            f"<strong>{title}</strong><p>{escape(reason)}</p>",
        )
    except Exception:
        logger.warning("Rule proposal feedback delivery failed")
