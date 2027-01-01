"""Review-only policy links on the existing approval transports."""

import logging
import re
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import (
    approval_readiness,
    crud_account,
    crud_approval_workflow,
    crud_chat,
    policy_proposal as queue,
    tool_sets,
)
from preloop.models.crud.member_display import member_name
from preloop.services.event_webhooks import outbox
from preloop.services.event_webhooks.approval_shim import (
    resolve_webhook_target,
    sync_shim_endpoint,
)
from preloop.services.request_delivery import Batch, deliver_personal, settle
from preloop.services.teams_webhook import approval_card

logger = logging.getLogger(__name__)
PROMPTS = ("proposed", "reminder")
REMINDER_WINDOW = timedelta(hours=12)


def can_review(db: Session, row: models.PolicyProposal, user: models.User) -> bool:
    """Apply the console's grant and ownership checks to an independent reviewer."""
    from preloop.api.endpoints import console_rules as editor

    if (
        not user.is_active
        or user.account_id != row.account_id
        or str(user.id) == row.proposer["user_id"]
        or not editor.may(db, user, "manage_policies")
    ):
        return False
    if row.patch.get("tool_sets") and not tool_sets.can_manage(db, user):
        return False
    if row.patch.get("approval_workflows") and not editor.may(
        db, user, "manage_approval_routes"
    ):
        return False
    if "member_rule" in row.patch:
        account = crud_account.get(db, id=row.account_id)
        return bool(
            account
            and editor.may_write_rules(db, user)
            and queue.is_owner(db, account, user)
        )
    return True


def chat_due(db: Session, work: models.ChatWork, user: models.User) -> bool:
    """Revalidate the actor, switch and proposal immediately before a DM."""
    identity = crud_chat.identity(db, work.connection_id, user_id=user.id)
    if not identity or not identity.approval_notifications:
        return False
    row = queue.fetch(db, user.account_id, UUID(work.payload["policy_proposal"]))
    if not row:
        return False
    phase = work.payload["phase"]
    from preloop.services.inbox_notifications import muted
    from preloop.services.notification_dispatch import alerts_enabled, settings_for

    if muted(db, user):
        return False
    if phase in PROMPTS:
        workflow = crud_approval_workflow.get_default(
            db, account_id=str(row.account_id)
        )
        if not alerts_enabled(settings_for(db, row.account_id, workflow), "proposal"):
            return False
        if (
            row.status != "pending"
            or row.expires_at <= datetime.now(UTC)
            or (row.delivery or {}).get("phase") != phase
        ):
            return False
    elif phase != row.status:
        return False
    elif row.proposer["user_id"] == str(user.id):
        return True
    return can_review(db, row, user)


def message(summary: dict[str, Any]) -> tuple[str, str]:
    """Describe impact without including agent-supplied policy text."""
    title = "Rule proposal for review"
    warning = "May loosen access" if summary["loosens"] else "No loosening detected"
    if summary.get("impact_unknown"):
        warning = "Impact unknown · check before applying"
    noun = "rule" if summary["added"] == 1 else "rules"
    return (
        f"{warning} · {title}",
        f"{summary['added']} {noun} added, {summary['changed']} changed, "
        f"{summary['removed']} removed",
    )


def _save(db: Session, row: models.PolicyProposal, batch: Batch) -> None:
    """Persist receipts and aggregate audit counts in the same transaction."""
    for channel in batch.sent.keys() | batch.failed.keys():
        queue.audit_delivery(
            db, row, batch.phase, channel, batch.sent[channel], batch.failed[channel]
        )
    state = dict(row.delivery or {})
    if batch.phase in PROMPTS:
        state["reached"] = sorted(set(state.get("reached", [])) | batch.reached)
    state["pending"] = {**state.get("pending", {}), **batch.pending}
    row.delivery = state


