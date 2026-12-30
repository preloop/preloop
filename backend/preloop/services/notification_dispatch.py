"""Plan personal delivery by audience and preference, independent of origin."""

from __future__ import annotations

import asyncio
import logging
import os
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any, Callable, Mapping, cast
from uuid import UUID

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import (
    crud_chat,
    crud_approval_request,
    notification_delivery as ledger,
    notification_preferences,
)
from preloop.models.db.session import end_read_transaction, get_async_db_session
from preloop.utils.permissions import user_holds_permission
from preloop.models.models.notification_preferences import NotificationSwitch
from preloop.models.notification_policy import NotificationPolicy

if TYPE_CHECKING:
    from preloop.services.approval_service import ApprovalService

logger = logging.getLogger(__name__)
CHAT = ("slack", "mattermost", "teams", "discord")
CHANNELS = (*CHAT, "mobile_push", "email", "desktop", "webhook", "slack_webhook")
EMAIL_DELAY = 60
NEW_REQUESTS_DEFAULT = True


@dataclass(frozen=True)
class Policy:
    """A category's push switch and whether a reply can cancel later sends."""

    actionable: bool = True
    switch: NotificationSwitch = "notify_when_needed"


INBOX = {
    "approvals": "approval",
    "questions": "question",
    "access": "access",
    "steps": "step",
    "discoveries": "review",
    "failures": "failure",
    "limits": "budget",
    "assignments": "assignment",
}
NOTICES = {
    "policy": "policy",
    "spend": "spend",
    "delivery_report": "report",
    "model": "model_failure",
    "sign_in": "sign_in",
    "session_summaries": "summary",
    "pricing": "pricing",
}
KINDS = {
    name: Policy()
    for name in (
        "approval",
        "question",
        "ask_user",
        "multi_question",
        "request_approval",
        "mcp",
        "native",
        "desktop_control",
        "owner_consent",
        "remote_consent",
        "flow",
        "parked",
        "tool_review",
        "proposal",
        "review",
        "access",
        "connection",
        "sign_in",
        "sensitive",
        "model_hold",
        "payment",
        "pickup",
        "step",
        "governor",
        "pricing",
        "report_review",
        "maintenance",
        "note",
        "external",
        "agent_review",
        "handoff",
    )
}
KINDS.update(
    proposal_result=Policy(False),
    worker_question=Policy(True, "notify_worker_questions"),
    worker_pickup=Policy(True, "notify_worker_questions"),
    worker_failure=Policy(False, "notify_worker_failures"),
    failure=Policy(False, "notify_flow_failures"),
    summary=Policy(False),
    talk=Policy(False, "notify_talk_turn_finished"),
    finished=Policy(False),
    budget=Policy(False, "notify_budgets"),
    report=Policy(False, "notify_reports"),
    assignment=Policy(False),
    policy=Policy(False),
    credential=Policy(False),
    model_failure=Policy(False),
    agent_failure=Policy(False),
    contribution=Policy(False),
    spend=Policy(False),
)


@dataclass(frozen=True)
class Item:
    """Source describes the caller and never controls delivery."""

    kind: str
    source: str
    expires: datetime | None


@dataclass(frozen=True)
class Plan:
    """A due time or a reason the destination is unavailable."""

    due: datetime | None
    reason: str | None = None


def alerts_enabled(rules: NotificationPolicy, kind: str) -> bool:
    """A more specific category can override the general tool switch."""
    parent = {
        "mcp": "approval",
        "native": "approval",
        "multi_question": "ask_user",
        "worker_pickup": "worker_question",
    }.get(kind, kind)
    return rules.alerts.get(kind, rules.alerts.get(parent, NEW_REQUESTS_DEFAULT))


def plan(
    item: Item,
    channel: str,
    *,
    enabled: bool,
    connected: bool,
    stagger: bool,
    now: datetime,
    rules: NotificationPolicy | None = None,
) -> Plan:
    """Leave at least half the remaining window for a deferred alert."""
    policy = KINDS[item.kind]
    rules = rules or NotificationPolicy()
    if not enabled or not alerts_enabled(rules, item.kind):
        return Plan(None, "off")
    if not connected:
        return Plan(None, "disconnected")
    if item.expires and item.expires <= now:
        return Plan(None, "closed")
    delay = 0
    if policy.actionable:
        delays = cast(Mapping[str, int], rules.delays)
        delay = delays.get(
            channel, EMAIL_DELAY if channel == "email" and stagger else 0
        )
        if item.expires:
            # Scale all offsets together so short windows preserve their order.
            remaining = (item.expires - now).total_seconds()
            largest = max([EMAIL_DELAY, *rules.delays.values()])
            delay = int(delay * min(1.0, remaining / (2 * largest)))
    return Plan(now + timedelta(seconds=delay))


