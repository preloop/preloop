"""Private, link-only alerts for new actionable Inbox entries."""

from __future__ import annotations

import asyncio
import html
import logging
from collections import Counter
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Callable
from urllib.parse import quote
from uuid import UUID

import httpx
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import (
    console_inbox,
    crud_chat,
    notification_delivery as ledger,
    notification_preferences,
)
from preloop.models.db.session import get_session_factory
from preloop.services import notification_dispatch as dispatch

TITLES = {
    "review": "New discoveries",
    "pricing": "A model price needs review",
    "report_review": "A report proposal needs review",
    "agent_review": "New agent type",
    "handoff": "A plan step needs a new assignee",
    "access": "An access request needs review",
    "connection": "A server connection needs review",
    "worker_question": "A worker needs an answer",
    "worker_pickup": "An answer did not reach a worker",
    "assignment": "An assignment is waiting for you",
    "step": "A plan step is waiting for you",
    "governor": "A flow needs attention",
    "sign_in": "Sign in to restore a connection",
    "pickup": "An answer is waiting for pickup",
}


@dataclass(frozen=True)
class Summary:
    """Fixed redacted copy, Inbox filter and optional plugin authorization."""

    plural: str
    inbox_kind: str
    can_act: Callable[[Session, models.User, str, str], bool] | None = None


SUMMARIES = {
    "review": Summary("{count} new discoveries", "discoveries"),
    "agent_review": Summary("{count} new agent types", "discoveries"),
    "pricing": Summary("{count} model prices need review", "limits"),
    "report_review": Summary("{count} report proposals need review", "failures"),
    "step": Summary("{count} plan steps are waiting for you", "steps"),
    "assignment": Summary("{count} assignments are waiting for you", "assignments"),
    "handoff": Summary("{count} plan steps need a new assignee", "assignments"),
    "governor": Summary("{count} flows need attention", "limits"),
    "worker_pickup": Summary("{count} answers did not reach workers", "questions"),
    "pickup": Summary("{count} answers are waiting for pickup", "questions"),
}


def register_category(
    kind: str,
    *,
    title: str,
    plural: str,
    inbox_kind: str,
    can_act: Callable[[Session, models.User, str, str], bool],
) -> None:
    """Register a plugin's grouped Inbox category, including on plugin reload."""
    previous = SUMMARIES.get(kind)
    if kind in dispatch.KINDS and not (previous and previous.can_act):
        raise ValueError("Cannot replace a core notification category")
    if inbox_kind not in dispatch.INBOX or "{count}" not in plural:
        raise ValueError("Expected an Inbox filter and a count template")
    plural.format(count=2)
    dispatch.KINDS[kind] = dispatch.Policy()
    TITLES[kind] = title
    SUMMARIES[kind] = Summary(plural, inbox_kind, can_act)


def eligible(
    db: Session,
    user: models.User,
    event: Any,
    rights: console_inbox.InboxAccess | None = None,
) -> bool:
    """Use only the authenticated Inbox projection, including worker visibility."""
    from preloop.api.endpoints.console_inbox import inbox_access

    if not user or not user.is_active or user.account_id != event.account_id:
        return False
    summary = SUMMARIES.get(event.kind)
    if summary and summary.can_act:
        return summary.can_act(db, user, event.item, event.phase)
    return bool(
        console_inbox.can_act(
            db, user, rights or inbox_access(db, user), event.item, event.phase
        )
    )


def destinations(
    db: Session, user: models.User, kind: str
) -> dict[str, tuple[bool, bool]]:
    """Evaluate every personal switch, keeping multiple chat installations distinct."""
    prefs = notification_preferences.get_by_user(db, user.id)
    result = {
        "email": (prefs is None or prefs.enable_email, bool(user.email)),
        "mobile_push": (
            bool(
                prefs
                and prefs.enable_mobile_push
                and getattr(prefs, dispatch.KINDS[kind].switch)
            ),
            bool(prefs and prefs.get_device_tokens()),
        ),
    }
    linked = set()
    for identity, connection in crud_chat.approval_identities(
        db, user.account_id, {user.id}
    ):
        linked.add(connection.provider)
        result[f"{connection.provider}:{connection.id}"] = (
            identity.approval_notifications,
            True,
        )
    for provider in dispatch.CHAT:
        if provider not in linked:
            result[provider] = (True, False)
    return result


def route() -> bool:
    """Resolve one page of a new audience outside the producer transaction."""
    with get_session_factory()() as db:
        if ledger.close_summary(db, datetime.utcnow()):
            return True
        event = ledger.next_event(db)
        if not event:
            return False
        identifier = event.id
        try:
            schedule_page(db, event)
        except Exception:
            db.rollback()
            ledger.defer(db, identifier)
            raise
        return True


