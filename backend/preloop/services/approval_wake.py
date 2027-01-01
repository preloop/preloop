"""Private, one-shot notifications for the requester of an MCP approval."""

import asyncio
import time
from concurrent.futures import ThreadPoolExecutor
from contextvars import ContextVar
from typing import Any

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from preloop.config import settings
from preloop.models import models
from preloop.models.crud import approval_wake as outbox
from preloop.models.db.session import get_async_db_session
from preloop.services.event_webhooks.targets import checked_target_addresses
from preloop.services.event_webhooks.transport import WebhookTransport
from preloop.services.rate_limit import Rule, transactional_count
from preloop.utils.encryption import decrypt_value

# Keep the raw argument out of policy, audit, validation errors and tool traces.
secret_url: ContextVar[str | None] = ContextVar("approval_wake_url", default=None)
DNS_TIMEOUT = 3.0
_RESOLVER = ThreadPoolExecutor(max_workers=4, thread_name_prefix="approval-resolve")
BUDGET = Rule("approval.wake", 10, 60)
FALLBACK = "Use a timer and get_approval_status with the same request_id."


def owns(caller: Any, row: models.ApprovalRequest) -> bool:
    """Require the original principal in addition to the poll authorization.

    The durable key of an agent names no session. The poll authorization has
    then already matched the harness metadata to the asking session.
    """
    if str(row.execution_id) != str(getattr(caller, "flow_execution_id", None)):
        return False
    proven = bool(
        row.managed_agent_id
        and row.execution_id is None
        and getattr(caller, "runtime_session_id", None) is None
    )
    for name in ("managed_agent_id", "runtime_session_id"):
        if name == "runtime_session_id" and proven:
            continue
        if str(getattr(caller, name, None)) != str(getattr(row, name)):
            return False
    if row.api_key_id:
        return str(row.api_key_id) == str(getattr(caller, "api_key_id", None))
    digest = row.requester_session_digest
    if digest and digest != row.UNKNOWN_LEGACY_REQUESTER:
        return digest == getattr(caller, "requester_session_digest", None)
    return bool(row.managed_agent_id and not getattr(caller, "api_key_id", None))


def target(value: str) -> httpx.URL:
    """Accept an unambiguous HTTPS destination without embedded credentials."""
    if (
        not isinstance(value, str)
        or len(value) > 2048
        or any(ord(c) <= 32 for c in value)
        or "#" in value
        or "\\" in value
    ):
        raise ValueError
    url = httpx.URL(value)
    if url.scheme != "https" or not url.host or url.userinfo or "%" in url.host:
        raise ValueError
    return url


async def prepare(db: AsyncSession, account_id: str, value: str) -> bool:
    """Charge before DNS and release replay locks during resolution."""
    count = await db.run_sync(
        lambda session: transactional_count(
            session, BUDGET, account_id, now=time.time(), increment=True
        )
    )
    await db.commit()
    db.expire_all()
    if count > BUDGET.limit:
        return False
    try:
        url = target(value)
        loop = asyncio.get_running_loop()
        await asyncio.wait_for(
            loop.run_in_executor(_RESOLVER, checked_target_addresses, url.host),
            timeout=DNS_TIMEOUT,
        )
    except (ValueError, httpx.InvalidURL, OSError, TimeoutError):
        return False
    return True


async def send(attempt: outbox.Attempt) -> None:
    """Stream headers directly via the pinned transport, avoiding HTTP URL logs."""
    from preloop.services.initialize_mcp import _announce_replay

    delivered = False
    try:
        url = target(decrypt_value(attempt.encrypted))
        request = httpx.Request(
            "POST",
            url,
            json={"request_id": str(attempt.request_id), "status": "decided"},
            headers={"Idempotency-Key": f"approval-{attempt.request_id}"},
            extensions={"timeout": httpx.Timeout(5).as_dict()},
        )
        async with asyncio.timeout(10), WebhookTransport(public_only=True) as transport:
            response = await transport.handle_async_request(request)
            delivered = response.is_success
            await response.aclose()
    except (ValueError, httpx.HTTPError, httpx.InvalidURL, OSError, TimeoutError):
        # Even exception text or response headers may contain the secret.
        pass
    async with get_async_db_session() as db:
        await outbox.finish(db, attempt, delivered)
    await _announce_replay(attempt.request_id)


async def deliver() -> int:
    """Drain one bounded batch on the outbound worker's normal cadence."""
    async with get_async_db_session() as db:
        attempts = await outbox.claim(
            db, min(10, settings.webhook_delivery_concurrency)
        )
    await asyncio.gather(*(send(attempt) for attempt in attempts))
    return len(attempts)