def still_needed(request: Any, user_id: UUID, eligible: bool) -> bool:
    """A vote stops this person's alerts even while quorum is outstanding."""
    return (
        eligible
        and request.status == "pending"
        and not any(
            str(vote.get("user_id")) == str(user_id) for vote in request.responses or ()
        )
    )


def approval_kind(request: models.ApprovalRequest) -> str:
    """Classify without trusting a client-supplied tool name for authority."""
    from preloop.utils.approval_origin import is_own_tool

    context = request.rule_context if isinstance(request.rule_context, dict) else {}
    args = request.tool_args if isinstance(request.tool_args, dict) else {}
    category = {
        "model_io_rule": "model_hold",
        "sensitive_data_rule": "sensitive",
        "registry": "tool_review",
    }.get(context.get("source", ""))
    if context.get("connection_note_review") is True:
        return "note"
    if category:
        return category
    if is_own_tool(args, context):
        if (
            request.tool_name == "ask_user"
            and isinstance(args.get("items"), list)
            and len(args["items"]) > 1
        ):
            return "multi_question"
        if request.tool_name in (
            "ask_user",
            "request_approval",
            "owner_consent",
            "desktop_control",
        ):
            return request.tool_name
        if request.tool_name == "security_maintenance":
            return "maintenance"
        if request.tool_name == "send_note":
            return "note"
    if context.get("tool_source") in {"agent", "mcp"}:
        return "mcp" if context["tool_source"] == "mcp" else "native"
    return "approval"


def settings_for(
    db: Session, account_id: UUID, workflow: Any = None, execution_id: Any = None
) -> NotificationPolicy:
    """Resolve the nearest explicit choice without overriding personal switches."""
    from preloop.models.crud import crud_account, crud_flow, crud_flow_execution
    from preloop.services.subject_governance import get_account_governance_defaults

    account = crud_account.get(db, id=account_id)
    defaults = get_account_governance_defaults(account.meta_data if account else None)
    flow_settings = None
    if execution_id:
        run = crud_flow_execution.get(db, id=execution_id, account_id=str(account_id))
        if run:
            flow = crud_flow.get(
                db, id=cast(UUID, run.flow_id), account_id=str(account_id)
            )
            if flow:
                notifications = cast(dict[str, Any] | None, flow.notifications)
                flow_settings = (notifications or {}).get("notification_policy")
    return NotificationPolicy.resolve(
        defaults.get("notification_policy"),
        getattr(workflow, "notification_policy", None),
        flow_settings,
    )


async def start(
    service: ApprovalService,
    request: models.ApprovalRequest,
    workflow: models.ApprovalWorkflow,
    recipients: list[UUID],
    queued: set[UUID],
    phase: str,
    correlation_id: str | None,
    audits: list[dict[str, Any]],
    rules: NotificationPolicy,
) -> dict[str, Any]:
    """Admit both stages before sending. Each person has their own clock."""
    partition = await service._partition_approvers_for_stagger(recipients, queued)
    now = datetime.utcnow()
    expires = request.expires_at if isinstance(request.expires_at, datetime) else None
    item = Item(approval_kind(request), "approval", expires)
    key = f"approval:{request.id}"
    results: dict[str, Any] = {}
    tickets: dict[tuple[UUID, str], Plan] = {}
    for uid in dict.fromkeys(recipients):
        for channel, enabled in (
            ("mobile_push", uid in partition["push_capable"]),
            ("email", uid in partition["all_email"]),
        ):
            tickets[uid, channel] = plan(
                item,
                channel,
                enabled=enabled,
                connected=uid not in partition.get("disconnected", [])
                or channel != "mobile_push",
                stagger=uid in partition["both_stagger"],
                now=now,
                rules=rules,
            )

    def store(db: Session) -> None:
        if not recipients:
            ledger.no_audience(db, request.account_id, key, item.kind, phase)
        if phase == "initial" or phase.startswith("edit:"):
            for uid in dict.fromkeys(recipients):
                ledger.schedule(
                    db,
                    request.account_id,
                    uid,
                    key,
                    item.kind,
                    "desktop",
                    None,
                    phase=phase,
                    reason="disconnected"
                    if alerts_enabled(rules, item.kind)
                    else "off",
                )
        for (uid, channel), action in tickets.items():
            ledger.schedule(
                db,
                request.account_id,
                uid,
                key,
                item.kind,
                channel,
                action.due,
                reason=action.reason,
                expires=expires,
                phase=phase,
            )

    await service.db.run_sync(store)
    await service._end_read_transaction()
    if queued:

        def reconcile(db: Session) -> None:
            for uid in queued:
                ledger.release_after_refusal(
                    db, request.account_id, key, uid, phase, datetime.utcnow()
                )

        await service.db.run_sync(reconcile)
        await service._end_read_transaction()
    for (uid, channel), action in tickets.items():
        if action.reason:
            continue
        attempt = await service.db.run_sync(
            ledger.claim,
            datetime.utcnow(),
            account_id=request.account_id,
            item=key,
            user_id=uid,
            channel=channel,
            phase=phase,
        )
        if attempt is None:
            if action.due and action.due > now:
                delayed = results.setdefault(
                    f"{channel}_delayed",
                    {
                        "scheduled": 0,
                        "delay_seconds": int((action.due - now).total_seconds()),
                    },
                )
                delayed["scheduled"] += 1
                audits.append(
                    dict(
                        channel=channel,
                        channel_result={"scheduled": 1},
                        recipient_user_ids=[uid],
                        correlation_id=correlation_id,
                    )
                )
            continue
        result = await perform(service, attempt, request, workflow)
        audits.append(
            dict(
                channel=channel,
                channel_result=result,
                recipient_user_ids=[uid],
                correlation_id=correlation_id,
            )
        )
        previous = results.get(channel)
        if previous is None:
            results[channel] = result
        else:
            results[channel] = {
                "sent": previous.get("sent", 0) + result.get("sent", 0),
                "success": previous.get("success", False)
                or result.get("success", False),
            }
    return results


