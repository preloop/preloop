"""Service for managing approval requests and webhook posting."""

import asyncio
import concurrent.futures
import hashlib
import hmac
import json
import logging
import uuid
from dataclasses import dataclass
from functools import cache
from datetime import UTC, datetime, timedelta
from typing import Optional, Dict, Any, Callable, List, Sequence, Set
from urllib.parse import urljoin

from nats.errors import MaxPayloadError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from preloop.utils.approval_closure import (
    CLOSURE_KEY,
    DISMISSED,
    closure,
    is_dismissed,
)
from preloop.utils.approval_origin import (
    called_tool_name,
    is_asking_tool,
    recorded_tool_source,
    shown_tool_name,
    with_tool_source,
)
from preloop.api.loop_safety import run_db_off_loop
from preloop.models import models
from preloop.models.db.session import (
    SyncApprovalSession,
    end_read_transaction,
    in_permission_check_db_scope,
    permission_check_db_scope,
)
from preloop.services import question_defaults
from preloop.services.audit.async_writer import outbox_enabled

from preloop.models.models import (
    ApprovalRequest,
    ApprovalWorkflow,
    AutoApprovedReason,
)
from preloop.models.schemas.approval_request import (
    ApprovalRequestUpdate,
    is_question_tool,
    utc_isoformat,
)
from preloop.models.crud import crud_work_case
from preloop.models.crud.approval_request import (
    awaiting_decision_async,
    crud_approval_request,
    get_approval_request_async,
    get_approval_request_for_update_async,
)
from preloop.models.crud.approval_scope_grant import find_scope_grant_async
from preloop.services.approval_attribution import (
    notification_caller,
    notification_callers,
    shared_caller,
)
from preloop.services.approval_rule_context import (
    asked_by_argument_rule,
    keeps_original_call,
)
from preloop.models.crud.approval_bypass import (
    get_active_bypass_async,
    record_bypass_use_async,
)
from preloop.models.models.approval_bypass import ApprovalBypass, ApprovalBypassMode
from preloop.sync.services.event_bus import get_task_publisher
from preloop.services.ai_approval_service import get_ai_approval_service
from preloop.services.event_webhooks.events import (
    EVENT_APPROVAL_CREATED,
    EVENT_APPROVAL_DECIDED,
)

logger = logging.getLogger(__name__)

#: ``tool_name`` of approval requests raised to take control of a live
#: desktop view (#1567). Not a callable tool; it names the policy.
DESKTOP_CONTROL_TOOL = "desktop_control"

_LOCAL_PRESENCE_WINDOW = timedelta(seconds=20)


# Fields of an approval update that grow with the held call. An update the broker
# refuses is sent without them, and clients read the request from the API.
_UNBOUNDED_UPDATE_FIELDS = frozenset(
    {
        "agent_reasoning",
        "argument_changes",
        "question",
        "question_items",
        "question_options",
        "question_schema",
        "rule_context",
        "summary",
        "tool_args",
    }
)


@dataclass(frozen=True)
class _NotificationAuditSubject:
    """Identifiers that remain readable after a channel transaction rolls back."""

    id: uuid.UUID
    account_id: uuid.UUID | str
    tool_name: str


async def audit_chat_approval_delivery(
    *,
    request_id: uuid.UUID,
    account_id: uuid.UUID,
    tool_name: str,
    channel: str,
    recipient_id: uuid.UUID | None,
) -> None:
    """Record a confirmed chat post using the shared notification audit."""
    from preloop.models.db.session import get_async_db_session
    from preloop.services.audit.outbox import record_admission_failure

    try:
        async with get_async_db_session() as db:
            service = ApprovalService(db, "")
            await service._audit_notification_result(
                approval_request=_NotificationAuditSubject(
                    id=request_id, account_id=account_id, tool_name=tool_name
                ),
                channel=channel,
                channel_result={"success": True, "sent": 1},
                recipient_user_ids=[recipient_id] if recipient_id is not None else None,
                correlation_id=None,
            )
    except Exception as exc:
        record_admission_failure("notification_admission")
        logger.error(
            "Could not audit %s approval delivery (%s)", channel, type(exc).__name__
        )


def _operator_present_at_machine(db, approval_request: ApprovalRequest) -> bool:
    """True only when the operator is at the local TTY.

    Sidecar WebSocket heartbeats stamp ``last_seen_at`` in both local and
    remote mode, so recency alone is not presence. Skip the approval push
    only when the last advertised session mode is ``local`` *and* that
    heartbeat is inside a 20s window. Unknown or remote mode fail open:
    send the push rather than hide an approval from a phone/web operator.
    """
    agent_id = getattr(approval_request, "managed_agent_id", None)
    if agent_id is None:
        return False
    from preloop.models.crud import crud_managed_agent

    agent = crud_managed_agent.get(db, id=agent_id)
    if agent is None:
        return False
    mode = getattr(agent, "control_session_mode", None)
    if mode != "local":
        snapshot: dict = {}
        try:
            from preloop.api.endpoints.agent_control import agent_control_snapshot

            snapshot = agent_control_snapshot(str(agent_id))
        except (ImportError, AttributeError, RuntimeError):
            snapshot = {}
        if snapshot.get("session_mode") != "local":
            return False
    seen = getattr(agent, "last_seen_at", None)
    if seen is None:
        return False
    if seen.tzinfo is None:
        from datetime import UTC as _UTC

        seen = seen.replace(tzinfo=_UTC)
    from datetime import UTC

    return datetime.now(UTC) - seen <= _LOCAL_PRESENCE_WINDOW


def _get_audit_service():
    """Resolve the core audit singleton lazily to avoid circular imports."""
    from preloop.services.audit import get_audit_service

    return get_audit_service()


def _get_db_factory():
    """Get a database session factory for async audit logging."""
    try:
        from preloop.models.db.session import get_session_factory

        def _create_session():
            """Create a session that the caller is responsible for closing."""
            factory = get_session_factory()
            return factory()

        return _create_session
    except ImportError:
        return None


def _log_approval_lifecycle_async(
    account_id: str,
    approval_id: uuid.UUID,
    event: str,
    tool_name: Optional[str] = None,
    approver_id: Optional[uuid.UUID] = None,
    reason: Optional[str] = None,
    execution_id: Optional[str] = None,
    correlation_id: Optional[str] = None,
    extra_details: Optional[Dict[str, Any]] = None,
    db: Optional[Session] = None,
) -> None:
    """Admit a lifecycle event in ``db``, or use the legacy bounded writer.

    A supplied session belongs to the business transaction. Durable admission
    errors propagate so a decision cannot commit without its audit intent.

    Args:
        account_id: Account ID
        approval_id: Approval request ID
        event: Lifecycle event ('created', 'approved', 'denied', 'expired', 'escalated')
        tool_name: Name of the tool (if available)
        approver_id: ID of the user who approved/denied
        reason: Reason or comment for the decision
        execution_id: Flow execution ID (if applicable)
        correlation_id: Correlation ID for grouping related audit events
        extra_details: Additional metadata to include in the audit log details
    """
    try:
        audit_service = _get_audit_service()
        if not audit_service:
            return

        # Convert execution_id to UUID if it's a string
        exec_id = None
        if execution_id:
            try:
                exec_id = uuid.UUID(execution_id)
            except (ValueError, TypeError):
                # execution_id may be a non-UUID flow id; omit it from audit metadata.
                pass

        fields = dict(
            account_id=account_id,
            approval_id=approval_id,
            event=event,
            tool_name=tool_name,
            approver_id=approver_id,
            reason=reason,
            execution_id=exec_id,
            correlation_id=correlation_id,
            extra_details=extra_details,
        )
        if db is not None:
            audit_service.enqueue_in_transaction(
                db, "log_approval_lifecycle", priority=True, **fields
            )
        else:
            audit_service.log_approval_lifecycle_async(
                db_factory=_get_db_factory(), **fields
            )
    except Exception as e:
        if db is not None and outbox_enabled():
            raise
        logger.debug(f"Failed to log approval lifecycle to audit: {e}")


def _current_correlation_id() -> Optional[str]:
    """Best-effort lookup of the active correlation_id from the MCP context var."""
    try:
        from preloop.services.dynamic_fastmcp import _correlation_id_var

        return _correlation_id_var.get(None)
    except Exception:
        return None


def _log_approval_notification_async(
    account_id: str,
    approval_id: uuid.UUID,
    channel: str,
    status: str,
    tool_name: Optional[str] = None,
    recipient_user_ids: Optional[List[uuid.UUID]] = None,
    sent_count: Optional[int] = None,
    failed_count: Optional[int] = None,
    skipped_count: Optional[int] = None,
    error: Optional[str] = None,
    correlation_id: Optional[str] = None,
    extra_details: Optional[Dict[str, Any]] = None,
    db: Optional[Session] = None,
) -> None:
    """Admit a notification event in its timeline transaction when supplied."""
    try:
        audit_service = _get_audit_service()
        if not audit_service:
            return
        fields = dict(
            account_id=account_id,
            approval_id=approval_id,
            channel=channel,
            status=status,
            tool_name=tool_name,
            recipient_user_ids=recipient_user_ids,
            sent_count=sent_count,
            failed_count=failed_count,
            skipped_count=skipped_count,
            error=error,
            correlation_id=correlation_id,
            extra_details=extra_details,
        )
        if db is not None:
            audit_service.enqueue_in_transaction(
                db, "log_approval_notification", priority=True, **fields
            )
        else:
            audit_service.log_approval_notification_async(
                db_factory=_get_db_factory(), **fields
            )
    except Exception as e:
        if db is not None and outbox_enabled():
            raise
        logger.debug(f"Failed to log approval notification to audit: {e}")


def _log_approval_tool_executed_async(
    account_id: str,
    approval_id: uuid.UUID,
    tool_name: str,
    status: str,
    duration_ms: Optional[int] = None,
    result_preview: Optional[str] = None,
    error: Optional[str] = None,
    correlation_id: Optional[str] = None,
    execution_id: Optional[str] = None,
    extra_details: Optional[Dict[str, Any]] = None,
    db: Optional[Session] = None,
) -> None:
    """Admit execution audit in the transaction storing the replay result."""
    try:
        audit_service = _get_audit_service()
        if not audit_service:
            return
        exec_id: Optional[uuid.UUID] = None
        if execution_id:
            try:
                exec_id = uuid.UUID(execution_id)
            except (ValueError, TypeError):
                # execution_id may be a non-UUID flow id; omit it from audit metadata.
                pass
        fields = dict(
            account_id=account_id,
            approval_id=approval_id,
            tool_name=tool_name,
            status=status,
            duration_ms=duration_ms,
            result_preview=result_preview,
            error=error,
            correlation_id=correlation_id,
            execution_id=exec_id,
            extra_details=extra_details,
        )
        if db is not None:
            audit_service.enqueue_in_transaction(
                db, "log_approval_tool_executed", priority=True, **fields
            )
        else:
            audit_service.log_approval_tool_executed_async(
                db_factory=_get_db_factory(), **fields
            )
    except Exception as e:
        if db is not None and outbox_enabled():
            raise
        logger.debug(f"Failed to log approval tool execution to audit: {e}")


async def enqueue_approval_audit(
    db: AsyncSession, operation: str, **fields: Any
) -> None:
    """Admit an approval event using its owner's session, without committing."""
    helper = {
        "log_approval_notification": _log_approval_notification_async,
        "log_approval_tool_executed": _log_approval_tool_executed_async,
    }[operation]
    if outbox_enabled():
        await db.run_sync(lambda session: helper(db=session, **fields))
    else:
        helper(**fields)


# Thread pool for running sync database operations
_sync_db_executor = concurrent.futures.ThreadPoolExecutor(max_workers=4)

# Push first; email dual-channel users only if still pending after this delay.
APPROVAL_EMAIL_STAGGER_SECONDS = 60

# Retain strong references to delayed-email tasks so they are not GC'd mid-sleep.
# Cap prevents unbounded growth if completions stall under load.
_MAX_DELAYED_EMAIL_TASKS = 500
_delayed_email_tasks: Set["asyncio.Task[Any]"] = set()


def _retain_delayed_email_task(task: "asyncio.Task[Any]") -> None:
    """Keep a strong reference to a delayed-email task until it completes.

    Evicts done tasks first. If the set is still at capacity, cancels the
    oldest retained task so a stuck completion callback cannot grow forever.
    """
    done = {t for t in _delayed_email_tasks if t.done()}
    if done:
        _delayed_email_tasks.difference_update(done)

    if len(_delayed_email_tasks) >= _MAX_DELAYED_EMAIL_TASKS:
        # Prefer cancelling an unfinished task over dropping the new one:
        # the new schedule is the live approval; oldest may be orphaned.
        oldest = next(iter(_delayed_email_tasks))
        logger.warning(
            "Delayed-email task set at cap (%s); cancelling oldest task",
            _MAX_DELAYED_EMAIL_TASKS,
        )
        oldest.cancel()
        _delayed_email_tasks.discard(oldest)

    _delayed_email_tasks.add(task)

    def _discard(finished: "asyncio.Task[Any]") -> None:
        _delayed_email_tasks.discard(finished)

    task.add_done_callback(_discard)


async def _send_delayed_approval_email(
    *,
    request_id: uuid.UUID,
    user_ids: List[uuid.UUID],
    delay_seconds: int,
    base_url: str,
    correlation_id: Optional[str],
    account_id: str,
    tool_name: Optional[str],
) -> None:
    """Send staggered approval emails after a delay if still pending.

    Opens a fresh DB session at fire time so status reflects commits from
    other sessions. Never raises into the event loop.

    Args:
        request_id: Approval request to re-check.
        user_ids: Dual-channel users waiting for delayed email.
        delay_seconds: Seconds to wait before the status re-check.
        base_url: Application base URL for approval links.
        correlation_id: Optional audit correlation id.
        account_id: Account id for audit logging.
        tool_name: Tool name for audit logging.
    """
    try:
        await asyncio.sleep(delay_seconds)

        from preloop.models.db.session import get_async_db_session

        async with get_async_db_session() as db:
            current_request = await get_approval_request_async(db, request_id)
            # Only "pending" should receive delayed email; any other status
            # (terminal or unexpected) skips. Checking terminal separately
            # was redundant with the pending equality check.
            if not current_request or current_request.status != "pending":
                reason = (
                    f"status_{current_request.status}"
                    if current_request
                    else "not_found"
                )
                logger.info(
                    "Skipping delayed email for approval %s: %s",
                    request_id,
                    reason,
                )
                await enqueue_approval_audit(
                    db,
                    "log_approval_notification",
                    account_id=account_id,
                    approval_id=request_id,
                    channel="email",
                    status="skipped",
                    tool_name=tool_name,
                    recipient_user_ids=list(user_ids),
                    skipped_count=len(user_ids),
                    error="resolved_before_email",
                    correlation_id=correlation_id,
                )
                await db.commit()
                return

            if (
                current_request.expires_at
                and datetime.utcnow() > current_request.expires_at
            ):
                logger.info(
                    "Skipping delayed email for approval %s: expired",
                    request_id,
                )
                await enqueue_approval_audit(
                    db,
                    "log_approval_notification",
                    account_id=account_id,
                    approval_id=request_id,
                    channel="email",
                    status="skipped",
                    tool_name=tool_name,
                    recipient_user_ids=list(user_ids),
                    skipped_count=len(user_ids),
                    error="resolved_before_email",
                    correlation_id=correlation_id,
                )
                await db.commit()
                return

            service = ApprovalService(db, base_url)
            workflow = current_request.approval_workflow
            if workflow is None:
                logger.warning(
                    "Delayed email for %s missing workflow; skipping send",
                    request_id,
                )
                await enqueue_approval_audit(
                    db,
                    "log_approval_notification",
                    account_id=account_id,
                    approval_id=request_id,
                    channel="email",
                    status="skipped",
                    tool_name=tool_name,
                    recipient_user_ids=list(user_ids),
                    skipped_count=len(user_ids),
                    error="missing_workflow",
                    correlation_id=correlation_id,
                )
                await db.commit()
                return

            result = await service._send_email_notification(
                current_request, workflow, user_ids=user_ids
            )
            sent_raw = result.get("sent")
            failed_raw = result.get("failed")
            sent_count = sent_raw if isinstance(sent_raw, int) else 0
            failed_count = failed_raw if isinstance(failed_raw, int) else 0
            if result.get("not_configured"):
                status = "not_configured"
            elif sent_count > 0 and failed_count == 0:
                status = "sent"
            elif sent_count > 0:
                status = "partial"
            elif result.get("success") is False:
                status = "failed"
            else:
                status = "sent"
            await enqueue_approval_audit(
                db,
                "log_approval_notification",
                account_id=account_id,
                approval_id=request_id,
                channel="email",
                status=status,
                tool_name=tool_name or current_request.tool_name,
                recipient_user_ids=list(user_ids),
                sent_count=sent_count,
                failed_count=failed_count,
                error=str(result.get("error")) if result.get("error") else None,
                correlation_id=correlation_id,
            )
            await db.commit()
            logger.info(
                "Delayed email for approval %s: sent=%s failed=%s",
                request_id,
                sent_count,
                failed_count,
            )
    except asyncio.CancelledError:
        logger.info("Delayed email task cancelled for approval %s", request_id)
    except Exception as exc:
        logger.error(
            "Failed delayed email for approval %s: %s", request_id, type(exc).__name__
        )


def _push_expiration(expires_at: Optional[datetime]) -> Dict[str, int]:
    """Tell APNs when to stop trying, so a phone back online gets live requests."""
    if not isinstance(expires_at, datetime):
        return {}
    deadline = expires_at if expires_at.tzinfo else expires_at.replace(tzinfo=UTC)
    if deadline <= datetime.now(UTC):
        # A tools halt holds the request open past its deadline.
        return {}
    return {"expiration": int(deadline.timestamp())}


async def _send_android_push_transport(
    *,
    token: str,
    title: str,
    body: str,
    data: Dict[str, Any],
    priority: str,
    fcm_available: bool,
    use_proxy: bool,
    subtitle: Optional[str] = None,
) -> Dict[str, Any]:
    """Send one Android push via FCM or the push proxy; return the result dict.

    The single place that knows both transports' call signatures. The main and
    escalation paths previously each spelled these calls out, and the copies
    drifted: the escalation copy passed ``device_token=`` to
    ``send_fcm_notification`` (whose parameter is ``token``), so every
    escalation send raised TypeError. Keeping transport dispatch here makes
    that class of divergence unrepeatable.

    Callers classify the result themselves, so policy stays local while
    transport is shared.

    Returns:
        The transport's result dict; ``{"success": False, ...}`` when no
        transport is configured.
    """
    from preloop.services.push_notifications import send_fcm_notification
    from preloop.services.push_proxy import send_push_via_proxy

    is_question = data.get("request_kind") == "question"
    app_renders = is_question or data.get("request_kind") == "approval"
    options = data.get("question_options")
    if is_question and isinstance(options, list) and len(options) > 3:
        # Android notifications support three actions. APNs can offer four
        # choices, so keep its copy of the payload intact.
        data = {**data, "requires_open": True}
    extra = {"subtitle": subtitle} if subtitle else {}

    if fcm_available:
        return await send_fcm_notification(
            token=token,
            title=title,
            body=body,
            data=data,
            priority=priority,
            **extra,
        )
    if use_proxy:
        return await send_push_via_proxy(
            platform="android",
            device_token=token,
            title=title,
            body=body,
            data=data,
            priority=priority,
            # The app has to build a request's notification to offer its
            # actions. Android draws the other alerts itself.
            **({"data_only": True} if app_renders else {}),
            **extra,
        )
    return {"success": False, "error": "no_push_transport_configured"}


def mcp_call_digest(account_id: Any, arguments: Dict[str, Any]) -> str:
    """Keyed digest of one call's arguments, to find the same call again.

    Args:
        account_id: Account of the caller.
        arguments: The arguments as the agent sent them.

    Returns:
        The digest. The arguments cannot be read or guessed from it.
    """
    from preloop.config import settings

    canonical = json.dumps(
        [str(account_id), arguments],
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )
    return hmac.new(
        settings.security.secret_key.encode(),
        b"mcp-approval-call\0" + canonical.encode(),
        hashlib.sha256,
    ).hexdigest()


