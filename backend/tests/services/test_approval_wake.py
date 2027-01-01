"""One private wakeup per approval, including late and repeated registrations."""

import asyncio
import json
import threading
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import approval_wake as outbox
from preloop.models.crud import crud_approval_request
from preloop.models.crud.approval_request import get_replay_request_async
from preloop.models.crud.approval_workflow import member_route
from preloop.models.db.session import get_async_db_session
from preloop.services import approval_wake as wake
from preloop.services.approval_service import ApprovalService
from preloop.services.event_webhooks.transport import WebhookTransport
from preloop.services import continuation
from preloop.services.subject_governance import set_account_governance_defaults
from tests.corrected_calls import Shop, shop_fixture  # noqa: F401

URL = "https://example.com/wake/private-path?watch=example"


async def register(shop: Shop, request_id: UUID, url: str = URL) -> str:
    """Use the public MCP dispatch path, including policy and audit."""
    result = await shop.server.call_tool(
        "get_approval_status", {"request_id": str(request_id), "wake_url": url}
    )
    return result.content[0].text


@pytest.mark.asyncio
async def test_register_and_collect(
    shop: Shop, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Registration never runs the tool or discloses the URL."""
    shop.workflow(async_approval_enabled=True, blocking_wait_seconds=1)
    waiting, request_id = await shop.held()
    pending = (await waiting).content[0].text
    assert "wake_url" in pending and "timer" in pending
    activity = Mock(wraps=shop.server._persist_tool_call_activity)
    monkeypatch.setattr(shop.server, "_persist_tool_call_activity", activity)

    monkeypatch.setattr(wake, "checked_target_addresses", lambda host: ["8.8.8.8"])
    calls: list[httpx.Request] = []

    async def post(self: WebhookTransport, request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(204)

    monkeypatch.setattr(WebhookTransport, "handle_async_request", post)
    broadcast = AsyncMock()
    monkeypatch.setattr(ApprovalService, "_broadcast_approval_update", broadcast)
    result = await register(shop, request_id)
    assert broadcast.await_args.args[2] == {"wake_state": "registered"}
    assert not broadcast.await_args.kwargs["webhook"]
    assert "registered" in result and URL not in result
    stored = activity.call_args.kwargs
    assert stored["arguments"] == {"request_id": str(request_id)}
    assert URL not in repr(stored["audit_fields"])
    assert wake.secret_url.get() is None
    assert await wake.deliver() == 0
    await shop.decide(request_id)
    assert await wake.deliver() == 1
    assert await wake.deliver() == 0
    assert len(calls) == 1
    assert broadcast.await_args.args[2] == {"wake_state": "delivered"}
    assert not broadcast.await_args.kwargs["webhook"]
    assert json.loads(calls[0].content) == {
        "request_id": str(request_id),
        "status": "decided",
    }
    assert calls[0].headers["Idempotency-Key"]
    assert calls[0].method == "POST"
    assert URL not in caplog.text
    with Session(shop.engine) as db:
        row = db.get(models.ApprovalRequest, request_id)
        assert row and row.wake_state == "delivered" and row.wake_url_encrypted is None
    assert not shop.sent
    assert "tool_result" in await shop.status(request_id)


def terminal(shop: Shop, request_id: UUID, status: str) -> None:
    """Make an attempt due, as after a decision or a claim lease lapses."""
    with Session(shop.engine) as db:
        row = db.get(models.ApprovalRequest, request_id)
        assert row
        row.status = status
        if row.wake_next_at:
            row.wake_next_at = datetime.now(UTC).replace(tzinfo=None)
        db.commit()


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["expired", "cancelled", "declined", "approved"])
async def test_late_registration_and_worker_restart(
    shop: Shop, monkeypatch: pytest.MonkeyPatch, status: str
) -> None:
    """Late registration, two workers and a stale completion share one receipt."""
    shop.workflow(async_approval_enabled=True, blocking_wait_seconds=1)
    waiting, key = await shop.held()
    await waiting
    terminal(shop, key, status)
    monkeypatch.setattr(wake, "checked_target_addresses", lambda host: ["8.8.8.8"])
    assert "registered" in await register(shop, key)
    assert not shop.sent
    async with get_async_db_session() as db:
        [first] = await outbox.claim(db, 2)
    assert URL not in repr(first) and URL not in first.encrypted
    assert await wake.deliver() == 0
    terminal(shop, key, status)
    send = AsyncMock(return_value=httpx.Response(200))
    monkeypatch.setattr(WebhookTransport, "handle_async_request", send)
    assert sum(await asyncio.gather(wake.deliver(), wake.deliver())) == 1
    send.assert_awaited_once()
    async with get_async_db_session() as db:
        await outbox.finish(db, first, False)
    assert "delivered" in await register(shop, key)
    assert await wake.deliver() == 0
    assert not shop.sent


@pytest.mark.asyncio
async def test_bounded_retries_and_no_redirects(
    shop: Shop, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """A redirect cannot expose the URL, trigger another POST or retain a body."""
    shop.workflow(async_approval_enabled=True, blocking_wait_seconds=1)
    waiting, key = await shop.held()
    await waiting
    monkeypatch.setattr(wake, "checked_target_addresses", lambda host: ["8.8.8.8"])
    assert "registered" in await register(shop, key)
    assert "already registered" in await register(shop, key, URL + "2")
    calls = []

    async def unread() -> AsyncIterator[bytes]:
        pytest.fail("response body read")
        yield b""

    async def post(self: WebhookTransport, request: httpx.Request) -> httpx.Response:
        calls.append(request)
        if len(calls) == 1:
            raise httpx.ReadError(URL)
        return httpx.Response(
            307,
            headers={"Location": URL + "redirect"},
            content=unread(),
        )

    monkeypatch.setattr(WebhookTransport, "handle_async_request", post)
    for _ in range(outbox.MAX_ATTEMPTS):
        terminal(shop, key, "declined")
        assert await wake.deliver() == 1
        assert await wake.deliver() == 0
    assert len(calls) == outbox.MAX_ATTEMPTS
    assert len({call.headers["Idempotency-Key"] for call in calls}) == 1
    assert all(str(call.url) == URL for call in calls)
    assert URL not in caplog.text
    with Session(shop.engine) as db:
        row = db.get(models.ApprovalRequest, key)
        assert row and row.wake_state == "failed"
        assert not row.wake_url_encrypted and not row.wake_next_at


@pytest.mark.asyncio
async def test_refusals_and_opt_out(
    shop: Shop, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check permissions and both budgets before DNS, and switches again at send."""
    shop.workflow(async_approval_enabled=True, blocking_wait_seconds=1)
    waiting, key = await shop.held()
    await waiting
    resolve = Mock(return_value=["8.8.8.8"])
    monkeypatch.setattr(wake, "checked_target_addresses", resolve)
    original = shop.caller
    shop.caller = shop.context(uuid4())
    assert "denied" in await register(shop, key)
    shop.caller = original
    shop.workflow(wake_after_approval=False)
    assert "unavailable" in await register(shop, key)
    shop.workflow(wake_after_approval=True)
    with Session(shop.engine) as db:
        account = db.get(models.Account, shop.account_id)
        assert account
        account.meta_data = set_account_governance_defaults(
            {}, defaults={"wake_after_approval": False}
        )
        db.commit()
        assert "unavailable" in await register(shop, key)
        account.meta_data = {}
        db.commit()
    with monkeypatch.context() as patch:
        patch.setattr(wake, "time", SimpleNamespace(time=lambda: 120.0))
        patch.setattr(wake, "BUDGET", wake.Rule("approval.wake", 1, 60))
        assert "refused" in await register(shop, key, "http://example.com/")
        assert "refused" in await register(shop, key)
    resolve.assert_not_called()
    assert "registered" in await register(shop, key)
    with monkeypatch.context() as patch:
        patch.setattr(outbox, "MAX_ACTIVE", 1)
        async with get_async_db_session() as db:
            row = await get_replay_request_async(
                db, request_id=key, account_id=str(shop.account_id)
            )
            assert row and not await outbox.allowed(db, row)
    shop.workflow(wake_after_approval=False)
    terminal(shop, key, "cancelled")
    assert await wake.deliver() == 0
    assert shop.row(key).wake_state == "failed"


def test_credential_ownership() -> None:
    """Ordinary account-wide poll permission is insufficient for registration."""
    row = models.ApprovalRequest(api_key_id=uuid4())
    caller = SimpleNamespace(api_key_id=str(uuid4()))
    assert not wake.owns(caller, row)
    caller.api_key_id = str(row.api_key_id)
    assert wake.owns(caller, row)
    row.api_key_id = None
    assert not wake.owns(caller, row)
    row.requester_session_digest = row.UNKNOWN_LEGACY_REQUESTER
    assert not wake.owns(caller, row)
    row.requester_session_digest = "session-a"
    caller.requester_session_digest = "session-b"
    assert not wake.owns(caller, row)
    caller.requester_session_digest = "session-a"
    assert wake.owns(caller, row)
    row.runtime_session_id = uuid4()
    assert not wake.owns(caller, row)


@pytest.mark.parametrize(
    "url",
    [
        "http://example.com",
        "https://user@example.com",
        "https://example.com/#fragment",
        "https://[::1]",
        "https://[fe80::1]",
        "https://[::ffff:127.0.0.1]",
        "https://[64:ff9b::a00:1]",
        "https://[fc00::1]",
        "https://127.0.0.1",
        "https://10.0.0.1",
        "https://169.254.169.254",
        "https://168.63.129.16",
        "https://100.100.100.200",
        "https://192.168.1.1",
        URL + "x" * 2048,
    ],
)
def test_private_or_invalid_targets(url: str) -> None:
    """Reject private, link-local, metadata and ambiguous destinations."""
    with pytest.raises(ValueError):
        wake.checked_target_addresses(wake.target(url).host)


@pytest.mark.asyncio
async def test_rebinding(monkeypatch: pytest.MonkeyPatch) -> None:
    """Re-resolve on each attempt even if other webhooks allow local receivers."""
    monkeypatch.setattr(wake.settings, "webhook_block_private_targets", False)
    resolve = Mock(
        side_effect=[
            [(0, 0, 0, "", ("8.8.8.8", 0))],
            [(0, 0, 0, "", ("8.8.8.8", 0)), (0, 0, 0, "", ("169.254.169.254", 0))],
        ]
    )
    monkeypatch.setattr("socket.getaddrinfo", resolve)
    assert wake.checked_target_addresses(wake.target(URL).host) == ["8.8.8.8"]
    connect = AsyncMock()
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", connect)
    async with WebhookTransport(public_only=True) as transport:
        with pytest.raises(httpx.ConnectError):
            await transport.handle_async_request(httpx.Request("POST", URL))
    connect.assert_not_called()


@pytest.mark.asyncio
async def test_member_ask_honours_original_route(
    shop: Shop, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A shared member destination cannot override the original route's opt-out."""
    shop.workflow(
        async_approval_enabled=True, blocking_wait_seconds=1, wake_after_approval=False
    )
    waiting, key = await shop.held()
    await waiting
    with Session(shop.engine) as db:
        row = db.get(models.ApprovalRequest, key)
        assert row
        route = member_route(shop.account_id, shop.people[0])
        db.add(route)
        db.flush()
        row.approval_workflow_id = route.id
        row.rule_context = {
            **(row.rule_context or {}),
            "member_decision": {"workflow_id": str(shop.workflow_id)},
        }
        db.commit()

    resolve = Mock(return_value=["8.8.8.8"])
    monkeypatch.setattr(wake, "checked_target_addresses", resolve)
    assert "unavailable" in await register(shop, key)
    resolve.assert_not_called()
    shop.workflow(wake_after_approval=True)
    assert "registered" in await register(shop, key)
    shop.workflow(wake_after_approval=False)
    terminal(shop, key, "approved")
    send = AsyncMock()
    monkeypatch.setattr(wake, "send", send)
    assert await wake.deliver() == 0
    send.assert_not_awaited()
    assert shop.row(key).wake_state == "failed"


@pytest.mark.asyncio
async def test_slow_registration_dns_is_isolated(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An overdue resolver runs only in the dedicated bounded pool."""
    started = threading.Event()
    release = threading.Event()
    names: list[str] = []

    def slow(host: str) -> list[str]:
        names.append(threading.current_thread().name)
        started.set()
        release.wait(5)
        return ["8.8.8.8"]

    monkeypatch.setattr(wake, "checked_target_addresses", slow)
    monkeypatch.setattr(wake, "DNS_TIMEOUT", 0.25, raising=False)
    db = AsyncMock()
    db.run_sync.return_value = 1
    db.expire_all = Mock()
    try:
        assert not await wake.prepare(db, str(uuid4()), URL)
        assert started.is_set() and names[0].startswith("approval-resolve")
    finally:
        release.set()


@pytest.mark.asyncio
@pytest.mark.parametrize("webhook_first", [True, False])
async def test_exclusive_delivery(
    shop: Shop, monkeypatch: pytest.MonkeyPatch, webhook_first: bool
) -> None:
    """A managed session claim and a webhook cannot both win the same decision."""
    shop.workflow(async_approval_enabled=True, blocking_wait_seconds=1)
    waiting, key = await shop.held()
    await waiting
    monkeypatch.setattr(wake, "checked_target_addresses", lambda host: ["8.8.8.8"])
    if webhook_first:
        assert continuation.continues(shop.row(key))
        assert "registered" in await register(shop, key)
        assert not continuation.continues(shop.row(key))
    terminal(shop, key, "approved")
    with Session(shop.engine) as db:
        claimed = crud_approval_request.claim_continuation(
            db,
            request_id=key,
            account_id=shop.account_id,
            key=continuation.RECEIPT_KEY,
            claim={"state": "sending"},
        )
    assert claimed is not webhook_first
    if not webhook_first:
        assert "unavailable" in await register(shop, key)
        with Session(shop.engine) as db:
            row = db.get(models.ApprovalRequest, key)
            assert row and row.wake_url_encrypted is None
            # A completed hold has sent no prompt, so a late webhook is safe.
            crud_approval_request.store_continuation(
                db,
                request_id=key,
                account_id=shop.account_id,
                key=continuation.RECEIPT_KEY,
                receipt={"action": continuation.HOLD, "state": continuation.QUEUED},
            )
        assert "registered" in await register(shop, key)
