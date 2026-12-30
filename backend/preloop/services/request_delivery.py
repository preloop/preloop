"""Private review notices using approval identities, switches and transports."""

import logging
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from html import escape
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import (
    crud_chat,
    crud_user,
    crud_approval_workflow,
    policy_proposal as proposals,
    notification_delivery as ledger,
)
from preloop.services import notification_dispatch as dispatch
from preloop.schemas.notification_policy import NotificationPolicy
from preloop.models.db.session import end_read_transaction
from preloop.services.policy_notice_delivery import send_push_to_owners
from preloop.utils.email import send_email

logger = logging.getLogger(__name__)


@dataclass
class Batch:
    """Collect per-channel results and durable work IDs for one delivery phase."""

    phase: str
    sent: Counter[str] = field(default_factory=Counter)
    failed: Counter[str] = field(default_factory=Counter)
    reached: set[str] = field(default_factory=set)
    pending: dict[str, dict[str, str]] = field(default_factory=dict)

    def record(self, channel: str, user: str, success: bool) -> None:
        """Count a recipient only after provider acceptance."""
        if success:
            self.sent[channel] += 1
            self.reached.add(f"{user}:{channel}")
        else:
            self.failed[channel] += 1

    def track(self, key: UUID, channel: str, user: str = "") -> None:
        """Keep private outbox references separate from the public review."""
        self.pending[str(key)] = dict(phase=self.phase, channel=channel, user=user)


def deliver_personal(
    db: Session,
    batch: Batch,
    *,
    account_id: UUID,
    request_id: UUID,
    members: list[models.User],
    eligible: Callable[[models.User], bool],
    wanted: Callable[[str, str], bool],
    title: str,
    body: str,
    link: str,
    url: str,
    rules: NotificationPolicy,
    expires: datetime | None,
) -> None:
    """Use the common schedule and keep review-only chat work and phase receipts."""
    from preloop.services.inbox_notifications import plans

    key = f"policy_proposal:{request_id}"
    item = dispatch.Item(
        "proposal" if expires else "proposal_result", "review", expires
    )
    users = [user for user in members if eligible(user)]
    if not users:
        ledger.no_audience(db, account_id, key, item.kind, batch.phase)
        return
    now = datetime.utcnow()
    for user in users:
        uid = user.id
        channels = plans(db, user, item, rules, now)
        # Keep the existing single private review per provider.
        seen = set()
        jobs = []
        for channel, action in channels.items():
            provider = channel.partition(":")[0]
            label = "push" if channel == "mobile_push" else provider
            if not wanted(str(uid), label):
                continue
            if action.reason:
                ledger.schedule(
                    db,
                    account_id,
                    uid,
                    key,
                    item.kind,
                    channel,
                    None,
                    phase=batch.phase,
                    reason=action.reason,
                )
                continue
            if provider in dispatch.CHAT:
                if provider in seen:
                    ledger.schedule(
                        db,
                        account_id,
                        uid,
                        key,
                        item.kind,
                        channel,
                        None,
                        phase=batch.phase,
                        reason="duplicate",
                    )
                    continue
                seen.add(provider)
                match = next(
                    (
                        (i, c)
                        for i, c in crud_chat.approval_identities(db, account_id, {uid})
                        if f"{c.provider}:{c.id}" == channel
                    ),
                    None,
                )
                if not match or not match[0].approval_notifications:
                    ledger.schedule(
                        db,
                        account_id,
                        uid,
                        key,
                        item.kind,
                        channel,
                        None,
                        phase=batch.phase,
                        reason="off" if match else "disconnected",
                    )
                    ledger.advance(
                        db, account_id, key, uid, datetime.utcnow(), batch.phase
                    )
                    continue
                identity, connection = match
                work = dispatch.queue_chat(
                    db,
                    connection=connection,
                    external_user_id=identity.external_user_id,
                    user_id=uid,
                    item=item,
                    key=key,
                    phase=batch.phase,
                    event_id=f"{key}:{batch.phase}:{uid}",
                    due=action.due,
                    payload={
                        "policy_proposal": str(request_id),
                        "phase": batch.phase,
                        "actor_id": str(uid),
                        "private": True,
                        "text": f"{title}\n{body}\n{link} {url}",
                    },
                )
                if work:
                    batch.track(work.id, provider, str(uid))
                else:
                    batch.record(provider, str(uid), False)
                continue
            identifier = ledger.schedule(
                db,
                account_id,
                uid,
                key,
                item.kind,
                channel,
                action.due,
                expires=expires,
                phase=batch.phase,
            )
            if identifier:
                jobs.append((identifier, channel, label))
        end_read_transaction(db)
        ledger.release_after_refusal(
            db, account_id, key, uid, batch.phase, datetime.utcnow()
        )
        end_read_transaction(db)
        for identifier, channel, label in jobs:
            attempt = ledger.claim(
                db,
                datetime.utcnow(),
                account_id=account_id,
                item=key,
                phase=batch.phase,
                channel=channel,
                user_id=uid,
            )
            if attempt is None:
                batch.track(identifier, label, str(uid))
                continue
            try:
                result = send(db, attempt, url=url)
            except Exception:
                db.rollback()
                logger.warning("Proposal transport refused a delivery")
                result = {"sent": 0}
            state, reason = dispatch.outcome(result)
            ledger.finish(db, attempt, state, reason, datetime.utcnow())
            if state == "failed":
                batch.track(identifier, label, str(uid))
            else:
                batch.record(label, str(uid), state == "sent")