def allowed_note_reviewer(
    db: Session, request: models.ApprovalRequest, user: models.User
) -> bool:
    """Match the tool manager check for signed-in account note votes."""
    from preloop.services.connection_note import permitted_account

    context = request.rule_context or {}
    return (
        context.get("connection_note_review") is not True
        or permitted_account(db, user, "manage_tools") is not None
    )


def current(
    db: Session, request: models.ApprovalRequest, uid: UUID, channel: str
) -> str | None:
    """Revalidate live membership, consent, route, votes and channel switches."""
    from preloop.models.crud import owner_consent
    from preloop.models.crud.approval_bypass import crud_approval_bypass

    user = ledger.destination_member(db, request.account_id, uid)
    if not user or not allowed_note_reviewer(db, request, user):
        return "no_longer_needed"
    if crud_approval_bypass.get_active_for_user(
        db,
        account_id=request.account_id,
        user_id=uid,
        managed_agent_id=request.managed_agent_id,
    ):
        return "muted"
    if owner_consent.has_binding(db, approval_id=request.id):
        allowed = owner_consent.belongs_to_owner(
            db, approval_id=request.id, account_id=request.account_id, owner_user_id=uid
        ) and (
            user_holds_permission(db, user, "decide_owner_consent")
            or user_holds_permission(db, user, "decide_approvals")
        )
    else:
        allowed = (
            user_holds_permission(db, user, "decide_approvals")
            and user_holds_permission(db, user, "view_approvals")
            and (
                crud_chat.eligible_approver(db, user, request.id)
                if request.tool_name == "desktop_control"
                else crud_approval_request.workflow_routes_to(db, request, user)
            )
        )
    if not allowed or not ledger.live_decision(db, request, uid):
        return "no_longer_needed"
    if channel == "desktop":
        return None
    prefs = notification_preferences.get_by_user(db, uid)
    if channel == "email":
        if prefs and not prefs.enable_email:
            return "off"
        return None if user.email else "disconnected"
    if not prefs or not prefs.enable_mobile_push or not prefs.notify_when_needed:
        return "off"
    return None if prefs.get_device_tokens() else "disconnected"


async def deliver(
    service: ApprovalService,
    attempt: models.NotificationDelivery,
    request: models.ApprovalRequest | None,
    workflow: models.ApprovalWorkflow | None,
) -> dict[str, Any]:
    """Use existing redaction and decision builders with exactly one recipient."""
    if attempt.expires and attempt.expires <= datetime.utcnow():
        return {"skipped": 1, "reason": "closed"}
    if request is None:
        request = await service.get_approval_request(
            UUID(attempt.item.split(":", 1)[1])
        )
        workflow = request.approval_workflow if request else None
    uid, channel = attempt.user_id, attempt.channel
    reason: str | None = "no_longer_needed"
    if (
        request
        and request.account_id == attempt.account_id
        and request.status == "pending"
    ):
        if (attempt.phase == "initial" or attempt.phase.startswith("edit:")) and (
            attempt.phase
            != (
                f"edit:{request.arguments_version}"
                if request.arguments_version
                else "initial"
            )
        ):
            return {"skipped": 1, "reason": "superseded"}
        reason = await service.db.run_sync(
            lambda db: current(db, request, uid, channel)
        )
    if reason or not request or not await service._still_awaiting_decision(request.id):
        return {"skipped": 1, "reason": reason or "closed"}
    if not workflow:
        return {"skipped": 1, "reason": "route_removed"}
    rules = await service.db.run_sync(
        lambda db: settings_for(db, attempt.account_id, workflow, request.execution_id)
    )
    if not alerts_enabled(rules, attempt.kind):
        return {"skipped": 1, "reason": "off"}
    await service._end_read_transaction()
    send = (
        service._send_email_notification
        if channel == "email"
        else service._send_push_notification
    )
    return await send(
        request, workflow, user_ids=[uid], escalated=attempt.phase == "escalation"
    )