def policy(
    db: Session, event: models.NotificationEvent | models.NotificationDelivery
) -> dispatch.NotificationPolicy:
    """Combine the current account and flow choices on admission and dispatch."""
    return dispatch.settings_for(
        db,
        event.account_id,
        execution_id=event.phase
        if event.kind in {"governor", "report_review"}
        else None,
    )


def muted(db: Session, user: models.User) -> bool:
    """A personal workspace-wide mute also applies to newly covered requests."""
    from preloop.models.crud.approval_bypass import crud_approval_bypass

    return (
        crud_approval_bypass.get_active_for_user(
            db, account_id=user.account_id, user_id=user.id
        )
        is not None
    )


def plans(
    db: Session,
    user: models.User,
    item: dispatch.Item,
    rules: dispatch.NotificationPolicy,
    now: datetime,
) -> dict[str, dispatch.Plan]:
    """Plan a personal fan-out with the same live links and quiet switch."""
    result = {}
    channels = destinations(db, user, item.kind)
    silent = muted(db, user)
    prefs = notification_preferences.get_by_user(db, user.id)
    quiet = bool(
        prefs
        and prefs.stagger_email
        and any(
            enabled and connected
            for name, (enabled, connected) in channels.items()
            if name != "email"
        )
    )
    for channel, (enabled, connected) in channels.items():
        action = dispatch.plan(
            item,
            channel.partition(":")[0],
            enabled=enabled,
            connected=connected,
            now=now,
            stagger=quiet,
            rules=rules,
        )
        result[channel] = dispatch.Plan(None, "muted") if silent else action
    return result


def schedule_page(db: Session, event: models.NotificationEvent) -> None:
    """Resolve permissions and switches while holding one event lock."""
    page = ledger.members(db, event)
    rules = policy(db, event)
    now = datetime.utcnow()
    for user in page:
        if not eligible(db, user, event):
            continue
        item = dispatch.Item(event.kind, "inbox", None)
        summary_id = None
        for channel, action in plans(db, user, item, rules, now).items():
            if action.due and event.kind in SUMMARIES and summary_id is None:
                summary_id = ledger.collect(
                    db, event.account_id, user.id, event.kind, now
                )
            ledger.schedule(
                db,
                event.account_id,
                user.id,
                event.item,
                event.kind,
                channel,
                action.due,
                reason=action.reason,
                phase=event.phase,
                summary_id=summary_id if action.due else None,
            )
    ledger.routed(db, event, page)


def live_items(
    db: Session, user: models.User, attempt: models.NotificationDelivery
) -> set[str]:
    """Reauthorize every item, including flow overrides, on each channel attempt."""
    from preloop.api.endpoints.console_inbox import inbox_access

    # Rights and account policy are common to one send. Flow overrides and
    # each item's current revision still need individual checks.
    rights = inbox_access(db, user)
    common = (
        None if attempt.kind in {"governor", "report_review"} else policy(db, attempt)
    )
    excluded: list[UUID] = []
    disabled: list[UUID] = []
    live = set()
    for row in ledger.summary_items(db, attempt):
        if not eligible(db, user, row, rights):
            excluded.append(row.id)
        elif not dispatch.alerts_enabled(common or policy(db, row), row.kind):
            disabled.append(row.id)
        else:
            live.add(row.item)
    ledger.skip_members(db, attempt, excluded, "no_longer_needed")
    ledger.skip_members(db, attempt, disabled, "off")
    db.commit()
    return live