def _webhook(
    db: Session,
    row: models.PolicyProposal,
    batch: Batch,
    title: str,
    body: str,
    url: str,
    link: str,
) -> None:
    """Keep the default route's review-only webhook in the existing outbox."""
    workflow = crud_approval_workflow.get_default(db, account_id=str(row.account_id))
    if not workflow or not (target := resolve_webhook_target(workflow)):
        return
    endpoint = sync_shim_endpoint(db, workflow)
    if not endpoint:
        batch.record("webhook", "", False)
        return
    payload: dict[str, Any] = {"text": f"{title}\n{body}\n{link} {url}"}
    if target[0] == "teams":
        payload = approval_card(
            title,
            "Rule change",
            row.status,
            url,
            rows=[("Details", body)],
            action_title=link.split()[0],
        )
    elif target[0] == "slack":
        payload["blocks"] = [
            {
                "type": "section",
                "text": {
                    "type": "mrkdwn",
                    "text": f"*{title}*\n{body}\n<{url}|{link}>",
                },
            }
        ]
    suffix = "" if batch.phase == "proposed" else f":{batch.phase}"
    result = outbox.enqueue_raw_delivery(
        db,
        endpoint=endpoint,
        event_type=f"policy.{batch.phase}",
        payload=payload,
        natural_key=f"policy_proposal:{row.id}{suffix}",
        occurred_at=datetime.now(UTC),
        subject_id=None,
    )
    if not result.delivery_ids:
        batch.record("webhook", "", False)
    for key in result.delivery_ids:
        batch.track(key, "webhook")
    db.commit()


def content(
    row: models.PolicyProposal, phase: str, proposer: models.User | None
) -> tuple[str, str, str]:
    """Build the same safe summary on admission and after a delayed claim."""
    prompt = phase in PROMPTS
    name = member_name(proposer) if proposer else "A former member"
    # Avoid mentions, markup, links and fallback email addresses on shared routes.
    name = re.sub(r"[^\w '\-]", "", name.split("@")[0])[:40].strip() or "A member"
    from preloop.services.policy_proposals import review_fields

    review = review_fields(row)
    title, counts = message(review["summary"])
    if not prompt:
        title = f"Rule proposal {phase}"
    elif phase == "reminder":
        title = f"Reminder · {title}"
    deadline = row.expires_at.astimezone(UTC).strftime("%d %b %Y %H:%M UTC")
    submitted = row.created_at.replace(tzinfo=UTC).strftime("%d %b %Y %H:%M UTC")
    body = f"Proposed by {name} · {submitted}\n{counts}"
    if prompt:
        effect = review.get("effect") or {}
        branches = effect.get("branches") or []
        if (
            len(branches) == 1
            and branches[0]["action"] == "Allow"
            and sum(len(group["tools"]) for group in effect["groups"]) == 1
        ):
            branch = branches[0]
            # Keep raw expressions, routes and descriptions off shared channels.
            tool = branch["tool"]
            label = tool if re.fullmatch(r"[a-zA-Z0-9_-]{1,80}", tool) else "the tool"
            when = branch.get("when") or "when the condition matches"
            if not re.fullmatch(r"[a-zA-Z0-9_ -]{1,200}", when):
                when = "when the condition matches"
            change = f"For all callers, the account rule would allow {label} without approval {when}."
            if branch["otherwise"].startswith("Ask "):
                change += " Other calls use an approval route."
            body = f"{change}\n{body}"
        simulation = review.get("simulation") or {}
        if simulation.get("days"):
            skipped = simulation["sampled"] - simulation["compared"]
            compared = simulation["compared"]
            result = (
                f"{simulation['changed']} of {compared} decisions would change"
                if compared
                else "No past calls checked"
            )
            body += f"\n{result} · {skipped} skipped"
            labels = {"allow": "Allow", "deny": "Block", "require_approval": "Ask"}
            for call in simulation.get("changes", [])[:3]:
                before = labels.get(call.get("before"))
                after = labels.get(call.get("after"))
                if before and after:
                    body += f"\nRecent call · {before} → {after}"
        body += f"\nExpires {deadline}"
    link = "Review in the console" if prompt else "View in the console"
    return title, body, link