def outcome(result: dict[str, Any]) -> tuple[str, str | None]:
    """Normalize provider results for both inline and replica deliveries."""
    if result.get("unconfirmed"):
        return "failed", "unconfirmed"
    if result.get("sent"):
        state, reason = "sent", None
    elif (
        result.get("skipped")
        or result.get("no_devices")
        or result.get("not_configured")
    ):
        state, reason = "skipped", result.get("reason", "disconnected")
    else:
        state, reason = "failed", "provider"
    return state, reason


async def perform(
    service: ApprovalService,
    attempt: models.NotificationDelivery,
    request: models.ApprovalRequest | None = None,
    workflow: models.ApprovalWorkflow | None = None,
) -> dict[str, Any]:
    """Normalize provider outcomes without persisting payloads or exception text."""
    db = service.db
    try:
        if attempt.item.startswith("approval:"):
            result = await deliver(service, attempt, request, workflow)
        elif attempt.item.startswith("policy_proposal:"):
            from preloop.services.request_delivery import resume

            result = await asyncio.to_thread(resume, attempt)
        else:
            from preloop.services.inbox_notifications import send

            result = await asyncio.to_thread(send, attempt, service.base_url)
    except Exception as exc:
        if isinstance(exc, SQLAlchemyError):
            await db.rollback()
        logger.warning("Notification transport failed (%s)", type(exc).__name__)
        result = {"success": False, "error": "provider"}
    state, reason = outcome(result)
    await db.run_sync(
        lambda sync: ledger.finish(sync, attempt, state, reason, datetime.utcnow())
    )
    return result


async def run_one(
    *,
    account: UUID | None = None,
    item: str | None = None,
    base_url: str | None = None,
    lane: str | None = None,
) -> tuple[str, dict[str, Any]] | None:
    """Claim one job with a fresh session and record only safe outcome codes."""
    from preloop.services.approval_service import ApprovalService

    async with get_async_db_session() as db:
        attempt = await db.run_sync(
            lambda sync: ledger.claim(
                sync, datetime.utcnow(), item=item, account_id=account, lane=lane
            )
        )
        if attempt is None:
            return None
        service = ApprovalService(
            db, base_url or os.getenv("PRELOOP_URL", "http://localhost:8000")
        )
        result = await perform(service, attempt)
        if not attempt.item.startswith("approval:"):
            return attempt.channel, result
        try:
            request = await service.get_approval_request(
                UUID(attempt.item.split(":", 1)[1])
            )
            if request and request.account_id == attempt.account_id:
                await service._audit_notification_result(
                    approval_request=request,
                    channel=attempt.channel,
                    channel_result=result,
                    recipient_user_ids=[attempt.user_id],
                    correlation_id=None,
                )
        except Exception as exc:
            logger.warning("Notification audit unavailable (%s)", type(exc).__name__)
        return attempt.channel, result


async def _recover_lane(lane: str) -> None:
    """Use one independent session at a time in each transport lane."""
    from preloop.services.inbox_notifications import route

    while True:
        try:
            if lane == "route":
                if await asyncio.to_thread(route):
                    continue
            elif await run_one(lane=lane):
                continue
        except Exception as exc:
            logger.warning(
                "Could not resume %s notification (%s)", lane, type(exc).__name__
            )
        await asyncio.sleep(1)


async def recover() -> None:
    """Keep slow email and chat providers out of push and audience resolution."""
    async with asyncio.TaskGroup() as workers:
        for lane in ("route", "mobile_push", "email", "other"):
            workers.create_task(_recover_lane(lane))


