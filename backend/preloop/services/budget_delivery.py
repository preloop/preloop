"""Deliver budget notifications independently of gateway decisions."""

import asyncio
import logging
import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import budget_notice, notification_preferences
from preloop.models.crud.budget import (
    budget_basis,
    crud_budget_policy,
    get_period_end,
)
from preloop.models.crud.budget_configuration import validate_budget_subject
from preloop.models.db.session import get_session_factory
from preloop.models.models.access_values import BUDGET_BASIS_ESTIMATE
from preloop.services.policy_notice_delivery import send_push_to_owners
from preloop.services.push_notifications.notification_payloads import budget_push_data
from preloop.utils import email

logger = logging.getLogger(__name__)


def _push_data(
    db: Session, policy: models.BudgetPolicy, row: models.BudgetNotice
) -> dict[str, Any]:
    """Facts about the budget, so that a push can name it and open it."""
    limit = row.threshold if policy.hard_limit_usd is None else policy.hard_limit_usd
    if budget_basis(policy.subject_type) == BUDGET_BASIS_ESTIMATE:
        # It only alerts. Its warning amount must not read as a limit.
        limit = None
    resets_at = row.period_start and get_period_end(
        row.period_start.astimezone(UTC), models.BudgetPeriod(policy.period)
    )
    return {
        "type": "budget",
        "current_spend_usd": row.spent,
        **({"limit_usd": limit} if limit is not None else {}),
        **budget_push_data(
            budget_name=budget_notice.policy_name(db, policy),
            resets_at=resets_at,
            policy_id=str(row.policy_id),
            account_id=str(row.account_id),
        ),
    }


def _estimate_message(
    db: Session, policy: models.BudgetPolicy, row: models.BudgetNotice
) -> tuple[str, str]:
    """Word a warning whose number is an estimate, never a bill."""
    test = row.kind.startswith("test:")
    title = "Estimated usage passed your warning"
    period = models.BudgetPeriod(policy.period).value.replace("_", " ")
    name = budget_notice.scope_name(db, policy)
    lines = [
        f"{name}, {period}: ${row.spent:,.2f} of estimated usage"
        + (
            f", warning at ${row.threshold or policy.soft_limit_usd:,.2f}."
            if policy.soft_limit_usd is not None
            else "."
        ),
        "Basis: estimate. This is what the usage would cost at API prices, "
        "including usage a subscription covers. It is not a bill.",
        "This budget only alerts. No request was blocked.",
    ]
    if test:
        lines.insert(0, "This is a test. The warning was not reached.")
        title = "Test: estimated usage warning"
    return title, "\n".join(lines)


def _deliver(db: Session, row: models.BudgetNotice) -> tuple[str, str]:
    """Recheck active recipients and preferences, never repeat a sent channel."""
    policy = crud_budget_policy.get(
        db, id=row.policy_id, account_id=str(row.account_id)
    )
    mail, mobile = row.email, row.mobile
    if (
        not policy
        or (row.kind == "warning" and not policy.notify_on_soft)
        or (row.kind == "refusal" and not policy.notify_on_hard)
        or row.recipient
        not in budget_notice.recipients(db, row.account_id, vars(policy))
    ):
        return (
            "sent" if mail == "sent" else "disabled",
            "sent" if mobile == "sent" else "disabled",
        )
    user = None
    address = row.recipient
    if row.user_id:
        user = validate_budget_subject(
            db, account_id=row.account_id, subject_type="user", subject_id=row.user_id
        )
        address = user.email
        prefs = notification_preferences.get_by_user(db, row.user_id)
        if prefs and not prefs.enable_email and mail != "sent":
            mail = "disabled"
        if (
            not (
                prefs
                and prefs.enable_mobile_push
                and prefs.notify_budgets
                and prefs.mobile_device_tokens
            )
            and mobile != "sent"
        ):
            mobile = "disabled"
    title = (
        "Test budget warning" if row.kind.startswith("test:") else "Budget " + row.kind
    )
    message = f"{title}. Current spend ${row.spent:,.4f} est."
    if row.projected is not None:
        message += f" Projected spend ${row.projected:,.4f}."
    if row.refused:
        message += " The request was refused."
    if row.advance_impossible:
        message += " This call crossed both thresholds at once."
    if budget_basis(policy.subject_type) == BUDGET_BASIS_ESTIMATE:
        title, message = _estimate_message(db, policy, row)
    from preloop.config import settings

    path = f"/console/spend/budgets?policy={row.policy_id}"
    link = (settings.preloop_url or "").rstrip("/") + path
    if mail in ("pending", "failed"):
        try:
            if email.email_is_configured():
                mail = (
                    "sent"
                    if email.send_email(
                        address,
                        title,
                        message + "\n" + link,
                        timeout=10,
                        headers={"Message-ID": f"<{row.id}@preloop.invalid>"},
                    )
                    else "failed"
                )
            else:
                mail = "disabled"
        except (email.EmailError, OSError):
            mail = "failed"
    if user and mobile in ("pending", "failed"):
        try:
            mobile = (
                "sent"
                if send_push_to_owners(
                    db,
                    [user],
                    title=title,
                    body=message,
                    data=_push_data(db, policy, row),
                    preference="notify_budgets",
                )
                else "failed"
            )
        except Exception:
            logger.warning("Budget mobile delivery failed")
            mobile = "failed"
    return mail, mobile


def drain(
    db: Session,
    *,
    policy: models.BudgetPolicy | None = None,
    crossing_id: uuid.UUID | None = None,
    limit: int = 20,
) -> None:
    """Claim bounded work with a lease across replicas."""
    for _ in range(limit):
        row = budget_notice.claim(
            db, now=datetime.now(UTC), policy=policy, crossing_id=crossing_id
        )
        if row is None:
            return
        mail, mobile = _deliver(db, row)
        if row.user_id:
            from preloop.services.notification_dispatch import record_subscription

            for channel, outcome in (("email", mail), ("mobile_push", mobile)):
                record_subscription(
                    db,
                    row.account_id,
                    row.user_id,
                    f"limit-test:{row.id}"
                    if row.kind.startswith("test:")
                    else f"limit:{row.policy_id}",
                    "budget",
                    channel,
                    str(row.id),
                    outcome,
                    row.attempts,
                )
        budget_notice.finish(db, row, mail, mobile)


def _tick() -> None:
    """Use a fresh worker session for every batch."""
    with get_session_factory()() as db:
        try:
            budget_notice.enqueue_estimate_crossings(db, now=datetime.now(UTC))
        except SQLAlchemyError:
            # Queued metered warnings still go out.
            db.rollback()
            logger.warning("Could not check budgets on estimated usage")
        drain(db)


async def deliver_notices() -> None:
    """Recover pending and failed channels without another gateway request."""
    while True:
        try:
            await asyncio.to_thread(_tick)
        except (SQLAlchemyError, ValueError, OSError):
            logger.warning("Budget delivery will retry")
        await asyncio.sleep(10)
