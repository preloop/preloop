"""Background worker that drains the webhook delivery outbox.

Modelled on ``OptimizationJobSweeper`` in
:mod:`preloop.services.session_optimization_jobs`: started from the app
lifespan, one pass now and then every tick. The database work runs in a
thread (it is synchronous CRUD) and the HTTP work runs on the event loop with
a bounded semaphore, so neither can starve the other.

Nothing is buffered in process memory: the queue is the ``webhook_delivery``
table, a pass claims a bounded batch, and terminal rows are purged on a
retention window.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable, Optional
from uuid import UUID

from sqlalchemy.orm import Session

import httpx

from preloop.config import settings
from preloop.models import crud, models
from preloop.models.crud.ci_subscription import (
    delivery_target,
    is_ci_endpoint,
    is_github_dispatch,
)
from preloop.models.models.webhook_endpoint import (
    SOURCE_APPROVAL_WORKFLOW,
)
from preloop.services.event_webhooks import github_dispatch, outbox
from preloop.services.event_webhooks.events import (
    EVENT_FLOW_EXECUTION_FINISHED,
    EVENT_SESSION_ENDED,
)
from preloop.services.event_webhooks.signing import (
    ATTEMPT_HEADER,
    DELIVERY_ID_HEADER,
    EVENT_ID_HEADER,
    EVENT_TYPE_HEADER,
    SIGNATURE_HEADER,
    USER_AGENT,
    signature_header,
)
from preloop.services.event_webhooks.targets import webhook_targets_guarded
from preloop.services.event_webhooks.transport import WebhookTransport
from preloop.utils.encryption import decrypt_value

logger = logging.getLogger(__name__)

# A receiver that answers with a body still tells us nothing we should store;
# only this much of an error string is kept, and never the response body.
_ERROR_SNIPPET_CHARS = 200


@dataclass
class PreparedDelivery:
    """One claimed delivery, detached from the ORM so it can cross threads."""

    delivery_id: Any
    endpoint_id: Any
    url: str
    secret: str
    event_id: str
    event_type: str
    attempt: int
    body: bytes = field(repr=False)
    restricted_ci: bool = False
    # Set only for a GitHub repository_dispatch endpoint. Kept out of repr so
    # a logged PreparedDelivery cannot leak it.
    dispatch_token: Optional[str] = field(default=None, repr=False)
    dispatch_event_type: Optional[str] = None
    external_hosts: Optional[tuple[str, ...]] = None
    claimed_at: datetime | None = None
    chat_approval: tuple[UUID, UUID, UUID, str] | None = None


@dataclass
class AttemptOutcome:
    """The result of one POST, applied back to the outbox in a later pass."""

    delivery_id: Any
    success: bool
    response_status: Optional[int] = None
    error: Optional[str] = None
    handoff: Optional[dict[str, str]] = None
    permanent_failure: bool = False


def _open_worker_session():
    """Open a session this worker owns and closes."""
    from preloop.models.db.session import get_session_factory

    return get_session_factory()()


def prepare_claimed(
    delivery: models.WebhookDelivery, endpoint: models.WebhookEndpoint
) -> Optional[PreparedDelivery]:
    """Render a claimed row into an immutable request description.

    Args:
        delivery: The claimed outbox row.
        endpoint: Its endpoint.

    Returns:
        The prepared delivery, or None when the secret cannot be decrypted
        (a deployment that lost its encryption key must not silently post
        unsigned bodies).
    """
    try:
        secret = decrypt_value(endpoint.secret_encrypted)
    except Exception:  # noqa: BLE001 - a broken secret is a delivery failure
        logger.warning("Webhook endpoint %s has an undecryptable secret", endpoint.id)
        return None
    dispatch_token = None
    try:
        url = delivery_target(endpoint)
        if is_github_dispatch(endpoint):
            dispatch_token = decrypt_value(endpoint.dispatch_token_encrypted)
            if not dispatch_token:
                raise ValueError("empty dispatch credential")
    except Exception:  # noqa: BLE001 - never post without a valid target
        logger.warning("Webhook endpoint %s has no usable delivery target", endpoint.id)
        return None
    body = json.dumps(delivery.payload, default=str, separators=(",", ":")).encode(
        "utf-8"
    )
    return PreparedDelivery(
        delivery_id=delivery.id,
        endpoint_id=endpoint.id,
        url=url,
        secret=secret,
        event_id=str(delivery.event_id),
        event_type=delivery.event_type,
        attempt=delivery.attempt_count + 1,
        body=body,
        claimed_at=delivery.claimed_at,
        restricted_ci=is_ci_endpoint(endpoint),
        dispatch_token=dispatch_token,
        dispatch_event_type=(
            endpoint.dispatch_event_type if dispatch_token is not None else None
        ),
    )


def build_headers(prepared: PreparedDelivery, timestamp: Optional[int] = None) -> dict:
    """Build the headers for one attempt, including a fresh signature.

    The timestamp is regenerated per attempt so a delivery retried an hour
    later still verifies inside the documented 5 minute tolerance.

    Args:
        prepared: The prepared delivery.
        timestamp: Unix seconds; defaults to now.

    Returns:
        The header mapping to send.
    """
    stamp = int(time.time()) if timestamp is None else int(timestamp)
    return {
        "Content-Type": "application/json",
        "User-Agent": USER_AGENT,
        EVENT_ID_HEADER: prepared.event_id,
        EVENT_TYPE_HEADER: prepared.event_type,
        DELIVERY_ID_HEADER: str(prepared.delivery_id),
        ATTEMPT_HEADER: str(prepared.attempt),
        SIGNATURE_HEADER: signature_header(prepared.secret, prepared.body, stamp),
    }


async def post_delivery(
    client: httpx.AsyncClient, prepared: PreparedDelivery
) -> AttemptOutcome:
    """POST one delivery and classify the outcome.

    Args:
        client: Shared HTTP client.
        prepared: The delivery to send.

    Returns:
        The outcome to record. Any non-2xx or transport error is a failure;
        no response body is retained.
    """
    if prepared.dispatch_token is not None:
        return await post_github_dispatch(client, prepared)
    try:
        if prepared.external_hosts is not None:
            async with client.stream(
                "POST",
                prepared.url,
                content=prepared.body,
                headers=build_headers(prepared),
            ) as streamed:
                chunks = bytearray()
                async for chunk in streamed.aiter_bytes():
                    chunks.extend(chunk)
                    if len(chunks) > 16384:
                        return AttemptOutcome(
                            delivery_id=prepared.delivery_id,
                            success=False,
                            response_status=streamed.status_code,
                            error="External approval response exceeds 16 KiB",
                            permanent_failure=True,
                        )
                response = httpx.Response(
                    streamed.status_code,
                    content=bytes(chunks),
                    headers=streamed.headers,
                )
        else:
            response = await client.post(
                prepared.url,
                content=prepared.body,
                headers=build_headers(prepared),
            )
    except Exception as exc:  # noqa: BLE001 - transport errors are outcomes
        return AttemptOutcome(
            delivery_id=prepared.delivery_id,
            success=False,
            error=type(exc).__name__
            if prepared.chat_approval
            else f"{type(exc).__name__}: {str(exc)[:_ERROR_SNIPPET_CHARS]}",
        )
    if 200 <= response.status_code < 300:
        handoff = None
        if prepared.external_hosts is not None:
            from preloop.services.external_approval import parse_handoff

            try:
                handoff = parse_handoff(response.content, prepared.external_hosts)
            except (ValueError, UnicodeError):
                return AttemptOutcome(
                    delivery_id=prepared.delivery_id,
                    success=False,
                    response_status=response.status_code,
                    error="External approval response rejected: invalid reference or HTTPS allow-list URL",
                    permanent_failure=True,
                )
        return AttemptOutcome(
            delivery_id=prepared.delivery_id,
            success=True,
            response_status=response.status_code,
            handoff=handoff,
        )
    return AttemptOutcome(
        delivery_id=prepared.delivery_id,
        success=False,
        response_status=response.status_code,
        error=f"receiver returned HTTP {response.status_code}",
    )


async def post_github_dispatch(
    client: httpx.AsyncClient, prepared: PreparedDelivery
) -> AttemptOutcome:
    """Send one delivery as a GitHub repository_dispatch.

    GitHub answers 204 on success. Neither the request nor any error string
    carries the dispatch credential; the response body is never read.

    Args:
        client: Shared HTTP client.
        prepared: A prepared dispatch delivery.

    Returns:
        The outcome to record, classified exactly like an HTTP delivery.
    """
    try:
        content = github_dispatch.request_body(
            prepared.dispatch_event_type or "",
            github_dispatch.client_payload(
                envelope=prepared.body,
                secret=prepared.secret,
                event_id=prepared.event_id,
                delivery_id=str(prepared.delivery_id),
                attempt=prepared.attempt,
            ),
        )
    except ValueError as exc:
        return AttemptOutcome(
            delivery_id=prepared.delivery_id, success=False, error=str(exc)
        )
    try:
        response = await client.post(
            prepared.url,
            content=content,
            headers=github_dispatch.request_headers(
                prepared.dispatch_token or "", user_agent=USER_AGENT
            ),
        )
    except Exception as exc:  # noqa: BLE001 - transport errors are outcomes
        return AttemptOutcome(
            delivery_id=prepared.delivery_id,
            success=False,
            error=f"{type(exc).__name__}: GitHub dispatch request failed",
        )
    if 200 <= response.status_code < 300:
        return AttemptOutcome(
            delivery_id=prepared.delivery_id,
            success=True,
            response_status=response.status_code,
        )
    return AttemptOutcome(
        delivery_id=prepared.delivery_id,
        success=False,
        response_status=response.status_code,
        error=f"GitHub dispatch returned HTTP {response.status_code}",
    )


def claim_batch(db, *, now: Optional[datetime] = None) -> list[PreparedDelivery]:
    """Claim due rows and prepare them for sending.

    Rows whose endpoint is inactive or circuit-open are released back to the
    queue (their claim is cleared) rather than attempted. An open circuit
    that has not reached its cooldown is parked at ``opened + cooldown`` so
    the next poll does not reclaim it. After cooldown, at most one probe
    per endpoint is prepared in this pass.

    Args:
        db: Worker-owned session.
        now: Naive UTC now, injectable by tests.

    Returns:
        The prepared deliveries for this pass.
    """
    moment = now or outbox._utcnow()
    claimed = outbox.claim_due_deliveries(db, now=moment)
    prepared: list[PreparedDelivery] = []
    probing: set[Any] = set()
    for delivery in claimed:
        endpoint = db.get(models.WebhookEndpoint, delivery.endpoint_id)
        if endpoint is None:
            delivery.status = "dead"
            delivery.last_error = "endpoint no longer exists"
            db.add(delivery)
            continue
        if (
            not outbox.endpoint_is_deliverable(endpoint, moment)
            or endpoint.id in probing
        ):
            if not crud.crud_flow_execution.check_claimed_completion(
                db, delivery=delivery, endpoint=endpoint
            ):
                continue
            delivery.claimed_at = None
            probe_at = outbox.circuit_probe_at(endpoint)
            if probe_at is not None and endpoint.id not in probing:
                delivery.next_attempt_at = probe_at
            db.add(delivery)
            continue
        if endpoint.circuit_opened_at is not None:
            probing.add(endpoint.id)
        if not crud.crud_flow_execution.prepare_completion_delivery(
            db, delivery=delivery, endpoint=endpoint, now=moment
        ):
            continue
        item = prepare_claimed(delivery, endpoint)
        if item is None:
            status = outbox.record_attempt(
                db,
                delivery=delivery,
                endpoint=endpoint,
                success=False,
                error="endpoint secret could not be decrypted",
                now=moment,
            )
            if (
                status == "dead"
                and endpoint.source == SOURCE_APPROVAL_WORKFLOW
                and delivery.subject_id
            ):
                from preloop.models.crud import external_approval as handoff_crud

                handoff_crud.finish_handoff(
                    db,
                    delivery.subject_id,
                    handoff=None,
                    error="External approval webhook could not be prepared",
                )
            continue
        if endpoint.source == SOURCE_APPROVAL_WORKFLOW:
            from preloop.models.crud import external_approval as handoff_crud
            from preloop.services.external_approval import (
                allowed_hosts,
                uses_external_link,
            )

            workflow = handoff_crud.workflow_for_delivery(
                db, endpoint.approval_workflow_id
            )
            if uses_external_link(workflow):
                try:
                    item.external_hosts = allowed_hosts(workflow, item.url)
                except ValueError:
                    item.external_hosts = ()
            elif workflow is not None and delivery.subject_id:
                from preloop.services.event_webhooks.approval_shim import (
                    resolve_webhook_target,
                )

                target = resolve_webhook_target(workflow)
                if target and target[0] != "webhook" and target[1] == item.url:
                    item.chat_approval = (
                        delivery.account_id,
                        workflow.id,
                        delivery.subject_id,
                        target[0],
                    )
        prepared.append(item)
    db.commit()
    return prepared


def apply_outcomes(db, outcomes: list[AttemptOutcome]) -> None:
    """Write attempt outcomes back to the outbox.

    Args:
        db: Worker-owned session.
        outcomes: One per attempted delivery.
    """
    for outcome in outcomes:
        delivery = db.get(models.WebhookDelivery, outcome.delivery_id)
        if delivery is None:
            continue
        endpoint = db.get(models.WebhookEndpoint, delivery.endpoint_id)
        if endpoint is None:
            continue
        status = outbox.record_attempt(
            db,
            delivery=delivery,
            endpoint=endpoint,
            success=outcome.success,
            response_status=outcome.response_status,
            error=outcome.error,
        )
        if endpoint.source == SOURCE_APPROVAL_WORKFLOW:
            from preloop.models.crud import external_approval as handoff_crud

            if outcome.permanent_failure:
                handoff_crud.stop_delivery(db, delivery)
                status = "dead"
            _write_back_approval_state(db, delivery, status, outcome)
            if status in {"delivered", "dead"} and delivery.subject_id:
                handoff_crud.finish_handoff(
                    db,
                    delivery.subject_id,
                    handoff=outcome.handoff if status == "delivered" else None,
                    error=outcome.error if status == "dead" else None,
                )
    db.commit()


def _write_back_approval_state(
    db, delivery: models.WebhookDelivery, status: str, outcome: AttemptOutcome
) -> None:
    """Keep ``approval_request.webhook_posted_at`` / ``webhook_error`` honest.

    The legacy columns predate the outbox and are part of the approval API
    response, so they keep meaning what they always meant: posted means a
    receiver accepted it, error means it ultimately did not.

    Args:
        db: Worker-owned session.
        delivery: The shim delivery that just finished an attempt.
        status: The delivery's new status.
        outcome: The attempt outcome.
    """
    if delivery.subject_id is None:
        return
    try:
        from preloop.models.models.approval_request import ApprovalRequest

        request = db.get(ApprovalRequest, delivery.subject_id)
        if request is None:
            return
        if status == "delivered":
            request.webhook_posted_at = delivery.delivered_at
            request.webhook_error = None
        elif status == "dead":
            request.webhook_error = (
                outcome.error or "webhook delivery failed after retries"
            )[:500]
        else:
            return
        db.add(request)
    except Exception:  # noqa: BLE001 - bookkeeping must not break delivery
        logger.debug("Approval webhook write-back skipped", exc_info=True)


def revalidate_ci_delivery(
    db_factory: Any,
    prepared: PreparedDelivery,
) -> Optional[PreparedDelivery]:
    """Own a separate short-lived session per send, after semaphore acquisition."""
    db = None
    try:
        db = db_factory()
        rows = crud.crud_ci_subscription.prepare_delivery(
            db, delivery_id=prepared.delivery_id
        )
        if rows is None or not outbox.endpoint_is_deliverable(
            rows[1], outbox._utcnow()
        ):
            crud.crud_ci_subscription.record_preparation_failure(
                db, delivery_id=prepared.delivery_id
            )
            return None
        refreshed = prepare_claimed(*rows)
        if refreshed is None:
            crud.crud_ci_subscription.record_preparation_failure(
                db, delivery_id=prepared.delivery_id
            )
        return refreshed
    except Exception as error:
        logger.warning(
            "Restricted CI callback %s preparation failed (%s)",
            prepared.delivery_id,
            type(error).__name__,
        )
        try:
            if db is not None:
                db.rollback()
            else:
                db = db_factory()
            crud.crud_ci_subscription.record_preparation_failure(
                db, delivery_id=prepared.delivery_id
            )
        except Exception as accounting_error:
            logger.warning(
                "Restricted CI callback %s failure accounting unavailable (%s)",
                prepared.delivery_id,
                type(accounting_error).__name__,
            )
        return None
    finally:
        if db is not None:
            db.close()


def revalidate_completion(
    db_factory: Callable[[], Session], prepared: PreparedDelivery
) -> PreparedDelivery | None:
    """Discard stale work and persist scope denials without consuming a retry."""
    if prepared.claimed_at is None:
        return None
    db = db_factory()
    try:
        rows = crud.crud_flow_execution.current_completion_claim(
            db,
            delivery_id=prepared.delivery_id,
            endpoint_id=prepared.endpoint_id,
            claimed_at=prepared.claimed_at,
            attempt=prepared.attempt,
        )
        refreshed = prepare_claimed(*rows) if rows else None
        db.commit()
        if (
            refreshed is None
            or refreshed.event_id != prepared.event_id
            or refreshed.event_type != prepared.event_type
            or refreshed.url != prepared.url
            # JSONB can reorder object keys on the trip through storage.
            or json.loads(refreshed.body) != json.loads(prepared.body)
        ):
            return None
        return refreshed
    finally:
        db.close()


async def run_once(db_factory=_open_worker_session) -> int:
    """Run one full pass: claim, post, record.

    Args:
        db_factory: Session factory, injectable by tests.

    Returns:
        How many deliveries were attempted.
    """
    db = db_factory()
    try:
        prepared = await asyncio.to_thread(claim_batch, db)
    except Exception:  # noqa: BLE001 - a failed claim retries next tick
        logger.warning("Webhook delivery claim failed")
        db.close()
        return 0
    if not prepared:
        db.close()
        await send_external_notifications()
        return 0

    semaphore = asyncio.Semaphore(max(1, settings.webhook_delivery_concurrency))

    async def _send(
        item: PreparedDelivery, client: httpx.AsyncClient
    ) -> AttemptOutcome | None:
        async with semaphore:
            if item.restricted_ci:
                checked = await asyncio.to_thread(
                    revalidate_ci_delivery, db_factory, item
                )
            elif item.event_type in (
                EVENT_FLOW_EXECUTION_FINISHED,
                EVENT_SESSION_ENDED,
            ):
                checked = await asyncio.to_thread(
                    revalidate_completion, db_factory, item
                )
            else:
                checked = item
            if checked is None:
                return None
            if checked.chat_approval:
                from preloop.services.chat_content_delivery import workflow_body

                try:
                    checked.body = await asyncio.to_thread(
                        workflow_body,
                        db_factory,
                        checked.chat_approval,
                        checked.url,
                        checked.body,
                    )
                except Exception:  # noqa: BLE001 - keep the original concealed body
                    logger.warning(
                        "Could not expand chat approval for delivery %s",
                        checked.delivery_id,
                    )
            return await post_delivery(client, checked)

    outcomes = []
    try:
        async with httpx.AsyncClient(
            timeout=settings.webhook_delivery_timeout_seconds,
            follow_redirects=False,
            transport=(WebhookTransport() if webhook_targets_guarded() else None),
            trust_env=not webhook_targets_guarded(),
        ) as client:
            results = await asyncio.gather(*(_send(item, client) for item in prepared))
        outcomes = [outcome for outcome in results if outcome is not None]
        await asyncio.to_thread(apply_outcomes, db, list(outcomes))
    except Exception:  # noqa: BLE001 - claims lapse and the rows retry
        logger.warning("Webhook delivery pass failed")
    finally:
        db.close()
    await send_external_notifications()
    return len(outcomes)


async def send_external_notifications() -> None:
    """Resume notifications after a hand-off, recovering across worker restarts."""
    from preloop.models.crud import external_approval as handoff_crud
    from preloop.models.db.session import get_async_db_session
    from preloop.services.approval_service import ApprovalService
    import os

    try:
        async with get_async_db_session() as db:
            ids = await db.run_sync(handoff_crud.pending_notifications)
        for request_id in ids:
            async with get_async_db_session() as db:
                request = await db.run_sync(
                    lambda sync, request_id=request_id: (
                        handoff_crud.notification_request(sync, request_id)
                    )
                )
                if request is None:
                    continue
                if request.status == "pending":
                    service = ApprovalService(
                        db, os.getenv("PRELOOP_URL", "http://localhost:8000")
                    )
                    result = await service.send_notifications(
                        request,
                        request.approval_workflow,
                        external_handoff_complete=True,
                    )
                    if (
                        result.get("skipped") is True
                        and result.get("reason") != "notifications_muted"
                    ):
                        logger.warning(
                            "External approval notifications for %s remain deferred",
                            request_id,
                        )
                        continue
                await db.run_sync(
                    lambda sync, request_id=request_id: (
                        handoff_crud.notifications_finished(sync, request_id)
                    )
                )
                await db.commit()
    except Exception:
        logger.error("External approval notifications will retry on the next pass")


class WebhookDeliveryWorker:
    """Periodic outbox drain plus retention purge."""

    def __init__(self, poll_interval_seconds: Optional[int] = None) -> None:
        self.poll_interval = (
            poll_interval_seconds or settings.webhook_delivery_poll_seconds
        )
        self._running = False
        self._task: Optional[asyncio.Task] = None
        self._passes = 0

    async def start(self) -> None:
        """Start the drain loop."""
        if self._running:
            logger.warning("Webhook delivery worker is already running")
            return
        self._running = True
        self._task = asyncio.create_task(self._loop())
        logger.info(
            "Webhook delivery worker started (poll_interval=%ss)", self.poll_interval
        )

    async def stop(self) -> None:
        """Stop the drain loop."""
        if not self._running:
            return
        self._running = False
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                # Expected: stop() cancels the loop task.
                pass

    async def _loop(self) -> None:
        """Drain now, then on every tick, purging on a slow cadence."""
        while self._running:
            try:
                from preloop.services.approval_wake import deliver

                await run_once()
                await deliver()
                self._passes += 1
                # Retention is cheap but pointless to run every few seconds.
                if self._passes % 120 == 1:
                    await asyncio.to_thread(self._purge)
            except Exception:  # noqa: BLE001 - the loop outlives one bad pass
                logger.error("Webhook delivery pass failed")
            try:
                await asyncio.sleep(self.poll_interval)
            except asyncio.CancelledError:
                break

    @staticmethod
    def _purge() -> None:
        """Delete terminal rows past the retention window."""
        db = _open_worker_session()
        try:
            deleted = outbox.purge_terminal_deliveries(db)
            db.commit()
            if deleted:
                logger.info("Purged %d terminal webhook deliveries", deleted)
        except Exception:  # noqa: BLE001 - retention is best effort
            db.rollback()
            logger.warning("Webhook delivery purge failed")
        finally:
            db.close()


_worker_instance: Optional[WebhookDeliveryWorker] = None


def get_webhook_delivery_worker() -> WebhookDeliveryWorker:
    """Get or create the process-wide delivery worker."""
    global _worker_instance
    if _worker_instance is None:
        _worker_instance = WebhookDeliveryWorker()
    return _worker_instance