def inform(
    db: Session,
    account: UUID,
    item: str,
    kind: str,
    owners: list[Any],
    *,
    email: Callable[[Any], int] | None = None,
    push: Callable[[Any], int] | None = None,
    phase: str = "initial",
) -> dict[str, int]:
    """Deliver an already subscribed notice once without adding subscribers.

    The incident claim belongs to the publisher. The insert fences a second
    publisher while we retry a refusal. The message never enters the ledger.
    """
    totals = {"email": 0, "push": 0, "recipients": len(owners)}
    for user in owners:
        prefs = notification_preferences.get_by_user(db, user.id)
        for channel, send in (("email", email), ("mobile_push", push)):
            if not send:
                continue
            if channel == "email":
                enabled = prefs is None or bool(prefs.enable_email)
                connected = bool(user.email)
            else:
                enabled = bool(
                    prefs
                    and prefs.enable_mobile_push
                    and getattr(prefs, KINDS[kind].switch, True)
                )
                connected = bool(prefs and prefs.get_device_tokens())
            action = plan(
                Item(kind, "server", None),
                channel,
                enabled=enabled,
                connected=connected,
                stagger=False,
                now=datetime.utcnow(),
            )
            if action.reason:
                ledger.schedule(
                    db,
                    account,
                    user.id,
                    item,
                    kind,
                    channel,
                    None,
                    phase=phase,
                    reason=action.reason,
                )
                continue
            identifier = ledger.begin_notice(
                db, account, item, user.id, kind, channel, phase
            )
            if identifier is None:
                continue
            count = 0
            for number in (1, 2):
                try:
                    count = send(user)
                    if count:
                        break
                except Exception as exc:
                    logger.warning(
                        "Notice attempt %s failed (%s)", number, type(exc).__name__
                    )
            ledger.settle_notice(
                db,
                identifier,
                "sent" if count else "failed",
                None if count else "provider",
                number,
            )
            totals["email" if channel == "email" else "push"] += count
    return totals


def record_mute(
    db: Session, request: models.ApprovalRequest, users: list[UUID], phase: str
) -> None:
    """Make unanimous mute visible without opening any transport."""
    for user in users:
        for channel in (*CHAT, "email", "mobile_push", "desktop"):
            ledger.schedule(
                db,
                request.account_id,
                user,
                f"approval:{request.id}",
                approval_kind(request),
                channel,
                None,
                phase=phase,
                reason="muted",
            )


def record_subscription(
    db: Session,
    account: UUID,
    user: UUID,
    item: str,
    kind: str,
    channel: str,
    phase: str,
    outcome: str,
    attempts: int = 1,
) -> None:
    """Import a result from a subscription with an existing delivery queue."""
    if KINDS[kind].actionable:
        raise ValueError("A request requires a delivery plan")
    ledger.observe(
        db,
        account,
        item,
        user,
        kind,
        channel,
        phase,
        "off" if outcome == "disabled" else outcome,
        attempts,
    )


def workspace_approvers(db: Session, request: models.ApprovalRequest) -> list[UUID]:
    """Resolve an unnamed route for all transports, including email-only members."""
    from preloop.models.crud import approval_readiness

    members = approval_readiness.members(db, account_id=request.account_id)
    return [
        user.id
        for user in approval_readiness.deciders(db, members)
        if still_needed(request, user.id, True)
    ]


def queue_chat(
    db: Session,
    *,
    connection: models.ChatConnection,
    external_user_id: str,
    user_id: UUID,
    item: Item,
    key: str,
    phase: str,
    event_id: str,
    due: datetime | None,
    payload: dict[str, Any],
) -> models.ChatWork | None:
    """Isolate queue retries by destination with a stable event identifier."""
    account = connection.account_id
    channel = f"{connection.provider}:{connection.id}"
    # A queue conflict rolls back the session. Commit any sibling timers first.
    end_read_transaction(db)
    for number in (1, 2):
        try:
            ledger.schedule(
                db,
                account,
                user_id,
                key,
                item.kind,
                channel,
                None,
                phase=phase,
                expires=item.expires,
            )
            return crud_chat.receive(
                db,
                connection=connection,
                user_id=user_id,
                external_user_id=external_user_id,
                event_id=event_id,
                next_attempt_at=due,
                payload={
                    **payload,
                    "delivery_channel": channel,
                    "delivery_item": key,
                    "delivery_phase": phase,
                    "delivery_deadline": item.expires.isoformat()
                    if item.expires
                    else None,
                },
            )
        except Exception as exc:
            db.rollback()
            logger.warning(
                "Chat queue attempt %s failed (%s)", number, type(exc).__name__
            )
    ledger.observe(db, account, key, user_id, item.kind, channel, phase, "failed", 2)
    ledger.advance(db, account, key, user_id, datetime.utcnow(), phase)
    end_read_transaction(db)
    return None