class ApprovalService:
    """Service for handling approval requests."""

    def __init__(
        self,
        db: AsyncSession,
        base_url: str,
        *,
        token_bearer_id: uuid.UUID | None = None,
    ) -> None:
        """Initialize approval service.

        Args:
            db: Database session
            base_url: Base URL for generating approval links
            token_bearer_id: User authenticated alongside a request-specific
                link. Check that user without changing the link's quorum identity.
        """
        self.db = db
        self.base_url = base_url
        self._token_bearer_id = token_bearer_id
        self.note_voter: tuple[uuid.UUID, uuid.UUID] | None = None
        self.plan_voter: tuple[uuid.UUID, uuid.UUID, uuid.UUID] | None = None
        # A returned terminal row may belong to a competing decision. Track
        # whether this call committed the resolution, including expiry.
        self.resolved_in_this_call = False

    # Broadcast event names that are v1 webhook events. "vote_received" and
    # "escalated" are progress, not decisions, and have no v1 event; adding
    # one later is additive and must not be faked by reusing these.
    _WEBHOOK_EVENT_FOR_BROADCAST = {
        "created": EVENT_APPROVAL_CREATED,
        "approved": EVENT_APPROVAL_DECIDED,
        "declined": EVENT_APPROVAL_DECIDED,
        "expired": EVENT_APPROVAL_DECIDED,
        "cancelled": EVENT_APPROVAL_DECIDED,
    }

    async def _end_read_transaction(self) -> None:
        """Return the checkout before calling providers or waiting on other workers."""
        if isinstance(self.db, (AsyncSession, SyncApprovalSession)):
            await self.db.run_sync(end_read_transaction)

    async def _still_awaiting_decision(self, request_id: uuid.UUID) -> bool:
        """Check right before a send that a decision has not landed meanwhile.

        A failed check does not hold the notification back: a late message is
        a nuisance, a missing one leaves the agent blocked.
        """
        if not isinstance(self.db, (AsyncSession, SyncApprovalSession)):
            return True
        try:
            due = await awaiting_decision_async(self.db, request_id)
            await self._end_read_transaction()
        except Exception as exc:
            logger.warning(
                "Could not recheck approval %s before notifying: %s",
                request_id,
                type(exc).__name__,
            )
            return True
        if not due:
            logger.info("Not notifying about %s: no longer pending", request_id)
        return due

    async def _enqueue_approval_webhook(
        self, approval_request: ApprovalRequest, event_type: str
    ) -> None:
        """Enqueue the v1 webhook event matching a broadcast, if any.

        Never raises: broadcasting must not depend on the outbox.
        """
        webhook_event = self._WEBHOOK_EVENT_FOR_BROADCAST.get(event_type)
        if not webhook_event:
            return
        try:
            from preloop.services.event_webhooks.emitters import (
                emit_approval_event_async,
            )

            await emit_approval_event_async(self.db, approval_request, webhook_event)
        except Exception:
            logger.warning(
                "Failed to enqueue approval webhook for %s",
                getattr(approval_request, "id", "unknown"),
            )

    async def _broadcast_approval_update(
        self,
        approval_request: ApprovalRequest,
        event_type: str,
        extra_data: Optional[Dict[str, Any]] = None,
        *,
        webhook: bool = True,
    ) -> None:
        """Broadcast approval request update via NATS/WebSocket.

        Args:
            approval_request: The approval request
            event_type: Type of event (created, approved, declined, expired, vote_received)
            extra_data: Optional additional data to include in the broadcast
            webhook: Also enqueue the outbound webhook. False only when the
                webhook for this event was already enqueued separately.
        """
        from preloop.models.crud.owner_consent import get_by_approval_async

        try:
            consent = await get_by_approval_async(self.db, approval_request.id)
        except Exception as exc:
            # Delivery is best effort. Never fall back to publishing the payload.
            logger.warning("Approval audience lookup failed: %s", type(exc).__name__)
            return
        if consent is not None or approval_request.tool_name == "owner_consent":
            if consent is None or consent.account_id != approval_request.account_id:
                await self._end_read_transaction()
                return
            # Account integrations get a decision receipt. Only the owner gets
            # the live event and can fetch the snapshot through the scoped API.
            extra_data = {"consent_owner_id": str(consent.owner_user_id)}
            approval_request = models.ApprovalRequest(
                id=approval_request.id,
                account_id=approval_request.account_id,
                approval_workflow_id=approval_request.approval_workflow_id,
                tool_name="owner_consent",
                status=approval_request.status,
                requested_at=approval_request.requested_at,
                expires_at=approval_request.expires_at,
                resolved_at=approval_request.resolved_at,
                responses=[
                    {"user_id": vote.get("user_id")}
                    for vote in approval_request.responses or ()
                    if isinstance(vote, dict)
                ],
            )

        # Outbound webhooks ride the same chokepoint as the websocket
        # broadcast: every creation and every resolution already passes
        # through here, so subscribers cannot silently miss a path. Enqueued
        # first because the NATS block below returns early when the broker is
        # down, and a missing broker is no reason to skip an integration.
        if webhook:
            await self._enqueue_approval_webhook(approval_request, event_type)

        await self._end_read_transaction()
        try:
            task_publisher = await get_task_publisher()
            if not task_publisher or not task_publisher.nc:
                logger.warning("NATS not available for broadcasting approval update")
                return

            from preloop.models.schemas.approval_request import (
                approval_question_context,
            )
            from preloop.services.approval_edit import edits_of, shown_changes
            from preloop.utils.redaction import redact_dict

            display_args = redact_dict(approval_request.tool_args or {})

            # Prepare update message (redact tool_args for broadcast/display)
            update_data = {
                "type": f"approval_{event_type}",
                "execution_notice": approval_request.execution_notice,
                "awaiting_poll": approval_request.awaiting_poll,
                "approval_request_id": str(approval_request.id),
                "account_id": str(approval_request.account_id),
                "tool_configuration_id": str(approval_request.tool_configuration_id)
                if approval_request.tool_configuration_id
                else None,
                "approval_workflow_id": str(approval_request.approval_workflow_id),
                "execution_id": approval_request.execution_id,
                "tool_name": shown_tool_name(
                    approval_request.tool_name,
                    display_args,
                    approval_request.rule_context,
                ),
                "called_name": called_tool_name(
                    approval_request.tool_name,
                    display_args,
                    approval_request.rule_context,
                ),
                "summary": approval_request.summary,
                "tool_args": display_args,
                "arguments_version": len(edits_of(approval_request)),
                "argument_changes": shown_changes(approval_request),
                **approval_question_context(
                    approval_request.tool_name,
                    display_args,
                    approval_request.rule_context,
                ),
                "agent_reasoning": approval_request.agent_reasoning,
                "managed_agent_name": shared_caller(
                    approval_request.managed_agent_name
                ),
                # Attribution ids, so a live console row can link the caller
                # instead of printing a generic label. Ids only: naming the
                # key and the session would cost a lookup per broadcast, and
                # the console shortens an unnamed id to eight characters.
                "managed_agent_id": (
                    str(approval_request.managed_agent_id)
                    if approval_request.managed_agent_id
                    else None
                ),
                "runtime_session_id": (
                    str(approval_request.runtime_session_id)
                    if approval_request.runtime_session_id
                    else None
                ),
                "api_key_id": (
                    str(approval_request.api_key_id)
                    if approval_request.api_key_id
                    else None
                ),
                # Why the call was gated. Rule names and expressions are
                # operator-authored policy text, not call arguments, so they
                # are not redacted; tool_args above still are.
                "rule_context": approval_request.rule_context,
                "status": approval_request.status,
                "requested_at": utc_isoformat(approval_request.requested_at),
                "resolved_at": utc_isoformat(approval_request.resolved_at),
                "expires_at": utc_isoformat(approval_request.expires_at),
                "timeout_decision": approval_request.timeout_decision,
                "timeout_approval_notice": approval_request.timeout_approval_notice,
                "auto_approved_reason": approval_request.auto_approved_reason,
                "timestamp": utc_isoformat(datetime.utcnow()),
            }

            # Quorum updates may add fields but cannot replace the stored route.
            if extra_data:
                update_data = {**extra_data, **update_data}

            # A linked run may have a narrower audience than this topic.
            # Webhooks and the stored decision are independent of live delivery.
            from preloop.services.realtime_visibility import event_visible

            if not await event_visible(update_data, str(approval_request.account_id)):
                return

            # Publish to NATS subject for approval updates
            subject = "approval-updates"
            try:
                await task_publisher.nc.publish(
                    subject, json.dumps(update_data, default=str).encode()
                )
            except MaxPayloadError:
                slim_data = {
                    key: value
                    for key, value in update_data.items()
                    if key not in _UNBOUNDED_UPDATE_FIELDS
                }
                slim_data["details_omitted"] = True
                # Whether the agent still waits decides what an approval does,
                # so clients get it even without the rest of ``rule_context``.
                context = approval_request.rule_context or {}
                slim_data["caller_state"] = {
                    key: context.get(key)
                    for key in ("caller_left_at", "caller_stopped_at")
                }
                await task_publisher.nc.publish(
                    subject, json.dumps(slim_data, default=str).encode()
                )

            logger.info(
                f"Broadcasted approval {event_type} for request {approval_request.id}"
            )

        except Exception as e:
            logger.error(f"Failed to broadcast approval update: {type(e).__name__}")

    async def create_approval_request(
        self,
        account_id: str,
        tool_configuration_id: uuid.UUID | None,
        approval_workflow_id: uuid.UUID,
        tool_name: str,
        tool_args: Dict[str, Any],
        agent_reasoning: Optional[str] = None,
        execution_id: Optional[str] = None,
        timeout_seconds: Optional[int] = None,
        managed_agent_id: Optional[uuid.UUID] = None,
        runtime_session_id: Optional[uuid.UUID] = None,
        managed_agent_name: Optional[str] = None,
        api_key_id: Optional[uuid.UUID] = None,
        rule_context: Optional[Dict[str, Any]] = None,
        server_name: Optional[str] = None,
        request_id: Optional[uuid.UUID] = None,
        broadcast_created: bool = True,
        timeout_workflow: ApprovalWorkflow | None = None,
        desktop_view_id: Optional[uuid.UUID] = None,
        desktop_requester_id: Optional[uuid.UUID] = None,
        registry_entry_id: Optional[uuid.UUID] = None,
        requester_session_digest: str | None = None,
        held_content: Optional[Dict[str, Any]] = None,
        server_args: Optional[Dict[str, Any]] = None,
        edit_binding: Optional[Dict[str, Any]] = None,
    ) -> ApprovalRequest:
        """Create a new approval request.

        Every stored request passes here, so this is where an agent is kept
        from hiding an argument: clients leave Preloop's own names out of the
        call they draw, and ``tool_args`` may not use one. The server's own
        stamps come in ``server_args``.

        ``request_id`` lets a caller that must refer to the request before the
        call returns (the native permission hook, which may have to expire it
        on its own deadline) propose the id. A taken id is ignored and a fresh
        one is used. ``broadcast_created=False`` enqueues the creation webhook
        but leaves the live "created" broadcast to the caller, which sends it
        only when the request is still pending after policy ran.

        Args:
            account_id: The account creating the request
            tool_configuration_id: Tool configuration ID
            approval_workflow_id: Approval workflow ID
            tool_name: Name of the tool being executed
            tool_args: Arguments passed to the tool, as the agent sent them.
            server_args: Fields the server stamps next to the arguments, under
                names from ``preloop.utils.reserved_arguments``. Never filled
                from agent input.
            agent_reasoning: Agent's reasoning for the tool call
            execution_id: Flow execution ID (if applicable)
            timeout_workflow: Server-selected workflow to snapshot for executable
                calls that can use a timeout decision.
            timeout_seconds: Server-resolved decision window in seconds.
                Omit to inherit from the route, account or built-in default.
            managed_agent_id: Managed agent that asked, when known.
            runtime_session_id: Runtime session the call came from, when known.
            managed_agent_name: Display name for the agent. Backfilled from
                ``managed_agent_id`` when the caller only had the id, so no
                surface has to fall back to a generic "AI agent" label.
            api_key_id: API key the caller authenticated with, when known.
            requester_session_digest: Verified login credential for a session caller.
            edit_binding: How a corrected call can run, from the path that runs
                it (services/approval_edit.py). None: it cannot be corrected.
            standing_bypass_text: Operator-facing reason for a standing
                bypass. Defaults to the native-approvals-off wording.
            rule_context: Snapshot of the policy rule that required this
                approval (see services/approval_rule_context.py). Stored as
                given so a later edit to the rule cannot rewrite the reason a
                past approval was asked for. None when no rule was evaluated
                (e.g. the request_approval builtin), in which case surfaces
                omit the explanation rather than invent one.
            desktop_view_id: Trusted desktop endpoint target. Reserved for
                desktop control; never populated from generic tool arguments.
            desktop_requester_id: Authenticated desktop requester. The target
                must belong to this user in the request's account.

        Returns:
            Created approval request

        Raises:
            ReservedArgumentError: ``tool_args`` uses a reserved name, or one
                name in two encodings.
        """
        from preloop.utils.reserved_arguments import refuse_hidden_arguments

        refuse_hidden_arguments(tool_args)
        tool_args = {**tool_args, **(server_args or {})}
        rule_context = with_tool_source(tool_name, rule_context)

        # Generic tool gates may supply arbitrary names, arguments and policy
        # context. Only the desktop endpoint supplies these separate, trusted
        # identifiers; no public tool argument can establish this binding.
        from fastapi import HTTPException
        from preloop.models.crud import crud_desktop

        if rule_context and "desktop_control" in rule_context:
            raise HTTPException(403, "Desktop control provenance is server-owned")
        if tool_name == DESKTOP_CONTROL_TOOL:
            if desktop_view_id is None or desktop_requester_id is None:
                raise HTTPException(
                    403, "desktop_control is reserved for desktop views"
                )
            view = await self.db.run_sync(
                lambda db: crud_desktop.owned_control_view(
                    db,
                    account_id=account_id,
                    view_id=desktop_view_id,
                    requester_id=desktop_requester_id,
                )
            )
            if view is None or view.state == "closed":
                raise HTTPException(
                    403, "Desktop control target does not belong to requester"
                )
            from preloop.services.approval_rule_context import (
                SOURCE_TOOL_DEFAULT_WORKFLOW,
                build_rule_context,
            )

            rule_context = build_rule_context(
                source=SOURCE_TOOL_DEFAULT_WORKFLOW,
                decision="require_approval",
                rule_name="Desktop control",
                explanation="Another admin must approve control of this desktop view.",
                tool_configuration_id=tool_configuration_id,
            )
            rule_context["desktop_control"] = {
                "view_id": str(view.id),
                "requester_id": str(view.user_id),
            }
        elif desktop_view_id is not None or desktop_requester_id is not None:
            raise HTTPException(403, "Desktop control provenance is server-owned")

        # Set the final deadline before broadcasting or scheduling delivery.
        from preloop.services.approval_window import (
            asked_locally_on_expiry,
            can_approve_on_timeout,
            resolve_approval_window,
        )

        account = None
        try:
            from preloop.models.crud.approval_request import account_for_window

            account = await account_for_window(self.db, account_id)
        except Exception:
            # The cap then falls back to the deployment ceiling, which is the
            # safe direction: a missing account row must not lift the limit.
            logger.debug(
                "Could not load account %s for the approval window cap", account_id
            )
        from preloop.services.approval_window import (
            MAX_BLOCKING_SECONDS,
            account_window_cap,
        )

        asking = is_asking_tool(tool_name, tool_args, rule_context)
        window = resolve_approval_window(
            account=account,
            workflow=timeout_workflow,
            tool_name=tool_name if asking else "",
        )
        # Only server-side callers supply an already resolved flow/route window.
        timeout = (
            min(timeout_seconds, account_window_cap(account))
            if timeout_seconds and timeout_seconds > 0
            else window.seconds
        )
        rule_context = dict(rule_context or {})
        rule_context.setdefault("answer_window_source", window.source)
        if rule_context.get("original_call_only") and not asking:
            # Only the live process has these arguments or can release the result.
            timeout = min(timeout, MAX_BLOCKING_SECONDS)
            rule_context["answer_window_source"] = "live_call"
            rule_context["answer_window_reason"] = (
                "Only the live call holds the original data. It cannot run later."
            )
        if tool_name == DESKTOP_CONTROL_TOOL:
            # The view token cannot grant control of a future desktop session.
            remaining = (
                view.expires_at.replace(tzinfo=None) - datetime.utcnow()
            ).total_seconds()
            if remaining <= timeout:
                timeout = max(0, int(remaining))
                rule_context["answer_window_source"] = "desktop"
                rule_context["answer_window_reason"] = (
                    "Control requires this desktop view to stay open."
                )
        rule_context["answer_window_seconds"] = timeout
        from preloop.models.crud import crud_account_halt

        await self.db.run_sync(
            lambda session: crud_account_halt.lock_account(
                session, account_id=account_id
            )
        )
        if tool_name == "send_note" and rule_context and "note_facts" in rule_context:
            from preloop.models.crud.approval_request import (
                ensure_note_approval_capacity,
            )

            await self.db.run_sync(
                lambda session: ensure_note_approval_capacity(
                    session,
                    account_id=account_id,
                    author_agent_id=managed_agent_id,
                    note_facts=rule_context["note_facts"],
                )
            )
        expires_at = datetime.utcnow() + timedelta(seconds=timeout)

        # A request that knows its agent must never render as "AI agent".
        # Callers that only carry the id (the MCP tool gate, the approval
        # wrapper) get the name filled in here rather than at every surface.
        from preloop.services.approval_attribution import resolve_managed_agent_name

        managed_agent_name = await resolve_managed_agent_name(
            self.db,
            managed_agent_id=managed_agent_id,
            provided_name=managed_agent_name,
        )

        # Stored arguments follow the account's redact rules (#1123). The
        # in-process approval wait keeps the original in memory; the async
        # replay path re-executes from this stored copy, so a redact rule on
        # a tool also redacts what an asynchronously approved replay sends.
        policy_source = (rule_context or {}).get("source")
        policy_target = (rule_context or {}).get("target")
        if policy_source == "model_io_rule" or policy_target == "tool.result":
            stored_tool_args = dict(tool_args)
        else:
            stored_tool_args = await self._storage_redacted_tool_args(
                account_id,
                tool_name=tool_name,
                tool_args=tool_args,
                managed_agent_id=managed_agent_id,
                server_name=server_name,
            )

        if stored_tool_args != tool_args:
            rule_context = {**(rule_context or {}), "tool_args_redacted": True}
            if not asking and (
                rule_context.get("mcp_execution")
                or rule_context.get("tool_source") == "builtin"
            ):
                # The redacted copy cannot safely re-create the original call.
                timeout = min(timeout, MAX_BLOCKING_SECONDS)
                expires_at = datetime.utcnow() + timedelta(seconds=timeout)
                rule_context.update(
                    original_call_only=True,
                    mcp_execution="inline",
                    answer_window_source="live_call",
                    answer_window_seconds=timeout,
                    answer_window_reason="Only the live call has the unredacted input.",
                )

        # Only the trusted hold path can supply an original.
        from preloop.services.sensitive_data.reference import (
            POLICY_HELD_ARGS_KEY,
            SEALED_ARGS_KEY,
            is_built_reference_record,
            seal_original,
        )

        reference_only = is_built_reference_record(stored_tool_args)
        if reference_only:
            rule_context = {**(rule_context or {}), "reference_only": True}
        sensitive_args = policy_target == "tool.args" and keeps_original_call(
            tool_name, rule_context
        )
        if sensitive_args:
            view = (rule_context or {}).get("approver_view")
            if not reference_only:
                # The original call waits in memory and resumes on approval.
                # This row must carry only metadata once the decision lands.
                stored_tool_args = {
                    POLICY_HELD_ARGS_KEY: True,
                    "target": "tool.args",
                    "detector_summary": (rule_context or {}).get("detector_summary"),
                }
                if view != "redacted":
                    held_content = tool_args
            elif view == "redacted":
                stored_tool_args.pop(SEALED_ARGS_KEY, None)
        if held_content is not None:
            try:
                stored_tool_args[SEALED_ARGS_KEY] = seal_original(held_content)
            except Exception:  # noqa: BLE001 - keep the redacted copy
                logger.warning("Approval original could not be sealed")
        if (rule_context or {}).get("connection_note_review") is True and (
            stored_tool_args != tool_args or sensitive_args or reference_only
        ):
            raise HTTPException(
                403, "The note cannot be reviewed in full under this policy."
            )
        if rule_context and (
            "code_profile" in rule_context or "sql_profile" in rule_context
        ):
            from preloop.services.sql_inspection import SqlProfile
            from preloop.services.code_call_inspection import Profile
            from preloop.services.code_call_profiles import (
                empty_inspection,
                inspect_arguments,
                visible_inspection,
            )

            rule_context = dict(rule_context)
            root = "sql" if "sql_profile" in rule_context else "code"
            descriptor = rule_context.pop(f"{root}_profile")
            if not (reference_only or sensitive_args or stored_tool_args != tool_args):
                reading = empty_inspection(root)
                if descriptor:
                    profile = (
                        SqlProfile(**descriptor)
                        if root == "sql"
                        else Profile(**descriptor)
                    )
                    computed = await asyncio.to_thread(
                        inspect_arguments, profile, stored_tool_args
                    )
                    reading = computed or reading
                evidence = visible_inspection(
                    reading,
                    tool_args,
                    stored_tool_args,
                    profile if descriptor else None,
                )
                if evidence is not None:
                    stored_evidence = await self._storage_redacted_tool_args(
                        account_id,
                        tool_name=tool_name,
                        tool_args=evidence,
                        managed_agent_id=managed_agent_id,
                        server_name=server_name,
                    )
                    if stored_evidence == evidence:
                        rule_context[f"{root}_inspection"] = evidence
        if stored_tool_args.get(SEALED_ARGS_KEY):
            rule_context = {**(rule_context or {}), "has_held_content": True}

        # Create approval request
        new_id = uuid.uuid4()
        if (
            request_id is not None
            and await self.db.get(ApprovalRequest, request_id) is None
        ):
            new_id = request_id
        from preloop.services.dynamic_fastmcp_http import get_current_user_context

        caller = get_current_user_context()
        if (
            caller is not None
            and getattr(caller, "runtime_principal_type", None)
            in (None, "user", "mcp_oauth", "api_key")
            and not getattr(caller, "managed_agent_id", None)
            and not getattr(caller, "flow_execution_id", None)
            and str(getattr(caller, "account_id", None)) == str(account_id)
            and getattr(caller, "user_id", None)
        ):
            rule_context = {
                **(rule_context or {}),
                "requester_user_id": str(caller.user_id),
            }
        requested_at = datetime.utcnow()
        auto_at_timeout = (
            rule_context.get("connection_note_review") is not True
            and can_approve_on_timeout(timeout_workflow, tool_name, timeout)
            and not rule_context.get("short_wait_fail_closed")
            and not rule_context.get("original_call_only")
            and not is_question_tool(tool_name, tool_args, rule_context)
            and not (
                tool_args.get("input_schema")
                and is_asking_tool(tool_name, tool_args, rule_context)
            )
            and (rule_context or {}).get("source")
            not in {"upstream_scope_refusal", "sensitive_data_rule"}
            and not asked_locally_on_expiry(rule_context)
        )
        if (rule_context or {}).get(question_defaults.WANTED_KEY) is True:
            # A question whose agent named the option to take without an answer.
            refused = (
                question_defaults.refusal(
                    timeout_workflow,
                    account=account,
                    seconds=min(
                        timeout, rule_context.get("default_wait_seconds", timeout)
                    ),
                    source=(rule_context or {}).get("source"),
                )
                if is_question_tool(tool_name, tool_args, rule_context)
                and not tool_args.get("input_schema")
                else "route"
            )
            if refused is None and (
                not isinstance(stored_tool_args, dict)
                or stored_tool_args.get("default_option")
                != tool_args.get("default_option")
            ):
                refused = "redacted"
            if refused is None:
                auto_at_timeout = True
            else:
                rule_context = {
                    **(rule_context or {}),
                    question_defaults.REFUSED_KEY: refused,
                }
        if auto_at_timeout:
            expires_at = requested_at + timedelta(seconds=timeout)
        approval_request = ApprovalRequest(
            requester_session_digest=requester_session_digest
            or getattr(caller, "requester_session_digest", None),
            id=new_id,
            account_id=account_id,
            tool_configuration_id=tool_configuration_id,
            approval_workflow_id=approval_workflow_id,
            execution_id=execution_id,
            tool_name=tool_name,
            tool_args=stored_tool_args,
            agent_reasoning=agent_reasoning,
            managed_agent_id=managed_agent_id,
            runtime_session_id=runtime_session_id,
            managed_agent_name=managed_agent_name,
            api_key_id=api_key_id,
            rule_context=rule_context,
            correlation_id=_current_correlation_id(),
            server_name=server_name,
            status="pending",
            requested_at=requested_at,
            expires_at=expires_at,
            timeout_decision="approve" if auto_at_timeout else "decline",
            edit_binding=edit_binding,
        )

        if (rule_context or {}).get("mcp_execution"):
            from preloop.models.crud.approval_request import (
                previous_expired_mcp_request,
            )

            digest = mcp_call_digest(account_id, tool_args)
            rule_context = {**(rule_context or {}), "mcp_call_digest": digest}
            approval_request.rule_context = rule_context
            previous = await previous_expired_mcp_request(
                self.db, approval_request, digest
            )
            if previous:
                rule_context = {
                    **rule_context,
                    "previous_expired_request_id": str(previous),
                }
                approval_request.rule_context = rule_context
        if (rule_context or {}).get("restoration_binding"):
            from preloop.services.sensitive_data.placeholders import hold_for_approval

            await self.db.run_sync(
                lambda session: hold_for_approval(
                    session, caller, approval_request, tool_args
                )
            )
        self.db.add(approval_request)
        if registry_entry_id is not None:
            from preloop.models.crud.tool_registry import attach_approval

            await self.db.run_sync(
                lambda session: attach_approval(
                    session,
                    account_id=uuid.UUID(str(account_id)),
                    entry_id=registry_entry_id,
                    request_id=approval_request.id,
                )
            )

        # Admit the lifecycle intent before committing the request.
        # Read correlation_id from context var if available (set by _call_tool)
        corr_id = None
        try:
            from preloop.services.dynamic_fastmcp import _correlation_id_var

            corr_id = _correlation_id_var.get(None)
        except Exception:
            # Correlation id is optional telemetry; ignore lookup failures.
            pass
        from preloop.utils.redaction import redact_dict

        tool_source = recorded_tool_source(rule_context)
        await self._enqueue_lifecycle(
            account_id=account_id,
            approval_id=approval_request.id,
            event="created",
            tool_name=tool_name,
            execution_id=execution_id,
            correlation_id=corr_id,
            extra_details={
                "approval_workflow_id": str(approval_workflow_id),
                # Credential scrub over the already policy-redacted copy, so
                # the lifecycle audit row holds neither secrets nor PII.
                "tool_args": redact_dict(stored_tool_args or {}),
                "timeout_seconds": timeout,
                **({"rule_context": rule_context} if rule_context else {}),
                **({"tool_source": tool_source} if tool_source else {}),
            },
        )

        # Timeline: the request itself is the first entry. Recorded here (not
        # by MCP-layer callers) so every creation path — tool gate, ask_user,
        # request_approval, flow raises — lands on the timeline identically.
        # Committed immediately: nothing downstream is guaranteed to commit
        # this session (muted flows return early).
        await self._record_event(
            approval_request_id=approval_request.id,
            account_id=approval_request.account_id,
            event_type="approval_requested",
            detail=(
                f"Approval requested for tool '{tool_name}'"
                + (f" from agent '{managed_agent_name}'" if managed_agent_name else "")
                + (
                    ". Routed to the member for their own call."
                    if (rule_context or {}).get("member_decision")
                    else ""
                )
            ),
        )
        await self.db.commit()
        await self.db.refresh(approval_request)
        await self._end_read_transaction()

        # Broadcast creation event. A deferred caller still gets the webhook
        # now; the live broadcast waits until the request is known to be
        # waiting for a person.
        if broadcast_created:
            await self._broadcast_approval_update(approval_request, "created")
        else:
            await self._enqueue_approval_webhook(approval_request, "created")

        # Note: Notifications are sent via send_notifications() which is called
        # by create_and_notify(). Do NOT send notifications here to avoid duplicates.

        return approval_request

    async def get_approval_request(
        self, request_id: uuid.UUID
    ) -> Optional[ApprovalRequest]:
        """Get an approval request by ID.

        Args:
            request_id: Approval request ID

        Returns:
            Approval request or None if not found
        """
        return await get_approval_request_async(self.db, request_id=request_id)

    async def get_approval_request_for_update(
        self, request_id: uuid.UUID
    ) -> Optional[ApprovalRequest]:
        """Get an approval request by ID with row-level locking.

        Uses SELECT ... FOR UPDATE to prevent concurrent modifications.
        This should be used when updating the responses field for voting
        to avoid lost updates from concurrent votes.

        Args:
            request_id: Approval request ID

        Returns:
            Approval request or None if not found
        """
        return await get_approval_request_for_update_async(
            self.db, request_id=request_id
        )

    async def _wake_chat_copies(self, request: ApprovalRequest) -> None:
        """Reconcile every waiting delivery when this transaction commits."""
        from preloop.models.crud import crud_chat

        await self.db.run_sync(
            lambda db: crud_chat.wake_approval_copies(
                db, request.account_id, [request.id]
            )
        )

    async def update_approval_request(
        self,
        request_id: uuid.UUID,
        update: ApprovalRequestUpdate,
        *,
        audit_approver_id: Optional[uuid.UUID] = None,
        audit_reason: Optional[str] = None,
        audit_details: Optional[Dict[str, Any]] = None,
    ) -> Optional[ApprovalRequest]:
        """Update an approval request.

        Args:
            request_id: Approval request ID
            update: Update data

        Returns:
            Updated approval request or None if not found
        """
        approval_request = await self.get_approval_request(request_id)
        if not approval_request:
            return None

        previous_status = approval_request.status
        was_default = getattr(approval_request, "answered_via", None) == "default"
        # Update fields
        values = update.model_dump(exclude_unset=True)
        external_fields = {
            key: values.pop(key) for key in list(values) if key.startswith("external_")
        }
        if external_fields:
            from preloop.models.crud import external_approval as handoff_crud

            await self.db.run_sync(
                lambda db: handoff_crud.update_fields(
                    db, approval_request, external_fields
                )
            )
        for field, value in values.items():
            setattr(approval_request, field, value)

        if str(getattr(approval_request, "status", "")) in self._TERMINAL_STATUSES:
            await self._wake_chat_copies(approval_request)
            # A sealed original (reference-only, original_until_decided) is
            # deleted in the same transaction as the decision; the reference
            # record is what remains on the row.
            from sqlalchemy.orm.attributes import flag_modified

            from preloop.services.sensitive_data.reference import (
                strip_sealed_original,
            )

            cleaned, removed = strip_sealed_original(approval_request.tool_args)
            if removed:
                approval_request.tool_args = cleaned
                flag_modified(approval_request, "tool_args")

        overruled = (
            was_default
            and getattr(approval_request, "defaulted_at", None) is not None
            and approval_request.answered_via != "default"
        )
        if overruled:
            # The default stays on record beside the answer that replaced it,
            # and the next poll reads the new answer instead of a stored one.
            approval_request.tool_result = None
            default = question_defaults.shown_default(approval_request)
            await self._record_event(
                approval_request_id=approval_request.id,
                account_id=approval_request.account_id,
                event_type="default_overruled",
                detail=f"Overruled the default that had been applied: {default}",
                actor_id=audit_approver_id,
            )
            audit_details = {**(audit_details or {}), "overruled_default": default}
        if approval_request.status != previous_status or overruled:
            external_result = getattr(approval_request, "external_result", None)
            if isinstance(external_result, dict):
                audit_details = {
                    **(audit_details or {}),
                    "external_result": external_result,
                }
            external_reference = getattr(approval_request, "external_reference", None)
            if isinstance(external_reference, str):
                audit_details = {
                    **(audit_details or {}),
                    "external_reference": external_reference,
                }
            if tool_source := recorded_tool_source(approval_request.rule_context):
                audit_details = {**(audit_details or {}), "tool_source": tool_source}
            from preloop.services.approval_edit import shown_history

            if history := shown_history(approval_request):
                audit_details = {**(audit_details or {}), "argument_edits": history}
            from preloop.services.approval_window import (
                ASKED_LOCALLY_BY,
                asked_locally_on_expiry,
                handed_to_agent_on_expiry,
            )

            if approval_request.status == "expired" and asked_locally_on_expiry(
                approval_request.rule_context
            ):
                audit_details = {**(audit_details or {}), "asked_locally": True}
                if handed_to_agent_on_expiry(approval_request.rule_context):
                    audit_details["asked_locally_by"] = approval_request.rule_context[
                        ASKED_LOCALLY_BY
                    ]
            await self._enqueue_lifecycle(
                account_id=str(approval_request.account_id),
                approval_id=approval_request.id,
                event="denied"
                if approval_request.status == "declined"
                else approval_request.status,
                tool_name=approval_request.tool_name,
                approver_id=audit_approver_id,
                reason=audit_reason
                if audit_reason is not None
                else approval_request.approver_comment,
                execution_id=approval_request.execution_id,
                correlation_id=(
                    getattr(approval_request, "correlation_id", None)
                    or _current_correlation_id()
                ),
                extra_details=audit_details,
            )
        if (approval_request.rule_context or {}).get("registry_entry_id"):
            from preloop.models.crud.tool_registry import resolve_approval

            await self.db.run_sync(
                lambda session: resolve_approval(
                    session, request=approval_request, user_id=audit_approver_id
                )
            )
        await self.db.commit()
        self.resolved_in_this_call = update.status in self._TERMINAL_STATUSES
        await self.db.refresh(approval_request)
        await self._end_read_transaction()

        # Every resolution path in this service funnels through here, which is
        # why the resume hangs off the write rather than off approve_request:
        # console, mobile, public token, API, quorum completion, AI decision,
        # bypass auto-approve and expiry all land on the same line. A run that
        # is parked on this request is released exactly once (the claim is a
        # conditional UPDATE), so a duplicate decision is harmless.
        if str(getattr(approval_request, "status", "")) in self._TERMINAL_STATUSES:
            await self._release_parked_executions(approval_request)
            await self._end_unleased_execution(approval_request)
            if approval_request.tool_name == DESKTOP_CONTROL_TOOL:
                await self._apply_desktop_control(approval_request)
            continued = await self._continue_after_decision(approval_request)
            if (
                getattr(approval_request, "item_kind", None) is not None
                and not continued
            ):
                await self._deliver_item_answer(approval_request)

        return approval_request

    async def _continue_after_decision(self, approval_request: ApprovalRequest) -> bool:
        """Carry out what a person's decision does next. Never raises.

        The decision is committed. A request that a person approved or
        declined just now continues the work: the asker reads it, its session
        is resumed, a new one starts, or the decision is kept. Automatic
        decisions, expiry and cancellation (which is what Dismiss records)
        continue nothing.

        Args:
            approval_request: The request, already terminal.

        Returns:
            True when the continuation plan took over delivery of the answer.
        """
        import anyio

        from preloop.services import continuation

        context = continuation.person_deciding()
        if (
            context is None
            or not self.resolved_in_this_call
            or approval_request.status not in ("approved", "declined")
            or not continuation.continues(approval_request)
            # A timeout that fell due under this person's click is not theirs.
            or continuation.decided_automatically(approval_request)
        ):
            return False
        request_id, account_id = approval_request.id, approval_request.account_id
        try:
            receipt = await anyio.to_thread.run_sync(
                continuation.continue_request, request_id, account_id
            )
        except Exception:  # noqa: BLE001 - the decision itself is committed
            logger.error("Continuation of approval %s failed", request_id)
            return False
        if receipt is None:
            return False
        context.receipt = receipt
        try:
            await self.db.refresh(approval_request)
            await self._end_read_transaction()
        except Exception:  # noqa: BLE001 - the receipt is stored either way
            logger.debug("Could not re-read approval %s", request_id)
        return True

    @staticmethod
    def _item_decision_text(
        approval_request: ApprovalRequest, comment: Optional[str], *, approving: bool
    ) -> Optional[str]:
        """Record "Done" or "Skipped" for a bare decision on an act/provide item.

        Unchanged for approvals, decide items and any decision with text.
        """
        from preloop.services.human_items import item_decision_text

        return item_decision_text(approval_request, comment, approving=approving)

    @staticmethod
    def _item_decision_fields(
        approval_request: ApprovalRequest, channel: Optional[str]
    ) -> Dict[str, Any]:
        """Item columns a human decision writes (none for plain approvals).

        Records the surface on every decision path. A decision on a defaulted
        item is a correction: it must be picked up again.
        """
        from preloop.services.human_items import answered_via_for_channel

        fields: Dict[str, Any] = {}
        via = answered_via_for_channel(channel)
        if via is not None:
            fields["answered_via"] = via
        if getattr(approval_request, "defaulted_at", None) is not None:
            fields["picked_up_at"] = None
            # From here on it is a person's answer, also for the next poll.
            fields.setdefault("answered_via", "console")
            fields["auto_approved_reason"] = None
        return fields

    async def _deliver_item_answer(self, approval_request: ApprovalRequest) -> None:
        """Create the answer row a later session picks up, when one is owed.

        Never raises: the decision is committed, and an item that is not
        delivered stays visible in the "Needs you" list.
        """
        from preloop.services.human_items import deliver_answer

        try:
            await self.db.run_sync(
                lambda session: deliver_answer(session, approval_request)
            )
        except Exception:  # noqa: BLE001 - the decision itself is committed
            try:
                await self.db.rollback()
            except Exception:  # noqa: BLE001 - nothing left to undo
                pass
            logger.error(
                "Answer to item %s could not be queued for delivery",
                approval_request.id,
            )

    async def record_terminal_answer(
        self, request_id: uuid.UUID, answer: str
    ) -> tuple[bool, Optional[ApprovalRequest]]:
        """Decide an item from the CLI's terminal dialog; first answer wins.

        Runs under the same row lock as every other decision. This path does
        not apply the requester-credential rule or step-up, so it is limited
        here, in code, to ``ask_user`` items whose workflow needs exactly one
        approval. Quorum workflows never reach a decision through it.

        Args:
            request_id: The item.
            answer: The text typed into the dialog.

        Returns:
            ``(True, row)`` when this call decided the item, ``(False, row)``
            when someone else already had (or the row is not eligible), and
            ``(False, None)`` when the row does not exist.
        """
        approval_request = await self.get_approval_request_for_update(request_id)
        if approval_request is None:
            return False, None
        workflow = approval_request.approval_workflow
        required = workflow.approvals_required if workflow else 1
        if (
            approval_request.tool_name != "ask_user"
            or getattr(approval_request, "item_kind", None) is None
            or required != 1
            or approval_request.status != "pending"
        ):
            await self.db.rollback()
            return False, approval_request
        overdue = await self.expire_if_overdue(approval_request)
        if overdue is not None:
            return False, overdue
        await self._record_event(
            approval_request_id=request_id,
            account_id=approval_request.account_id,
            event_type="vote_received",
            detail="Answered in the terminal dialog (unverified)",
            comment=answer,
        )
        await self._record_event(
            approval_request_id=request_id,
            account_id=approval_request.account_id,
            event_type="approval_complete",
            detail="Approval request approved",
        )
        updated = await self.update_approval_request(
            request_id,
            ApprovalRequestUpdate(
                status="approved",
                approver_comment=answer,
                answered_via="terminal",
                resolved_at=datetime.utcnow(),
            ),
        )
        if updated:
            await self._broadcast_approval_update(updated, "approved")
        return True, updated

    async def apply_item_default(
        self, request_id: uuid.UUID
    ) -> Optional[ApprovalRequest]:
        """Apply a due decide item's declared default under the row lock.

        The caller checked that the default is permitted. Returns the
        defaulted row, or None when the item was no longer pending, or when
        a default cannot answer it (a quorum workflow or a form question).
        """
        approval_request = await self.get_approval_request_for_update(request_id)
        if approval_request is None or approval_request.status != "pending":
            await self.db.rollback()
            return None
        from preloop.services.human_items import default_applicable

        default = (approval_request.tool_args or {}).get("default_option")
        if not default or not default_applicable(approval_request):
            await self.db.rollback()
            return None
        now = datetime.utcnow()
        await self._record_event(
            approval_request_id=request_id,
            account_id=approval_request.account_id,
            event_type="approval_complete",
            detail=(
                question_defaults.DEFAULT_APPLIED
                if question_defaults.has_timeout_default(approval_request)
                else "Declared default applied at the due date"
            ),
            comment=str(default),
        )
        updated = await self.update_approval_request(
            request_id,
            ApprovalRequestUpdate(
                status="approved",
                approver_comment=str(default),
                answered_via="default",
                defaulted_at=now,
                resolved_at=now,
                auto_approved_reason=AutoApprovedReason.QUESTION_DEFAULT,
            ),
            audit_reason=f"{question_defaults.DEFAULT_APPLIED}: "
            f"{question_defaults.shown_default(approval_request)}",
            audit_details={
                "auto_approved_reason": AutoApprovedReason.QUESTION_DEFAULT,
                "answered_via": "default",
            },
        )
        if updated:
            await self._broadcast_approval_update(updated, "approved")
        return updated

    async def _apply_desktop_control(self, approval_request: ApprovalRequest) -> None:
        """Grant or refuse the desktop control this request was raised for.

        Runs after the decision is committed, from every resolution path.
        A failure is logged: the view then stays view only, which is the
        safe side.
        """
        from preloop.api.endpoints.desktop import apply_control_decision

        try:
            await apply_control_decision(
                approval_id=str(approval_request.id),
                account_id=str(approval_request.account_id),
            )
        except Exception:  # noqa: BLE001 - the decision itself is committed
            logger.error(
                "Desktop control decision %s could not be applied", approval_request.id
            )

    async def _enqueue_lifecycle(self, **fields: Any) -> None:
        """Flush the lifecycle intent in this session; never commit or detach it."""
        if outbox_enabled():
            try:
                await self.db.run_sync(
                    lambda db: _log_approval_lifecycle_async(db=db, **fields)
                )
            except Exception:
                await self.db.rollback()
                raise
        else:
            _log_approval_lifecycle_async(**fields)

    async def _release_parked_executions(
        self, approval_request: ApprovalRequest
    ) -> None:
        """Resume any flow execution parked on a now-decided request.

        Awaited rather than fired and forgotten: a decision that does not
        restart the run is exactly the failure this whole change exists to
        remove. Never raises, and the park sweep retries what fails here.
        Lookup is by ``park_request_id`` (the approval request id), not by
        ``ApprovalRequest.execution_id``, which is a different optional field
        and is not what the parked row is keyed on.
        """
        try:
            from preloop.services.approval_park import resume_parked_executions

            started = await resume_parked_executions(approval_request.id)
        except Exception:
            logger.error(
                "Could not resume executions parked on approval %s", approval_request.id
            )
            return
        if started:
            logger.info(
                "Approval %s released parked executions: %s",
                approval_request.id,
                ", ".join(started),
            )

    async def _end_unleased_execution(self, approval_request: ApprovalRequest) -> None:
        """End a run that waited for a runner owner who dismissed the question.

        The runner's poll ends it as well. Never raises for the same reason.
        """
        if approval_request.tool_name != "owner_consent" or not is_dismissed(
            approval_request
        ):
            return
        from preloop.services.approval_park import cancel_unleased_execution

        try:
            await cancel_unleased_execution(approval_request.id)
        except Exception:
            logger.error(
                "Could not end the run that waited on approval %s", approval_request.id
            )

    async def _record_event(
        self,
        approval_request_id: uuid.UUID,
        account_id: uuid.UUID,
        event_type: str,
        detail: str,
        comment: Optional[str] = None,
        actor_id: Optional[uuid.UUID] = None,
    ) -> None:
        """Record an event in the approval event log for async polling."""
        try:
            from preloop.models.models.approval_event import ApprovalEvent

            event = ApprovalEvent(
                approval_request_id=approval_request_id,
                account_id=account_id,
                event_type=event_type,
                detail=detail,
                comment=comment,
                actor_id=actor_id,
            )
            self.db.add(event)
            await self.db.flush()
        except Exception as e:
            logger.warning(f"Failed to record approval event: {type(e).__name__}")

    _TERMINAL_STATUSES = frozenset({"approved", "declined", "cancelled", "expired"})

    @staticmethod
    def _channel_suffix(channel: Optional[str]) -> str:
        """Render the decision channel as an event-detail suffix."""
        return f" via {channel}" if channel else ""

    async def _approvals_frozen(
        self, account_id: uuid.UUID | str, expires_at: Optional[datetime] = None
    ) -> bool:
        """Preserve pending decisions on lookup failure; never revive stale ones."""
        from preloop.models.crud import crud_account_halt

        try:
            return await self.db.run_sync(
                lambda db: crud_account_halt.approval_frozen(db, account_id, expires_at)
            )
        except Exception:
            logger.error(
                "Unable to verify approval freeze; preserving pending decision"
            )
            return True

    async def _reject_if_not_actionable(
        self, approval_request: ApprovalRequest
    ) -> Optional[ApprovalRequest]:
        """Return the request if it can no longer be decided, else None.

        Must be called while holding the row lock. Guards approve/decline
        against two hazards the ``FOR UPDATE`` lock alone does not cover:

        * Double-decide (TOCTOU): the request was already resolved by a
          concurrent caller; re-deciding would flip a settled outcome (e.g.
          an already-approved-and-executed request being declined).
        * Stale approval: the request's deadline has passed. A caller that
          already timed out must not be able to approve it later via its
          token. Transition it to ``expired`` and return it.

        Kill-switch freeze (#157): while the account halts tools, a
        past-deadline pending request is frozen instead of expired, so a
        human decision made during the incident still lands.
        """
        from preloop.services.human_items import is_overrulable_default

        if is_overrulable_default(approval_request):
            # A default the platform applied stays answerable for a week: a
            # person's later answer replaces it (delivered as a correction).
            return None
        was_pending = approval_request.status == "pending"
        if approval_request.status in self._TERMINAL_STATUSES:
            logger.info(
                "Approval request %s already %s; ignoring further decision",
                approval_request.id,
                approval_request.status,
            )
            return approval_request
        resolved = await self.expire_if_overdue(approval_request)
        if (
            was_pending
            and resolved is not None
            and is_overrulable_default(resolved)
            and question_defaults.has_timeout_default(resolved)
        ):
            # This person answered after the deadline but before the sweep.
            # The default stands on record, and their answer overrules it.
            locked = await self.get_approval_request_for_update(resolved.id)
            if locked is not None and is_overrulable_default(locked):
                return None
        return resolved

    async def expire_if_overdue(
        self, approval_request: ApprovalRequest
    ) -> Optional[ApprovalRequest]:
        """Resolve an overdue request while holding the account and row locks."""
        from preloop.services.approval_window import (
            can_approve_on_timeout,
            expiry_detail,
        )

        if (
            approval_request.expires_at
            and datetime.utcnow() >= approval_request.expires_at
        ):
            if await self._approvals_frozen(
                approval_request.account_id, approval_request.expires_at
            ):
                logger.info(
                    "Approval request %s is past expiry but frozen by the "
                    "account kill switch; keeping it pending",
                    approval_request.id,
                )
                return None
            if question_defaults.has_timeout_default(approval_request):
                defaulted = await self._apply_timeout_default(approval_request)
                if defaulted is not None:
                    return defaulted
            elif (
                getattr(approval_request, "timeout_decision", None) == "approve"
                and can_approve_on_timeout(
                    approval_request.approval_workflow,
                    approval_request.tool_name,
                    (
                        approval_request.expires_at - approval_request.requested_at
                    ).total_seconds(),
                )
                and not approval_request.responses
                and not (approval_request.rule_context or {}).get("caller_stopped_at")
                # Nobody waits: the next identical call asks a person again.
                and not (approval_request.rule_context or {}).get("caller_left_at")
                and not await self._approvals_frozen(approval_request.account_id)
            ):
                return await self._auto_approve_without_review(
                    approval_request,
                    reason_code=AutoApprovedReason.TIMEOUT,
                    reason="Automatically approved at timeout because nobody responded",
                )
            logger.info(
                "Approval request %s is past expiry; marking expired",
                approval_request.id,
            )
            overdue_detail = "Expired: no response within the approval window"
            detail = expiry_detail(approval_request.rule_context, overdue_detail)
            # Timeline entry is flushed first so the status update's commit
            # below persists both atomically.
            await self._record_event(
                approval_request_id=approval_request.id,
                account_id=approval_request.account_id,
                event_type="expired",
                detail=detail,
            )
            update = ApprovalRequestUpdate(
                status="expired", resolved_at=datetime.utcnow()
            )
            if detail != overdue_detail:
                update.approver_comment = detail
            expired = await self.update_approval_request(
                approval_request.id,
                update,
                audit_reason="Request timed out without response",
            )
            if (
                expired is not None
                and getattr(expired, "timeout_decision", None) == "approve"
            ):
                await self._broadcast_approval_update(expired, "expired")
            return expired or approval_request
        return None

    async def _apply_timeout_default(
        self, approval_request: ApprovalRequest
    ) -> Optional[ApprovalRequest]:
        """End an unanswered question with its default, if that is still allowed.

        The caller holds the row lock and checked the deadline and the freeze.
        The setting is read again: a person who switched it off in the
        meantime wins over the question that is already open.

        Args:
            approval_request: The overdue, pending question.

        Returns:
            The answered row, or None when the question expires instead.
        """
        from preloop.models.crud import crud_account

        context = approval_request.rule_context or {}
        account_id = approval_request.account_id
        account = await self.db.run_sync(lambda db: crud_account.get(db, id=account_id))
        if (
            approval_request.responses
            or question_defaults.refusal(
                approval_request.approval_workflow,
                account=account,
                seconds=(
                    approval_request.expires_at - approval_request.requested_at
                ).total_seconds(),
                source=context.get("source"),
            )
            is not None
            or await self._approvals_frozen(account_id)
        ):
            return None
        updated = await self.apply_item_default(approval_request.id)
        if updated is None:
            return None
        try:
            told = await self.db.run_sync(
                lambda db: question_defaults.tell_session(db, updated)
            )
            if told:
                await self.db.commit()
                await self.db.refresh(updated)
            await self._end_read_transaction()
        except Exception as error:  # noqa: BLE001 - the answer is committed
            await self.db.rollback()
            logger.error(
                "Could not tell a session about an applied default: %s",
                type(error).__name__,
            )
        return updated

    async def _require_consent_owner(
        self, approval_request: ApprovalRequest, user_id: Optional[uuid.UUID]
    ) -> bool:
        """Enforce private bindings and report whether owner consent applies."""
        from fastapi import HTTPException
        from preloop.models.crud.owner_consent import get_by_approval_async

        if approval_request.tool_name == "send_note":
            workflow = approval_request.approval_workflow
            bound_user = (
                (workflow.approval_config or {}).get("note_caller_user_id")
                if workflow is not None
                else None
            )
            if bound_user and (user_id is None or str(user_id) != str(bound_user)):
                raise HTTPException(
                    status_code=403,
                    detail="Only the sending agent's human can decide this note",
                )
        consent = await get_by_approval_async(self.db, approval_request.id)
        if consent is None and approval_request.tool_name != "owner_consent":
            return False
        if (
            consent is None
            or user_id is None
            or str(user_id) != str(consent.owner_user_id)
        ):
            raise HTTPException(
                status_code=403, detail="Only the owner can decide this request"
            )
        return True

    async def _require_decision_route(
        self,
        approval_request: ApprovalRequest,
        user_id: uuid.UUID | None,
        *,
        approving: bool,
    ) -> None:
        """Authorize a vote after locking the request and before any effects."""
        from fastapi import HTTPException
        from preloop.models.crud import crud_account
        from preloop.utils.permissions import user_holds_permission

        note = (getattr(approval_request, "rule_context", None) or {}).get(
            "connection_note_review"
        ) is True
        if note and (
            user_id is None or self.note_voter != (approval_request.id, user_id)
        ):
            raise HTTPException(
                403,
                "Review this note in linked chat or a signed-in console session.",
            )
        owner_consent = await self._require_consent_owner(approval_request, user_id)
        if approving:
            await self._require_desktop_control_approver(approval_request, user_id)
        if self._token_bearer_id and user_id and self._token_bearer_id != user_id:
            raise HTTPException(403, "The credential does not match the recipient")
        voter_id = user_id or self._token_bearer_id
        if voter_id is None:
            # A request-specific link delegates one anonymous decision. Private
            # consent and desktop control have already applied their own rules.
            return

        def check(db: Session) -> None:
            user = crud_approval_request.active_voter(
                db, account_id=approval_request.account_id, user_id=voter_id
            )
            if user is None:
                raise HTTPException(403, "An active account member is required")
            if note:
                from preloop.services.connection_note import permitted_account

                if permitted_account(db, user, "manage_tools") is None:
                    raise HTTPException(
                        403, "Reviewing this note requires manage_tools."
                    )
            if owner_consent:
                # The immutable owner binding grants only this private decision.
                return
            if not user.is_superuser and not user_holds_permission(
                db, user, "decide_approvals"
            ):
                account = crud_account.get(db, id=user.account_id)
                if account is None or account.primary_user_id != user.id:
                    raise HTTPException(403, "Approval permission required")
            if approval_request.tool_name == DESKTOP_CONTROL_TOOL:
                # Desktop approval uses the view binding above. Any decider
                # can refuse control, regardless of the default workflow.
                return
            if not crud_approval_request.workflow_routes_to(
                db, approval_request, user, for_vote=True
            ):
                raise HTTPException(403, "Only routed approvers can decide")

        await self.db.run_sync(check)

    async def _require_desktop_control_approver(
        self, approval_request: ApprovalRequest, user_id: Optional[uuid.UUID]
    ) -> None:
        """Desktop control needs a named human other than the requester (#1567).

        The request only exists when the account has another admin, so a
        token, AI or bypass approval and the requester's own vote are refused.
        Declining stays open to every decider.
        """
        if approval_request.tool_name != DESKTOP_CONTROL_TOOL:
            return
        from fastapi import HTTPException

        from preloop.models.crud import crud_desktop, crud_user
        from preloop.utils.permissions import user_holds_permission

        def eligible(db: Any) -> bool:
            view = crud_desktop.control_approval_view(db, approval_request)
            if view is None or user_id is None or view.user_id == user_id:
                return False
            user = crud_user.get(
                db, id=user_id, account_id=str(approval_request.account_id)
            )
            return bool(
                user is not None
                and user.is_active
                and user_holds_permission(db, user, "decide_approvals")
            )

        if not await self.db.run_sync(eligible):
            raise HTTPException(
                status_code=403,
                detail="Desktop control must be approved by another admin",
            )

    async def _external_decision_fields(
        self, approval_request: ApprovalRequest, result: Any
    ) -> Dict[str, Any]:
        """Validate and redact external references before either durable write."""
        if result is None:
            return {}
        from fastapi import HTTPException
        from preloop.models.schemas.external_approval import ExternalApprovalResult
        from preloop.services.sensitive_data.storage import (
            StorageScope,
            apply_storage_redaction,
        )
        from preloop.utils.redaction import redact_dict

        parsed = ExternalApprovalResult.model_validate(result)
        expected = getattr(approval_request, "external_reference", None)
        if isinstance(expected, str) and parsed.external_reference != expected:
            raise HTTPException(
                status_code=422, detail="External reference does not match this request"
            )
        data = parsed.model_dump(exclude_none=True)
        # Unlike the legacy best-effort storage helper, a redaction failure
        # rejects this decision: external fields must never fall back to raw data.
        stored = await asyncio.to_thread(
            apply_storage_redaction,
            str(approval_request.account_id),
            redact_dict(data),
            scope=StorageScope(
                target="tool.args",
                tool_name=approval_request.tool_name,
                server_name=getattr(approval_request, "server_name", None),
                managed_agent_id=str(approval_request.managed_agent_id)
                if approval_request.managed_agent_id
                else None,
            ),
        )
        return {"external_result": stored}

    async def _guard_vote(
        self,
        request: ApprovalRequest,
        user_id: uuid.UUID | None,
        *,
        approving: bool,
        editing: bool = False,
    ) -> ApprovalRequest | None:
        """Authorize under lock and release read locks on a no-op decision.

        A person who voted already can still correct the arguments: the votes
        start again with theirs.
        """
        await self._require_decision_route(request, user_id, approving=approving)
        guarded = await self._reject_if_not_actionable(request)
        if guarded is not None:
            await self._end_read_transaction()
            return guarded

        # A link contributes at most one anonymous vote across both actions.
        voter = str(user_id) if user_id else "anonymous"
        if not editing and any(
            r.get("user_id") == voter for r in request.responses or []
        ):
            logger.info("Ignoring repeated vote on approval %s", request.id)
            await self._end_read_transaction()
            return request
        if (request.rule_context or {}).get("agent_plan"):
            from fastapi import HTTPException
            from preloop.services.plan_workflows import check_vote

            identity = self.plan_voter
            if not user_id or not identity or identity[:2] != (request.id, user_id):
                raise HTTPException(403, "Use your signed-in console session.")
            await self.db.run_sync(
                lambda db: check_vote(
                    db, request, identity[1], identity[2], approving=approving
                )
            )

        return None

    async def approve_request(
        self,
        request_id: uuid.UUID,
        comment: Optional[str] = None,
        user_id: Optional[uuid.UUID] = None,
        channel: Optional[str] = None,
        structured_answer: Optional[dict] = None,
        result: Optional[Dict[str, Any]] = None,
        scope: str = "once",
        arguments_version: Optional[int] = None,
        edited_arguments: Optional[Dict[str, Any]] = None,
        removed_arguments: Optional[List[str]] = None,
    ) -> Optional[ApprovalRequest]:
        """Approve a request as a person, and continue the work it held up.

        See :meth:`_approve_request` for the decision itself. Only this entry
        point and :meth:`decline_request` are a person's decision; what such a
        decision does next is in ``services/continuation.py``.
        """
        from preloop.services.continuation import PersonDecides

        with PersonDecides(user_id):
            return await self._approve_request(
                request_id,
                comment,
                user_id=user_id,
                channel=channel,
                structured_answer=structured_answer,
                result=result,
                scope=scope,
                arguments_version=arguments_version,
                edited_arguments=edited_arguments,
                removed_arguments=removed_arguments,
            )

    async def _prepare_edit(
        self,
        request_id: uuid.UUID,
        user_id: Optional[uuid.UUID],
        *,
        version: Optional[int],
        changes: Dict[str, Any],
        removed: List[str],
    ) -> Any:
        """Check a correction before the vote takes its lock.

        The right to decide comes first, so nobody else reads a rule here.

        Args:
            request_id: Approval request ID.
            user_id: The person who corrects the call.
            version: The version of the arguments they saw.
            changes: New values by argument name.
            removed: Arguments to leave out.

        Returns:
            The checked correction, or None when it changes nothing or the
            request does not exist.

        Raises:
            EditRefusedError: The correction cannot be applied.
        """
        from preloop.services.approval_edit import EditRefusedError, prepare

        if user_id is None:
            raise EditRefusedError(
                "Sign in to change the arguments of a request.", status=403
            )
        if version is None:
            raise EditRefusedError(
                "Send arguments_version: the version of the arguments you changed."
            )
        request = await self.get_approval_request(request_id)
        if request is None:
            return None
        try:
            await self._require_decision_route(request, user_id, approving=True)
        finally:
            await self._end_read_transaction()
        request = await self.get_approval_request(request_id)
        if request is None:
            return None
        current = request

        async def stored(tool_args: Dict[str, Any]) -> Dict[str, Any]:
            return await self._storage_redacted_tool_args(
                current.account_id,
                tool_name=current.tool_name,
                tool_args=tool_args,
                managed_agent_id=current.managed_agent_id,
                server_name=current.server_name,
            )

        try:
            return await prepare(
                self.db,
                request,
                version=version,
                changes=changes,
                removed=removed,
                stored=stored,
            )
        finally:
            await self._end_read_transaction()

    async def _apply_edit(
        self,
        request: ApprovalRequest,
        prepared: Any,
        *,
        user_id: uuid.UUID,
        channel: Optional[str],
    ) -> None:
        """Write a checked correction on the locked row, with its history."""
        from preloop.services.approval_edit import apply, shown_history
        from preloop.services.approval_outcome import approval_user_label
        from preloop.utils.visible_text import visible_text

        who = await self.db.run_sync(
            lambda db: approval_user_label(db, str(request.account_id), user_id)
        )
        apply(request, prepared, user_id=user_id, user_name=who, channel=channel)
        names = ", ".join(visible_text(change["name"]) for change in prepared.changes)
        await self.db.flush()
        await self._record_event(
            approval_request_id=request.id,
            account_id=request.account_id,
            event_type="arguments_edited",
            detail=(
                f"Arguments changed by {who}: {names}"
                + self._channel_suffix(channel)
                + (
                    ". The changed call needs other approvers"
                    if prepared.moved_to is not None
                    else ""
                )
            ),
            actor_id=user_id,
        )
        await self._enqueue_lifecycle(
            account_id=str(request.account_id),
            approval_id=request.id,
            event="arguments_edited",
            tool_name=request.tool_name,
            approver_id=user_id,
            execution_id=request.execution_id,
            correlation_id=(
                getattr(request, "correlation_id", None) or _current_correlation_id()
            ),
            extra_details={"argument_edit": shown_history(request)[-1]},
        )

    async def _ask_about_edit(
        self, request: ApprovalRequest, *, editor_id: uuid.UUID
    ) -> None:
        """Tell the approvers who decide next that the arguments changed."""
        from preloop.models.crud.approval_workflow import get_approval_workflow_async

        workflow = await get_approval_workflow_async(
            self.db,
            workflow_id=request.approval_workflow_id,
            account_id=str(request.account_id),
        )
        if workflow is None:
            return
        try:
            approvers = await self._get_all_approver_user_ids(workflow)
            await self.send_notifications(
                request,
                workflow,
                recipient_user_ids=[uid for uid in approvers if uid != editor_id],
                asked_again=True,
            )
        except Exception as exc:  # noqa: BLE001 - the correction is committed
            logger.error(
                "Could not notify about changed arguments: %s", type(exc).__name__
            )

    async def _approve_request(
        self,
        request_id: uuid.UUID,
        comment: Optional[str] = None,
        user_id: Optional[uuid.UUID] = None,
        channel: Optional[str] = None,
        structured_answer: Optional[dict] = None,
        result: Optional[Dict[str, Any]] = None,
        scope: str = "once",
        arguments_version: Optional[int] = None,
        edited_arguments: Optional[Dict[str, Any]] = None,
        removed_arguments: Optional[List[str]] = None,
    ) -> Optional[ApprovalRequest]:
        """Approve an approval request.

        If quorum (approvals_required > 1) is configured, this records an approval vote
        and only resolves the request when quorum is met.

        Uses row-level locking (SELECT ... FOR UPDATE) to prevent concurrent
        vote updates from overwriting each other.

        Args:
            request_id: Approval request ID
            comment: Optional comment from approver
            user_id: ID of the user approving (for quorum tracking)
            channel: Surface the decision came through (console, token link,
                mobile, mcp). Recorded on the timeline for audit; None keeps
                the channel out of the event detail.
            structured_answer: The validated form answer for a request that
                carried an input_schema. Stored as data next to the comment,
                which stays the sentence a human reads on the timeline.
            result: Optional external result fields.
            scope: ``once``, ``session`` or ``always``. Stored on the
                request so the agent's hook reads it with the decision.
            arguments_version: The version of the arguments the person saw.
            edited_arguments: New values for some of the arguments, approved
                with this vote. Needs ``arguments_version``.
            removed_arguments: Arguments to leave out of the call.

        Returns:
            Updated approval request or None if not found. A corrected call
            that needs other approvers comes back pending, without this vote.

        Raises:
            EditRefusedError: The correction cannot be applied, or somebody
                changed the arguments first. Nothing was decided.
        """
        from preloop.services.approval_edit import (
            EditRefusedError,
            is_edited,
            stale_message,
            version_conflict,
        )

        self.resolved_in_this_call = False
        prepared = None
        if edited_arguments or removed_arguments:
            prepared = await self._prepare_edit(
                request_id,
                user_id,
                version=arguments_version,
                changes=dict(edited_arguments or {}),
                removed=list(removed_arguments or []),
            )
        approval_request = await self.get_approval_request_for_update(request_id)
        if not approval_request:
            return None

        guarded = await self._guard_vote(
            approval_request,
            user_id,
            approving=True,
            **({"editing": True} if prepared is not None else {}),
        )
        if guarded is not None:
            if prepared is not None:
                raise EditRefusedError(
                    f"This request is already {guarded.status}. Your changes "
                    "were not sent.",
                    status=409,
                    code="already_decided",
                )
            return guarded
        if prepared is not None:
            if prepared.version != approval_request.arguments_version:
                message = stale_message(approval_request)
                await self._end_read_transaction()
                raise EditRefusedError(message, status=409, code="arguments_changed")
        elif conflict := version_conflict(
            approval_request,
            arguments_version,
            str(user_id) if user_id else "anonymous",
            approving=True,
        ):
            await self.db.commit()
            raise EditRefusedError(conflict, status=409, code="arguments_changed")
        if scope != "once" and (prepared is not None or is_edited(approval_request)):
            await self._end_read_transaction()
            raise EditRefusedError(
                "A call with changed arguments is approved once. It cannot stand "
                "for later calls.",
                status=400,
                code="scope_not_offered",
            )

        if (approval_request.rule_context or {}).get("connection_note_review") is True:
            from fastapi import HTTPException

            if prepared is not None or scope != "once" or result is not None:
                raise HTTPException(422, "Approve only the exact note shown, once.")
        if (approval_request.rule_context or {}).get("agent_plan"):
            from fastapi import HTTPException

            if scope != "once" or result is not None or structured_answer is not None:
                raise HTTPException(422, "Approve only this list.")
            if (
                approval_request.approval_workflow.require_reason
                and not (comment or "").strip()
            ):
                raise HTTPException(422, "Give a reason for this approval.")
        if prepared is not None and user_id is not None:
            await self._apply_edit(
                approval_request, prepared, user_id=user_id, channel=channel
            )
            if prepared.moved_to is not None:
                # The rules ask other people about the corrected call, so this
                # person's approval is no vote on it.
                await self._wake_chat_copies(approval_request)
                await self.db.commit()
                await self.db.refresh(approval_request)
                await self._broadcast_approval_update(
                    approval_request, "updated", webhook=False
                )
                await self._ask_about_edit(approval_request, editor_id=user_id)
                return approval_request
        comment = self._item_decision_text(approval_request, comment, approving=True)
        result_fields = await self._external_decision_fields(approval_request, result)
        approval_workflow = approval_request.approval_workflow
        approvals_required = (
            approval_workflow.approvals_required if approval_workflow else 1
        )
        accepted_at = datetime.now(UTC)
        if user_id is None and approvals_required == 1:
            # Immediate resolution for single-approval workflows
            await self._record_event(
                approval_request_id=request_id,
                account_id=approval_request.account_id,
                event_type="vote_received",
                detail=(
                    "Approval vote received (token-based)"
                    + self._channel_suffix(channel)
                ),
                comment=comment,
            )
            await self._record_event(
                approval_request_id=request_id,
                account_id=approval_request.account_id,
                event_type="approval_complete",
                detail="Approval request approved",
            )
            update = ApprovalRequestUpdate(
                **self._item_decision_fields(approval_request, channel),
                status="approved",
                approver_comment=comment,
                **result_fields,
                structured_answer=structured_answer,
                resolved_at=datetime.utcnow(),
                approval_scope=scope,
            )
            crud_work_case.record_decision_evidence(
                approval_request,
                actor_id=None,
                decision="approved",
                channel=channel,
                at=accepted_at,
                status="approved",
            )
            updated_request = await self.update_approval_request(request_id, update)
            if updated_request:
                await self._broadcast_approval_update(updated_request, "approved")
            return updated_request

        responses = list(approval_request.responses or [])
        responses.append(
            {
                "user_id": str(user_id) if user_id else "anonymous",
                "decision": "approved",
                "comment": comment,
                "timestamp": accepted_at.replace(tzinfo=None).isoformat(),
            }
        )

        # Count approvals
        approval_count = sum(1 for r in responses if r.get("decision") == "approved")

        # Record vote event
        from preloop.services.approval_outcome import approval_user_label

        voter_display = await self.db.run_sync(
            lambda db: approval_user_label(
                db, str(approval_request.account_id), user_id
            )
        )
        await self._record_event(
            approval_request_id=request_id,
            account_id=approval_request.account_id,
            event_type="vote_received",
            detail=(
                f"Approved by {voter_display} "
                f"({approval_count}/{approvals_required})"
                + self._channel_suffix(channel)
            ),
            comment=comment,
            actor_id=user_id,
        )

        # Check if quorum is met
        resolves = approval_count >= approvals_required
        approval_request.responses = responses
        crud_work_case.record_decision_evidence(
            approval_request,
            actor_id=user_id,
            decision="approved",
            channel=channel,
            at=accepted_at,
            status="approved" if resolves else "pending",
        )
        if (approval_request.rule_context or {}).get("agent_plan"):
            from preloop.services.plan_workflows import seal_votes

            if not self.plan_voter:
                raise ValueError("Missing authenticated voter")
            seal_votes(approval_request, self.plan_voter[2])
        if resolves:
            if (approval_request.rule_context or {}).get(
                "connection_note_review"
            ) is True:
                from preloop.services.connection_note_tools import apply_approved_note

                approval_request.tool_result = await apply_approved_note(
                    self.db, approval_request
                )
            # Quorum met - resolve as approved
            update = ApprovalRequestUpdate(
                **self._item_decision_fields(approval_request, channel),
                status="approved",
                approver_comment=comment,
                **result_fields,
                structured_answer=structured_answer,
                resolved_at=datetime.utcnow(),
                approval_scope=scope,
            )

            await self._record_event(
                approval_request_id=request_id,
                account_id=approval_request.account_id,
                event_type="approval_complete",
                detail=f"Approval request approved (quorum {approval_count}/{approvals_required} met)",
            )

            updated_request = await self.update_approval_request(
                request_id,
                update,
                audit_approver_id=user_id,
                audit_details={
                    "approval_count": approval_count,
                    "approvals_required": approvals_required,
                },
            )
            if updated_request:
                await self._broadcast_approval_update(updated_request, "approved")
            return updated_request
        else:
            # Quorum not met yet - just record the vote and broadcast progress
            if result_fields:
                from preloop.models.crud import external_approval as handoff_crud

                await self.db.run_sync(
                    lambda db: handoff_crud.update_fields(
                        db, approval_request, result_fields
                    )
                )
            await self._wake_chat_copies(approval_request)
            await self.db.commit()
            await self.db.refresh(approval_request)

            # Broadcast vote received event (not full approval yet)
            await self._broadcast_approval_update(
                approval_request,
                "vote_received",
                extra_data={
                    "approval_count": approval_count,
                    "approvals_required": approvals_required,
                },
            )

            if prepared is not None and user_id is not None:
                await self._ask_about_edit(approval_request, editor_id=user_id)

            logger.info(
                f"Approval vote recorded for {request_id}: {approval_count}/{approvals_required}"
            )
            return approval_request

    async def decline_request(
        self,
        request_id: uuid.UUID,
        comment: Optional[str] = None,
        user_id: Optional[uuid.UUID] = None,
        channel: Optional[str] = None,
        result: Optional[Dict[str, Any]] = None,
    ) -> Optional[ApprovalRequest]:
        """Decline a request as a person, and continue the work it held up.

        A decline is an answer: the agent receives it, exactly as an
        approval. See :meth:`_decline_request` for the decision itself.
        """
        from preloop.services.continuation import PersonDecides

        with PersonDecides(user_id):
            return await self._decline_request(
                request_id, comment, user_id=user_id, channel=channel, result=result
            )

    async def _decline_request(
        self,
        request_id: uuid.UUID,
        comment: Optional[str] = None,
        user_id: Optional[uuid.UUID] = None,
        channel: Optional[str] = None,
        result: Optional[Dict[str, Any]] = None,
    ) -> Optional[ApprovalRequest]:
        """Decline an approval request.

        With quorum, a decline is recorded as a vote. The request is declined when:
        - All potential approvers have voted and quorum cannot be reached, OR
        - The number of declines makes it impossible to reach quorum

        Uses row-level locking (SELECT ... FOR UPDATE) to prevent concurrent
        vote updates from overwriting each other.

        Args:
            request_id: Approval request ID
            comment: Optional comment from approver
            user_id: ID of the user declining (for quorum tracking)
            channel: Surface the decision came through (console, token link,
                mobile, mcp). Recorded on the timeline for audit; None keeps
                the channel out of the event detail.

        Returns:
            Updated approval request or None if not found
        """
        self.resolved_in_this_call = False
        approval_request = await self.get_approval_request_for_update(request_id)
        if not approval_request:
            return None

        guarded = await self._guard_vote(approval_request, user_id, approving=False)
        if guarded is not None:
            return guarded

        comment = self._item_decision_text(approval_request, comment, approving=False)
        result_fields = await self._external_decision_fields(approval_request, result)
        approval_workflow = approval_request.approval_workflow
        approvals_required = (
            approval_workflow.approvals_required if approval_workflow else 1
        )
        accepted_at = datetime.now(UTC)
        if user_id is None and approvals_required == 1:
            # Immediate resolution for single-approval workflows
            await self._record_event(
                approval_request_id=request_id,
                account_id=approval_request.account_id,
                event_type="vote_received",
                detail=(
                    "Decline vote received (token-based)"
                    + self._channel_suffix(channel)
                ),
                comment=comment,
            )
            await self._record_event(
                approval_request_id=request_id,
                account_id=approval_request.account_id,
                event_type="approval_complete",
                detail="Approval request declined",
            )
            update = ApprovalRequestUpdate(
                **self._item_decision_fields(approval_request, channel),
                status="declined",
                approver_comment=comment,
                **result_fields,
                resolved_at=datetime.utcnow(),
            )
            crud_work_case.record_decision_evidence(
                approval_request,
                actor_id=None,
                decision="declined",
                channel=channel,
                at=accepted_at,
                status="declined",
            )
            updated_request = await self.update_approval_request(request_id, update)
            if updated_request:
                await self._broadcast_approval_update(updated_request, "declined")
            return updated_request

        responses = list(approval_request.responses or [])
        responses.append(
            {
                "user_id": str(user_id) if user_id else "anonymous",
                "decision": "declined",
                "comment": comment,
                "timestamp": accepted_at.replace(tzinfo=None).isoformat(),
            }
        )

        # Count votes
        approval_count = sum(1 for r in responses if r.get("decision") == "approved")
        decline_count = sum(1 for r in responses if r.get("decision") == "declined")

        # Record decline vote event
        from preloop.services.approval_outcome import approval_user_label

        voter_display = await self.db.run_sync(
            lambda db: approval_user_label(
                db, str(approval_request.account_id), user_id
            )
        )
        await self._record_event(
            approval_request_id=request_id,
            account_id=approval_request.account_id,
            event_type="vote_received",
            detail=(
                f"Declined by {voter_display} ({decline_count} decline(s))"
                + self._channel_suffix(channel)
            ),
            comment=comment,
            actor_id=user_id,
        )

        # Get actual total approvers count (only reliable for direct user approvers)
        total_approvers, is_exact = self._count_total_approvers(approval_workflow)

        # Determine if we should resolve as declined
        should_decline = False
        remaining_voters = 0

        if is_exact:
            remaining_voters = total_approvers - len(responses)
            # Check if quorum is still possible
            can_reach_quorum = (approval_count + remaining_voters) >= approvals_required
            all_voted = len(responses) >= total_approvers
            should_decline = not can_reach_quorum or (
                all_voted and approval_count < approvals_required
            )
        else:
            # When we can't get an exact count (teams involved), use simpler rules:
            # 1. If approvals_required == 1, any decline resolves immediately
            # 2. For higher quorum, decline if decline_count >= approvals_required
            #    (meaning enough people have explicitly declined to block approval)
            if approvals_required == 1:
                should_decline = decline_count >= 1
            else:
                # If as many people have declined as required for approval,
                # it's a clear signal the request should be declined
                should_decline = decline_count >= approvals_required

        timeout_veto = getattr(approval_request, "timeout_decision", None) == "approve"
        single_decline = getattr(approval_workflow, "close_on_decline", False) is True
        resolves = should_decline or timeout_veto or single_decline
        approval_request.responses = responses
        crud_work_case.record_decision_evidence(
            approval_request,
            actor_id=user_id,
            decision="declined",
            channel=channel,
            at=accepted_at,
            status="declined" if resolves else "pending",
        )
        if resolves:
            update = ApprovalRequestUpdate(
                **self._item_decision_fields(approval_request, channel),
                status="declined",
                approver_comment=comment,
                **result_fields,
                resolved_at=datetime.utcnow(),
            )

            await self._record_event(
                approval_request_id=request_id,
                account_id=approval_request.account_id,
                event_type="approval_complete",
                detail=(
                    "Declined before the default was applied"
                    if question_defaults.has_timeout_default(approval_request)
                    else "Approval request declined before automatic approval"
                    if timeout_veto
                    else "One decline closes this request"
                    if single_decline
                    else f"Approval request declined (quorum cannot be reached: {decline_count} decline(s))"
                ),
                comment=comment,
            )

            updated_request = await self.update_approval_request(
                request_id,
                update,
                audit_approver_id=user_id,
                audit_details={
                    "decline_count": decline_count,
                    "approvals_required": approvals_required,
                },
            )
            if updated_request:
                await self._broadcast_approval_update(updated_request, "declined")
            return updated_request
        else:
            # A plan ends on the first refusal even if its workflow could
            # otherwise collect further votes. Preserve the actual vote.
            if (approval_request.rule_context or {}).get("agent_plan"):
                approval_request.status = "cancelled"
                approval_request.resolved_at = datetime.utcnow()
            if result_fields:
                from preloop.models.crud import external_approval as handoff_crud

                await self.db.run_sync(
                    lambda db: handoff_crud.update_fields(
                        db, approval_request, result_fields
                    )
                )
            await self._wake_chat_copies(approval_request)
            await self.db.commit()
            await self.db.refresh(approval_request)

            # Broadcast vote received event
            extra_data = {"decline_count": decline_count}
            if is_exact:
                extra_data["remaining_voters"] = remaining_voters

            await self._broadcast_approval_update(
                approval_request,
                "vote_received",
                extra_data=extra_data,
            )

            if is_exact:
                logger.info(
                    f"Decline vote recorded for {request_id}: {decline_count} declines, "
                    f"{remaining_voters} remaining voters"
                )
            else:
                logger.info(
                    f"Decline vote recorded for {request_id}: {decline_count} declines "
                    "(team approvers involved, exact count unknown)"
                )
            return approval_request

    async def dismiss_request(
        self,
        request_id: uuid.UUID,
        *,
        user_id: uuid.UUID,
        channel: Optional[str] = None,
        still_shown: Optional[Callable[[ApprovalRequest], bool]] = None,
    ) -> Optional[ApprovalRequest]:
        """Close a request without a decision.

        Nothing is started, resumed or told to a later session because of it:
        a waiting caller reads that the request was closed, a parked run ends
        as cancelled, and no answer is queued.

        Args:
            request_id: Approval request ID.
            user_id: The person who dismisses it. They must be allowed to
                decide it.
            channel: Surface the action came through.
            still_shown: Checked under the row lock. False when the request is
                no longer what the person saw, which leaves it as it is.

        Returns:
            The request as it stands, or None if it does not exist.
            ``resolved_in_this_call`` says whether this call closed it.

        Raises:
            HTTPException: 403 when the person may not decide the request.
        """
        self.resolved_in_this_call = False
        request = await self.get_approval_request_for_update(request_id)
        if request is None:
            return None
        await self._require_decision_route(request, user_id, approving=False)
        if request.status in self._TERMINAL_STATUSES:
            await self._end_read_transaction()
            return request
        overdue = await self.expire_if_overdue(request)
        if overdue is not None:
            self.resolved_in_this_call = False
            return overdue
        if still_shown is not None and not still_shown(request):
            await self._end_read_transaction()
            return request
        if (request.rule_context or {}).get("agent_plan"):
            from preloop.services.plan_workflows import end_review

            await self.db.run_sync(lambda db: end_review(db, request))
        request.rule_context = {
            **(request.rule_context or {}),
            CLOSURE_KEY: closure(DISMISSED, user_id),
        }
        await self._record_event(
            approval_request_id=request.id,
            account_id=request.account_id,
            event_type="dismissed",
            detail="Dismissed without a decision" + self._channel_suffix(channel),
            actor_id=user_id,
        )
        updated = await self.update_approval_request(
            request.id,
            ApprovalRequestUpdate(status="cancelled", resolved_at=datetime.utcnow()),
            audit_approver_id=user_id,
            audit_reason="Dismissed without a decision",
            audit_details={"closed_reason": DISMISSED},
        )
        if updated is not None:
            await self._broadcast_approval_update(
                updated, "cancelled", {"closed_reason": DISMISSED}
            )
        return updated

    #: Tools and context keys whose requests have an owner beside the caller.
    _LINKED_TOOLS = frozenset(
        {DESKTOP_CONTROL_TOOL, "owner_consent", "security_maintenance"}
    )
    _LINKED_CONTEXT = ("agent_plan", "registry_entry_id", "connection_note_review")

    async def dismiss_plain_requests(
        self,
        revisions: Dict[uuid.UUID, str],
        *,
        account_id: uuid.UUID,
        user_id: uuid.UUID,
        channel: Optional[str] = None,
        still_shown: Callable[[ApprovalRequest, str], bool],
    ) -> tuple[Dict[uuid.UUID, str], List[ApprovalRequest]]:
        """Close many ordinary requests in one transaction.

        It records what :meth:`dismiss_request` records for each. A request
        that is overdue, or that a run, a plan or another system depends on, is
        not in the result: the caller closes it with :meth:`dismiss_request`.

        Args:
            revisions: The revision the person saw, by request.
            account_id: The account that owns the requests.
            user_id: The person who dismisses them.
            channel: Surface the action came through.
            still_shown: Whether a locked request is what the person saw.

        Returns:
            The outcome by request, and the requests this call closed. The
            caller announces those with :meth:`announce_dismissed`.
        """
        from fastapi import HTTPException
        from preloop.models.crud import crud_audit_log, crud_chat
        from preloop.models.crud.approval_request import lock_plain_requests_async
        from preloop.services.event_webhooks.emitters import emit_approval_event_async
        from preloop.services.sensitive_data.reference import strip_sealed_original

        outcomes: Dict[uuid.UUID, str] = {}
        closed: List[ApprovalRequest] = []
        allowed: Dict[tuple[uuid.UUID, bool], bool] = {}
        now = datetime.utcnow()
        detail = "Dismissed without a decision"
        rows = await lock_plain_requests_async(
            self.db, account_id=account_id, request_ids=list(revisions)
        )
        for key, row in rows.items():
            context = row.rule_context or {}
            if row.tool_name in self._LINKED_TOOLS or any(
                context.get(name) for name in self._LINKED_CONTEXT
            ):
                continue
            # The route decides, not the single request, so ask once for each.
            route = (row.approval_workflow_id, row.escalation_triggered_at is not None)
            if route not in allowed:
                try:
                    await self._require_decision_route(row, user_id, approving=False)
                    allowed[route] = True
                except HTTPException as error:
                    if error.status_code != 403:
                        raise
                    allowed[route] = False
            if not allowed[route]:
                outcomes[key] = "forbidden"
            elif row.status in self._TERMINAL_STATUSES:
                outcomes[key] = "already_decided"
            elif row.expires_at and now >= row.expires_at:
                continue
            elif not still_shown(row, revisions[key]):
                outcomes[key] = "changed"
            else:
                outcomes[key] = "dismissed"
                closed.append(row)
        for row in closed:
            row.status = "cancelled"
            row.resolved_at = now
            row.rule_context = {
                **(row.rule_context or {}),
                CLOSURE_KEY: closure(DISMISSED, user_id),
            }
            row.tool_args = strip_sealed_original(row.tool_args)[0]
            self.db.add(
                models.ApprovalEvent(
                    approval_request_id=row.id,
                    account_id=row.account_id,
                    event_type="dismissed",
                    detail=detail + self._channel_suffix(channel),
                    actor_id=user_id,
                )
            )

        def record(db: Session) -> None:
            """Write what belongs to the same transaction as the closing."""
            crud_chat.wake_approval_copies(db, account_id, [row.id for row in closed])
            for row in closed:
                source = recorded_tool_source(row.rule_context)
                extra = {
                    "closed_reason": DISMISSED,
                    **({"tool_source": source} if source else {}),
                }
                if outbox_enabled():
                    _log_approval_lifecycle_async(
                        db=db,
                        account_id=str(account_id),
                        approval_id=row.id,
                        event="cancelled",
                        tool_name=row.tool_name,
                        approver_id=user_id,
                        reason=detail,
                        extra_details=extra,
                    )
                    continue
                # The background writer drops entries when many come at once.
                crud_audit_log.log_action(
                    db,
                    account_id=account_id,
                    user_id=user_id,
                    action="approval_cancelled",
                    resource_type="approval",
                    resource_id=str(row.id),
                    status="cancelled",
                    details={
                        "approval_id": str(row.id),
                        "event": "cancelled",
                        "tool_name": row.tool_name,
                        "approver_id": str(user_id),
                        "reason": detail,
                        **extra,
                    },
                    commit=False,
                )

        if closed:
            await self.db.run_sync(record)
        await self.db.commit()
        if closed and await self._decisions_have_webhooks(account_id):
            for row in closed:
                await emit_approval_event_async(self.db, row, "approval.decided")
        await self._end_read_transaction()
        return outcomes, closed

    async def _decisions_have_webhooks(self, account_id: uuid.UUID) -> bool:
        """Whether any endpoint of the account hears about decisions."""
        from preloop.services.event_webhooks.outbox import select_endpoints_async

        try:
            return bool(
                await select_endpoints_async(
                    self.db, account_id=account_id, event_type="approval.decided"
                )
            )
        except Exception as error:
            # Webhooks never fail a decision.
            logger.warning("Webhook lookup failed: %s", type(error).__name__)
            return False

    async def announce_dismissed(self, requests: Sequence[ApprovalRequest]) -> None:
        """Tell every open client that these requests were closed."""
        for request in requests:
            await self._broadcast_approval_update(
                request, "cancelled", {"closed_reason": DISMISSED}, webhook=False
            )

    def _count_total_approvers(
        self, approval_workflow: ApprovalWorkflow
    ) -> tuple[int, bool]:
        """Count total potential approvers for a workflow.

        Args:
            approval_workflow: The approval workflow

        Returns:
            Tuple of (count, is_exact):
            - count: Total number of potential approvers
            - is_exact: True if count is exact (only direct user approvers),
                       False if teams are involved (count is unreliable)
        """
        if not approval_workflow:
            return (1, True)

        total = 0
        is_exact = True

        # Count direct user approvers (exact count)
        if approval_workflow.approver_user_ids:
            total += len(approval_workflow.approver_user_ids)

        # Team approvers make the count inexact
        # We can't reliably count team members without querying the database
        if (
            approval_workflow.approver_team_ids
            and len(approval_workflow.approver_team_ids) > 0
        ):
            is_exact = False
            # Don't add an estimate - the count is unreliable for decision-making

        return (max(total, 1), is_exact)

    async def _resolve_bypass(
        self,
        approval_workflow: ApprovalWorkflow,
        account_id: str,
        managed_agent_id: Optional[uuid.UUID],
        required_mode: str,
        *,
        recipient_user_ids: Optional[List[uuid.UUID]] = None,
    ) -> Optional[ApprovalBypass]:
        """Return an active bypass covering *every* approver, or None.

        The unanimity rule is deliberate and is the main safety property here.
        A bypass belongs to one user. If a workflow requires several approvers,
        one of them muting their phone must not disable the gate for everybody
        else — that would let a single person silently revoke a control other
        people are relying on. So the bypass only takes effect when every
        approver on the workflow has an active bypass of at least the required
        strength. In the common single-approver case (an individual governing
        their own agents, which is the case this feature was built for) that
        reduces to "the one approver muted it".

        When no approvers can be resolved the request is treated as *not*
        bypassed. Failing closed is the only safe direction here.

        Args:
            approval_workflow: Workflow whose approvers gate the request.
            account_id: Owning account.
            managed_agent_id: Agent raising the request, if known.
            required_mode: Minimum strength; ``auto_approve`` matches only
                auto-approve bypasses, ``mute_notifications`` matches either.
            recipient_user_ids: Explicit recipients for notification mute checks.

        Returns:
            The bypass to attribute the decision to, or None.
        """
        try:
            approver_user_ids = (
                list(recipient_user_ids)
                if recipient_user_ids is not None
                else await self._get_all_approver_user_ids(approval_workflow)
            )
        except Exception as exc:  # pragma: no cover - defensive
            logger.warning(
                "Could not resolve approvers for bypass check on workflow %s: %s; failing closed (no bypass applied)",
                approval_workflow.id,
                type(exc).__name__,
            )
            return None

        if not approver_user_ids:
            return None

        try:
            account_uuid = uuid.UUID(str(account_id))
        except (ValueError, AttributeError, TypeError):
            logger.warning(
                "Invalid account_id %r for bypass check; failing closed", account_id
            )
            return None

        winning: Optional[ApprovalBypass] = None
        for approver_id in approver_user_ids:
            bypass = await get_active_bypass_async(
                self.db,
                account_id=account_uuid,
                user_id=approver_id,
                managed_agent_id=managed_agent_id,
            )
            if bypass is None:
                return None
            if (
                required_mode == ApprovalBypassMode.AUTO_APPROVE
                and bypass.mode != ApprovalBypassMode.AUTO_APPROVE
            ):
                return None
            if winning is None:
                winning = bypass

        return winning

    async def _auto_approve_via_scope_grant(
        self,
        approval_request: ApprovalRequest,
        *,
        managed_agent_id: Optional[uuid.UUID],
        runtime_session_id: Optional[uuid.UUID],
        tool_name: str,
    ) -> Optional[ApprovalRequest]:
        """Approve a request an earlier ``session``/``always`` approval covers.

        Fails closed: an error looking up grants enforces approval.

        Args:
            approval_request: The pending request.
            managed_agent_id: Agent raising it.
            runtime_session_id: Session it came from.
            tool_name: Tool it is for.

        Returns:
            The approved request, or None when no grant covers it.
        """
        context = getattr(approval_request, "rule_context", None)
        if (
            isinstance(context, dict)
            and context.get("approval_behavior") == "every_call"
        ):
            return None
        if asked_by_argument_rule(context):
            # The rule decided on these arguments; a tool-wide grant must not
            # wave through a call the rule singled out.
            return None
        try:
            grant = await find_scope_grant_async(
                self.db,
                account_id=approval_request.account_id,
                managed_agent_id=managed_agent_id,
                runtime_session_id=runtime_session_id,
                tool_name=tool_name,
            )
        except Exception as grant_error:  # pragma: no cover - defensive
            logger.error(
                "Scope grant lookup failed for %s: %s; enforcing approval",
                approval_request.id,
                type(grant_error).__name__,
            )
            return None
        if grant is None:
            return None
        where = "for this session" if grant.scope == "session" else "always"
        return await self._auto_approve_without_review(
            approval_request,
            reason_code=AutoApprovedReason.APPROVAL_SCOPE,
            reason=(
                f"{tool_name} was allowed {where} for this agent by an earlier "
                f"approval (grant {grant.id})"
            ),
        )

    async def _auto_approve_via_bypass(
        self,
        approval_request: ApprovalRequest,
        bypass: ApprovalBypass,
    ) -> ApprovalRequest:
        """Approve a request under a time-boxed bypass.

        Args:
            approval_request: The pending request to resolve.
            bypass: The bypass authorizing the auto-approval.

        Returns:
            The updated, approved approval request.
        """
        scope = "all agents" if bypass.managed_agent_id is None else "this agent"
        reason = (
            f"Auto-approved without review: an approval bypass for {scope} is "
            f"active until {bypass.expires_at.isoformat()}Z"
        )
        return await self._auto_approve_without_review(
            approval_request,
            reason_code=AutoApprovedReason.BYPASS,
            reason=reason,
            bypass=bypass,
        )

    async def _auto_approve_without_review(
        self,
        approval_request: ApprovalRequest,
        *,
        reason_code: str,
        reason: str,
        bypass: Optional[ApprovalBypass] = None,
    ) -> ApprovalRequest:
        """Approve a request with no human involved, recording it as such.

        Shared by every "nobody looked at this" path: time-boxed bypasses and
        the standing ``native_tool_approvals: "off"`` governance setting.

        The request row is kept — deliberately. Suppressing the notification is
        what relieves the user; suppressing the record would only destroy the
        evidence of what ran while nobody was watching, which is the opposite
        of what a governance product should do. The row is marked so no
        surface can mistake it for a human decision.

        Args:
            approval_request: The pending request to resolve.
            reason_code: An :class:`AutoApprovedReason` value stored in
                ``auto_approved_reason``; this is what makes the request
                machine-identifiable as unsupervised.
            reason: Human-readable explanation shown to operators.
            bypass: The authorizing bypass, when a time-boxed one exists.
                None for standing configured bypasses, which are authorized by
                the account's governance config rather than by a bypass row.

        Returns:
            The updated, approved approval request.
        """
        await self._require_consent_owner(approval_request, None)
        await self._require_desktop_control_approver(approval_request, None)
        update = ApprovalRequestUpdate(
            status="approved",
            approver_comment=reason,
            resolved_at=datetime.utcnow(),
            decided_by_ai=False,
            auto_approved_reason=reason_code,
            auto_approval_bypass_id=bypass.id if bypass is not None else None,
        )
        # Timeline entry first: the update below commits the session, which
        # must carry the flushed event with it.
        await self._record_event(
            approval_request_id=approval_request.id,
            account_id=approval_request.account_id,
            event_type="approval_complete",
            detail=reason
            if reason_code == AutoApprovedReason.TIMEOUT
            else f"Auto-approved without review: {reason}",
        )
        updated_request = await self.update_approval_request(
            approval_request.id,
            update,
            audit_reason=reason
            if reason_code == AutoApprovedReason.TIMEOUT
            else f"[BYPASS] {reason}",
            **(
                {"audit_details": {"auto_approved_reason": reason_code}}
                if reason_code
                in (
                    AutoApprovedReason.TIMEOUT,
                    AutoApprovedReason.CLAUDE_CODE_PROMPTS_AUTO,
                )
                else {}
            ),
        )
        if updated_request is None:  # pragma: no cover - defensive
            return approval_request

        if bypass is not None:
            try:
                await record_bypass_use_async(self.db, bypass_id=bypass.id)
            except Exception as exc:  # pragma: no cover - counter is advisory
                logger.warning(
                    "Failed to increment bypass %s usage counter: %s",
                    bypass.id,
                    type(exc).__name__,
                )

        await self._broadcast_approval_update(updated_request, "approved")

        logger.info(
            "Approval request %s auto-approved without review "
            "(reason=%s, bypass=%s, tool=%s, agent=%s)",
            updated_request.id,
            reason_code,
            bypass.id if bypass is not None else None,
            updated_request.tool_name,
            updated_request.managed_agent_id,
        )
        return updated_request

    async def _auto_approve_request(
        self,
        request_id: uuid.UUID,
        reason: str,
        decided_by_ai: bool = True,
        ai_model: Optional[str] = None,
        ai_confidence: Optional[float] = None,
    ) -> Optional[ApprovalRequest]:
        """Auto-approve an approval request (typically by AI).

        Args:
            request_id: Approval request ID
            reason: Reason for the approval
            decided_by_ai: Whether this was decided by AI
            ai_model: The AI model that made the decision
            ai_confidence: The confidence score of the AI decision

        Returns:
            Updated approval request or None if not found
        """
        request = await self.get_approval_request(request_id)
        if request is not None:
            await self._require_consent_owner(request, None)
            await self._require_desktop_control_approver(request, None)
        update = ApprovalRequestUpdate(
            status="approved",
            approver_comment=reason,
            resolved_at=datetime.utcnow(),
            decided_by_ai=decided_by_ai,
            ai_model=ai_model,
            ai_confidence=ai_confidence,
            ai_reasoning=reason,
        )
        updated_request = await self.update_approval_request(
            request_id,
            update,
            audit_reason=f"[AI] {reason}" if decided_by_ai else reason,
        )

        if updated_request:
            # Committed explicitly: nothing after this guarantees a commit on
            # this session (fire-and-forget audit/broadcast do not).
            await self._record_event(
                approval_request_id=request_id,
                account_id=updated_request.account_id,
                event_type="approval_complete",
                detail=(
                    f"Auto-approved by AI ({ai_model or 'unknown model'}): {reason}"
                    if decided_by_ai
                    else f"Auto-approved: {reason}"
                ),
            )
            await self.db.commit()
            await self._broadcast_approval_update(updated_request, "approved")

        return updated_request

    async def _auto_deny_request(
        self,
        request_id: uuid.UUID,
        reason: str,
        decided_by_ai: bool = True,
        ai_model: Optional[str] = None,
        ai_confidence: Optional[float] = None,
    ) -> Optional[ApprovalRequest]:
        """Auto-deny an approval request (typically by AI).

        Args:
            request_id: Approval request ID
            reason: Reason for the denial
            decided_by_ai: Whether this was decided by AI
            ai_model: The AI model that made the decision
            ai_confidence: The confidence score of the AI decision

        Returns:
            Updated approval request or None if not found
        """
        request = await self.get_approval_request(request_id)
        if request is not None:
            await self._require_consent_owner(request, None)
        update = ApprovalRequestUpdate(
            status="declined",
            approver_comment=reason,
            resolved_at=datetime.utcnow(),
            decided_by_ai=decided_by_ai,
            ai_model=ai_model,
            ai_confidence=ai_confidence,
            ai_reasoning=reason,
        )
        updated_request = await self.update_approval_request(
            request_id,
            update,
            audit_reason=f"[AI] {reason}" if decided_by_ai else reason,
        )

        if updated_request:
            # Committed explicitly: nothing after this guarantees a commit on
            # this session (fire-and-forget audit/broadcast do not).
            await self._record_event(
                approval_request_id=request_id,
                account_id=updated_request.account_id,
                event_type="approval_complete",
                detail=(
                    f"Auto-declined by AI ({ai_model or 'unknown model'}): {reason}"
                    if decided_by_ai
                    else f"Auto-declined: {reason}"
                ),
            )
            await self.db.commit()
            await self._broadcast_approval_update(updated_request, "declined")

        return updated_request

    async def post_webhook_notification(
        self, approval_request: ApprovalRequest, approval_workflow: ApprovalWorkflow
    ) -> bool:
        """Post webhook notification for approval request.

        Args:
            approval_request: The approval request
            approval_workflow: The approval workflow with webhook config

        Returns:
            True if successful, False otherwise
        """
        from preloop.services.approval_summary import fallback_approval_summary
        from preloop.services.event_webhooks.approval_shim import (
            resolve_webhook_target,
        )

        # channel_configs.<webhook|slack|mattermost> or the legacy
        # approval_config.webhook_url; the channel picks the payload format.
        target = resolve_webhook_target(approval_workflow)

        if target is None:
            error_msg = "No webhook URL configured in approval route"
            await self.update_approval_request(
                approval_request.id,
                ApprovalRequestUpdate(webhook_error=error_msg),
            )
            return False

        # Generate the approval link. All actions happen on the console
        # approval page (SPA route /console/approval/:requestId); the token
        # is carried so the page can fall back to the public token read for
        # recipients who are not signed in. Never point this at the bare
        # /approval/<id> path: nginx proxies that prefix to the API (issue #335).
        # A chat message offers exactly one action because there is exactly
        # one: opening the page. Separate "Approve" and "Decline" links
        # pointed at this same URL and neither of them decided anything.
        token = approval_request.approval_token
        review_url = urljoin(
            self.base_url,
            f"/console/approval/{approval_request.id}?token={token}",
        )

        from preloop.models.schemas.approval_request import approval_question_context
        from preloop.services.approval_review import policy_review
        from preloop.services.chat_approval_context import (
            approval_context_for_request,
            chat_requester,
            recorded_member,
            escape_chat_markdown,
        )
        from preloop.services.external_approval import uses_external_link
        from preloop.utils.redaction import omit_preloop_markers, redact_dict

        review = policy_review(approval_request)
        ask_text = (approval_request.summary or "").strip() or None
        headline = ask_text or f"Approval Required: {approval_request.tool_name}"
        timeout_notice = (
            approval_request.timeout_approval_notice
            if getattr(approval_request, "timeout_decision", None) == "approve"
            else None
        )

        channel = target[0]
        agent_name = getattr(approval_request, "managed_agent_name", None)
        requester = recorded_member(agent_name) if channel == "slack" else None
        external = uses_external_link(approval_workflow)
        chat_webhook = channel == "teams" or (
            channel in {"slack", "mattermost"} and not external
        )
        rows = None
        question = approval_question_context(
            approval_request.tool_name,
            approval_request.tool_args,
            approval_request.rule_context,
        )
        if (
            chat_webhook
            and not external
            and not (question["is_question"] or question["question_schema"])
        ):
            api_key_name = None
            if getattr(approval_request, "api_key_id", None) and not getattr(
                approval_request, "managed_agent_name", None
            ):
                from preloop.models.crud import crud_api_key

                api_key = await self.db.run_sync(
                    lambda db: crud_api_key.get(
                        db,
                        id=approval_request.api_key_id,
                        account_id=str(approval_request.account_id),
                    )
                )
                api_key_name = api_key.name if api_key else None
            headline, rows = approval_context_for_request(
                approval_request,
                api_key_name=api_key_name,
                requester=requester,
                slack=channel == "slack",
            )

        if chat_webhook and not external and rows is None:
            caller = chat_requester(notification_caller(agent_name, requester))
            if caller:
                headline = f"{caller} · {headline}"
                if channel == "teams":
                    headline = escape_chat_markdown(headline)
        if channel == "teams" and question_defaults.has_timeout_default(
            approval_request
        ):
            # The notice repeats an option the agent wrote.
            timeout_notice = escape_chat_markdown(timeout_notice or "")

        if review and chat_webhook and not external:
            review_url = urljoin(
                self.base_url, f"/console/approval/{approval_request.id}"
            )

        if channel == "teams":
            from preloop.services.teams_webhook import approval_card

            if rows is not None:
                rows = [(label, escape_chat_markdown(value)) for label, value in rows]
                headline = escape_chat_markdown(headline)
            try:
                message = approval_card(
                    f"{headline} · {timeout_notice}"
                    if timeout_notice and rows is None
                    else headline,
                    approval_request.tool_name,
                    approval_request.status,
                    review_url,
                    rows=rows,
                    timeout_notice=timeout_notice if rows is not None else None,
                )
            except ValueError:
                await self.update_approval_request(
                    approval_request.id,
                    ApprovalRequestUpdate(
                        webhook_error="Teams approval notice exceeds 28 KB"
                    ),
                )
                return False
        elif chat_webhook:
            if rows is None:
                # Keep the existing question context and review-only action.
                args = omit_preloop_markers(
                    redact_dict(approval_request.tool_args or {})
                )
                rows = [("Tool", approval_request.tool_name)]
                if approval_request.agent_reasoning:
                    rows.append(("Reason", approval_request.agent_reasoning))
                rows.append(("Arguments", json.dumps(args, indent=2)))
            sections = [f"{label}: {value}" for label, value in rows]
            if timeout_notice:
                sections.append(timeout_notice)
            if channel == "slack":
                from preloop.services.slack_approvals import plain

                notice = "Open Preloop for the current status. This webhook message will not update."
                message = {
                    "text": f"{headline[:1000]} {notice}",
                    "mrkdwn": False,
                    "blocks": [
                        {"type": "section", "text": plain(headline[:3000])},
                        *[
                            {"type": "section", "text": plain(value[:3000])}
                            for value in sections
                        ],
                        {"type": "context", "elements": [plain(notice)]},
                        {
                            "type": "actions",
                            "elements": [
                                {
                                    "type": "button",
                                    "text": plain("Review"),
                                    "url": review_url,
                                }
                            ],
                        },
                    ],
                }
            else:
                lines = [
                    headline,
                    *sections,
                    f"Status: {approval_request.status.upper()}",
                ]
                message_text = "\n".join(
                    escape_chat_markdown(line).replace("@", "@\u200b") for line in lines
                )
                message = {
                    "text": message_text,
                    "attachments": [
                        {
                            # An incoming webhook carries no identity, so this
                            # opens the request. Mattermost has no link buttons.
                            "color": "#F2A93B",
                            "fallback": headline.replace("@", "@\u200b"),
                            "title": "Review this request",
                            "title_link": review_url,
                        }
                    ],
                }
        else:
            tool_args_redacted = redact_dict(approval_request.tool_args or {})
            # Generic webhook message (redact tool_args for external webhooks)
            message = {
                "type": "approval_request",
                "request_id": str(approval_request.id),
                "tool_name": approval_request.tool_name,
                # As in the API: set when a tool that is not Preloop's has the
                # name of one of Preloop's asking tools. `tool_name` has always
                # been the real name here and stays so.
                "called_name": called_tool_name(
                    approval_request.tool_name,
                    approval_request.tool_args,
                    approval_request.rule_context,
                ),
                # Never null: receivers show this to a person.
                "summary": ask_text
                or fallback_approval_summary(
                    approval_request.tool_name,
                    approval_request.tool_args,
                    approval_request.rule_context,
                ),
                "tool_args": tool_args_redacted,
                "agent_reasoning": approval_request.agent_reasoning,
                "status": approval_request.status,
                "requested_at": utc_isoformat(approval_request.requested_at),
                "expires_at": utc_isoformat(approval_request.expires_at),
                # "review" is the honest name: the link opens the approval
                # page, it does not decide anything. A receiving system decides
                # with the token URLs under "decision" below, or with
                # POST /api/v1/approval-requests/{id}/approve or /decline.
                # "approve", "decline" and "view" are the same URL and always
                # were; they stay for receivers that read those keys today and
                # are deprecated, to be removed once no integration reads them.
                "actions": {
                    "review": review_url,
                    "approve": review_url,  # deprecated, same page as review
                    "decline": review_url,  # deprecated, same page as review
                    "view": review_url,  # deprecated, same page as review
                },
                # Machine-callable decision URLs. "actions" above are pages
                # for a person; these are what a receiving system calls to
                # answer. POST, no Authorization header: the token in the
                # query string is the credential. Body is optional:
                # {"comment": "..."} (approve also takes "answer").
                "decision": {
                    "method": "POST",
                    "approve_url": urljoin(
                        self.base_url,
                        f"/approval/{approval_request.id}/approve?token={token}",
                    ),
                    "decline_url": urljoin(
                        self.base_url,
                        f"/approval/{approval_request.id}/decline?token={token}",
                    ),
                },
            }

        # Hand the message to the delivery outbox instead of posting inline.
        # Same URL, same body; now signed, retried and visible in the
        # deliveries list. webhook_posted_at and webhook_error are stamped by
        # the delivery worker when the POST actually succeeds or finally
        # fails, so "posted" means posted rather than "queued".
        from preloop.services.event_webhooks import outbox
        from preloop.services.event_webhooks.approval_shim import (
            sync_shim_endpoint_async,
        )
        from preloop.services.event_webhooks.events import EVENT_APPROVAL_CREATED

        try:
            endpoint = await sync_shim_endpoint_async(self.db, approval_workflow)
            if endpoint is None:
                raise RuntimeError("approval route webhook endpoint unavailable")
            result = await outbox.enqueue_raw_delivery_async(
                self.db,
                endpoint=endpoint,
                event_type=EVENT_APPROVAL_CREATED,
                payload=message,
                natural_key=f"approval_workflow_webhook:{approval_request.id}",
                occurred_at=approval_request.requested_at,
                subject_id=approval_request.id,
            )
            await self.db.commit()
            if result.skipped_queue_full:
                raise RuntimeError("webhook delivery queue is full for this account")
            return True
        except Exception as e:
            error_msg = f"Failed to queue webhook: {str(e)}"
            logger.warning(
                "Approval webhook could not be queued for %s: %s",
                approval_request.id,
                type(e).__name__,
            )
            await self.update_approval_request(
                approval_request.id,
                ApprovalRequestUpdate(webhook_error=error_msg),
            )
            return False

    async def _storage_redacted_tool_args(
        self,
        account_id: Any,
        *,
        tool_name: str,
        tool_args: Dict[str, Any],
        managed_agent_id: Optional[uuid.UUID],
        server_name: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Apply the account's redact rules to the stored argument copy.

        The native park and external grant markers are Preloop control
        metadata, not user arguments: they are kept out of redaction and
        reattached, so a reference-only rule cannot turn a refused park into
        a resume or make a one-shot grant unspendable.
        """
        from preloop.services.native_flow_park import NATIVE_PARK_MARKER
        from preloop.utils.approval_origin import (
            EXTERNAL_GRANT_MARKER,
            SESSION_GRANT_MARKER,
        )

        from preloop.services.sensitive_data.reference import (
            POLICY_HELD_ARGS_KEY,
            REFERENCE_MARKER,
            SEALED_ARGS_KEY,
        )

        tool_args = {
            key: value
            for key, value in tool_args.items()
            if key not in (SEALED_ARGS_KEY, POLICY_HELD_ARGS_KEY, REFERENCE_MARKER)
        }
        control = {
            key: dict(value)
            for key, value in (tool_args.items() if isinstance(tool_args, dict) else ())
            if key in (NATIVE_PARK_MARKER, EXTERNAL_GRANT_MARKER, SESSION_GRANT_MARKER)
            and isinstance(value, dict)
        }
        if control:
            user_args = {k: v for k, v in tool_args.items() if k not in control}
            stored = await self._storage_redacted_user_args(
                account_id,
                tool_name=tool_name,
                tool_args=user_args,
                managed_agent_id=managed_agent_id,
                server_name=server_name,
            )
            if not isinstance(stored, dict):
                stored = {}
            stored.update(control)
            return stored
        return await self._storage_redacted_user_args(
            account_id,
            tool_name=tool_name,
            tool_args=tool_args,
            managed_agent_id=managed_agent_id,
            server_name=server_name,
        )

    async def _storage_redacted_user_args(
        self,
        account_id: Any,
        *,
        tool_name: str,
        tool_args: Dict[str, Any],
        managed_agent_id: Optional[uuid.UUID],
        server_name: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Redact the user arguments of one approval for storage."""
        from preloop.api.loop_safety import run_db_off_loop
        from preloop.services.sensitive_data.storage import (
            StorageScope,
            apply_storage_redaction,
        )

        from preloop.services.sensitive_data import reference as reference_module
        from preloop.services.sensitive_data.storage import resolve_config

        scope = StorageScope(
            target="tool.args",
            tool_name=tool_name,
            server_name=server_name,
            managed_agent_id=str(managed_agent_id) if managed_agent_id else None,
        )

        def _stored() -> Dict[str, Any]:
            config = resolve_config(account_id)
            stored = apply_storage_redaction(
                account_id, tool_args, scope=scope, config=config
            )
            rule = reference_module.reference_rule_for(
                config,
                tool_name=tool_name,
                server_name=server_name,
                managed_agent_id=scope.managed_agent_id,
            )
            if reference_module.wants_original_until_decided(rule) and isinstance(
                stored, dict
            ):
                # original_until_decided: the raw arguments ride encrypted on
                # the pending row, console only, and are removed at decision
                # (see update_approval_request). Email, webhook and push
                # payloads mask this key (redact_dict treats it as secret).
                try:
                    stored[reference_module.SEALED_ARGS_KEY] = (
                        reference_module.seal_original(tool_args)
                    )
                except Exception:  # noqa: BLE001 - keep the redacted copy
                    logger.warning("Approval original could not be sealed")
            return stored

        try:
            return await run_db_off_loop(_stored)
        except Exception:  # noqa: BLE001 - never block an approval on this
            logger.warning("Approval storage redaction failed")
            return tool_args

    async def create_and_notify(
        self,
        account_id: str,
        tool_configuration_id: uuid.UUID | None,
        approval_workflow: ApprovalWorkflow,
        tool_name: str,
        tool_args: Dict[str, Any],
        agent_reasoning: Optional[str] = None,
        execution_id: Optional[str] = None,
        user_id: Optional[uuid.UUID] = None,
        managed_agent_id: Optional[uuid.UUID] = None,
        runtime_session_id: Optional[uuid.UUID] = None,
        managed_agent_name: Optional[str] = None,
        api_key_id: Optional[uuid.UUID] = None,
        standing_bypass_reason: Optional[str] = None,
        rule_context: Optional[Dict[str, Any]] = None,
        timeout_seconds: Optional[int] = None,
        server_name: Optional[str] = None,
        standing_bypass_text: Optional[str] = None,
        request_id: Optional[uuid.UUID] = None,
        registry_entry_id: Optional[uuid.UUID] = None,
        external_grant: Optional[Dict[str, Any]] = None,
        held_content: Optional[Dict[str, Any]] = None,
        server_args: Optional[Dict[str, Any]] = None,
        edit_binding: Optional[Dict[str, Any]] = None,
    ) -> ApprovalRequest:
        """Create approval request and send notifications through configured channels.

        For AI-driven approval workflows, immediately evaluates the request using AI
        and auto-approves/denies based on the result and confidence threshold.

        Args:
            account_id: The account creating the request
            tool_configuration_id: Tool configuration ID
            approval_workflow: The approval workflow to use
            tool_name: Name of the tool being executed
            tool_args: Arguments passed to the tool, as the agent sent them.
                A reserved name in them raises ``ReservedArgumentError``.
            server_args: Fields the server stamps next to the arguments. Never
                filled from agent input.
            agent_reasoning: Agent's reasoning for the tool call
            execution_id: Flow execution ID (if applicable)
            user_id: ID of the user who initiated the tool call
            api_key_id: API key the requesting caller authenticated with, so
                approval surfaces can name the credential as well as the agent.
            standing_bypass_reason: When set, the caller has already established
                that a standing governance setting disables approval for this
                request (currently only ``native_tool_approvals: "off"``). The
                request is still created and recorded, then immediately
                auto-approved without notifying anyone. Must be an
                :class:`AutoApprovedReason` value.
            rule_context: Snapshot of the policy rule that required this
                approval, built by services/approval_rule_context.py. Passed
                straight through to the row; None when no rule was evaluated.
            held_content: Original policy-held content, encrypted until decision.
            edit_binding: How a corrected call can run; see
                services/approval_edit.py.
            external_grant: One-time grant marker for an external runtime call
                (``{"fingerprint", "source"}``). Only the external decision
                path sets it; a marker inside ``tool_args`` is refused, so no
                other path can plant a grant.

        Returns:
            Created approval request (may be already resolved if AI-driven)
        """
        from preloop.utils.approval_origin import EXTERNAL_GRANT_MARKER

        from preloop.services.external_approval import uses_external_link

        note_review = (rule_context or {}).get("connection_note_review") is True
        if note_review and uses_external_link(approval_workflow):
            from fastapi import HTTPException

            raise HTTPException(403, "Note changes require a route to a tool manager.")
        stamps = dict(server_args or {})
        stamps.pop(EXTERNAL_GRANT_MARKER, None)
        if external_grant is not None:
            stamps[EXTERNAL_GRANT_MARKER] = dict(external_grant)
        # Store raw tool_args for execution; redact only for logging/notifications
        # (see docs/architecture/security.md Redaction Policy)
        # Create approval request first
        approval_request = await self.create_approval_request(
            account_id=account_id,
            tool_configuration_id=tool_configuration_id,
            approval_workflow_id=approval_workflow.id,
            tool_name=tool_name,
            tool_args=tool_args,
            agent_reasoning=agent_reasoning,
            execution_id=execution_id,
            # An explicitly resolved window (flow setting or tool argument)
            # outranks the workflow default; see services/approval_window.py.
            timeout_seconds=timeout_seconds,
            managed_agent_id=managed_agent_id,
            runtime_session_id=runtime_session_id,
            managed_agent_name=managed_agent_name,
            api_key_id=api_key_id,
            rule_context=rule_context,
            server_name=server_name,
            request_id=request_id,
            # Policy may resolve this request below without a person (standing
            # or time-boxed bypass, AI decision). Live surfaces must never see
            # it as pending, so "created" is broadcast only once it waits.
            broadcast_created=False,
            timeout_workflow=approval_workflow,
            registry_entry_id=registry_entry_id,
            **({"held_content": held_content} if held_content is not None else {}),
            **({"server_args": stamps} if stamps else {}),
            **({"edit_binding": edit_binding} if edit_binding is not None else {}),
        )

        if note_review:
            # Never send the proposed instructions to a summarizer, AI decider,
            # remembered grant or bypass. Only an interactive vote can release them.
            approval_request = await self.update_approval_request(
                approval_request.id,
                ApprovalRequestUpdate(
                    summary="Replace the note for all agents on their next connection?"
                ),
            )
            await self._broadcast_pending(approval_request)
            await self.send_notifications(approval_request, approval_workflow)
            return approval_request

        if uses_external_link(approval_workflow):
            # The external service owns the question and the decision. Neither
            # AI approval nor a local bypass can substitute for its consent.
            await self.update_approval_request(
                approval_request.id,
                ApprovalRequestUpdate(
                    summary="Approval required on the external service"
                ),
            )
            await self.send_notifications(approval_request, approval_workflow)
            await self._broadcast_pending(approval_request)
            return approval_request

        # Generate user-facing summary before any notifications fire.
        # Every stored request must carry a summary. The model summary is
        # unavailable on several paths (no default model, timeout, empty
        # output, or a fragment/truncation rejection), and the summary
        # machinery can raise (session setup, generation, or teardown). The
        # deterministic fallback needs no database, so put it in place before
        # the model path runs: that way an exception below still leaves the
        # request with the same non-null fallback the webhook uses.
        from preloop.services.approval_summary import (
            fallback_approval_summary,
            generate_approval_summary,
        )

        from preloop.services.code_call_profiles import inspection_question

        context = approval_request.rule_context or {}
        inspection = context.get("sql_inspection") or context.get("code_inspection")
        await self._end_read_transaction()
        if isinstance(inspection, dict):
            summary = inspection_question(tool_name, inspection)
        elif standing_bypass_reason == AutoApprovedReason.CLAUDE_CODE_PROMPTS_AUTO:
            # Claude Code waits for this answer and nobody is asked, so the
            # record does not wait for a model to phrase the question.
            summary = fallback_approval_summary(
                tool_name,
                approval_request.tool_args or {},
                approval_request.rule_context,
            )
        else:
            summary = fallback_approval_summary(
                tool_name,
                approval_request.tool_args or {},
                approval_request.rule_context,
            )
            try:
                from preloop.models.db.session import get_session_factory

                sync_db = await run_db_off_loop(lambda: get_session_factory()())
                try:
                    # The summary is stored on the request and shown on every
                    # surface: generate it from the stored (redacted) arguments.
                    generated = await generate_approval_summary(
                        sync_db,
                        api_key_id=api_key_id,
                        account_id=account_id,
                        tool_name=tool_name,
                        tool_args=approval_request.tool_args or {},
                        agent_reasoning=agent_reasoning,
                        managed_agent_name=notification_caller(managed_agent_name),
                        rule_context=approval_request.rule_context,
                    )
                finally:
                    # Rollback during close is database I/O too. The summary's
                    # worker has drained before returning, including cancellation.
                    await run_db_off_loop(sync_db.close)
                if generated:
                    # Prefer the model's user-facing ask; otherwise the fallback
                    # computed above is already in place.
                    summary = generated
                else:
                    logger.warning(
                        "Approval summary model produced no usable summary for "
                        "request %s (tool %s); storing deterministic fallback",
                        approval_request.id,
                        tool_name,
                    )
            except Exception as summary_error:
                logger.warning(
                    "Failed to generate approval summary for %s: %s; storing deterministic fallback",
                    approval_request.id,
                    type(summary_error).__name__,
                )

        # Persist the summary outside the generation try/except so a failure
        # above cannot skip it and leave the stored request null.
        try:
            approval_request = await self.update_approval_request(
                approval_request.id,
                ApprovalRequestUpdate(summary=summary),
            )
        except Exception as persist_error:
            logger.warning(
                "Failed to persist approval summary for %s: %s",
                approval_request.id,
                type(persist_error).__name__,
            )

        # A note's caller-bound workflow requires this human even when a
        # subject has a standing/time-boxed bypass or the template was edited
        # to use AI. Notify normally instead of raising after committing a row.
        if tool_name == "send_note" and (approval_workflow.approval_config or {}).get(
            "note_caller_user_id"
        ):
            await self._broadcast_pending(approval_request)
            await self.send_notifications(approval_request, approval_workflow)
            return approval_request

        # Standing configured bypass. The operator has turned approvals off for
        # this subject in governance config, which is a durable setting rather
        # than a time-boxed escape hatch — so it is deliberately NOT expressed
        # as an ApprovalBypass row (those are always time-boxed, and inventing
        # a never-expiring one would make that guarantee a lie). The request is
        # still created, recorded and audited; only the notification and the
        # human gate are skipped.
        if standing_bypass_reason:
            return await self._auto_approve_without_review(
                approval_request,
                reason_code=standing_bypass_reason,
                reason=standing_bypass_text
                or (
                    "Auto-approved without review: native tool approvals are "
                    "switched off for this agent in Preloop's governance settings"
                ),
            )

        # Remembered decision: an approver chose "allow for this session" or
        # "always allow" for this tool on this agent.
        remembered = await self._auto_approve_via_scope_grant(
            approval_request,
            managed_agent_id=managed_agent_id,
            runtime_session_id=runtime_session_id,
            tool_name=tool_name,
        )
        if remembered is not None:
            return remembered

        # Time-boxed bypass check. Runs BEFORE the AI branch: the operator has
        # made an explicit, expiring, recorded decision to stop being asked, and
        # that outranks (and is far cheaper than) an LLM evaluation.
        try:
            bypass = await self._resolve_bypass(
                approval_workflow,
                account_id,
                managed_agent_id,
                required_mode=ApprovalBypassMode.AUTO_APPROVE,
            )
        except Exception as bypass_error:  # pragma: no cover - defensive
            # Fail closed: an error resolving the bypass must never silently
            # turn into an auto-approval.
            logger.error(
                "Bypass resolution failed for %s: %s; enforcing approval",
                approval_request.id,
                type(bypass_error).__name__,
            )
            bypass = None

        if bypass is not None:
            return await self._auto_approve_via_bypass(approval_request, bypass)

        # Check if this is an AI-driven approval workflow
        if approval_workflow.approval_mode == "ai_driven":
            # Evaluate using AI
            logger.info(
                f"Evaluating approval request {approval_request.id} using AI "
                f"(workflow: {approval_workflow.name})"
            )

            await self._end_read_transaction()
            from preloop.utils.redaction import omit_preloop_markers

            ai_service = get_ai_approval_service()
            ai_result = await ai_service.evaluate(
                tool_name=tool_name,
                tool_args=(
                    omit_preloop_markers(approval_request.tool_args)
                    if (rule_context or {}).get("source") == "sensitive_data_rule"
                    else tool_args
                ),
                workflow=approval_workflow,
                context={
                    "execution_id": str(execution_id) if execution_id else None,
                    "user_id": str(user_id) if user_id else None,
                    "account_id": account_id,
                    "agent_reasoning": agent_reasoning,
                },
            )

            logger.info(
                f"AI evaluation for {approval_request.id}: "
                f"decision={ai_result.decision}, confidence={ai_result.confidence:.2f}"
            )

            from preloop.services.approval_window import (
                AI_REVIEW_MAY_APPROVE,
                asked_locally_on_expiry,
                handed_to_agent_on_expiry,
            )

            # A question the program also asks its own user is for a person.
            # The AI review is kept as advice. It decides only where a setting
            # lets it approve, and even then it cannot refuse.
            # An ordinary held call keeps the route's AI review as it was.
            person_only = (
                asked_locally_on_expiry(rule_context)
                and not handed_to_agent_on_expiry(rule_context)
                and not (
                    ai_result.decision == "approve"
                    and (rule_context or {}).get(AI_REVIEW_MAY_APPROVE) is True
                    and ai_result.confidence
                    >= approval_workflow.ai_confidence_threshold
                )
            )
            fallback = (
                "escalate" if person_only else approval_workflow.ai_fallback_behavior
            )

            # Apply the decision based on confidence threshold
            if (
                not person_only
                and ai_result.confidence >= approval_workflow.ai_confidence_threshold
            ):
                if ai_result.decision == "approve":
                    # Auto-approve the request
                    logger.info(
                        f"AI auto-approving request {approval_request.id} "
                        f"(confidence: {ai_result.confidence:.2f})"
                    )
                    return await self._auto_approve_request(
                        request_id=approval_request.id,
                        reason=ai_result.reasoning,
                        decided_by_ai=True,
                        ai_model=ai_result.model_used,
                        ai_confidence=ai_result.confidence,
                    )
                elif ai_result.decision == "deny":
                    # Auto-deny the request
                    logger.info(
                        f"AI auto-denying request {approval_request.id} "
                        f"(confidence: {ai_result.confidence:.2f})"
                    )
                    return await self._auto_deny_request(
                        request_id=approval_request.id,
                        reason=ai_result.reasoning,
                        decided_by_ai=True,
                        ai_model=ai_result.model_used,
                        ai_confidence=ai_result.confidence,
                    )

            # If uncertain or low confidence, apply fallback behavior
            logger.info(
                f"AI review did not decide (confidence {ai_result.confidence:.2f}, "
                f"threshold {approval_workflow.ai_confidence_threshold}, "
                f"person only: {person_only}), applying fallback: {fallback}"
            )

            if fallback == "approve":
                return await self._auto_approve_request(
                    request_id=approval_request.id,
                    reason=f"Fallback approval (AI uncertain): {ai_result.reasoning}",
                    decided_by_ai=True,
                    ai_model=ai_result.model_used,
                    ai_confidence=ai_result.confidence,
                )
            elif fallback == "deny":
                return await self._auto_deny_request(
                    request_id=approval_request.id,
                    reason=f"Fallback denial (AI uncertain): {ai_result.reasoning}",
                    decided_by_ai=True,
                    ai_model=ai_result.model_used,
                    ai_confidence=ai_result.confidence,
                )
            else:  # escalate (default)
                # Update the request with AI info but keep it pending for human review
                await self.update_approval_request(
                    approval_request.id,
                    ApprovalRequestUpdate(
                        ai_model=ai_result.model_used,
                        ai_confidence=ai_result.confidence,
                        ai_reasoning=f"Escalated to human review: {ai_result.reasoning}",
                    ),
                )

                # If escalation_workflow_id is set, load and use that workflow for notifications
                notification_workflow = approval_workflow
                if approval_workflow.escalation_workflow_id:
                    from preloop.models.crud.approval_workflow import (
                        get_approval_workflow_async,
                    )

                    escalation_workflow = await get_approval_workflow_async(
                        self.db,
                        workflow_id=approval_workflow.escalation_workflow_id,
                        account_id=approval_workflow.account_id,
                    )
                    if escalation_workflow:
                        logger.info(
                            f"Using escalation workflow '{escalation_workflow.name}' "
                            f"(id={escalation_workflow.id}) for human review notifications"
                        )
                        notification_workflow = escalation_workflow

                        # Update the approval request to reference the escalation workflow
                        # so approvers from that workflow are used
                        await self.update_approval_request(
                            approval_request.id,
                            ApprovalRequestUpdate(
                                approval_workflow_id=escalation_workflow.id,
                            ),
                        )
                    else:
                        logger.warning(
                            f"Escalation workflow {approval_workflow.escalation_workflow_id} "
                            f"not found, using original workflow for notifications"
                        )

                # Refresh the approval request to get updated fields
                approval_request = await self.get_approval_request(approval_request.id)

                # Send notifications for human review using the appropriate workflow
                await self._broadcast_pending(approval_request)
                await self.send_notifications(approval_request, notification_workflow)

                return approval_request

        # Standard (human) approval - send notifications
        await self._broadcast_pending(approval_request)
        await self.send_notifications(approval_request, approval_workflow)

        return approval_request

    async def _broadcast_pending(self, approval_request: ApprovalRequest) -> None:
        """Send the deferred live "created" broadcast for a waiting request."""
        await self._broadcast_approval_update(
            approval_request, "created", webhook=False
        )

    async def expire_request(
        self,
        request_id: uuid.UUID,
        *,
        reason: str,
        detail: str,
        closed_as: Optional[str] = None,
    ) -> Optional[ApprovalRequest]:
        """Expire a pending request whose waiter is gone, and broadcast it.

        A terminal request is returned unchanged, so a decision that landed
        first wins and the caller can honour it.

        Args:
            request_id: The request to expire.
            reason: Short machine reason, e.g. ``hook_deadline``.
            detail: Timeline text shown to operators.
            closed_as: Recorded reason why nobody can decide it any more.

        Returns:
            The request after the call, or None when it does not exist.
        """
        approval_request = await self.get_approval_request_for_update(request_id)
        if approval_request is None:
            return None
        if approval_request.status in self._TERMINAL_STATUSES:
            return approval_request
        if reason == "hook_deadline":
            # A host deadline disconnects the waiter. Only expires_at can
            # settle the decision, including an explicit timeout policy.
            resolved = await self.expire_if_overdue(approval_request)
            if resolved is not None:
                return resolved
            if await self._approvals_frozen(
                approval_request.account_id, approval_request.expires_at
            ):
                return approval_request
            from preloop.models.crud.approval_request import mark_wait_ended

            pending = await mark_wait_ended(self.db, request_id)
            if pending is not None:
                await self._broadcast_approval_update(pending, "updated", webhook=False)
            return pending or approval_request
        if getattr(approval_request, "timeout_decision", None) == "approve":
            resolved = await self.expire_if_overdue(approval_request)
            if resolved is not None or reason == "approval_window":
                return resolved or approval_request
            if await self._approvals_frozen(
                approval_request.account_id, approval_request.expires_at
            ):
                return approval_request
        from preloop.services.approval_window import expiry_detail

        detail = expiry_detail(approval_request.rule_context, detail)
        if closed_as is not None:
            approval_request.rule_context = {
                **(approval_request.rule_context or {}),
                CLOSURE_KEY: closure(closed_as),
            }
        await self._record_event(
            approval_request_id=approval_request.id,
            account_id=approval_request.account_id,
            event_type="expired",
            detail=detail,
        )
        updated = await self.update_approval_request(
            approval_request.id,
            ApprovalRequestUpdate(
                status="expired",
                resolved_at=datetime.utcnow(),
                approver_comment=detail,
            ),
        )
        if updated is None:  # pragma: no cover - defensive
            return approval_request
        await self._broadcast_approval_update(
            updated, "expired", {"expired_reason": reason}
        )
        return updated

    async def send_notifications(
        self,
        approval_request: ApprovalRequest,
        approval_workflow: ApprovalWorkflow,
        *,
        recipient_user_ids: Optional[List[uuid.UUID]] = None,
        external_handoff_complete: bool = False,
        asked_again: bool = False,
    ) -> Dict[str, Any]:
        """Send notifications for an approval request based on user preferences.

        Queue private chat before push. With stagger_email enabled, a queued
        private message or successful push delays email until the request has
        waited APPROVAL_EMAIL_STAGGER_SECONDS. When push is unavailable, only
        users with queued private chat and stagger_email keep this delay.
        Email goes out immediately for everyone else who has email enabled.

        For webhook-based policies (slack, mattermost, webhook), those are
        sent as configured in the workflow since they are not per-user.

        Args:
            approval_request: The approval request to notify about
            approval_workflow: The persistent workflow with channel configuration
            recipient_user_ids: Override per-user recipients without changing the
                saved workflow. None uses workflow approvers; an empty list sends
                no per-user notifications. Webhooks keep the workflow destination.
            external_handoff_complete: Resume a durable hand-off after webhook
                delivery; retries and recovered claims may be older than 30 seconds.
            asked_again: The arguments changed, so the question is new however
                old the request is.

        Returns:
            Dict with results per notification channel
        """
        results: Dict[str, Any] = {}

        # Keep the existing age limit for push and email. Chat receipts are
        # deduplicated by connection, request and recipient in the durable queue.
        request_too_old = False
        try:
            if approval_request.requested_at:
                request_age = (
                    datetime.utcnow() - approval_request.requested_at
                ).total_seconds()
                request_too_old = (
                    request_age > 30
                    and approval_request.tool_name != "owner_consent"
                    and not external_handoff_complete
                    and not asked_again
                )
        except (TypeError, AttributeError):
            # Some callers do not have a persisted request timestamp.
            pass

        from preloop.services.external_approval import uses_external_link
        from preloop.models.crud import external_approval as handoff_crud

        if request_too_old and uses_external_link(approval_workflow):
            return {"skipped": True, "reason": "request_too_old"}

        if uses_external_link(approval_workflow) and not external_handoff_complete:
            # The machine receives the token URLs first. Human channels are
            # resumed durably by the worker once the external URL is known.
            if getattr(approval_request, "external_handoff_state", None) is None:
                await self.db.run_sync(
                    lambda db: handoff_crud.mark_waiting(db, approval_request.id)
                )
                queued = await self.post_webhook_notification(
                    approval_request, approval_workflow
                )
                if not queued:
                    await self.db.run_sync(
                        lambda db: handoff_crud.finish_handoff(
                            db,
                            approval_request.id,
                            handoff=None,
                            error="External approval webhook could not be queued",
                        )
                    )
                    await self.db.commit()
                return {"webhook": {"success": queued}, "deferred": True}
            return {"deferred": True}

        # Notification mute. Distinct from auto-approval: the request stays
        # pending and keeps blocking the agent, we simply stop buzzing people.
        # This is the control for "I am being spammed but I still want the
        # gate", and it is the safer of the two escape hatches.
        try:
            mute = await self._resolve_bypass(
                approval_workflow,
                str(approval_request.account_id),
                approval_request.managed_agent_id,
                required_mode=ApprovalBypassMode.MUTE_NOTIFICATIONS,
                recipient_user_ids=recipient_user_ids,
            )
        except Exception as mute_error:  # pragma: no cover - defensive
            logger.warning(
                "Mute resolution failed for %s: %s; notifying normally",
                approval_request.id,
                type(mute_error).__name__,
            )
            mute = None

        if mute is not None:
            logger.info(
                "Suppressing notifications for approval request %s under bypass "
                "%s (mode=%s); the request still requires approval",
                approval_request.id,
                mute.id,
                mute.mode,
            )
            return {
                "skipped": True,
                "reason": "notifications_muted",
                "bypass_id": str(mute.id),
                "expires_at": mute.expires_at.isoformat(),
            }

        # Recover correlation_id from the originating MCP context so the audit
        # entries we emit below land in the same timeline group.
        correlation_id = _current_correlation_id()
        audit_subject = _NotificationAuditSubject(
            approval_request.id, approval_request.account_id, approval_request.tool_name
        )
        notification_audits: list[dict[str, Any]] = []
        approver_user_ids: List[uuid.UUID] = []
        try:
            approver_user_ids = (
                list(recipient_user_ids)
                if recipient_user_ids is not None
                else await self._get_all_approver_user_ids(approval_workflow)
            )
        except Exception as exc:  # pragma: no cover - defensive
            logger.debug(f"Failed to resolve approver list for audit: {exc}")

        queued_recipients: set[uuid.UUID] = set()
        try:
            from preloop.services.chat_worker import enqueue_approval_notifications

            # Private owner consent supplies a narrowed notification workflow.
            # Only the effective workflow may authorize a channel broadcast.
            configs = getattr(approval_workflow, "channel_configs", None)
            destination = (
                configs.get("slack_bot") if isinstance(configs, dict) else None
            )
            routing: Dict[str, Any] = {"queued_recipients": queued_recipients}
            if (
                recipient_user_ids is None
                and not approval_workflow.approver_user_ids
                and not approval_workflow.approver_team_ids
            ):
                routing["include_workspace_approvers"] = True
            if destination and not request_too_old:
                routing["destination"] = destination
            await self._end_read_transaction()
            results["chat"] = {
                "queued": await asyncio.to_thread(
                    enqueue_approval_notifications,
                    approval_request.account_id,
                    approval_request.id,
                    approver_user_ids,
                    **routing,
                )
            }
            approver_user_ids.extend(queued_recipients.difference(approver_user_ids))
        except Exception:
            logger.warning("Failed to enqueue private chat approval notifications")
            results["chat"] = {
                "success": False,
                "error": "Chat notification queue unavailable",
            }

        if request_too_old:
            return {**results, "skipped": True, "reason": "request_too_old"}

        await self._end_read_transaction()
        partition = await self._partition_approvers_for_stagger(
            approver_user_ids, queued_recipients
        )

        # Push first so watch/mobile get the head start.
        try:
            push_result = await self._send_push_notification(
                approval_request, approval_workflow, user_ids=approver_user_ids
            )
            results["mobile_push"] = push_result
        except Exception as e:
            logger.error(f"Failed to send push notifications: {type(e).__name__}")
            results["mobile_push"] = {"success": False, "error": str(e)}

        notification_audits.append(
            dict(
                channel="mobile_push",
                channel_result=results["mobile_push"],
                recipient_user_ids=partition["push_capable"] or approver_user_ids,
                correlation_id=correlation_id,
            )
        )

        push_unavailable = results["mobile_push"].get("success") is False or bool(
            results["mobile_push"].get("no_devices")
        )

        if push_unavailable:
            delayed_email_ids = [
                uid for uid in partition["both_stagger"] if uid in queued_recipients
            ]
            deferred = set(delayed_email_ids)
            immediate_email_ids = [
                uid for uid in partition["all_email"] if uid not in deferred
            ]
        else:
            immediate_email_ids = list(partition["email_only"]) + list(
                partition["both_immediate"]
            )
            delayed_email_ids = list(partition["both_stagger"])

        # Immediate email: recipients from the partition, or a no-op/legacy
        # call when nothing is staggered (empty workflow / push-only).
        send_immediate_email = bool(immediate_email_ids) or not delayed_email_ids
        if send_immediate_email:
            if immediate_email_ids:
                email_user_ids: Optional[List[uuid.UUID]] = immediate_email_ids
            elif approver_user_ids or recipient_user_ids is not None:
                # Approvers exist but none are due immediate email (e.g. push-only).
                email_user_ids = []
            else:
                # Preserve legacy "no approvers configured" reporting.
                email_user_ids = None
            try:
                email_result = await self._send_email_notification(
                    approval_request,
                    approval_workflow,
                    user_ids=email_user_ids,
                )
                results["email"] = email_result
            except Exception as e:
                logger.error(f"Failed to send email notifications: {type(e).__name__}")
                results["email"] = {"success": False, "error": str(e)}

            notification_audits.append(
                dict(
                    channel="email",
                    channel_result=results["email"],
                    recipient_user_ids=immediate_email_ids or approver_user_ids,
                    correlation_id=correlation_id,
                )
            )

        if delayed_email_ids:
            delay_seconds = APPROVAL_EMAIL_STAGGER_SECONDS
            with permission_check_db_scope(enabled=False):
                task = asyncio.create_task(
                    _send_delayed_approval_email(
                        request_id=approval_request.id,
                        user_ids=delayed_email_ids,
                        delay_seconds=delay_seconds,
                        base_url=self.base_url,
                        correlation_id=correlation_id,
                        account_id=str(approval_request.account_id),
                        tool_name=approval_request.tool_name,
                    )
                )
            _retain_delayed_email_task(task)
            results["email_delayed"] = {
                "scheduled": len(delayed_email_ids),
                "delay_seconds": delay_seconds,
            }
            notification_audits.append(
                dict(
                    channel="email",
                    channel_result=results["email_delayed"],
                    recipient_user_ids=delayed_email_ids,
                    correlation_id=correlation_id,
                )
            )

        # Handle webhook-based notifications (these are workflow-level, not per-user).
        # The channel comes from the configured destination, not approval_type:
        # policy YAML and the documented channel_configs.webhook form leave
        # approval_type at its default and must still dispatch.
        from preloop.services.event_webhooks.approval_shim import (
            resolve_webhook_target,
        )

        target = resolve_webhook_target(approval_workflow)
        workflow_channels = (
            [target[0]] if target and not external_handoff_complete else []
        )
        for channel in workflow_channels:
            if channel in ["slack", "mattermost", "teams", "webhook"]:
                # A chat post cannot be taken back. A generic webhook still
                # gets its created event, as receivers pair it with the outcome.
                if channel != "webhook" and not await self._still_awaiting_decision(
                    approval_request.id
                ):
                    results[channel] = {"success": True, "sent": 0, "skipped": True}
                    continue
                try:
                    result = await self.post_webhook_notification(
                        approval_request, approval_workflow
                    )
                    results[channel] = {"success": result}
                except Exception as e:
                    logger.error(
                        f"Failed to send {channel} notification: {type(e).__name__}"
                    )
                    results[channel] = {"success": False, "error": str(e)}

                notification_audits.append(
                    dict(
                        channel=channel,
                        channel_result=results[channel],
                        recipient_user_ids=None,
                        correlation_id=correlation_id,
                    )
                )

        # Complete external delivery first. A channel's audit rollback must not
        # expire the ORM data needed to notify the remaining channels.
        audit_errors: list[str] = []
        for fields in notification_audits:
            try:
                if outbox_enabled():
                    from preloop.models.db.session import get_async_db_session

                    # These timeline writes follow the request's commit. Give
                    # each its own session so a failed channel cannot expire
                    # the request returned by create_and_notify.
                    async with get_async_db_session() as audit_db:
                        audit_owner = ApprovalService(audit_db, self.base_url)
                        await audit_owner._audit_notification_result(
                            approval_request=audit_subject, **fields
                        )
                else:
                    await self._audit_notification_result(
                        approval_request=audit_subject, **fields
                    )
            except Exception:
                from preloop.services.audit.outbox import record_admission_failure

                record_admission_failure("notification_admission")
                audit_errors.append(fields["channel"])
                logger.error(
                    "Could not admit notification audit for %s", fields["channel"]
                )
        if audit_errors:
            results["audit_errors"] = audit_errors
        return results

    async def _partition_approvers_for_stagger(
        self,
        approver_user_ids: List[uuid.UUID],
        queued_recipients: set[uuid.UUID] | None = None,
    ) -> Dict[str, List[uuid.UUID]]:
        """Partition approvers by email/push eligibility and stagger preference.

        Args:
            approver_user_ids: Approver user IDs to classify.
            queued_recipients: Users with a private chat copy in the queue.

        Returns:
            Dict with keys ``push_capable``, ``email_only``, ``both_stagger``,
            ``both_immediate``, and ``all_email``.
        """

        def _partition() -> Dict[str, List[uuid.UUID]]:
            from preloop.models.crud import notification_preferences
            from preloop.models.db.session import get_db_session

            push_capable: List[uuid.UUID] = []
            email_only: List[uuid.UUID] = []
            both_stagger: List[uuid.UUID] = []
            both_immediate: List[uuid.UUID] = []
            all_email: List[uuid.UUID] = []

            sync_db = next(get_db_session())
            try:
                for user_id in approver_user_ids:
                    prefs = notification_preferences.get_by_user(sync_db, user_id)
                    if not prefs:
                        # Email is enabled by default until the member opts out.
                        all_email.append(user_id)
                        email_only.append(user_id)
                        continue

                    has_email = bool(prefs.enable_email)
                    has_tokens = bool(prefs.get_device_tokens())
                    has_push = bool(prefs.enable_mobile_push and has_tokens)
                    stagger_on = bool(getattr(prefs, "stagger_email", True))

                    if has_push:
                        push_capable.append(user_id)
                    if has_email:
                        all_email.append(user_id)
                        if has_push or (
                            queued_recipients and user_id in queued_recipients
                        ):
                            if stagger_on:
                                both_stagger.append(user_id)
                            else:
                                both_immediate.append(user_id)
                        else:
                            email_only.append(user_id)
            finally:
                sync_db.close()

            logger.info(
                "Partitioned %s approvers: %s push-capable, %s email-only, "
                "%s both-stagger, %s both-immediate",
                len(approver_user_ids),
                len(push_capable),
                len(email_only),
                len(both_stagger),
                len(both_immediate),
            )
            return {
                "push_capable": push_capable,
                "email_only": email_only,
                "both_stagger": both_stagger,
                "both_immediate": both_immediate,
                "all_email": all_email,
            }

        return await run_db_off_loop(_partition)

    async def _resolve_recipient_labels(
        self, account_id: Any, user_ids: Optional[List[uuid.UUID]], limit: int = 5
    ) -> str:
        """Render recipient user ids as names for timeline details.

        Falls back to the raw ids when the lookup fails; caps the list so a
        large approver set cannot produce a wall of text on the timeline.
        """
        if not user_ids:
            return ""
        labels: List[str] = []
        try:
            from preloop.models.crud.member_display import names_for_ids

            by_id = await self.db.run_sync(
                lambda db: names_for_ids(db, [account_id], set(user_ids))
            )
            labels = [by_id.get(uid, str(uid)) for uid in user_ids]
        except Exception:  # pragma: no cover - defensive
            labels = [str(user_id) for user_id in user_ids]
        if len(labels) > limit:
            return ", ".join(labels[:limit]) + f" (+{len(labels) - limit} more)"
        return ", ".join(labels)

    async def _audit_notification_result(
        self,
        approval_request: ApprovalRequest | _NotificationAuditSubject,
        channel: str,
        channel_result: Dict[str, Any],
        recipient_user_ids: Optional[List[uuid.UUID]],
        correlation_id: Optional[str],
    ) -> None:
        """Persist a single channel fan-out result to the audit log.

        Translates the heterogeneous per-channel result dicts into a normalised
        ``status`` (sent / partial / failed / skipped / no_devices /
        not_configured / scheduled) and forwards the structured counts to ``_log_approval_notification_async``.
        """
        try:
            sent = channel_result.get("sent")
            failed = channel_result.get("failed")
            skipped = channel_result.get("skipped")
            error = channel_result.get("error")
            success = channel_result.get("success")
            scheduled = channel_result.get("scheduled")

            if scheduled is not None:
                status = "scheduled"
            elif channel_result.get("not_configured"):
                status = "not_configured"
            elif channel_result.get("no_devices"):
                status = "no_devices"
            elif success is False and (sent or 0) == 0:
                status = "failed"
            elif (failed or 0) > 0 and (sent or 0) > 0:
                status = "partial"
            elif sent == 0 and success is True:
                status = "skipped"
            elif success is True or (sent or 0) > 0:
                status = "sent"
            elif skipped:
                status = "skipped"
            else:
                status = "sent" if success else "failed"

            await enqueue_approval_audit(
                self.db,
                "log_approval_notification",
                account_id=str(approval_request.account_id),
                approval_id=approval_request.id,
                channel=channel,
                status=status,
                tool_name=approval_request.tool_name,
                recipient_user_ids=list(recipient_user_ids)
                if recipient_user_ids
                else None,
                sent_count=sent if isinstance(sent, int) else None,
                failed_count=failed if isinstance(failed, int) else None,
                skipped_count=skipped if isinstance(skipped, int) else None,
                error=str(error) if error else None,
                correlation_id=correlation_id,
                extra_details=(
                    {"delay_seconds": channel_result.get("delay_seconds")}
                    if scheduled is not None
                    else None
                ),
            )
        except Exception as exc:  # pragma: no cover - defensive
            if outbox_enabled():
                await self.db.rollback()
                raise
            logger.debug(f"Failed to persist notification audit for {channel}: {exc}")

        # Timeline entry so the approval-view history shows every fan-out
        # attempt (channel, recipients, outcome) alongside the lifecycle
        # events. Best-effort like the audit write above. The commit here is
        # what persists it: notification fan-outs run after the request row's
        # own commit and nothing else commits this session afterwards.
        try:
            recipients = await self._resolve_recipient_labels(
                approval_request.account_id, recipient_user_ids
            )
            recipient_part = f" to {recipients}" if recipients else ""
            channel_label = {
                "slack-channel": "Slack channel",
                "slack-dm": "Slack DM",
            }.get(channel, channel)
            await self._record_event(
                approval_request_id=approval_request.id,
                account_id=approval_request.account_id,
                event_type="notification_sent",
                detail=f"Notification via {channel_label}{recipient_part} ({status})",
            )
            await self.db.commit()
        except Exception as exc:  # pragma: no cover - defensive
            await self.db.rollback()
            if outbox_enabled():
                raise
            logger.debug(
                f"Failed to record notification timeline event for {channel}: {exc}"
            )

    async def send_window_reminder(
        self,
        approval_request: ApprovalRequest,
        approval_workflow: ApprovalWorkflow,
        percent: int,
    ) -> bool:
        """Re-notify approvers halfway and near the end of a long window.

        A three-day approval window is a real improvement over five minutes
        and a real way to forget a decision entirely. Reminders go out through
        the same per-user preferences as the original notification (push, then
        email); ``send_notifications`` itself cannot be reused because it
        deliberately refuses to fire for a request older than 30 seconds.

        Returns True when the reminder was recorded on the timeline, which is
        also what makes it fire at most once per threshold.
        """
        recorded = False
        try:
            await self._record_event(
                approval_request_id=approval_request.id,
                account_id=approval_request.account_id,
                event_type="reminder_sent",
                detail=(
                    f"Reminder: {percent}% of the approval window has passed "
                    "with no decision"
                ),
            )
            await self.db.commit()
            recorded = True
        except Exception:
            logger.error(
                "Could not record the %s%% reminder for approval %s",
                percent,
                approval_request.id,
            )
            return False

        # Best effort from here: a failed channel must not cost the timeline
        # entry, and must never re-raise into the sweep.
        try:
            await self._send_push_notification(approval_request, approval_workflow)
        except Exception:
            logger.warning("Push reminder failed for approval %s", approval_request.id)
        try:
            await self._send_email_notification(approval_request, approval_workflow)
        except Exception:
            logger.warning("Email reminder failed for approval %s", approval_request.id)
        return recorded

    async def _get_all_approver_user_ids(
        self, approval_workflow: ApprovalWorkflow
    ) -> List[uuid.UUID]:
        """Get all approver user IDs, expanding team memberships (async version).

        Args:
            approval_workflow: The approval workflow

        Returns:
            List of user IDs who can approve
        """
        from preloop.models.models.team import TeamMembership
        from sqlalchemy import select

        user_ids: Set[uuid.UUID] = set()

        # Add direct user approvers
        if approval_workflow.approver_user_ids:
            user_ids.update(approval_workflow.approver_user_ids)

        # Expand team approvers to individual users
        if approval_workflow.approver_team_ids:
            for team_id in approval_workflow.approver_team_ids:
                result = await self.db.execute(
                    select(TeamMembership.user_id).where(
                        TeamMembership.team_id == team_id
                    )
                )
                team_member_ids = result.scalars().all()
                user_ids.update(team_member_ids)

        return list(user_ids)

    async def _send_email_notification(
        self,
        approval_request: ApprovalRequest,
        approval_workflow: ApprovalWorkflow,
        user_ids: Optional[List[uuid.UUID]] = None,
        *,
        escalated: bool = False,
    ) -> Dict[str, Any]:
        """Send email notification for approval request.

        Args:
            approval_request: The approval request
            approval_workflow: The approval workflow
            user_ids: Optional explicit recipient set. When None, all
                workflow approvers are considered.
            escalated: Whether the original approval window elapsed.

        Returns:
            Dict with send result
        """
        from preloop.models.crud import crud_account, crud_approval_request, crud_user
        from preloop.services.approval_review import (
            EMAIL_CONTENT_SETTING,
            Excerpt,
            can_receive_original,
            held_excerpt,
            pending_original,
            policy_review,
        )
        from preloop.utils.email import send_approval_request_email

        review = policy_review(approval_request)
        escalation_notice = None
        if escalated:
            deadline = approval_request.expires_at
            escalation_notice = "The original approvers did not respond in time." + (
                f" Please respond by {deadline:%Y-%m-%d %H:%M UTC}." if deadline else ""
            )

        def email_recipient(
            db: Session, user_id: uuid.UUID
        ) -> tuple[str | None, Excerpt | None]:
            """Resolve email and any opted-in excerpt using current account state."""
            user = crud_user.get(db, id=user_id)
            if not user or not user.email:
                return None, None
            if not review:
                return user.email, None
            if not user.is_active or user.account_id != approval_request.account_id:
                return None, None
            account = crud_account.get(db, id=user.account_id)
            if (
                not account
                or (account.meta_data or {}).get(EMAIL_CONTENT_SETTING) is not True
            ):
                return user.email, None
            request = crud_approval_request.get(
                db, id=approval_request.id, account_id=str(user.account_id)
            )
            if request and can_receive_original(db, user, request):
                original = pending_original(request)
                if original is not None:
                    return user.email, held_excerpt(request, original, 480)
            return user.email, None

        # Get all approver user IDs (including team members) unless a subset
        # was provided by the stagger partitioner.
        if user_ids is not None:
            approver_user_ids = list(user_ids)
            if not approver_user_ids:
                return {"success": True, "sent": 0, "failed": 0, "skipped": 0}
        else:
            approver_user_ids = await self._get_all_approver_user_ids(approval_workflow)
            if not approver_user_ids:
                logger.warning(
                    f"No approvers configured for approval workflow "
                    f"{approval_workflow.id}"
                )
                return {"success": False, "error": "No approvers configured"}

        # Send email to each approver who has email notifications enabled
        from preloop.models.crud import notification_preferences
        from preloop.models.db.session import get_db_session

        # Batch fetch notification preferences in executor to avoid blocking event loop
        callers: dict[str, str | None] = {}

        def _get_email_disabled_users(user_ids: List[uuid.UUID]) -> Set[uuid.UUID]:
            """Fetch users with email notifications disabled (runs in thread pool)."""
            disabled_users: Set[uuid.UUID] = set()
            sync_db = next(get_db_session())
            try:
                callers.update(
                    notification_callers(sync_db, approval_request, user_ids)
                )
                for uid in user_ids:
                    prefs = notification_preferences.get_by_user(sync_db, uid)
                    if prefs and not prefs.enable_email:
                        disabled_users.add(uid)
            finally:
                sync_db.close()
            return disabled_users

        await self._end_read_transaction()
        email_disabled_users = await run_db_off_loop(
            lambda: _get_email_disabled_users(approver_user_ids)
        )

        sent_count = 0
        failed_count = 0
        skipped_count = 0
        not_configured = False

        for position, user_id in enumerate(approver_user_ids):
            try:
                # SMTP takes long enough for a decision to land between two
                # recipients, so check again before each message.
                if not await self._still_awaiting_decision(approval_request.id):
                    skipped_count += len(approver_user_ids) - position
                    break
                # Check if user has email notifications disabled (already fetched)
                if user_id in email_disabled_users:
                    logger.debug(
                        f"Skipping email for user {user_id} - email notifications disabled"
                    )
                    skipped_count += 1
                    continue

                email_address, excerpt = await self.db.run_sync(
                    lambda db, uid=user_id: email_recipient(db, uid)
                )
                await self._end_read_transaction()

                if not email_address:
                    logger.warning(f"User {user_id} not found or has no email")
                    failed_count += 1
                    continue

                # Generate approval URL with token. The SPA route is the
                # console page; the token lets a signed-out recipient fall
                # back to the public token read (issue #335).
                token = approval_request.approval_token
                approval_url = (
                    f"{self.base_url}/console/approval/"
                    f"{approval_request.id}?token={token}"
                )

                from preloop.services.external_approval import external_url

                external = external_url(approval_request)
                approval_url = external or approval_url
                if review:
                    approval_url = (
                        f"{self.base_url}/console/approval/{approval_request.id}"
                    )

                # Send email (redact tool_args for display)
                from preloop.utils.redaction import redact_dict

                caller = callers.get(
                    str(user_id),
                    notification_caller(approval_request.managed_agent_name),
                )
                recipient_review = policy_review(approval_request, caller=caller)
                outcome = await send_approval_request_email(
                    user_email=email_address,
                    tool_name=approval_request.tool_name,
                    tool_args={}
                    if review
                    else redact_dict(approval_request.tool_args or {}),
                    approval_url=approval_url,
                    **({"external_decision": True} if external and not review else {}),
                    agent_reasoning=None
                    if review
                    else approval_request.agent_reasoning,
                    summary=recipient_review.question
                    if recipient_review
                    else approval_request.summary,
                    policy_review=recipient_review,
                    excerpt=excerpt,
                    **(
                        {"escalation_notice": escalation_notice}
                        if escalation_notice
                        else {}
                    ),
                    **(
                        {"timeout_notice": approval_request.timeout_approval_notice}
                        if getattr(approval_request, "timeout_decision", None)
                        == "approve"
                        else {}
                    ),
                    # Who asked, in the subject: an approver triaging an inbox
                    # decides on the caller as much as on the tool.
                    agent_name=caller,
                    runtime_session_id=(
                        str(approval_request.runtime_session_id)
                        if approval_request.runtime_session_id
                        else None
                    ),
                )

                if outcome == "not_configured":
                    # No mail server: true for every recipient.
                    not_configured = True
                    break
                if outcome == "failed":
                    failed_count += 1
                    continue
                sent_count += 1
                logger.info(f"Sent approval email to {email_address}")

            except Exception as e:
                logger.error(
                    f"Failed to send email to user {user_id}: {type(e).__name__}"
                )
                failed_count += 1

        if not_configured:
            return {
                "success": False,
                "not_configured": True,
                "sent": 0,
                "failed": failed_count,
                "skipped": skipped_count,
            }
        return {
            "success": failed_count == 0,
            "sent": sent_count,
            "failed": failed_count,
            "skipped": skipped_count,
        }

    def _get_all_approver_user_ids_sync(
        self, approval_workflow: ApprovalWorkflow, sync_db
    ) -> List[uuid.UUID]:
        """Get all approver user IDs, expanding team memberships (sync version).

        Args:
            approval_workflow: The approval workflow
            sync_db: Synchronous database session

        Returns:
            List of user IDs who can approve
        """
        from preloop.models.models.team import TeamMembership

        user_ids: Set[uuid.UUID] = set()

        # Add direct user approvers
        if approval_workflow.approver_user_ids:
            user_ids.update(approval_workflow.approver_user_ids)

        # Expand team approvers to individual users
        if approval_workflow.approver_team_ids:
            for team_id in approval_workflow.approver_team_ids:
                team_members = (
                    sync_db.query(TeamMembership.user_id)
                    .filter(TeamMembership.team_id == team_id)
                    .all()
                )
                user_ids.update(member.user_id for member in team_members)

        return list(user_ids)

    async def _send_push_notification(
        self,
        approval_request: ApprovalRequest,
        approval_workflow: ApprovalWorkflow,
        *,
        user_ids: Optional[List[uuid.UUID]] = None,
        escalated: bool = False,
    ) -> Dict[str, Any]:
        """Send mobile push notification for approval request.

        This method supports two modes:
        1. Native push: Uses APNs/FCM directly (enterprise with credentials)
        2. Proxy push: Routes through preloop.ai proxy (OSS with API key)

        Args:
            approval_request: The approval request
            approval_workflow: The approval workflow
            user_ids: Explicit recipients; None resolves the workflow approvers.
            escalated: Whether the original approval window elapsed.

        Returns:
            Dict with send result
        """
        from preloop.api.auth.approval_credentials import DECISION_SCOPE
        from preloop.models.crud import (
            crud_api_key,
            crud_approval_request,
            crud_user,
            notification_preferences,
        )
        from preloop.services.approval_review import (
            can_receive_original,
            held_excerpt,
            pending_original,
            policy_review,
        )

        review = policy_review(approval_request)
        callers: dict[str, str | None] = {}
        content_devices: set[tuple[uuid.UUID, str]] = set()
        excerpt = None
        from preloop.services.push_notifications import (
            NotificationPayloadBuilder,
            get_apns_service,
            is_fcm_configured,
            select_apns_service,
        )
        from preloop.services.push_notifications.dead_tokens import is_dead_apns_token
        from preloop.services.push_proxy import (
            is_push_proxy_configured,
            send_push_via_proxy,
        )

        apns_service = get_apns_service()
        fcm_available = is_fcm_configured()
        use_proxy = not apns_service and is_push_proxy_configured()

        if not apns_service and not fcm_available and not use_proxy:
            logger.debug(
                "Push notifications not available (no APNs/FCM config, no proxy config)"
            )
            return {"success": False, "error": "Push notifications not configured"}

        # Run sync database operations in thread pool to avoid blocking event loop.
        def _get_approvers_and_tokens() -> tuple[list, list, list]:
            """Sync function to get approvers and their device tokens."""
            from preloop.models.db.session import get_db_session

            nonlocal excerpt

            # Get a fresh sync database session (not from async session)
            sync_db = next(get_db_session())
            try:
                # Get all approver user IDs (including team members)
                approver_user_ids = (
                    list(user_ids)
                    if user_ids is not None
                    else self._get_all_approver_user_ids_sync(
                        approval_workflow, sync_db
                    )
                )

                if not approver_user_ids:
                    return [], [], []

                callers.update(
                    notification_callers(sync_db, approval_request, approver_user_ids)
                )
                # Collect user tokens for both iOS and Android
                ios_tokens_list = []
                android_tokens_list = []
                for user_id in approver_user_ids:
                    prefs = notification_preferences.get_by_user(sync_db, user_id)
                    if not prefs or not prefs.enable_mobile_push:
                        continue
                    if getattr(prefs, "notify_when_needed", True) is False:
                        continue

                    for token, apns_env in prefs.get_device_entries(platform="ios"):
                        ios_tokens_list.append((user_id, token, apns_env))

                    android_tokens = prefs.get_device_tokens(platform="android")
                    if android_tokens:
                        for token in android_tokens:
                            android_tokens_list.append((user_id, token))

                if _operator_present_at_machine(sync_db, approval_request):
                    logger.info(
                        "Skipping approval push for %s: operator is present "
                        "at the machine",
                        approval_request.id,
                    )
                    return approver_user_ids, [], []

                if review:
                    current = crud_approval_request.get(
                        sync_db,
                        id=approval_request.id,
                        account_id=str(approval_request.account_id),
                    )
                    if current is not None:
                        for user in crud_user.get_by_ids(
                            sync_db,
                            account_id=current.account_id,
                            user_ids=approver_user_ids,
                        ):
                            if not can_receive_original(sync_db, user, current):
                                continue
                            for key in crud_api_key.get_by_user(
                                sync_db,
                                username=user.username,
                                account_id=str(user.account_id),
                            ):
                                scopes = key.scopes or []
                                if (
                                    key.user_id == user.id
                                    and key.account_id == user.account_id
                                    and key.id != current.api_key_id
                                    and key.is_valid()
                                    and len(scopes) == 2
                                    and scopes[0] == DECISION_SCOPE
                                    and isinstance(scopes[1], dict)
                                    and isinstance(
                                        token := scopes[1].get("device_token"), str
                                    )
                                ):
                                    content_devices.add((user.id, token))
                        if content_devices:
                            original = pending_original(current)
                            if original is not None:
                                excerpt = held_excerpt(current, original, 150)

                return approver_user_ids, ios_tokens_list, android_tokens_list
            finally:
                sync_db.close()

        await self._end_read_transaction()
        loop = asyncio.get_event_loop()
        if in_permission_check_db_scope():
            approver_user_ids, ios_tokens, android_tokens = await run_db_off_loop(
                _get_approvers_and_tokens
            )
        else:
            approver_user_ids, ios_tokens, android_tokens = await loop.run_in_executor(
                _sync_db_executor, _get_approvers_and_tokens
            )

        if not approver_user_ids:
            logger.warning(
                f"No approvers configured for workflow {approval_workflow.id}"
            )
            return {"success": False, "error": "No approvers configured"}

        if not ios_tokens and not android_tokens:
            logger.info(
                f"No push-enabled devices for approvers in workflow {approval_workflow.id}"
            )
            return {"success": True, "sent": 0, "failed": 0, "no_devices": True}

        if not await self._still_awaiting_decision(approval_request.id):
            return {
                "success": True,
                "sent": 0,
                "failed": 0,
                "skipped": len(ios_tokens) + len(android_tokens),
            }

        # Derive priority safely - ApprovalRequest doesn't have a priority field
        # Default to "medium" for normal requests
        priority_str = (
            "high"
            if escalated
            else getattr(approval_request, "priority", None) or "medium"
        )

        # Build notification payload (redact tool_args for push display)
        from preloop.services.external_approval import external_url
        from preloop.utils.redaction import redact_dict

        payload_kwargs = dict(
            request_id=str(approval_request.id),
            tool_name=approval_request.tool_name,
            priority=priority_str,
            expires_at=approval_request.expires_at,
            agent_reasoning=approval_request.agent_reasoning,
            tool_args={} if review else redact_dict(approval_request.tool_args or {}),
            **({"escalated": True} if escalated else {}),
            rule_context=approval_request.rule_context,
            **(
                {"timeout_notice": approval_request.timeout_approval_notice}
                if getattr(approval_request, "timeout_decision", None) == "approve"
                else {}
            ),
            **(
                {"external_url": external_url(approval_request)}
                if not review and external_url(approval_request)
                else {}
            ),
            account_id=str(approval_request.account_id),
            runtime_session_id=(
                str(approval_request.runtime_session_id)
                if approval_request.runtime_session_id
                else None
            ),
        )

        from preloop.services.chat_approval_context import call_kept_back

        kept_back = call_kept_back(approval_request)

        @cache
        def push_payload(
            caller: str | None, with_content: bool, native: bool
        ) -> dict[str, Any]:
            """Keep direct APNs and each recipient's permitted copy separate."""
            recipient_review = policy_review(approval_request, caller=caller)
            return NotificationPayloadBuilder.new_approval_request(
                **payload_kwargs,
                review_required=kept_back
                if not recipient_review
                else excerpt is None or not with_content,
                agent_name=caller,
                summary=recipient_review.question
                if recipient_review
                else approval_request.summary,
                policy_review=recipient_review,
                excerpt=excerpt if with_content else None,
                include_caller_in_title=not native,
            )

        default_caller = notification_caller(approval_request.managed_agent_name)

        # An agent is blocked until somebody answers, so every request is sent
        # for immediate delivery. APNs priority 5 and FCM "normal" let the
        # device hold an alert back to save power; both still report success.
        # ``priority_str`` only sets how loud the notification is.
        apns_priority = 10
        fcm_priority = "high"
        expiration = _push_expiration(approval_request.expires_at)

        sent_count = 0
        failed_count = 0
        invalid_tokens = []
        failure_details: List[Dict[str, Any]] = []

        def _mask_device_token(token: str) -> str:
            """Return a short, non-sensitive token identifier for logs/emails."""
            cleaned = (token or "").strip()
            if not cleaned:
                return "<blank>"
            if len(cleaned) <= 12:
                return cleaned
            return f"{cleaned[:8]}...{cleaned[-4:]}"

        def _record_failure(
            *,
            platform: str,
            token: str,
            reason: str,
            status_code: Optional[int] = None,
            pruned: bool = False,
        ) -> None:
            failure_details.append(
                {
                    "platform": platform,
                    "token": _mask_device_token(token),
                    "status_code": status_code,
                    "reason": "delivery_failed"
                    if excerpt
                    and any(
                        device_token == token for _, device_token in content_devices
                    )
                    else reason,
                    "pruned": pruned,
                }
            )

        # Send to iOS devices
        for user_id, token, apns_env in ios_tokens:
            token = (token or "").strip()
            caller = callers.get(str(user_id), default_caller)
            with_content = (user_id, token) in content_devices
            if not token:
                logger.warning(
                    "Skipping blank iOS push token for approval %s (user=%s)",
                    approval_request.id,
                    user_id,
                )
                invalid_tokens.append((user_id, token, "ios"))
                _record_failure(
                    platform="ios",
                    token=token,
                    status_code=400,
                    reason="MissingDeviceToken",
                    pruned=True,
                )
                continue
            try:
                token_apns_service = select_apns_service(apns_service, apns_env)
                device_payload = push_payload(
                    caller, with_content, bool(token_apns_service)
                )
                alert = device_payload["aps"]["alert"]
                if token_apns_service:
                    # Use native APNs, routed to the environment that issued
                    # the token (sandbox for Xcode builds, production for
                    # App Store and TestFlight builds).
                    (
                        success,
                        status_code,
                        error_reason,
                    ) = await token_apns_service.send_notification(
                        device_token=token,
                        payload=device_payload,
                        priority=apns_priority,
                        **expiration,
                    )

                    if success:
                        sent_count += 1
                    elif apns_env and (error_reason or "").strip() in {
                        "BadDeviceToken",
                        "DeviceTokenNotForTopic",
                    }:
                        # The app reported which environment issued this
                        # token, so a BadDeviceToken here points at a
                        # server-side environment or topic mismatch, not a
                        # dead token. Keep it and log instead of pruning.
                        logger.warning(
                            "APNs rejected labeled token: environment=%s status=%s; token kept",
                            apns_env,
                            status_code,
                        )
                        _record_failure(
                            platform="ios",
                            token=token,
                            status_code=status_code,
                            reason=error_reason or "unknown_apns_error",
                        )
                        failed_count += 1
                    elif is_dead_apns_token(status_code, error_reason, apns_env):
                        # Token is no longer valid or was stored blank/invalid.
                        invalid_tokens.append((user_id, token, "ios"))
                        _record_failure(
                            platform="ios",
                            token=token,
                            status_code=status_code,
                            reason=error_reason or "unknown_apns_error",
                            pruned=True,
                        )
                    else:
                        logger.warning(
                            "APNs notification failed: status=%s", status_code
                        )
                        _record_failure(
                            platform="ios",
                            token=token,
                            status_code=status_code,
                            reason=error_reason or "unknown_apns_error",
                        )
                        failed_count += 1
                else:
                    # Use push proxy (OSS mode with API key)
                    result = await send_push_via_proxy(
                        platform="ios",
                        device_token=token,
                        title=alert["title"],
                        body=alert["body"],
                        data=device_payload["data"],
                        priority="high",
                        apns_environment=apns_env,
                        category=device_payload["aps"].get("category"),
                        thread_id=device_payload["aps"].get("thread-id"),
                    )

                    if result.get("success"):
                        sent_count += 1
                    elif is_dead_apns_token(None, result.get("error"), apns_env):
                        # The proxy passes the APNs reason on as its error.
                        invalid_tokens.append((user_id, token, "ios"))
                        _record_failure(
                            platform="ios",
                            token=token,
                            reason=result["error"],
                            pruned=True,
                        )
                    else:
                        logger.warning("iOS push proxy failed")
                        _record_failure(
                            platform="ios",
                            token=token,
                            reason=result.get("error") or "push_proxy_error",
                        )
                        failed_count += 1

            except Exception as e:
                logger.error(
                    "iOS push notification error: error_type=%s", type(e).__name__
                )
                _record_failure(platform="ios", token=token, reason=str(e))
                failed_count += 1

        # Send to Android devices
        for user_id, token in android_tokens:
            token = (token or "").strip()
            caller = callers.get(str(user_id), default_caller)
            with_content = (user_id, token) in content_devices
            if not token:
                logger.warning(
                    "Skipping blank Android push token for approval %s (user=%s)",
                    approval_request.id,
                    user_id,
                )
                invalid_tokens.append((user_id, token, "android"))
                _record_failure(
                    platform="android",
                    token=token,
                    reason="BlankDeviceToken",
                    pruned=True,
                )
                continue
            try:
                device_payload = push_payload(caller, with_content, False)
                alert = device_payload["aps"]["alert"]
                result = await _send_android_push_transport(
                    token=token,
                    title=alert["title"],
                    body=alert["body"],
                    data=device_payload["data"],
                    priority=fcm_priority,
                    fcm_available=fcm_available,
                    use_proxy=use_proxy,
                )

                if result.get("success"):
                    sent_count += 1
                elif result.get("should_prune", result.get("invalid_token")):
                    # Token is dead (unregistered, malformed, or minted by
                    # a different Firebase project), as said by Firebase or
                    # by the push proxy. Drop it instead of retrying it on
                    # every future approval forever.
                    invalid_tokens.append((user_id, token, "android"))
                    logger.warning("Pruning dead Android push token")
                    _record_failure(
                        platform="android",
                        token=token,
                        reason=result.get("error_reason")
                        or result.get("error")
                        or "invalid_token",
                        pruned=True,
                    )
                elif fcm_available:
                    # Server-side or transient fault: keep the token.
                    logger.warning("FCM notification failed; token kept")
                    _record_failure(
                        platform="android",
                        token=token,
                        reason=result.get("error_reason")
                        or result.get("error")
                        or "unknown_fcm_error",
                    )
                    failed_count += 1
                else:
                    logger.warning("Android push proxy failed")
                    _record_failure(
                        platform="android",
                        token=token,
                        reason=result.get("error") or "push_proxy_error",
                    )
                    failed_count += 1

            except Exception as e:
                logger.error(
                    "Android push notification error: error_type=%s", type(e).__name__
                )
                _record_failure(platform="android", token=token, reason=str(e))
                failed_count += 1

        # Remove invalid tokens in background
        if invalid_tokens:

            def _remove_invalid_tokens():
                from preloop.models.db.session import get_db_session

                # Get a fresh sync database session (not from async session)
                sync_db = next(get_db_session())
                removed = 0
                failed = 0
                try:
                    # Commit per token so one bad row cannot roll back the
                    # whole batch and keep every other dead token alive until
                    # the next send.
                    for user_id, token, _ in invalid_tokens:
                        try:
                            notification_preferences.remove_device_token(
                                sync_db, user_id, token
                            )
                            sync_db.commit()
                            removed += 1
                        except Exception as e:
                            sync_db.rollback()
                            failed += 1
                            logger.error(
                                "Failed to remove invalid token: user_id=%s error_type=%s",
                                user_id,
                                type(e).__name__,
                            )
                finally:
                    sync_db.close()
                if failed:
                    logger.warning(
                        "Invalid-token pruning: removed=%d failed=%d "
                        "(failures retry on the next send that hits them)",
                        removed,
                        failed,
                    )
                else:
                    logger.info(f"Removed {removed} invalid device tokens")

            def _log_prune_outcome(fut: "concurrent.futures.Future") -> None:
                # The executor future was previously discarded, so a crash
                # before the function's own try block (session factory,
                # executor shutdown) vanished without a log line.
                if fut.cancelled():
                    logger.warning("Invalid-token pruning was cancelled")
                    return
                exc = fut.exception()
                if exc is not None:
                    logger.error(
                        "Invalid-token pruning crashed: error_type=%s",
                        type(exc).__name__,
                    )

            # Run token cleanup in background
            prune_future = loop.run_in_executor(
                _sync_db_executor, _remove_invalid_tokens
            )
            prune_future.add_done_callback(_log_prune_outcome)

        # Notify admins if push notifications failed (and we had devices to send to)
        if failed_count > 0 and (ios_tokens or android_tokens):
            try:
                task_publisher = await get_task_publisher()
                if task_publisher:
                    failure_lines = [
                        (
                            f"- {detail['platform']} token={detail['token']} "
                            f"status={detail['status_code']} "
                            if detail.get("status_code") is not None
                            else f"- {detail['platform']} token={detail['token']} "
                        )
                        + f"reason={detail['reason']}"
                        + (" (token pruned)" if detail.get("pruned") else "")
                        for detail in failure_details
                        if not detail.get("pruned")
                    ]
                    if not failure_lines:
                        failure_lines = [
                            "- Non-prunable failures occurred, but no per-device details were captured."
                        ]
                    await task_publisher.publish_task(
                        "notify_admins",
                        subject="Push Notification Delivery Failed",
                        message=(
                            f"Push notifications failed for approval request.\n\n"
                            f"Request ID: {approval_request.id}\n"
                            f"Tool: {approval_request.tool_name}\n"
                            f"Sent: {sent_count}, Failed: {failed_count}\n"
                            f"iOS devices: {len(ios_tokens)}, Android devices: {len(android_tokens)}\n"
                            f"Invalid tokens pruned: {len(invalid_tokens)}\n\n"
                            f"Failure details:\n"
                            f"{chr(10).join(failure_lines)}\n\n"
                            f"Other devices may still have received the notification."
                        ),
                    )
            except Exception as e:
                logger.error(
                    f"Failed to notify admins about push failure: {type(e).__name__}"
                )

        error_summary = None
        if failed_count > 0:
            error_summary = (
                "; ".join(
                    detail["reason"]
                    for detail in failure_details
                    if not detail.get("pruned") and detail.get("reason")
                )
                or "Push delivery failed"
            )

        return {
            "success": failed_count == 0,
            "sent": sent_count,
            "failed": failed_count,
            "invalid_tokens_removed": len(invalid_tokens),
            "failure_details": failure_details,
            "error": error_summary,
        }

    async def wait_for_approval(
        self, request_id: uuid.UUID, poll_interval: float = 1.0
    ) -> ApprovalRequest:
        """Wait for an approval request to be resolved.

        This will poll the database until the request is approved, declined,
        expired, or cancelled. If escalation is configured and the request
        expires, escalation will be triggered and the timeout extended.

        Every poll runs in its own short-lived session; ``self.db`` is never
        touched while waiting. A session held across the human decision (up
        to the workflow timeout) pins one pooled connection per pending
        approval and exhausts the async pool under concurrent approvals, so
        callers may release the session this service was constructed with
        before awaiting this method.

        Args:
            request_id: Approval request ID
            poll_interval: How often to poll (seconds)

        Returns:
            Final approval request. The instance is detached from the
            per-poll session that loaded it; callers may read preloaded
            scalar columns only. Accessing lazy relationships raises
            DetachedInstanceError.

        Raises:
            TimeoutError: If request expires before being resolved (after escalation if configured)
        """
        from preloop.models.db.session import get_async_db_session

        while True:
            async with get_async_db_session() as poll_db:
                poll_service = ApprovalService(poll_db, self.base_url)
                approval_request = await poll_service.get_approval_request_for_update(
                    request_id
                )
                if not approval_request:
                    raise ValueError(f"Approval request {request_id} not found")

                # Check if resolved
                if approval_request.status in ["approved", "declined", "cancelled"]:
                    # Rollback expires attached instances even when commits do
                    # not. Detach the loaded result before poll cleanup runs.
                    return crud_approval_request.detach_loaded_result(
                        poll_db, approval_request
                    )

                if approval_request.status == "expired":
                    raise TimeoutError(f"Approval request {request_id} already expired")

                # Check if expired
                if (
                    approval_request.expires_at
                    and datetime.utcnow() >= approval_request.expires_at
                    and not await poll_service._approvals_frozen(
                        approval_request.account_id, approval_request.expires_at
                    )
                ):
                    if getattr(approval_request, "timeout_decision", None) == "approve":
                        resolved = await poll_service.expire_if_overdue(
                            approval_request
                        )
                        if resolved is not None and resolved.status == "approved":
                            return crud_approval_request.detach_loaded_result(
                                poll_db, resolved
                            )
                        raise TimeoutError(
                            f"Approval request {request_id} expired without response"
                        )

                    # Get the approval workflow to check for escalation configuration
                    approval_workflow = approval_request.approval_workflow

                    # Debug logging for escalation check
                    logger.info(
                        "Checking escalation: request_id=%s workflow_id=%s",
                        request_id,
                        approval_request.approval_workflow_id,
                    )

                    # Check if escalation is configured and hasn't been triggered yet
                    has_escalation = approval_workflow and (
                        approval_workflow.escalation_user_ids
                        or approval_workflow.escalation_team_ids
                    )
                    escalation_already_triggered = (
                        approval_request.escalation_triggered_at is not None
                    )

                    logger.info(
                        f"Escalation decision for request {request_id}: "
                        f"has_escalation={has_escalation}, "
                        f"escalation_already_triggered={escalation_already_triggered}"
                    )

                    if has_escalation and not escalation_already_triggered:
                        # Trigger escalation
                        logger.info(
                            f"Triggering escalation for approval request {request_id}"
                        )

                        # Mark escalation as triggered
                        approval_request.escalation_triggered_at = datetime.utcnow()

                        # Extend the timeout - give escalation recipients the same amount of time
                        original_timeout = (
                            approval_request.expires_at - approval_request.requested_at
                        ).total_seconds()
                        new_expires_at = datetime.utcnow() + timedelta(
                            seconds=original_timeout
                        )
                        approval_request.expires_at = new_expires_at

                        tool_source = recorded_tool_source(
                            approval_request.rule_context
                        )
                        await poll_service._enqueue_lifecycle(
                            account_id=str(approval_request.account_id),
                            approval_id=approval_request.id,
                            event="escalated",
                            tool_name=approval_request.tool_name,
                            execution_id=approval_request.execution_id,
                            extra_details={
                                "new_expires_at": utc_isoformat(new_expires_at),
                                **({"tool_source": tool_source} if tool_source else {}),
                            },
                        )
                        await poll_db.commit()
                        await poll_db.refresh(approval_request)

                        # Send escalation notifications
                        await poll_service._send_escalation_notifications(
                            approval_request, approval_workflow
                        )

                        # Broadcast escalation event
                        await poll_service._broadcast_approval_update(
                            approval_request,
                            "escalated",
                            extra_data={
                                "new_expires_at": utc_isoformat(new_expires_at)
                            },
                        )

                        # Continue polling - don't expire yet (the shared
                        # sleep below runs with the session already closed)
                    else:
                        # No escalation configured or already escalated - expire the request.
                        # Timeline entry first: the status update's commit below
                        # must persist it (the poll session closes right after).
                        await poll_service._record_event(
                            approval_request_id=approval_request.id,
                            account_id=approval_request.account_id,
                            event_type="expired",
                            detail="Expired: no response within the approval window",
                        )
                        expired_request = await poll_service.update_approval_request(
                            request_id,
                            ApprovalRequestUpdate(status="expired"),
                            audit_reason="Request timed out without response",
                        )
                        # Broadcast expiration event
                        if expired_request:
                            await poll_service._broadcast_approval_update(
                                expired_request, "expired"
                            )

                        raise TimeoutError(
                            f"Approval request {request_id} expired without response"
                        )

            # Wait before polling again with no session checked out
            await asyncio.sleep(poll_interval)

    async def _send_escalation_notifications(
        self,
        approval_request: ApprovalRequest,
        approval_workflow: ApprovalWorkflow,
    ) -> Dict[str, Any]:
        """Send notifications to escalation targets.

        Uses run_in_executor for sync DB/email operations to avoid blocking the event loop.

        Args:
            approval_request: The approval request that timed out
            approval_workflow: The approval workflow with escalation configuration

        Returns:
            Dict with notification results
        """
        from preloop.models.crud import notification_preferences
        from preloop.services.push_notifications import (
            get_apns_service,
            NotificationPayloadBuilder,
            is_fcm_configured,
            select_apns_service,
        )
        from preloop.services.push_notifications.dead_tokens import (
            is_dead_apns_token,
            remove_dead_tokens,
        )
        from preloop.services.push_proxy import (
            is_push_proxy_configured,
            send_push_via_proxy,
        )

        logger.info(
            f"Sending escalation notifications for request {approval_request.id}"
        )

        await self._record_event(
            approval_request_id=approval_request.id,
            account_id=approval_request.account_id,
            event_type="escalation_triggered",
            detail="Approval request escalated due to timeout - notifying escalation contacts",
        )

        # The expiry extension is already committed. Persist the timeline
        # event and release the async connection before notifying recipients.
        await self.db.commit()
        loop = asyncio.get_event_loop()

        from preloop.services.approval_review import policy_review

        if policy_review(approval_request):
            from preloop.models.crud import crud_team

            def escalation_recipients(db: Session) -> list[uuid.UUID]:
                """Resolve direct and team recipients for escalation."""
                users = set(approval_workflow.escalation_user_ids or ())
                for team_id in approval_workflow.escalation_team_ids or ():
                    users.update(
                        member.user_id
                        for member in crud_team.get_team_members(db, team_id)
                    )
                return list(users)

            recipients = await self.db.run_sync(escalation_recipients)
            await self._end_read_transaction()
            if not recipients:
                return {"success": False, "error": "No escalation targets"}
            email = await self._send_email_notification(
                approval_request, approval_workflow, user_ids=recipients, escalated=True
            )
            push = await self._send_push_notification(
                approval_request, approval_workflow, user_ids=recipients, escalated=True
            )
            return {
                "success": email.get("success", False) or push.get("success", False),
                "escalation_users": len(recipients),
                "push_sent": push.get("sent", 0),
            }

        # Capture values needed in sync function
        request_id = str(approval_request.id)
        tool_name = approval_request.tool_name
        approval_token = approval_request.approval_token
        default_caller = notification_caller(approval_request.managed_agent_name)
        callers: dict[str, str | None] = {}
        base_url = self.base_url
        escalation_users = tuple(approval_workflow.escalation_user_ids or ())
        escalation_teams = tuple(approval_workflow.escalation_team_ids or ())

        def _get_escalation_users_and_send_emails() -> tuple[set, list, list]:
            """Sync function to get escalation users, their tokens, and send emails."""
            from preloop.models.db.session import get_db_session
            from preloop.models.crud import crud_team, crud_user
            from preloop.utils.email import send_escalation_email

            sync_db = next(get_db_session())
            try:
                # Collect escalation user IDs
                escalation_user_ids = set(escalation_users)
                for team_id in escalation_teams:
                    team_members = crud_team.get_team_members(sync_db, team_id)
                    escalation_user_ids.update(m.user_id for m in team_members)

                if not escalation_user_ids:
                    return set(), [], []

                callers.update(
                    notification_callers(sync_db, approval_request, escalation_user_ids)
                )
                emails: list[tuple[str, str | None]] = []
                ios_tokens_list = []
                android_tokens_list = []

                for user_id in escalation_user_ids:
                    user = crud_user.get(sync_db, id=user_id)
                    if user and user.email:
                        emails.append(
                            (user.email, callers.get(str(user_id), default_caller))
                        )

                    # Get device tokens
                    prefs = notification_preferences.get_by_user(sync_db, user_id)
                    if prefs and prefs.enable_mobile_push:
                        for token, apns_env in prefs.get_device_entries(platform="ios"):
                            ios_tokens_list.append((user_id, token, apns_env))

                        android_tokens = prefs.get_device_tokens(platform="android")
                        if android_tokens:
                            for token in android_tokens:
                                android_tokens_list.append((user_id, token))

            finally:
                sync_db.close()

            emails_sent = 0
            for email, agent_name in emails:
                try:
                    send_escalation_email(
                        user_email=email,
                        tool_name=tool_name,
                        request_id=request_id,
                        approval_token=approval_token,
                        base_url=base_url,
                        agent_name=agent_name,
                    )
                    emails_sent += 1
                except Exception as exc:
                    logger.error("Escalation email failed: %s", type(exc).__name__)
            logger.info("Sent %d escalation emails", emails_sent)
            return escalation_user_ids, ios_tokens_list, android_tokens_list

        if not await self._still_awaiting_decision(approval_request.id):
            return {"success": True, "skipped": True, "reason": "resolved"}

        # Run sync operations in thread pool
        escalation_user_ids, ios_tokens, android_tokens = await loop.run_in_executor(
            _sync_db_executor, _get_escalation_users_and_send_emails
        )

        if not escalation_user_ids:
            logger.warning("No escalation targets configured")
            return {"success": False, "error": "No escalation targets"}

        # Send push notifications
        apns_service = get_apns_service()
        fcm_available = is_fcm_configured()
        use_proxy = not apns_service and is_push_proxy_configured()

        if not ios_tokens and not android_tokens:
            logger.info("No push-enabled devices for escalation users")
            return {
                "success": True,
                "escalation_users": len(escalation_user_ids),
                "push_sent": 0,
            }

        # Build escalation notification payload (redact tool_args for display)
        from preloop.services.chat_approval_context import call_kept_back
        from preloop.services.external_approval import external_url
        from preloop.utils.redaction import redact_dict

        payload_kwargs = dict(
            request_id=request_id,
            tool_name=tool_name,
            priority="high",  # Escalations are always high priority
            expires_at=approval_request.expires_at,
            agent_reasoning=f"ESCALATED: {approval_request.agent_reasoning or 'Original approvers did not respond'}",
            tool_args=redact_dict(approval_request.tool_args or {}),
            summary=approval_request.summary,
            rule_context=approval_request.rule_context,
            review_required=call_kept_back(approval_request),
            external_url=external_url(approval_request),
            account_id=str(approval_request.account_id),
            runtime_session_id=(
                str(approval_request.runtime_session_id)
                if approval_request.runtime_session_id
                else None
            ),
        )

        sent_count = 0
        failed_count = 0
        dead_tokens: list[tuple[uuid.UUID, str]] = []

        @cache
        def escalation_payload(caller: str | None, native: bool) -> dict[str, Any]:
            """Use the same transport-specific title as the initial alert."""
            return NotificationPayloadBuilder.new_approval_request(
                **payload_kwargs, agent_name=caller, include_caller_in_title=not native
            )

        # Send to iOS devices
        for user_id, token, apns_env in ios_tokens:
            try:
                token_apns_service = select_apns_service(apns_service, apns_env)
                payload = escalation_payload(
                    callers.get(str(user_id), default_caller), bool(token_apns_service)
                )
                if token_apns_service:
                    (
                        success,
                        status_code,
                        error_reason,
                    ) = await token_apns_service.send_notification(
                        device_token=token,
                        payload=payload,
                        priority=10,  # High priority
                        **_push_expiration(approval_request.expires_at),
                    )
                    if success:
                        sent_count += 1
                    else:
                        logger.warning("Escalation APNs failed: status=%s", status_code)
                        failed_count += 1
                        if is_dead_apns_token(status_code, error_reason, apns_env):
                            dead_tokens.append((user_id, token))
                elif use_proxy:
                    result = await send_push_via_proxy(
                        device_token=token,
                        platform="ios",
                        title=payload["aps"]["alert"]["title"],
                        body=payload["aps"]["alert"]["body"],
                        data=payload["data"],
                        apns_environment=apns_env,
                        category=payload["aps"].get("category"),
                        thread_id=payload["aps"].get("thread-id"),
                    )
                    if result.get("success"):
                        sent_count += 1
                    else:
                        failed_count += 1
                        if is_dead_apns_token(None, result.get("error"), apns_env):
                            dead_tokens.append((user_id, token))
            except Exception as e:
                logger.error(f"Escalation iOS push error: {type(e).__name__}")
                failed_count += 1

        # Send to Android devices. Transport dispatch is shared with the main
        # push path via _send_android_push_transport — this branch previously
        # hand-copied the calls and drifted (`device_token=` against a `token`
        # parameter), which is how escalation pushes came to fail silently.
        for user_id, token in android_tokens:
            try:
                payload = escalation_payload(
                    callers.get(str(user_id), default_caller), False
                )
                result = await _send_android_push_transport(
                    token=token,
                    title=payload["aps"]["alert"]["title"],
                    body=payload["aps"]["alert"]["body"],
                    data=payload["data"],
                    priority="high",
                    fcm_available=fcm_available,
                    use_proxy=use_proxy,
                )
                # The transport returns a dict, which is always truthy — even
                # for a failed send. Check the flag, as the main path does.
                if result.get("success"):
                    sent_count += 1
                else:
                    failed_count += 1
                    if result.get("should_prune") is True:
                        dead_tokens.append((user_id, token))
            except Exception as e:
                logger.error(f"Escalation Android push error: {type(e).__name__}")
                failed_count += 1

        if dead_tokens:
            await loop.run_in_executor(
                _sync_db_executor, remove_dead_tokens, dead_tokens
            )

        logger.info(
            f"Escalation push notifications: sent={sent_count}, failed={failed_count}"
        )

        return {
            "success": True,
            "escalation_users": len(escalation_user_ids),
            "push_sent": sent_count,
            "push_failed": failed_count,
        }