def _deliver(db: Session, row: models.PolicyProposal, batch: Batch, url: str) -> None:
    """Fan out a fixed summary, with feedback only in the author's private email."""
    prompt = batch.phase in PROMPTS
    account = crud_account.get(db, id=row.account_id)
    if not account or not account.is_active:
        return
    author = row.proposer["user_id"]
    members = approval_readiness.members(db, account_id=row.account_id)
    proposer = next((user for user in members if str(user.id) == author), None)
    title, body, link = content(row, batch.phase, proposer)
    reached = set((row.delivery or {}).get("reached", []))

    def wanted(user: str, channel: str) -> bool:
        """Send results only to the proposer and previously reached destinations."""
        if prompt:
            return queue.still_pending(db, row.account_id, row.id)
        return user == author or f"{user}:{channel}" in reached

    from preloop.services.notification_dispatch import settings_for, alerts_enabled

    workflow = crud_approval_workflow.get_default(db, account_id=str(row.account_id))
    rules = settings_for(db, row.account_id, workflow)
    if wanted("", "webhook") and (not prompt or alerts_enabled(rules, "proposal")):
        try:
            _webhook(db, row, batch, title, body, url, link)
        except Exception:
            db.rollback()
            batch.record("webhook", "", False)
            logger.warning("Proposal webhook unavailable")
    deliver_personal(
        db,
        batch,
        account_id=row.account_id,
        expires=row.expires_at.astimezone(UTC).replace(tzinfo=None) if prompt else None,
        rules=rules,
        request_id=row.id,
        members=members,
        eligible=lambda user: (
            (not prompt and str(user.id) == author) or can_review(db, row, user)
        ),
        wanted=wanted,
        title=title,
        body=body,
        link=link,
        url=url,
    )


def _settle(db: Session, row: models.PolicyProposal) -> None:
    """Reconcile chat and webhook receipts, including cancellations and failures."""
    pending = dict((row.delivery or {}).get("pending", {}))
    if not pending:
        return
    statuses = queue.receipt_statuses(db, row.account_id, pending)
    batches = settle(pending, statuses)
    row.delivery = {**(row.delivery or {}), "pending": pending}
    for batch in batches:
        _save(db, row, batch)


def _schedule(db: Session, row: models.PolicyProposal, now: datetime) -> None:
    """Schedule only outstanding receipts, the midpoint reminder or expiry."""
    state = dict(row.delivery or {})
    state.pop("sending_until", None)
    pending = state.get("pending", {})
    if state.get("reached"):
        state["reviewer_notified"] = True
    elif (
        state.get("phase") in PROMPTS
        and not pending
        and state.get("reviewer_notified") is not False
    ):
        state["reviewer_notified"] = False
        queue.audit_delivery(db, row, state["phase"], "", 0, 0)
    row.delivery = state
    times = [now + timedelta(seconds=30)] if pending else []
    if row.status in {"pending", "conflict"}:
        times.append(row.expires_at)
    if row.status == "pending" and state.get("phase") == "proposed":
        times.append(row.expires_at - REMINDER_WINDOW)
    if row.status not in {"pending", "conflict"} and row.status != state.get("phase"):
        times.append(now)
    row.notice_at = min(times, default=None)


def _process(db: Session, row: models.PolicyProposal, now: datetime, url: str) -> None:
    """Claim the phase under a row lock before any provider or queue call."""
    _settle(db, row)
    state = dict(row.delivery or {})
    # The decision transaction can wake the job during a slow fan-out. Finish
    # recording the first batch before choosing destinations for its result.
    if state.get("sending_until", 0) > now.timestamp():
        row.notice_at = datetime.fromtimestamp(state["sending_until"], UTC)
        db.commit()
        return
    if row.status in {"pending", "conflict"} and row.expires_at <= now:
        row.status = "expired"
        queue.audit(db, row, "expired")
    phase = row.status
    if phase == "pending":
        phase = "reminder" if now >= row.expires_at - REMINDER_WINDOW else "proposed"
    if phase == state.get("phase") or phase == "conflict":
        _schedule(db, row, now)
        db.commit()
        return
    row.notice_at = now + timedelta(minutes=5)
    row.delivery = {**state, "phase": phase, "sending_until": row.notice_at.timestamp()}
    account, pid = row.account_id, row.id
    db.commit()
    batch = Batch(phase)
    try:
        _deliver(db, row, batch, url)
    except Exception:
        db.rollback()
        logger.warning("Proposal delivery unavailable")
    current = queue.fetch(db, account, pid, lock=True)
    if current:
        _save(db, current, batch)
        _schedule(db, current, now)
    db.commit()


def notify(db: Session, row: models.PolicyProposal, url: str) -> None:
    """Attempt immediate delivery after the proposal transaction has committed."""
    try:
        current = queue.fetch(db, row.account_id, row.id, lock=True)
        if current:
            _process(db, current, datetime.now(UTC), url)
    except Exception:
        db.rollback()
        logger.warning("Proposal notification unavailable")


def sweep(db: Session, now: datetime) -> None:
    """Run a bounded pass of the existing approval expiry job."""
    from preloop.services.policy_proposals import display

    for _ in range(50):
        row = queue.due_notice(db, now)
        if not row:
            break
        _process(db, row, now, display(row)["console_url"])