def resume(attempt: models.NotificationDelivery) -> dict[str, Any]:
    """Resume a deferred prompt or retry on any replica."""
    from preloop.models.db.session import get_session_factory

    with get_session_factory()() as db:
        return send(db, attempt)


def send(
    db: Session, attempt: models.NotificationDelivery, *, url: str | None = None
) -> dict[str, Any]:
    """Recheck reviewer independence, subscriptions, switches and phase before sending."""
    from preloop.services.policy_proposal_delivery import can_review, content, PROMPTS
    from preloop.services.policy_proposals import display
    from preloop.services.inbox_notifications import muted, destinations

    account, uid = attempt.account_id, attempt.user_id
    row = proposals.fetch(db, account, UUID(attempt.item.split(":")[1]))
    user = ledger.destination_member(db, account, uid)
    phase = attempt.phase
    closed = {"skipped": 1, "reason": "no_longer_needed"}
    if not row or not user or not user.is_active or user.account_id != account:
        return closed
    author = row.proposer["user_id"] == str(uid)
    prompt = phase in PROMPTS
    if prompt:
        if (row.delivery or {}).get("phase") != phase or not proposals.still_pending(
            db, account, row.id
        ):
            return closed
    elif phase != row.status:
        return closed
    if (prompt or not author) and not can_review(db, row, user):
        return closed
    if muted(db, user):
        return {"skipped": 1, "reason": "muted"}
    workflow = crud_approval_workflow.get_default(db, account_id=str(account))
    rules = dispatch.settings_for(db, account, workflow)
    enabled, connected = destinations(db, user, attempt.kind)[attempt.channel]
    if not enabled or not dispatch.alerts_enabled(rules, attempt.kind):
        return {"skipped": 1, "reason": "off"}
    if not connected:
        return {"skipped": 1, "reason": "disconnected"}
    proposer = crud_user.get(db, id=UUID(row.proposer["user_id"]))
    title, body, link = content(
        row,
        phase,
        proposer
        if proposer and proposer.account_id == account and proposer.is_active
        else None,
    )
    url = url or display(row)["console_url"]
    if attempt.channel == "mobile_push":
        return {
            "sent": send_push_to_owners(
                db,
                [user],
                title=title,
                body=body,
                data={
                    "type": "policy_proposal",
                    "account_id": str(account),
                    "url": url,
                },
                thread_id=f"policy_proposal-{row.id}",
            )
        }
    reason = row.review.get("reason") if author and phase == "declined" else None
    details = body + (f"\n{reason}" if reason else "")
    html = escape(details).replace("\n", "<br>")
    address = user.email
    end_read_transaction(db)
    sent = send_email(
        address,
        title,
        f"{title}\n{details}\n{link} {url}",
        f'<strong>{title}</strong><p>{html}</p><a href="{escape(url)}">{link}</a>',
    )
    return {"sent": int(bool(sent)), "not_configured": not sent}


def settle(pending: dict[str, dict[str, str]], statuses: dict[str, str]) -> list[Batch]:
    """Remove settled outbox IDs and group their actual results by phase."""
    batches: dict[str, Batch] = {}
    for key, item in list(pending.items()):
        status = statuses.get(key, "failed")
        if status in {"delivered", "dead", "failed", "cancelled", "uncertain"}:
            batch = batches.setdefault(item["phase"], Batch(item["phase"]))
            batch.record(item["channel"], item["user"], status == "delivered")
            del pending[key]
    return list(batches.values())
