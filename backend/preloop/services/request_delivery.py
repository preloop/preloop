"""Private review notices using approval identities, switches and transports."""

import logging
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from html import escape
from uuid import UUID

from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import approval_readiness, crud_chat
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
    kind: str,
    request_id: UUID,
    members: list[models.User],
    eligible: Callable[[models.User], bool],
    wanted: Callable[[str, str], bool],
    title: str,
    body: str,
    link: str,
    url: str,
    feedback: dict[str, str],
) -> None:
    """Deliver once per eligible member and channel, isolating provider failures.

    The caller supplies the item's permission check and any restrictions on
    follow-ups. The chat worker must revalidate that item before disclosure.
    Private reviewer feedback goes only to the named member by email.
    """
    text = f"{title}\n{body}\n{link} {url}"
    users = {u.id: u for u in members if eligible(u)}
    if not users:
        return
    seen: set[tuple[UUID, str]] = set()
    for identity, connection in crud_chat.approval_identities(
        db, account_id, set(users)
    ):
        uid, channel = identity.user_id, connection.provider
        if (
            not identity.approval_notifications
            or (uid, channel) in seen
            or not wanted(str(uid), channel)
        ):
            continue
        seen.add((uid, channel))
        try:
            work = crud_chat.receive(
                db,
                connection=connection,
                external_user_id=identity.external_user_id,
                user_id=uid,
                event_id=f"{kind}:{request_id}:{batch.phase}:{uid}",
                payload={
                    kind: str(request_id),
                    "phase": batch.phase,
                    "actor_id": str(uid),
                    "private": True,
                    "text": text,
                },
            )
            batch.track(work.id, channel, str(uid))
        except Exception:
            db.rollback()
            batch.record(channel, str(uid), False)
            logger.warning("Review chat queue unavailable")
    prefs = approval_readiness.preferences(
        db, account_id=account_id, user_ids=set(users)
    )
    for uid, user in users.items():
        key = str(uid)
        pref = prefs.get(uid)
        if user.email and (not pref or pref.enable_email) and wanted(key, "email"):
            reason = feedback.get(key)
            details = body + (f"\n{reason}" if reason else "")
            html = escape(details).replace("\n", "<br>")
            end_read_transaction(db)
            try:
                sent = send_email(
                    user.email,
                    title,
                    f"{title}\n{details}\n{link} {url}",
                    f"<strong>{title}</strong><p>{html}</p>"
                    f'<a href="{escape(url)}">{link}</a>',
                )
            except Exception:
                logger.warning("Review email failed")
                sent = False
            batch.record("email", key, bool(sent))
        if (
            pref
            and pref.enable_mobile_push
            and pref.notify_when_needed
            and pref.get_device_tokens()
            and wanted(key, "push")
        ):
            try:
                count = send_push_to_owners(
                    db,
                    [user],
                    title=title,
                    body=body,
                    data={"type": kind, "account_id": str(account_id), "url": url},
                    thread_id=f"{kind}-{request_id}",
                )
            except Exception:
                db.rollback()
                logger.warning("Review push failed")
                count = 0
            batch.record("push", key, count > 0)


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