def send(attempt: models.NotificationDelivery, base_url: str) -> dict[str, Any]:
    """Reload rights at send time. Never include requester-supplied text."""
    from preloop.api.endpoints.chat import provider_config
    from preloop.services.chat_providers import send_private_reply
    from preloop.services.policy_notice_delivery import send_push_to_owners
    from preloop.utils.email import send_email

    title = TITLES[attempt.kind]
    items = {attempt.item}
    action = "Open Preloop to review."
    linked = attempt.kind == "review"
    path = "/console/inbox?item=" + quote(attempt.item, safe="")
    with get_session_factory()() as db:
        user = ledger.destination_member(db, attempt.account_id, attempt.user_id)
        grouped = attempt.item.startswith(ledger.SUMMARY_PREFIX)
        if not user or (not grouped and not eligible(db, user, attempt)):
            return {"skipped": 1, "reason": "no_longer_needed"}
        if grouped:
            summary = SUMMARIES[attempt.kind]
            items = live_items(db, user, attempt)
            count = len(items)
            if not count:
                return {"skipped": 1, "reason": "no_longer_needed"}
            if count > 1:
                title = summary.plural.format(count=count)
            path = "/console/inbox?kind=" + summary.inbox_kind
            if attempt.kind == "pickup":
                path += "&state=decided"
            user = ledger.destination_member(db, attempt.account_id, attempt.user_id)
            if not user:
                return {"skipped": 1, "reason": "no_longer_needed"}
        elif not dispatch.alerts_enabled(policy(db, attempt), attempt.kind):
            return {"skipped": 1, "reason": "off"}
        if muted(db, user):
            return {"skipped": 1, "reason": "muted"}
        channels = destinations(db, user, attempt.kind)
        enabled, connected = channels.get(attempt.channel, (True, False))
        if not enabled or not connected:
            return {"skipped": 1, "reason": "off" if not enabled else "disconnected"}
        if attempt.item.startswith("sign_in:"):
            from preloop.models.crud import crud_flow_execution
            from preloop.services.model_credential_alerts import codex_sign_in_title

            title = codex_sign_in_title(
                crud_flow_execution.flows_waiting_for_sign_in(
                    db, account_id=user.account_id, agent_type="codex"
                )
            )
            path = "/console/settings/subscriptions"
        url = base_url.rstrip("/") + path
        if linked:
            from preloop.models.crud import discovery_facts, discovery_review

            kinds, names, held = discovery_review.notice_facts(
                db, user.account_id, items
            )
            counts = Counter(discovery_facts.NOUNS.get(kind, "item") for kind in kinds)
            found = ", ".join(
                f"{n} {noun}" + ("s" if n != 1 else "")
                for noun, n in sorted(counts.items())
            )
            # Device names are reported by a client. Never interpret markup,
            # mentions, control characters or links in any delivery channel.
            computers = ", ".join(
                "".join(c for c in name if c.isalnum() or c in " -_'")[:64].strip()
                or "an unnamed computer"
                for name in names
            )
            if found:
                title = "We found " + found + (" on " + computers if computers else "")
            action = (
                f"Your rule blocks calls to {held} of these items until approved. Review them in Preloop."
                if held
                else "Nothing is blocked by this review. You can look in Preloop."
            )
        text = title + ". " + (action if linked else url)
        if attempt.channel == "mobile_push":
            count = send_push_to_owners(
                db,
                [user],
                title=title,
                body=action,
                data={
                    "type": "codex_sign_in"
                    if attempt.item.startswith("sign_in:")
                    else "inbox",
                    "url": path,
                    "account_id": str(user.account_id),
                },
                preference=dispatch.KINDS[attempt.kind].switch,
            )
            return {"sent": count, "success": count > 0}
        if attempt.channel == "email":
            address = user.email
        else:
            identity, connection = next(
                (i, c)
                for i, c in crud_chat.approval_identities(
                    db, user.account_id, {user.id}
                )
                if f"{c.provider}:{c.id}" == attempt.channel
            )
            config = provider_config(connection)
            external = identity.external_user_id
            stored = identity.provider_state or {}
            connection_id = connection.id
            identity_id = identity.id
    if attempt.channel == "email":
        if linked:
            sent = send_email(
                address,
                title,
                text + "\nReview in Preloop: " + url,
                body_html=f'<p>{html.escape(text)}</p><a href="{html.escape(url)}">Review in Preloop</a>',
                timeout=10,
            )
        else:
            sent = send_email(address, title, text, timeout=10)
        return {"sent": int(sent), "not_configured": not sent}

    link = None
    if linked:
        if attempt.channel.startswith(("slack:", "teams:")):
            link = ("Review in Preloop", url)
        else:
            text += f" [Review in Preloop]({url})"
    receipt: dict[str, str] = {}

    async def post() -> str:
        async with httpx.AsyncClient(trust_env=False, timeout=10) as client:
            return await send_private_reply(
                config,
                external,
                text,
                delivery_id=str(attempt.id),
                client=client,
                receipt=receipt,
                **({"link": link} if link else {}),
                service_url=stored.get("service_url", ""),
                conversation_id=stored.get("conversation_id", ""),
            )

    try:
        return {"sent": int(bool(asyncio.run(post())))}
    except httpx.HTTPError:
        # The provider may have accepted the post before the response was lost.
        return {"sent": 0, "unconfirmed": True}
    finally:
        if attempt.channel.startswith("teams:") and receipt and receipt != stored:
            try:
                with get_session_factory()() as db:
                    linked = crud_chat.identity(
                        db, connection_id, external_user_id=external
                    )
                    if (
                        linked
                        and linked.id == identity_id
                        and linked.user_id == attempt.user_id
                        and (linked.provider_state or {}) == stored
                    ):
                        crud_chat.remember_delivery_state(
                            db, connection_id, external, receipt
                        )
            except SQLAlchemyError:
                logging.getLogger(__name__).warning("Could not save Teams conversation")
